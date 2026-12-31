"""Cliente único da sessão viva no Valkey (`sessao:{<id>}:<parte>`) em stdlib pura (dt-1752).

Dono único das chaves, do prazo único de 48 horas e das operações atômicas (CAS via Lua)
sobre o estado da sessão viva (regras 4596.r41 e 4596.r45):
  - `sessao:{<id>}:vinculo` (HASH, EX 48 h): cadeira, superfície, ordem e metadados de vínculo;
  - `sessao:{<id>}:roteiro` (HASH, EX 48 h): peças, chapéu, revisão monotônica, deltas, postura e cenário;
  - `sessao:{<id>}:chapeu`  (STRING JSON, EX 48 h): cópia do chapéu vestido para a busca;
  - `sessao:{<id>}:estado`  (HASH, EX 48 h): foco, pilha de processos, empate, sinais, cursores e contadores;
  - `sessao:{<id>}:giros`   (HASH, EX 48 h): registro de controle de cada chamada servida, um campo por giro.
  - `sessao:{<id>}:entregas` (HASH, vence com o vínculo): número da última chamada e, por conteúdo
    entregue, a impressão digital com o número da chamada que o entregou;
  - `sessao:{<id>}:leituras` (HASH, EX 48 h): bytes já lidos de cada alvo, com o digest do conteúdo;
  - `sessao:{<id>}:retornos` (HASH, vence com o vínculo): retornos guardados para paginar, com o
    registro e o texto comprimido de cada número.

Fora da sessão, porque é de uma chamada só, fica mais uma chave, que o descanso não apaga:
  - `porta:resultado:<id>` (STRING JSON, EX 48 h): resultado da chamada que a porta devolveu em
    andamento, sob o id da chamada.

Nenhuma chave de sessão nasce sob `lousa:`. Leituras preservam queda aditiva para `sessao:<id>`
enquanto sessões anteriores à virada expiram naturalmente em 48 horas.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import queue
import socket
import threading
import zlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, NamedTuple, Protocol, runtime_checkable

TTL_SESSAO_S = 172_800
PRAZO_LOUSA_S = TTL_SESSAO_S
ENTIDADES_LOUSA_SESSAO = ("roteiro", "sessao")
ENTIDADES_LOUSA = (*ENTIDADES_LOUSA_SESSAO, "postura", "cenario")
_ENTIDADES_LEGADAS_LIMPEZA = (*ENTIDADES_LOUSA, "ritual")
_MAX_DELTAS_ROTEIRO = 10
_MAX_TENTATIVAS_CAS = 3
_CAMPOS_BOOL = frozenset({"canonizada"})
_CAMPOS_ESTADO_JSON = ("foco", "pilha", "empate", "sinais")
ESTAGIOS_ORCAMENTO = ("normal", "aviso", "catraca")
_LIMIAR_AVISO_PADRAO = 250_000
_LIMIAR_CATRACA_PADRAO = 320_000
_RESPOSTA_ACUMULO_LEN = 2
_RESPOSTA_LEITURA_LEN = 2
_CAMPO_GIRO = "giro"

_LUA_ACUMULAR_TOKENS = (
    "if redis.call('EXISTS', KEYS[1]) == 0 then\n"
    "  return nil\n"
    "end\n"
    "local delta = tonumber(ARGV[1])\n"
    "local aviso = tonumber(ARGV[2])\n"
    "local catraca = tonumber(ARGV[3])\n"
    "local ttl = tonumber(ARGV[4])\n"
    "local total = redis.call('HINCRBY', KEYS[1], 'tokens_servidos', delta)\n"
    "local estagio = 'normal'\n"
    "if total >= catraca then\n"
    "  estagio = 'catraca'\n"
    "elseif total >= aviso then\n"
    "  estagio = 'aviso'\n"
    "end\n"
    "redis.call('HSET', KEYS[1], 'estagio_orcamento', estagio)\n"
    "if ttl and ttl > 0 then\n"
    "  redis.call('EXPIRE', KEYS[1], ttl)\n"
    "end\n"
    "return {total, estagio}\n"
)

_LUA_MARCAR_SANGRIA = (
    "if redis.call('EXISTS', KEYS[1]) == 0 then\n"
    "  return 0\n"
    "end\n"
    "local ttl = tonumber(ARGV[2])\n"
    "redis.call('HSET', KEYS[1], 'sangria_gravada', ARGV[1])\n"
    "if ttl and ttl > 0 then\n"
    "  redis.call('EXPIRE', KEYS[1], ttl)\n"
    "end\n"
    "return 1\n"
)

# KEYS[1] é o vínculo: sem ele a sessão acabou, e o registro não a recria.
_LUA_GRAVAR_GIRO = (
    "if redis.call('EXISTS', KEYS[1]) == 0 then\n"
    "  return 0\n"
    "end\n"
    "redis.call('HSET', KEYS[2], ARGV[1], ARGV[2])\n"
    "redis.call('EXPIRE', KEYS[2], tonumber(ARGV[3]))\n"
    "return 1\n"
)

# KEYS: dono do prazo (vínculo ou subsessão), entregas e, se houver, os giros que dão partida
# ao contador ausente. Sem o dono, ou com a subsessão revogada, a sessão acabou. As entregas vencem
# com ele, sem estendê-lo, e o hash lido inteiro tem teto: cada comparação retira o que passou da
# distância.
_LUA_REGISTRAR_ENTREGA = (
    "local prazo = redis.call('PTTL', KEYS[1])\n"
    "if prazo == -2 or redis.call('HGET', KEYS[1], 'revogado') == '1' then\n"
    "  return nil\n"
    "end\n"
    "local giro = redis.call('HGET', KEYS[2], 'giro')\n"
    "if not giro then\n"
    "  giro = 0\n"
    "  for _, campo in ipairs(KEYS[3] and redis.call('HKEYS', KEYS[3]) or {}) do\n"
    "    giro = math.max(giro, tonumber(campo) or 0)\n"
    "  end\n"
    "end\n"
    "giro = giro + 1\n"
    "redis.call('HSET', KEYS[2], 'giro', giro)\n"
    "local resposta = {giro}\n"
    "if #ARGV > 1 then\n"
    "  local distancia = tonumber(ARGV[1])\n"
    "  local vistas = {}\n"
    "  local plano = redis.call('HGETALL', KEYS[2])\n"
    "  for i = 1, #plano, 2 do\n"
    "    local impressao, origem = plano[i], tonumber(plano[i + 1])\n"
    "    if impressao ~= 'giro' then\n"
    "      if giro - origem <= distancia then\n"
    "        vistas[impressao] = origem\n"
    "      elseif distancia > 0 then\n"
    "        redis.call('HDEL', KEYS[2], impressao)\n"
    "      end\n"
    "    end\n"
    "  end\n"
    "  for i = 2, #ARGV do\n"
    "    local origem = vistas[ARGV[i]]\n"
    "    if not origem then\n"
    "      redis.call('HSET', KEYS[2], ARGV[i], giro)\n"
    "      vistas[ARGV[i]] = giro\n"
    "    end\n"
    "    resposta[i] = origem or 0\n"
    "  end\n"
    "end\n"
    "if prazo >= 0 then\n"
    "  redis.call('PEXPIRE', KEYS[2], prazo)\n"
    "end\n"
    "return resposta\n"
)

_LUA_ESQUECER_ENTREGAS = (
    "for _, campo in ipairs(redis.call('HKEYS', KEYS[1])) do\n"
    "  if campo ~= 'giro' then\n"
    "    redis.call('HDEL', KEYS[1], campo)\n"
    "  end\n"
    "end\n"
    "return 1\n"
)

# KEYS[1] é o vínculo: sem ele a sessão acabou, e a leitura não a recria.
_LUA_ACUMULAR_LEITURA = (
    "if redis.call('EXISTS', KEYS[1]) == 0 then\n"
    "  return nil\n"
    "end\n"
    "local campo, digest = ARGV[1], ARGV[2]\n"
    "local total = tonumber(ARGV[3])\n"
    "local reiniciado = 0\n"
    "local atual = redis.call('HGET', KEYS[2], campo)\n"
    "local sep = atual and string.find(atual, '|', 1, true)\n"
    "if sep then\n"
    "  if string.sub(atual, 1, sep - 1) == digest then\n"
    "    total = total + (tonumber(string.sub(atual, sep + 1)) or 0)\n"
    "  else\n"
    "    reiniciado = 1\n"
    "  end\n"
    "end\n"
    "redis.call('HSET', KEYS[2], campo, digest .. '|' .. string.format('%.0f', total))\n"
    "redis.call('EXPIRE', KEYS[2], tonumber(ARGV[4]))\n"
    "return {total, reiniciado}\n"
)

# KEYS: dono do prazo (vínculo ou subsessão) e retornos. Os retornos vencem com o dono, sem estendê-lo.
_LUA_GUARDAR_RETORNO = (
    "local prazo = redis.call('PTTL', KEYS[1])\n"
    "if prazo == -2 or redis.call('HGET', KEYS[1], 'revogado') == '1' then\n"
    "  return nil\n"
    "end\n"
    "local numero = redis.call('HINCRBY', KEYS[2], 'ultimo', 1)\n"
    "redis.call('HSET', KEYS[2], numero .. ':registro', ARGV[1])\n"
    "if ARGV[2] then\n"
    "  redis.call('HSET', KEYS[2], numero .. ':texto', ARGV[2])\n"
    "end\n"
    "if prazo >= 0 then\n"
    "  redis.call('PEXPIRE', KEYS[2], prazo)\n"
    "end\n"
    "return numero\n"
)

_LUA_TROCAR_ESTADO = (
    "local cur = tonumber(redis.call('HGET', KEYS[1], 'revisao') or '0') or 0\n"
    "local esp = tonumber(ARGV[1])\n"
    "if cur ~= esp then\n"
    "  return nil\n"
    "end\n"
    "local nova = cur + 1\n"
    "local ttl = tonumber(ARGV[2])\n"
    "local args = {'revisao', tostring(nova)}\n"
    "for i = 3, #ARGV, 2 do\n"
    "  table.insert(args, ARGV[i])\n"
    "  table.insert(args, ARGV[i + 1])\n"
    "end\n"
    "redis.call('HSET', KEYS[1], unpack(args))\n"
    "if ttl and ttl > 0 then\n"
    "  redis.call('EXPIRE', KEYS[1], ttl)\n"
    "end\n"
    "return nova\n"
)

_LUA_TROCAR_ROTEIRO = (
    "local cur = tonumber(redis.call('HGET', KEYS[1], 'revisao') or '0') or 0\n"
    "local esp = tonumber(ARGV[1])\n"
    "if cur ~= esp then\n"
    "  return nil\n"
    "end\n"
    "local nova = cur + 1\n"
    "local ttl = tonumber(ARGV[2])\n"
    "local delta_json = ARGV[3]\n"
    "local args = {'revisao', tostring(nova)}\n"
    "for i = 4, #ARGV, 2 do\n"
    "  table.insert(args, ARGV[i])\n"
    "  table.insert(args, ARGV[i + 1])\n"
    "end\n"
    "if delta_json and delta_json ~= '' then\n"
    "  local bruto = redis.call('HGET', KEYS[1], 'deltas')\n"
    "  local lista = {}\n"
    "  if bruto and bruto ~= '' then\n"
    "    local ok, dec = pcall(cjson.decode, bruto)\n"
    "    if ok and type(dec) == 'table' then\n"
    "      lista = dec\n"
    "    end\n"
    "  end\n"
    "  local ok_d, item = pcall(cjson.decode, delta_json)\n"
    "  if ok_d and type(item) == 'table' then\n"
    "    item['revisao'] = nova\n"
    "    table.insert(lista, item)\n"
    "    while #lista > 10 do\n"
    "      table.remove(lista, 1)\n"
    "    end\n"
    "    table.insert(args, 'deltas')\n"
    "    table.insert(args, cjson.encode(lista))\n"
    "  end\n"
    "end\n"
    "redis.call('HSET', KEYS[1], unpack(args))\n"
    "if ttl and ttl > 0 then\n"
    "  redis.call('EXPIRE', KEYS[1], ttl)\n"
    "end\n"
    "return nova\n"
)


class ErroValkey(RuntimeError):
    """Falha de comunicação ou protocolo com o Valkey."""


class EntregaRegistrada(NamedTuple):
    """Número da chamada e, para cada impressão pedida, o da chamada que já a entregou.

    Sem sessão viva, `giro` é `None`. A impressão pedida duas vezes aponta a própria chamada.
    """

    giro: int | None
    referencias: tuple[int | None, ...]


class RetornoGuardado(NamedTuple):
    """Registro do retorno guardado e o texto dele, ou `None` quando o conteúdo não é texto."""

    registro: dict[str, Any]
    texto: str | None


def chave_sessao(sessao_id: str) -> str:
    """Chave legada `sessao:<id>` usada apenas em leitura de transição e limpeza."""
    return f"sessao:{sessao_id}"


def chave_vinculo_sessao(sessao_id: str) -> str:
    """Chave canônica da parte `vinculo` (`sessao:{<id>}:vinculo`)."""
    return f"sessao:{{{sessao_id}}}:vinculo"


def chave_chapeu_sessao(sessao_id: str) -> str:
    """Chave canônica da parte `chapeu` (`sessao:{<id>}:chapeu`)."""
    return f"sessao:{{{sessao_id}}}:chapeu"


def chave_estado_sessao(sessao_id: str) -> str:
    """Chave canônica da parte `estado` (`sessao:{<id>}:estado`)."""
    return f"sessao:{{{sessao_id}}}:estado"


def chave_roteiro_sessao(sessao_id: str) -> str:
    """Chave canônica da parte `roteiro` (`sessao:{<id>}:roteiro`)."""
    return f"sessao:{{{sessao_id}}}:roteiro"


def chave_giros_sessao(sessao_id: str) -> str:
    """Chave canônica da parte `giros` (`sessao:{<id>}:giros`)."""
    return f"sessao:{{{sessao_id}}}:giros"


def chave_entregas_sessao(sessao_id: str) -> str:
    """Chave canônica da parte `entregas` (`sessao:{<id>}:entregas`)."""
    return f"sessao:{{{sessao_id}}}:entregas"


def chave_leituras_sessao(sessao_id: str) -> str:
    """Chave canônica da parte `leituras` (`sessao:{<id>}:leituras`)."""
    return f"sessao:{{{sessao_id}}}:leituras"


def chave_retornos_sessao(sessao_id: str) -> str:
    """Chave canônica da parte `retornos` (`sessao:{<id>}:retornos`)."""
    return f"sessao:{{{sessao_id}}}:retornos"


def chave_resultado_chamada(chamada_id: str) -> str:
    """Chave do resultado de uma chamada (`porta:resultado:<id>`), fora das chaves da sessão."""
    return f"porta:resultado:{chamada_id}"


def chave_lousa(sessao_id: str, entidade: str) -> str:
    """Chave legada sob `lousa:{<id>}:*`, usada apenas para limpeza e leitura de transição."""
    return f"lousa:{{{sessao_id}}}:{entidade}"


def chaves_sessao_canonicas(sessao_id: str) -> tuple[str, ...]:
    """As oito chaves canônicas da sessão viva sob o prazo único de 48 horas."""
    return (
        chave_vinculo_sessao(sessao_id),
        chave_roteiro_sessao(sessao_id),
        chave_chapeu_sessao(sessao_id),
        chave_estado_sessao(sessao_id),
        chave_giros_sessao(sessao_id),
        chave_entregas_sessao(sessao_id),
        chave_leituras_sessao(sessao_id),
        chave_retornos_sessao(sessao_id),
    )


def chaves_sessao_limpeza(sessao_id: str) -> tuple[str, ...]:
    """Todas as chaves de sessão (canônicas e legadas) removidas no encerramento."""
    return (
        *chaves_sessao_canonicas(sessao_id),
        chave_sessao(sessao_id),
        *(chave_lousa(sessao_id, entidade) for entidade in _ENTIDADES_LEGADAS_LIMPEZA),
    )


def _agora_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _prazo_efetivo(ttl_s: int | None = None) -> int:
    if ttl_s is not None and int(ttl_s) > 0:
        return int(ttl_s)
    return TTL_SESSAO_S


def _validar_inteiro_orcamento(valor: Any, nome: str) -> int:
    if isinstance(valor, bool) or not isinstance(valor, int):
        raise ValueError(f"{nome} deve ser inteiro, recebido {type(valor).__name__}")
    return valor


def _validar_parametros_acumulo(
    delta_tokens: int, limiar_aviso: int, limiar_catraca: int
) -> tuple[int, int, int]:
    delta = _validar_inteiro_orcamento(delta_tokens, "delta_tokens")
    aviso = _validar_inteiro_orcamento(limiar_aviso, "limiar_aviso")
    catraca = _validar_inteiro_orcamento(limiar_catraca, "limiar_catraca")
    if delta < 0:
        raise ValueError(f"delta_tokens não pode ser negativo ({delta})")
    if aviso <= 0 or catraca <= 0:
        raise ValueError("limiares de orçamento devem ser positivos")
    if aviso >= catraca:
        raise ValueError(f"limiar_aviso ({aviso}) deve ser menor que limiar_catraca ({catraca})")
    return delta, aviso, catraca


def _preparar_chamada_acumulo(
    sessao_id: str,
    delta_tokens: int,
    limiar_aviso: int,
    limiar_catraca: int,
    ttl_s: int | None,
) -> tuple[str, int, int, int, int]:
    sid = str(sessao_id or "").strip()
    if not sid:
        raise ValueError("sessao_id não pode ser vazio")
    delta, aviso, catraca = _validar_parametros_acumulo(delta_tokens, limiar_aviso, limiar_catraca)
    return sid, delta, aviso, catraca, _prazo_efetivo(ttl_s)


def _calcular_estagio_orcamento(total: int, limiar_aviso: int, limiar_catraca: int) -> str:
    if total >= limiar_catraca:
        return "catraca"
    if total >= limiar_aviso:
        return "aviso"
    return "normal"


def _preparar_registro_giro(
    sessao_id: str, giro: int, registro: Mapping[str, Any]
) -> tuple[str, str, str]:
    sid = str(sessao_id or "").strip()
    if not sid:
        raise ValueError("sessao_id não pode ser vazio")
    if isinstance(giro, bool) or not isinstance(giro, int) or giro <= 0:
        raise ValueError(f"giro deve ser inteiro positivo, recebido {giro!r}")
    return sid, str(giro), json.dumps(dict(registro), ensure_ascii=False)


def _exigir_sessao_id(sessao_id: str) -> str:
    sid = str(sessao_id or "").strip()
    if not sid:
        raise ValueError("sessao_id não pode ser vazio")
    return sid


def _comparar_em_memoria(
    entregas: dict[str, int], impressoes: Sequence[str], giro: int, distancia: int
) -> tuple[int | None, ...]:
    """Faz sobre o dicionário a mesma comparação do roteiro `_LUA_REGISTRAR_ENTREGA`."""
    if impressoes and distancia > 0:
        vencidas = [
            impressao
            for impressao, origem in entregas.items()
            if impressao != _CAMPO_GIRO and giro - origem > distancia
        ]
        for impressao in vencidas:
            del entregas[impressao]
    referencias: list[int | None] = []
    for impressao in impressoes:
        origem = entregas.get(impressao)
        if origem is None or giro - origem > distancia:
            entregas[impressao] = giro
            origem = None
        referencias.append(origem)
    return tuple(referencias)


def _ordenar_giros(bruto: Mapping[str, str]) -> dict[int, dict[str, Any]]:
    saida: dict[int, dict[str, Any]] = {}
    for campo in sorted((c for c in bruto if c.isdigit()), key=int):
        registro = _carregar_json_dict(bruto[campo])
        if registro is not None:
            saida[int(campo)] = registro
    return saida


def normalizar_conceitos_citados(bruto: Any) -> list[dict[str, str]]:
    """Normaliza e deduplica pares `{codigo, nome}` das citações de conceito do chapéu."""
    if bruto is None or isinstance(bruto, (str, bytes)) or not isinstance(bruto, Iterable):
        return []
    saida: list[dict[str, str]] = []
    vistos: set[str] = set()
    for item in bruto:
        if not isinstance(item, Mapping):
            continue
        codigo = str(item.get("codigo") or "").strip()
        nome = str(item.get("nome") or item.get("nome-preferido") or "").strip()
        if not codigo or not nome or codigo in vistos:
            continue
        vistos.add(codigo)
        saida.append({"codigo": codigo, "nome": nome})
    return saida


def _normalizar_copia_chapeu(copia: Mapping[str, Any]) -> dict[str, Any]:
    citados = normalizar_conceitos_citados(copia.get("conceitos_citados"))
    conceitos = [str(x).strip() for x in (copia.get("conceitos") or ()) if str(x).strip()]
    if not conceitos and citados:
        conceitos = [item["nome"] for item in citados]
    return {
        "chapeu": str(copia.get("chapeu") or "").strip(),
        "conceitos": conceitos,
        "conceitos_citados": citados,
        "versao_ficha": str(copia.get("versao_ficha") or "").strip(),
    }


def _carregar_json_dict(bruto: Any) -> dict[str, Any] | None:
    if not bruto:
        return None
    texto = str(bruto)
    try:
        dec = json.loads(texto)
    except ValueError as exc:
        raise ErroValkey(f"registro JSON corrompido na sessão: {exc}") from exc
    return dec if isinstance(dec, dict) else None


def _carregar_lista_deltas(bruto: str | None) -> list[dict[str, Any]]:
    if not bruto:
        return []
    try:
        dec = json.loads(bruto)
    except ValueError as exc:
        raise ErroValkey(f"lista de deltas ilegível no roteiro: {exc}") from exc
    return [item for item in dec if isinstance(item, dict)] if isinstance(dec, list) else []


def _serializar_campos_estado(campos: Mapping[str, Any]) -> dict[str, str]:
    saida: dict[str, str] = {}
    for chave, valor in campos.items():
        nome = str(chave)
        if nome == "revisao":
            continue
        saida[nome] = json.dumps(valor, ensure_ascii=False)
    return saida


def _desserializar_estado(bruto: Mapping[str, str]) -> dict[str, Any]:
    saida: dict[str, Any] = {}
    for chave, valor in bruto.items():
        if chave == "revisao":
            saida["revisao"] = int(valor) if str(valor).strip().lstrip("-").isdigit() else 0
            continue
        saida[chave] = _decodificar_campo_json(valor)
    saida.setdefault("revisao", 0)
    for campo in _CAMPOS_ESTADO_JSON:
        saida.setdefault(campo, [] if campo in ("pilha", "sinais") else None)
    return saida


def _decodificar_campo_json(valor: str) -> Any:
    if not valor:
        return valor
    try:
        return json.loads(valor)
    except ValueError:
        return valor


def _serializar_campos_roteiro(campos: Mapping[str, Any]) -> dict[str, str]:
    saida: dict[str, str] = {}
    for chave, valor in campos.items():
        nome = str(chave)
        if nome in ("revisao", "deltas"):
            continue
        saida[nome] = json.dumps(valor, ensure_ascii=False)
    return saida


def _desserializar_roteiro(bruto: Mapping[str, str]) -> dict[str, Any]:
    saida: dict[str, Any] = {}
    for chave, valor in bruto.items():
        if chave == "revisao":
            saida["revisao"] = int(valor) if str(valor).strip().lstrip("-").isdigit() else 1
            continue
        saida[chave] = _decodificar_campo_json(valor)
    saida.setdefault("pecas", {})
    saida.setdefault("chapeu", "")
    saida.setdefault("cultura_omitida", False)
    saida.setdefault("carimbo", "")
    saida.setdefault("revisao", 1)
    saida.setdefault("deltas", [])
    saida.setdefault("postura", {})
    saida.setdefault("cenario", {})
    for campo_dict in ("pecas", "postura", "cenario"):
        if not isinstance(saida.get(campo_dict), dict):
            saida[campo_dict] = {}
    if not isinstance(saida.get("deltas"), list):
        saida["deltas"] = []
    if not isinstance(saida.get("cultura_omitida"), bool):
        saida["cultura_omitida"] = str(saida.get("cultura_omitida") or "").lower() == "true"
    return saida


def _preparar_hash_roteiro(
    roteiro: Mapping[str, Any], sessao: Mapping[str, Any]
) -> dict[str, str]:
    pecas_brutas = roteiro.get("pecas")
    pecas: dict[str, str] = {}
    if isinstance(pecas_brutas, Mapping):
        for k, v in pecas_brutas.items():
            if k != "chapeu" and v is not None:
                pecas[str(k)] = str(v)
    else:
        for parte in roteiro.get("partes") or ():
            if isinstance(parte, Mapping) and parte.get("parte") and parte.get("conteudo"):
                nome_p = str(parte["parte"])
                if nome_p != "chapeu":
                    pecas[nome_p] = str(parte["conteudo"])

    chapeu_val = (
        str(roteiro.get("chapeu") or "").strip()
        if "chapeu" in roteiro
        else str(sessao.get("chapeu") or "").strip()
    )
    cultura_omitida = bool(roteiro.get("cultura_omitida", False))
    carimbo_val = (
        str(roteiro.get("carimbo") or "").strip()
        if "carimbo" in roteiro
        else str(sessao.get("carimbo_vigente") or "").strip()
    )
    postura_val = dict(roteiro["postura"]) if isinstance(roteiro.get("postura"), Mapping) else {}
    cenario_val = dict(roteiro["cenario"]) if isinstance(roteiro.get("cenario"), Mapping) else {}

    campos: dict[str, Any] = {
        "pecas": pecas,
        "chapeu": chapeu_val,
        "cultura_omitida": cultura_omitida,
        "carimbo": carimbo_val,
        "postura": postura_val,
        "cenario": cenario_val,
    }
    if roteiro.get("suprime_postura"):
        campos["suprime_postura"] = roteiro["suprime_postura"]

    serializados = _serializar_campos_roteiro(campos)
    serializados["revisao"] = "1"
    serializados["deltas"] = "[]"
    return serializados


def _normalizar_delta(delta: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(delta, Mapping):
        return None
    return {
        "campo": str(delta.get("campo") or "").strip(),
        "texto": str(delta.get("texto") or ""),
        "hora": str(delta.get("hora") or _agora_iso()),
    }


def serializar_valor_hash(valor: Any) -> str:
    if isinstance(valor, bool):
        return "true" if valor else "false"
    if isinstance(valor, (dict, list)):
        return json.dumps(valor, ensure_ascii=False)
    return str(valor)


def serializar_campos_hash(campos: Mapping[str, Any]) -> dict[str, str]:
    saida: dict[str, str] = {}
    for chave, valor in campos.items():
        if valor is None:
            continue
        saida[str(chave)] = serializar_valor_hash(valor)
    return saida


def desserializar_valor_hash(campo: str, valor: str) -> Any:
    if campo in _CAMPOS_BOOL:
        if valor == "true":
            return True
        if valor == "false":
            return False
    if valor.startswith(("{", "[")):
        return _decodificar_campo_json(valor)
    return valor


def desserializar_hash_sessao(bruto: Mapping[str, str]) -> dict[str, Any]:
    return {k: desserializar_valor_hash(k, v) for k, v in bruto.items()}


def _codificar_comandos(comandos: Sequence[Sequence[Any]]) -> bytes:
    partes_total: list[bytes] = []
    for comando in comandos:
        itens = [p if isinstance(p, bytes) else str(p).encode("utf-8") for p in comando]
        partes_total.append(f"*{len(itens)}\r\n".encode("ascii"))
        for item in itens:
            partes_total.append(f"${len(item)}\r\n".encode("ascii"))
            partes_total.append(item)
            partes_total.append(b"\r\n")
    return b"".join(partes_total)


def _ler_resposta_resp(leitor: Any) -> Any:
    linha = leitor.readline()
    if not linha.endswith(b"\r\n"):
        raise ErroValkey("resposta RESP2 cortada")
    tipo, resto = linha[:1], linha[1:-2]
    if tipo == b"+":
        return resto.decode("utf-8", errors="replace")
    if tipo == b"-":
        raise ErroValkey(resto.decode("utf-8", errors="replace"))
    if tipo == b":":
        return int(resto)
    if tipo == b"$":
        n = int(resto)
        if n < 0:
            return None
        dado = leitor.read(n + 2)
        if len(dado) < n + 2:
            raise ErroValkey("bulk string RESP2 incompleta")
        return dado[:-2].decode("utf-8", errors="replace")
    if tipo == b"*":
        n = int(resto)
        if n < 0:
            return None
        return [_ler_resposta_resp(leitor) for _ in range(n)]
    raise ErroValkey(f"tipo RESP2 desconhecido: {linha[:20]!r}")


class _ConexaoRESP2:
    """Par socket + buffer de leitura mantido aberto no pool."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.leitor = sock.makefile("rb")

    def enviar_e_ler(self, comandos: Sequence[Sequence[Any]]) -> list[Any]:
        carga = _codificar_comandos(comandos)
        self.sock.sendall(carga)
        return [_ler_resposta_resp(self.leitor) for _ in comandos]

    def fechar(self) -> None:
        try:
            self.leitor.close()
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class PoolRESP2:
    """Pool thread-safe de conexões RESP2 em stdlib (`queue.LifoQueue`)."""

    def __init__(  # noqa: PLR0913 — parâmetros de conexão e fábrica de socket injetável
        self,
        host: str = "127.0.0.1",
        porta: int = 6380,
        *,
        max_conexoes: int = 8,
        timeout_s: float = 2.0,
        senha: str | None = None,
        usuario: str = "default",
        fabrica_socket: Callable[[tuple[str, int], float], socket.socket] | None = None,
    ) -> None:
        self.host = host
        self.porta = int(porta)
        self.timeout_s = float(timeout_s)
        self._senha = senha
        self._usuario = usuario
        self._fabrica = fabrica_socket or (
            lambda addr, t: socket.create_connection(addr, timeout=t)
        )
        self._pool: queue.LifoQueue[_ConexaoRESP2] = queue.LifoQueue(maxsize=max(1, max_conexoes))
        self._lock = threading.Lock()
        self._conexoes_abertas = 0

    @property
    def conexoes_abertas(self) -> int:
        with self._lock:
            return self._conexoes_abertas

    def _abrir_conexao(self) -> _ConexaoRESP2:
        try:
            sock = self._fabrica((self.host, self.porta), self.timeout_s)
            sock.settimeout(self.timeout_s)
        except OSError as exc:
            raise ErroValkey(f"Valkey {self.host}:{self.porta}: {exc}") from exc
        conn = _ConexaoRESP2(sock)
        if self._senha:
            try:
                conn.enviar_e_ler([("AUTH", self._usuario, self._senha)])
            except (OSError, ErroValkey) as exc:
                conn.fechar()
                msg = str(exc).replace(self._senha, "[redigido]")
                raise ErroValkey(
                    f"Valkey {self.host}:{self.porta}: falha no AUTH: {msg}"
                ) from exc
        with self._lock:
            self._conexoes_abertas += 1
        return conn

    def _emprestar(self) -> tuple[_ConexaoRESP2, bool]:
        try:
            return self._pool.get_nowait(), True
        except queue.Empty:
            return self._abrir_conexao(), False

    def _devolver(self, conn: _ConexaoRESP2) -> None:
        try:
            self._pool.put_nowait(conn)
        except queue.Full:
            conn.fechar()

    def executar(
        self, comandos: Sequence[Sequence[Any]], *, repetir_apos_timeout: bool = True
    ) -> list[Any]:
        """Envia os comandos numa ida só e repete uma vez se a conexão do pool caiu.

        No timeout o servidor pode já ter executado: quem soma passa `repetir_apos_timeout=False`.
        """
        if not comandos:
            return []
        conn, reutilizada = self._emprestar()
        try:
            respostas = conn.enviar_e_ler(comandos)
        except (OSError, ErroValkey) as exc:
            conn.fechar()
            conexao_cortada = isinstance(exc, ErroValkey) and (
                "cortada" in str(exc) or "incompleta" in str(exc)
            )
            pode_repetir = repetir_apos_timeout or not isinstance(exc, TimeoutError)
            if reutilizada and pode_repetir and (
                not isinstance(exc, ErroValkey) or conexao_cortada
            ):
                conn_nova = self._abrir_conexao()
                try:
                    respostas = conn_nova.enviar_e_ler(comandos)
                except (OSError, ErroValkey) as exc2:
                    conn_nova.fechar()
                    raise ErroValkey(f"Valkey {self.host}:{self.porta}: {exc2}") from exc2
                self._devolver(conn_nova)
                return respostas
            if isinstance(exc, ErroValkey):
                raise
            raise ErroValkey(f"Valkey {self.host}:{self.porta}: {exc}") from exc
        self._devolver(conn)
        return respostas

    def fechar(self) -> None:
        while True:
            try:
                conn = self._pool.get_nowait()
            except queue.Empty:
                break
            conn.fechar()


