# componente: componente:verbo-acervo
"""Cliente HTTP único da API do acervo (`api:acervo`).

Responsável por:
- resolver a variável única `ACERVO_URL` (padrão `http://127.0.0.1:8105`);
- enviar cabeçalhos internos de autoria, cadeira, sessão, `traceparent` e `If-Match`;
- aplicar prazo único e repetição segura em falha transitória de leitura;
- decodificar recusas `application/problem+json` (RFC 9457) e mapear status HTTP para saídas 0..5.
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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

ACERVO_URL_PADRAO = "http://127.0.0.1:8105"
PRAZO_PADRAO_S = 15.0
PRAZO_MINIMO_S = 1.0
_PAUSA_RETRY_S = 0.25
_ESQUEMAS_ACEITOS = frozenset({"http", "https"})

_DEPENDENCIA_POR_CODIGO: dict[str, str] = {
    "banco-indisponivel": "banco",
    "guarda-indisponivel": "guarda",
    "acervo-indisponivel": "acervo",
}


def _ascii_seguro(valor: str) -> str:
    return valor.encode("ascii", "ignore").decode("ascii").strip()


def resolver_url_base(env: Mapping[str, str] | None = None) -> str:
    """Resolve a URL base da API do acervo sem o sufixo `/api`.

    Garante esquema HTTP ou HTTPS; valores sem esquema válido recaem no padrão local.
    """
    amb = os.environ if env is None else env
    bruta = (amb.get("ACERVO_URL") or ACERVO_URL_PADRAO).strip().rstrip("/")
    if bruta.endswith("/api"):
        bruta = bruta[:-4].rstrip("/")
    if not bruta:
        return ACERVO_URL_PADRAO
    partes = urllib.parse.urlsplit(bruta)
    if partes.scheme.lower() not in _ESQUEMAS_ACEITOS or not partes.netloc:
        raise ErroAPI(
            saida=3,
            codigo="acervo-indisponivel",
            detail=f"ACERVO_URL inválida: «{bruta}»",
            fatos={"dependencia": "acervo", "url": bruta, "causa": "url-invalida"},
            passo="resolver ACERVO_URL",
        )
    return bruta


def _normalizar_caminho_api(caminho: str) -> str:
    limpo = "/" + (caminho or "").strip().lstrip("/")
    if limpo == "/api":
        return "/"
    if limpo.startswith("/api/"):
        return limpo[4:]
    return limpo


def _resolver_prazo(env: Mapping[str, str] | None, prazo_s: float | None) -> float:
    if prazo_s is not None and prazo_s > 0:
        return max(PRAZO_MINIMO_S, float(prazo_s))
    amb = os.environ if env is None else env
    bruto = (amb.get("PF_PRAZO_S") or "").strip()
    if bruto:
        try:
            val = float(bruto)
            if val > 0:
                return max(PRAZO_MINIMO_S, min(val - 0.5, PRAZO_PADRAO_S) if val > 2.0 else val)
        except ValueError:
            pass
    return PRAZO_PADRAO_S


def montar_cabecalhos(
    env: Mapping[str, str] | None = None,
    *,
    if_match: str | None = None,
    accept: str = "application/json",
    tem_corpo: bool = False,
) -> dict[str, str]:
    """Monta cabeçalhos HTTP internos levando sujeito, cadeira, sessão, traceparent e If-Match."""
    amb = os.environ if env is None else env
    headers: dict[str, str] = {"Accept": accept}
    if tem_corpo:
        headers["Content-Type"] = "application/json; charset=utf-8"

    quem = (amb.get("PF_SUJEITO") or "").strip()
    cadeira = (amb.get("PF_CADEIRA") or "").strip()
    agente = (amb.get("PF_AGENTE") or "").strip()
    em_nome_de = (amb.get("PF_EM_NOME_DE") or cadeira).strip()
    sessao = (amb.get("PF_SESSAO") or "").strip()
    traceparent = (amb.get("TRACEPARENT") or amb.get("PF_TRACEPARENT") or "").strip()

    autor = quem
    if agente:
        sufixo = f"{agente}, por {em_nome_de}" if em_nome_de else agente
        autor = f"{quem} [{sufixo}]" if quem else sufixo

    autor_ascii = _ascii_seguro(autor)
    cadeira_ascii = _ascii_seguro(cadeira)
    sessao_ascii = _ascii_seguro(sessao)

    if autor_ascii:
        headers["x-auth-request-preferred-username"] = autor_ascii
    if cadeira_ascii:
        headers["x-pf-cadeira"] = cadeira_ascii
    if sessao_ascii:
        headers["x-pf-sessao"] = sessao_ascii
    if traceparent:
        headers["traceparent"] = _ascii_seguro(traceparent)
    if if_match:
        limpo = _ascii_seguro(if_match).strip('"')
        if limpo:
            headers["If-Match"] = f'"{limpo}"'
    return headers


@dataclass(frozen=True)
class RespostaAPI:
    """Resposta bem-sucedida (2xx) da API do acervo."""

    status: int
    dados: Any
    cabecalhos: dict[str, str] = field(default_factory=dict)
    texto_bruto: str | None = None

    @property
    def etag(self) -> str:
        """Valor do cabeçalho `ETag` sem aspas, ou string vazia se ausente."""
        bruto = self.cabecalhos.get("etag") or ""
        return bruto.strip().removeprefix("W/").strip().strip('"')


@dataclass
class ErroAPI(Exception):
    """Erro devolvido pela API (RFC 9457) ou falha de transporte ao falar com o acervo."""

    saida: int
    codigo: str
    status: int = 0
    title: str = ""
    detail: str = ""
    fatos: dict[str, Any] = field(default_factory=dict)
    errors: list[dict[str, Any]] = field(default_factory=list)
    retry_after: str = ""
    passo: str = ""
    efeito: str = "nenhum"

    def __post_init__(self) -> None:
        Exception.__init__(self, self.codigo)

    def __str__(self) -> str:
        return self.detail or self.title or self.codigo


def _saida_por_status(status: int) -> int:
    if 200 <= status < 300:
        return 0
    if status in (404, 409, 412):
        return 1
    if status in (400, 405, 422):
        return 2
    if status in (401, 403):
        return 4
    if status == 503:
        return 3
    return 5


def _codigo_padrao_por_status(status: int) -> str:
    mapa = {
        400: "argumento-invalido",
        401: "sem-sujeito",
        403: "origem-estranha",
        404: "endereco-inexistente",
        405: "metodo-nao-permitido",
        409: "obra-sem-texto",
        412: "impressao-substituida",
        422: "argumento-invalido",
        503: "acervo-indisponivel",
    }
    return mapa.get(status, "falha-interna")


def _parse_problema(
    status: int,
    corpo_texto: str,
    headers: Mapping[str, str],
    *,
    passo: str,
) -> ErroAPI:
    try:
        doc = json.loads(corpo_texto) if corpo_texto.strip() else {}
    except ValueError:
        doc = {}
    if not isinstance(doc, dict):
        doc = {}

    codigo = str(doc.get("codigo") or "").strip() or _codigo_padrao_por_status(status)
    title = str(doc.get("title") or "").strip()
    detail = str(doc.get("detail") or doc.get("erro") or "").strip()
    fatos_raw = doc.get("fatos")
    fatos: dict[str, Any] = dict(fatos_raw) if isinstance(fatos_raw, Mapping) else {}
    errors_raw = doc.get("errors")
    errors: list[dict[str, Any]] = (
        [dict(e) for e in errors_raw if isinstance(e, Mapping)]
        if isinstance(errors_raw, list)
        else []
    )
    retry_after = ""
    for k, v in headers.items():
        if k.lower() == "retry-after" and str(v).strip():
            retry_after = str(v).strip()
            break

    saida = _saida_por_status(status)
    if saida == 3:
        dependencia = (
            str(fatos.get("dependencia") or "").strip()
            or _DEPENDENCIA_POR_CODIGO.get(codigo)
            or "acervo"
        )
        fatos.setdefault("dependencia", dependencia)
        fatos.setdefault("passo", passo)
        fatos.setdefault("causa", "503")
        if retry_after:
            fatos.setdefault("retry_after", retry_after)
    elif saida == 5:
        fatos.setdefault("passo", passo)
        if status:
            fatos.setdefault("status_http", status)

    return ErroAPI(
        saida=saida,
        codigo=codigo,
        status=status,
        title=title,
        detail=detail,
        fatos=fatos,
        errors=errors,
        retry_after=retry_after,
        passo=passo,
        efeito="nenhum",
    )


def _eh_falha_antes_de_enviar(exc: BaseException) -> bool:
    if isinstance(exc, urllib.error.URLError):
        motivo = exc.reason
        if isinstance(motivo, (ConnectionRefusedError, socket.gaierror, FileNotFoundError)):
            return True
        if isinstance(motivo, OSError) and getattr(motivo, "errno", None) in (111, -2, -3, 101):
            return True
    if isinstance(exc, (ConnectionRefusedError, socket.gaierror)):
        return True
    return False


def _codificar_query(params: Mapping[str, Any] | None) -> str:
    if not params:
        return ""
    pares: list[tuple[str, str]] = []
    for chave, valor in params.items():
        if valor is None:
            continue
        if isinstance(valor, bool):
            pares.append((chave, "true" if valor else "false"))
        elif isinstance(valor, Sequence) and not isinstance(valor, (str, bytes)):
            for item in valor:
                if item is not None and str(item) != "":
                    pares.append((chave, str(item)))
        else:
            texto = str(valor)
            if texto != "":
                pares.append((chave, texto))
    return urllib.parse.urlencode(pares)


class ClienteAcervo:
    """Cliente único de comunicação com a API do acervo (`api:acervo`)."""

    def __init__(
        self,
        *,
        url_base: str | None = None,
        env: Mapping[str, str] | None = None,
        prazo_s: float | None = None,
    ) -> None:
        self.env = dict(os.environ if env is None else env)
        self.url_base = (url_base or resolver_url_base(self.env)).rstrip("/")
        if self.url_base.endswith("/api"):
            self.url_base = self.url_base[:-4].rstrip("/")
        partes = urllib.parse.urlsplit(self.url_base)
        if partes.scheme.lower() not in _ESQUEMAS_ACEITOS or not partes.netloc:
            raise ErroAPI(
                saida=3,
                codigo="acervo-indisponivel",
                detail=f"URL do acervo inválida: «{self.url_base}»",
                fatos={"dependencia": "acervo", "url": self.url_base, "causa": "url-invalida"},
                passo="inicializar cliente",
            )
        self.prazo_s = _resolver_prazo(self.env, prazo_s)

    def _montar_url(
        self,
        caminho: str,
        params: Mapping[str, Any] | None = None,
        *,
        prefixo_api: bool = True,
    ) -> str:
        if prefixo_api:
            rel = _normalizar_caminho_api(caminho)
            url = f"{self.url_base}/api{rel}"
        else:
            rel = "/" + caminho.strip().lstrip("/")
            url = f"{self.url_base}{rel}"
        qs = _codificar_query(params)
        return f"{url}?{qs}" if qs else url

    def url_conteudo_arquivo(self, sha256: str) -> str:
        """Retorna o endereço HTTP completo de download em fluxo do original."""
        return self._montar_url(f"/arquivos/{urllib.parse.quote(sha256, safe='')}/conteudo")

    def requisitar(
        self,
        metodo: str,
        caminho: str,
        *,
        params: Mapping[str, Any] | None = None,
        if_match: str | None = None,
        accept: str = "application/json",
        texto_cru: bool = False,
        prefixo_api: bool = True,
        passo: str = "",
    ) -> RespostaAPI:
        """Executa uma requisição HTTP contra `api:acervo` com retry seguro em leitura."""
        metodo_up = metodo.upper()
        url = self._montar_url(caminho, params, prefixo_api=prefixo_api)
        passo_efetivo = passo or f"{metodo_up} {caminho}"
        headers = montar_cabecalhos(self.env, if_match=if_match, accept=accept, tem_corpo=False)
        tentativas = 2 if metodo_up in ("GET", "HEAD") else 1

        for tentativa in range(tentativas):
            req = urllib.request.Request(url, headers=headers, method=metodo_up)
            try:
                with urllib.request.urlopen(req, timeout=self.prazo_s) as resp:  # noqa: S310
                    status = int(resp.status)
                    bruto = resp.read().decode("utf-8", errors="replace")
                    cab = {k.lower(): v for k, v in resp.headers.items()}
                    if texto_cru:
                        return RespostaAPI(
                            status=status,
                            dados=bruto,
                            cabecalhos=cab,
                            texto_bruto=bruto,
                        )
                    dados: Any = json.loads(bruto) if bruto.strip() else {}
                    return RespostaAPI(status=status, dados=dados, cabecalhos=cab)
            except urllib.error.HTTPError as exc:
                status = int(exc.code)
                corpo_err = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
                cab_err = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
                if status in (502, 503, 504) and tentativa + 1 < tentativas:
                    time.sleep(_PAUSA_RETRY_S)
                    continue
                raise _parse_problema(status, corpo_err, cab_err, passo=passo_efetivo) from exc
            except (urllib.error.URLError, TimeoutError, socket.timeout, http.client.HTTPException, OSError) as exc:
                if tentativa + 1 < tentativas:
                    time.sleep(_PAUSA_RETRY_S)
                    continue
                antes = _eh_falha_antes_de_enviar(exc)
                if antes or isinstance(exc, (TimeoutError, socket.timeout)):
                    causa = "conexao-recusada" if antes else "timeout"
                    raise ErroAPI(
                        saida=3,
                        codigo="acervo-indisponivel",
                        detail=f"Serviço do acervo indisponível em {self.url_base}: {exc}",
                        fatos={
                            "dependencia": "acervo",
                            "url": self.url_base,
                            "passo": passo_efetivo,
                            "causa": causa,
                        },
                        passo=passo_efetivo,
                    ) from exc
                raise ErroAPI(
                    saida=5,
                    codigo="falha-transporte",
                    detail=f"Falha ao comunicar com a API do acervo: {exc}",
                    fatos={"passo": passo_efetivo, "url": self.url_base, "causa": str(exc)},
                    passo=passo_efetivo,
                ) from exc

        raise ErroAPI(saida=3, codigo="acervo-indisponivel", passo=passo_efetivo)

    def saude(self) -> RespostaAPI:
        """Lê `GET /health` do serviço do acervo."""
        return self.requisitar("GET", "/health", prefixo_api=False, passo="ler saúde do acervo")

    def listar_obras(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lista obras do catálogo com filtros combinados."""
        return self.requisitar("GET", "/obras", params=params, passo="listar obras")

    def ler_obra(self, ref: str, *, campos: str | None = None) -> RespostaAPI:
        """Lê a ficha completa de uma obra pelo código ou prefixo."""
        params = {"campos": campos} if campos else None
        return self.requisitar(
            "GET",
            f"/obras/{urllib.parse.quote(ref, safe='')}",
            params=params,
            passo=f"ler obra {ref}",
        )

    def listar_agentes(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lista agentes cadastrados no catálogo."""
        return self.requisitar("GET", "/agentes", params=params, passo="listar agentes")

    def ler_agente(self, codigo: str) -> RespostaAPI:
        """Lê um agente pela chave com variantes e obras."""
        return self.requisitar(
            "GET",
            f"/agentes/{urllib.parse.quote(codigo, safe='')}",
            passo=f"ler agente {codigo}",
        )

    def listar_tags(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lista tags livres do catálogo."""
        return self.requisitar("GET", "/tags", params=params, passo="listar tags")

    def listar_lista_acervo(self, nome: str) -> RespostaAPI:
        """Lê os valores de uma lista controlada do acervo."""
        return self.requisitar(
            "GET",
            f"/listas/{urllib.parse.quote(nome, safe='')}",
            passo=f"ler lista {nome}",
        )

    def listar_arquivos(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lista arquivos originais sob guarda."""
        return self.requisitar("GET", "/arquivos", params=params, passo="listar arquivos")

    def ler_arquivo(self, sha256: str) -> RespostaAPI:
        """Lê a ficha técnica de um arquivo pela assinatura SHA-256."""
        return self.requisitar(
            "GET",
            f"/arquivos/{urllib.parse.quote(sha256, safe='')}",
            passo=f"ler arquivo {sha256}",
        )

    def ler_impressao(self, ref: str) -> RespostaAPI:
        """Lê a ficha da impressão em serviço de uma obra."""
        return self.requisitar(
            "GET",
            f"/obras/{urllib.parse.quote(ref, safe='')}/impressao",
            passo=f"ler impressão de {ref}",
        )

    def ler_texto_obra(
        self,
        ref: str,
        *,
        faixa: str | None = None,
        if_match: str | None = None,
    ) -> RespostaAPI:
        """Lê o texto fiel da obra em UTF-8."""
        params = {"faixa": faixa} if faixa else None
        return self.requisitar(
            "GET",
            f"/obras/{urllib.parse.quote(ref, safe='')}/texto",
            params=params,
            if_match=if_match,
            accept="text/markdown, text/plain;q=0.9, application/problem+json;q=0.8",
            texto_cru=True,
            passo=f"ler texto de {ref}",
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
            params=params,
            if_match=if_match,
            passo=f"listar seções de {ref}",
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
        params: dict[str, Any] = {}
        if recorte:
            params["recorte"] = recorte
        if faixa:
            params["faixa"] = faixa
        return self.requisitar(
            "GET",
            f"/obras/{urllib.parse.quote(ref, safe='')}/secoes/{urllib.parse.quote(ancora, safe='/')}",
            params=params or None,
            if_match=if_match,
            passo=f"ler seção {ref}#{ancora}",
        )

    def listar_conceitos(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lista conceitos do tesauro."""
        return self.requisitar("GET", "/tesauro/conceitos", params=params, passo="listar conceitos")

    def ler_conceito(self, codigo: str, *, campos: str | None = None) -> RespostaAPI:
        """Lê um conceito completo do tesauro."""
        params = {"campos": campos} if campos else None
        return self.requisitar(
            "GET",
            f"/tesauro/conceitos/{urllib.parse.quote(codigo, safe='')}",
            params=params,
            passo=f"ler conceito {codigo}",
        )

    def listar_candidatos(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lista candidatos do tesauro."""
        return self.requisitar("GET", "/tesauro/candidatos", params=params, passo="listar candidatos")

    def listar_lista_tesauro(self, nome: str) -> RespostaAPI:
        """Lê os valores de uma lista controlada do tesauro."""
        return self.requisitar(
            "GET",
            f"/tesauro/listas/{urllib.parse.quote(nome, safe='')}",
            passo=f"ler lista do tesauro {nome}",
        )

    def listar_conferencias(self) -> RespostaAPI:
        """Lista o resumo das conferências do tesauro."""
        return self.requisitar("GET", "/tesauro/conferencias", passo="listar conferências do tesauro")

    def ler_conferencia(
        self,
        chave: str,
        params: Mapping[str, Any] | None = None,
    ) -> RespostaAPI:
        """Lê as linhas acusadas por uma conferência do tesauro."""
        return self.requisitar(
            "GET",
            f"/tesauro/conferencias/{urllib.parse.quote(chave, safe='')}",
            params=params,
            passo=f"ler conferência {chave}",
        )

    def listar_mudancas_acervo(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lista mudanças do registro do acervo posteriores a `desde`."""
        return self.requisitar("GET", "/mudancas", params=params, passo="listar mudanças do acervo")

    def listar_mudancas_tesauro(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        """Lista mudanças do registro do tesauro posteriores a `desde`."""
        return self.requisitar(
            "GET",
            "/tesauro/mudancas",
            params=params,
            passo="listar mudanças do tesauro",
        )
