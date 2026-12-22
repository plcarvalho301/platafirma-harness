"""Leitura analítica de bases, resultados, execuções e cards terminais (story #4757)."""
from __future__ import annotations

import dataclasses
import html
import json
import os
import re
import shlex
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

from ajuda.servir import construir_recusa_flag
from cliente_io.fatiar import ORCAMENTO_MAX, le_memoria, teto_pagina_leitura
from cliente_io.recusa import CAMPOS, Recusa, escrever_lista

REGRA_ANALITICO = "interface-de-verbo:busca §Leitura analítica"
REGRA_PORTAO_TERMINAL = "interface-de-verbo:busca §Portão de card terminal"
USO_LER_ANALISE = (
    "busca ler-analise <base:<id>|resultado:<id>|execucao:<id>|card:<n>> "
    "[--insumo <n>] [--tabela <t>] [--linhas <a-b>] [--projecao <p>] [--offset <bytes>] "
    "[--max-bytes <n>] [--inteiro] [--json]"
)

CLASSES_OBJETO_ANALISE = frozenset({"base", "resultado", "execucao"})
CLASSES_CARD = frozenset({
    "card",
    "story",
    "feature",
    "epico",
    "task",
    "ideia",
    "incidente",
    "debito-tecnico",
})
ESTADOS_TERMINAIS_PADRAO = frozenset({
    "entregue",
    "recusada",
    "cancelada",
    "encerrada",
    "resolvido",
    "descartada",
    "concluido",
    "fechado",
    "cancelado",
    "arquivado",
    "descartado",
    "done",
    "closed",
})

RASTREADOR_PADRAO = "http://127.0.0.1:8120/api"
PRAZO_HTTP_S = 10.0
PRAZO_PORTAO_HTTP_S = 5.0
PRAZO_REGISTRO_HTTP_S = 3.0
PRAZO_ANALISE_S = 60.0
LINHAS_TABELA_PADRAO = "1-50"
TETO_LINHAS_PAGINA = 500

HTTP_OK = 200
HTTP_NAO_ENCONTRADO = 404
HTTP_NEGADO = frozenset({401, 403})

SAIDA_ENGANO = 1
SAIDA_ERRO = 2
SAIDA_QUEBRA = 3
SAIDA_BLOQUEIO = 4
SAIDA_INDETERMINAVEL = 5

_RAIZ = Path(__file__).resolve().parents[2]
_RE_FAIXA_TABELA = re.compile(r"^\s*(\d+)(?:\s*-\s*(\d+))?\s*$")
_RE_TAG_QUEBRA = re.compile(r"(?i)<br\s*/?>|</p>|</li>|</h[1-6]>|</pre>|</tr>")
_RE_TAG_HTML = re.compile(r"<[^>]*>")
_RE_CARD_REF = re.compile(r"^(?:[a-z-]+:)?#?(.+)$", re.IGNORECASE)
_FLAGS_COM_VALOR = frozenset({"--insumo", "--tabela", "--linhas", "--projecao", "--offset", "--max-bytes"})
_FLAGS_SEM_VALOR = frozenset({"--inteiro", "--json"})
_PREFIXOS_OBJETO = (("bs-", "base"), ("rs-", "resultado"), ("ex-", "execucao"))


@dataclasses.dataclass(frozen=True, slots=True)
class AlvoAnalitico:
    """Alvo validado de `busca ler-analise`."""

    tipo: str
    classe: str
    identificador: str
    chave: str


@dataclasses.dataclass(frozen=True, slots=True)
class PedidoAnalitico:
    """Argumentos validados de `busca ler-analise`."""

    alvo: AlvoAnalitico
    insumo: int | None = None
    tabela: str | None = None
    linhas: str | None = None
    projecao: str | None = None
    offset: int | None = None
    max_bytes: int | None = None
    inteiro: bool = False
    como_json: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class ContextoAnalise:
    """Dependências de execução de `busca ler-analise`."""

    env: Mapping[str, str]
    bin_analise: Path
    prazo: float = PRAZO_ANALISE_S


def eh_classe_card(classe: str | None) -> bool:
    """Indica se a classe pertence ao rastreador de cards."""
    return bool(classe and classe.strip().lower() in CLASSES_CARD)


def eh_chave_card(chave: str) -> tuple[str, str] | None:
    """Extrai `(classe, ref)` quando a chave aponta para uma classe de card."""
    texto = chave.strip()
    if ":" not in texto or "/" in texto:
        return None
    classe, resto = texto.split(":", 1)
    cls = classe.strip().lower()
    ref = resto.strip().lstrip("#").strip()
    if cls in CLASSES_CARD and ref:
        return cls, ref
    return None


def card_eh_terminal(
    item: Mapping[str, Any],
    estados_terminais: set[str] | frozenset[str] = ESTADOS_TERMINAIS_PADRAO,
) -> bool:
    """Verifica se o JSON de um card indica estado terminal."""
    fase = str(item.get("estado_fase") or "").strip().lower()
    natureza = str(item.get("estado_natureza") or "").strip().lower()
    if fase == "terminal" or natureza == "terminal":
        return True
    for campo in ("estado_derivado", "estado", "estado_mostrado"):
        val = str(item.get(campo) or "").strip().lower()
        if val and val in estados_terminais:
            return True
    return False


def rotulo_card(item: Mapping[str, Any], fallback: str = "") -> str:
    """Retorna a referência curta mais legível do card, sem `#`."""
    for campo in ("rotulo", "numero", "chave", "id"):
        val = item.get(campo)
        if val is not None and str(val).strip():
            return str(val).strip().lstrip("#")
    return fallback.strip().lstrip("#")


def _estado_legivel(item: Mapping[str, Any]) -> str:
    for campo in ("estado_derivado", "estado", "estado_mostrado"):
        val = str(item.get(campo) or "").strip()
        if val:
            return val
    return "terminal"


def recusa_card_terminal(
    ref: str,
    *,
    estado: str = "terminal",
    recebido: str | None = None,
) -> Recusa:
    """Constrói a recusa contratual de card terminal em `busca ler`."""
    ref_limpa = ref.strip().lstrip("#") or "?"
    chave_alvo = f"card:{ref_limpa}"
    cura = (
        f"card {ref_limpa} está em estado terminal ({estado}); "
        f"leia pelo ato analítico com busca ler-analise {chave_alvo}"
    )
    return Recusa(
        SAIDA_ERRO,
        "card-terminal",
        onde="chave",
        recebido=recebido or chave_alvo,
        regra=REGRA_PORTAO_TERMINAL,
        cura=cura,
        proximo=f"busca ler-analise {chave_alvo}",
    )