def registrar_entrega_em(
    pool: PoolRESP2, chaves: Sequence[str], impressoes: Sequence[str], *, distancia: int
) -> EntregaRegistrada:
    """Soma uma chamada e compara as impressões nas chaves dadas, numa ida só.

    `chaves` traz o dono do prazo, as entregas e, se houver, os giros. A subsessão passa as dela.
    """
    resp = pool.executar(
        [("EVAL", _LUA_REGISTRAR_ENTREGA, len(chaves), *chaves, distancia, *impressoes)],
        repetir_apos_timeout=False,
    )[0]
    if resp is None:
        return EntregaRegistrada(None, (None,) * len(impressoes))
    if not isinstance(resp, list) or len(resp) != len(impressoes) + 1:
        raise ErroValkey(f"resposta inesperada ao registrar entrega: {resp!r}")
    giro, *origens = resp
    return EntregaRegistrada(giro, tuple(origem or None for origem in origens))


def esquecer_entregas_em(pool: PoolRESP2, chave_entregas: str) -> None:
    """Apaga as impressões digitais da chave dada e mantém o número da última chamada."""
    pool.executar([("EVAL", _LUA_ESQUECER_ENTREGAS, 1, chave_entregas)])


def guardar_retorno_em(
    pool: PoolRESP2, chaves: Sequence[str], registro: Mapping[str, Any], texto: str | None
) -> int | None:
    """Numera e guarda um retorno na chave dada; sem o dono do prazo vivo, devolve `None`.

    `chaves` traz o dono do prazo e os retornos. O texto vai comprimido, porque a memória é a mesma
    da lousa, e em base64, porque o cliente lê toda resposta como UTF-8.
    """
    comando: list[Any] = [
        "EVAL", _LUA_GUARDAR_RETORNO, 2, *chaves, json.dumps(dict(registro), ensure_ascii=False)
    ]
    if texto is not None:
        comando.append(base64.b64encode(zlib.compress(texto.encode("utf-8", "replace"))))
    numero = pool.executar([comando], repetir_apos_timeout=False)[0]
    if numero is None:
        return None
    if not isinstance(numero, int):
        raise ErroValkey(f"resposta inesperada ao guardar retorno: {numero!r}")
    return numero


