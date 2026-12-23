"""Cliente HTTP fino do verbo `pesquisar` (2026.4473.p7, r1, r3, r7, r14, r15, r22; #4849 t6).

Encaminha os atos remotos à API do serviço isolado `pf-coleta-pesquisa.service`
(padrão `http://10.250.0.2:8890`, override `PF_PESQUISA_SERVICO_URL`) e executa
`puxar-lote` localmente na conta da casa usando exclusivamente a biblioteca
padrão do Python.

Nunca importa navegador, leitor de binário, OCR nem módulos de coleta na conta
da casa, e nunca toca `/srv/platafirma/casa/var/pesquisa`.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Any

from . import recepcao
from .envelope import FalhaFonte, UsoInvalido, envelope
from .manifesto import render_md, slug_trabalho

URL_SERVICO_PADRAO = "http://10.250.0.2:8890"
TIMEOUT_HTTP_S = 42.0
_MIN_PARTES_CUSTODIA = 2
_HTTP_BAD_REQUEST = 400
_MAX_PASSOS_PADRAO = 5
_ACOES_TAREFA = frozenset({"listar", "status", "retomar", "cancelar"})


def _url_servico(base_url: str | None = None) -> str:
    return (base_url or os.environ.get("PF_PESQUISA_SERVICO_URL") or URL_SERVICO_PADRAO).rstrip("/")


def _slug_de(trab: Any) -> str:
    if trab is None:
        return slug_trabalho(None)
    if isinstance(trab, str):
        return slug_trabalho(trab)
    return slug_trabalho(getattr(trab, "slug", None))


def _chamar_servico(
    metodo: str,
    caminho: str,
    corpo: dict[str, Any] | None = None,
    *,
    timeout: float = TIMEOUT_HTTP_S,
    base_url: str | None = None,
) -> dict[str, Any]:
    url = _url_servico(base_url) + caminho
    dados = json.dumps(corpo, ensure_ascii=False).encode("utf-8") if corpo is not None else None
    cabecalhos = {"Accept": "application/json"}
    if dados is not None:
        cabecalhos["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=dados, headers=cabecalhos, method=metodo)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            bruto = resp.read().decode("utf-8", "replace")
            return json.loads(bruto) if bruto.strip() else {}
    except urllib.error.HTTPError as err:
        bruto_err = err.read().decode("utf-8", "replace")
        try:
            payload = json.loads(bruto_err) if bruto_err.strip() else {}
        except ValueError:
            payload = {}
        causa = str(payload.get("causa") or f"servico-http-{err.code}")
        if err.code == _HTTP_BAD_REQUEST:
            raise UsoInvalido(causa) from err
        extra = {
            k: v
            for k, v in payload.items()
            if k not in ("ok", "ato", "trabalho", "tipo", "causa")
        }
        raise FalhaFonte(causa, **extra) from err
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise FalhaFonte(
            "servico-pesquisa-indisponivel",
            detalhe=f"{type(exc).__name__}: {str(exc)[:180]}",
        ) from exc
    except ValueError as exc:
        raise FalhaFonte("servico-resposta-invalida", detalhe=str(exc)[:180]) from exc


def eh_alvo_custodia(alvo: str) -> bool:
    """True quando `ler` recebe chave `pesquisa:<trabalho>/<arq>` ou caminho local legado."""
    s = (alvo or "").strip()
    return s.startswith(("pesquisa:", "/"))


def _parsear_chave_custodia(alvo: str) -> tuple[str, str]:
    s = (alvo or "").strip()
    if not s:
        raise UsoInvalido("caminho-custodia-invalido")
    if s.startswith("/"):
        raise UsoInvalido(
            "caminho-local-descontinuado: use chave lógica pesquisa:<trabalho>/<arquivo>"
        )
    if not s.startswith("pesquisa:"):
        raise UsoInvalido("caminho-custodia-invalido")
    rel = s.split(":", 1)[1].strip("/")
    partes = PurePosixPath(rel).parts
    if len(partes) < _MIN_PARTES_CUSTODIA or any(p in ("", ".", "..") for p in partes):
        raise UsoInvalido("chave-custodia-incompleta")
    return partes[0], "/".join(partes[1:])


def ler_custodia(
    alvo: str,
    *,
    opcoes: dict[str, Any] | None = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    """Lê arquivo custodiado no depósito da conta isolada via endpoint `/custodia/...`."""
    slug, arq_rel = _parsear_chave_custodia(alvo)
    slug_q = urllib.parse.quote(slug, safe="")
    arq_q = urllib.parse.quote(arq_rel, safe="/")
    opc = {k: v for k, v in (opcoes or {}).items() if v not in (None, "", False)}
    resp = _chamar_servico("POST", f"/custodia/{slug_q}/{arq_q}", opc, base_url=base_url)
    return {
        "chave": resp.get("chave") or f"pesquisa:{slug}/{arq_rel}",
        "trabalho": slug,
        "resultado": resp.get("resultado") or {},
    }


def consultar(  # noqa: PLR0913 — contrato público retrocompatível com filtros opcionais nomeados
    consulta: str,
    *,
    k: int = 8,
    categoria: str = "geral",
    desde: int | None = None,
    idioma: str = "auto",
    pagina: int = 1,
    incluir_dominios: list[str] | None = None,
    excluir_dominios: list[str] | None = None,
    custodia: bool = False,
    trab: Any = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    payload = {
        "trabalho": _slug_de(trab),
        "custodia": bool(custodia),
        "consulta": consulta,
        "k": k,
        "categoria": categoria,
        "desde": desde,
        "idioma": idioma,
        "pagina": pagina,
        "incluir_dominios": list(incluir_dominios or []),
        "excluir_dominios": list(excluir_dominios or []),
    }
    return _chamar_servico("POST", "/ato/consultar", payload, base_url=base_url)


def api(  # noqa: PLR0913 — contrato público retrocompatível com opções nomeadas de consulta de API
    acao: str,
    *,
    endpoint_id: str | None = None,
    consulta: str | None = None,
    filtro: dict[str, Any] | None = None,
    variaveis: dict[str, Any] | None = None,
    max_chars: int = 6000,
    offset: int = 0,
    custodia: bool = False,
    trab: Any = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "trabalho": _slug_de(trab),
        "acao": acao,
        "custodia": bool(custodia),
    }
    if endpoint_id is not None:
        payload["id"] = endpoint_id
    if consulta is not None:
        payload["consulta"] = consulta
    if filtro is not None:
        payload["filtro"] = filtro
    if variaveis is not None:
        payload["variaveis"] = variaveis
    if acao == "consultar":
        payload["max_chars"] = max_chars
        payload["offset"] = offset
    return _chamar_servico("POST", "/ato/api", payload, base_url=base_url)


def resolver(  # noqa: PLR0913 — contrato público retrocompatível com parâmetros opcionais nomeados
    tipo: str,
    ident: str,
    *,
    completo: bool = False,
    custodia: bool = False,
    trab: Any = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    payload = {
        "trabalho": _slug_de(trab),
        "custodia": bool(custodia),
        "tipo": tipo,
        "identificador": ident,
        "completo": bool(completo),
    }
    return _chamar_servico("POST", "/ato/resolver", payload, base_url=base_url)


def ler(  # noqa: PLR0913 — contrato público retrocompatível com opções nomeadas de leitura e navegação
    url: str,
    *,
    trab: Any = None,
    base_url: str | None = None,
    custodia: bool = False,
    foco: str | None = None,
    render: bool = False,
    rolar: int = 0,
    paginar: str | None = None,
    max_passos: int = _MAX_PASSOS_PADRAO,
    esperar: str | None = None,
    rede: bool = False,
    paginas: str | None = None,
    max_chars: int = 6000,
    offset: int = 0,
    imagens: bool = False,
    integral: bool = False,
) -> dict[str, Any]:
    tem_rolar = isinstance(rolar, int) and not isinstance(rolar, bool) and rolar > 0
    payload = {
        "trabalho": _slug_de(trab),
        "custodia": bool(custodia),
        "url": url,
        "foco": foco,
        "render": bool(render) or bool(esperar) or bool(rede) or tem_rolar or bool(paginar),
        "max_chars": max_chars,
        "offset": offset,
        "imagens": bool(imagens),
        "integral": bool(integral),
        "esperar": esperar,
        "rede": bool(rede),
        "paginas": paginas,
        "rolar": rolar,
        "paginar": paginar,
        "max_passos": max_passos,
    }
    return _chamar_servico("POST", "/ato/ler", payload, base_url=base_url)


def percorrer(  # noqa: PLR0913 — contrato público retrocompatível com opções assíncronas nomeadas
    semente: str,
    *,
    trab: Any = None,
    opcoes: dict[str, Any] | None = None,
    assincrono: bool = False,
    prazo_async_s: float | None = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    opc = opcoes or {}
    async_efetivo = bool(assincrono or opc.get("assincrono", False))
    prazo_efetivo = prazo_async_s if prazo_async_s is not None else opc.get("prazo_async_s")
    payload: dict[str, Any] = {
        "trabalho": _slug_de(trab),
        "custodia": True,
        "semente": semente,
        "dominios": list(opc.get("dominios") or []),
        "profundidade": int(opc.get("profundidade", 3)),
        "teto": int(opc.get("teto", 100)),
        "intervalo": float(opc.get("intervalo", 0.2)),
        "assincrono": async_efetivo,
    }
    if prazo_efetivo is not None:
        payload["prazo_async_s"] = prazo_efetivo
    return _chamar_servico("POST", "/ato/percorrer", payload, base_url=base_url)


def _payload_retencao(
    urls: list[str],
    *,
    imagens: bool,
    assincrono: bool,
    prazo_async_s: float | None,
    trab: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "trabalho": _slug_de(trab),
        "custodia": True,
        "urls": list(urls),
        "imagens": bool(imagens),
        "assincrono": bool(assincrono),
    }
    if prazo_async_s is not None:
        payload["prazo_async_s"] = prazo_async_s
    return payload


def coletar(  # noqa: PLR0913 — contrato público retrocompatível com opções assíncronas nomeadas
    urls: list[str],
    *,
    imagens: bool = False,
    assincrono: bool = False,
    prazo_async_s: float | None = None,
    trab: Any = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    payload = _payload_retencao(
        urls,
        imagens=imagens,
        assincrono=assincrono,
        prazo_async_s=prazo_async_s,
        trab=trab,
    )
    return _chamar_servico("POST", "/ato/coletar", payload, base_url=base_url)


def reter(  # noqa: PLR0913 — contrato público alinhado a coletar com opções assíncronas nomeadas
    urls: list[str],
    *,
    imagens: bool = False,
    assincrono: bool = False,
    prazo_async_s: float | None = None,
    trab: Any = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    """Envia URLs ao serviço isolado para retenção sob custódia automática no depósito."""
    payload = _payload_retencao(
        urls,
        imagens=imagens,
        assincrono=assincrono,
        prazo_async_s=prazo_async_s,
        trab=trab,
    )
    return _chamar_servico("POST", "/ato/reter", payload, base_url=base_url)


def hist(  # noqa: PLR0913 — contrato público retrocompatível com parâmetros opcionais nomeados
    url: str,
    *,
    em: str | None = None,
    salvar: bool = False,
    leitura: dict[str, Any] | None = None,
    custodia: bool = False,
    trab: Any = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    janela = leitura or {}
    payload: dict[str, Any] = {
        "trabalho": _slug_de(trab),
        "custodia": bool(custodia),
        "url": url,
        "em": em,
        "salvar": bool(salvar),
        "foco": janela.get("foco"),
        "max_chars": int(janela.get("max_chars", 6000)),
        "offset": int(janela.get("offset", 0)),
        "integral": bool(janela.get("integral", False)),
        "paginas": janela.get("paginas"),
    }
    return _chamar_servico("POST", "/ato/historico", payload, base_url=base_url)


def manifesto(
    trab: Any = None,
    *,
    md: bool = False,
    base_url: str | None = None,
) -> dict[str, Any]:
    slug = _slug_de(trab)
    env = _chamar_servico("POST", "/ato/manifesto", {"trabalho": slug, "md": bool(md)}, base_url=base_url)
    if md and "_md" not in env:
        env["_md"] = render_md(slug, env.get("linhas") or [])
    return env


def exportar(
    *,
    rotulo: str | None = None,
    excluir: list[str] | None = None,
    trab: Any = None,
    juntar: str | None = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    payload = {
        "trabalho": _slug_de(trab),
        "rotulo": rotulo,
        "excluir": list(excluir or []),
        "juntar": juntar,
    }
    return _chamar_servico("POST", "/ato/exportar", payload, base_url=base_url)


def _ler_texto_relatorio(relatorio: str | Path) -> tuple[str, str]:
    if str(relatorio) == "-":
        return sys.stdin.read(), "<stdin>"
    caminho = Path(relatorio)
    if not caminho.exists():
        raise UsoInvalido(f"relatorio-inexistente:{caminho}")
    return caminho.read_text(encoding="utf-8"), str(caminho)


def citacoes(
    relatorio: str | Path,
    *,
    trab: Any = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    texto, origem = _ler_texto_relatorio(relatorio)
    payload = {
        "trabalho": _slug_de(trab),
        "texto_relatorio": texto,
        "relatorio": origem,
    }
    return _chamar_servico("POST", "/citacoes", payload, base_url=base_url)


def saude(*, trab: Any = None, base_url: str | None = None) -> dict[str, Any]:
    env = _chamar_servico("GET", "/saude", base_url=base_url)
    if not env:
        return envelope("saude", _slug_de(trab), ok=False, saudavel=False, causa="servico-pesquisa-indisponivel")
    return env


_BANCADA_TIMEOUT_PADRAO_S = 25.0
_BANCADA_TIMEOUT_MIN_S = 1.0
_BANCADA_TIMEOUT_MAX_S = 35.0
_BANCADA_MAX_BYTES_MIN = 256
_BANCADA_MAX_BYTES_MAX = 262144
_BANCADA_MARGEM_HTTP_S = 8.0


def bancada(
    comando: str,
    *,
    timeout_s: float | None = None,
    max_bytes: int | None = None,
    trab: Any = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    if not isinstance(comando, str) or not comando.strip():
        raise UsoInvalido("comando-ausente")
    prazo = _BANCADA_TIMEOUT_PADRAO_S if timeout_s is None else float(timeout_s)
    if isinstance(timeout_s, bool) or not (_BANCADA_TIMEOUT_MIN_S <= prazo <= _BANCADA_TIMEOUT_MAX_S):
        raise UsoInvalido("parametro-bancada-invalido")
    payload: dict[str, Any] = {
        "trabalho": _slug_de(trab),
        "comando": comando,
    }
    if timeout_s is not None:
        payload["timeout_s"] = prazo
    if max_bytes is not None:
        if isinstance(max_bytes, bool) or not (_BANCADA_MAX_BYTES_MIN <= int(max_bytes) <= _BANCADA_MAX_BYTES_MAX):
            raise UsoInvalido("parametro-bancada-invalido")
        payload["max_bytes"] = int(max_bytes)
    http_timeout = max(TIMEOUT_HTTP_S, prazo + _BANCADA_MARGEM_HTTP_S)
    return _chamar_servico("POST", "/ato/bancada", payload, timeout=http_timeout, base_url=base_url)


def publicar_lote(
    *,
    trab: Any = None,
    incluir_bancada: bool = False,
    base_url: str | None = None,
) -> dict[str, Any]:
    """Aciona a publicação de lote assinado na conta isolada via API HTTP."""
    payload = {
        "trabalho": _slug_de(trab),
        "incluir_bancada": bool(incluir_bancada),
    }
    return _chamar_servico("POST", "/ato/publicar-lote", payload, base_url=base_url)


def puxar_lote(
    *,
    trab: Any = None,
    dir_troca: Path | str | None = None,
    dir_lotes_casa: Path | str | None = None,
    signatarios_arq: Path | str | None = None,
) -> dict[str, Any]:
    """Executa a busca e conferência em sete passos localmente na conta da casa."""
    res = recepcao.puxar_lotes(
        dir_troca=dir_troca,
        dir_lotes_casa=dir_lotes_casa,
        signatarios_arq=signatarios_arq,
    )
    ok = bool(res.pop("ok", True))
    return envelope("puxar-lote", _slug_de(trab), ok=ok, **res)


def trabalhos(
    acao: str = "listar",
    *,
    alvo: str | None = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    """Lista trabalhos custodiados ou descarta um trabalho explícito no depósito isolado."""
    acao_norm = (acao or "").strip().lower()
    payload: dict[str, Any] = {"acao": acao_norm}
    if acao_norm == "descartar":
        if not isinstance(alvo, str) or not alvo.strip():
            raise UsoInvalido("trabalho-ausente")
        payload["alvo"] = alvo.strip()
    elif acao_norm != "listar":
        raise UsoInvalido(f"acao-trabalhos-desconhecida:{acao_norm or 'vazia'}")
    return _chamar_servico("POST", "/ato/trabalhos", payload, base_url=base_url)


def tarefa(  # noqa: PLR0913 — contrato público explícito com filtros e prazo nomeados
    acao: str,
    *,
    id_tarefa: str | None = None,
    trabalho: str | None = None,
    estado: str | None = None,
    prazo_async_s: float | None = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    """Lista, consulta status, retoma ou cancela tarefas assíncronas na conta isolada."""
    acao_norm = (acao or "").strip().lower()
    if acao_norm not in _ACOES_TAREFA:
        raise UsoInvalido(f"acao-tarefa-desconhecida:{acao_norm or 'vazia'}")
    payload: dict[str, Any] = {"acao": acao_norm}
    if acao_norm == "listar":
        if isinstance(trabalho, str) and trabalho.strip():
            payload["trabalho_filtro"] = trabalho.strip()
        if isinstance(estado, str) and estado.strip():
            payload["estado"] = estado.strip()
    else:
        if not isinstance(id_tarefa, str) or not id_tarefa.strip():
            raise UsoInvalido("tarefa-ausente")
        payload["id_tarefa"] = id_tarefa.strip()
        if acao_norm == "retomar" and prazo_async_s is not None:
            payload["prazo_async_s"] = prazo_async_s
    return _chamar_servico("POST", "/ato/tarefa", payload, base_url=base_url)
