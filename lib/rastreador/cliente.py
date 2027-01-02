"""Cliente HTTP único da API v2 do rastreador (`api:rastreador-v2`).

Responsável por:
- resolver a variável única `RASTREADOR_URL` (padrão `http://127.0.0.1:8120`, acrescentando `/api`);
- enviar cabeçalhos internos de autoria, cadeira, sessão, `traceparent` e `Idempotency-Key`;
- aplicar prazo único e repetição segura em falha transitória;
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

RASTREADOR_URL_PADRAO = "http://127.0.0.1:8120"
PRAZO_PADRAO_S = 15.0
PRAZO_MINIMO_S = 1.0
_PAUSA_RETRY_S = 0.25

_DEPENDENCIA_POR_CODIGO: dict[str, str] = {
    "banco-indisponivel": "banco",
    "eventos-indisponivel": "eventos",
    "catalogo-indisponivel": "catalogo",
    "rastreador-indisponivel": "rastreador",
}


def _ascii_seguro(valor: str) -> str:
    return valor.encode("ascii", "ignore").decode("ascii").strip()


def resolver_url_base(env: Mapping[str, str] | None = None) -> str:
    """Resolve a URL base do rastreador sem o sufixo `/api`."""
    amb = os.environ if env is None else env
    bruta = (amb.get("RASTREADOR_URL") or RASTREADOR_URL_PADRAO).strip().rstrip("/")
    if bruta.endswith("/api"):
        bruta = bruta[:-4].rstrip("/")
    return bruta or RASTREADOR_URL_PADRAO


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
    idempotency_key: str | None = None,
    tem_corpo: bool = False,
) -> dict[str, str]:
    """Monta cabeçalhos HTTP internos levando sujeito, cadeira, sessão, traceparent e idempotência."""
    amb = os.environ if env is None else env
    headers: dict[str, str] = {"Accept": "application/json"}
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
    if idempotency_key:
        headers["Idempotency-Key"] = _ascii_seguro(idempotency_key)
    return headers


@dataclass(frozen=True)
class RespostaAPI:
    """Resposta bem-sucedida (2xx) do rastreador."""

    status: int
    dados: Any
    cabecalhos: dict[str, str] = field(default_factory=dict)
    alterou: bool = True
    replay_idempotente: bool = False


@dataclass
class ErroAPI(Exception):
    """Erro devolvido pela API (RFC 9457) ou falha de transporte ao falar com o rastreador."""

    saida: int
    codigo: str
    status: int = 0
    title: str = ""
    detail: str = ""
    fatos: dict[str, Any] = field(default_factory=dict)
    errors: list[dict[str, Any]] = field(default_factory=list)
    retry_after: str = ""
    passo: str = ""
    escrita: bool = False
    pedido: str | None = None
    efeito: str = "nenhum"

    def __post_init__(self) -> None:
        Exception.__init__(self, self.codigo)

    def __str__(self) -> str:
        return self.detail or self.title or self.codigo


def _saida_por_status(status: int) -> int:
    if status in (404, 409):
        return 1
    if status in (400, 422, 405):
        return 2
    if status == 503:
        return 3
    if status in (401, 403):
        return 4
    return 5


def _codigo_padrao_por_status(status: int) -> str:
    mapa = {
        400: "argumento-invalido",
        401: "sem-sujeito",
        403: "origem-estranha",
        404: "card-inexistente",
        405: "metodo-nao-permitido",
        409: "passagem-inexistente",
        422: "argumento-invalido",
        503: "rastreador-indisponivel",
    }
    return mapa.get(status, "falha-interna")


def _parse_problema(
    status: int,
    corpo_texto: str,
    headers: Mapping[str, str],
    *,
    passo: str,
    escrita: bool,
    pedido: str | None,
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
    efeito = "nenhum"
    if saida == 3:
        dependencia = (
            str(fatos.get("dependencia") or "").strip()
            or _DEPENDENCIA_POR_CODIGO.get(codigo)
            or "rastreador"
        )
        fatos.setdefault("dependencia", dependencia)
        fatos.setdefault("passo", passo)
        fatos.setdefault("causa", "503")
        if retry_after:
            fatos.setdefault("retry_after", retry_after)
    elif saida == 5:
        efeito = "desconhecido" if escrita else "nenhum"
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
        escrita=escrita,
        pedido=pedido,
        efeito=efeito,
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


class ClienteRastreador:
    """Cliente único de comunicação com a API v2 do rastreador."""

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
        self.prazo_s = _resolver_prazo(self.env, prazo_s)

    def _montar_url(self, caminho: str, params: Mapping[str, Any] | None = None) -> str:
        rel = _normalizar_caminho_api(caminho)
        url = f"{self.url_base}/api{rel}"
        qs = _codificar_query(params)
        return f"{url}?{qs}" if qs else url

    def requisitar(
        self,
        metodo: str,
        caminho: str,
        *,
        params: Mapping[str, Any] | None = None,
        corpo: Any = None,
        idempotency_key: str | None = None,
        passo: str = "",
        escrita: bool = False,
        accept: str | None = None,
        esperar_json: bool = True,
    ) -> RespostaAPI:
        """Executa uma requisição HTTP contra a API v2 com retry seguro e tratamento RFC 9457."""
        url = self._montar_url(caminho, params)
        passo_ef = passo or f"{metodo} {_normalizar_caminho_api(caminho)}"
        payload_bytes: bytes | None = None
        if corpo is not None:
            payload_bytes = json.dumps(corpo, ensure_ascii=False).encode("utf-8")

        headers = montar_cabecalhos(
            self.env,
            idempotency_key=idempotency_key,
            tem_corpo=payload_bytes is not None,
        )
        if accept:
            headers["Accept"] = accept
        pode_repetir = (not escrita) or bool(idempotency_key)
        tentativas = 2 if pode_repetir else 1

        ultima_exc: BaseException | None = None
        for tentativa in range(1, tentativas + 1):
            req = urllib.request.Request(
                url,
                data=payload_bytes,
                headers=headers,
                method=metodo.upper(),
            )
            try:
                with urllib.request.urlopen(req, timeout=self.prazo_s) as resp:
                    status = int(resp.status)
                    resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                    bruto = resp.read().decode("utf-8", "replace")
                    if not esperar_json:
                        dados: Any = bruto
                    elif status == 204 or not bruto.strip():
                        dados = None
                    else:
                        try:
                            dados = json.loads(bruto)
                        except ValueError as exc:
                            raise ErroAPI(
                                saida=5 if escrita else 3,
                                codigo="indeterminavel" if escrita else "rastreador-indisponivel",
                                status=status,
                                detail="Resposta JSON ilegível devolvida pelo rastreador.",
                                fatos={
                                    "dependencia": "rastreador",
                                    "passo": passo_ef,
                                    "causa": f"json-invalido: {exc}",
                                },
                                passo=passo_ef,
                                escrita=escrita,
                                pedido=idempotency_key,
                                efeito="desconhecido" if escrita else "nenhum",
                            ) from exc
                    replay = resp_headers.get("x-idempotent-replay", "").lower() == "true"
                    if isinstance(dados, Mapping) and "alterou" in dados:
                        alterou = bool(dados["alterou"])
                    else:
                        alterou = not replay
                    return RespostaAPI(
                        status=status,
                        dados=dados,
                        cabecalhos=resp_headers,
                        alterou=alterou,
                        replay_idempotente=replay,
                    )
            except urllib.error.HTTPError as exc:
                status = int(exc.code)
                resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
                bruto = exc.read().decode("utf-8", "replace") if exc.fp is not None else ""
                raise _parse_problema(
                    status,
                    bruto,
                    resp_headers,
                    passo=passo_ef,
                    escrita=escrita,
                    pedido=idempotency_key,
                ) from exc
            except (
                urllib.error.URLError,
                TimeoutError,
                socket.timeout,
                http.client.HTTPException,
                OSError,
            ) as exc:
                ultima_exc = exc
                if tentativa < tentativas and (not escrita or _eh_falha_antes_de_enviar(exc)):
                    time.sleep(_PAUSA_RETRY_S)
                    continue
                antes = _eh_falha_antes_de_enviar(exc)
                if (not escrita) or antes:
                    raise ErroAPI(
                        saida=3,
                        codigo="rastreador-indisponivel",
                        detail=f"Falha de transporte ao falar com o rastreador: {exc}",
                        fatos={
                            "dependencia": "rastreador",
                            "passo": passo_ef,
                            "causa": str(exc),
                        },
                        passo=passo_ef,
                        escrita=escrita,
                        pedido=idempotency_key,
                        efeito="nenhum",
                    ) from exc
                raise ErroAPI(
                    saida=5,
                    codigo="indeterminavel",
                    detail=f"Conexão interrompida após envio ao rastreador: {exc}",
                    fatos={
                        "dependencia": "rastreador",
                        "passo": passo_ef,
                        "causa": str(exc),
                    },
                    passo=passo_ef,
                    escrita=True,
                    pedido=idempotency_key,
                    efeito="desconhecido",
                ) from exc

        raise ErroAPI(
            saida=3,
            codigo="rastreador-indisponivel",
            detail=f"Falha ao falar com o rastreador: {ultima_exc}",
            fatos={"dependencia": "rastreador", "passo": passo_ef, "causa": str(ultima_exc)},
            passo=passo_ef,
            escrita=escrita,
            pedido=idempotency_key,
            efeito="nenhum",
        )

    # --- Operações do contrato v2 ------------------------------------------

    def obter_fluxos(self) -> RespostaAPI:
        return self.requisitar("GET", "/fluxos", passo="listar fluxos")

    def obter_fluxo(self, slug: str) -> RespostaAPI:
        return self.requisitar(
            "GET", f"/fluxos/{urllib.parse.quote(slug, safe='')}", passo=f"ler fluxo:{slug}"
        )

    def resolver_chave(self, chave: str) -> RespostaAPI:
        return self.requisitar(
            "GET", f"/chaves/{urllib.parse.quote(chave, safe='')}", passo=f"resolver chave {chave}"
        )

    def listar_itens(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        return self.requisitar("GET", "/itens", params=params, passo="listar cards")

    def criar_item(self, corpo: Mapping[str, Any], *, pedido: str) -> RespostaAPI:
        return self.requisitar(
            "POST",
            "/itens",
            corpo=corpo,
            idempotency_key=pedido,
            passo="criar item",
            escrita=True,
        )

    def obter_item(self, ref: str, *, campos: str | None = None) -> RespostaAPI:
        params = {"campos": campos} if campos else None
        return self.requisitar(
            "GET",
            f"/itens/{urllib.parse.quote(ref, safe='')}",
            params=params,
            passo=f"ler item {ref}",
        )

    def patch_item(
        self,
        ref: str,
        corpo: Mapping[str, Any],
        *,
        pedido: str | None = None,
        passo: str = "",
    ) -> RespostaAPI:
        return self.requisitar(
            "PATCH",
            f"/itens/{urllib.parse.quote(ref, safe='')}",
            corpo=corpo,
            idempotency_key=pedido,
            passo=passo or f"alterar item {ref}",
            escrita=True,
        )

    def obter_secao(self, ref: str, campo: str) -> RespostaAPI:
        return self.requisitar(
            "GET",
            f"/itens/{urllib.parse.quote(ref, safe='')}/secoes/{urllib.parse.quote(campo, safe='')}",
            passo=f"ler {ref}.{campo}",
        )

    def gravar_secao(self, ref: str, campo: str, texto: str) -> RespostaAPI:
        return self.requisitar(
            "PUT",
            f"/itens/{urllib.parse.quote(ref, safe='')}/secoes/{urllib.parse.quote(campo, safe='')}",
            corpo={"texto": texto},
            passo=f"gravar {ref}.{campo}",
            escrita=True,
        )

    def trocar_trecho_secao(
        self, ref: str, campo: str, antes: str, depois: str, *, pedido: str
    ) -> RespostaAPI:
        return self.requisitar(
            "PATCH",
            f"/itens/{urllib.parse.quote(ref, safe='')}/secoes/{urllib.parse.quote(campo, safe='')}",
            corpo={"antes": antes, "depois": depois},
            idempotency_key=pedido,
            passo=f"trocar trecho em {ref}.{campo}",
            escrita=True,
        )

    def listar_transicoes(self, ref: str, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        return self.requisitar(
            "GET",
            f"/itens/{urllib.parse.quote(ref, safe='')}/transicoes",
            params=params,
            passo=f"listar transicoes de {ref}",
        )

    def pedir_ideia(self, ref: str, corpo: Mapping[str, Any], *, pedido: str) -> RespostaAPI:
        return self.requisitar(
            "POST",
            f"/itens/{urllib.parse.quote(ref, safe='')}/pedir",
            corpo=corpo,
            idempotency_key=pedido,
            passo=f"pedir ideia {ref}",
            escrita=True,
        )

    def ordenar(self, ref: str, corpo: Mapping[str, Any]) -> RespostaAPI:
        return self.requisitar(
            "POST",
            f"/itens/{urllib.parse.quote(ref, safe='')}/posto",
            corpo=corpo,
            passo=f"ordenar {ref}",
            escrita=True,
        )

    def bloquear(self, ref: str, bloqueado: str) -> RespostaAPI:
        return self.requisitar(
            "POST",
            f"/itens/{urllib.parse.quote(ref, safe='')}/bloqueia",
            corpo={"bloqueado": bloqueado},
            passo=f"bloquear {ref} -> {bloqueado}",
            escrita=True,
        )

    def desbloquear(self, ref: str, outro: str) -> RespostaAPI:
        return self.requisitar(
            "DELETE",
            f"/itens/{urllib.parse.quote(ref, safe='')}/bloqueia/{urllib.parse.quote(outro, safe='')}",
            passo=f"desbloquear {ref} -> {outro}",
            escrita=True,
        )

    def vincular_ideia(self, ref: str, ideia: str) -> RespostaAPI:
        return self.requisitar(
            "POST",
            f"/itens/{urllib.parse.quote(ref, safe='')}/ideias",
            corpo={"ideia": ideia},
            passo=f"vincular ideia {ideia} a {ref}",
            escrita=True,
        )

    def desvincular_ideia(self, ref: str, ideia: str) -> RespostaAPI:
        return self.requisitar(
            "DELETE",
            f"/itens/{urllib.parse.quote(ref, safe='')}/ideias/{urllib.parse.quote(ideia, safe='')}",
            passo=f"desvincular ideia {ideia} de {ref}",
            escrita=True,
        )

    def listar_comentarios(self, ref: str, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        return self.requisitar(
            "GET",
            f"/itens/{urllib.parse.quote(ref, safe='')}/comentarios",
            params=params,
            passo=f"listar comentarios de {ref}",
        )

    def criar_comentario(self, ref: str, texto: str, *, pedido: str) -> RespostaAPI:
        return self.requisitar(
            "POST",
            f"/itens/{urllib.parse.quote(ref, safe='')}/comentarios",
            corpo={"texto": texto},
            idempotency_key=pedido,
            passo=f"comentar {ref}",
            escrita=True,
        )

    def obter_comentario(self, cid: str) -> RespostaAPI:
        return self.requisitar(
            "GET",
            f"/comentarios/{urllib.parse.quote(cid, safe='')}",
            passo=f"ler comentario:{cid}",
        )

    def listar_tarefas_card(self, ref: str, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        return self.requisitar(
            "GET",
            f"/itens/{urllib.parse.quote(ref, safe='')}/tarefas",
            params=params,
            passo=f"listar tarefas de {ref}",
        )

    def listar_insumos_card(self, ref: str, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        return self.requisitar(
            "GET",
            f"/itens/{urllib.parse.quote(ref, safe='')}/insumos",
            params=params,
            passo=f"listar insumos de {ref}",
        )

    def listar_insumos(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        return self.requisitar("GET", "/insumos", params=params, passo="listar insumos")

    def criar_insumo(self, ref: str, corpo: Mapping[str, Any], *, pedido: str) -> RespostaAPI:
        return self.requisitar(
            "POST",
            f"/itens/{urllib.parse.quote(ref, safe='')}/insumos",
            corpo=corpo,
            idempotency_key=pedido,
            passo=f"criar insumo em {ref}",
            escrita=True,
        )

    def obter_por_caminho(self, caminho: str, *, passo: str = "") -> RespostaAPI:
        return self.requisitar("GET", caminho, passo=passo or f"ler {caminho}")

    def patch_por_caminho(
        self,
        caminho: str,
        corpo: Mapping[str, Any],
        *,
        pedido: str | None = None,
        passo: str = "",
    ) -> RespostaAPI:
        return self.requisitar(
            "PATCH",
            caminho,
            corpo=corpo,
            idempotency_key=pedido,
            passo=passo or f"alterar {caminho}",
            escrita=True,
        )

    def apagar_por_caminho(self, caminho: str, *, passo: str = "") -> RespostaAPI:
        return self.requisitar("DELETE", caminho, passo=passo or f"apagar {caminho}", escrita=True)

    def postar_por_caminho(
        self,
        caminho: str,
        corpo: Mapping[str, Any],
        *,
        pedido: str | None = None,
        passo: str = "",
    ) -> RespostaAPI:
        return self.requisitar(
            "POST",
            caminho,
            corpo=corpo,
            idempotency_key=pedido,
            passo=passo or f"executar {caminho}",
            escrita=True,
        )

    def obter_quadro(self, tipo: str = "todos", params: Mapping[str, Any] | None = None) -> RespostaAPI:
        return self.requisitar(
            "GET",
            f"/quadro/{urllib.parse.quote(tipo, safe='')}",
            params=params,
            passo=f"listar quadro {tipo}",
        )

    def obter_espera_dono(self, params: Mapping[str, Any] | None = None) -> RespostaAPI:
        return self.requisitar("GET", "/espera-dono", params=params, passo="listar espera-dono")

    def despachar_lote(self, corpo: Mapping[str, Any], *, pedido: str) -> RespostaAPI:
        return self.requisitar(
            "POST",
            "/balde/despacho",
            corpo=corpo,
            idempotency_key=pedido,
            passo="criar lote",
            escrita=True,
        )

    def obter_registro(self) -> RespostaAPI:
        return self.requisitar("GET", "/registro", passo="ler registro")

    def obter_compromisso(self) -> RespostaAPI:
        return self.requisitar("GET", "/compromisso", passo="ler compromisso")

    def obter_carimbo(self) -> RespostaAPI:
        return self.requisitar("GET", "/carimbo", passo="ler carimbo")

    def obter_figura(self, iid: str, *, tema: str | None = None) -> RespostaAPI:
        params = {"tema": tema} if tema else None
        resp = self.requisitar(
            "GET",
            f"/figuras/0/{urllib.parse.quote(iid, safe='')}",
            params=params,
            accept="text/html, image/svg+xml, application/problem+json;q=0.9",
            esperar_json=False,
            passo=f"ler figura:{iid}",
        )
        tipo = (resp.cabecalhos.get("content-type") or "text/html; charset=utf-8").strip()
        csp = (resp.cabecalhos.get("content-security-policy") or "").strip()
        dado = {
            "conteudo": resp.dados if isinstance(resp.dados, str) else "",
            "tipo": tipo,
            "csp": csp,
        }
        return RespostaAPI(
            status=resp.status,
            dados=dado,
            cabecalhos=resp.cabecalhos,
            alterou=False,
            replay_idempotente=resp.replay_idempotente,
        )