def ler_retorno_em(pool: PoolRESP2, chave_retornos: str, numero: int) -> RetornoGuardado | None:
    """Lê o retorno guardado sob o número na chave dada, ou `None` quando ela não o tem."""
    registro_bruto, texto_bruto = pool.executar(
        [("HMGET", chave_retornos, f"{int(numero)}:registro", f"{int(numero)}:texto")]
    )[0]
    registro = _carregar_json_dict(registro_bruto)
    if registro is None:
        return None
    if texto_bruto is None:
        return RetornoGuardado(registro, None)
    try:
        texto = zlib.decompress(base64.b64decode(texto_bruto, validate=True)).decode("utf-8")
    except (binascii.Error, zlib.error, ValueError) as exc:
        raise ErroValkey(f"retorno guardado ilegível na sessão: {exc}") from exc
    return RetornoGuardado(registro, texto)


def guardar_resultado_chamada_em(
    pool: PoolRESP2, chamada_id: str, resultado: Mapping[str, Any]
) -> None:
    """Guarda em JSON o resultado da chamada, pelo mesmo prazo da sessão."""
    carga = json.dumps(dict(resultado), ensure_ascii=False)
    pool.executar([("SET", chave_resultado_chamada(chamada_id), carga, "EX", TTL_SESSAO_S)])