def reescrever_recusa_card_terminal(
    rec: Mapping[str, Any],
    *,
    chave_fallback: str = "",
) -> dict[str, Any]:
    """Reescreve `cura` e `proximo` de recusa `card-terminal` do leitor único."""
    if str(rec.get("codigo") or "") != "card-terminal":
        return dict(rec)
    bruto = str(rec.get("recebido") or chave_fallback or "").strip()
    m = _RE_CARD_REF.match(bruto)
    ref = m.group(1).strip() if m else bruto
    nova = recusa_card_terminal(ref or "?", recebido=bruto or f"card:{ref}")
    saida_dict = dict(rec)
    for campo in CAMPOS:
        saida_dict[campo] = nova.campos()[campo]
    saida_dict["saida"] = SAIDA_ERRO
    return saida_dict


def _base_rastreador(env: Mapping[str, str]) -> str:
    bruta = (env.get("TAREFAS_BASE") or env.get("RASTREADOR_URL") or RASTREADOR_PADRAO).strip()
    base = bruta.rstrip("/")
    if not base.endswith("/api"):
        base = f"{base}/api"
    return base


def _headers_rastreador(env: Mapping[str, str]) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    quem = (env.get("PF_CADEIRA") or env.get("PF_SUJEITO") or "").strip()
    if quem:
        headers["x-auth-request-preferred-username"] = quem
    return headers


def _http_get_json(
    url: str,
    headers: Mapping[str, str],
    *,
    prazo: float = PRAZO_HTTP_S,
) -> tuple[int, Any]:
    req = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=prazo) as resp:
            corpo = resp.read().decode("utf-8", "replace")
            return int(resp.status), json.loads(corpo) if corpo.strip() else {}
    except urllib.error.HTTPError as exc:
        corpo = exc.read().decode("utf-8", "replace") if exc.fp is not None else ""
        try:
            dados = json.loads(corpo) if corpo.strip() else {}
        except ValueError:
            dados = {"erro": corpo.strip()}
        return int(exc.code), dados


def _extrair_terminais_registro(dados: Any) -> set[str]:
    estados = dados if isinstance(dados, list) else (dados.get("estados") if isinstance(dados, Mapping) else [])
    extras: set[str] = set()
    if not isinstance(estados, list):
        return extras
    for item in estados:
        if not isinstance(item, Mapping):
            continue
        if item.get("fase") == "terminal" or item.get("natureza") == "terminal":
            est = str(item.get("estado") or "").strip().lower()
            if est:
                extras.add(est)
    return extras


def _terminais_do_rastreador(base: str, headers: Mapping[str, str]) -> frozenset[str]:
    try:
        status, dados = _http_get_json(f"{base}/registro", headers, prazo=PRAZO_REGISTRO_HTTP_S)
    except (OSError, ValueError):
        return ESTADOS_TERMINAIS_PADRAO
    if status != HTTP_OK:
        return ESTADOS_TERMINAIS_PADRAO
    return ESTADOS_TERMINAIS_PADRAO | _extrair_terminais_registro(dados)


def _recusa_de_item_terminal(
    item: Mapping[str, Any],
    *,
    ref_fallback: str,
    chave: str,
    terminais: frozenset[str],
) -> Recusa | None:
    if not card_eh_terminal(item, terminais):
        return None
    return recusa_card_terminal(
        rotulo_card(item, ref_fallback),
        estado=_estado_legivel(item),
        recebido=chave or f"card:{ref_fallback}",
    )


def _buscar_item_portao(
    base: str,
    headers: Mapping[str, str],
    ref: str,
) -> Mapping[str, Any] | None:
    st_ref, resolved = _http_get_json(
        f"{base}/chaves/{urllib.parse.quote(ref, safe='')}",
        headers,
        prazo=PRAZO_PORTAO_HTTP_S,
    )
    if st_ref != HTTP_OK or not isinstance(resolved, Mapping):
        return None
    item_ref = resolved.get("chave") or resolved.get("id")
    if not item_ref:
        return None
    st_item, item = _http_get_json(
        f"{base}/itens/{urllib.parse.quote(str(item_ref), safe='')}",
        headers,
        prazo=PRAZO_PORTAO_HTTP_S,
    )
    return item if st_item == HTTP_OK and isinstance(item, Mapping) else None


def conferir_card_terminal_por_chave(
    chave: str,
    *,
    env: Mapping[str, str] | None = None,
) -> Recusa | None:
    """Consulta o rastreador para barrar card terminal em `busca ler` mesmo sob fatiamento."""
    par = eh_chave_card(chave)
    if par is None:
        return None
    _cls, ref = par
    amb = os.environ if env is None else env
    base = _base_rastreador(amb)
    headers = _headers_rastreador(amb)
    try:
        item = _buscar_item_portao(base, headers, ref)
    except (OSError, ValueError) as exc:
        return Recusa(
            SAIDA_QUEBRA,
            "dependencia-indisponivel",
            onde="rastreador",
            recebido=chave,
            regra=REGRA_PORTAO_TERMINAL,
            cura=f"não foi possível confirmar o estado do card no rastreador ({exc})",
            proximo="ops listar instancia",
        )
    if item is None:
        return None
    terminais = _terminais_do_rastreador(base, headers)
    return _recusa_de_item_terminal(item, ref_fallback=ref, chave=chave, terminais=terminais)


def conferir_resultado_leitor_card_terminal(
    res: Mapping[str, Any],
    *,
    env: Mapping[str, str] | None = None,
) -> Recusa | None:
    """Inspeciona um resultado de `busca ler` na borda e devolve recusa se for card terminal."""
    chave = str(res.get("chave") or res.get("chave_canonica") or "")
    morada = str(res.get("morada") or "")
    classe = str(res.get("classe") or "")
    if morada != "rastreador" and not eh_classe_card(classe) and eh_chave_card(chave) is None:
        return None

    conteudo = str(res.get("conteudo") or "").strip()
    if conteudo.startswith("{"):
        try:
            item = json.loads(conteudo)
        except ValueError:
            item = None
        if isinstance(item, Mapping):
            amb = os.environ if env is None else env
            terminais = _terminais_do_rastreador(_base_rastreador(amb), _headers_rastreador(amb))
            par = eh_chave_card(chave)
            ref_fb = par[1] if par else chave
            rec = _recusa_de_item_terminal(item, ref_fallback=ref_fb, chave=chave, terminais=terminais)
            if rec is not None:
                return rec
            if any(k in item for k in ("estado", "estado_fase", "estado_natureza", "estado_derivado")):
                return None

    return conferir_card_terminal_por_chave(chave, env=env) if chave else None


def _chave_lote_leitor(resp: Mapping[str, Any]) -> str | None:
    if "itens" in resp:
        return "itens"
    if "resultados" in resp:
        return "resultados"
    return None


