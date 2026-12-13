"""lousa.py — cliente único stdlib puro da lousa e do estado da sessão no Valkey (#4515, #4632, dt-1752).

Unifica leitura e escrita do estado da sessão e da lousa (regras 4596.r41, 4596.r43, 4596.r45 e 4596.r46):
  - `vinculo` (`sessao:{<sessao_id>}:vinculo`, HASH, EX 48 h): cadeira, superfície, ordem e metadados;
  - `roteiro` (`sessao:{<sessao_id>}:roteiro`, HASH, EX 48 h): peças resolvidas, revisão monotônica e deltas;
  - `chapeu`  (`sessao:{<sessao_id>}:chapeu`, STRING JSON, EX 48 h): cópia do chapéu vestido para a busca;
  - `estado`  (`sessao:{<sessao_id>}:estado`, HASH, EX 48 h): foco, pilha de processos (teto 3), leituras,
    alças, cursores e contadores em tokens;
  - `trabalho` (`lousa:trabalho:{<cadeira>}`, HASH sem EXPIRE): itens contínuos com versão otimista,
    afirmações por substituição (`atualiza`, `corrige`, `retrata`) e limpeza semanal de quinta para sexta
    para itens sem card ativo.

Nenhuma chave de sessão nasce sob o prefixo `lousa:`.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unicodedata
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, BinaryIO, Protocol, runtime_checkable
from zoneinfo import ZoneInfo

_LIB = Path(__file__).resolve().parents[1]
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

from tokenizador import MedicaoTokens, medir_tokens

if __package__:
    from .escritor_borda import gerar_uuidv7
    from .sessao_valkey import (
        chave_chapeu_sessao,
        chave_estado_sessao,
        chave_roteiro_sessao,
        chave_vinculo_sessao,
        chaves_sessao_canonicas,
        chaves_sessao_limpeza,
    )
    from .sessao_valkey import (
        chave_sessao as chave_sessao_legada,
    )
else:
    from cliente_io.escritor_borda import gerar_uuidv7
    from cliente_io.sessao_valkey import (
        chave_chapeu_sessao,
        chave_estado_sessao,
        chave_roteiro_sessao,
        chave_vinculo_sessao,
        chaves_sessao_canonicas,
        chaves_sessao_limpeza,
    )
    from cliente_io.sessao_valkey import (
        chave_sessao as chave_sessao_legada,
    )

PRAZO_SESSAO_S = 172_800  # 48 horas (regras 4596.r45 e 4596.r52)
PRAZO_S = PRAZO_SESSAO_S
PRAZO_ITEM_LOUSA_S = PRAZO_SESSAO_S
ENTIDADES = ("postura", "cenario")
_ENTIDADES_LEGADAS_LIMPEZA = ("postura", "ritual", "cenario")
SITUACOES_TRABALHO = frozenset({"em_curso", "guardado"})
TIPOS_AFIRMACAO = frozenset({"afirmacao", "negativa", "decisao"})
RELACOES_REVISAO = frozenset({"atualiza", "corrige", "retrata"})
TETO_CORPO_TOKENS = 1_500
TETO_SANGRIA_TOKENS = 600
TETO_CORPO_CHARS = 6_000  # constante legada de compatibilidade
TETO_PILHA_PROCESSOS = 3
CAMPOS_MINIMOS_SANGRIA = (
    "foco",
    "decisoes_firmadas",
    "caminhos_descartados",
    "ponteiros_ativos",
    "proxima_jogada",
)
_ESTAGIOS_ORCAMENTO_VALIDOS = frozenset({"normal", "aviso", "catraca"})
TETO_RASCUNHO_BYTES = 256 * 1024
LIMITE_PEDIDOS_RASCUNHO = 20
CHAVE_RASCUNHOS_TRABALHOS = "lousa:rascunhos:trabalhos"
FUSO_CASA = ZoneInfo("America/Sao_Paulo")
_SEXTA_FEIRA = 4
_NAO_INFORMADO = object()

_CAMPOS_ROTEIRO_MUTAVEIS = (
    "chapeu",
    "postura",
    "postura_suspensa_por",
    "cenario",
    "cultura_omitida",
    "carimbo",
    "ordem_ativa",
    "conteudo",
)
_CAMPOS_ROTEIRO_ACEITOS = frozenset((*_CAMPOS_ROTEIRO_MUTAVEIS, "delta"))
_CAMPOS_SESSAO_ACEITOS = frozenset(
    {
        "foco",
        "pilha_processos",
        "leituras",
        "alcas",
        "cursores",
        "contadores",
        "carimbo",
        "tokens_servidos",
        "estagio_orcamento",
        "sangria_gravada",
        "ponteiros",
        "sinais",
        "afirmacoes",
    }
)
_OPCOES_AFIRMACAO_ACEITAS = frozenset({"independente", "versao_esperada"})
_OPCOES_RASCUNHO_ACEITAS = frozenset({"autor_cadeira", "autor_sessao", "versao", "pedido"})

_RE_NOME_RASCUNHO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_RE_TRABALHO_RASCUNHO = re.compile(r"^(?:card:[0-9]+|(?:turno|sessao):[A-Za-z0-9][A-Za-z0-9._:-]{0,119})$")
_RE_TRABALHO_SOLTO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_CAMPOS_MIN_CABECALHO = 3
_ARGS_GRAVAR_SESSAO = 3
_SCAN_RESP_LEN = 2
_RE_ISO_VALIDO = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
ESTADOS_TERMINAIS = frozenset(
    {
        "entregue",
        "recusada",
        "cancelada",
        "englobada",
        "encerrada",
        "resolvido",
        "descartada",
    }
)

LeitorDeEstadoDeCard = Callable[[Iterable[str], list[str] | None], Mapping[str, object]]


class Fora(Exception):
    """A memória de trabalho não respondeu."""


class _ErroRESP2(Exception):
    """Resposta de erro `-...` devolvida pelo servidor Valkey em protocolo RESP2."""


class TipoIncompativel(Exception):
    """Chave na memória de trabalho tem tipo diferente do esperado pela operação (WRONGTYPE)."""

    def __init__(
        self,
        chave: str,
        *,
        tipo_encontrado: str,
        tipo_esperado: str,
        origem: str = "",
    ) -> None:
        self.chave = chave
        self.tipo_encontrado = tipo_encontrado
        self.tipo_esperado = tipo_esperado
        self.origem = origem
        origem_txt = f" ({origem})" if origem else ""
        super().__init__(
            f"chave {chave!r} tem tipo {tipo_encontrado!r}, esperado {tipo_esperado!r}{origem_txt}"
        )


_TIPO_ESPERADO_POR_COMANDO: dict[str, str] = {
    "GET": "string",
    "SET": "string",
    "GETSET": "string",
    "APPEND": "string",
    "STRLEN": "string",
    "INCR": "string",
    "DECR": "string",
    "HGET": "hash",
    "HSET": "hash",
    "HSETNX": "hash",
    "HGETALL": "hash",
    "HDEL": "hash",
    "HEXISTS": "hash",
    "HKEYS": "hash",
    "HVALS": "hash",
    "HLEN": "hash",
    "SADD": "set",
    "SREM": "set",
    "SMEMBERS": "set",
    "SISMEMBER": "set",
    "SCARD": "set",
    "LPUSH": "list",
    "RPUSH": "list",
    "LRANGE": "list",
    "LLEN": "list",
    "ZADD": "zset",
    "ZRANGE": "zset",
}


class OcasiaoAusente(ValueError):
    """Tentativa de guardar trabalho na lousa sem ocasião de voltar."""


class CorpoExcedido(ValueError):
    """Corpo do item excede o teto permitido em tokens na escrita."""


class SangriaIncompleta(ValueError):
    """Pacote de sangria de contexto sem um ou mais campos mínimos obrigatórios."""

    def __init__(self, faltantes: Iterable[str]) -> None:
        self.faltantes = tuple(str(f).strip() for f in faltantes if str(f).strip())
        lista = ", ".join(self.faltantes)
        super().__init__(f"sangria de contexto incompleta; campos faltantes: {lista}")


class PilhaProcessosExcedida(ValueError):
    """Tentativa de empilhar mais processos do que o teto de 3 níveis na seção sessao."""


class RevisaoInvalida(ValueError):
    """Relação de revisão inválida, alvo inexistente ou tentativa de revisar retratação."""


class SobreposicaoDeAfirmacao(ValueError):
    """Nova afirmação sobre assunto já vigente sem relação explícita nem marcação independente."""

    def __init__(
        self,
        assunto: str,
        *,
        vigente_id: str,
        vigente: AfirmacaoDeTrabalho | None = None,
    ) -> None:
        self.assunto = assunto
        self.vigente_id = vigente_id
        self.vigente = vigente
        super().__init__(
            f"assunto {assunto!r} já possui afirmação vigente ({vigente_id}); "
            "informe relação (atualiza, corrige ou retrata) apontando-a ou marque como independente"
        )


class CaminhoRecusado(ValueError):
    """Trabalho ou nome de rascunho contém caminho físico ou forma inválida."""


class ConflitoDeVersao(ValueError):
    """Escrita ou remoção com versão ausente ou divergente da vigente."""

    def __init__(
        self,
        trabalho: str,
        nome: str,
        *,
        versao_atual: str | None,
        versao_informada: str | None,
    ) -> None:
        self.trabalho = trabalho
        self.nome = nome
        self.versao_atual = versao_atual
        self.versao_informada = versao_informada
        super().__init__(
            f"conflito de versão em {trabalho}/{nome}: informada={versao_informada!r}, atual={versao_atual!r}"
        )


class RascunhoInexistente(LookupError):
    """Rascunho solicitado não existe na memória de trabalho."""

    def __init__(self, trabalho: str, nome: str) -> None:
        self.trabalho = trabalho
        self.nome = nome
        super().__init__(f"rascunho inexistente: {trabalho}/{nome}")


class PedidoDivergente(ValueError):
    """Mesmo --pedido repetido com conteúdo de SHA-256 diferente."""

    def __init__(self, trabalho: str, nome: str, pedido: str) -> None:
        self.trabalho = trabalho
        self.nome = nome
        self.pedido = pedido
        super().__init__(f"--pedido {pedido!r} já usado em {trabalho}/{nome} com outro conteúdo")


class RascunhoExcedido(ValueError):
    """Conteúdo do rascunho excede o teto de 256 KiB."""


def _contem_caminho_proibido(valor: str) -> bool:
    if not valor:
        return True
    if any(tok in valor for tok in ("/", "\\", "..", "~")):
        return True
    return valor.startswith("platafirma-")


chave_da_sessao = chave_vinculo_sessao
chave_roteiro = chave_roteiro_sessao
chave_secao_sessao = chave_estado_sessao
_chaves_para_limpar_sessao = chaves_sessao_limpeza


def _chaves_legadas_da_sessao(sessao_id: str) -> tuple[str, ...]:
    return (
        chave_sessao_legada(sessao_id),
        chave(sessao_id, "roteiro"),
        chave(sessao_id, "sessao"),
        *(chave(sessao_id, ent) for ent in _ENTIDADES_LEGADAS_LIMPEZA),
    )


def chave_rascunhos_trabalho(trabalho: str) -> str:
    """Chave Valkey do hash de rascunhos pertencentes a `<trabalho>`."""
    return f"lousa:rascunho:{trabalho}"


def normalizar_trabalho_rascunho(trabalho: int | str) -> str:
    """Normaliza `<trabalho>` para `card:<N>`, `turno:<id>` ou `sessao:<id>` recusando caminho físico."""
    bruto = str(trabalho or "").strip()
    if _contem_caminho_proibido(bruto):
        raise CaminhoRecusado(f"trabalho inválido para rascunho: {bruto!r}")
    if bruto.lstrip("#").isdigit():
        return f"card:{bruto.lstrip('#')}"
    if bruto.startswith("card:"):
        num = bruto[5:].lstrip("#").strip()
        if num.isdigit():
            return f"card:{num}"
        raise CaminhoRecusado(f"trabalho inválido para rascunho: {bruto!r}")
    if bruto.startswith(("turno:", "sessao:")):
        if _RE_TRABALHO_RASCUNHO.match(bruto):
            return bruto
        raise CaminhoRecusado(f"trabalho inválido para rascunho: {bruto!r}")
    if ":" in bruto or not _RE_TRABALHO_SOLTO.match(bruto):
        raise CaminhoRecusado(f"trabalho inválido para rascunho: {bruto!r}")
    return f"turno:{bruto}"


def validar_nome_rascunho(nome: str) -> str:
    """Valida `<nome>` lógico de rascunho recusando caminho físico."""
    limpo = str(nome or "").strip()
    if _contem_caminho_proibido(limpo) or not _RE_NOME_RASCUNHO.match(limpo):
        raise CaminhoRecusado(f"nome inválido para rascunho: {limpo!r}")
    return limpo


def validar_teto_rascunho(conteudo: str, *, teto_bytes: int = TETO_RASCUNHO_BYTES) -> None:
    """Garante que o conteúdo do rascunho não ultrapasse 256 KiB em UTF-8."""
    tamanho = len(conteudo.encode("utf-8"))
    if tamanho > teto_bytes:
        raise RascunhoExcedido(
            f"rascunho excede o teto da memória de trabalho ({tamanho}/{teto_bytes} bytes)"
        )


def _decodificar_json_mapa(bruto: Any) -> dict[str, Any]:
    if isinstance(bruto, Mapping):
        return dict(bruto)
    if not isinstance(bruto, (str, bytes)) or not bruto:
        return {}
    texto = bruto.decode("utf-8", "replace") if isinstance(bruto, bytes) else bruto
    try:
        carregado = json.loads(texto)
    except ValueError as erro:
        raise Fora(f"registro JSON ilegível na lousa: {erro}") from None
    return dict(carregado) if isinstance(carregado, Mapping) else {}


def _serializar_campos_hash(mapa: Mapping[str, Any]) -> list[str]:
    pares: list[str] = []
    for k, v in mapa.items():
        if v is None:
            continue
        if isinstance(v, bool):
            texto = "true" if v else "false"
        elif isinstance(v, (dict, list)):
            texto = json.dumps(v, ensure_ascii=False)
        else:
            texto = str(v)
        pares.extend((str(k), texto))
    return pares


def _serializar_secao_hash(mapa: Mapping[str, Any]) -> list[str]:
    pares: list[str] = []
    for k, v in mapa.items():
        nome = str(k)
        if nome in ("revisao", "tokens_servidos"):
            pares.extend((nome, str(int(v))))
        else:
            pares.extend((nome, json.dumps(v, ensure_ascii=False)))
    return pares


def _decodificar_int_nao_neg(valor: Any) -> int:
    if isinstance(valor, bool):
        return 0
    try:
        return max(0, int(valor))
    except (TypeError, ValueError):
        return 0


def _decodificar_bool_estado(valor: Any) -> bool:
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, str):
        return valor.strip().lower() == "true"
    return bool(valor)


def _normalizar_estagio_orcamento(valor: Any) -> str:
    limpo = str(valor or "normal").strip().lower()
    return limpo if limpo in _ESTAGIOS_ORCAMENTO_VALIDOS else "normal"


def _decodificar_valor_hash(campo: str, texto: str, *, modo_secao: bool) -> Any:
    if modo_secao:
        if campo == "revisao" and texto.strip().lstrip("-").isdigit():
            return int(texto)
        try:
            return json.loads(texto)
        except ValueError:
            return texto
    if campo == "canonizada" and texto in ("true", "false"):
        return texto == "true"
    if texto.startswith(("{", "[")):
        try:
            return json.loads(texto)
        except ValueError:
            return texto
    return texto


def _normalizar_roteiro_lido(bruto: Mapping[str, Any]) -> dict[str, Any]:
    dados = dict(bruto)
    if not dados.get("ultimo_delta"):
        deltas = dados.get("deltas")
        if isinstance(deltas, list):
            ultimos = [d for d in deltas if isinstance(d, Mapping)]
            if ultimos:
                dados["ultimo_delta"] = dict(ultimos[-1])
    if not dados.get("postura_suspensa_por"):
        suprime = dados.get("suprime_postura")
        if isinstance(suprime, Mapping) and suprime.get("processo"):
            dados["postura_suspensa_por"] = str(suprime["processo"]).strip() or None
    if not dados.get("conteudo"):
        pecas = dados.get("pecas")
        if isinstance(pecas, Mapping):
            blocos = [str(v).strip() for v in pecas.values() if isinstance(v, str) and v.strip()]
            if blocos:
                dados["conteudo"] = "\n\n".join(blocos)
    return dados


def _normalizar_estado_lido(bruto: Mapping[str, Any]) -> dict[str, Any]:
    dados = dict(bruto)
    if not dados.get("pilha_processos") and isinstance(dados.get("pilha"), list):
        dados["pilha_processos"] = list(dados["pilha"])
    rev_ent = dados.get("revisao_roteiro_entregue")
    if isinstance(rev_ent, int) and not isinstance(rev_ent, bool):
        cursores = dict(dados.get("cursores")) if isinstance(dados.get("cursores"), Mapping) else {}
        cursores.setdefault("revisao_roteiro_entregue", rev_ent)
        dados["cursores"] = cursores
    return dados


def _campos_estado_para_hash(
    sec: SecaoSessao, *, revisao_inicial: int | None = None
) -> dict[str, Any]:
    dados = sec.como_dict()
    dados["pilha"] = list(dados["pilha_processos"])
    if "revisao_roteiro_entregue" in sec.cursores:
        dados["revisao_roteiro_entregue"] = sec.cursores["revisao_roteiro_entregue"]
    if revisao_inicial is not None:
        dados["revisao"] = revisao_inicial
    return dados


def _decodificar_hash_mapa(plano: Any, *, modo_secao: bool = False) -> dict[str, Any]:
    if isinstance(plano, Mapping):
        return dict(plano)
    if not isinstance(plano, list) or not plano:
        return {}
    saida: dict[str, Any] = {}
    for campo, valor in zip(plano[0::2], plano[1::2], strict=False):
        k = campo.decode("utf-8", "replace") if isinstance(campo, bytes) else str(campo)
        texto = valor.decode("utf-8", "replace") if isinstance(valor, bytes) else str(valor)
        saida[k] = _decodificar_valor_hash(k, texto, modo_secao=modo_secao)
    return saida


def _tupla_textos(bruto: Any) -> tuple[str, ...]:
    if bruto is None:
        return ()
    if isinstance(bruto, str):
        limpo = bruto.strip()
        return (limpo,) if limpo else ()
    if isinstance(bruto, Iterable):
        return tuple(str(x).strip() for x in bruto if str(x).strip())
    return ()


def _contadores_padrao(bruto: Mapping[str, Any] | None = None) -> dict[str, Any]:
    base: dict[str, Any] = {
        "tokens_acumulados": 0,
        "giros": 0,
        "erros_seguidos": 0,
        "origem_tokens": "",
        "lacunas_remontagem": 0,
    }
    if isinstance(bruto, Mapping):
        base.update(dict(bruto))
    return base


def _validar_chaves_opcoes(opcoes: Mapping[str, Any], aceitas: frozenset[str], nome: str) -> None:
    desconhecidas = set(opcoes) - aceitas
    if desconhecidas:
        lista = ", ".join(sorted(desconhecidas))
        raise TypeError(f"{nome}() recebeu argumento(s) desconhecido(s): {lista}")


def _extrair_opcoes_rascunho(meta: Mapping[str, Any]) -> tuple[str, str, str | None, str | None]:
    _validar_chaves_opcoes(meta, _OPCOES_RASCUNHO_ACEITAS, "gravar_rascunho")
    if "autor_cadeira" not in meta or "autor_sessao" not in meta:
        raise TypeError("gravar_rascunho() exige autor_cadeira e autor_sessao")
    return (
        str(meta["autor_cadeira"]),
        str(meta["autor_sessao"]),
        meta.get("versao"),
        meta.get("pedido"),
    )


def _extrair_opcoes_afirmacao(opcoes: Mapping[str, Any]) -> tuple[bool, int | str | None]:
    _validar_chaves_opcoes(opcoes, _OPCOES_AFIRMACAO_ACEITAS, "registrar_afirmacao")
    return bool(opcoes.get("independente", False)), opcoes.get("versao_esperada")


@dataclass(frozen=True)
class SecaoRoteiro:
    """Parte `roteiro` isolada por sessão (`sessao:{<sessao_id>}:roteiro`, EX 48 h)."""

    cadeira: str
    chapeu: str | None = None
    postura: dict[str, Any] = field(default_factory=dict)
    postura_suspensa_por: str | None = None
    cenario: dict[str, Any] = field(default_factory=dict)
    cultura_omitida: bool = False
    carimbo: str | None = None
    ordem_ativa: str | None = None
    revisao: int = 1
    ultimo_delta: dict[str, Any] | None = None
    conteudo: str = ""
    atualizado_em: str = ""

    def __post_init__(self) -> None:
        cadeira_norm = (self.cadeira or "").strip()
        chapeu_norm = (self.chapeu or "").strip() or None if isinstance(self.chapeu, str) else self.chapeu
        suspensa = (
            (self.postura_suspensa_por or "").strip() or None
            if isinstance(self.postura_suspensa_por, str)
            else self.postura_suspensa_por
        )
        carimbo_norm = (
            (self.carimbo or "").strip() or None if isinstance(self.carimbo, str) else self.carimbo
        )
        ordem_norm = (
            (self.ordem_ativa or "").strip() or None
            if isinstance(self.ordem_ativa, str)
            else self.ordem_ativa
        )
        rev = max(1, int(self.revisao or 1))
        atualizado = (self.atualizado_em or "").strip() or agora_iso()
        object.__setattr__(self, "cadeira", cadeira_norm)
        object.__setattr__(self, "chapeu", chapeu_norm)
        object.__setattr__(self, "postura", dict(self.postura) if isinstance(self.postura, Mapping) else {})
        object.__setattr__(self, "postura_suspensa_por", suspensa)
        object.__setattr__(self, "cenario", dict(self.cenario) if isinstance(self.cenario, Mapping) else {})
        object.__setattr__(self, "cultura_omitida", bool(self.cultura_omitida))
        object.__setattr__(self, "carimbo", carimbo_norm)
        object.__setattr__(self, "ordem_ativa", ordem_norm)
        object.__setattr__(self, "revisao", rev)
        object.__setattr__(
            self,
            "ultimo_delta",
            dict(self.ultimo_delta) if isinstance(self.ultimo_delta, Mapping) else None,
        )
        object.__setattr__(self, "conteudo", str(self.conteudo or ""))
        object.__setattr__(self, "atualizado_em", atualizado)

    def como_dict(self) -> dict[str, Any]:
        return {
            "cadeira": self.cadeira,
            "chapeu": self.chapeu,
            "postura": dict(self.postura),
            "postura_suspensa_por": self.postura_suspensa_por,
            "cenario": dict(self.cenario),
            "cultura_omitida": self.cultura_omitida,
            "carimbo": self.carimbo,
            "ordem_ativa": self.ordem_ativa,
            "revisao": self.revisao,
            "ultimo_delta": dict(self.ultimo_delta) if self.ultimo_delta is not None else None,
            "conteudo": self.conteudo,
            "atualizado_em": self.atualizado_em,
        }

    @classmethod
    def de_dict(cls, dado: Mapping[str, Any]) -> SecaoRoteiro:
        postura_raw = dado.get("postura")
        cenario_raw = dado.get("cenario")
        delta_raw = dado.get("ultimo_delta")
        return cls(
            cadeira=str(dado.get("cadeira") or ""),
            chapeu=dado.get("chapeu"),
            postura=dict(postura_raw) if isinstance(postura_raw, Mapping) else {},
            postura_suspensa_por=dado.get("postura_suspensa_por"),
            cenario=dict(cenario_raw) if isinstance(cenario_raw, Mapping) else {},
            cultura_omitida=bool(dado.get("cultura_omitida", False)),
            carimbo=dado.get("carimbo"),
            ordem_ativa=dado.get("ordem_ativa"),
            revisao=int(dado.get("revisao") or 1),
            ultimo_delta=dict(delta_raw) if isinstance(delta_raw, Mapping) else None,
            conteudo=str(dado.get("conteudo") or ""),
            atualizado_em=str(dado.get("atualizado_em") or ""),
        )


@dataclass(frozen=True)
class CopiaDoChapeu:
    """Cópia do chapéu vestido no estado da sessão (`sessao:{<sessao_id>}:chapeu`, EX 48 h)."""

    chapeu: str
    conceitos: tuple[str, ...] = ()
    recorte_dominio: tuple[str, ...] = ()
    versao_ficha: str = ""

    def __post_init__(self) -> None:
        chapeu_norm = (self.chapeu or "").strip()
        if not chapeu_norm:
            raise ValueError("chapeu da cópia de sessão não pode ser vazio")
        object.__setattr__(self, "chapeu", chapeu_norm)
        object.__setattr__(self, "conceitos", _tupla_textos(self.conceitos))
        object.__setattr__(self, "recorte_dominio", _tupla_textos(self.recorte_dominio))
        object.__setattr__(self, "versao_ficha", str(self.versao_ficha or "").strip())

    def como_dict(self) -> dict[str, Any]:
        return {
            "chapeu": self.chapeu,
            "conceitos": list(self.conceitos),
            "recorte_dominio": list(self.recorte_dominio),
            "versao_ficha": self.versao_ficha,
        }

    @classmethod
    def de_dict(cls, dado: Mapping[str, Any]) -> CopiaDoChapeu:
        return cls(
            chapeu=str(dado.get("chapeu") or ""),
            conceitos=_tupla_textos(dado.get("conceitos")),
            recorte_dominio=_tupla_textos(dado.get("recorte_dominio")),
            versao_ficha=str(dado.get("versao_ficha") or ""),
        )


@dataclass(frozen=True)
class SecaoSessao:
    """Parte `estado` isolada por sessão (`sessao:{<sessao_id>}:estado`, EX 48 h)."""

    ordem_id: str = ""
    superficie: str = ""
    carimbo: str | None = None
    aberto_em: str = ""
    foco: dict[str, Any] | None = None
    pilha_processos: tuple[dict[str, Any], ...] = ()
    leituras: dict[str, Any] = field(default_factory=dict)
    alcas: dict[str, Any] = field(default_factory=dict)
    cursores: dict[str, Any] = field(default_factory=dict)
    contadores: dict[str, Any] = field(default_factory=_contadores_padrao)
    atualizado_em: str = ""
    tokens_servidos: int = 0
    estagio_orcamento: str = "normal"
    sangria_gravada: bool = False
    ponteiros: tuple[str, ...] = ()
    sinais: tuple[str, ...] = ()
    afirmacoes: tuple[Any, ...] = ()

    def __post_init__(self) -> None:
        pilha = tuple(dict(p) for p in self.pilha_processos if isinstance(p, Mapping))
        if len(pilha) > TETO_PILHA_PROCESSOS:
            raise PilhaProcessosExcedida(
                f"pilha de processos excede o teto de {TETO_PILHA_PROCESSOS} níveis ({len(pilha)})"
            )
        agora = agora_iso()
        aberto = (self.aberto_em or "").strip() or agora
        atualizado = (self.atualizado_em or "").strip() or agora
        object.__setattr__(self, "ordem_id", str(self.ordem_id or "").strip())
        object.__setattr__(self, "superficie", str(self.superficie or "").strip())
        object.__setattr__(
            self,
            "carimbo",
            (self.carimbo or "").strip() or None if isinstance(self.carimbo, str) else self.carimbo,
        )
        object.__setattr__(self, "aberto_em", aberto)
        object.__setattr__(self, "foco", dict(self.foco) if isinstance(self.foco, Mapping) else None)
        object.__setattr__(self, "pilha_processos", pilha)
        object.__setattr__(
            self, "leituras", dict(self.leituras) if isinstance(self.leituras, Mapping) else {}
        )
        object.__setattr__(self, "alcas", dict(self.alcas) if isinstance(self.alcas, Mapping) else {})
        object.__setattr__(
            self, "cursores", dict(self.cursores) if isinstance(self.cursores, Mapping) else {}
        )
        object.__setattr__(self, "contadores", _contadores_padrao(self.contadores))
        object.__setattr__(self, "atualizado_em", atualizado)
        object.__setattr__(self, "tokens_servidos", _decodificar_int_nao_neg(self.tokens_servidos))
        object.__setattr__(self, "estagio_orcamento", _normalizar_estagio_orcamento(self.estagio_orcamento))
        object.__setattr__(self, "sangria_gravada", _decodificar_bool_estado(self.sangria_gravada))
        object.__setattr__(self, "ponteiros", _tupla_textos(self.ponteiros))
        object.__setattr__(self, "sinais", _tupla_textos(self.sinais))
        af_norm = tuple(self.afirmacoes) if isinstance(self.afirmacoes, (list, tuple)) else ()
        object.__setattr__(self, "afirmacoes", af_norm)

    def como_dict(self) -> dict[str, Any]:
        saida: dict[str, Any] = {
            "ordem_id": self.ordem_id,
            "superficie": self.superficie,
            "carimbo": self.carimbo,
            "aberto_em": self.aberto_em,
            "foco": dict(self.foco) if self.foco is not None else None,
            "pilha_processos": [dict(p) for p in self.pilha_processos],
            "leituras": dict(self.leituras),
            "alcas": dict(self.alcas),
            "cursores": dict(self.cursores),
            "contadores": dict(self.contadores),
            "atualizado_em": self.atualizado_em,
            "tokens_servidos": self.tokens_servidos,
            "estagio_orcamento": self.estagio_orcamento,
            "sangria_gravada": self.sangria_gravada,
        }
        if self.ponteiros:
            saida["ponteiros"] = list(self.ponteiros)
        if self.sinais:
            saida["sinais"] = list(self.sinais)
        if self.afirmacoes:
            saida["afirmacoes"] = list(self.afirmacoes)
        return saida

    @classmethod
    def de_dict(cls, dado: Mapping[str, Any]) -> SecaoSessao:
        pilha_raw = dado.get("pilha_processos")
        pilha = (
            tuple(dict(p) for p in pilha_raw if isinstance(p, Mapping))
            if isinstance(pilha_raw, list)
            else ()
        )
        return cls(
            ordem_id=str(dado.get("ordem_id") or ""),
            superficie=str(dado.get("superficie") or ""),
            carimbo=dado.get("carimbo"),
            aberto_em=str(dado.get("aberto_em") or ""),
            foco=dict(dado["foco"]) if isinstance(dado.get("foco"), Mapping) else None,
            pilha_processos=pilha,
            leituras=dict(dado["leituras"]) if isinstance(dado.get("leituras"), Mapping) else {},
            alcas=dict(dado["alcas"]) if isinstance(dado.get("alcas"), Mapping) else {},
            cursores=dict(dado["cursores"]) if isinstance(dado.get("cursores"), Mapping) else {},
            contadores=_contadores_padrao(
                dado.get("contadores") if isinstance(dado.get("contadores"), Mapping) else None
            ),
            atualizado_em=str(dado.get("atualizado_em") or ""),
            tokens_servidos=_decodificar_int_nao_neg(dado.get("tokens_servidos", 0)),
            estagio_orcamento=_normalizar_estagio_orcamento(dado.get("estagio_orcamento")),
            sangria_gravada=_decodificar_bool_estado(dado.get("sangria_gravada", False)),
            ponteiros=_tupla_textos(dado.get("ponteiros")),
            sinais=_tupla_textos(dado.get("sinais")),
            afirmacoes=tuple(dado["afirmacoes"]) if isinstance(dado.get("afirmacoes"), list) else (),
        )


def _normalizar_assunto(assunto: str) -> str:
    return _sem_acento(assunto).replace(" ", "-")


@dataclass(frozen=True)
class AfirmacaoDeTrabalho:
    """Afirmação, negativa ou decisão em formato de micropublicação na seção `trabalho`."""

    assunto: str
    enunciado: str = ""
    tipo: str = "afirmacao"
    id: str = ""
    quem: str = ""
    ocorrido_em: str = ""
    correlacao: str = ""
    sobre: str = ""
    apoio: tuple[str, ...] = ()
    etiqueta: tuple[str, ...] = ()
    responde_a: str | None = None
    relacao: str | None = None
    motivo: str | None = None

    def __post_init__(self) -> None:
        id_norm = (self.id or "").strip() or gerar_uuidv7()
        assunto_norm = (self.assunto or "").strip()
        tipo_norm = (self.tipo or "afirmacao").strip().lower()
        enunciado_norm = (self.enunciado or "").strip()
        relacao_norm = (self.relacao or "").strip().lower() or None
        responde_norm = (self.responde_a or "").strip() or None
        motivo_norm = (self.motivo or "").strip() or None

        if tipo_norm not in TIPOS_AFIRMACAO:
            raise ValueError(f"tipo de afirmação inválido: {tipo_norm!r}")
        if relacao_norm is not None and relacao_norm not in RELACOES_REVISAO:
            raise RevisaoInvalida(f"relação de revisão inválida: {relacao_norm!r}")
        if relacao_norm is not None and not responde_norm:
            raise RevisaoInvalida(f"relação {relacao_norm!r} exige responde_a")
        if responde_norm is not None and relacao_norm is None:
            raise RevisaoInvalida("responde_a exige relação (atualiza, corrige ou retrata)")
        if relacao_norm != "retrata" and not enunciado_norm:
            raise ValueError("enunciado da afirmação não pode ser vazio")

        object.__setattr__(self, "id", id_norm)
        object.__setattr__(self, "assunto", assunto_norm)
        object.__setattr__(self, "tipo", tipo_norm)
        object.__setattr__(self, "enunciado", enunciado_norm)
        object.__setattr__(self, "quem", (self.quem or "").strip())
        object.__setattr__(self, "ocorrido_em", (self.ocorrido_em or "").strip() or agora_iso())
        object.__setattr__(self, "correlacao", (self.correlacao or "").strip())
        object.__setattr__(self, "sobre", (self.sobre or "").strip())
        object.__setattr__(self, "apoio", _tupla_textos(self.apoio))
        object.__setattr__(self, "etiqueta", _tupla_textos(self.etiqueta))
        object.__setattr__(self, "responde_a", responde_norm)
        object.__setattr__(self, "relacao", relacao_norm)
        object.__setattr__(self, "motivo", motivo_norm)

    def como_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "assunto": self.assunto,
            "tipo": self.tipo,
            "enunciado": self.enunciado,
            "quem": self.quem,
            "ocorrido_em": self.ocorrido_em,
            "correlacao": self.correlacao,
            "sobre": self.sobre,
            "apoio": list(self.apoio),
            "etiqueta": list(self.etiqueta),
            "responde_a": self.responde_a,
            "relacao": self.relacao,
            "motivo": self.motivo,
        }

    @classmethod
    def de_dict(cls, dado: Mapping[str, Any]) -> AfirmacaoDeTrabalho:
        return cls(
            id=str(dado.get("id") or ""),
            assunto=str(dado.get("assunto") or ""),
            tipo=str(dado.get("tipo") or "afirmacao"),
            enunciado=str(dado.get("enunciado") or ""),
            quem=str(dado.get("quem") or ""),
            ocorrido_em=str(dado.get("ocorrido_em") or ""),
            correlacao=str(dado.get("correlacao") or ""),
            sobre=str(dado.get("sobre") or ""),
            apoio=_tupla_textos(dado.get("apoio")),
            etiqueta=_tupla_textos(dado.get("etiqueta")),
            responde_a=dado.get("responde_a"),
            relacao=dado.get("relacao"),
            motivo=dado.get("motivo"),
        )


def afirmacoes_vigentes(afirmacoes: Iterable[AfirmacaoDeTrabalho]) -> list[AfirmacaoDeTrabalho]:
    """Projeta apenas as afirmações vigentes, excluindo superadas por revisão não retratada e retratações."""
    lista = list(afirmacoes)
    retratadas = {a.responde_a for a in lista if a.relacao == "retrata" and a.responde_a}
    superadas = {
        a.responde_a
        for a in lista
        if a.responde_a and a.relacao in RELACOES_REVISAO and a.id not in retratadas
    }
    return [a for a in lista if a.relacao != "retrata" and a.id not in superadas]


def _resolver_revisao_afirmacao(atual: ItemDeTrabalho, bruto: dict[str, Any]) -> None:
    responde_a = (str(bruto.get("responde_a") or "")).strip() or None
    relacao = (str(bruto.get("relacao") or "")).strip().lower() or None
    if relacao is not None and not responde_a:
        raise RevisaoInvalida(f"relação {relacao!r} exige responde_a")
    if responde_a is not None and relacao is None:
        raise RevisaoInvalida("responde_a exige relação (atualiza, corrige ou retrata)")
    if responde_a is None:
        return
    alvo = next((a for a in atual.afirmacoes if a.id == responde_a), None)
    if alvo is None:
        raise RevisaoInvalida(f"afirmação alvo {responde_a!r} não encontrada em {atual.chave}")
    if alvo.relacao == "retrata":
        raise RevisaoInvalida(f"retratação {alvo.id!r} não pode ser revista")
    if not (str(bruto.get("assunto") or "")).strip():
        bruto["assunto"] = alvo.assunto


def _checar_sobreposicao_assunto(
    atual: ItemDeTrabalho, afirmacao: AfirmacaoDeTrabalho, *, independente: bool
) -> None:
    if afirmacao.responde_a is not None or independente:
        return
    chave_assunto = _normalizar_assunto(afirmacao.assunto)
    for vigente in afirmacoes_vigentes(atual.afirmacoes):
        if _normalizar_assunto(vigente.assunto) == chave_assunto:
            raise SobreposicaoDeAfirmacao(
                afirmacao.assunto,
                vigente_id=vigente.id,
                vigente=vigente,
            )


def _preparar_afirmacao_para_registro(
    atual: ItemDeTrabalho,
    entrada: AfirmacaoDeTrabalho | Mapping[str, Any],
    *,
    independente: bool,
) -> AfirmacaoDeTrabalho:
    bruto = entrada.como_dict() if isinstance(entrada, AfirmacaoDeTrabalho) else dict(entrada)
    _resolver_revisao_afirmacao(atual, bruto)
    if not (str(bruto.get("sobre") or "")).strip():
        bruto["sobre"] = atual.chave
    if not (str(bruto.get("quem") or "")).strip():
        bruto["quem"] = atual.cadeira
    afirmacao = AfirmacaoDeTrabalho.de_dict(bruto)
    if not afirmacao.assunto:
        raise ValueError("assunto da afirmação não pode ser vazio")
    _checar_sobreposicao_assunto(atual, afirmacao, independente=independente)
    return afirmacao


@dataclass(frozen=True)
class RascunhoDeTrabalho:
    """Rascunho efêmero guardado na memória de trabalho sob `<trabalho>/<nome>`."""

    trabalho: str
    nome: str
    conteudo: str
    versao: str
    autor_cadeira: str
    autor_sessao: str
    criado_em: str
    atualizado_em: str
    sha256: str
    pedidos: tuple[tuple[str, str, str], ...] = ()

    @property
    def chave(self) -> str:
        return f"{self.trabalho}/{self.nome}"

    def mapa_pedidos(self) -> dict[str, tuple[str, str]]:
        return {pid: (dig, ver) for pid, dig, ver in self.pedidos}

    def como_dict(self, *, incluir_conteudo: bool = True, incluir_pedidos: bool = False) -> dict[str, Any]:
        dado: dict[str, Any] = {
            "chave": self.chave,
            "trabalho": self.trabalho,
            "nome": self.nome,
            "versao": self.versao,
            "autor_cadeira": self.autor_cadeira,
            "autor_sessao": self.autor_sessao,
            "criado_em": self.criado_em,
            "atualizado_em": self.atualizado_em,
            "sha256": self.sha256,
        }
        if incluir_conteudo:
            dado["conteudo"] = self.conteudo
        if incluir_pedidos:
            dado["pedidos"] = [
                {"pedido": pid, "sha256": dig, "versao": ver} for pid, dig, ver in self.pedidos
            ]
        return dado

    @classmethod
    def de_dict(cls, dado: Mapping[str, Any]) -> RascunhoDeTrabalho:
        pedidos_raw = dado.get("pedidos")
        pedidos: list[tuple[str, str, str]] = []
        if isinstance(pedidos_raw, list):
            for item in pedidos_raw:
                if isinstance(item, Mapping) and item.get("pedido"):
                    pedidos.append(
                        (str(item["pedido"]), str(item.get("sha256") or ""), str(item.get("versao") or ""))
                    )
        conteudo = str(dado.get("conteudo") or "")
        return cls(
            trabalho=str(dado.get("trabalho") or ""),
            nome=str(dado.get("nome") or ""),
            conteudo=conteudo,
            versao=str(dado.get("versao") or ""),
            autor_cadeira=str(dado.get("autor_cadeira") or ""),
            autor_sessao=str(dado.get("autor_sessao") or ""),
            criado_em=str(dado.get("criado_em") or ""),
            atualizado_em=str(dado.get("atualizado_em") or ""),
            sha256=str(dado.get("sha256") or hashlib.sha256(conteudo.encode("utf-8")).hexdigest()),
            pedidos=tuple(pedidos[-LIMITE_PEDIDOS_RASCUNHO:]),
        )


@dataclass(frozen=True)
class ResultadoGravacaoRascunho:
    """Resultado de gravação de rascunho na memória de trabalho."""

    rascunho: RascunhoDeTrabalho
    ja_gravado: bool = False
    criado: bool = False


def _aplicar_escrita_rascunho(
    existente: RascunhoDeTrabalho | None,
    trabalho: str,
    nome: str,
    conteudo: str,
    meta: Mapping[str, Any],
) -> ResultadoGravacaoRascunho:
    autor_cadeira, autor_sessao, versao, pedido = _extrair_opcoes_rascunho(meta)
    validar_teto_rascunho(conteudo)
    digest = hashlib.sha256(conteudo.encode("utf-8")).hexdigest()
    pedido_limpo = (pedido or "").strip() or None
    versao_limpa = (versao or "").strip() or None

    if existente is not None:
        if pedido_limpo:
            registro = existente.mapa_pedidos().get(pedido_limpo)
            if registro is not None:
                dig_prev, ver_prev = registro
                if dig_prev == digest:
                    return ResultadoGravacaoRascunho(
                        rascunho=RascunhoDeTrabalho(
                            trabalho=existente.trabalho,
                            nome=existente.nome,
                            conteudo=existente.conteudo,
                            versao=ver_prev or existente.versao,
                            autor_cadeira=existente.autor_cadeira,
                            autor_sessao=existente.autor_sessao,
                            criado_em=existente.criado_em,
                            atualizado_em=existente.atualizado_em,
                            sha256=existente.sha256,
                            pedidos=existente.pedidos,
                        ),
                        ja_gravado=True,
                        criado=False,
                    )
                raise PedidoDivergente(trabalho, nome, pedido_limpo)
        if versao_limpa is None or versao_limpa != existente.versao:
            raise ConflitoDeVersao(
                trabalho, nome, versao_atual=existente.versao, versao_informada=versao_limpa
            )
    elif versao_limpa is not None:
        raise ConflitoDeVersao(trabalho, nome, versao_atual=None, versao_informada=versao_limpa)

    agora = agora_iso()
    nova_versao = f"v-{uuid.uuid4().hex[:12]}"
    pedidos_lista = list(existente.pedidos) if existente is not None else []
    if pedido_limpo:
        pedidos_lista = [item for item in pedidos_lista if item[0] != pedido_limpo]
        pedidos_lista.append((pedido_limpo, digest, nova_versao))
        pedidos_lista = pedidos_lista[-LIMITE_PEDIDOS_RASCUNHO:]
    novo = RascunhoDeTrabalho(
        trabalho=trabalho,
        nome=nome,
        conteudo=conteudo,
        versao=nova_versao,
        autor_cadeira=autor_cadeira.strip() or "sessao",
        autor_sessao=autor_sessao.strip() or "-",
        criado_em=existente.criado_em if existente is not None else agora,
        atualizado_em=agora,
        sha256=digest,
        pedidos=tuple(pedidos_lista),
    )
    return ResultadoGravacaoRascunho(rascunho=novo, ja_gravado=False, criado=(existente is None))


def _ordenar_rascunhos(itens: Iterable[RascunhoDeTrabalho]) -> list[RascunhoDeTrabalho]:
    return sorted(itens, key=lambda r: (r.trabalho, r.nome))


def validar_teto_corpo(
    corpo: str,
    *,
    teto_tokens: int = TETO_CORPO_TOKENS,
    teto: int | None = None,
) -> MedicaoTokens:
    """Valida o corpo do item em tokens usando `lib/tokenizador.py`."""
    limite = teto if teto is not None else teto_tokens
    medicao = medir_tokens(corpo)
    if medicao.tokens > limite:
        raise CorpoExcedido(
            f"corpo excede o teto da lousa ({medicao.tokens}/{limite} tokens): "
            "apague o que venceu antes de gravar"
        )
    return medicao


@dataclass(frozen=True)
class EdicaoDeCorpo:
    anexar: str | None = None
    antes: str | None = None
    depois: str | None = None
    substituir: str | None = None
    limpar: bool = False
    todos: bool = False


def _anexar_corpo(atual: str, trecho: str) -> str:
    if not atual:
        return trecho
    if atual.endswith("\n") or trecho.startswith("\n"):
        return atual + trecho
    return f"{atual}\n{trecho}"


def _trocar_trecho_corpo(atual: str, antes: str, depois: str | None, *, todos: bool) -> str:
    if not antes:
        raise ValueError("--antes não pode ser vazio")
    if depois is None:
        raise ValueError("--antes exige --depois (use --depois '' para apagar o trecho)")
    ocorrencias = atual.count(antes)
    if ocorrencias == 0:
        raise ValueError("trecho não encontrado no corpo do item")
    if ocorrencias > 1 and not todos:
        raise ValueError(
            f"trecho aparece {ocorrencias} vezes no corpo; informe mais contexto ou use --todos"
        )
    return atual.replace(antes, depois) if todos else atual.replace(antes, depois, 1)


def editar_corpo(atual: str, edicao: EdicaoDeCorpo, *, teto: int = TETO_CORPO_TOKENS) -> str:
    modos = sum(
        bool(cond)
        for cond in (
            edicao.limpar,
            edicao.substituir is not None,
            edicao.anexar is not None,
            edicao.antes is not None,
        )
    )
    if modos != 1:
        raise ValueError("informe exatamente uma operação: --anexar, --antes/--depois, --substituir ou --limpar")
    if edicao.limpar:
        novo = ""
    elif edicao.substituir is not None:
        novo = edicao.substituir
    elif edicao.anexar is not None:
        novo = _anexar_corpo(atual, edicao.anexar)
    else:
        novo = _trocar_trecho_corpo(atual, edicao.antes or "", edicao.depois, todos=edicao.todos)
    validar_teto_corpo(novo, teto=teto)
    return novo


def chave(sessao_id: str, entidade: str) -> str:
    return f"lousa:{{{sessao_id}}}:{entidade}"


def chave_trabalho(cadeira: str) -> str:
    return f"lousa:trabalho:{{{cadeira.strip()}}}"


def normalizar_card(card: int | str | None) -> str | None:
    if card is None:
        return None
    texto = str(card).strip().lstrip("#").strip()
    return texto or None


def chave_item_trabalho(card: int | str | None = None, turno: str | None = None) -> str:
    card_norm = normalizar_card(card)
    if card_norm:
        return f"card:{card_norm}"
    turno_norm = (turno or "").strip()
    if turno_norm:
        return f"turno:{turno_norm}"
    raise ValueError("chave do trabalho exige card ou id do turno")


def agora_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class Ocasiao:
    card: str | None = None
    pedido: str | None = None
    chapeu: str | None = None
    estado_card: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "card", normalizar_card(self.card))
        object.__setattr__(self, "pedido", (self.pedido or "").strip() or None)
        object.__setattr__(self, "chapeu", (self.chapeu or "").strip() or None)
        object.__setattr__(self, "estado_card", (self.estado_card or "").strip() or None)

    def vazia(self) -> bool:
        return not (self.card or self.pedido or self.chapeu)

    def como_dict(self) -> dict[str, str | None]:
        return {
            "card": self.card,
            "pedido": self.pedido,
            "chapeu": self.chapeu,
            "estado_card": self.estado_card,
        }

    @classmethod
    def de_dict(cls, dado: object) -> Ocasiao | None:
        if not isinstance(dado, dict):
            return None
        oc = cls(
            card=dado.get("card"),
            pedido=dado.get("pedido"),
            chapeu=dado.get("chapeu"),
            estado_card=dado.get("estado_card"),
        )
        return None if oc.vazia() and oc.estado_card is None else oc


def _validar_campos_item(
    chave_norm: str, cadeira_norm: str, situacao_norm: str, ocasiao: Ocasiao | None
) -> None:
    if not chave_norm:
        raise ValueError("chave do trabalho não pode ser vazia")
    if not cadeira_norm:
        raise ValueError("cadeira do trabalho não pode ser vazia")
    if situacao_norm not in SITUACOES_TRABALHO:
        raise ValueError(f"situação inválida: {situacao_norm!r}")
    if situacao_norm == "guardado" and (ocasiao is None or ocasiao.vazia()):
        raise OcasiaoAusente("ocasião de voltar falta para guardar o trabalho")


def _parsear_afirmacoes(bruto: Any) -> tuple[AfirmacaoDeTrabalho, ...]:
    if not isinstance(bruto, Iterable) or isinstance(bruto, (str, bytes, Mapping)):
        return ()
    saida: list[AfirmacaoDeTrabalho] = []
    for item in bruto:
        if isinstance(item, AfirmacaoDeTrabalho):
            saida.append(item)
        elif isinstance(item, Mapping):
            try:
                saida.append(AfirmacaoDeTrabalho.de_dict(item))
            except ValueError:
                continue
    return tuple(saida)


@dataclass(frozen=True)
class CaminhoDescartado:
    """Caminho descartado durante a fita acompanhado do motivo."""

    caminho: str
    motivo: str

    def __post_init__(self) -> None:
        caminho_norm = (self.caminho or "").strip()
        motivo_norm = (self.motivo or "").strip()
        if not caminho_norm or not motivo_norm:
            raise ValueError("caminho descartado exige 'caminho' e 'motivo' não vazios")
        object.__setattr__(self, "caminho", caminho_norm)
        object.__setattr__(self, "motivo", motivo_norm)

    def como_dict(self) -> dict[str, str]:
        return {"caminho": self.caminho, "motivo": self.motivo}


def _parsear_caminhos_descartados(bruto: Any) -> tuple[tuple[CaminhoDescartado, ...], bool]:
    if not isinstance(bruto, Iterable) or isinstance(bruto, (str, bytes, Mapping)):
        return (), False
    saida: list[CaminhoDescartado] = []
    motivo_invalido = False
    for entrada in bruto:
        if isinstance(entrada, CaminhoDescartado):
            saida.append(entrada)
        elif isinstance(entrada, Mapping):
            cam = str(entrada.get("caminho") or "").strip()
            mot = str(entrada.get("motivo") or "").strip()
            if cam and mot:
                saida.append(CaminhoDescartado(caminho=cam, motivo=mot))
            else:
                motivo_invalido = True
        else:
            motivo_invalido = True
    return tuple(saida), motivo_invalido


@dataclass(frozen=True)
class SangriaDeContexto:
    """Pacote estruturado de sangria de contexto entre fitas (até 600 tokens em JSON)."""

    foco: str
    decisoes_firmadas: tuple[str, ...]
    caminhos_descartados: tuple[CaminhoDescartado, ...]
    ponteiros_ativos: tuple[str, ...]
    proxima_jogada: str
    sessao_id: str | None = None
    gravada_em: str = ""

    def __post_init__(self) -> None:
        foco_norm = (self.foco or "").strip()
        decisoes = _tupla_textos(self.decisoes_firmadas)
        descartados, desc_invalido = _parsear_caminhos_descartados(self.caminhos_descartados)
        ponteiros = _tupla_textos(self.ponteiros_ativos)
        proxima_norm = (self.proxima_jogada or "").strip()
        faltantes: list[str] = []
        if not foco_norm:
            faltantes.append("foco")
        if not decisoes:
            faltantes.append("decisoes_firmadas")
        if desc_invalido:
            faltantes.append("caminhos_descartados (motivo obrigatório)")
        elif not descartados:
            faltantes.append("caminhos_descartados")
        if not ponteiros:
            faltantes.append("ponteiros_ativos")
        if not proxima_norm:
            faltantes.append("proxima_jogada")
        if faltantes:
            raise SangriaIncompleta(faltantes)
        sid_norm = (self.sessao_id or "").strip() or None if isinstance(self.sessao_id, str) else None
        gravada = (self.gravada_em or "").strip() or agora_iso()
        object.__setattr__(self, "foco", foco_norm)
        object.__setattr__(self, "decisoes_firmadas", decisoes)
        object.__setattr__(self, "caminhos_descartados", descartados)
        object.__setattr__(self, "ponteiros_ativos", ponteiros)
        object.__setattr__(self, "proxima_jogada", proxima_norm)
        object.__setattr__(self, "sessao_id", sid_norm)
        object.__setattr__(self, "gravada_em", gravada)

    def como_dict(self) -> dict[str, Any]:
        return {
            "foco": self.foco,
            "decisoes_firmadas": list(self.decisoes_firmadas),
            "caminhos_descartados": [c.como_dict() for c in self.caminhos_descartados],
            "ponteiros_ativos": list(self.ponteiros_ativos),
            "proxima_jogada": self.proxima_jogada,
            "sessao_id": self.sessao_id,
            "gravada_em": self.gravada_em,
        }

    @classmethod
    def de_dict(cls, dado: Mapping[str, Any]) -> SangriaDeContexto:
        return cls(
            foco=str(dado.get("foco") or ""),
            decisoes_firmadas=_tupla_textos(dado.get("decisoes_firmadas")),
            caminhos_descartados=dado.get("caminhos_descartados") or (),
            ponteiros_ativos=_tupla_textos(dado.get("ponteiros_ativos")),
            proxima_jogada=str(dado.get("proxima_jogada") or ""),
            sessao_id=dado.get("sessao_id"),
            gravada_em=str(dado.get("gravada_em") or ""),
        )

    @classmethod
    def de_dict_tolerante(cls, dado: object) -> SangriaDeContexto | None:
        if not isinstance(dado, Mapping):
            return None
        try:
            return cls.de_dict(dado)
        except ValueError:
            return None


def validar_teto_sangria(
    sangria: SangriaDeContexto,
    *,
    teto_tokens: int = TETO_SANGRIA_TOKENS,
) -> MedicaoTokens:
    """Valida o pacote estruturado de sangria em JSON sob teto em tokens."""
    serializada = json.dumps(sangria.como_dict(), ensure_ascii=False)
    medicao = medir_tokens(serializada)
    if medicao.tokens > teto_tokens:
        raise CorpoExcedido(
            f"sangria excede o teto ({medicao.tokens}/{teto_tokens} tokens): "
            "enxugue os campos mantendo apenas o estado mínimo retomável"
        )
    return medicao


@dataclass(frozen=True)
class ItemDeTrabalho:
    chave: str
    cadeira: str
    situacao: str = "em_curso"
    card: str | None = None
    turno: str | None = None
    estagio: str = ""
    proxima_jogada: str = ""
    corpo: str = ""
    chapeu: str | None = None
    ocasiao: Ocasiao | None = None
    guardado_em: str | None = None
    atualizado_em: str | None = None
    versao: int = 1
    criterio_fecho: str = ""
    sinais_chao_movido: tuple[str, ...] = ()
    ponteiros: tuple[str, ...] = ()
    afirmacoes: tuple[AfirmacaoDeTrabalho, ...] = ()
    sangria: SangriaDeContexto | None = None

    def __post_init__(self) -> None:
        chave_norm = (self.chave or "").strip()
        cadeira_norm = (self.cadeira or "").strip()
        situacao_norm = (self.situacao or "em_curso").strip()
        _validar_campos_item(chave_norm, cadeira_norm, situacao_norm, self.ocasiao)

        card_norm = normalizar_card(self.card) or (
            normalizar_card(chave_norm.split(":", 1)[1]) if chave_norm.startswith("card:") else None
        )
        turno_norm = (self.turno or "").strip() or (
            chave_norm.split(":", 1)[1].strip() if chave_norm.startswith("turno:") else None
        ) or None

        agora = agora_iso()
        atualizado = (self.atualizado_em or "").strip() or agora
        guardado = (self.guardado_em or "").strip() or (atualizado if situacao_norm == "guardado" else None)
        versao_norm = max(1, int(self.versao or 1))

        object.__setattr__(self, "chave", chave_norm)
        object.__setattr__(self, "cadeira", cadeira_norm)
        object.__setattr__(self, "situacao", situacao_norm)
        object.__setattr__(self, "card", card_norm)
        object.__setattr__(self, "turno", turno_norm)
        object.__setattr__(self, "estagio", (self.estagio or "").strip())
        object.__setattr__(self, "proxima_jogada", (self.proxima_jogada or "").strip())
        object.__setattr__(self, "corpo", "" if self.corpo is None else str(self.corpo))
        object.__setattr__(self, "chapeu", (self.chapeu or "").strip() or None)
        object.__setattr__(self, "guardado_em", guardado)
        object.__setattr__(self, "atualizado_em", atualizado)
        object.__setattr__(self, "versao", versao_norm)
        object.__setattr__(self, "criterio_fecho", (self.criterio_fecho or "").strip())
        object.__setattr__(self, "sinais_chao_movido", _tupla_textos(self.sinais_chao_movido))
        object.__setattr__(self, "ponteiros", _tupla_textos(self.ponteiros))
        object.__setattr__(self, "afirmacoes", _parsear_afirmacoes(self.afirmacoes))
        if isinstance(self.sangria, Mapping):
            object.__setattr__(self, "sangria", SangriaDeContexto.de_dict(self.sangria))
        elif not isinstance(self.sangria, SangriaDeContexto):
            object.__setattr__(self, "sangria", None)

    def como_dict(self) -> dict[str, Any]:
        return {
            "chave": self.chave,
            "cadeira": self.cadeira,
            "situacao": self.situacao,
            "card": self.card,
            "turno": self.turno,
            "estagio": self.estagio,
            "proxima_jogada": self.proxima_jogada,
            "corpo": self.corpo,
            "chapeu": self.chapeu,
            "ocasiao": self.ocasiao.como_dict() if self.ocasiao is not None else None,
            "guardado_em": self.guardado_em,
            "atualizado_em": self.atualizado_em,
            "versao": self.versao,
            "criterio_fecho": self.criterio_fecho,
            "sinais_chao_movido": list(self.sinais_chao_movido),
            "ponteiros": list(self.ponteiros),
            "afirmacoes": [a.como_dict() for a in self.afirmacoes],
            "sangria": self.sangria.como_dict() if self.sangria is not None else None,
        }

    @classmethod
    def de_dict(cls, dado: Mapping[str, Any]) -> ItemDeTrabalho:
        return cls(
            chave=str(dado.get("chave") or ""),
            cadeira=str(dado.get("cadeira") or ""),
            situacao=str(dado.get("situacao") or "em_curso"),
            card=dado.get("card"),
            turno=dado.get("turno"),
            estagio=str(dado.get("estagio") or ""),
            proxima_jogada=str(dado.get("proxima_jogada") or ""),
            corpo=str(dado.get("corpo") or ""),
            chapeu=dado.get("chapeu"),
            ocasiao=Ocasiao.de_dict(dado.get("ocasiao")),
            guardado_em=dado.get("guardado_em"),
            atualizado_em=dado.get("atualizado_em"),
            versao=int(dado.get("versao") or 1),
            criterio_fecho=str(dado.get("criterio_fecho") or ""),
            sinais_chao_movido=_tupla_textos(dado.get("sinais_chao_movido")),
            ponteiros=_tupla_textos(dado.get("ponteiros")),
            afirmacoes=_parsear_afirmacoes(dado.get("afirmacoes")),
            sangria=SangriaDeContexto.de_dict_tolerante(dado.get("sangria")),
        )


def _aplicar_escrita_trabalho(
    atual: ItemDeTrabalho | None,
    cadeira: str,
    item: ItemDeTrabalho,
    *,
    versao_esperada: int | str | None,
) -> ItemDeTrabalho:
    if item.situacao == "guardado" and (item.ocasiao is None or item.ocasiao.vazia()):
        raise OcasiaoAusente("ocasião de voltar falta para guardar o trabalho")
    validar_teto_corpo(item.corpo)
    if item.sangria is not None:
        validar_teto_sangria(item.sangria)
    esperada = None if versao_esperada is None else str(versao_esperada).strip()
    if esperada:
        if atual is None:
            raise ConflitoDeVersao(cadeira, item.chave, versao_atual=None, versao_informada=esperada)
        if str(atual.versao) != esperada:
            raise ConflitoDeVersao(
                cadeira, item.chave, versao_atual=str(atual.versao), versao_informada=esperada
            )
    nova_versao = (atual.versao + 1) if atual is not None else max(1, item.versao)
    dados = item.como_dict()
    dados["versao"] = nova_versao
    dados["atualizado_em"] = item.atualizado_em or agora_iso()
    return ItemDeTrabalho.de_dict(dados)


def _aplicar_registro_afirmacao(
    atual: ItemDeTrabalho | None,
    cadeira: str,
    chave_item: str,
    entrada: AfirmacaoDeTrabalho | Mapping[str, Any],
    opcoes: Mapping[str, Any],
) -> tuple[ItemDeTrabalho, AfirmacaoDeTrabalho]:
    if atual is None:
        raise KeyError(chave_item)
    independente, versao_esperada = _extrair_opcoes_afirmacao(opcoes)
    esperada = None if versao_esperada is None else str(versao_esperada).strip()
    if esperada and str(atual.versao) != esperada:
        raise ConflitoDeVersao(
            cadeira, chave_item, versao_atual=str(atual.versao), versao_informada=esperada
        )
    afirmacao = _preparar_afirmacao_para_registro(atual, entrada, independente=independente)
    dados = atual.como_dict()
    dados["afirmacoes"] = [a.como_dict() for a in (*atual.afirmacoes, afirmacao)]
    dados["versao"] = atual.versao + 1
    dados["atualizado_em"] = agora_iso()
    return ItemDeTrabalho.de_dict(dados), afirmacao


def _montar_abertura(
    sessao_id: str,
    roteiro: SecaoRoteiro | Mapping[str, Any],
    sessao: SecaoSessao | Mapping[str, Any],
) -> tuple[dict[str, Any], SecaoRoteiro, SecaoSessao]:
    rot = roteiro if isinstance(roteiro, SecaoRoteiro) else SecaoRoteiro.de_dict(roteiro)
    sec = sessao if isinstance(sessao, SecaoSessao) else SecaoSessao.de_dict(sessao)
    mapa_base: dict[str, Any] = {
        "sessao_id": sessao_id,
        "cadeira": rot.cadeira,
        "chapeu": rot.chapeu,
        "ordem_id": sec.ordem_id,
        "superficie": sec.superficie,
        "aberto_em": sec.aberto_em,
    }
    return mapa_base, rot, sec


def _roteiro_de_mapas(rot_mapa: Mapping[str, Any], mapa_base: Mapping[str, Any]) -> SecaoRoteiro | None:
    dados = dict(rot_mapa)
    if not dados:
        if not mapa_base:
            return None
        dados = {"cadeira": mapa_base.get("cadeira") or "", "chapeu": mapa_base.get("chapeu")}
    return SecaoRoteiro.de_dict(dados)


def _secao_de_mapas(sec_mapa: Mapping[str, Any], mapa_base: Mapping[str, Any]) -> SecaoSessao | None:
    dados = dict(sec_mapa)
    if not dados:
        if not mapa_base:
            return None
        dados = {
            "ordem_id": mapa_base.get("ordem_id") or "",
            "superficie": mapa_base.get("superficie") or "",
            "aberto_em": mapa_base.get("aberto_em") or "",
        }
    return SecaoSessao.de_dict(dados)


def _consolidar_sessao(
    sessao_id: str,
    mapa_base: Mapping[str, Any],
    roteiro_reg: Mapping[str, Any],
    sessao_reg: Mapping[str, Any],
) -> dict[str, Any]:
    rot_mapa = dict(roteiro_reg)
    if not rot_mapa.get("cadeira") and "cadeira" in mapa_base:
        rot_mapa["cadeira"] = mapa_base["cadeira"]
    if "chapeu" not in rot_mapa and "chapeu" in mapa_base:
        rot_mapa["chapeu"] = mapa_base["chapeu"]
    rot = SecaoRoteiro.de_dict(rot_mapa)

    sec_mapa = dict(sessao_reg)
    for campo in ("ordem_id", "superficie", "aberto_em"):
        if not sec_mapa.get(campo) and campo in mapa_base:
            sec_mapa[campo] = mapa_base[campo]
    sec = SecaoSessao.de_dict(sec_mapa)

    return {
        "sessao_id": sessao_id,
        "cadeira": rot.cadeira,
        "chapeu": rot.chapeu,
        "revisao_roteiro": rot.revisao,
        "roteiro": rot.como_dict(),
        "sessao": sec.como_dict(),
    }


def _aplicar_mudancas_roteiro(atual: SecaoRoteiro, mudancas: Mapping[str, Any]) -> SecaoRoteiro:
    _validar_chaves_opcoes(mudancas, _CAMPOS_ROTEIRO_ACEITOS, "atualizar_roteiro")
    dados = atual.como_dict()
    mudado: dict[str, Any] = {}
    for nome in _CAMPOS_ROTEIRO_MUTAVEIS:
        if nome in mudancas:
            valor = mudancas[nome]
            dados[nome] = valor
            mudado[nome] = valor
    delta_extra = mudancas.get("delta")
    if isinstance(delta_extra, Mapping) and delta_extra:
        mudado.update(dict(delta_extra))
    nova_revisao = atual.revisao + 1
    agora = agora_iso()
    dados["revisao"] = nova_revisao
    dados["atualizado_em"] = agora
    dados["ultimo_delta"] = {**mudado, "revisao": nova_revisao, "atualizado_em": agora}
    return SecaoRoteiro.de_dict(dados)


def _aplicar_mudancas_sessao(atual: SecaoSessao, mudancas: Mapping[str, Any]) -> SecaoSessao:
    _validar_chaves_opcoes(mudancas, _CAMPOS_SESSAO_ACEITOS, "atualizar_sessao")
    dados = atual.como_dict()
    if "foco" in mudancas:
        foco = mudancas["foco"]
        dados["foco"] = dict(foco) if isinstance(foco, Mapping) else None
    if "pilha_processos" in mudancas:
        pilha = mudancas["pilha_processos"]
        dados["pilha_processos"] = [dict(p) for p in pilha if isinstance(p, Mapping)]
    if "carimbo" in mudancas:
        dados["carimbo"] = mudancas["carimbo"]
    if "tokens_servidos" in mudancas:
        dados["tokens_servidos"] = _decodificar_int_nao_neg(mudancas["tokens_servidos"])
    if "estagio_orcamento" in mudancas:
        dados["estagio_orcamento"] = _normalizar_estagio_orcamento(mudancas["estagio_orcamento"])
    if "sangria_gravada" in mudancas:
        dados["sangria_gravada"] = _decodificar_bool_estado(mudancas["sangria_gravada"])
    if "ponteiros" in mudancas:
        dados["ponteiros"] = list(_tupla_textos(mudancas["ponteiros"]))
    if "sinais" in mudancas:
        dados["sinais"] = list(_tupla_textos(mudancas["sinais"]))
    if "afirmacoes" in mudancas:
        af = mudancas["afirmacoes"]
        dados["afirmacoes"] = list(af) if isinstance(af, (list, tuple)) else []
    for campo_mapa in ("leituras", "alcas", "cursores", "contadores"):
        extra = mudancas.get(campo_mapa)
        if isinstance(extra, Mapping) and extra:
            dados[campo_mapa] = {**dados[campo_mapa], **dict(extra)}
    dados["atualizado_em"] = agora_iso()
    return SecaoSessao.de_dict(dados)


def _empilhar_na_secao(atual: SecaoSessao, processo: Mapping[str, Any]) -> SecaoSessao:
    if len(atual.pilha_processos) >= TETO_PILHA_PROCESSOS:
        raise PilhaProcessosExcedida(
            f"pilha de processos já atingiu o teto de {TETO_PILHA_PROCESSOS} níveis"
        )
    return _aplicar_mudancas_sessao(atual, {"pilha_processos": [*atual.pilha_processos, dict(processo)]})


def _desempilhar_da_secao(
    atual: SecaoSessao, *, chave_processo: str | None = None
) -> tuple[dict[str, Any] | None, SecaoSessao]:
    pilha = list(atual.pilha_processos)
    if not pilha:
        return None, atual
    if chave_processo is None:
        removido = pilha.pop()
        return removido, _aplicar_mudancas_sessao(atual, {"pilha_processos": pilha})
    for idx in range(len(pilha) - 1, -1, -1):
        alvo = pilha[idx]
        if alvo.get("chave") == chave_processo or alvo.get("processo") == chave_processo:
            removido = pilha.pop(idx)
            return removido, _aplicar_mudancas_sessao(atual, {"pilha_processos": pilha})
    return None, atual


def _enriquecer_roteiro_de_legado(
    legado: Mapping[str, Any] | None, sessao_id: str, rot: SecaoRoteiro
) -> SecaoRoteiro:
    if not isinstance(legado, Mapping):
        return rot
    copia = rot.como_dict()
    mudou = False
    for ent in ENTIDADES:
        if not copia.get(ent):
            mapa = legado.get(chave(sessao_id, ent))
            if isinstance(mapa, Mapping) and mapa:
                copia[ent] = dict(mapa)
                mudou = True
    return SecaoRoteiro.de_dict(copia) if mudou else rot


def _listar_rascunhos_em_mapa(
    rascunhos: Mapping[str, Any], trabalho: str | None
) -> list[RascunhoDeTrabalho]:
    if trabalho is not None:
        trab_norm = normalizar_trabalho_rascunho(trabalho)
        por_trab = rascunhos.get(trab_norm)
        if not isinstance(por_trab, Mapping):
            return []
        return _ordenar_rascunhos(
            RascunhoDeTrabalho.de_dict(v) for v in por_trab.values() if isinstance(v, Mapping)
        )
    itens = [
        RascunhoDeTrabalho.de_dict(v)
        for por_trab in rascunhos.values()
        if isinstance(por_trab, Mapping)
        for v in por_trab.values()
        if isinstance(v, Mapping)
    ]
    return _ordenar_rascunhos(itens)


@runtime_checkable
class LousaDeRoteiro(Protocol):
    def ler_roteiro(self, sessao_id: str) -> SecaoRoteiro | None: ...
    def atualizar_roteiro(self, sessao_id: str, **mudancas: Any) -> SecaoRoteiro: ...


@runtime_checkable
class LousaDeSessao(Protocol):
    def existe_sessao(self, sessao_id: str) -> bool: ...
    def gravar_abertura_sessao(
        self,
        sessao_id: str,
        *,
        roteiro: SecaoRoteiro | Mapping[str, Any],
        sessao: SecaoSessao | Mapping[str, Any],
    ) -> None: ...
    def ler_secao_sessao(self, sessao_id: str) -> SecaoSessao | None: ...
    def ler_sessao_completa(self, sessao_id: str) -> dict[str, Any] | None: ...
    def atualizar_sessao(self, sessao_id: str, **mudancas: Any) -> SecaoSessao: ...
    def empilhar_processo(self, sessao_id: str, processo: Mapping[str, Any]) -> SecaoSessao: ...
    def desempilhar_processo(
        self, sessao_id: str, *, chave_processo: str | None = None
    ) -> tuple[dict[str, Any] | None, SecaoSessao]: ...
    def renovar_sessao(self, sessao_id: str, *, prazo_s: int = PRAZO_SESSAO_S) -> bool: ...
    def limpar_sessao(self, sessao_id: str) -> bool: ...
    def gravar_copia_chapeu(
        self, sessao_id: str, copia: CopiaDoChapeu | Mapping[str, Any]
    ) -> CopiaDoChapeu: ...
    def ler_copia_chapeu(self, sessao_id: str) -> CopiaDoChapeu | None: ...
    def ler_campo_sessao(self, sessao_id: str, campo: str) -> str: ...
    def gravar_campo_sessao(self, sessao_id: str, campo: str, valor: str) -> None: ...


@runtime_checkable
class LousaDeTrabalho(Protocol):
    def gravar_trabalho(
        self,
        cadeira: str,
        item: ItemDeTrabalho,
        *,
        versao_esperada: int | str | None = None,
    ) -> ItemDeTrabalho: ...
    def ler_trabalho(self, cadeira: str, chave_item: str) -> ItemDeTrabalho | None: ...
    def listar_trabalhos(self, cadeira: str, situacao: str | None = None) -> list[ItemDeTrabalho]: ...
    def apagar_trabalho(self, cadeira: str, chave_item: str) -> bool: ...
    def registrar_afirmacao(
        self,
        cadeira: str,
        chave_item: str,
        afirmacao: AfirmacaoDeTrabalho | Mapping[str, Any],
        **opcoes: Any,
    ) -> tuple[ItemDeTrabalho, AfirmacaoDeTrabalho]: ...


@runtime_checkable
class LousaDeRascunho(Protocol):
    """Protocolo da camada de rascunho na memória de trabalho."""

    def gravar_rascunho(
        self,
        trabalho: str,
        nome: str,
        conteudo: str,
        **meta: Any,
    ) -> ResultadoGravacaoRascunho: ...
    def ler_rascunho(self, trabalho: str, nome: str) -> RascunhoDeTrabalho | None: ...
    def listar_rascunhos(self, trabalho: str | None = None) -> list[RascunhoDeTrabalho]: ...
    def apagar_rascunho(self, trabalho: str, nome: str, *, versao: str) -> bool: ...
    def apagar_rascunhos_trabalho(self, trabalho: str) -> int: ...


@runtime_checkable
class LousaUnificada(LousaDeRoteiro, LousaDeSessao, LousaDeTrabalho, LousaDeRascunho, Protocol):
    """Protocolo completo do cliente único de lousa nas três seções e rascunhos."""


def _ordenar_itens(itens: list[ItemDeTrabalho]) -> list[ItemDeTrabalho]:
    return sorted(itens, key=lambda i: (i.atualizado_em or "", i.chave))


def _caminho_msg_mem_no_armario(armario: Path, host: str, porta: int) -> str:
    try:
        texto = armario.read_text(encoding="utf-8")
    except OSError as exc:
        raise Fora(f"memória de trabalho em {host}:{porta}: armário ausente em {armario}: {exc}") from None
    em_alvo = False
    for bruta in texto.splitlines():
        linha = bruta.strip()
        if linha.startswith("- nome:"):
            em_alvo = linha.split(":", 1)[1].strip().strip("\"'") == "motor/MSG_MEM_SENHA"
        elif em_alvo and linha.startswith("caminho:"):
            caminho = linha.split(":", 1)[1].strip().strip("\"'")
            if caminho:
                return caminho
    raise Fora(f"memória de trabalho em {host}:{porta}: motor/MSG_MEM_SENHA não declarado em {armario}")


def _ler_senha_msg_mem_stdlib(instancia_dir: Path | None, host: str, porta: int) -> str:
    inst = instancia_dir or Path(os.environ.get("PLATAFIRMA_INSTANCIA", "/srv/platafirma/casa"))
    release = Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))
    rel = _caminho_msg_mem_no_armario(release / "core" / "deploy" / "armario-de-chaves.yaml", host, porta)
    arq = Path(rel) if Path(rel).is_absolute() else inst / rel
    try:
        valor = arq.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise Fora(f"memória de trabalho em {host}:{porta}: segredo ausente em {arq}: {exc}") from None
    if not valor:
        raise Fora(f"memória de trabalho em {host}:{porta}: segredo vazio em {arq}")
    return valor


def _ler_resp2(f: BinaryIO) -> Any:
    linha = f.readline()
    if not linha.endswith(b"\r\n"):
        raise ValueError("resposta cortada")
    tipo, resto = linha[:1], linha[1:-2]
    if tipo == b"+":
        return resto.decode()
    if tipo == b"-":
        raise _ErroRESP2(resto.decode("utf-8", errors="replace"))
    if tipo == b":":
        return int(resto)
    if tipo == b"$":
        n = int(resto)
        if n < 0:
            return None
        return f.read(n + 2)[:-2].decode("utf-8", errors="replace")
    if tipo == b"*":
        n = int(resto)
        return None if n < 0 else [_ler_resp2(f) for _ in range(n)]
    raise ValueError(f"resposta desconhecida: {linha[:20]!r}")


def _parsear_itens_json(valores: Iterable[Any], situacao: str | None) -> list[ItemDeTrabalho]:
    itens: list[ItemDeTrabalho] = []
    for valor in valores:
        dado = valor
        if isinstance(valor, str):
            try:
                dado = json.loads(valor)
            except ValueError:
                continue
        if not isinstance(dado, dict):
            continue
        try:
            item = ItemDeTrabalho.de_dict(dado)
        except ValueError:
            continue
        if situacao is None or item.situacao == situacao:
            itens.append(item)
    return _ordenar_itens(itens)


class _ConexaoValkey:
    """Transporte RESP2 stdlib puro compartilhado entre Valkey da cadeira e da sessão."""

    host: str
    porta: int
    espera_s: float

    def _obter_senha(self) -> str:
        return ""

    @staticmethod
    def _codificar_comando(comando: tuple[object, ...]) -> bytes:
        partes = [str(p).encode("utf-8") for p in comando]
        return b"*%d\r\n" % len(partes) + b"".join(b"$%d\r\n%s\r\n" % (len(p), p) for p in partes)

    def _enviar_no_socket(self, sock: socket.socket, leitor: BinaryIO, comando: tuple[object, ...]) -> Any:
        sock.sendall(self._codificar_comando(comando))
        try:
            return _ler_resp2(leitor)
        except ValueError as erro:
            raise Fora(f"memória de trabalho em {self.host}:{self.porta}: {erro}") from None

    def _consultar_tipo_chave(self, chave_alvo: str) -> str:
        if not chave_alvo:
            return "desconhecido"
        senha = self._obter_senha()
        envio: list[tuple[object, ...]] = (
            [("AUTH", "default", senha), ("TYPE", chave_alvo)] if senha else [("TYPE", chave_alvo)]
        )
        carga = b"".join(self._codificar_comando(cmd) for cmd in envio)
        try:
            with socket.create_connection((self.host, self.porta), timeout=self.espera_s) as s, s.makefile("rb") as f:
                s.sendall(carga)
                respostas = [_ler_resp2(f) for _ in envio]
            tipo = respostas[-1]
            return str(tipo).strip() or "desconhecido"
        except (OSError, ValueError, _ErroRESP2):
            return "desconhecido"

    def _construir_tipo_incompativel(self, cmd_nome: str, chave_alvo: str) -> TipoIncompativel:
        nome_cmd = cmd_nome.upper()
        return TipoIncompativel(
            chave_alvo,
            tipo_encontrado=self._consultar_tipo_chave(chave_alvo),
            tipo_esperado=_TIPO_ESPERADO_POR_COMANDO.get(nome_cmd, "desconhecido"),
            origem=f"{nome_cmd} em {self.host}:{self.porta}",
        )

    def _manda(self, comandos: list[tuple[object, ...]]) -> list[Any]:
        senha = self._obter_senha()
        envio = [("AUTH", "default", senha), *comandos] if senha else list(comandos)
        carga = b"".join(self._codificar_comando(comando) for comando in envio)
        wrongtype: tuple[str, str] | None = None
        try:
            with socket.create_connection((self.host, self.porta), timeout=self.espera_s) as s, s.makefile("rb") as f:
                s.sendall(carga)
                respostas: list[Any] = []
                for cmd in envio:
                    try:
                        respostas.append(_ler_resp2(f))
                    except _ErroRESP2 as erro:
                        texto = str(erro)
                        if texto.startswith("WRONGTYPE"):
                            if wrongtype is None:
                                cmd_nome = str(cmd[0]).upper() if cmd else ""
                                chave_alvo = str(cmd[1]) if len(cmd) > 1 else ""
                                wrongtype = (cmd_nome, chave_alvo)
                            respostas.append(None)
                            continue
                        raise ValueError(texto) from None
        except (OSError, ValueError) as erro:
            msg = str(erro).replace(senha, "[redigido]") if senha else str(erro)
            raise Fora(f"memória de trabalho em {self.host}:{self.porta}: {msg}") from None
        if wrongtype is not None:
            raise self._construir_tipo_incompativel(wrongtype[0], wrongtype[1])
        return respostas[1:] if senha else respostas

    def _executar_transacao_hash(
        self,
        chave_hash: str,
        campo: str,
        transformar: Callable[[Any], tuple[Any, list[tuple[object, ...]]]],
        ao_conflito: Callable[[Any, Any], ConflitoDeVersao],
    ) -> Any:
        senha = self._obter_senha()
        try:
            with (
                socket.create_connection((self.host, self.porta), timeout=self.espera_s) as sock,
                sock.makefile("rb") as leitor,
            ):
                if senha:
                    self._enviar_no_socket(sock, leitor, ("AUTH", "default", senha))
                self._enviar_no_socket(sock, leitor, ("WATCH", chave_hash))
                bruto = self._enviar_no_socket(sock, leitor, ("HGET", chave_hash, campo))
                try:
                    resultado, comandos = transformar(bruto)
                except Exception:
                    self._enviar_no_socket(sock, leitor, ("UNWATCH",))
                    raise
                if not comandos:
                    self._enviar_no_socket(sock, leitor, ("UNWATCH",))
                    return resultado
                self._enviar_no_socket(sock, leitor, ("MULTI",))
                for cmd in comandos:
                    self._enviar_no_socket(sock, leitor, cmd)
                exec_resp = self._enviar_no_socket(sock, leitor, ("EXEC",))
                if exec_resp is None:
                    bruto_pos = self._enviar_no_socket(sock, leitor, ("HGET", chave_hash, campo))
                    raise ao_conflito(bruto, bruto_pos)
                return resultado
        except _ErroRESP2 as erro:
            texto = str(erro)
            if texto.startswith("WRONGTYPE"):
                raise self._construir_tipo_incompativel("HGET", chave_hash) from None
            msg = texto.replace(senha, "[redigido]") if senha else texto
            raise Fora(f"memória de trabalho em {self.host}:{self.porta}: {msg}") from None
        except OSError as erro:
            msg = str(erro).replace(senha, "[redigido]") if senha else str(erro)
            raise Fora(f"memória de trabalho em {self.host}:{self.porta}: {msg}") from None

    def ping(self) -> bool:
        """Confirma conectividade com a instância Valkey alvo."""
        self._manda([("PING",)])
        return True

    def _tipo_chave(self, chave_alvo: str) -> str:
        tipo = self._manda([("TYPE", chave_alvo)])[0]
        return str(tipo).strip() or "none"

    def _scan_chaves(self, padrao: str, *, contagem: int = 200) -> list[str]:
        cursor = "0"
        encontradas: set[str] = set()
        while True:
            resp = self._manda([("SCAN", cursor, "MATCH", padrao, "COUNT", str(contagem))])[0]
            if not isinstance(resp, list) or len(resp) < _SCAN_RESP_LEN:
                raise Fora(f"memória de trabalho em {self.host}:{self.porta}: resposta SCAN inválida")
            cursor = str(resp[0])
            lote = resp[1] if isinstance(resp[1], list) else []
            for ch in lote:
                if ch:
                    encontradas.add(str(ch))
            if cursor == "0":
                break
        return sorted(encontradas)

    def _ler_hash_bruto(self, chave_alvo: str) -> dict[str, str]:
        plano = self._manda([("HGETALL", chave_alvo)])[0] or []
        return {str(k): str(v) for k, v in zip(plano[0::2], plano[1::2], strict=False)}

    def _ler_set_bruto(self, chave_alvo: str) -> set[str]:
        membros = self._manda([("SMEMBERS", chave_alvo)])[0] or []
        return {str(m) for m in membros if m is not None}


class _OperacoesTrabalhoRascunho:
    """Operações de trabalho e rascunhos sobre o Valkey da cadeira devolvido por `_alvo_cadeira`."""

    def _alvo_cadeira(self) -> _ConexaoValkey:
        raise NotImplementedError

    @staticmethod
    def _decodificar_item(chave_item: str, bruto: Any) -> ItemDeTrabalho | None:
        if not bruto:
            return None
        try:
            dado = json.loads(bruto) if isinstance(bruto, str) else bruto
        except ValueError as erro:
            raise Fora(f"item {chave_item} ilegível na lousa: {erro}") from None
        return ItemDeTrabalho.de_dict(dado) if isinstance(dado, Mapping) else None

    @staticmethod
    def _decodificar_rascunho(bruto: Any) -> RascunhoDeTrabalho | None:
        if not bruto:
            return None
        try:
            dado = json.loads(bruto) if isinstance(bruto, str) else bruto
        except ValueError as erro:
            raise Fora(f"rascunho ilegível na lousa: {erro}") from None
        return RascunhoDeTrabalho.de_dict(dado) if isinstance(dado, Mapping) else None

    def _executar_transacao_trabalho(
        self,
        cadeira: str,
        chave_item: str,
        transformar: Callable[[ItemDeTrabalho | None], tuple[Any, ItemDeTrabalho]],
    ) -> Any:
        chave_hash = chave_trabalho(cadeira)

        def _passo(bruto: Any) -> tuple[Any, list[tuple[object, ...]]]:
            atual = self._decodificar_item(chave_item, bruto)
            resultado, item_final = transformar(atual)
            carga = json.dumps(item_final.como_dict(), ensure_ascii=False)
            return resultado, [("HSET", chave_hash, chave_item, carga)]

        def _conflito(bruto: Any, bruto_pos: Any) -> ConflitoDeVersao:
            atual = self._decodificar_item(chave_item, bruto)
            atual_pos = self._decodificar_item(chave_item, bruto_pos)
            return ConflitoDeVersao(
                cadeira,
                chave_item,
                versao_atual=str(atual_pos.versao) if atual_pos else None,
                versao_informada=str(atual.versao) if atual else None,
            )

        return self._alvo_cadeira()._executar_transacao_hash(chave_hash, chave_item, _passo, _conflito)

    def gravar_trabalho(
        self,
        cadeira: str,
        item: ItemDeTrabalho,
        *,
        versao_esperada: int | str | None = None,
    ) -> ItemDeTrabalho:
        """Grava ou atualiza item de trabalho na lousa da cadeira com versão otimista."""

        def _passo(atual: ItemDeTrabalho | None) -> tuple[ItemDeTrabalho, ItemDeTrabalho]:
            gravado = _aplicar_escrita_trabalho(atual, cadeira, item, versao_esperada=versao_esperada)
            return gravado, gravado

        return self._executar_transacao_trabalho(cadeira, item.chave, _passo)

    def registrar_afirmacao(
        self,
        cadeira: str,
        chave_item: str,
        afirmacao: AfirmacaoDeTrabalho | Mapping[str, Any],
        **opcoes: Any,
    ) -> tuple[ItemDeTrabalho, AfirmacaoDeTrabalho]:
        """Registra afirmação, revisão ou retratação sobre um item de trabalho."""

        def _passo(atual: ItemDeTrabalho | None) -> tuple[tuple[ItemDeTrabalho, AfirmacaoDeTrabalho], ItemDeTrabalho]:
            novo_item, nova_af = _aplicar_registro_afirmacao(atual, cadeira, chave_item, afirmacao, opcoes)
            return (novo_item, nova_af), novo_item

        return self._executar_transacao_trabalho(cadeira, chave_item, _passo)

    def ler_trabalho(self, cadeira: str, chave_item: str) -> ItemDeTrabalho | None:
        """Lê um item de trabalho pela chave no Valkey da cadeira."""
        bruto = self._alvo_cadeira()._manda([("HGET", chave_trabalho(cadeira), chave_item)])[0]
        return self._decodificar_item(chave_item, bruto)

    def listar_trabalhos(self, cadeira: str, situacao: str | None = None) -> list[ItemDeTrabalho]:
        """Lista itens de trabalho da cadeira, opcionalmente filtrados por situação."""
        plano = self._alvo_cadeira()._manda([("HGETALL", chave_trabalho(cadeira))])[0] or []
        bruto = dict(zip(plano[0::2], plano[1::2], strict=False))
        return _parsear_itens_json(bruto.values(), situacao)

    def apagar_trabalho(self, cadeira: str, chave_item: str) -> bool:
        """Remove um item de trabalho do Valkey da cadeira."""
        removidos = self._alvo_cadeira()._manda([("HDEL", chave_trabalho(cadeira), chave_item)])[0]
        return bool(removidos)

    def cadeiras_com_trabalho(self, chave_item: str) -> list[str]:
        """Lista as cadeiras que mantêm `chave_item` aberto em `lousa:trabalho:*`."""
        alvo = self._alvo_cadeira()
        chaves_hash = alvo._scan_chaves("lousa:trabalho:*")
        if not chaves_hash:
            return []
        respostas = alvo._manda([("HEXISTS", ch, chave_item) for ch in chaves_hash])
        cadeiras: list[str] = []
        for ch, existe in zip(chaves_hash, respostas, strict=False):
            if not existe:
                continue
            sufixo = ch.removeprefix("lousa:trabalho:")
            cad = sufixo[1:-1] if sufixo.startswith("{") and sufixo.endswith("}") else sufixo
            if cad:
                cadeiras.append(cad)
        return sorted(cadeiras)

    def _executar_transacao_rascunho(
        self,
        chave_hash: str,
        nome: str,
        transformar: Callable[[RascunhoDeTrabalho | None], tuple[Any, list[tuple[object, ...]]]],
    ) -> Any:
        def _passo(bruto: Any) -> tuple[Any, list[tuple[object, ...]]]:
            atual = self._decodificar_rascunho(bruto)
            return transformar(atual)

        def _conflito(bruto: Any, bruto_pos: Any) -> ConflitoDeVersao:
            atual = self._decodificar_rascunho(bruto)
            atual_pos = self._decodificar_rascunho(bruto_pos)
            return ConflitoDeVersao(
                chave_hash.removeprefix("lousa:rascunho:"),
                nome,
                versao_atual=atual_pos.versao if atual_pos else None,
                versao_informada=atual.versao if atual else None,
            )

        return self._alvo_cadeira()._executar_transacao_hash(chave_hash, nome, _passo, _conflito)

    def gravar_rascunho(
        self,
        trabalho: str,
        nome: str,
        conteudo: str,
        **meta: Any,
    ) -> ResultadoGravacaoRascunho:
        """Grava ou atualiza rascunho de trabalho no Valkey da cadeira com controle otimista."""
        trab_norm = normalizar_trabalho_rascunho(trabalho)
        nome_norm = validar_nome_rascunho(nome)
        chave_hash = chave_rascunhos_trabalho(trab_norm)

        def _passo(atual: RascunhoDeTrabalho | None) -> tuple[ResultadoGravacaoRascunho, list[tuple[object, ...]]]:
            res = _aplicar_escrita_rascunho(atual, trab_norm, nome_norm, conteudo, meta)
            if res.ja_gravado:
                return res, []
            carga = json.dumps(res.rascunho.como_dict(incluir_conteudo=True, incluir_pedidos=True), ensure_ascii=False)
            return res, [
                ("HSET", chave_hash, nome_norm, carga),
                ("SADD", CHAVE_RASCUNHOS_TRABALHOS, trab_norm),
            ]

        return self._executar_transacao_rascunho(chave_hash, nome_norm, _passo)

    def ler_rascunho(self, trabalho: str, nome: str) -> RascunhoDeTrabalho | None:
        """Lê um rascunho de trabalho pelo par trabalho/nome no Valkey da cadeira."""
        trab_norm = normalizar_trabalho_rascunho(trabalho)
        nome_norm = validar_nome_rascunho(nome)
        bruto = self._alvo_cadeira()._manda([("HGET", chave_rascunhos_trabalho(trab_norm), nome_norm)])[0]
        return self._decodificar_rascunho(bruto)

    def listar_rascunhos(self, trabalho: str | None = None) -> list[RascunhoDeTrabalho]:
        """Lista rascunhos de um trabalho ou de todos os trabalhos registrados."""
        alvo = self._alvo_cadeira()
        if trabalho is not None:
            trabalhos = [normalizar_trabalho_rascunho(trabalho)]
        else:
            membros = alvo._manda([("SMEMBERS", CHAVE_RASCUNHOS_TRABALHOS)])[0] or []
            trabalhos = sorted(str(m) for m in membros if m)
        if not trabalhos:
            return []
        respostas = alvo._manda([("HGETALL", chave_rascunhos_trabalho(t)) for t in trabalhos])
        itens: list[RascunhoDeTrabalho] = []
        for plano in respostas:
            if not plano:
                continue
            bruto = dict(zip(plano[0::2], plano[1::2], strict=False))
            for val in bruto.values():
                rasc = self._decodificar_rascunho(val)
                if rasc is not None:
                    itens.append(rasc)
        return _ordenar_rascunhos(itens)

    def apagar_rascunho(self, trabalho: str, nome: str, *, versao: str) -> bool:
        """Apaga um rascunho conferindo a versão otimista informada."""
        trab_norm = normalizar_trabalho_rascunho(trabalho)
        nome_norm = validar_nome_rascunho(nome)
        chave_hash = chave_rascunhos_trabalho(trab_norm)
        versao_limpa = (versao or "").strip()

        def _passo(atual: RascunhoDeTrabalho | None) -> tuple[bool, list[tuple[object, ...]]]:
            if atual is None:
                raise RascunhoInexistente(trab_norm, nome_norm)
            if not versao_limpa or versao_limpa != atual.versao:
                raise ConflitoDeVersao(
                    trab_norm, nome_norm, versao_atual=atual.versao, versao_informada=versao_limpa or None
                )
            return True, [("HDEL", chave_hash, nome_norm)]

        removido = bool(self._executar_transacao_rascunho(chave_hash, nome_norm, _passo))
        if removido:
            alvo = self._alvo_cadeira()
            restantes = alvo._manda([("HLEN", chave_hash)])[0]
            if not restantes:
                alvo._manda([("SREM", CHAVE_RASCUNHOS_TRABALHOS, trab_norm)])
        return removido

    def apagar_rascunhos_trabalho(self, trabalho: str) -> int:
        """Apaga todos os rascunhos vinculados a um trabalho e devolve a contagem removida."""
        trab_norm = normalizar_trabalho_rascunho(trabalho)
        chave_hash = chave_rascunhos_trabalho(trab_norm)
        alvo = self._alvo_cadeira()
        qtd = int(alvo._manda([("HLEN", chave_hash)])[0] or 0)
        alvo._manda([("DEL", chave_hash), ("SREM", CHAVE_RASCUNHOS_TRABALHOS, trab_norm)])
        return qtd


class LousaCadeira(_ConexaoValkey, _OperacoesTrabalhoRascunho):
    """Cliente dedicado do Valkey da cadeira (motor-msg) para itens de trabalho e rascunhos.

    Opera sobre `lousa:trabalho:{<cadeira>}`, `lousa:rascunho:<trabalho>` e
    `lousa:rascunhos:trabalhos` em `FILA_REDIS_HOST:FILA_REDIS_PORT` (padrão 127.0.0.1:6379),
    sem ler `MEM_REDIS_*` nem `motor/MSG_MEM_SENHA` e sem expor métodos de sessão.
    """

    def __init__(
        self,
        host: str | None = None,
        porta: int | None = None,
        espera_s: float = 2.0,
    ) -> None:
        self.host = host or os.environ.get("FILA_REDIS_HOST", "127.0.0.1")
        self.porta = int(porta or os.environ.get("FILA_REDIS_PORT", "6379"))
        self.espera_s = espera_s

    def _alvo_cadeira(self) -> _ConexaoValkey:
        return self


class Lousa(_ConexaoValkey, _OperacoesTrabalhoRascunho):
    """Cliente do estado de sessão na porta 6380 que delega trabalho e rascunhos a LousaCadeira."""

    def __init__(
        self,
        host: str | None = None,
        porta: int | None = None,
        espera_s: float = 2.0,
        *,
        senha: str | None = None,
        instancia_dir: Path | None = None,
    ) -> None:
        self.host = host or os.environ.get("MEM_REDIS_HOST", "127.0.0.1")
        self.porta = int(porta or os.environ.get("MEM_REDIS_PORT", "6380"))
        self.espera_s = espera_s
        self._senha = senha
        self._instancia_dir = instancia_dir
        self._cadeira = LousaCadeira(espera_s=espera_s)

    def _alvo_cadeira(self) -> _ConexaoValkey:
        return self._cadeira

    def _obter_senha(self) -> str:
        if self._senha is not None:
            return self._senha
        return _ler_senha_msg_mem_stdlib(self._instancia_dir, self.host, self.porta)

    def _ler_hash_ou_json(self, chave_alvo: str, *, como_secao: bool = False) -> dict[str, Any]:
        try:
            plano = self._manda([("HGETALL", chave_alvo)])[0]
            return _decodificar_hash_mapa(plano, modo_secao=como_secao)
        except TipoIncompativel as erro:
            if erro.tipo_encontrado != "string":
                raise
            bruto = self._manda([("GET", chave_alvo)])[0]
            return _decodificar_json_mapa(bruto)

    def _ler_string_legada(self, chave_alvo: str) -> dict[str, Any]:
        if self._consultar_tipo_chave(chave_alvo) != "string":
            return {}
        bruto = self._manda([("GET", chave_alvo)])[0]
        return _decodificar_json_mapa(bruto)

    def _comandos_expirar_sessao(self, sessao_id: str, ttl: str) -> list[tuple[object, ...]]:
        return [("EXPIRE", ch, ttl) for ch in chaves_sessao_canonicas(sessao_id)]

    def _ler_sessao_base(self, sessao_id: str) -> dict[str, Any]:
        vinculo = self._ler_hash_ou_json(chave_vinculo_sessao(sessao_id))
        if vinculo:
            return vinculo
        return self._ler_hash_ou_json(chave_sessao_legada(sessao_id))

    def _gravar_sessao_base(
        self,
        sessao_id: str,
        mapa: Mapping[str, Any],
        *,
        remover_campos: Iterable[str] = (),
        prazo_s: int = PRAZO_SESSAO_S,
    ) -> None:
        chave_s = chave_vinculo_sessao(sessao_id)
        pares = _serializar_campos_hash(mapa)
        comandos: list[tuple[object, ...]] = []
        if pares:
            comandos.append(("HSET", chave_s, *pares))
        for campo in remover_campos:
            comandos.append(("HDEL", chave_s, campo))
        comandos.append(("EXPIRE", chave_s, str(prazo_s)))
        try:
            self._manda(comandos)
        except TipoIncompativel as erro:
            if erro.tipo_encontrado != "string":
                raise
            legado = _decodificar_json_mapa(self._manda([("GET", chave_s)])[0])
            for campo in remover_campos:
                legado.pop(campo, None)
            legado.update({k: v for k, v in mapa.items() if v is not None})
            pares_conv = _serializar_campos_hash(legado)
            conv: list[tuple[object, ...]] = [("DEL", chave_s)]
            if pares_conv:
                conv.append(("HSET", chave_s, *pares_conv))
            conv.append(("EXPIRE", chave_s, str(prazo_s)))
            self._manda(conv)

    def _gravar_hash_secao(
        self,
        chave_alvo: str,
        pares: list[str],
        sessao_id: str,
        *,
        substituir: bool = False,
        prazo_s: int = PRAZO_SESSAO_S,
    ) -> None:
        ttl = str(prazo_s)
        comandos: list[tuple[object, ...]] = []
        if substituir:
            comandos.append(("DEL", chave_alvo))
        if pares:
            comandos.append(("HSET", chave_alvo, *pares))
        comandos.extend(self._comandos_expirar_sessao(sessao_id, ttl))
        try:
            self._manda(comandos)
        except TipoIncompativel as erro:
            if erro.tipo_encontrado != "string":
                raise
            conv: list[tuple[object, ...]] = [("DEL", chave_alvo)]
            if pares:
                conv.append(("HSET", chave_alvo, *pares))
            conv.extend(self._comandos_expirar_sessao(sessao_id, ttl))
            self._manda(conv)

    def _ler_roteiro_bruto(self, sessao_id: str) -> dict[str, Any]:
        bruto = self._ler_hash_ou_json(chave_roteiro_sessao(sessao_id), como_secao=True)
        if not bruto:
            bruto = self._ler_string_legada(chave(sessao_id, "roteiro"))
        return _normalizar_roteiro_lido(bruto) if bruto else {}

    def _ler_estado_bruto(self, sessao_id: str) -> dict[str, Any]:
        bruto = self._ler_hash_ou_json(chave_estado_sessao(sessao_id), como_secao=True)
        if not bruto:
            bruto = self._ler_string_legada(chave(sessao_id, "sessao"))
        return _normalizar_estado_lido(bruto) if bruto else {}

    def _enriquecer_roteiro_legado(self, sessao_id: str, rot: SecaoRoteiro) -> SecaoRoteiro:
        faltando = [ent for ent in ENTIDADES if not getattr(rot, ent)]
        if not faltando:
            return rot
        try:
            respostas = self._manda([("HGETALL", chave(sessao_id, ent)) for ent in faltando])
        except (Fora, TipoIncompativel):
            return rot
        dados = rot.como_dict()
        mudou = False
        for ent, plano in zip(faltando, respostas, strict=False):
            mapa = _decodificar_hash_mapa(plano)
            if mapa:
                dados[ent] = mapa
                mudou = True
        return SecaoRoteiro.de_dict(dados) if mudou else rot

    def existe_sessao(self, sessao_id: str) -> bool:
        chaves = (*chaves_sessao_canonicas(sessao_id), chave_sessao_legada(sessao_id))
        res = self._manda([("EXISTS", ch) for ch in chaves])
        return any(bool(x) for x in res)

    def gravar_abertura_sessao(
        self,
        sessao_id: str,
        *,
        roteiro: SecaoRoteiro | Mapping[str, Any],
        sessao: SecaoSessao | Mapping[str, Any],
    ) -> None:
        mapa_base, rot, sec = _montar_abertura(sessao_id, roteiro, sessao)
        self._gravar_sessao_base(sessao_id, mapa_base, prazo_s=PRAZO_SESSAO_S)
        rot_pares = _serializar_secao_hash({**rot.como_dict(), "deltas": []})
        est_pares = _serializar_secao_hash(_campos_estado_para_hash(sec, revisao_inicial=1))
        ttl = str(PRAZO_SESSAO_S)
        self._manda(
            [
                ("DEL", chave_roteiro_sessao(sessao_id)),
                ("HSET", chave_roteiro_sessao(sessao_id), *rot_pares),
                ("DEL", chave_estado_sessao(sessao_id)),
                ("HSET", chave_estado_sessao(sessao_id), *est_pares),
                *self._comandos_expirar_sessao(sessao_id, ttl),
            ]
        )

    def ler_roteiro(self, sessao_id: str) -> SecaoRoteiro | None:
        rot_mapa = self._ler_roteiro_bruto(sessao_id)
        mapa_base = {} if rot_mapa else self._ler_sessao_base(sessao_id)
        rot = _roteiro_de_mapas(rot_mapa, mapa_base)
        return self._enriquecer_roteiro_legado(sessao_id, rot) if rot is not None else None

    def ler_secao_sessao(self, sessao_id: str) -> SecaoSessao | None:
        sec_mapa = self._ler_estado_bruto(sessao_id)
        mapa_base = {} if sec_mapa else self._ler_sessao_base(sessao_id)
        return _secao_de_mapas(sec_mapa, mapa_base)

    def ler_sessao_completa(self, sessao_id: str) -> dict[str, Any] | None:
        mapa_base = self._ler_sessao_base(sessao_id)
        rot_mapa = self._ler_roteiro_bruto(sessao_id)
        sec_mapa = self._ler_estado_bruto(sessao_id)
        if not mapa_base and not rot_mapa and not sec_mapa:
            return None
        consolidado = _consolidar_sessao(sessao_id, mapa_base, rot_mapa, sec_mapa)
        rot_enriq = self._enriquecer_roteiro_legado(sessao_id, SecaoRoteiro.de_dict(consolidado["roteiro"]))
        consolidado["roteiro"] = rot_enriq.como_dict()
        return consolidado

    def atualizar_roteiro(self, sessao_id: str, **mudancas: Any) -> SecaoRoteiro:
        atual = self.ler_roteiro(sessao_id)
        if atual is None:
            raise KeyError(sessao_id)
        novo = _aplicar_mudancas_roteiro(atual, mudancas)
        mapa_base = self._ler_sessao_base(sessao_id)
        mapa_base["sessao_id"] = sessao_id
        mapa_base["cadeira"] = novo.cadeira
        remover = ("chapeu",) if novo.chapeu is None else ()
        if novo.chapeu is not None:
            mapa_base["chapeu"] = novo.chapeu
        self._gravar_sessao_base(sessao_id, mapa_base, remover_campos=remover, prazo_s=PRAZO_SESSAO_S)
        rot_pares = _serializar_secao_hash(novo.como_dict())
        self._gravar_hash_secao(chave_roteiro_sessao(sessao_id), rot_pares, sessao_id)
        return novo

    def atualizar_sessao(self, sessao_id: str, **mudancas: Any) -> SecaoSessao:
        atual = self.ler_secao_sessao(sessao_id)
        if atual is None:
            raise KeyError(sessao_id)
        novo = _aplicar_mudancas_sessao(atual, mudancas)
        est_pares = _serializar_secao_hash(_campos_estado_para_hash(novo))
        self._gravar_hash_secao(chave_estado_sessao(sessao_id), est_pares, sessao_id)
        return novo

    def empilhar_processo(self, sessao_id: str, processo: Mapping[str, Any]) -> SecaoSessao:
        atual = self.ler_secao_sessao(sessao_id)
        if atual is None:
            raise KeyError(sessao_id)
        novo = _empilhar_na_secao(atual, processo)
        return self.atualizar_sessao(sessao_id, pilha_processos=novo.pilha_processos)

    def desempilhar_processo(
        self, sessao_id: str, *, chave_processo: str | None = None
    ) -> tuple[dict[str, Any] | None, SecaoSessao]:
        atual = self.ler_secao_sessao(sessao_id)
        if atual is None:
            raise KeyError(sessao_id)
        removido, novo = _desempilhar_da_secao(atual, chave_processo=chave_processo)
        if removido is not None:
            novo = self.atualizar_sessao(sessao_id, pilha_processos=novo.pilha_processos)
        return removido, novo

    def gravar_copia_chapeu(
        self, sessao_id: str, copia: CopiaDoChapeu | Mapping[str, Any]
    ) -> CopiaDoChapeu:
        obj = copia if isinstance(copia, CopiaDoChapeu) else CopiaDoChapeu.de_dict(copia)
        carga = json.dumps(obj.como_dict(), ensure_ascii=False)
        ttl = str(PRAZO_SESSAO_S)
        self._manda(
            [
                ("SET", chave_chapeu_sessao(sessao_id), carga, "EX", ttl),
                *self._comandos_expirar_sessao(sessao_id, ttl),
            ]
        )
        return obj

    def ler_copia_chapeu(self, sessao_id: str) -> CopiaDoChapeu | None:
        bruto = self._manda([("GET", chave_chapeu_sessao(sessao_id))])[0]
        if not bruto:
            return None
        mapa = _decodificar_json_mapa(bruto)
        if not mapa or not mapa.get("chapeu"):
            return None
        return CopiaDoChapeu.de_dict(mapa)

    def renovar_sessao(self, sessao_id: str, *, prazo_s: int = PRAZO_SESSAO_S) -> bool:
        res = self._manda(self._comandos_expirar_sessao(sessao_id, str(prazo_s)))
        return any(bool(x) for x in res)

    def limpar_sessao(self, sessao_id: str) -> bool:
        removidas = self._manda([("DEL", *_chaves_para_limpar_sessao(sessao_id))])[0]
        return bool(removidas)

    def _ler_campo_em_chave(self, chave_alvo: str, campo: str) -> str | None:
        try:
            bruto = self._manda([("HGET", chave_alvo, campo)])[0]
        except TipoIncompativel as erro:
            if erro.tipo_encontrado != "string":
                raise
            legado = _decodificar_json_mapa(self._manda([("GET", chave_alvo)])[0])
            val = str(legado.get(campo) or "").strip()
            return val or None
        return str(bruto or "").strip() if bruto is not None else None

    def ler_campo_sessao(self, sessao_id: str, campo: str) -> str:
        val = self._ler_campo_em_chave(chave_vinculo_sessao(sessao_id), campo)
        if val is not None:
            return val
        leg = self._ler_campo_em_chave(chave_sessao_legada(sessao_id), campo)
        return leg or ""

    def gravar_campo_sessao(self, sessao_id: str, campo: str, valor: str) -> None:
        if sessao_id and campo:
            self._gravar_sessao_base(sessao_id, {campo: str(valor)}, prazo_s=PRAZO_SESSAO_S)




def _sessao_presente_no_estado(dado: Mapping[str, Any], sessao_id: str) -> bool:
    chaves = set(dado.get("chaves") or [])
    base = dado.get("sessoes") if isinstance(dado.get("sessoes"), Mapping) else {}
    roteiros = dado.get("roteiros") if isinstance(dado.get("roteiros"), Mapping) else {}
    sec = dado.get("sessao_sec") if isinstance(dado.get("sessao_sec"), Mapping) else {}
    return (
        chave_vinculo_sessao(sessao_id) in chaves
        or chave_sessao_legada(sessao_id) in chaves
        or sessao_id in base
        or sessao_id in roteiros
        or sessao_id in sec
    )


def _gravar_abertura_no_estado(
    dado: dict[str, Any],
    sessao_id: str,
    roteiro: SecaoRoteiro | Mapping[str, Any],
    sessao: SecaoSessao | Mapping[str, Any],
) -> None:
    mapa_base, rot, sec = _montar_abertura(sessao_id, roteiro, sessao)
    chaves = list(dado.get("chaves") or [])
    chave_s = chave_da_sessao(sessao_id)
    if chave_s not in chaves:
        chaves.append(chave_s)
    dado["chaves"] = chaves
    dado.setdefault("sessoes", {})[sessao_id] = {**mapa_base, "prazo_s": PRAZO_SESSAO_S}
    dado.setdefault("roteiros", {})[sessao_id] = {**rot.como_dict(), "prazo_s": PRAZO_SESSAO_S}
    dado.setdefault("sessao_sec", {})[sessao_id] = {**sec.como_dict(), "prazo_s": PRAZO_SESSAO_S}


def _ler_roteiro_no_estado(dado: Mapping[str, Any], sessao_id: str) -> SecaoRoteiro | None:
    if not _sessao_presente_no_estado(dado, sessao_id):
        return None
    roteiros = dado.get("roteiros") if isinstance(dado.get("roteiros"), Mapping) else {}
    base = dado.get("sessoes") if isinstance(dado.get("sessoes"), Mapping) else {}
    rot = _roteiro_de_mapas(
        _decodificar_json_mapa(roteiros.get(sessao_id)),
        _decodificar_json_mapa(base.get(sessao_id)),
    )
    return _enriquecer_roteiro_de_legado(dado.get("legado"), sessao_id, rot) if rot is not None else None


def _ler_secao_no_estado(dado: Mapping[str, Any], sessao_id: str) -> SecaoSessao | None:
    if not _sessao_presente_no_estado(dado, sessao_id):
        return None
    sec_tab = dado.get("sessao_sec") if isinstance(dado.get("sessao_sec"), Mapping) else {}
    base = dado.get("sessoes") if isinstance(dado.get("sessoes"), Mapping) else {}
    return _secao_de_mapas(
        _decodificar_json_mapa(sec_tab.get(sessao_id)),
        _decodificar_json_mapa(base.get(sessao_id)),
    )


def _ler_sessao_completa_no_estado(dado: Mapping[str, Any], sessao_id: str) -> dict[str, Any] | None:
    if not _sessao_presente_no_estado(dado, sessao_id):
        return None
    base = dado.get("sessoes") if isinstance(dado.get("sessoes"), Mapping) else {}
    roteiros = dado.get("roteiros") if isinstance(dado.get("roteiros"), Mapping) else {}
    sec_tab = dado.get("sessao_sec") if isinstance(dado.get("sessao_sec"), Mapping) else {}
    consolidado = _consolidar_sessao(
        sessao_id,
        _decodificar_json_mapa(base.get(sessao_id)),
        _decodificar_json_mapa(roteiros.get(sessao_id)),
        _decodificar_json_mapa(sec_tab.get(sessao_id)),
    )
    rot_enriq = _enriquecer_roteiro_de_legado(
        dado.get("legado"), sessao_id, SecaoRoteiro.de_dict(consolidado["roteiro"])
    )
    consolidado["roteiro"] = rot_enriq.como_dict()
    return consolidado


def _atualizar_roteiro_no_estado(
    dado: dict[str, Any], sessao_id: str, mudancas: Mapping[str, Any]
) -> SecaoRoteiro:
    atual = _ler_roteiro_no_estado(dado, sessao_id)
    if atual is None:
        raise KeyError(sessao_id)
    novo = _aplicar_mudancas_roteiro(atual, mudancas)
    dado.setdefault("roteiros", {})[sessao_id] = {**novo.como_dict(), "prazo_s": PRAZO_SESSAO_S}
    tab_base = dado.setdefault("sessoes", {})
    mapa_base = _decodificar_json_mapa(tab_base.get(sessao_id))
    mapa_base.update(
        {"sessao_id": sessao_id, "cadeira": novo.cadeira, "chapeu": novo.chapeu, "prazo_s": PRAZO_SESSAO_S}
    )
    tab_base[sessao_id] = mapa_base
    tab_sec = dado.get("sessao_sec")
    if isinstance(tab_sec, dict) and isinstance(tab_sec.get(sessao_id), dict):
        tab_sec[sessao_id]["prazo_s"] = PRAZO_SESSAO_S
    return novo


def _atualizar_sessao_no_estado(
    dado: dict[str, Any], sessao_id: str, mudancas: Mapping[str, Any]
) -> SecaoSessao:
    atual = _ler_secao_no_estado(dado, sessao_id)
    if atual is None:
        raise KeyError(sessao_id)
    novo = _aplicar_mudancas_sessao(atual, mudancas)
    dado.setdefault("sessao_sec", {})[sessao_id] = {**novo.como_dict(), "prazo_s": PRAZO_SESSAO_S}
    for secao in ("sessoes", "roteiros"):
        tab = dado.get(secao)
        if isinstance(tab, dict) and isinstance(tab.get(sessao_id), dict):
            tab[sessao_id]["prazo_s"] = PRAZO_SESSAO_S
    return novo


def _limpar_sessao_no_estado(dado: dict[str, Any], sessao_id: str) -> bool:
    alvos_chaves = set(_chaves_para_limpar_sessao(sessao_id))
    encontrou = False
    chaves_orig = list(dado.get("chaves") or [])
    chaves_novas = [c for c in chaves_orig if c not in alvos_chaves]
    if len(chaves_novas) != len(chaves_orig):
        encontrou = True
    dado["chaves"] = chaves_novas
    for secao in ("roteiros", "sessao_sec", "sessoes", "chapeus"):
        tab = dado.get(secao)
        if isinstance(tab, dict) and sessao_id in tab:
            del tab[sessao_id]
            encontrou = True
    legado = dado.get("legado")
    if isinstance(legado, dict):
        for chave_leg in _chaves_legadas_da_sessao(sessao_id):
            if chave_leg in legado:
                del legado[chave_leg]
                encontrou = True
    return encontrou


def _gravar_trabalho_no_estado(
    dado: dict[str, Any],
    cadeira: str,
    item: ItemDeTrabalho,
    *,
    versao_esperada: int | str | None,
) -> ItemDeTrabalho:
    cad = cadeira.strip()
    trabalhos = dado.setdefault("trabalhos", {})
    por_cadeira = trabalhos.setdefault(cad, {})
    atual_dict = por_cadeira.get(item.chave)
    atual = ItemDeTrabalho.de_dict(atual_dict) if isinstance(atual_dict, Mapping) else None
    gravado = _aplicar_escrita_trabalho(atual, cad, item, versao_esperada=versao_esperada)
    por_cadeira[item.chave] = gravado.como_dict()
    return gravado


def _registrar_afirmacao_no_estado(
    dado: dict[str, Any],
    cadeira: str,
    chave_item: str,
    afirmacao: AfirmacaoDeTrabalho | Mapping[str, Any],
    opcoes: Mapping[str, Any],
) -> tuple[ItemDeTrabalho, AfirmacaoDeTrabalho]:
    cad = cadeira.strip()
    trabalhos = dado.setdefault("trabalhos", {})
    por_cadeira = trabalhos.setdefault(cad, {})
    atual_dict = por_cadeira.get(chave_item)
    atual = ItemDeTrabalho.de_dict(atual_dict) if isinstance(atual_dict, Mapping) else None
    novo_item, nova_af = _aplicar_registro_afirmacao(atual, cad, chave_item, afirmacao, opcoes)
    por_cadeira[chave_item] = novo_item.como_dict()
    return novo_item, nova_af


def _gravar_rascunho_no_estado(
    dado: dict[str, Any],
    trabalho: str,
    nome: str,
    conteudo: str,
    meta: Mapping[str, Any],
) -> ResultadoGravacaoRascunho:
    trab_norm = normalizar_trabalho_rascunho(trabalho)
    nome_norm = validar_nome_rascunho(nome)
    rascunhos = dado.setdefault("rascunhos", {})
    por_trab = rascunhos.setdefault(trab_norm, {})
    atual_dict = por_trab.get(nome_norm)
    atual = RascunhoDeTrabalho.de_dict(atual_dict) if isinstance(atual_dict, Mapping) else None
    res = _aplicar_escrita_rascunho(atual, trab_norm, nome_norm, conteudo, meta)
    if not res.ja_gravado:
        por_trab[nome_norm] = res.rascunho.como_dict(incluir_conteudo=True, incluir_pedidos=True)
    return res


def _apagar_rascunho_no_estado(
    dado: dict[str, Any], trabalho: str, nome: str, *, versao: str
) -> bool:
    trab_norm = normalizar_trabalho_rascunho(trabalho)
    nome_norm = validar_nome_rascunho(nome)
    versao_limpa = (versao or "").strip()
    rascunhos = dado.get("rascunhos")
    por_trab = rascunhos.get(trab_norm) if isinstance(rascunhos, dict) else None
    atual_dict = por_trab.get(nome_norm) if isinstance(por_trab, dict) else None
    if not isinstance(atual_dict, Mapping):
        raise RascunhoInexistente(trab_norm, nome_norm)
    atual = RascunhoDeTrabalho.de_dict(atual_dict)
    if not versao_limpa or versao_limpa != atual.versao:
        raise ConflitoDeVersao(
            trab_norm, nome_norm, versao_atual=atual.versao, versao_informada=versao_limpa or None
        )
    del por_trab[nome_norm]
    if not por_trab:
        del rascunhos[trab_norm]
    return True


class _LousaSobreEstado:
    """Implementação comum das três seções e rascunhos sobre um dicionário de estado."""

    def _ler_estado(self) -> dict[str, Any]:
        raise NotImplementedError

    def _alterar_estado(
        self,
        acao: Callable[[dict[str, Any]], Any],
        *,
        criar_se_ausente: bool = False,
    ) -> Any:
        raise NotImplementedError

    def existe_sessao(self, sessao_id: str) -> bool:
        return _sessao_presente_no_estado(self._ler_estado(), sessao_id)

    def gravar_abertura_sessao(
        self,
        sessao_id: str,
        *,
        roteiro: SecaoRoteiro | Mapping[str, Any],
        sessao: SecaoSessao | Mapping[str, Any],
    ) -> None:
        self._alterar_estado(
            lambda d: _gravar_abertura_no_estado(d, sessao_id, roteiro, sessao),
            criar_se_ausente=True,
        )

    def ler_roteiro(self, sessao_id: str) -> SecaoRoteiro | None:
        return _ler_roteiro_no_estado(self._ler_estado(), sessao_id)

    def ler_secao_sessao(self, sessao_id: str) -> SecaoSessao | None:
        return _ler_secao_no_estado(self._ler_estado(), sessao_id)

    def ler_sessao_completa(self, sessao_id: str) -> dict[str, Any] | None:
        return _ler_sessao_completa_no_estado(self._ler_estado(), sessao_id)

    def atualizar_roteiro(self, sessao_id: str, **mudancas: Any) -> SecaoRoteiro:
        return self._alterar_estado(lambda d: _atualizar_roteiro_no_estado(d, sessao_id, mudancas))

    def atualizar_sessao(self, sessao_id: str, **mudancas: Any) -> SecaoSessao:
        return self._alterar_estado(lambda d: _atualizar_sessao_no_estado(d, sessao_id, mudancas))

    def empilhar_processo(self, sessao_id: str, processo: Mapping[str, Any]) -> SecaoSessao:
        def _acao(d: dict[str, Any]) -> SecaoSessao:
            atual = _ler_secao_no_estado(d, sessao_id)
            if atual is None:
                raise KeyError(sessao_id)
            novo = _empilhar_na_secao(atual, processo)
            return _atualizar_sessao_no_estado(d, sessao_id, {"pilha_processos": novo.pilha_processos})

        return self._alterar_estado(_acao)

    def desempilhar_processo(
        self, sessao_id: str, *, chave_processo: str | None = None
    ) -> tuple[dict[str, Any] | None, SecaoSessao]:
        def _acao(d: dict[str, Any]) -> tuple[dict[str, Any] | None, SecaoSessao]:
            atual = _ler_secao_no_estado(d, sessao_id)
            if atual is None:
                raise KeyError(sessao_id)
            removido, novo = _desempilhar_da_secao(atual, chave_processo=chave_processo)
            if removido is not None:
                novo = _atualizar_sessao_no_estado(d, sessao_id, {"pilha_processos": novo.pilha_processos})
            return removido, novo

        return self._alterar_estado(_acao)

    def gravar_copia_chapeu(
        self, sessao_id: str, copia: CopiaDoChapeu | Mapping[str, Any]
    ) -> CopiaDoChapeu:
        obj = copia if isinstance(copia, CopiaDoChapeu) else CopiaDoChapeu.de_dict(copia)

        def _acao(d: dict[str, Any]) -> CopiaDoChapeu:
            d.setdefault("chapeus", {})[sessao_id] = {**obj.como_dict(), "prazo_s": PRAZO_SESSAO_S}
            return obj

        return self._alterar_estado(_acao, criar_se_ausente=True)

    def ler_copia_chapeu(self, sessao_id: str) -> CopiaDoChapeu | None:
        dado = self._ler_estado()
        tab = dado.get("chapeus")
        if not isinstance(tab, Mapping) or sessao_id not in tab:
            return None
        mapa = _decodificar_json_mapa(tab.get(sessao_id))
        if not mapa or not mapa.get("chapeu"):
            return None
        return CopiaDoChapeu.de_dict(mapa)

    def renovar_sessao(self, sessao_id: str, *, prazo_s: int = PRAZO_SESSAO_S) -> bool:
        def _acao(d: dict[str, Any]) -> bool:
            if not _sessao_presente_no_estado(d, sessao_id):
                return False
            for secao in ("sessoes", "roteiros", "sessao_sec", "chapeus"):
                tab = d.get(secao)
                if isinstance(tab, dict) and isinstance(tab.get(sessao_id), dict):
                    tab[sessao_id]["prazo_s"] = prazo_s
            return True

        return bool(self._alterar_estado(_acao))

    def limpar_sessao(self, sessao_id: str) -> bool:
        return bool(self._alterar_estado(lambda d: _limpar_sessao_no_estado(d, sessao_id)))

    def ler_campo_sessao(self, sessao_id: str, campo: str) -> str:
        dado = self._ler_estado()
        tab = dado.get("sessoes")
        mapa = tab[sessao_id] if isinstance(tab, dict) and sessao_id in tab else None
        return str(mapa.get(campo) or "").strip() if isinstance(mapa, dict) else ""

    def gravar_campo_sessao(self, sessao_id: str, campo: str, valor: str) -> None:
        if not sessao_id or not campo:
            return

        def _acao(d: dict[str, Any]) -> None:
            d.setdefault("sessoes", {}).setdefault(sessao_id, {})[campo] = str(valor)

        self._alterar_estado(_acao, criar_se_ausente=True)

    def gravar_trabalho(
        self,
        cadeira: str,
        item: ItemDeTrabalho,
        *,
        versao_esperada: int | str | None = None,
    ) -> ItemDeTrabalho:
        return self._alterar_estado(
            lambda d: _gravar_trabalho_no_estado(d, cadeira, item, versao_esperada=versao_esperada),
            criar_se_ausente=True,
        )

    def registrar_afirmacao(
        self,
        cadeira: str,
        chave_item: str,
        afirmacao: AfirmacaoDeTrabalho | Mapping[str, Any],
        **opcoes: Any,
    ) -> tuple[ItemDeTrabalho, AfirmacaoDeTrabalho]:
        return self._alterar_estado(
            lambda d: _registrar_afirmacao_no_estado(d, cadeira, chave_item, afirmacao, opcoes)
        )

    def ler_trabalho(self, cadeira: str, chave_item: str) -> ItemDeTrabalho | None:
        dado = self._ler_estado()
        trabalhos = dado.get("trabalhos")
        por_cadeira = trabalhos.get(cadeira.strip()) if isinstance(trabalhos, dict) else None
        item_dict = por_cadeira.get(chave_item) if isinstance(por_cadeira, dict) else None
        return ItemDeTrabalho.de_dict(item_dict) if isinstance(item_dict, dict) else None

    def listar_trabalhos(self, cadeira: str, situacao: str | None = None) -> list[ItemDeTrabalho]:
        dado = self._ler_estado()
        trabalhos = dado.get("trabalhos")
        por_cadeira = trabalhos.get(cadeira.strip()) if isinstance(trabalhos, dict) else None
        if not isinstance(por_cadeira, dict):
            return []
        return _parsear_itens_json(por_cadeira.values(), situacao)

    def apagar_trabalho(self, cadeira: str, chave_item: str) -> bool:
        cad = cadeira.strip()

        def _acao(d: dict[str, Any]) -> bool:
            trabalhos = d.get("trabalhos")
            por_cadeira = trabalhos.get(cad) if isinstance(trabalhos, dict) else None
            if not isinstance(por_cadeira, dict) or chave_item not in por_cadeira:
                return False
            del por_cadeira[chave_item]
            return True

        return bool(self._alterar_estado(_acao))

    def cadeiras_com_trabalho(self, chave_item: str) -> list[str]:
        dado = self._ler_estado()
        trabalhos = dado.get("trabalhos")
        if not isinstance(trabalhos, dict):
            return []
        return sorted(
            cad
            for cad, por_cadeira in trabalhos.items()
            if isinstance(por_cadeira, dict) and chave_item in por_cadeira
        )

    def gravar_rascunho(
        self,
        trabalho: str,
        nome: str,
        conteudo: str,
        **meta: Any,
    ) -> ResultadoGravacaoRascunho:
        return self._alterar_estado(
            lambda d: _gravar_rascunho_no_estado(d, trabalho, nome, conteudo, meta),
            criar_se_ausente=True,
        )

    def ler_rascunho(self, trabalho: str, nome: str) -> RascunhoDeTrabalho | None:
        trab_norm = normalizar_trabalho_rascunho(trabalho)
        nome_norm = validar_nome_rascunho(nome)
        dado = self._ler_estado()
        rascunhos = dado.get("rascunhos")
        por_trab = rascunhos.get(trab_norm) if isinstance(rascunhos, dict) else None
        item = por_trab.get(nome_norm) if isinstance(por_trab, dict) else None
        return RascunhoDeTrabalho.de_dict(item) if isinstance(item, Mapping) else None

    def listar_rascunhos(self, trabalho: str | None = None) -> list[RascunhoDeTrabalho]:
        dado = self._ler_estado()
        rascunhos = dado.get("rascunhos")
        return _listar_rascunhos_em_mapa(rascunhos, trabalho) if isinstance(rascunhos, Mapping) else []

    def apagar_rascunho(self, trabalho: str, nome: str, *, versao: str) -> bool:
        return bool(self._alterar_estado(lambda d: _apagar_rascunho_no_estado(d, trabalho, nome, versao=versao)))

    def apagar_rascunhos_trabalho(self, trabalho: str) -> int:
        trab_norm = normalizar_trabalho_rascunho(trabalho)

        def _acao(d: dict[str, Any]) -> int:
            rascunhos = d.get("rascunhos")
            if not isinstance(rascunhos, dict) or trab_norm not in rascunhos:
                return 0
            por_trab = rascunhos.pop(trab_norm)
            return len(por_trab) if isinstance(por_trab, dict) else 0

        return int(self._alterar_estado(_acao))


class LousaEmMemoria(_LousaSobreEstado):
    def __init__(self, *, fora: bool = False) -> None:
        self.fora = fora
        self._estado: dict[str, Any] = {
            "chaves": [],
            "sessoes": {},
            "roteiros": {},
            "sessao_sec": {},
            "chapeus": {},
            "legado": {},
            "trabalhos": {},
            "rascunhos": {},
        }
        self._trabalhos: dict[str, dict[str, Any]] = self._estado["trabalhos"]
        self._rascunhos: dict[str, dict[str, Any]] = self._estado["rascunhos"]

    def _ler_estado(self) -> dict[str, Any]:
        if self.fora:
            raise Fora("memória de trabalho fora (memória)")
        return self._estado

    def _alterar_estado(
        self,
        acao: Callable[[dict[str, Any]], Any],
        *,
        criar_se_ausente: bool = False,
    ) -> Any:
        _ = criar_se_ausente
        return acao(self._ler_estado())


class LousaFixtura(_LousaSobreEstado):
    def __init__(self, caminho: str | Path) -> None:
        self.caminho = Path(caminho)

    def _ler_estado(self) -> dict[str, Any]:
        try:
            dado = json.loads(self.caminho.read_text(encoding="utf-8"))
        except (OSError, ValueError) as erro:
            raise Fora(f"fixtura da memória ilegível: {erro}") from None
        if not isinstance(dado, dict):
            raise Fora("fixtura da memória fora de forma")
        if dado.get("fora"):
            raise Fora("memória de trabalho fora (fixtura)")
        return dado

    def _gravar(self, dado: dict[str, Any]) -> None:
        pasta = self.caminho.parent
        pasta.mkdir(parents=True, exist_ok=True)
        fd, tmp_nome = tempfile.mkstemp(prefix=".lousa-", suffix=".json", dir=str(pasta))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as arq:
                json.dump(dado, arq, ensure_ascii=False)
                arq.flush()
                os.fsync(arq.fileno())
            os.replace(tmp_nome, self.caminho)
        except OSError as erro:
            try:
                os.unlink(tmp_nome)
            except OSError:
                pass
            raise Fora(f"falha ao gravar fixtura da memória: {erro}") from None

    def _alterar_estado(
        self,
        acao: Callable[[dict[str, Any]], Any],
        *,
        criar_se_ausente: bool = False,
    ) -> Any:
        lock_path = self.caminho.with_suffix(self.caminho.suffix + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+", encoding="utf-8") as lk:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            try:
                dado = {} if (criar_se_ausente and not self.caminho.exists()) else self._ler_estado()
                antes = json.dumps(dado, sort_keys=True, ensure_ascii=False)
                resultado = acao(dado)
                depois = json.dumps(dado, sort_keys=True, ensure_ascii=False)
                if depois != antes or (criar_se_ausente and not self.caminho.exists()):
                    self._gravar(dado)
                return resultado
            finally:
                fcntl.flock(lk.fileno(), fcntl.LOCK_UN)


def lousa_da_cadeira() -> LousaCadeira | LousaFixtura:
    """Devolve o cliente do Valkey da cadeira (motor-msg) ou a fixtura de teste quando configurada."""
    fixtura = (os.environ.get("PF_VALKEY_FIXTURE") or "").strip()
    return LousaFixtura(fixtura) if fixtura else LousaCadeira()


def lousa_do_ambiente() -> Lousa | LousaFixtura:
    """Devolve o cliente de sessão (6380) com delegação de lousa para a cadeira (6379) ou a fixtura."""
    fixtura = (os.environ.get("PF_VALKEY_FIXTURE") or "").strip()
    return LousaFixtura(fixtura) if fixtura else Lousa()


def _sem_acento(texto: str) -> str:
    nfd = unicodedata.normalize("NFD", texto or "")
    return "".join(c for c in nfd if unicodedata.category(c) != "Mn").casefold().strip()


def _normalizar_estado(estado: str | None) -> str:
    return _sem_acento((estado or "").split("(", 1)[0].strip())


def _instante(valor: datetime | str | float | None) -> float | None:
    if valor is None or isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    if isinstance(valor, datetime):
        return (valor.replace(tzinfo=timezone.utc) if valor.tzinfo is None else valor).timestamp()
    s = valor.strip()
    if not _RE_ISO_VALIDO.match(s):
        return None
    dt = datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith("Z") else s)
    return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).timestamp()


def passou_reset_semanal(
    instante_item: datetime | str | float | None,
    *,
    agora: datetime | float | None = None,
) -> bool:
    """Informa se `instante_item` é anterior à última sexta-feira 00:00 em America/Sao_Paulo."""
    ts_item = _instante(instante_item)
    if ts_item is None:
        return False
    ts_agora = datetime.now(timezone.utc).timestamp() if agora is None else _instante(agora)
    if ts_agora is None:
        return False
    agora_sp = datetime.fromtimestamp(ts_agora, tz=FUSO_CASA)
    dias_desde_sexta = (agora_sp.weekday() - _SEXTA_FEIRA) % 7
    ultimo_reset = (agora_sp - timedelta(days=dias_desde_sexta)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    item_sp = datetime.fromtimestamp(ts_item, tz=FUSO_CASA)
    return item_sp < ultimo_reset


def estado_eh_terminal(info: object) -> bool:
    if info is None or isinstance(info, bool):
        return False
    if isinstance(info, Mapping):
        if _sem_acento(str(info.get("estado_fase") or info.get("fase") or "")) == "terminal":
            return True
        return _normalizar_estado(str(info.get("estado") or info.get("estado_derivado") or "")) in ESTADOS_TERMINAIS
    if isinstance(info, str) and not _RE_ISO_VALIDO.match(info.strip()):
        return _normalizar_estado(info) in ESTADOS_TERMINAIS
    return False


def _extrair_info_json(texto: str) -> dict[str, str] | None:
    dado: object = None
    try:
        dado = json.loads(texto)
    except ValueError:
        dado = None
    if not isinstance(dado, dict):
        return None
    info: dict[str, str] = {}
    est = dado.get("estado") or dado.get("estado_derivado")
    if est:
        info["estado"] = str(est).strip()
    for campo in ("cadeira", "executor"):
        val = dado.get(campo)
        if val and str(val).strip() and str(val).strip().lower() != "null":
            info[campo] = str(val).strip()
    return info or None


def _extrair_info_linha(linha: str) -> dict[str, str] | None:
    partes = [p.strip() for p in linha.split("·")]
    info: dict[str, str] = {}
    if len(partes) >= _CAMPOS_MIN_CABECALHO and partes[2]:
        est = partes[2].split("(", 1)[0].strip()
        if est:
            info["estado"] = est
    for parte in partes[3:]:
        if ":" not in parte:
            continue
        k, v = parte.split(":", 1)
        k_norm, v_limpo = _sem_acento(k), v.strip()
        if k_norm in ("cadeira", "executor") and v_limpo and v_limpo.lower() != "null":
            info[k_norm] = v_limpo
    return info or None


def extrair_info_de_cabecalho(saida: str) -> dict[str, str] | None:
    texto = (saida or "").strip()
    if not texto:
        return None
    if texto.startswith("{"):
        return _extrair_info_json(texto)
    for linha in texto.splitlines():
        s = linha.strip()
        if s.startswith("#") and "·" in s:
            info = _extrair_info_linha(s)
            if info:
                return info
    return None


def _achar_tarefas(pf_bin: Path | None = None) -> Path | None:
    candidatos: list[Path] = []
    if pf_bin is not None:
        candidatos.append(pf_bin)
    env_bin = (os.environ.get("PF_BIN") or "").strip()
    if env_bin:
        candidatos.append(Path(env_bin))
    candidatos.append(Path(__file__).resolve().parents[2] / "bin")
    for pasta in candidatos:
        for nome in ("tarefas", "tarefas.py"):
            cam = pasta / nome
            if cam.is_file():
                return cam
    no_path = shutil.which("tarefas")
    return Path(no_path) if no_path else None


def _normalizar_transicoes(bruto: Mapping[str, object] | None) -> dict[str, object]:
    if not bruto:
        return {}
    return {str(k).strip().lstrip("#"): v for k, v in bruto.items() if str(k).strip().lstrip("#")}


def _consultar_tarefas_cards(
    cards_unicos: list[str],
    exe: Path,
    avisos: list[str] | None,
    timeout_s: float,
) -> dict[str, object]:
    resultado: dict[str, object] = {}
    prefixo = [sys.executable, str(exe)] if exe.suffix == ".py" else [str(exe)]
    for card in cards_unicos:
        try:
            proc = subprocess.run(
                [*prefixo, "ler", card, "--cabecalho"],
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as erro:
            if avisos is not None:
                avisos.append(f"rastreador indisponível ao consultar card #{card}: {erro}")
            continue
        if proc.returncode != 0:
            motivo = (proc.stderr or proc.stdout).strip()[:160] or f"exit {proc.returncode}"
            if avisos is not None:
                avisos.append(f"rastreador não respondeu para card #{card}: {motivo}")
            continue
        info = extrair_info_de_cabecalho(proc.stdout)
        if info:
            resultado[card] = info
    return resultado


def ler_estados_de_cards(
    cards: Iterable[str],
    avisos: list[str] | None = None,
    *,
    pf_bin: Path | None = None,
    timeout_s: float = 3.0,
) -> dict[str, object]:
    cards_unicos = sorted({str(c).strip().lstrip("#") for c in cards if c and str(c).strip()})
    fix = (os.environ.get("PF_CARDS_FIXTURE") or "").strip()
    if fix:
        try:
            bruto = json.loads(Path(fix).read_text(encoding="utf-8"))
        except (OSError, ValueError) as erro:
            if avisos is not None:
                avisos.append(f"rastreador (PF_CARDS_FIXTURE) ilegível: {erro}")
            return {}
        return _normalizar_transicoes(bruto) if isinstance(bruto, Mapping) else {}
    if not cards_unicos:
        return {}
    exe = _achar_tarefas(pf_bin)
    return _consultar_tarefas_cards(cards_unicos, exe, avisos, timeout_s) if exe else {}


def sanear_itens_da_lousa(
    cadeira: str,
    lousa: LousaDeTrabalho,
    *,
    situacao: str | None = None,
    avisos: list[str] | None = None,
    agora_ts: float | None = None,
) -> tuple[list[ItemDeTrabalho], dict[str, object]]:
    """Saneia a seção trabalho: card sai só em estado terminal; item sem card sai só após o reset semanal."""
    itens = lousa.listar_trabalhos(cadeira, situacao=situacao)
    cards_para_checar = [
        c
        for item in itens
        for c in (item.card, item.ocasiao.card if item.ocasiao else None)
        if c
    ]
    estados = _normalizar_transicoes(ler_estados_de_cards(cards_para_checar, avisos))
    agora = datetime.now(timezone.utc).timestamp() if agora_ts is None else agora_ts

    vivos: list[ItemDeTrabalho] = []
    for item in itens:
        if item.card:
            evictar = estado_eh_terminal(estados.get(item.card))
        else:
            evictar = passou_reset_semanal(item.atualizado_em or item.guardado_em, agora=agora)
        if not evictar:
            vivos.append(item)
            continue
        try:
            lousa.apagar_trabalho(cadeira, item.chave)
        except Fora as erro:
            if avisos is not None:
                avisos.append(f"lousa indisponível ao evictar {item.chave}: {erro}")
    return vivos, estados


def sanear_rascunhos_abertos(
    lousa: LousaDeRascunho,
    *,
    trabalho: str | None = None,
    avisos: list[str] | None = None,
) -> list[RascunhoDeTrabalho]:
    """Remove rascunhos de cards em estado terminal e devolve os rascunhos de trabalhos abertos."""
    itens = lousa.listar_rascunhos(trabalho=trabalho)
    cards = sorted(
        {
            item.trabalho.split(":", 1)[1]
            for item in itens
            if item.trabalho.startswith("card:")
        }
    )
    estados = _normalizar_transicoes(ler_estados_de_cards(cards, avisos)) if cards else {}
    trabalhos_fechados = {f"card:{card}" for card in cards if estado_eh_terminal(estados.get(card))}
    for trab in sorted(trabalhos_fechados):
        try:
            lousa.apagar_rascunhos_trabalho(trab)
        except Fora as erro:
            if avisos is not None:
                avisos.append(f"lousa indisponível ao limpar rascunhos de {trab}: {erro}")
    return [item for item in itens if item.trabalho not in trabalhos_fechados]


_PREFIXOS_MIGRACAO_LOUSA = ("lousa:trabalho:", "lousa:rascunho:")
_PADROES_SCAN_MIGRACAO = ("lousa:trabalho:*", "lousa:rascunho:*", CHAVE_RASCUNHOS_TRABALHOS)


@dataclass(frozen=True)
class ResultadoMigracaoLousa:
    """Resumo da cópia aditiva e conferência das chaves vivas da lousa entre 6380 e 6379."""

    conferido: bool
    somente_conferir: bool
    origem: str
    destino: str
    chaves_origem: int
    campos_origem: int
    campos_copiados: int
    chaves: tuple[str, ...] = ()
    divergencias: tuple[dict[str, Any], ...] = ()

    def como_dict(self) -> dict[str, Any]:
        """Serializa o resultado da migração conferida como dicionário JSON."""
        return {
            "conferido": self.conferido,
            "somente_conferir": self.somente_conferir,
            "origem": self.origem,
            "destino": self.destino,
            "chaves_origem": self.chaves_origem,
            "campos_origem": self.campos_origem,
            "campos_copiados": self.campos_copiados,
            "chaves": list(self.chaves),
            "divergencias": [dict(d) for d in self.divergencias],
        }


def _chave_elegivel_migracao(chave_alvo: str) -> bool:
    return chave_alvo == CHAVE_RASCUNHOS_TRABALHOS or chave_alvo.startswith(_PREFIXOS_MIGRACAO_LOUSA)


def _tipo_esperado_migracao(chave_alvo: str) -> str:
    return "set" if chave_alvo == CHAVE_RASCUNHOS_TRABALHOS else "hash"


def _sha256_texto(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def _copiar_chave_lousa(
    origem: _ConexaoValkey,
    destino: _ConexaoValkey,
    chave_alvo: str,
    tipo_esperado: str,
) -> int:
    tipo_orig = origem._tipo_chave(chave_alvo)
    tipo_dest = destino._tipo_chave(chave_alvo)
    if tipo_orig != tipo_esperado or (tipo_dest != "none" and tipo_dest != tipo_esperado):
        return 0
    if tipo_esperado == "hash":
        orig_map = origem._ler_hash_bruto(chave_alvo)
        dest_map = destino._ler_hash_bruto(chave_alvo) if tipo_dest == "hash" else {}
        comandos: list[tuple[object, ...]] = [
            ("HSETNX", chave_alvo, campo, orig_map[campo])
            for campo in sorted(orig_map)
            if campo not in dest_map
        ]
        if not comandos:
            return 0
        respostas = destino._manda(comandos)
        return sum(1 for r in respostas if r)
    orig_set = origem._ler_set_bruto(chave_alvo)
    dest_set = destino._ler_set_bruto(chave_alvo) if tipo_dest == "set" else set()
    faltantes = sorted(orig_set - dest_set)
    if not faltantes:
        return 0
    return int(destino._manda([("SADD", chave_alvo, *faltantes)])[0] or 0)


def _divergencia_tipo_destino(chave_alvo: str, tipo_orig: str, tipo_dest: str) -> dict[str, Any]:
    motivo = "chave-ausente-no-destino" if tipo_dest == "none" else "tipo-divergente"
    return {
        "chave": chave_alvo,
        "campo": None,
        "motivo": motivo,
        "tipo_origem": tipo_orig,
        "tipo_destino": tipo_dest,
    }


def _conferir_hash_lousa(
    origem: _ConexaoValkey,
    destino: _ConexaoValkey,
    chave_alvo: str,
    tipo_dest: str,
) -> tuple[int, list[dict[str, Any]]]:
    orig_map = origem._ler_hash_bruto(chave_alvo)
    if tipo_dest != "hash":
        return len(orig_map), [_divergencia_tipo_destino(chave_alvo, "hash", tipo_dest)]
    dest_map = destino._ler_hash_bruto(chave_alvo)
    divs: list[dict[str, Any]] = []
    for campo in sorted(orig_map):
        if campo not in dest_map:
            divs.append({"chave": chave_alvo, "campo": campo, "motivo": "campo-ausente-no-destino"})
        elif dest_map[campo] != orig_map[campo]:
            divs.append(
                {
                    "chave": chave_alvo,
                    "campo": campo,
                    "motivo": "valor-divergente",
                    "sha256_origem": _sha256_texto(orig_map[campo]),
                    "sha256_destino": _sha256_texto(dest_map[campo]),
                }
            )
    return len(orig_map), divs


def _conferir_set_lousa(
    origem: _ConexaoValkey,
    destino: _ConexaoValkey,
    chave_alvo: str,
    tipo_dest: str,
) -> tuple[int, list[dict[str, Any]]]:
    orig_set = origem._ler_set_bruto(chave_alvo)
    if tipo_dest != "set":
        return len(orig_set), [_divergencia_tipo_destino(chave_alvo, "set", tipo_dest)]
    dest_set = destino._ler_set_bruto(chave_alvo)
    divs = [
        {"chave": chave_alvo, "campo": membro, "motivo": "membro-ausente-no-destino"}
        for membro in sorted(orig_set - dest_set)
    ]
    return len(orig_set), divs


def _conferir_chave_lousa(
    origem: _ConexaoValkey,
    destino: _ConexaoValkey,
    chave_alvo: str,
    tipo_esperado: str,
) -> tuple[int, list[dict[str, Any]]]:
    tipo_orig = origem._tipo_chave(chave_alvo)
    tipo_dest = destino._tipo_chave(chave_alvo)
    if tipo_orig == "none":
        return 0, []
    if tipo_orig != tipo_esperado:
        return 0, [
            {
                "chave": chave_alvo,
                "campo": None,
                "motivo": "tipo-incompativel-origem",
                "tipo_origem": tipo_orig,
                "tipo_esperado": tipo_esperado,
            }
        ]
    if tipo_orig == "hash":
        return _conferir_hash_lousa(origem, destino, chave_alvo, tipo_dest)
    return _conferir_set_lousa(origem, destino, chave_alvo, tipo_dest)


def migrar_lousa_para_cadeira(
    origem: Lousa | None = None,
    destino: LousaCadeira | None = None,
    *,
    somente_conferir: bool = False,
) -> ResultadoMigracaoLousa:
    """Copia aditivamente e confere as chaves vivas da lousa de 6380 para 6379.

    Percorre apenas `lousa:trabalho:*`, `lousa:rascunho:*` e `lousa:rascunhos:trabalhos` na origem
    sem apagar nada em 6380 nem sobrescrever campos divergentes pré-existentes no destino.
    """
    cli_origem = origem if origem is not None else Lousa()
    cli_destino = destino if destino is not None else LousaCadeira()
    cli_origem.ping()
    cli_destino.ping()

    chaves_set: set[str] = set()
    for padrao in _PADROES_SCAN_MIGRACAO:
        for ch in cli_origem._scan_chaves(padrao):
            if _chave_elegivel_migracao(ch):
                chaves_set.add(ch)
    chaves = tuple(sorted(chaves_set))

    campos_copiados = 0
    if not somente_conferir:
        for ch in chaves:
            campos_copiados += _copiar_chave_lousa(cli_origem, cli_destino, ch, _tipo_esperado_migracao(ch))

    campos_origem = 0
    divergencias: list[dict[str, Any]] = []
    for ch in chaves:
        total_ch, divs_ch = _conferir_chave_lousa(cli_origem, cli_destino, ch, _tipo_esperado_migracao(ch))
        campos_origem += total_ch
        divergencias.extend(divs_ch)

    return ResultadoMigracaoLousa(
        conferido=not divergencias,
        somente_conferir=somente_conferir,
        origem=f"{cli_origem.host}:{cli_origem.porta}",
        destino=f"{cli_destino.host}:{cli_destino.porta}",
        chaves_origem=len(chaves),
        campos_origem=campos_origem,
        campos_copiados=campos_copiados,
        chaves=chaves,
        divergencias=tuple(divergencias),
    )


def _parsear_args_migrar(argv: list[str]) -> tuple[bool, bool, str | None]:
    somente_conferir = False
    como_json = False
    desconhecida: str | None = None
    for arg in argv:
        if arg == "--conferir":
            somente_conferir = True
        elif arg == "--json":
            como_json = True
        elif desconhecida is None:
            desconhecida = arg
    return somente_conferir, como_json, desconhecida


def _escrever_resultado_migracao(res: ResultadoMigracaoLousa, *, como_json: bool) -> None:
    if como_json:
        sys.stdout.write(json.dumps(res.como_dict(), ensure_ascii=False) + "\n")
        return
    if res.conferido:
        modo = "conferido (somente leitura)" if res.somente_conferir else "conferido"
        sys.stdout.write(
            f"migrar-cadeira: {modo} · {res.origem} → {res.destino} · "
            f"{res.chaves_origem} chave(s) · {res.campos_origem} campo(s) · {res.campos_copiados} copiado(s)\n"
        )
        return
    sys.stdout.write(
        f"migrar-cadeira: divergente ({len(res.divergencias)} divergência(s)) · "
        f"{res.origem} → {res.destino}\n"
    )
    for div in res.divergencias:
        alvo = f"{div['chave']} [{div['campo']}]" if div.get("campo") else str(div["chave"])
        sys.stdout.write(f"  - {alvo}: {div['motivo']}\n")


def _cli_migrar_cadeira(argv: list[str]) -> int:
    somente_conferir, como_json, desconhecida = _parsear_args_migrar(argv)
    if desconhecida is not None:
        msg = f"migrar-cadeira: opção desconhecida: {desconhecida}"
        if como_json:
            sys.stdout.write(json.dumps({"erro": msg, "exit_code": 2}, ensure_ascii=False) + "\n")
        else:
            sys.stderr.write(f"{msg}\n")
        return 2
    try:
        res = migrar_lousa_para_cadeira(somente_conferir=somente_conferir)
    except Fora as erro:
        if como_json:
            sys.stdout.write(json.dumps({"erro": str(erro), "exit_code": 3}, ensure_ascii=False) + "\n")
        else:
            sys.stderr.write(f"migrar-cadeira: {erro}\n")
        return 3
    _escrever_resultado_migracao(res, como_json=como_json)
    return 0 if res.conferido else 1


def _cli_sessao(argv: list[str]) -> int:
    if argv and argv[0] == "migrar-cadeira":
        return _cli_migrar_cadeira(argv[1:])
    if len(argv) >= _ARGS_GRAVAR_SESSAO and argv[0] == "gravar-sessao":
        sessao_id = (os.environ.get("PF_SESSAO") or "").strip()
        if not sessao_id or sessao_id == "-":
            return 0
        try:
            lousa_do_ambiente().gravar_campo_sessao(sessao_id, argv[1], argv[2])
        except Fora as erro:
            sys.stderr.write(f"lousa: {erro}\n")
            return 3
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli_sessao(sys.argv[1:]))