def ler_resultado_chamada_em(pool: PoolRESP2, chamada_id: str) -> str | None:
    """Lê o resultado em JSON, sem decodificar, ou `None` quando a chamada não o guardou."""
    return pool.executar([("GET", chave_resultado_chamada(chamada_id))])[0]


@runtime_checkable
class RepositorioSessao(Protocol):
    """Contrato único de leitura e escrita por parte da sessão na memória de trabalho."""

    def ler_sessao(self, sessao_id: str) -> dict[str, Any] | None: ...
    def ler_campo(self, sessao_id: str, campo: str) -> Any: ...
    def gravar_campos(
        self, sessao_id: str, campos: dict[str, Any], *, ttl_s: int | None = None
    ) -> None: ...
    def gravar_campo(
        self, sessao_id: str, campo: str, valor: Any, *, ttl_s: int | None = None
    ) -> None: ...
    def gravar_roteiro_e_sessao(self, sessao_id: str, roteiro: dict[str, Any], sessao: dict[str, Any], *, ttl_s: int = TTL_SESSAO_S) -> None: ...
    def ler_roteiro(self, sessao_id: str) -> dict[str, Any] | None: ...
    def trocar_roteiro(self, sessao_id: str, revisao_lida: int, mudancas: Mapping[str, Any], delta: Mapping[str, Any] | None = None, *, ttl_s: int | None = None) -> int | None: ...
    def gravar_copia_chapeu(self, sessao_id: str, copia: dict[str, Any], *, ttl_s: int = TTL_SESSAO_S) -> None: ...
    def ler_estado(self, sessao_id: str) -> dict[str, Any] | None: ...
    def trocar_estado(self, sessao_id: str, revisao_lida: int, campos: Mapping[str, Any], *, ttl_s: int | None = None) -> int | None: ...
    def acumular_tokens_sessao(
        self,
        sessao_id: str,
        delta_tokens: int,
        *,
        limiar_aviso: int = _LIMIAR_AVISO_PADRAO,
        limiar_catraca: int = _LIMIAR_CATRACA_PADRAO,
        ttl_s: int | None = None,
    ) -> dict[str, Any] | None: ...
    def marcar_sangria_sessao(
        self, sessao_id: str, *, gravada: bool = True, ttl_s: int | None = None
    ) -> bool: ...
    def marcar_postura_suspensa(
        self,
        sessao_id: str,
        processo: str,
        *,
        hora: str | None = None,
        ttl_s: int | None = None,
    ) -> None: ...
    def retirar_postura_suspensa(self, sessao_id: str) -> None: ...
    def ler_postura_suspensa(self, sessao_id: str) -> dict[str, Any] | None: ...
    def gravar_giro(
        self,
        sessao_id: str,
        giro: int,
        registro: Mapping[str, Any],
        *,
        ttl_s: int | None = None,
    ) -> bool: ...
    def ler_giro(self, sessao_id: str, giro: int) -> dict[str, Any] | None: ...
    def ler_giros(self, sessao_id: str) -> dict[int, dict[str, Any]]: ...
    def registrar_entrega(
        self,
        sessao_id: str,
        impressoes: Sequence[str],
        *,
        distancia: int,
        comparar: bool = True,
    ) -> EntregaRegistrada: ...
    def numerar(self, sessao_id: str) -> int | None: ...
    def esquecer(self, sessao_id: str) -> None: ...
    def acumular_leitura(
        self,
        sessao_id: str,
        alvo: str,
        delta_bytes: int,
        *,
        digest: str = "",
        ttl_s: int | None = None,
    ) -> tuple[int, bool] | None: ...
    def guardar_retorno(
        self, sessao_id: str, registro: Mapping[str, Any], texto: str | None = None
    ) -> int | None: ...
    def ler_retorno(self, sessao_id: str, numero: int) -> RetornoGuardado | None: ...
    def limpar_sessao(self, sessao_id: str) -> bool: ...
    def ttl_sessao(self, sessao_id: str) -> int: ...
    def renovar_lousa(self, sessao_id: str) -> int: ...