def _corpo_item_lote_ler(it: Mapping[str, Any]) -> Mapping[str, Any] | None:
    if isinstance(it.get("recusa"), Mapping):
        return None
    if isinstance(it.get("resultado"), Mapping):
        return it["resultado"] if it.get("ok", True) else None
    if it.get("ok") is False:
        return None
    return it if int(it.get("exit_code", 0)) == 0 else None


def _recomputar_resumo_lote(
    resp: Mapping[str, Any],
    filtrados: Sequence[Mapping[str, Any]],
    bloqueados: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    saida_atual = int(resp.get("exit_code", 0))
    nova_saida = SAIDA_ERRO if bloqueados and saida_atual == 0 else saida_atual
    resp_novo = {**dict(resp), "ok": nova_saida == 0, "exit_code": nova_saida}
    resumo = resp.get("resumo")
    if isinstance(resumo, Mapping):
        ok_n = sum(1 for it in filtrados if _corpo_item_lote_ler(it) is not None)
        resp_novo["resumo"] = {
            **dict(resumo),
            "total": len(filtrados),
            "ok": ok_n,
            "falhas": len(filtrados) - ok_n,
            "exit_code": nova_saida,
        }
    return resp_novo


def filtrar_resposta_leitor_ler(
    resp: Mapping[str, Any],
    *,
    env: Mapping[str, str] | None = None,
    chaves_pedidas: Sequence[str] = (),
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Aplica o portão de card terminal e reescreve `card-terminal` na resposta do leitor único."""
    chave_fb = chaves_pedidas[0] if chaves_pedidas else ""
    chave_lote = _chave_lote_leitor(resp)
    if not resp.get("ok") and chave_lote is None:
        rec = resp.get("recusa") if isinstance(resp.get("recusa"), Mapping) else {}
        if not rec:
            return dict(resp), []
        nova = reescrever_recusa_card_terminal(rec, chave_fallback=chave_fb)
        return {**dict(resp), "recusa": nova}, []

    if chave_lote is not None:
        filtrados: list[dict[str, Any]] = []
        bloqueados: list[dict[str, Any]] = []
        formato_itens = chave_lote == "itens"
        for idx, it in enumerate(resp.get(chave_lote) or ()):
            fb = chaves_pedidas[idx] if idx < len(chaves_pedidas) else chave_fb
            item_novo, rec_b = _filtrar_item_lote_ler(
                it, env=env, chave_fallback=fb, formato_itens=formato_itens,
            )
            filtrados.append(item_novo)
            if rec_b is not None:
                bloqueados.append(rec_b)
        resp_novo = _recomputar_resumo_lote(resp, filtrados, bloqueados) if bloqueados else dict(resp)
        resp_novo[chave_lote] = filtrados
        return resp_novo, bloqueados

    res = resp.get("resultado") if isinstance(resp.get("resultado"), Mapping) else {}
    rec_term = conferir_resultado_leitor_card_terminal(res, env=env)
    if rec_term is not None:
        campos = rec_term.campos()
        return {"ok": False, "exit_code": SAIDA_ERRO, "recusa": campos}, [campos]
    return dict(resp), []


def _filtrar_item_lote_ler(
    it: Mapping[str, Any],
    *,
    env: Mapping[str, str] | None,
    chave_fallback: str,
    formato_itens: bool = False,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    corpo = _corpo_item_lote_ler(it)
    if corpo is not None:
        rec_term = conferir_resultado_leitor_card_terminal(corpo, env=env)
        if rec_term is not None:
            campos = rec_term.campos()
            if formato_itens:
                chave_it = str(corpo.get("chave") or chave_fallback)
                return {"chave": chave_it, "exit_code": SAIDA_ERRO, "recusa": campos}, campos
            return {"ok": False, "exit_code": SAIDA_ERRO, "recusa": campos}, campos
        return dict(it), None
    if isinstance(it.get("recusa"), Mapping):
        rec_final = reescrever_recusa_card_terminal(it["recusa"], chave_fallback=chave_fallback)
        eh_terminal = str(rec_final.get("codigo") or "") == "card-terminal"
        return {**dict(it), "recusa": rec_final}, (rec_final if eh_terminal else None)
    return dict(it), None


def _classificar_com_prefixo(chave: str) -> AlvoAnalitico:
    cls_raw, resto_raw = chave.split(":", 1)
    cls = cls_raw.strip().lower()
    resto = resto_raw.strip()
    if cls in CLASSES_OBJETO_ANALISE:
        if not resto:
            raise Recusa(
                SAIDA_ERRO,
                "forma-invalida",
                onde="chave",
                recebido=chave,
                regra=REGRA_ANALITICO,
                cura=f"informe o identificador após {cls}:",
                proximo="busca ler-analise --help",
            )
        return AlvoAnalitico(tipo="analise", classe=cls, identificador=resto, chave=f"{cls}:{resto}")
    if cls in CLASSES_CARD:
        ref = resto.lstrip("#").strip()
        if not ref:
            raise Recusa(
                SAIDA_ERRO,
                "forma-invalida",
                onde="chave",
                recebido=chave,
                regra=REGRA_ANALITICO,
                cura=f"informe o número ou chave do card após {cls}:",
                proximo="busca ler-analise card:4420",
            )
        return AlvoAnalitico(tipo="card", classe=cls, identificador=ref, chave=f"{cls}:{ref}")
    raise Recusa(
        SAIDA_ERRO,
        "classe-fora-do-ato-analitico",
        onde="chave",
        recebido=chave,
        regra=REGRA_ANALITICO,
        cura=f"a classe '{cls}' pertence ao fichário ou à biblioteca e fica fora de busca ler-analise",
        proximo=f"busca ler {shlex.quote(chave)}",
    )


def classificar_chave(raw: str) -> AlvoAnalitico:
    """Valida que a chave pertence estritamente a bases, resultados, execuções ou cards."""
    chave = raw.strip()
    if not chave:
        raise Recusa(
            SAIDA_ERRO,
            "argumento-ausente",
            onde="busca ler-analise",
            recebido=raw,
            regra=REGRA_ANALITICO,
            cura="informe base:<id>, resultado:<id>, execucao:<id> ou card:<n>",
            proximo="busca ler-analise --help",
            fatos={"argumento": "<chave>", "formato": "base:<id> | resultado:<id> | execucao:<id> | card:<n>"},
        )
    if "/" in chave:
        raise Recusa(
            SAIDA_ERRO,
            "classe-fora-do-ato-analitico",
            onde="chave",
            recebido=chave,
            regra=REGRA_ANALITICO,
            cura="busca ler-analise não aceita caminho de arquivo; use chave lógica analítica ou busca ler",
            proximo="busca ler --help",
        )
    if ":" in chave:
        return _classificar_com_prefixo(chave)
    for prefixo, cls in _PREFIXOS_OBJETO:
        if chave.startswith(prefixo):
            return AlvoAnalitico(tipo="analise", classe=cls, identificador=chave, chave=f"{cls}:{chave}")
    raise Recusa(
        SAIDA_ERRO,
        "classe-fora-do-ato-analitico",
        onde="chave",
        recebido=chave,
        regra=REGRA_ANALITICO,
        cura="busca ler-analise lê apenas base:<id>, resultado:<id>, execucao:<id> e card:<n> terminal",
        proximo=f"busca ler {shlex.quote(chave)}",
    )


def _parse_inteiro(flag: str, valor: str, minimo: int) -> int:
    try:
        n = int(valor)
    except ValueError:
        n = minimo - 1
    if n < minimo:
        raise Recusa(
            SAIDA_ERRO,
            "flag-invalida",
            onde=flag,
            recebido=valor,
            regra=REGRA_ANALITICO,
            cura=f"{flag} exige inteiro a partir de {minimo}",
            proximo=USO_LER_ANALISE,
        )
    return n


def _consumir_flag(
    args: Sequence[str],
    idx: int,
    valores: dict[str, str],
    sinais: set[str],
) -> int:
    tok = args[idx]
    flag, sep, val_inline = tok.partition("=")
    if flag in _FLAGS_SEM_VALOR:
        if sep:
            raise Recusa(
                SAIDA_ERRO,
                "combinacao-invalida",
                onde=f"busca ler-analise {flag}",
                recebido=tok,
                regra=REGRA_ANALITICO,
                fatos={"opcoes": [flag, val_inline], "motivo_conflito": f"{flag} não recebe valor"},
                cura=f"{flag} não recebe valor",
                proximo=USO_LER_ANALISE,
            )
        sinais.add(flag)
        return idx + 1
    if flag not in _FLAGS_COM_VALOR:
        raise construir_recusa_flag("busca", "ler-analise", flag)
    if sep:
        val = val_inline
        prox_idx = idx + 1
    else:
        if idx + 1 >= len(args):
            raise Recusa(
                SAIDA_ERRO,
                "flag-sem-valor",
                onde=flag,
                recebido=tok,
                regra=REGRA_ANALITICO,
                cura=f"{flag} exige um valor",
                proximo=USO_LER_ANALISE,
            )
        val = args[idx + 1]
        prox_idx = idx + 2
    if not val:
        raise Recusa(
            SAIDA_ERRO,
            "flag-sem-valor",
            onde=flag,
            recebido=tok,
            regra=REGRA_ANALITICO,
            cura=f"{flag} exige um valor não vazio",
            proximo=USO_LER_ANALISE,
        )
    valores[flag] = val
    return prox_idx


def _validar_combinacoes(alvo: AlvoAnalitico, valores: Mapping[str, str]) -> None:
    tabela = valores.get("--tabela")
    projecao = valores.get("--projecao")
    if tabela and projecao:
        raise Recusa(
            SAIDA_ERRO,
            "combinacao-invalida",
            onde="--tabela/--projecao",
            recebido=f"--tabela {tabela} --projecao {projecao}",
            regra=REGRA_ANALITICO,
            cura="escolha apenas --tabela ou --projecao por chamada",
            proximo=f"busca ler-analise {shlex.quote(alvo.chave)} --tabela {shlex.quote(tabela)}",
        )
    insumo = valores.get("--insumo")
    if insumo and alvo.tipo != "card":
        raise Recusa(
            SAIDA_ERRO,
            "forma-invalida",
            onde="--insumo",
            recebido=insumo,
            regra=REGRA_ANALITICO,
            cura="--insumo aplica-se apenas a card em estado terminal",
            proximo=f"busca ler-analise {shlex.quote(alvo.chave)}",
        )
    if alvo.tipo == "card" and (tabela or projecao):
        raise Recusa(
            SAIDA_ERRO,
            "forma-invalida",
            onde="--tabela/--projecao",
            recebido=tabela or projecao or "",
            regra=REGRA_ANALITICO,
            cura="--tabela e --projecao aplicam-se apenas a bases e resultados analíticos",
            proximo=f"busca ler-analise {shlex.quote(alvo.chave)}",
        )


def parsear_pedido(args: Sequence[str]) -> PedidoAnalitico:
    """Valida opções e argumentos posicionais de `busca ler-analise`."""
    valores: dict[str, str] = {}
    sinais: set[str] = set()
    posicionais: list[str] = []
    i = 0
    while i < len(args):
        if args[i].startswith("--"):
            i = _consumir_flag(args, i, valores, sinais)
        else:
            posicionais.append(args[i])
            i += 1

    if not posicionais:
        raise Recusa(
            SAIDA_ERRO,
            "argumento-ausente",
            onde="busca ler-analise",
            recebido="",
            regra=REGRA_ANALITICO,
            cura="informe base:<id>, resultado:<id>, execucao:<id> ou card:<n>",
            proximo="busca ler-analise --help",
            fatos={"argumento": "<chave>", "formato": "base:<id> | resultado:<id> | execucao:<id> | card:<n>"},
        )
    if len(posicionais) > 1:
        raise Recusa(
            SAIDA_ERRO,
            "forma-invalida",
            onde="chave",
            recebido=" ".join(posicionais),
            regra=REGRA_ANALITICO,
            cura="informe exatamente uma chave lógica por chamada",
            proximo=USO_LER_ANALISE,
        )

    alvo = classificar_chave(posicionais[0])
    _validar_combinacoes(alvo, valores)
    offset = _parse_inteiro("--offset", valores["--offset"], 0) if "--offset" in valores else None
    max_bytes = (
        min(_parse_inteiro("--max-bytes", valores["--max-bytes"], 1), ORCAMENTO_MAX)
        if "--max-bytes" in valores
        else None
    )
    return PedidoAnalitico(
        alvo=alvo,
        insumo=_parse_inteiro("--insumo", valores["--insumo"], 1) if "--insumo" in valores else None,
        tabela=valores.get("--tabela"),
        linhas=valores.get("--linhas"),
        projecao=valores.get("--projecao"),
        offset=offset,
        max_bytes=max_bytes,
        inteiro="--inteiro" in sinais,
        como_json="--json" in sinais,
    )


def _exigir_sujeito(env: Mapping[str, str], chave: str) -> None:
    if not (env.get("PF_SUJEITO") or "").strip():
        raise Recusa(
            SAIDA_BLOQUEIO,
            "acesso-negado",
            onde="PF_SUJEITO",
            recebido=chave,
            regra=REGRA_ANALITICO,
            cura="PF_SUJEITO ausente; a leitura analítica exige identidade da sessão",
            proximo="",
        )


def _caminho_bin_analise(bin_analise: Path | None, env: Mapping[str, str]) -> Path:
    if bin_analise is not None:
        return Path(bin_analise)
    env_bin = env.get("PF_BIN_ANALISE")
    return Path(env_bin) if env_bin else (_RAIZ / "bin" / "analise")


def _chamar_analise_ler(
    ctx: ContextoAnalise,
    obj_id: str,
    *,
    extras: Sequence[str] = (),
) -> tuple[int, dict[str, Any], str]:
    cmd = [str(ctx.bin_analise), "ler", obj_id, *extras]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=ctx.prazo,
            env=dict(ctx.env),
            check=False,
        )
    except (FileNotFoundError, PermissionError) as exc:
        raise Recusa(
            SAIDA_QUEBRA,
            "dependencia-indisponivel",
            onde="analise",
            recebido=str(ctx.bin_analise),
            regra=REGRA_ANALITICO,
            cura=f"executor de analise indisponível ({exc})",
            proximo="ops listar instancia",
        ) from None
    except subprocess.TimeoutExpired:
        raise Recusa(
            SAIDA_INDETERMINAVEL,
            "tempo-esgotado",
            onde="analise",
            recebido=obj_id,
            regra=REGRA_ANALITICO,
            cura="a leitura analítica excedeu o prazo máximo",
            proximo=f"busca ler-analise {shlex.quote(obj_id)}",
        ) from None

    dados: dict[str, Any] = {}
    if proc.stdout.strip():
        try:
            parsed = json.loads(proc.stdout.strip().splitlines()[-1])
            if isinstance(parsed, dict):
                dados = parsed
        except ValueError:
            dados = {}
    return int(proc.returncode), dados, proc.stderr.strip()


def _traduzir_erro_analise(
    rc: int,
    dados: Mapping[str, Any],
    stderr_txt: str,
    alvo: AlvoAnalitico,
) -> Recusa:
    causa = str(dados.get("causa") or "").strip()
    correcao = str(dados.get("correcao") or "").strip()
    if causa == "identificador-desconhecido":
        return Recusa(
            SAIDA_ENGANO,
            "chave-inexistente",
            onde="chave",
            recebido=alvo.chave,
            regra=REGRA_ANALITICO,
            cura=f"objeto analítico '{alvo.identificador}' não existe no catálogo",
            proximo="acervo listar analise",
        )
    if rc == SAIDA_BLOQUEIO or causa in {"acesso-negado", "identidade-ausente"}:
        return Recusa(
            SAIDA_BLOQUEIO,
            "acesso-negado",
            onde="analise",
            recebido=alvo.chave,
            regra=REGRA_ANALITICO,
            cura=f"acesso negado à leitura analítica ({causa or 'sem permissão'})",
            proximo="",
        )
    if rc == SAIDA_QUEBRA or causa in {"registro-ausente", "dependencia-ou-executor-indisponivel"}:
        return Recusa(
            SAIDA_QUEBRA,
            "dependencia-indisponivel",
            onde="analise",
            recebido=alvo.chave,
            regra=REGRA_ANALITICO,
            cura=f"serviço ou banco de análise indisponível ({causa or stderr_txt or 'sem resposta'})",
            proximo="ops listar instancia",
        )
    if causa in {"objeto-vencido", "execucao-vencida"}:
        return Recusa(
            SAIDA_INDETERMINAVEL,
            "objeto-vencido",
            onde="chave",
            recebido=alvo.chave,
            regra=REGRA_ANALITICO,
            cura=f"o objeto '{alvo.identificador}' venceu ({causa})",
            proximo="acervo listar analise",
        )
    if causa == "pagina-invalida":
        return Recusa(
            SAIDA_ERRO,
            "flag-invalida",
            onde="--linhas",
            recebido=alvo.chave,
            regra=REGRA_ANALITICO,
            cura="faixa de linhas inválida para tabela analítica; use a-b com até 500 linhas (ex.: 1-50)",
            proximo=f"busca ler-analise {shlex.quote(alvo.chave)} --linhas 1-50",
        )
    if rc == SAIDA_INDETERMINAVEL:
        cod = "tempo-esgotado" if ("tempo" in causa or "prazo" in causa) else "falha-interna"
        return Recusa(
            SAIDA_INDETERMINAVEL,
            cod,
            onde="analise",
            recebido=alvo.chave,
            regra=REGRA_ANALITICO,
            cura=causa or correcao or stderr_txt or "falha interna na leitura analítica",
            proximo=f"busca ler-analise {shlex.quote(alvo.chave)}",
        )
    return Recusa(
        SAIDA_ERRO,
        "forma-invalida",
        onde="analise",
        recebido=alvo.chave,
        regra=REGRA_ANALITICO,
        cura=causa or correcao or stderr_txt or "chamada inválida à leitura analítica",
        proximo=f"busca ler-analise {shlex.quote(alvo.chave)}",
    )


def _parsear_faixa_tabela(faixa_raw: str | None) -> tuple[int, int, str]:
    texto = (faixa_raw or LINHAS_TABELA_PADRAO).strip()
    m = _RE_FAIXA_TABELA.fullmatch(texto)
    if not m:
        raise Recusa(
            SAIDA_ERRO,
            "flag-invalida",
            onde="--linhas",
            recebido=texto,
            regra=REGRA_ANALITICO,
            cura="use faixa a-b (ex.: 1-50, máximo 500 linhas por página)",
            proximo=USO_LER_ANALISE,
        )
    ini = int(m.group(1))
    fim = int(m.group(2)) if m.group(2) is not None else ini
    if ini < 1 or fim < ini or (fim - ini) >= TETO_LINHAS_PAGINA:
        raise Recusa(
            SAIDA_ERRO,
            "flag-invalida",
            onde="--linhas",
            recebido=texto,
            regra=REGRA_ANALITICO,
            cura="use faixa a-b com 1 <= a <= b e no máximo 500 linhas por página",
            proximo=USO_LER_ANALISE,
        )
    return ini, fim, f"{ini}-{fim}"


def _total_linhas_tabela(manifesto: Mapping[str, Any], tabela: str) -> int | None:
    saidas = manifesto.get("saidas")
    if not isinstance(saidas, Mapping):
        return None
    meta = saidas.get(tabela)
    if isinstance(meta, Mapping) and isinstance(meta.get("linhas"), int):
        return int(meta["linhas"])
    return None


def _formatar_saidas_manifesto(alvo: AlvoAnalitico, saidas: Mapping[str, Any]) -> list[str]:
    linhas = ["saidas:"]
    for nome, meta in sorted(saidas.items()):
        if not isinstance(meta, Mapping):
            continue
        if "linhas" in meta:
            linhas.append(
                f"  - tabela {nome}: {meta['linhas']} linhas · {meta.get('bytes', '?')} bytes "
                f"(busca ler-analise {alvo.chave} --tabela {nome} --linhas 1-50)"
            )
        else:
            linhas.append(
                f"  - projecao {nome}: {meta.get('largura', '?')}x{meta.get('altura', '?')} "
                f"(busca ler-analise {alvo.chave} --projecao {nome})"
            )
    return linhas


def _renderizar_manifesto_texto(alvo: AlvoAnalitico, dados: Mapping[str, Any]) -> str:
    manifesto = dados.get("manifesto") if isinstance(dados.get("manifesto"), Mapping) else {}
    campos = (
        ("execucao_id", manifesto.get("execucao_id") or dados.get("execucao_id")),
        ("pergunta", manifesto.get("pergunta")),
        ("corte", manifesto.get("corte")),
        ("base_consumida", manifesto.get("base_consumida")),
        ("expires_at", dados.get("expires_at") or manifesto.get("expires_at")),
    )
    linhas = [f"chave: {alvo.chave}"]
    slug_r = str(manifesto.get("slug") or "").strip()
    ato_r = str(manifesto.get("ato") or "").strip()
    receita = f"{slug_r} ({ato_r})" if slug_r and ato_r else (slug_r or ato_r)
    if receita:
        linhas.append(f"receita: {receita}")
    linhas.extend(f"{rot}: {val}" for rot, val in campos if val is not None and str(val))
    saidas = manifesto.get("saidas")
    if isinstance(saidas, Mapping) and saidas:
        linhas.extend(_formatar_saidas_manifesto(alvo, saidas))
    return "\n".join(linhas) + "\n"


def _ler_tabela_analise(ped: PedidoAnalitico, ctx: ContextoAnalise, saida: TextIO) -> int:
    tabela = ped.tabela or ""
    ini, fim, faixa_str = _parsear_faixa_tabela(ped.linhas)
    rc, dados, err_txt = _chamar_analise_ler(
        ctx, ped.alvo.identificador, extras=("--tabela", tabela, "--linhas", faixa_str),
    )
    if rc != 0:
        raise _traduzir_erro_analise(rc, dados, err_txt, ped.alvo)

    total_linhas: int | None = None
    if not ped.alvo.identificador.startswith("ex-"):
        rc_m, dados_m, _ = _chamar_analise_ler(ctx, ped.alvo.identificador)
        if rc_m == 0 and isinstance(dados_m.get("manifesto"), Mapping):
            total_linhas = _total_linhas_tabela(dados_m["manifesto"], tabela)

    colunas = list(dados.get("colunas") or ())
    rows = list(dados.get("linhas") or ())
    fim_real = ini + len(rows) - 1 if rows else ini - 1
    parcial = total_linhas is not None and bool(rows) and fim < total_linhas
    proximo = "fim"
    if parcial and total_linhas is not None:
        prox_ini = fim + 1
        prox_fim = min(total_linhas, prox_ini + (fim - ini))
        proximo = (
            f"busca ler-analise {shlex.quote(ped.alvo.chave)} "
            f"--tabela {shlex.quote(tabela)} --linhas {prox_ini}-{prox_fim}"
        )

    parte = (
        f"linhas {ini}-{fim_real} de {total_linhas}"
        if total_linhas is not None and rows
        else f"linhas {faixa_str}"
    )
    payload: dict[str, Any] = {
        "cabecalho": f"{ped.alvo.chave} · tabela {tabela} · {parte}",
        "chave": ped.alvo.chave,
        "classe": ped.alvo.classe,
        "tabela": tabela,
        "colunas": colunas,
        "linhas": rows,
        "faixa": [ini, fim_real if rows else ini],
        "total_linhas": total_linhas,
        "parcial": parcial,
        "proximo": proximo,
        "expires_at": dados.get("expires_at"),
        "estado": dados.get("estado", "pronta"),
    }
    if ped.como_json:
        saida.write(json.dumps(payload, ensure_ascii=False) + "\n")
        saida.flush()
        return 0
    linhas_out = [payload["cabecalho"] + "\n"]
    if colunas:
        linhas_out.append("\t".join(str(c) for c in colunas) + "\n")
    linhas_out.extend("\t".join("" if v is None else str(v) for v in row) + "\n" for row in rows)
    if parcial:
        linhas_out.extend(("--\n", f"proximo: {proximo}\n"))
    saida.writelines(linhas_out)
    saida.flush()
    return 0


def _ler_projecao_analise(ped: PedidoAnalitico, ctx: ContextoAnalise, saida: TextIO) -> int:
    projecao = ped.projecao or ""
    rc, dados, err_txt = _chamar_analise_ler(ctx, ped.alvo.identificador, extras=("--projecao", projecao))
    if rc != 0:
        raise _traduzir_erro_analise(rc, dados, err_txt, ped.alvo)
    payload = {
        "cabecalho": f"{ped.alvo.chave} · projeção {projecao}",
        "chave": ped.alvo.chave,
        "classe": ped.alvo.classe,
        "projecao": projecao,
        "caminho": dados.get("caminho"),
        "parcial": False,
        "proximo": "fim",
        "estado": dados.get("estado", "pronta"),
    }
    if ped.como_json:
        saida.write(json.dumps(payload, ensure_ascii=False) + "\n")
    else:
        saida.write(f"{payload['cabecalho']}\ncaminho: {payload['caminho']}\n")
    saida.flush()
    return 0


def _ler_objeto_analise(ped: PedidoAnalitico, ctx: ContextoAnalise, saida: TextIO) -> int:
    _exigir_sujeito(ctx.env, ped.alvo.chave)
    if ped.tabela:
        return _ler_tabela_analise(ped, ctx, saida)
    if ped.projecao:
        return _ler_projecao_analise(ped, ctx, saida)
    rc, dados, err_txt = _chamar_analise_ler(ctx, ped.alvo.identificador)
    if rc != 0:
        raise _traduzir_erro_analise(rc, dados, err_txt, ped.alvo)
    if ped.como_json:
        payload = {"chave": ped.alvo.chave, "classe": ped.alvo.classe, "parcial": False, "proximo": "fim", **dados}
        saida.write(json.dumps(payload, ensure_ascii=False) + "\n")
        saida.flush()
        return 0
    texto = _renderizar_manifesto_texto(ped.alvo, dados)
    return _emitir_texto_fatiado(ped, texto, versao=ped.alvo.identificador[:12], saida=saida)


def _html_para_texto(bruto: str | None) -> str:
    if not bruto:
        return ""
    com_quebras = _RE_TAG_QUEBRA.sub("\n", bruto)
    sem_tags = _RE_TAG_HTML.sub("", com_quebras)
    texto = html.unescape(sem_tags)
    return "\n".join(ln.rstrip() for ln in texto.splitlines()).strip()


def _formatar_lista_insumos(rot: str, insumos: Sequence[Mapping[str, Any]]) -> list[str]:
    if not insumos:
        return []
    linhas = ["", f"## Insumos ({len(insumos)})"]
    for ins in insumos:
        iid = ins.get("id", "?")
        linhas.append(
            f"#{iid} · {ins.get('titulo') or ''} · vira: {ins.get('vira') or '—'} · {ins.get('estado') or '—'} "
            f"(busca ler-analise card:{rot} --insumo {iid})"
        )
    return linhas


def _formatar_insumo(insumo: Mapping[str, Any]) -> str:
    """Cabeçalho curto e corpo do insumo como foi gravado, sem converter o HTML da figura."""
    cabeca = (
        f"# Insumo #{insumo.get('id', '?')} · {insumo.get('titulo') or ''}\n"
        f"estado: {insumo.get('estado') or '—'} · vira: {insumo.get('vira') or '—'}\n\n"
    )
    return cabeca + str(insumo.get("corpo") or "")


def _formatar_card_terminal(
    item: Mapping[str, Any],
    comentarios: Sequence[Mapping[str, Any]],
    insumos: Sequence[Mapping[str, Any]] = (),
) -> str:
    rot = rotulo_card(item, "?")
    titulo = str(item.get("titulo") or "").strip()
    nivel = str(item.get("nivel_nome") or item.get("classe") or "card")
    estado = _estado_legivel(item)
    cadeira = str(item.get("cadeira") or "—")
    executor = str(item.get("executor") or cadeira)
    linhas = [
        f"# {titulo}" if titulo else f"# Card #{rot}",
        f"#{rot} · {nivel} · {estado} · cadeira: {cadeira} · executor: {executor}",
    ]
    ancestrais = item.get("ancestrais")
    if isinstance(ancestrais, list) and ancestrais:
        trilha = " > ".join(
            f"#{rotulo_card(a)} {str(a.get('titulo') or '').strip()}".strip()
            for a in ancestrais
            if isinstance(a, Mapping)
        )
        if trilha:
            linhas.append(f"  em: {trilha}")
    corpo = _html_para_texto(str(item.get("descricao") or ""))
    if corpo:
        linhas.extend(("", corpo))
    linhas.extend(_formatar_lista_insumos(rot, insumos))
    linhas.extend(("", f"## Comentários ({len(comentarios)})"))
    if not comentarios:
        linhas.append("(sem comentários)")
    else:
        for c in comentarios:
            cid = c.get("id", "?")
            tipo = f" · {c['tipo']}" if c.get("tipo") else ""
            autor = c.get("autor") or "anônimo"
            carimbo = c.get("carimbo") or c.get("criado_em") or ""
            linhas.append(f"--- #{cid}{tipo} · {autor} · {carimbo} ---")
            c_txt = _html_para_texto(str(c.get("corpo") or ""))
            if c_txt:
                linhas.append(c_txt)
            if c.get("fecho_resultado") is not None:
                dest = f" — {c['fecho_destino']}" if c.get("fecho_destino") else ""
                linhas.append(f"fecho: {c['fecho_resultado']}{dest}")
            linhas.append("")
    return "\n".join(linhas).rstrip() + "\n"


def _emitir_texto_fatiado(
    ped: PedidoAnalitico,
    texto: str,
    *,
    versao: str,
    saida: TextIO,
    extra_json: Mapping[str, Any] | None = None,
) -> int:
    max_b = ped.max_bytes if ped.max_bytes is not None else (None if ped.inteiro else teto_pagina_leitura())
    res = le_memoria(
        texto.encode("utf-8"),
        nome=ped.alvo.chave,
        linhas=ped.linhas,
        offset=ped.offset,
        max_bytes=max_b,
        inteiro=ped.inteiro,
    )
    if "erro" in res and "conteudo" not in res:
        raise Recusa(
            int(res.get("exit_code") or SAIDA_ERRO),
            "flag-invalida",
            onde="--linhas/--offset",
            recebido=ped.linhas or str(ped.offset),
            regra=REGRA_ANALITICO,
            cura=str(res.get("erro") or "faixa inválida"),
            proximo=f"busca ler-analise {shlex.quote(ped.alvo.chave)}",
        )
    ini_b, fim_b = res["bytes"]
    total_b = int(res.get("bytes_total") or 0)
    parcial = bool(res.get("parcial"))
    versao_final = versao or str(res.get("versao") or "")
    parte = "inteiro" if not parcial and ini_b == 0 else f"bytes {ini_b}–{fim_b} de {total_b}"
    extra_mb = f" --max-bytes {ped.max_bytes}" if ped.max_bytes else ""
    extra_ins = f" --insumo {ped.insumo}" if ped.insumo is not None else ""
    proximo = (
        f"busca ler-analise {shlex.quote(ped.alvo.chave)}{extra_ins} --offset {fim_b}{extra_mb}"
        if parcial
        else "fim"
    )
    payload: dict[str, Any] = {
        "cabecalho": f"{ped.alvo.chave} · versão {versao_final} · {parte}",
        "chave": ped.alvo.chave,
        "classe": ped.alvo.classe,
        "versao": versao_final,
        "parte": parte,
        "parcial": parcial,
        "proximo": proximo,
        "bytes": [ini_b, fim_b],
        "total": total_b,
        "conteudo": str(res.get("conteudo") or ""),
    }
    if extra_json:
        payload.update(extra_json)
    if ped.como_json:
        saida.write(json.dumps(payload, ensure_ascii=False) + "\n")
        saida.flush()
        return 0
    saida.write(payload["cabecalho"] + "\n")
    conteudo = payload["conteudo"]
    if conteudo:
        saida.write(conteudo if conteudo.endswith("\n") else conteudo + "\n")
    if parcial:
        saida.write(f"--\nproximo: {proximo}\n")
    saida.flush()
    return 0


def _obter_json_rastreador(
    url: str,
    headers: Mapping[str, str],
    chave: str,
    *,
    etapa: str,
) -> Any:
    try:
        status, dados = _http_get_json(url, headers, prazo=PRAZO_HTTP_S)
    except TimeoutError:
        raise Recusa(
            SAIDA_INDETERMINAVEL,
            "tempo-esgotado",
            onde="rastreador",
            recebido=chave,
            regra=REGRA_ANALITICO,
            cura=f"tempo esgotado ao {etapa} no rastreador",
            proximo=f"busca ler-analise {shlex.quote(chave)}",
        ) from None
    except (OSError, ValueError) as exc:
        raise Recusa(
            SAIDA_QUEBRA,
            "dependencia-indisponivel",
            onde="rastreador",
            recebido=chave,
            regra=REGRA_ANALITICO,
            cura=f"rastreador indisponível ao {etapa} ({exc})",
            proximo="ops listar instancia",
        ) from None

    if status == HTTP_NAO_ENCONTRADO:
        raise Recusa(
            SAIDA_ENGANO,
            "chave-inexistente",
            onde="chave",
            recebido=chave,
            regra=REGRA_ANALITICO,
            cura=f"card '{chave}' não encontrado no rastreador",
            proximo="tarefas listar",
        )
    if status in HTTP_NEGADO:
        raise Recusa(
            SAIDA_BLOQUEIO,
            "acesso-negado",
            onde="rastreador",
            recebido=chave,
            regra=REGRA_ANALITICO,
            cura=f"acesso negado pelo rastreador ao {etapa} (HTTP {status})",
            proximo="",
        )
    if status != HTTP_OK:
        raise Recusa(
            SAIDA_QUEBRA,
            "dependencia-indisponivel",
            onde="rastreador",
            recebido=chave,
            regra=REGRA_ANALITICO,
            cura=f"resposta inesperada ao {etapa} (HTTP {status})",
            proximo="ops listar instancia",
        )
    return dados


def _extrair_lista_comentarios(com_resp: Any) -> list[Mapping[str, Any]]:
    if isinstance(com_resp, Mapping) and isinstance(com_resp.get("comentarios"), list):
        return [c for c in com_resp["comentarios"] if isinstance(c, Mapping)]
    if isinstance(com_resp, list):
        return [c for c in com_resp if isinstance(c, Mapping)]
    return []


def _ler_insumo_card_terminal(
    ped: PedidoAnalitico,
    *,
    url_insumos: str,
    headers: Mapping[str, str],
    insumos: Sequence[Mapping[str, Any]],
    saida: TextIO,
) -> int:
    """Serve o corpo gravado de um insumo do card terminal pedido em `--insumo`."""
    if not any(ins.get("id") == ped.insumo for ins in insumos):
        raise Recusa(
            SAIDA_ENGANO,
            "chave-inexistente",
            onde="--insumo",
            recebido=f"{ped.alvo.chave} --insumo {ped.insumo}",
            regra=REGRA_ANALITICO,
            cura=f"o insumo {ped.insumo} não existe em {ped.alvo.chave}; a leitura do card lista os insumos dele",
            proximo=f"busca ler-analise {shlex.quote(ped.alvo.chave)}",
        )
    insumo = _obter_json_rastreador(
        f"{url_insumos}/{ped.insumo}",
        headers,
        ped.alvo.chave,
        etapa="ler insumo do card",
    )
    dados = insumo if isinstance(insumo, Mapping) else {}
    versao = str(dados.get("atualizado_em") or dados.get("criado_em") or "")
    return _emitir_texto_fatiado(
        ped,
        _formatar_insumo(dados),
        versao=versao,
        saida=saida,
        extra_json={"insumo": ped.insumo, "vira": dados.get("vira"), "estado": dados.get("estado")},
    )


def _ler_card_terminal(ped: PedidoAnalitico, env: Mapping[str, str], saida: TextIO) -> int:
    _exigir_sujeito(env, ped.alvo.chave)
    base = _base_rastreador(env)
    headers = _headers_rastreador(env)
    ref = ped.alvo.identificador

    resolved = _obter_json_rastreador(
        f"{base}/chaves/{urllib.parse.quote(ref, safe='')}",
        headers,
        ped.alvo.chave,
        etapa="resolver referência do card",
    )
    item_ref = resolved.get("chave") or resolved.get("id") if isinstance(resolved, Mapping) else None
    if not item_ref:
        raise Recusa(
            SAIDA_QUEBRA,
            "dependencia-indisponivel",
            onde="rastreador",
            recebido=ped.alvo.chave,
            regra=REGRA_ANALITICO,
            cura="referência resolvida sem identificador de card",
            proximo="ops listar instancia",
        )

    item_id = urllib.parse.quote(str(item_ref), safe="")
    item = _obter_json_rastreador(
        f"{base}/itens/{item_id}",
        headers,
        ped.alvo.chave,
        etapa="ler detalhe do card",
    )
    if not isinstance(item, Mapping):
        raise Recusa(
            SAIDA_QUEBRA,
            "dependencia-indisponivel",
            onde="rastreador",
            recebido=ped.alvo.chave,
            regra=REGRA_ANALITICO,
            cura="detalhe do card devolvido em formato inválido",
            proximo="ops listar instancia",
        )

    terminais = _terminais_do_rastreador(base, headers)
    rot = rotulo_card(item, ref)
    if not card_eh_terminal(item, terminais):
        est = _estado_legivel(item)
        raise Recusa(
            SAIDA_ERRO,
            "card-ativo",
            onde="chave",
            recebido=ped.alvo.chave,
            regra=REGRA_ANALITICO,
            cura=f"card {rot} ainda está aberto no funil ({est}); leia pela leitura comum de tarefas",
            proximo=f"tarefas ler {rot}",
        )

    url_insumos = f"{base}/itens/{item_id}/insumos"
    ins_resp = _obter_json_rastreador(
        url_insumos,
        headers,
        ped.alvo.chave,
        etapa="listar insumos do card",
    )
    ins_lista = ins_resp.get("insumos") if isinstance(ins_resp, Mapping) else None
    insumos = [i for i in ins_lista if isinstance(i, Mapping)] if isinstance(ins_lista, list) else []
    if ped.insumo is not None:
        return _ler_insumo_card_terminal(
            ped, url_insumos=url_insumos, headers=headers, insumos=insumos, saida=saida,
        )

    com_resp = _obter_json_rastreador(
        f"{base}/itens/{item_id}/comentarios",
        headers,
        ped.alvo.chave,
        etapa="ler comentários do card",
    )
    comentarios = _extrair_lista_comentarios(com_resp)
    texto = _formatar_card_terminal(item, comentarios, insumos)
    versao = str(item.get("ultimo_movimento") or item.get("chave") or rot)
    return _emitir_texto_fatiado(
        ped,
        texto,
        versao=versao,
        saida=saida,
        extra_json={"card_id": item.get("id"), "estado": _estado_legivel(item), "comentarios_total": len(comentarios)},
    )


def executar_ler_analise(
    args: Sequence[str],
    *,
    saida: TextIO,
    erro: TextIO,
    env: Mapping[str, str] | None = None,
    bin_analise: Path | None = None,
) -> int:
    """Ponto de entrada do ato `busca ler-analise`."""
    amb = os.environ if env is None else env
    ctx = ContextoAnalise(env=amb, bin_analise=_caminho_bin_analise(bin_analise, amb))
    try:
        ped = parsear_pedido(args)
        if ped.alvo.tipo == "analise":
            return _ler_objeto_analise(ped, ctx, saida)
        return _ler_card_terminal(ped, amb, saida)
    except Recusa as rec:
        return escrever_lista([rec], fluxo=erro, verbo="busca", ato="ler-analise")
