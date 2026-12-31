# componente: componente:verbo-acervo
"""Cliente HTTP único da API do acervo (`api:acervo`).

Resolve `ACERVO_URL` (padrão `http://127.0.0.1:8105`), envia cabeçalhos internos de
rastreamento e `If-Match`, aplica prazo único com retry seguro em leitura e traduz
problemas RFC 9457 para saídas CLI de 0 a 5.
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rastreador.cliente import ErroAPI as _ErroAPIBase
from rastreador.cliente import montar_cabecalhos as _montar_cabecalhos_base

ACERVO_URL_PADRAO = "http://127.0.0.1:8105"
PRAZO_PADRAO_S = 15.0
PRAZO_MINIMO_S = 1.0
_MARGEM_PRAZO_S = 2.0
_PAUSA_RETRY_S = 0.25
_TENTATIVAS_LEITURA = 2
_ESQUEMAS_ACEITOS = frozenset({"http", "https"})
_HTTP_OK_MIN = 200
_HTTP_OK_MAX = 300
_HTTP_NAO_ENCONTRADO = 404
_HTTP_INDISPONIVEL = 503
_BLOCO_ENVIO = 256 * 1024
_PRAZO_ENVIO_S = 120.0
_PORTA_HTTP = 80
_PORTA_HTTPS = 443
_STATUS_ENGANO = frozenset({404, 409, 412})
_STATUS_ERRO_FORMA = frozenset({400, 405, 422})
_STATUS_ACESSO = frozenset({401, 403})
_STATUS_RETRY = frozenset({502, 503, 504})
_ERRNOS_CONEXAO = frozenset({111, -2, -3, 101})
_SAIDA_OK = 0
_SAIDA_ENGANO = 1
_SAIDA_FORMA = 2
_SAIDA_INDISPONIVEL = 3
_SAIDA_ACESSO = 4
_SAIDA_INDETERMINAVEL = 5

_DEPENDENCIA_POR_CODIGO: dict[str, str] = {
    "banco-indisponivel": "banco",
    "guarda-indisponivel": "guarda",
    "acervo-indisponivel": "acervo",
}


def _ascii_limpo(valor: str) -> str:
    return valor.encode("ascii", "ignore").decode("ascii").strip()


def resolver_url_base(env: Mapping[str, str] | None = None) -> str:
    """Resolve `ACERVO_URL` sem o sufixo `/api`, validando esquema HTTP ou HTTPS."""
    amb = os.environ if env is None else env
    bruta = (amb.get("ACERVO_URL") or ACERVO_URL_PADRAO).strip().rstrip("/")
    bruta = bruta.removesuffix("/api").rstrip("/") or ACERVO_URL_PADRAO
    partes = urllib.parse.urlsplit(bruta)
    if partes.scheme.lower() not in _ESQUEMAS_ACEITOS or not partes.netloc:
        raise ErroAPI(
            saida=_SAIDA_INDISPONIVEL,
            codigo="acervo-indisponivel",
            detail=f"ACERVO_URL inválida: «{bruta}»",
            fatos={"dependencia": "acervo", "url": bruta, "causa": "url-invalida"},
            passo="resolver ACERVO_URL",
        )
    return bruta


def _prazo_efetivo(env: Mapping[str, str] | None, prazo_s: float | None) -> float:
    if prazo_s is not None and prazo_s > 0:
        return max(PRAZO_MINIMO_S, float(prazo_s))
    bruto = ((os.environ if env is None else env).get("PF_PRAZO_S") or "").strip()
    try:
        val = float(bruto)
    except ValueError:
        return PRAZO_PADRAO_S
    if val <= 0:
        return PRAZO_PADRAO_S
    ajustado = min(val - 0.5, PRAZO_PADRAO_S) if val > _MARGEM_PRAZO_S else val
    return max(PRAZO_MINIMO_S, ajustado)


def montar_cabecalhos(
    env: Mapping[str, str] | None = None,
    *,
    if_match: str | None = None,
    accept: str = "application/json",
    tem_corpo: bool = False,
    content_type: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, str]:
    """Monta cabeçalhos HTTP internos de autoria, sessão, rastreio, `If-Match` e `Idempotency-Key`."""
    headers = _montar_cabecalhos_base(env, tem_corpo=tem_corpo)
    headers["Accept"] = accept
    if content_type:
        headers["Content-Type"] = content_type
    if if_match:
        etag = _ascii_limpo(if_match).strip('"')
        if etag:
            headers["If-Match"] = f'"{etag}"'
    if idempotency_key:
        chave = _ascii_limpo(idempotency_key)
        if chave:
            headers["Idempotency-Key"] = chave
    return headers


@dataclass(frozen=True)
class OpcoesRequisicao:
    """Parâmetros opcionais de uma chamada HTTP em `ClienteAcervo.requisitar`."""

    params: Mapping[str, Any] | None = None
    corpo: Any = None
    corpo_bytes: bytes | None = None
    content_type: str | None = None
    idempotency_key: str | None = None
    if_match: str | None = None
    accept: str = "application/json"
    texto_cru: bool = False
    prefixo_api: bool = True
    passo: str = ""


@dataclass(frozen=True)
class RespostaAPI:
    """Resposta bem-sucedida (2xx) devolvida por `api:acervo`."""

    status: int
    dados: Any
    cabecalhos: dict[str, str] = field(default_factory=dict)
    texto_bruto: str | None = None

    @property
    def etag(self) -> str:
        """Retorna o valor do cabeçalho `ETag` sem aspas nem marcador fraco."""
        return (self.cabecalhos.get("etag") or "").strip().removeprefix("W/").strip().strip('"')


ErroAPI = _ErroAPIBase


def _achatar_item(chave: str, item: Any) -> str | bool | int | float | None:
    if item is None or isinstance(item, (str, bool, int, float)):
        return item
    if isinstance(item, Mapping):
        if chave == "lastros" and "conceito" in item and "tipo" in item:
            return f"{item['conceito']} ({item['tipo']})"
        if chave == "evidencias" and "conceito" in item and "id" in item:
            return f"{item['conceito']}#{item['id']} ({item.get('garantia', '')})"
        if chave == "reparo" and "motivo" in item:
            return str(item["motivo"])
        if chave == "errors" and "codigo" in item:
            return f"{item.get('pointer') or '/'}: {item['codigo']}"
        return json.dumps(dict(item), ensure_ascii=False)
    return str(item)


def achatar_fatos(brutos: Mapping[str, Any]) -> dict[str, Any]:
    """Garante fatos escalares ou listas rasas de escalares para `desfechante.Fatos`."""
    saida: dict[str, Any] = {}
    for chave, valor in brutos.items():
        if isinstance(valor, (list, tuple)):
            itens = [_achatar_item(chave, it) for it in valor]
            if itens:
                saida[chave] = itens
        else:
            saida[chave] = _achatar_item(chave, valor)
    return saida


def _saida_http(status: int) -> int:
    if _HTTP_OK_MIN <= status < _HTTP_OK_MAX:
        return _SAIDA_OK
    if status in _STATUS_ENGANO:
        return _SAIDA_ENGANO
    if status in _STATUS_ERRO_FORMA:
        return _SAIDA_FORMA
    if status in _STATUS_ACESSO:
        return _SAIDA_ACESSO
    if status == _HTTP_INDISPONIVEL:
        return _SAIDA_INDISPONIVEL
    return _SAIDA_INDETERMINAVEL


def _decodificar_erro_http(status: int, corpo: str, headers: Mapping[str, str], passo: str) -> ErroAPI:
    try:
        bruto = json.loads(corpo) if corpo.strip() else {}
    except ValueError:
        bruto = {}
    doc = bruto if isinstance(bruto, dict) else {}
    padroes = {
        400: "argumento-invalido",
        401: "sem-sujeito",
        403: "origem-estranha",
        404: "endereco-inexistente",
        405: "metodo-nao-permitido",
        409: "conflito",
        412: "impressao-substituida",
        422: "argumento-invalido",
        503: "acervo-indisponivel",
    }
    codigo = str(doc.get("codigo") or "").strip() or padroes.get(status, "falha-interna")
    fatos: dict[str, Any] = dict(doc["fatos"]) if isinstance(doc.get("fatos"), Mapping) else {}
    retry_after = next((str(v).strip() for k, v in headers.items() if k.lower() == "retry-after" and str(v).strip()), "")
    saida = _saida_http(status)
    if saida == _SAIDA_INDISPONIVEL:
        dep = str(fatos.get("dependencia") or "").strip() or _DEPENDENCIA_POR_CODIGO.get(codigo, "acervo")
        fatos.setdefault("dependencia", dep)
        fatos.setdefault("passo", passo)
        fatos.setdefault("causa", str(_HTTP_INDISPONIVEL))
        if retry_after:
            fatos.setdefault("retry_after", retry_after)
    elif saida == _SAIDA_INDETERMINAVEL:
        fatos.setdefault("passo", passo)
        fatos.setdefault("status_http", status)
    erros = [dict(e) for e in doc.get("errors", []) if isinstance(e, Mapping)] if isinstance(doc.get("errors"), list) else []
    return ErroAPI(
        saida=saida,
        codigo=codigo,
        status=status,
        title=str(doc.get("title") or "").strip(),
        detail=str(doc.get("detail") or doc.get("erro") or "").strip(),
        fatos=fatos,
        errors=erros,
        retry_after=retry_after,
        passo=passo,
    )


def _falha_conexao(exc: BaseException) -> bool:
    motivo = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    return isinstance(motivo, (ConnectionRefusedError, socket.gaierror, FileNotFoundError)) or (
        isinstance(motivo, OSError) and getattr(motivo, "errno", None) in _ERRNOS_CONEXAO
    )


def _expandir_parametro(chave: str, valor: Any) -> list[tuple[str, str]]:
    if valor is None:
        return []
    if isinstance(valor, bool):
        return [(chave, "true" if valor else "false")]
    if isinstance(valor, Sequence) and not isinstance(valor, (str, bytes)):
        return [(chave, str(it)) for it in valor if it is not None and str(it) != ""]
    texto = str(valor)
    return [(chave, texto)] if texto else []


def _montar_query(params: Mapping[str, Any] | None) -> str:
    if not params:
        return ""
    pares = [par for k, v in params.items() for par in _expandir_parametro(k, v)]
    return urllib.parse.urlencode(pares)


class ClienteAcervo:
    """Cliente único de comunicação com `api:acervo`."""

    def __init__(
        self,
        *,
        url_base: str | None = None,
        env: Mapping[str, str] | None = None,
        prazo_s: float | None = None,
    ) -> None:
        self.env = dict(os.environ if env is None else env)
        bruta = (url_base or resolver_url_base(self.env)).rstrip("/").removesuffix("/api").rstrip("/")
        partes = urllib.parse.urlsplit(bruta)
        if partes.scheme.lower() not in _ESQUEMAS_ACEITOS or not partes.netloc:
            raise ErroAPI(
                saida=_SAIDA_INDISPONIVEL,
                codigo="acervo-indisponivel",
                detail=f"URL do acervo inválida: «{bruta}»",
                fatos={"dependencia": "acervo", "url": bruta, "causa": "url-invalida"},
                passo="inicializar cliente",
            )
        self.url_base = bruta
        self.prazo_s = _prazo_efetivo(self.env, prazo_s)

    def _montar_url(self, caminho: str, params: Mapping[str, Any] | None, *, prefixo_api: bool) -> str:
        limpo = "/" + caminho.strip().lstrip("/")
        if prefixo_api:
            limpo = limpo.removeprefix("/api") or "/"
            base = f"{self.url_base}/api{limpo}"
        else:
            base = f"{self.url_base}{limpo}"
        qs = _montar_query(params)
        return f"{base}?{qs}" if qs else base

    def url_conteudo_arquivo(self, sha256: str) -> str:
        """Retorna a URL completa de download em fluxo de um arquivo original."""
        return self._montar_url(f"/arquivos/{urllib.parse.quote(sha256, safe='')}/conteudo", None, prefixo_api=True)

    def requisitar(self, metodo: str, caminho: str, opcoes: OpcoesRequisicao | None = None) -> RespostaAPI:
        """Executa uma requisição HTTP contra `api:acervo` com corpo JSON ou bytes e retry só em leitura."""
        op = opcoes or OpcoesRequisicao()
        metodo_up = metodo.upper()
        url = self._montar_url(caminho, op.params, prefixo_api=op.prefixo_api)
        passo = op.passo or f"{metodo_up} {caminho}"
        data: bytes | None = None
        content_type = op.content_type
        if op.corpo_bytes is not None:
            data = op.corpo_bytes
            content_type = content_type or "application/octet-stream"
        elif op.corpo is not None:
            data = json.dumps(op.corpo, ensure_ascii=False).encode("utf-8")
            content_type = content_type or "application/json"
        idem = op.idempotency_key
        if idem is None and metodo_up == "POST" and not caminho.rstrip("/").endswith("/ensaios"):
            idem = str(uuid.uuid4())
        headers = montar_cabecalhos(
            self.env,
            if_match=op.if_match,
            accept=op.accept,
            tem_corpo=data is not None,
            content_type=content_type,
            idempotency_key=idem,
        )
        tentativas = _TENTATIVAS_LEITURA if metodo_up in ("GET", "HEAD") else 1

        for idx in range(tentativas):
            req = urllib.request.Request(url, data=data, headers=headers, method=metodo_up)
            try:
                with urllib.request.urlopen(req, timeout=self.prazo_s) as resp:
                    bruto = resp.read().decode("utf-8", errors="replace")
                    cab = {k.lower(): v for k, v in resp.headers.items()}
                    dados = bruto if op.texto_cru else (json.loads(bruto) if bruto.strip() else {})
                    return RespostaAPI(
                        status=int(resp.status),
                        dados=dados,
                        cabecalhos=cab,
                        texto_bruto=bruto if op.texto_cru else None,
                    )
            except urllib.error.HTTPError as exc:
                status = int(exc.code)
                corpo_err = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
                cab_err = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
                if status in _STATUS_RETRY and idx + 1 < tentativas:
                    time.sleep(_PAUSA_RETRY_S)
                    continue
                raise _decodificar_erro_http(status, corpo_err, cab_err, passo) from exc
            except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError) as exc:
                if idx + 1 < tentativas:
                    time.sleep(_PAUSA_RETRY_S)
                    continue
                if _falha_conexao(exc) or isinstance(exc, TimeoutError):
                    causa = "conexao-recusada" if _falha_conexao(exc) else "timeout"
                    raise ErroAPI(
                        saida=_SAIDA_INDISPONIVEL,
                        codigo="acervo-indisponivel",
                        detail=f"Serviço do acervo indisponível em {self.url_base}: {exc}",
                        fatos={"dependencia": "acervo", "url": self.url_base, "passo": passo, "causa": causa},
                        passo=passo,
                    ) from exc
                raise ErroAPI(
                    saida=_SAIDA_INDETERMINAVEL,
                    codigo="falha-transporte",
                    detail=f"Falha ao comunicar com a API do acervo: {exc}",
                    fatos={"passo": passo, "url": self.url_base, "causa": str(exc)},
                    passo=passo,
                ) from exc

        raise ErroAPI(saida=_SAIDA_INDISPONIVEL, codigo="acervo-indisponivel", passo=passo)

    def saude(self) -> RespostaAPI:
        """Lê `GET /health` do serviço do acervo."""
        return self.requisitar("GET", "/health", OpcoesRequisicao(prefixo_api=False, passo="ler saúde do acervo"))

    def listar_obras(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lista obras do catálogo com filtros combinados."""
        return self.requisitar("GET", "/obras", OpcoesRequisicao(params=params, passo="listar obras"))

    def ler_obra(self, ref: str, *, campos: str | None = None) -> RespostaAPI:
        """Lê a ficha completa de uma obra pelo código ou prefixo."""
        return self.requisitar(
            "GET",
            f"/obras/{urllib.parse.quote(ref, safe='')}",
            OpcoesRequisicao(params={"campos": campos} if campos else None, passo=f"ler obra {ref}"),
        )

    def listar_agentes(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lista agentes cadastrados no catálogo."""
        return self.requisitar("GET", "/agentes", OpcoesRequisicao(params=params, passo="listar agentes"))

    def ler_agente(self, codigo: str) -> RespostaAPI:
        """Lê um agente pela chave com variantes e obras."""
        return self.requisitar(
            "GET",
            f"/agentes/{urllib.parse.quote(codigo, safe='')}",
            OpcoesRequisicao(passo=f"ler agente {codigo}"),
        )

    def listar_tags(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lista tags livres do catálogo."""
        return self.requisitar("GET", "/tags", OpcoesRequisicao(params=params, passo="listar tags"))

    def listar_lista_acervo(self, nome: str) -> RespostaAPI:
        """Lê os valores de uma lista controlada do acervo."""
        return self.requisitar(
            "GET",
            f"/listas/{urllib.parse.quote(nome, safe='')}",
            OpcoesRequisicao(passo=f"ler lista {nome}"),
        )

    def listar_arquivos(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lista arquivos originais sob guarda."""
        return self.requisitar("GET", "/arquivos", OpcoesRequisicao(params=params, passo="listar arquivos"))

    def ler_arquivo(self, sha256: str) -> RespostaAPI:
        """Lê a ficha técnica de um arquivo pelo SHA-256."""
        return self.requisitar(
            "GET",
            f"/arquivos/{urllib.parse.quote(sha256, safe='')}",
            OpcoesRequisicao(passo=f"ler arquivo {sha256}"),
        )

    def ler_impressao(self, ref: str) -> RespostaAPI:
        """Lê a ficha da impressão em serviço de uma obra."""
        return self.requisitar(
            "GET",
            f"/obras/{urllib.parse.quote(ref, safe='')}/impressao",
            OpcoesRequisicao(passo=f"ler impressão de {ref}"),
        )

    def ler_texto_obra(self, ref: str, *, faixa: str | None = None, if_match: str | None = None) -> RespostaAPI:
        """Lê o texto fiel da obra em UTF-8."""
        return self.requisitar(
            "GET",
            f"/obras/{urllib.parse.quote(ref, safe='')}/texto",
            OpcoesRequisicao(
                params={"faixa": faixa} if faixa else None,
                if_match=if_match,
                accept="text/markdown, text/plain;q=0.9, application/problem+json;q=0.8",
                texto_cru=True,
                passo=f"ler texto de {ref}",
            ),
        )

    def listar_secoes(
        self,
        ref: str,
        params: Mapping[str, Any] | None = None,
        *,
        if_match: str | None = None,
    ) -> RespostaAPI:
        """Lista as seções da impressão em serviço da obra."""
        return self.requisitar(
            "GET",
            f"/obras/{urllib.parse.quote(ref, safe='')}/secoes",
            OpcoesRequisicao(params=params, if_match=if_match, passo=f"listar seções de {ref}"),
        )

    def ler_secao(
        self,
        ref: str,
        ancora: str,
        *,
        recorte: str | None = None,
        faixa: str | None = None,
        if_match: str | None = None,
    ) -> RespostaAPI:
        """Lê uma seção da obra pela âncora com texto e referência."""
        params = {k: v for k, v in (("recorte", recorte), ("faixa", faixa)) if v}
        return self.requisitar(
            "GET",
            f"/obras/{urllib.parse.quote(ref, safe='')}/secoes/{urllib.parse.quote(ancora, safe='/')}",
            OpcoesRequisicao(params=params or None, if_match=if_match, passo=f"ler seção {ref}#{ancora}"),
        )

    def listar_conceitos(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lista conceitos do tesauro."""
        return self.requisitar("GET", "/tesauro/conceitos", OpcoesRequisicao(params=params, passo="listar conceitos"))

    def ler_conceito(self, codigo: str, *, campos: str | None = None) -> RespostaAPI:
        """Lê um conceito completo do tesauro."""
        return self.requisitar(
            "GET",
            f"/tesauro/conceitos/{urllib.parse.quote(codigo, safe='')}",
            OpcoesRequisicao(params={"campos": campos} if campos else None, passo=f"ler conceito {codigo}"),
        )

    def listar_candidatos(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lista candidatos do tesauro."""
        return self.requisitar("GET", "/tesauro/candidatos", OpcoesRequisicao(params=params, passo="listar candidatos"))

    def listar_lista_tesauro(self, nome: str) -> RespostaAPI:
        """Lê os valores de uma lista controlada do tesauro."""
        return self.requisitar(
            "GET",
            f"/tesauro/listas/{urllib.parse.quote(nome, safe='')}",
            OpcoesRequisicao(passo=f"ler lista do tesauro {nome}"),
        )

    def listar_conferencias(self) -> RespostaAPI:
        """Lista o resumo das conferências do tesauro."""
        return self.requisitar("GET", "/tesauro/conferencias", OpcoesRequisicao(passo="listar conferências do tesauro"))

    def ler_conferencia(self, chave: str, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lê as linhas acusadas por uma conferência do tesauro."""
        return self.requisitar(
            "GET",
            f"/tesauro/conferencias/{urllib.parse.quote(chave, safe='')}",
            OpcoesRequisicao(params=params, passo=f"ler conferência {chave}"),
        )

    def listar_mudancas_acervo(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lista mudanças do registro do acervo posteriores a `desde`."""
        return self.requisitar("GET", "/mudancas", OpcoesRequisicao(params=params, passo="listar mudanças do acervo"))

    def listar_mudancas_tesauro(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lista mudanças do registro do tesauro posteriores a `desde`."""
        return self.requisitar("GET", "/tesauro/mudancas", OpcoesRequisicao(params=params, passo="listar mudanças do tesauro"))

    def escrever(
        self,
        metodo: str,
        caminho: str,
        corpo: Any = None,
        opcoes: OpcoesRequisicao | None = None,
    ) -> RespostaAPI:
        """Executa escrita JSON (`POST`, `PUT`, `PATCH` ou `DELETE`) contra `api:acervo`."""
        base = opcoes or OpcoesRequisicao()
        req = OpcoesRequisicao(
            params=base.params,
            corpo=corpo if corpo is not None else base.corpo,
            content_type=base.content_type,
            idempotency_key=base.idempotency_key,
            if_match=base.if_match,
            accept=base.accept,
            texto_cru=base.texto_cru,
            prefixo_api=base.prefixo_api,
            passo=base.passo,
        )
        return self.requisitar(metodo, caminho, req)

    def enviar_bytes(
        self,
        caminho: str,
        dados: bytes,
        opcoes: OpcoesRequisicao | None = None,
    ) -> RespostaAPI:
        """Envia bytes crus em `PUT` (original ou espelho) contra `api:acervo`."""
        base = opcoes or OpcoesRequisicao()
        req = OpcoesRequisicao(
            params=base.params,
            corpo_bytes=dados,
            content_type=base.content_type or "application/octet-stream",
            passo=base.passo,
        )
        return self.requisitar("PUT", caminho, req)

    def _abrir_http(self, timeout_s: float) -> tuple[http.client.HTTPConnection, str]:
        partes = urllib.parse.urlsplit(self.url_base)
        porta = partes.port or (_PORTA_HTTPS if partes.scheme.lower() == "https" else _PORTA_HTTP)
        if partes.scheme.lower() == "https":
            con: http.client.HTTPConnection = http.client.HTTPSConnection(partes.hostname or "127.0.0.1", porta, timeout=timeout_s)
        else:
            con = http.client.HTTPConnection(partes.hostname or "127.0.0.1", porta, timeout=timeout_s)
        return con, partes.path.rstrip("/")

    def enviar_arquivo(self, sha256: str, caminho: str | Path, nome: str | None = None) -> bool:
        """Confere `HEAD /api/arquivos/{sha256}` e envia o original em fluxo por `PUT` só se ausente."""
        sha_limpo = urllib.parse.quote(sha256.strip().lower(), safe="")
        try:
            self.requisitar("HEAD", f"/arquivos/{sha_limpo}", OpcoesRequisicao(passo=f"checar arquivo {sha256}"))
            return False
        except ErroAPI as exc:
            if exc.status != _HTTP_NAO_ENCONTRADO and exc.codigo != "arquivo-inexistente":
                raise

        arq = Path(caminho)
        tamanho = arq.stat().st_size
        nome_envio = nome or arq.name
        qs = _montar_query({"nome": nome_envio})
        rota = f"/api/arquivos/{sha_limpo}?{qs}" if qs else f"/api/arquivos/{sha_limpo}"
        headers = montar_cabecalhos(self.env, tem_corpo=True, content_type="application/octet-stream")
        headers["Content-Length"] = str(tamanho)
        passo = f"enviar arquivo {sha256}"
        con, prefixo = self._abrir_http(max(self.prazo_s, _PRAZO_ENVIO_S))
        try:
            con.putrequest("PUT", f"{prefixo}{rota}")
            for k, v in headers.items():
                con.putheader(k, v)
            con.endheaders()
            with arq.open("rb") as fh:
                while bloco := fh.read(_BLOCO_ENVIO):
                    con.send(bloco)
            resp = con.getresponse()
            corpo_txt = resp.read().decode("utf-8", errors="replace")
            cab = {k.lower(): v for k, v in resp.getheaders()}
            if _HTTP_OK_MIN <= resp.status < _HTTP_OK_MAX:
                return True
            raise _decodificar_erro_http(int(resp.status), corpo_txt, cab, passo)
        except (http.client.HTTPException, OSError) as exc:
            raise ErroAPI(
                saida=_SAIDA_INDISPONIVEL,
                codigo="acervo-indisponivel",
                detail=f"falha ao enviar arquivo {sha256}: {exc}",
                fatos={"dependencia": "acervo", "sha256": sha256},
                passo=passo,
            ) from exc
        finally:
            con.close()

    def criar_lote(self, corpo: Mapping[str, Any], *, idempotency_key: str | None = None) -> RespostaAPI:
        """Abre um lote de entrada ou reextração em `POST /api/lotes`."""
        return self.requisitar(
            "POST",
            "/lotes",
            OpcoesRequisicao(corpo=dict(corpo), idempotency_key=idempotency_key, passo="criar lote"),
        )

    def listar_lotes(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lista lotes abertos em `GET /api/lotes`."""
        return self.requisitar("GET", "/lotes", OpcoesRequisicao(params=params, passo="listar lotes"))

    def ler_lote(self, ref: str) -> RespostaAPI:
        """Lê um lote com seus itens em `GET /api/lotes/{lote}`."""
        limpo = urllib.parse.quote(ref.strip().removeprefix("lote:"), safe="")
        return self.requisitar("GET", f"/lotes/{limpo}", OpcoesRequisicao(passo=f"ler lote {ref}"))

    def decidir_item_lote(
        self,
        ref: str,
        posicao: int,
        corpo: Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> RespostaAPI:
        """Aplica uma decisão humana num item do lote em `PATCH /api/lotes/{lote}/itens/{posicao}`."""
        limpo = urllib.parse.quote(ref.strip().removeprefix("lote:"), safe="")
        return self.requisitar(
            "PATCH",
            f"/lotes/{limpo}/itens/{posicao}",
            OpcoesRequisicao(corpo=dict(corpo), idempotency_key=idempotency_key, passo=f"decidir lote:{limpo}.{posicao}"),
        )

    def encerrar_lote(self, ref: str, *, idempotency_key: str | None = None) -> RespostaAPI:
        """Encerra o lote em `DELETE /api/lotes/{lote}` sem apagar obras criadas."""
        limpo = urllib.parse.quote(ref.strip().removeprefix("lote:"), safe="")
        return self.requisitar(
            "DELETE",
            f"/lotes/{limpo}",
            OpcoesRequisicao(idempotency_key=idempotency_key, passo=f"encerrar lote:{limpo}"),
        )

    def ensaiar(
        self,
        metodo: str,
        endereco: str,
        corpo: Mapping[str, Any] | None = None,
        *,
        if_match: str | None = None,
    ) -> RespostaAPI:
        """Envia escrita descrita para `POST /api/ensaios` sem gravar."""
        payload: dict[str, Any] = {"metodo": metodo.upper(), "endereco": endereco}
        if corpo is not None:
            payload["corpo"] = dict(corpo)
        if if_match:
            payload["cabecalhos"] = {"If-Match": f'"{if_match.strip().strip(chr(34))}"'}
        return self.requisitar("POST", "/ensaios", OpcoesRequisicao(corpo=payload, passo=f"ensaiar {metodo.upper()} {endereco}"))