class _OperacoesComunsSessao:
    """Lógica compartilhada de alto nível entre os repositórios Valkey e em memória."""

    def gravar_campos(
        self, sessao_id: str, campos: dict[str, Any], *, ttl_s: int | None = None
    ) -> None:
        raise NotImplementedError

    def ler_roteiro(self, sessao_id: str) -> dict[str, Any] | None:
        raise NotImplementedError

    def trocar_roteiro(
        self, sessao_id: str, revisao_lida: int, mudancas: Mapping[str, Any], delta: Mapping[str, Any] | None = None, *, ttl_s: int | None = None
    ) -> int | None:
        raise NotImplementedError

    def registrar_entrega(
        self,
        sessao_id: str,
        impressoes: Sequence[str],
        *,
        distancia: int,
        comparar: bool = True,
    ) -> EntregaRegistrada:
        """Soma uma chamada e diz qual já entregou cada impressão, até `distancia` chamadas atrás.

        A impressão nova ou vencida passa a apontar esta chamada. Com `distancia=0`, todas passam
        a apontá-la, e nenhuma outra sai. Com `comparar=False`, só soma.
        """
        if distancia < 0:
            raise ValueError(f"distancia não pode ser negativa ({distancia})")
        alvos = tuple(impressoes) if comparar else ()
        return self._somar_e_comparar(_exigir_sessao_id(sessao_id), alvos, distancia)

    def numerar(self, sessao_id: str) -> int | None:
        """Soma uma chamada que não passa pela comparação; sem sessão viva, devolve `None`."""
        return self._somar_e_comparar(_exigir_sessao_id(sessao_id), (), 0).giro

    def acumular_leitura(
        self,
        sessao_id: str,
        alvo: str,
        delta_bytes: int,
        *,
        digest: str = "",
        ttl_s: int | None = None,
    ) -> tuple[int, bool] | None:
        """Soma os bytes lidos de um alvo e diz se a conta recomeçou, por o conteúdo ter mudado.

        Sem sessão viva, devolve `None`.
        """
        sid = _exigir_sessao_id(sessao_id)
        campo = hashlib.sha256(alvo.encode("utf-8")).hexdigest()[:24]
        return self._somar_leitura(
            sid, campo, digest.replace("|", "").strip(), int(delta_bytes), _prazo_efetivo(ttl_s)
        )

    def _somar_leitura(
        self, sid: str, campo: str, digest: str, delta: int, prazo: int
    ) -> tuple[int, bool] | None:
        raise NotImplementedError

    def _somar_e_comparar(
        self, sid: str, impressoes: tuple[str, ...], distancia: int
    ) -> EntregaRegistrada:
        raise NotImplementedError

    def gravar_campo(
        self, sessao_id: str, campo: str, valor: Any, *, ttl_s: int | None = None
    ) -> None:
        self.gravar_campos(sessao_id, {campo: valor}, ttl_s=ttl_s)

    def marcar_postura_suspensa(
        self,
        sessao_id: str,
        processo: str,
        *,
        hora: str | None = None,
        ttl_s: int | None = None,
    ) -> None:
        """Grava `suprime_postura` em `sessao:{<id>}:roteiro` somando revisão e delta (48h)."""
        proc_limpo = str(processo).strip()
        hora_ef = str(hora or _agora_iso())
        carga = {"processo": proc_limpo, "hora": hora_ef}
        delta = {
            "campo": "suprime_postura",
            "texto": f"POSTURA SUSPENSA: o processo {proc_limpo} suprime a postura enquanto dura.",
            "hora": hora_ef,
        }
        for _ in range(_MAX_TENTATIVAS_CAS):
            rot = self.ler_roteiro(sessao_id)
            rev_lida = int(rot.get("revisao") or 0) if rot is not None else 0
            nova = self.trocar_roteiro(
                sessao_id, rev_lida, {"suprime_postura": carga}, delta=delta, ttl_s=ttl_s
            )
            if nova is not None:
                return
        raise ErroValkey("revisao-em-disputa ao marcar postura suspensa")

    def retirar_postura_suspensa(self, sessao_id: str) -> None:
        """Remove `suprime_postura` de `sessao:{<id>}:roteiro` somando revisão e delta (48h)."""
        hora_ef = _agora_iso()
        for _ in range(_MAX_TENTATIVAS_CAS):
            rot = self.ler_roteiro(sessao_id)
            if rot is None:
                return
            rev_lida = int(rot.get("revisao") or 0)
            pecas = rot.get("pecas") if isinstance(rot.get("pecas"), Mapping) else {}
            postura_txt = str(pecas.get("postura") or "").strip()
            texto_delta = (
                f"POSTURA RESTAURADA\n{postura_txt}"
                if postura_txt
                else "POSTURA RESTAURADA: a suspensão de postura foi encerrada."
            )
            delta = {
                "campo": "suprime_postura",
                "texto": texto_delta,
                "hora": hora_ef,
            }
            nova = self.trocar_roteiro(
                sessao_id, rev_lida, {"suprime_postura": None}, delta=delta
            )
            if nova is not None:
                return
        raise ErroValkey("revisao-em-disputa ao retirar postura suspensa")


def _pares_hash(mapa: Mapping[str, str]) -> list[str]:
    pares: list[str] = []
    for k, v in mapa.items():
        pares.append(k)
        pares.append(v)
    return pares


class RepositorioSessaoValkey(_OperacoesComunsSessao):
    """Armazena as oito partes `sessao:{<id>}:<parte>` no Valkey com prazo único de 48h."""

    def __init__(  # noqa: PLR0913 — opções de conexão ou pool injetado
        self,
        host: str | None = None,
        porta: int | None = None,
        *,
        max_conexoes: int = 8,
        timeout_s: float = 2.0,
        senha: str | None = None,
        pool: PoolRESP2 | None = None,
    ) -> None:
        self._pool = pool or PoolRESP2(
            host=host or os.environ.get("MEM_REDIS_HOST", "127.0.0.1"),
            porta=int(porta or os.environ.get("MEM_REDIS_PORT", "6380")),
            max_conexoes=max_conexoes,
            timeout_s=timeout_s,
            senha=senha,
        )

    @property
    def pool(self) -> PoolRESP2:
        return self._pool

    @property
    def conexoes_abertas(self) -> int:
        return self._pool.conexoes_abertas

    def _comandos_renovar_partes(self, sessao_id: str, prazo: int) -> list[tuple[Any, ...]]:
        return [("EXPIRE", chave, prazo) for chave in chaves_sessao_canonicas(sessao_id)]

    def ler_sessao(self, sessao_id: str) -> dict[str, Any] | None:
        plano = self._pool.executar([("HGETALL", chave_vinculo_sessao(sessao_id))])[0]
        if not plano:
            plano = self._pool.executar([("HGETALL", chave_sessao(sessao_id))])[0]
        if not plano:
            return None
        bruto = dict(zip(plano[0::2], plano[1::2], strict=False))
        return desserializar_hash_sessao(bruto)

    def ler_campo(self, sessao_id: str, campo: str) -> Any:
        valor = self._pool.executar([("HGET", chave_vinculo_sessao(sessao_id), campo)])[0]
        if valor is None:
            valor = self._pool.executar([("HGET", chave_sessao(sessao_id), campo)])[0]
        if valor is None:
            return None
        return desserializar_valor_hash(campo, str(valor))

    def gravar_campos(
        self, sessao_id: str, campos: dict[str, Any], *, ttl_s: int | None = None
    ) -> None:
        serializados = serializar_campos_hash(campos)
        if not serializados:
            return
        prazo = _prazo_efetivo(ttl_s)
        pares = _pares_hash(serializados)
        comandos: list[tuple[Any, ...]] = [
            ("HSET", chave_vinculo_sessao(sessao_id), *pares),
            *self._comandos_renovar_partes(sessao_id, prazo),
        ]
        self._pool.executar(comandos)

    def gravar_roteiro_e_sessao(
        self, sessao_id: str, roteiro: dict[str, Any], sessao: dict[str, Any], *, ttl_s: int = TTL_SESSAO_S
    ) -> None:
        """Grava o hash `sessao:{<id>}:roteiro` com prazo único de 48 horas, fora de `lousa:`."""
        prazo = _prazo_efetivo(ttl_s)
        pares = _pares_hash(_preparar_hash_roteiro(roteiro, sessao))
        chave = chave_roteiro_sessao(sessao_id)
        comandos: list[tuple[Any, ...]] = [
            ("DEL", chave),
            ("HSET", chave, *pares),
            *self._comandos_renovar_partes(sessao_id, prazo),
        ]
        self._pool.executar(comandos)

    def ler_roteiro(self, sessao_id: str) -> dict[str, Any] | None:
        """Lê o hash `sessao:{<id>}:roteiro` decodificado ou `None`."""
        plano = self._pool.executar([("HGETALL", chave_roteiro_sessao(sessao_id))])[0]
        if not plano:
            return None
        bruto = dict(zip(plano[0::2], plano[1::2], strict=False))
        return _desserializar_roteiro(bruto)

    def trocar_roteiro(
        self, sessao_id: str, revisao_lida: int, mudancas: Mapping[str, Any], delta: Mapping[str, Any] | None = None, *, ttl_s: int | None = None
    ) -> int | None:
        """Troca atômica por revisão (CAS via Lua) em `sessao:{<id>}:roteiro` com delta."""
        pares = _pares_hash(_serializar_campos_roteiro(mudancas))
        prazo = _prazo_efetivo(ttl_s)
        delta_norm = _normalizar_delta(delta)
        delta_json = json.dumps(delta_norm, ensure_ascii=False) if delta_norm is not None else ""
        resp = self._pool.executar(
            [
                (
                    "EVAL",
                    _LUA_TROCAR_ROTEIRO,
                    "1",
                    chave_roteiro_sessao(sessao_id),
                    str(int(revisao_lida)),
                    str(prazo),
                    delta_json,
                    *pares,
                )
            ]
        )[0]
        if resp is None:
            return None
        self._pool.executar(self._comandos_renovar_partes(sessao_id, prazo))
        return int(resp)

    def gravar_copia_chapeu(
        self,
        sessao_id: str,
        copia: dict[str, Any],
        *,
        ttl_s: int = TTL_SESSAO_S,
    ) -> None:
        """Grava `sessao:{<id>}:chapeu` como JSON com os quatro campos e prazo único de 48h."""
        prazo = _prazo_efetivo(ttl_s)
        carga = json.dumps(_normalizar_copia_chapeu(copia), ensure_ascii=False)
        self._pool.executar(
            [
                ("SET", chave_chapeu_sessao(sessao_id), carga, "EX", prazo),
                *self._comandos_renovar_partes(sessao_id, prazo),
            ]
        )

    def ler_copia_chapeu(self, sessao_id: str) -> dict[str, Any] | None:
        bruto = self._pool.executar([("GET", chave_chapeu_sessao(sessao_id))])[0]
        return _carregar_json_dict(bruto)

    def ler_estado(self, sessao_id: str) -> dict[str, Any] | None:
        """Lê o hash `sessao:{<id>}:estado` com foco, pilha, empate, sinais e revisao."""
        plano = self._pool.executar([("HGETALL", chave_estado_sessao(sessao_id))])[0]
        if not plano:
            return None
        bruto = dict(zip(plano[0::2], plano[1::2], strict=False))
        return _desserializar_estado(bruto)

    def trocar_estado(
        self, sessao_id: str, revisao_lida: int, campos: Mapping[str, Any], *, ttl_s: int | None = None
    ) -> int | None:
        """Troca atômica por revisão (CAS via Lua) no hash `sessao:{<id>}:estado`."""
        pares = _pares_hash(_serializar_campos_estado(campos))
        prazo = _prazo_efetivo(ttl_s)
        resp = self._pool.executar(
            [
                (
                    "EVAL",
                    _LUA_TROCAR_ESTADO,
                    "1",
                    chave_estado_sessao(sessao_id),
                    str(int(revisao_lida)),
                    str(prazo),
                    *pares,
                )
            ]
        )[0]
        if resp is None:
            return None
        self._pool.executar(self._comandos_renovar_partes(sessao_id, prazo))
        return int(resp)

    def acumular_tokens_sessao(
        self,
        sessao_id: str,
        delta_tokens: int,
        *,
        limiar_aviso: int = _LIMIAR_AVISO_PADRAO,
        limiar_catraca: int = _LIMIAR_CATRACA_PADRAO,
        ttl_s: int | None = None,
    ) -> dict[str, Any] | None:
        """Soma tokens servidos em `sessao:{<id>}:estado` via Lua atômico sem recriar sessão encerrada."""
        sid, delta, aviso, catraca, prazo = _preparar_chamada_acumulo(
            sessao_id, delta_tokens, limiar_aviso, limiar_catraca, ttl_s
        )
        resp = self._pool.executar(
            [
                (
                    "EVAL",
                    _LUA_ACUMULAR_TOKENS,
                    "1",
                    chave_estado_sessao(sid),
                    str(delta),
                    str(aviso),
                    str(catraca),
                    str(prazo),
                )
            ]
        )[0]
        if resp is None:
            return None
        if not isinstance(resp, list) or len(resp) < _RESPOSTA_ACUMULO_LEN:
            raise ErroValkey(f"resposta inesperada ao acumular tokens da sessão: {resp!r}")
        return {"tokens_servidos": int(resp[0]), "estagio_orcamento": str(resp[1])}

    def marcar_sangria_sessao(
        self, sessao_id: str, *, gravada: bool = True, ttl_s: int | None = None
    ) -> bool:
        """Marca o recibo `sangria_gravada` em `sessao:{<id>}:estado` sem recriar sessão encerrada."""
        sid = str(sessao_id or "").strip()
        if not sid:
            raise ValueError("sessao_id não pode ser vazio")
        prazo = _prazo_efetivo(ttl_s)
        resp = self._pool.executar(
            [
                (
                    "EVAL",
                    _LUA_MARCAR_SANGRIA,
                    "1",
                    chave_estado_sessao(sid),
                    "true" if gravada else "false",
                    str(prazo),
                )
            ]
        )[0]
        return bool(isinstance(resp, int) and resp > 0)

    def ler_postura_suspensa(self, sessao_id: str) -> dict[str, Any] | None:
        """Lê a marca `suprime_postura` do hash `sessao:{<id>}:roteiro`."""
        bruto = self._pool.executar([("HGET", chave_roteiro_sessao(sessao_id), "suprime_postura")])[0]
        dec = _carregar_json_dict(bruto)
        return dec if dec and dec.get("processo") else None

    def gravar_giro(
        self,
        sessao_id: str,
        giro: int,
        registro: Mapping[str, Any],
        *,
        ttl_s: int | None = None,
    ) -> bool:
        """Grava o registro de uma chamada sob o número do giro, sem recriar sessão encerrada."""
        sid, campo, carga = _preparar_registro_giro(sessao_id, giro, registro)
        prazo = _prazo_efetivo(ttl_s)
        resp = self._pool.executar(
            [
                (
                    "EVAL",
                    _LUA_GRAVAR_GIRO,
                    "2",
                    chave_vinculo_sessao(sid),
                    chave_giros_sessao(sid),
                    campo,
                    carga,
                    str(prazo),
                )
            ]
        )[0]
        if not (isinstance(resp, int) and resp > 0):
            return False
        self._pool.executar(self._comandos_renovar_partes(sid, prazo))
        return True

    def ler_giro(self, sessao_id: str, giro: int) -> dict[str, Any] | None:
        bruto = self._pool.executar([("HGET", chave_giros_sessao(sessao_id), str(int(giro)))])[0]
        return _carregar_json_dict(bruto)

    def ler_giros(self, sessao_id: str) -> dict[int, dict[str, Any]]:
        """Lê todos os registros da sessão em ordem de giro."""
        plano = self._pool.executar([("HGETALL", chave_giros_sessao(sessao_id))])[0] or []
        return _ordenar_giros(dict(zip(plano[0::2], plano[1::2], strict=False)))

    def _somar_e_comparar(
        self, sid: str, impressoes: tuple[str, ...], distancia: int
    ) -> EntregaRegistrada:
        chaves = (chave_vinculo_sessao(sid), chave_entregas_sessao(sid), chave_giros_sessao(sid))
        return registrar_entrega_em(self._pool, chaves, impressoes, distancia=distancia)

    def esquecer(self, sessao_id: str) -> None:
        """Esquece o que já foi entregue, sem zerar o número das chamadas."""
        esquecer_entregas_em(self._pool, chave_entregas_sessao(_exigir_sessao_id(sessao_id)))

    def _somar_leitura(
        self, sid: str, campo: str, digest: str, delta: int, prazo: int
    ) -> tuple[int, bool] | None:
        resp = self._pool.executar(
            [
                (
                    "EVAL",
                    _LUA_ACUMULAR_LEITURA,
                    2,
                    chave_vinculo_sessao(sid),
                    chave_leituras_sessao(sid),
                    campo,
                    digest,
                    delta,
                    prazo,
                )
            ],
            repetir_apos_timeout=False,
        )[0]
        if resp is None:
            return None
        if not isinstance(resp, list) or len(resp) != _RESPOSTA_LEITURA_LEN:
            raise ErroValkey(f"resposta inesperada ao acumular leitura: {resp!r}")
        total, reiniciado = resp
        return int(total), bool(reiniciado)

    def guardar_retorno(
        self, sessao_id: str, registro: Mapping[str, Any], texto: str | None = None
    ) -> int | None:
        """Guarda um retorno e devolve o número dele; sem sessão viva, devolve `None`."""
        sid = _exigir_sessao_id(sessao_id)
        chaves = (chave_vinculo_sessao(sid), chave_retornos_sessao(sid))
        return guardar_retorno_em(self._pool, chaves, registro, texto)

    def ler_retorno(self, sessao_id: str, numero: int) -> RetornoGuardado | None:
        return ler_retorno_em(
            self._pool, chave_retornos_sessao(_exigir_sessao_id(sessao_id)), numero
        )

    def limpar_sessao(self, sessao_id: str) -> bool:
        """Remove as oito partes e chaves legadas, preservando `lousa:trabalho:*`."""
        removidas = self._pool.executar([("UNLINK", *chaves_sessao_limpeza(sessao_id))])[0]
        return bool(isinstance(removidas, int) and removidas > 0)

    def ttl_sessao(self, sessao_id: str) -> int:
        ttl = self._pool.executar([("TTL", chave_vinculo_sessao(sessao_id))])[0]
        if isinstance(ttl, int) and ttl >= 0:
            return ttl
        ttl_leg = self._pool.executar([("TTL", chave_sessao(sessao_id))])[0]
        return int(ttl_leg) if isinstance(ttl_leg, int) else -2

    def renovar_lousa(self, sessao_id: str) -> int:
        """Renova as oito partes da sessão a 48 horas fixas."""
        prazo = TTL_SESSAO_S
        self._pool.executar(self._comandos_renovar_partes(sessao_id, prazo))
        return prazo

    def fechar(self) -> None:
        self._pool.fechar()


class RepositorioSessaoEmMemoria(_OperacoesComunsSessao):
    """Repositório thread-safe em memória com a mesma semântica de partes e CAS."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._vinculos: dict[str, dict[str, str]] = {}
        self._vinculos_ttls: dict[str, int] = {}
        self._sessoes: dict[str, dict[str, str]] = {}
        self._ttls: dict[str, int] = {}
        self._lousa: dict[str, str] = {}
        self._lousa_ttls: dict[str, int] = {}
        self._copias_chapeu: dict[str, str] = {}
        self._copias_chapeu_ttls: dict[str, int] = {}
        self._estados: dict[str, dict[str, str]] = {}
        self._estados_ttls: dict[str, int] = {}
        self._roteiros: dict[str, dict[str, str]] = {}
        self._roteiros_ttls: dict[str, int] = {}
        self._giros: dict[str, dict[str, str]] = {}
        self._giros_ttls: dict[str, int] = {}
        self._entregas: dict[str, dict[str, int]] = {}
        self._entregas_ttls: dict[str, int] = {}
        self._leituras: dict[str, dict[str, tuple[str, int]]] = {}
        self._leituras_ttls: dict[str, int] = {}
        self._retornos: dict[str, list[RetornoGuardado]] = {}
        self._retornos_ttls: dict[str, int] = {}
        self.renovacoes_lousa: list[tuple[str, int]] = []

    def _renovar_partes_unlocked(self, sessao_id: str, prazo: int) -> None:
        ch_v = chave_vinculo_sessao(sessao_id)
        ch_r = chave_roteiro_sessao(sessao_id)
        ch_c = chave_chapeu_sessao(sessao_id)
        ch_e = chave_estado_sessao(sessao_id)
        if ch_v in self._vinculos:
            self._vinculos_ttls[ch_v] = prazo
        if ch_r in self._roteiros:
            self._roteiros_ttls[ch_r] = prazo
        if ch_c in self._copias_chapeu:
            self._copias_chapeu_ttls[ch_c] = prazo
        if ch_e in self._estados:
            self._estados_ttls[ch_e] = prazo
        ch_g = chave_giros_sessao(sessao_id)
        if ch_g in self._giros:
            self._giros_ttls[ch_g] = prazo
        ch_ent = chave_entregas_sessao(sessao_id)
        if ch_ent in self._entregas:
            self._entregas_ttls[ch_ent] = prazo
        ch_lei = chave_leituras_sessao(sessao_id)
        if ch_lei in self._leituras:
            self._leituras_ttls[ch_lei] = prazo
        ch_ret = chave_retornos_sessao(sessao_id)
        if ch_ret in self._retornos:
            self._retornos_ttls[ch_ret] = prazo

    def _bruto_vinculo_unlocked(self, sessao_id: str) -> dict[str, str] | None:
        ch_v = chave_vinculo_sessao(sessao_id)
        if ch_v in self._vinculos:
            return self._vinculos[ch_v]
        if sessao_id in self._sessoes:
            return self._sessoes[sessao_id]
        return None

    def ler_sessao(self, sessao_id: str) -> dict[str, Any] | None:
        with self._lock:
            bruto = self._bruto_vinculo_unlocked(sessao_id)
            copia = dict(bruto) if bruto else None
        if not copia:
            return None
        return desserializar_hash_sessao(copia)

    def ler_campo(self, sessao_id: str, campo: str) -> Any:
        with self._lock:
            bruto = self._bruto_vinculo_unlocked(sessao_id)
            valor = bruto.get(campo) if bruto else None
        if valor is None:
            return None
        return desserializar_valor_hash(campo, valor)

    def gravar_campos(
        self, sessao_id: str, campos: dict[str, Any], *, ttl_s: int | None = None
    ) -> None:
        serializados = serializar_campos_hash(campos)
        if not serializados:
            return
        ch_v = chave_vinculo_sessao(sessao_id)
        prazo = _prazo_efetivo(ttl_s)
        with self._lock:
            self._vinculos.setdefault(ch_v, {}).update(serializados)
            self._renovar_partes_unlocked(sessao_id, prazo)

    def gravar_roteiro_e_sessao(
        self,
        sessao_id: str,
        roteiro: dict[str, Any],
        sessao: dict[str, Any],
        *,
        ttl_s: int = TTL_SESSAO_S,
    ) -> None:
        prazo = _prazo_efetivo(ttl_s)
        ch_r = chave_roteiro_sessao(sessao_id)
        campos_rot = _preparar_hash_roteiro(roteiro, sessao)
        with self._lock:
            self._roteiros[ch_r] = campos_rot
            self._renovar_partes_unlocked(sessao_id, prazo)

    def ler_roteiro(self, sessao_id: str) -> dict[str, Any] | None:
        ch_r = chave_roteiro_sessao(sessao_id)
        with self._lock:
            bruto = self._roteiros.get(ch_r)
            copia = dict(bruto) if bruto else None
        if not copia:
            return None
        return _desserializar_roteiro(copia)

    def trocar_roteiro(
        self,
        sessao_id: str,
        revisao_lida: int,
        mudancas: Mapping[str, Any],
        delta: Mapping[str, Any] | None = None,
        *,
        ttl_s: int | None = None,
    ) -> int | None:
        ch_r = chave_roteiro_sessao(sessao_id)
        serializados = _serializar_campos_roteiro(mudancas)
        delta_norm = _normalizar_delta(delta)
        prazo = _prazo_efetivo(ttl_s)
        with self._lock:
            atual = self._roteiros.get(ch_r) or {}
            rev_atual = int(atual.get("revisao", "0") or 0)
            if rev_atual != int(revisao_lida):
                return None
            nova = rev_atual + 1
            novo_hash = dict(atual)
            novo_hash.update(serializados)
            novo_hash["revisao"] = str(nova)
            if delta_norm is not None:
                lista = _carregar_lista_deltas(atual.get("deltas"))
                lista.append({**delta_norm, "revisao": nova})
                if len(lista) > _MAX_DELTAS_ROTEIRO:
                    lista = lista[-_MAX_DELTAS_ROTEIRO:]
                novo_hash["deltas"] = json.dumps(lista, ensure_ascii=False)
            self._roteiros[ch_r] = novo_hash
            self._renovar_partes_unlocked(sessao_id, prazo)
            return nova

    def gravar_copia_chapeu(
        self,
        sessao_id: str,
        copia: dict[str, Any],
        *,
        ttl_s: int = TTL_SESSAO_S,
    ) -> None:
        prazo = _prazo_efetivo(ttl_s)
        chave = chave_chapeu_sessao(sessao_id)
        carga = json.dumps(_normalizar_copia_chapeu(copia), ensure_ascii=False)
        with self._lock:
            self._copias_chapeu[chave] = carga
            self._renovar_partes_unlocked(sessao_id, prazo)

    def ler_copia_chapeu(self, sessao_id: str) -> dict[str, Any] | None:
        chave = chave_chapeu_sessao(sessao_id)
        with self._lock:
            bruto = self._copias_chapeu.get(chave)
        return _carregar_json_dict(bruto)

    def ler_estado(self, sessao_id: str) -> dict[str, Any] | None:
        chave = chave_estado_sessao(sessao_id)
        with self._lock:
            bruto = self._estados.get(chave)
            copia = dict(bruto) if bruto else None
        if not copia:
            return None
        return _desserializar_estado(copia)

    def trocar_estado(
        self,
        sessao_id: str,
        revisao_lida: int,
        campos: Mapping[str, Any],
        *,
        ttl_s: int | None = None,
    ) -> int | None:
        chave = chave_estado_sessao(sessao_id)
        serializados = _serializar_campos_estado(campos)
        prazo = _prazo_efetivo(ttl_s)
        with self._lock:
            atual = self._estados.get(chave) or {}
            rev_atual = int(atual.get("revisao", "0") or 0)
            if rev_atual != int(revisao_lida):
                return None
            nova = rev_atual + 1
            novo_hash = dict(atual)
            novo_hash.update(serializados)
            novo_hash["revisao"] = str(nova)
            self._estados[chave] = novo_hash
            self._renovar_partes_unlocked(sessao_id, prazo)
            return nova

    def acumular_tokens_sessao(
        self,
        sessao_id: str,
        delta_tokens: int,
        *,
        limiar_aviso: int = _LIMIAR_AVISO_PADRAO,
        limiar_catraca: int = _LIMIAR_CATRACA_PADRAO,
        ttl_s: int | None = None,
    ) -> dict[str, Any] | None:
        sid, delta, aviso, catraca, prazo = _preparar_chamada_acumulo(
            sessao_id, delta_tokens, limiar_aviso, limiar_catraca, ttl_s
        )
        chave = chave_estado_sessao(sid)
        with self._lock:
            atual = self._estados.get(chave)
            if atual is None:
                return None
            anterior = int(atual.get("tokens_servidos") or 0)
            total = anterior + delta
            estagio = _calcular_estagio_orcamento(total, aviso, catraca)
            atual["tokens_servidos"] = str(total)
            atual["estagio_orcamento"] = estagio
            self._estados_ttls[chave] = prazo
            return {"tokens_servidos": total, "estagio_orcamento": estagio}

    def marcar_sangria_sessao(
        self, sessao_id: str, *, gravada: bool = True, ttl_s: int | None = None
    ) -> bool:
        sid = str(sessao_id or "").strip()
        if not sid:
            raise ValueError("sessao_id não pode ser vazio")
        prazo = _prazo_efetivo(ttl_s)
        chave = chave_estado_sessao(sid)
        with self._lock:
            atual = self._estados.get(chave)
            if atual is None:
                return False
            atual["sangria_gravada"] = "true" if gravada else "false"
            self._estados_ttls[chave] = prazo
            return True

    def ler_postura_suspensa(self, sessao_id: str) -> dict[str, Any] | None:
        chave = chave_roteiro_sessao(sessao_id)
        with self._lock:
            alvo = self._roteiros.get(chave)
            bruto = alvo.get("suprime_postura") if alvo else None
        dec = _carregar_json_dict(bruto)
        return dec if dec and dec.get("processo") else None

    def gravar_giro(
        self,
        sessao_id: str,
        giro: int,
        registro: Mapping[str, Any],
        *,
        ttl_s: int | None = None,
    ) -> bool:
        sid, campo, carga = _preparar_registro_giro(sessao_id, giro, registro)
        prazo = _prazo_efetivo(ttl_s)
        with self._lock:
            if chave_vinculo_sessao(sid) not in self._vinculos:
                return False
            self._giros.setdefault(chave_giros_sessao(sid), {})[campo] = carga
            self._renovar_partes_unlocked(sid, prazo)
        return True

    def ler_giro(self, sessao_id: str, giro: int) -> dict[str, Any] | None:
        with self._lock:
            bruto = self._giros.get(chave_giros_sessao(sessao_id), {}).get(str(int(giro)))
        return _carregar_json_dict(bruto)

    def ler_giros(self, sessao_id: str) -> dict[int, dict[str, Any]]:
        with self._lock:
            copia = dict(self._giros.get(chave_giros_sessao(sessao_id), {}))
        return _ordenar_giros(copia)

    def _somar_e_comparar(
        self, sid: str, impressoes: tuple[str, ...], distancia: int
    ) -> EntregaRegistrada:
        chave = chave_entregas_sessao(sid)
        with self._lock:
            if chave_vinculo_sessao(sid) not in self._vinculos:
                return EntregaRegistrada(None, (None,) * len(impressoes))
            entregas = self._entregas.setdefault(chave, {})
            if _CAMPO_GIRO not in entregas:
                registrados = self._giros.get(chave_giros_sessao(sid), {})
                entregas[_CAMPO_GIRO] = max(map(int, registrados), default=0)
            entregas[_CAMPO_GIRO] += 1
            self._entregas_ttls[chave] = self._vinculos_ttls[chave_vinculo_sessao(sid)]
            giro = entregas[_CAMPO_GIRO]
            return EntregaRegistrada(
                giro, _comparar_em_memoria(entregas, impressoes, giro, distancia)
            )

    def esquecer(self, sessao_id: str) -> None:
        chave = chave_entregas_sessao(_exigir_sessao_id(sessao_id))
        with self._lock:
            entregas = self._entregas.get(chave)
            if entregas:
                self._entregas[chave] = {_CAMPO_GIRO: entregas[_CAMPO_GIRO]}

    def _somar_leitura(
        self, sid: str, campo: str, digest: str, delta: int, prazo: int
    ) -> tuple[int, bool] | None:
        chave = chave_leituras_sessao(sid)
        with self._lock:
            if chave_vinculo_sessao(sid) not in self._vinculos:
                return None
            leituras = self._leituras.setdefault(chave, {})
            digest_anterior, bytes_anteriores = leituras.get(campo, (digest, 0))
            reiniciado = digest_anterior != digest
            total = delta if reiniciado else bytes_anteriores + delta
            leituras[campo] = (digest, total)
            self._leituras_ttls[chave] = prazo
            return total, reiniciado

    def guardar_retorno(
        self, sessao_id: str, registro: Mapping[str, Any], texto: str | None = None
    ) -> int | None:
        sid = _exigir_sessao_id(sessao_id)
        chave = chave_retornos_sessao(sid)
        with self._lock:
            if chave_vinculo_sessao(sid) not in self._vinculos:
                return None
            guardados = self._retornos.setdefault(chave, [])
            guardados.append(RetornoGuardado(dict(registro), texto))
            self._retornos_ttls[chave] = self._vinculos_ttls[chave_vinculo_sessao(sid)]
            return len(guardados)

    def ler_retorno(self, sessao_id: str, numero: int) -> RetornoGuardado | None:
        with self._lock:
            guardados = self._retornos.get(chave_retornos_sessao(sessao_id), [])
            return guardados[numero - 1] if 1 <= numero <= len(guardados) else None

    def ler_lousa(self, sessao_id: str, entidade: str) -> dict[str, Any] | None:
        chave = chave_lousa(sessao_id, entidade)
        with self._lock:
            bruto = self._lousa.get(chave)
        return _carregar_json_dict(bruto)

    def limpar_sessao(self, sessao_id: str) -> bool:
        ch_v = chave_vinculo_sessao(sessao_id)
        ch_ch = chave_chapeu_sessao(sessao_id)
        ch_est = chave_estado_sessao(sessao_id)
        ch_r = chave_roteiro_sessao(sessao_id)
        with self._lock:
            removeu = self._sessoes.pop(sessao_id, None) is not None
            self._ttls.pop(sessao_id, None)
            if self._vinculos.pop(ch_v, None) is not None:
                removeu = True
            self._vinculos_ttls.pop(ch_v, None)
            for entidade in _ENTIDADES_LEGADAS_LIMPEZA:
                kl = chave_lousa(sessao_id, entidade)
                if self._lousa.pop(kl, None) is not None:
                    removeu = True
                self._lousa_ttls.pop(kl, None)
            for mapa, mapa_ttl, k in (
                (self._copias_chapeu, self._copias_chapeu_ttls, ch_ch),
                (self._estados, self._estados_ttls, ch_est),
                (self._roteiros, self._roteiros_ttls, ch_r),
                (self._giros, self._giros_ttls, chave_giros_sessao(sessao_id)),
                (self._entregas, self._entregas_ttls, chave_entregas_sessao(sessao_id)),
                (self._leituras, self._leituras_ttls, chave_leituras_sessao(sessao_id)),
                (self._retornos, self._retornos_ttls, chave_retornos_sessao(sessao_id)),
            ):
                if mapa.pop(k, None) is not None:
                    removeu = True
                mapa_ttl.pop(k, None)
        return removeu

    def ttl_sessao(self, sessao_id: str) -> int:
        ch_v = chave_vinculo_sessao(sessao_id)
        with self._lock:
            if ch_v in self._vinculos:
                return self._vinculos_ttls.get(ch_v, TTL_SESSAO_S)
            if sessao_id in self._sessoes:
                return self._ttls.get(sessao_id, TTL_SESSAO_S)
            return -2

    def renovar_lousa(self, sessao_id: str) -> int:
        prazo = TTL_SESSAO_S
        with self._lock:
            self._renovar_partes_unlocked(sessao_id, prazo)
            self.renovacoes_lousa.append((sessao_id, prazo))
        return prazo


_LOCK_SINGLETON = threading.Lock()
_REPOSITORIOS: dict[tuple[str, int, str], RepositorioSessaoValkey] = {}


def obter_repositorio_valkey(
    host: str | None = None,
    porta: int | None = None,
    *,
    timeout_s: float = 2.0,
    senha: str | None = None,
) -> RepositorioSessaoValkey:
    """Devolve o repositório Valkey único por `(host, porta, tag_senha)` no processo."""
    h = host or os.environ.get("MEM_REDIS_HOST", "127.0.0.1")
    p = int(porta or os.environ.get("MEM_REDIS_PORT", "6380"))
    tag = hashlib.sha256(senha.encode("utf-8")).hexdigest()[:16] if senha else ""
    chave = (h, p, tag)
    with _LOCK_SINGLETON:
        repo = _REPOSITORIOS.get(chave)
        if repo is None:
            repo = RepositorioSessaoValkey(
                host=h, porta=p, timeout_s=timeout_s, senha=senha
            )
            _REPOSITORIOS[chave] = repo
        return repo


def resetar_repositorios_valkey() -> None:
    """Fecha e limpa os singletons do processo (uso exclusivo em testes)."""
    with _LOCK_SINGLETON:
        for repo in _REPOSITORIOS.values():
            repo.fechar()
        _REPOSITORIOS.clear()
