"""Guarda única de saída de rede da coleta (2026.4473.p9, r4, r9, r12).

Resolve DNS uma única vez, desembrulha IPv4 embutido em IPv6, aceita apenas
endereços globais (`ip.is_global`) fora das faixas locais do host e do namespace
`pf-coleta` (10.250.0.0/30, 100.64.0.0/10, loopback), libera apenas exceções
internas exatas (host:porta) para metabusca e MediaWiki, bloqueia credenciais
fora de `gov.br`, fixa o IP julgado na abertura do socket preservando SNI e
Host, e expõe o proxy HTTP/CONNECT local vinculado ao trabalho para o Chromium.

Fail-closed: falha de DNS ou dúvida de endereço recusa antes de abrir socket.
Nenhum bypass por variável de ambiente: duplos de teste entram apenas por
parâmetro (`resolvedor`).
"""

from __future__ import annotations

import base64
import contextlib
import hmac
import ipaddress
import os
import secrets
import select
import socket
import socketserver
import threading
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

from .prazo import CONEXAO_S

ESQUEMAS_OK = frozenset({"http", "https"})
SUFIXOS_NEGADOS = (".internal", ".local", ".localdomain")
NOMES_NEGADOS = frozenset({"localhost"})
PORTA_PADRAO = {"http": 80, "https": 443}
_PORTA_MIN = 1
_PORTA_MAX = 65535
_REDE_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_REDE_VETH_COLETA = ipaddress.ip_network("10.250.0.0/30")
_ENDERECOS_LOCAIS_COLETA = frozenset(
    {
        ipaddress.ip_address("10.250.0.1"),
        ipaddress.ip_address("10.250.0.2"),
    }
)
_CABECALHOS_CREDENCIAL = frozenset(
    {
        "authorization",
        "x-api-key",
        "api-key",
        "apikey",
        "x-auth-token",
        "chave-api-dados",
        "x-token",
    }
)
_CODIGOS_REDIRECT = frozenset({301, 302, 303, 307, 308})
_MAX_CABECALHO_PROXY = 65_536
_BUF_PROXY = 16_384
_TIMEOUT_PROXY_S = 15.0
_TIMEOUT_TUNEL_IDLE_S = 30.0
_MAX_REDIRECIONAMENTOS_PADRAO = 10

Resolvedor = Callable[[str], list[str]]
RegistradorConexao = Callable[[dict[str, Any]], None]
ExcecaoInterna = tuple[str, int]


class UrlRecusada(Exception):
    """URL ou destino barrado pela guarda. `causa` é legível; nunca abre socket."""

    def __init__(self, causa: str) -> None:
        super().__init__(causa)
        self.causa = causa


@dataclass(frozen=True)
class DestinoJulgado:
    """Resultado do julgamento único de um destino antes da abertura do socket."""

    url: str
    esquema: str
    host: str
    porta: int
    ip: str
    ips: tuple[str, ...]
    excecao_interna: bool = False


def _normalizar_host(host: str) -> str:
    limpo = (host or "").strip().lower().rstrip(".")
    if limpo.startswith("[") and limpo.endswith("]"):
        limpo = limpo[1:-1]
    return limpo


def _eh_govbr(host: str) -> bool:
    h = _normalizar_host(host)
    return h == "gov.br" or h.endswith(".gov.br")


def _parsear_endereco_exato(url: str) -> ExcecaoInterna | None:
    bruto = (url or "").strip()
    if not bruto:
        return None
    partes = urlsplit(bruto)
    esquema = (partes.scheme or "").lower()
    if esquema not in ESQUEMAS_OK:
        return None
    host = _normalizar_host(partes.hostname or "")
    if not host:
        return None
    porta = partes.port or PORTA_PADRAO[esquema]
    return (host, int(porta))


def excecoes_metabusca(searxng_url: str | None = None) -> frozenset[ExcecaoInterna]:
    """Endereço exato (host, porta) autorizado para a metabusca SearXNG local."""
    alvo = searxng_url if searxng_url is not None else os.environ.get("PF_SEARXNG_URL", "http://127.0.0.1:8888")
    par = _parsear_endereco_exato(alvo)
    return frozenset({par}) if par is not None else frozenset()


def excecoes_mediawiki(mediawiki_url: str | None = None) -> frozenset[ExcecaoInterna]:
    """Endereço exato (host, porta) autorizado para a MediaWiki configurada, se houver."""
    alvo = mediawiki_url if mediawiki_url is not None else os.environ.get("PF_MEDIAWIKI_URL", "")
    par = _parsear_endereco_exato(alvo)
    return frozenset({par}) if par is not None else frozenset()


def excecoes_internas_padrao(
    *,
    searxng_url: str | None = None,
    mediawiki_url: str | None = None,
) -> frozenset[ExcecaoInterna]:
    """Lista fechada de exceções internas exatas (metabusca e MediaWiki)."""
    return excecoes_metabusca(searxng_url) | excecoes_mediawiki(mediawiki_url)


def _normalizar_excecoes(excecoes: Collection[ExcecaoInterna] | None) -> frozenset[ExcecaoInterna]:
    if not excecoes:
        return frozenset()
    out: set[ExcecaoInterna] = set()
    for item in excecoes:
        host, porta = item
        h = _normalizar_host(str(host))
        if h and isinstance(porta, int) and _PORTA_MIN <= porta <= _PORTA_MAX:
            out.add((h, porta))
    return frozenset(out)


def _desembrulhar_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _ip_e_perigoso(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True para qualquer endereço fora de IP global ou em faixa local/CGNAT/coleta."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _ip_e_perigoso(ip.ipv4_mapped)
        if ip.sixtofour is not None and _ip_e_perigoso(ip.sixtofour):
            return True
        if ip.teredo is not None:
            return True
    if isinstance(ip, ipaddress.IPv4Address):
        if ip in _REDE_CGNAT or ip in _REDE_VETH_COLETA or ip in _ENDERECOS_LOCAIS_COLETA:
            return True
    return (
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def _iter_cabecalhos(
    cabecalhos: Mapping[str, str] | Sequence[tuple[str, str]] | None,
) -> Iterator[tuple[str, str]]:
    if not cabecalhos:
        return
    if isinstance(cabecalhos, Mapping):
        for k, v in cabecalhos.items():
            yield str(k), str(v)
        return
    for k, v in cabecalhos:
        yield str(k), str(v)


def _tem_credencial(
    url: str,
    cabecalhos: Mapping[str, str] | Sequence[tuple[str, str]] | None,
    credencial: bool,
) -> bool:
    if credencial:
        return True
    if url:
        partes = urlsplit(url)
        if partes.username or partes.password:
            return True
    for nome, valor in _iter_cabecalhos(cabecalhos):
        if nome.strip().lower() in _CABECALHOS_CREDENCIAL and valor.strip():
            return True
    return False


def _resolve_dns(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return sorted({info[4][0] for info in infos})


def _escolher_ip(ips: list[str]) -> str:
    """Prefere IPv4 global (pf-coleta roteia apenas IPv4) mantendo ordem determinística."""
    for bruto in ips:
        if isinstance(ipaddress.ip_address(bruto), ipaddress.IPv4Address):
            return bruto
    return ips[0]


def _emitir_registro(
    registrar_conexao: RegistradorConexao | None,
    *,
    decisao: str,
    host: str,
    porta: int | None,
    ip: str | None,
    esquema: str,
    url: str,
    origem: str,
    trabalho: str | None,
    causa: str | None = None,
    excecao_interna: bool = False,
) -> None:
    if registrar_conexao is None:
        return
    evento: dict[str, Any] = {
        "ato": "conexao",
        "decisao": decisao,
        "origem": origem,
        "esquema": esquema,
        "host": host,
        "porta": porta,
        "ip": ip,
        "url": url or (f"{esquema}://{host}:{porta}" if host and porta else ""),
    }
    if trabalho:
        evento["trabalho"] = trabalho
    if causa:
        evento["causa"] = causa
    if excecao_interna:
        evento["excecao_interna"] = True
    registrar_conexao(evento)


def _recusar(
    causa: str,
    *,
    registrar_conexao: RegistradorConexao | None,
    host: str,
    porta: int | None,
    ip: str | None,
    esquema: str,
    url: str,
    origem: str,
    trabalho: str | None,
) -> UrlRecusada:
    _emitir_registro(
        registrar_conexao,
        decisao="negada",
        host=host,
        porta=porta,
        ip=ip,
        esquema=esquema,
        url=url,
        origem=origem,
        trabalho=trabalho,
        causa=causa,
    )
    return UrlRecusada(causa)


def _julgar_excecao_interna(
    host: str,
    porta: int,
    *,
    esquema: str,
    url: str,
    resolvedor: Resolvedor | None,
    registrar_conexao: RegistradorConexao | None,
    trabalho: str | None,
    origem: str,
) -> DestinoJulgado:
    try:
        ip_lit = _desembrulhar_ip(ipaddress.ip_address(host))
        ip_str = str(ip_lit)
        ips_out = (ip_str,)
    except ValueError:
        resolve = resolvedor or _resolve_dns
        try:
            ips_brutos = resolve(host)
        except Exception as exc:  # noqa: BLE001 — fail-closed
            raise _recusar(
                f"nao-resolve:{host}",
                registrar_conexao=registrar_conexao,
                host=host,
                porta=porta,
                ip=None,
                esquema=esquema,
                url=url,
                origem=origem,
                trabalho=trabalho,
            ) from exc
        if not ips_brutos:
            raise _recusar(
                f"nao-resolve:{host}",
                registrar_conexao=registrar_conexao,
                host=host,
                porta=porta,
                ip=None,
                esquema=esquema,
                url=url,
                origem=origem,
                trabalho=trabalho,
            )
        ip_str = _escolher_ip([str(_desembrulhar_ip(ipaddress.ip_address(x))) for x in ips_brutos])
        ips_out = tuple(str(_desembrulhar_ip(ipaddress.ip_address(x))) for x in ips_brutos)

    _emitir_registro(
        registrar_conexao,
        decisao="aceita",
        host=host,
        porta=porta,
        ip=ip_str,
        esquema=esquema,
        url=url,
        origem=origem,
        trabalho=trabalho,
        excecao_interna=True,
    )
    return DestinoJulgado(
        url=url or f"{esquema}://{host}:{porta}",
        esquema=esquema,
        host=host,
        porta=porta,
        ip=ip_str,
        ips=ips_out,
        excecao_interna=True,
    )


def _validar_cabecalhos_e_nome(
    host: str,
    porta: int,
    *,
    esquema: str,
    url: str,
    cabecalhos: Mapping[str, str] | Sequence[tuple[str, str]] | None,
    credencial: bool,
    registrar_conexao: RegistradorConexao | None,
    trabalho: str | None,
    origem: str,
) -> None:
    if _tem_credencial(url, cabecalhos, credencial) and not _eh_govbr(host):
        raise _recusar(
            "credencial-fora-govbr",
            registrar_conexao=registrar_conexao,
            host=host,
            porta=porta,
            ip=None,
            esquema=esquema,
            url=url,
            origem=origem,
            trabalho=trabalho,
        )
    if host in NOMES_NEGADOS or host.endswith(SUFIXOS_NEGADOS):
        raise _recusar(
            f"host-interno:{host}",
            registrar_conexao=registrar_conexao,
            host=host,
            porta=porta,
            ip=None,
            esquema=esquema,
            url=url,
            origem=origem,
            trabalho=trabalho,
        )


def _resolver_e_validar_ips(
    host: str,
    porta: int,
    *,
    esquema: str,
    url: str,
    resolvedor: Resolvedor | None,
    registrar_conexao: RegistradorConexao | None,
    trabalho: str | None,
    origem: str,
) -> tuple[str, tuple[str, ...]]:
    try:
        ip_lit = ipaddress.ip_address(host)
    except ValueError:
        ip_lit = None

    if ip_lit is not None:
        if _ip_e_perigoso(ip_lit):
            raise _recusar(
                f"ip-privado:{host}",
                registrar_conexao=registrar_conexao,
                host=host,
                porta=porta,
                ip=str(_desembrulhar_ip(ip_lit)),
                esquema=esquema,
                url=url,
                origem=origem,
                trabalho=trabalho,
            )
        ip_str = str(_desembrulhar_ip(ip_lit))
        return ip_str, (ip_str,)

    resolve = resolvedor or _resolve_dns
    try:
        ips_brutos = list(resolve(host))
    except Exception as exc:  # noqa: BLE001 — fail-closed: erro de DNS recusa
        raise _recusar(
            f"nao-resolve:{host}",
            registrar_conexao=registrar_conexao,
            host=host,
            porta=porta,
            ip=None,
            esquema=esquema,
            url=url,
            origem=origem,
            trabalho=trabalho,
        ) from exc
    if not ips_brutos:
        raise _recusar(
            f"nao-resolve:{host}",
            registrar_conexao=registrar_conexao,
            host=host,
            porta=porta,
            ip=None,
            esquema=esquema,
            url=url,
            origem=origem,
            trabalho=trabalho,
        )

    validados: list[str] = []
    for bruto in ips_brutos:
        try:
            ip = ipaddress.ip_address(bruto)
        except ValueError as exc:
            raise _recusar(
                f"ip-invalido:{bruto}",
                registrar_conexao=registrar_conexao,
                host=host,
                porta=porta,
                ip=str(bruto),
                esquema=esquema,
                url=url,
                origem=origem,
                trabalho=trabalho,
            ) from exc
        if _ip_e_perigoso(ip):
            raise _recusar(
                f"aponta-para-privado:{host}->{bruto}",
                registrar_conexao=registrar_conexao,
                host=host,
                porta=porta,
                ip=str(_desembrulhar_ip(ip)),
                esquema=esquema,
                url=url,
                origem=origem,
                trabalho=trabalho,
            )
        validados.append(str(_desembrulhar_ip(ip)))

    return _escolher_ip(validados), tuple(validados)


def julgar_host_porta(
    host: str,
    porta: int,
    *,
    esquema: str = "https",
    url: str = "",
    resolvedor: Resolvedor | None = None,
    excecoes: Collection[ExcecaoInterna] | None = None,
    cabecalhos: Mapping[str, str] | Sequence[tuple[str, str]] | None = None,
    credencial: bool = False,
    registrar_conexao: RegistradorConexao | None = None,
    trabalho: str | None = None,
    origem: str = "http",
) -> DestinoJulgado:
    """Função única de julgamento de destino na conexão."""
    esq = (esquema or "").lower()
    host_norm = _normalizar_host(host)
    if esq not in ESQUEMAS_OK:
        raise _recusar(
            f"esquema-nao-permitido:{esq or 'vazio'}",
            registrar_conexao=registrar_conexao,
            host=host_norm,
            porta=porta,
            ip=None,
            esquema=esq,
            url=url,
            origem=origem,
            trabalho=trabalho,
        )
    if not host_norm:
        raise _recusar(
            "host-vazio",
            registrar_conexao=registrar_conexao,
            host="",
            porta=porta,
            ip=None,
            esquema=esq,
            url=url,
            origem=origem,
            trabalho=trabalho,
        )
    if not isinstance(porta, int) or not (_PORTA_MIN <= porta <= _PORTA_MAX):
        raise _recusar(
            f"porta-invalida:{porta}",
            registrar_conexao=registrar_conexao,
            host=host_norm,
            porta=None,
            ip=None,
            esquema=esq,
            url=url,
            origem=origem,
            trabalho=trabalho,
        )

    excecoes_norm = _normalizar_excecoes(excecoes)
    if (host_norm, porta) in excecoes_norm:
        return _julgar_excecao_interna(
            host_norm,
            porta,
            esquema=esq,
            url=url,
            resolvedor=resolvedor,
            registrar_conexao=registrar_conexao,
            trabalho=trabalho,
            origem=origem,
        )

    _validar_cabecalhos_e_nome(
        host_norm,
        porta,
        esquema=esq,
        url=url,
        cabecalhos=cabecalhos,
        credencial=credencial,
        registrar_conexao=registrar_conexao,
        trabalho=trabalho,
        origem=origem,
    )
    ip_escolhido, validados = _resolver_e_validar_ips(
        host_norm,
        porta,
        esquema=esq,
        url=url,
        resolvedor=resolvedor,
        registrar_conexao=registrar_conexao,
        trabalho=trabalho,
        origem=origem,
    )
    _emitir_registro(
        registrar_conexao,
        decisao="aceita",
        host=host_norm,
        porta=porta,
        ip=ip_escolhido,
        esquema=esq,
        url=url,
        origem=origem,
        trabalho=trabalho,
    )
    return DestinoJulgado(
        url=url or f"{esq}://{host_norm}:{porta}",
        esquema=esq,
        host=host_norm,
        porta=porta,
        ip=ip_escolhido,
        ips=validados,
    )


def julgar_destino(
    url: str,
    *,
    resolvedor: Resolvedor | None = None,
    excecoes: Collection[ExcecaoInterna] | None = None,
    cabecalhos: Mapping[str, str] | Sequence[tuple[str, str]] | None = None,
    credencial: bool = False,
    registrar_conexao: RegistradorConexao | None = None,
    trabalho: str | None = None,
    origem: str = "http",
) -> DestinoJulgado:
    """Analisa a URL completa e executa o julgamento único da guarda."""
    partes = urlsplit(url)
    esquema = (partes.scheme or "").lower()
    host = _normalizar_host(partes.hostname or "")
    try:
        porta = partes.port or PORTA_PADRAO.get(esquema, 0)
    except ValueError as exc:
        raise _recusar(
            "porta-invalida",
            registrar_conexao=registrar_conexao,
            host=host,
            porta=None,
            ip=None,
            esquema=esquema,
            url=url,
            origem=origem,
            trabalho=trabalho,
        ) from exc
    return julgar_host_porta(
        host,
        int(porta),
        esquema=esquema,
        url=url,
        resolvedor=resolvedor,
        excecoes=excecoes,
        cabecalhos=cabecalhos,
        credencial=credencial,
        registrar_conexao=registrar_conexao,
        trabalho=trabalho,
        origem=origem,
    )


def verifica_url(
    url: str,
    *,
    resolvedor: Resolvedor | None = None,
    excecoes: Collection[ExcecaoInterna] | None = None,
    cabecalhos: Mapping[str, str] | Sequence[tuple[str, str]] | None = None,
    credencial: bool = False,
    registrar_conexao: RegistradorConexao | None = None,
    trabalho: str | None = None,
    origem: str = "http",
) -> str:
    """Devolve a URL se segura; levanta `UrlRecusada` com causa nomeada se não."""
    julgar_destino(
        url,
        resolvedor=resolvedor,
        excecoes=excecoes,
        cabecalhos=cabecalhos,
        credencial=credencial,
        registrar_conexao=registrar_conexao,
        trabalho=trabalho,
        origem=origem,
    )
    return url


def criar_transporte_guarda(
    *,
    resolvedor: Resolvedor | None = None,
    excecoes: Collection[ExcecaoInterna] | None = None,
    registrar_conexao: RegistradorConexao | None = None,
    trabalho: str | None = None,
    limits: Any | None = None,
    verify: bool = True,
    origem: str = "http",
) -> Any:
    """Cria `httpx.HTTPTransport` acoplado à guarda única na abertura do socket.

    Abre o socket TCP no IP julgado preservando `server_hostname` original no
    handshake TLS e cabeçalho `Host`, sem confiar em proxy de ambiente (`trust_env=False`).
    """
    import httpcore
    import httpx

    excecoes_norm = _normalizar_excecoes(excecoes)

    class _BackendRedeGuarda(httpcore.SyncBackend):
        def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: Any = None,
        ) -> Any:
            esquema = "https" if port == PORTA_PADRAO["https"] else "http"
            destino = julgar_host_porta(
                host,
                int(port),
                esquema=esquema,
                resolvedor=resolvedor,
                excecoes=excecoes_norm,
                registrar_conexao=registrar_conexao,
                trabalho=trabalho,
                origem=origem,
            )
            return super().connect_tcp(
                destino.ip,
                destino.porta,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )

    class _TransporteGuarda(httpx.HTTPTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            esquema = (request.url.scheme or "").lower()
            host = _normalizar_host(request.url.host or "")
            porta = request.url.port or PORTA_PADRAO.get(esquema, 0)
            url_str = str(request.url)
            if esquema not in ESQUEMAS_OK:
                raise _recusar(
                    f"esquema-nao-permitido:{esquema or 'vazio'}",
                    registrar_conexao=registrar_conexao,
                    host=host,
                    porta=int(porta) if porta else None,
                    ip=None,
                    esquema=esquema,
                    url=url_str,
                    origem=origem,
                    trabalho=trabalho,
                )
            if (host, int(porta)) not in excecoes_norm:
                _validar_cabecalhos_e_nome(
                    host,
                    int(porta),
                    esquema=esquema,
                    url=url_str,
                    cabecalhos=request.headers.multi_items(),
                    credencial=False,
                    registrar_conexao=registrar_conexao,
                    trabalho=trabalho,
                    origem=origem,
                )
            return super().handle_request(request)

    kw: dict[str, Any] = {"verify": verify, "trust_env": False}
    if limits is not None:
        kw["limits"] = limits
    transporte = _TransporteGuarda(**kw)
    transporte._pool._network_backend = _BackendRedeGuarda()  # noqa: SLF001
    return transporte


def buscar_url_guardada(
    url: str,
    headers: Mapping[str, str] | None = None,
    *,
    timeout: float = 20.0,
    connect_timeout: float = CONEXAO_S,
    max_redirecionamentos: int = _MAX_REDIRECIONAMENTOS_PADRAO,
    resolvedor: Resolvedor | None = None,
    excecoes: Collection[ExcecaoInterna] | None = None,
    registrar_conexao: RegistradorConexao | None = None,
    trabalho: str | None = None,
    transport: Any | None = None,
) -> tuple[int, bytes, str, list[dict[str, Any]]]:
    """GET com `follow_redirects=False`, julgando cada salto pela guarda única."""
    import httpx

    cabecalhos = dict(headers or {})
    usa_transporte_guarda = transport is None
    transp = transport or criar_transporte_guarda(
        resolvedor=resolvedor,
        excecoes=excecoes,
        registrar_conexao=registrar_conexao,
        trabalho=trabalho,
    )
    saltos: list[dict[str, Any]] = []
    atual = url
    with httpx.Client(
        timeout=httpx.Timeout(timeout, connect=min(connect_timeout, timeout)),
        follow_redirects=False,
        trust_env=False,
        transport=transp,
        headers=cabecalhos,
    ) as cli:
        for _ in range(max_redirecionamentos + 1):
            if not usa_transporte_guarda:
                julgar_destino(
                    atual,
                    resolvedor=resolvedor,
                    excecoes=excecoes,
                    cabecalhos=cabecalhos,
                    registrar_conexao=registrar_conexao,
                    trabalho=trabalho,
                )
            resp = cli.get(atual)
            if resp.status_code in _CODIGOS_REDIRECT:
                loc = (resp.headers.get("location") or "").strip()
                if not loc:
                    return resp.status_code, resp.content, str(resp.url), saltos
                destino = urljoin(atual, loc)
                saltos.append({"status": resp.status_code, "de": atual, "para": destino})
                atual = destino
                continue
            return resp.status_code, resp.content, str(resp.url), saltos
    raise UrlRecusada("redirecionamentos-demais")


# ------------------------------------------------------------------ proxy local do navegador


@dataclass(frozen=True)
class CredencialProxy:
    """Credencial efêmera que vincula uma sessão de navegador ao trabalho ativo."""

    servidor: str
    usuario: str
    senha: str
    trabalho: str
    token_basic: str


@dataclass(frozen=True)
class _SessaoProxy:
    trabalho: str
    registrar_conexao: RegistradorConexao | None
    excecoes: frozenset[ExcecaoInterna]
    resolvedor: Resolvedor | None


def _ler_bloco_cabecalho(conn: socket.socket) -> tuple[bytes, bytes]:
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        pedaco = conn.recv(4096)
        if not pedaco:
            break
        buf.extend(pedaco)
        if len(buf) > _MAX_CABECALHO_PROXY:
            raise ValueError("cabecalho-proxy-grande-demais")
    sep = buf.find(b"\r\n\r\n")
    if sep == -1:
        return bytes(buf), b""
    return bytes(buf[:sep]), bytes(buf[sep + 4 :])


def _parsear_cabecalhos_http(bloco: bytes) -> tuple[str, str, str, list[tuple[str, str]]]:
    linhas = bloco.decode("iso-8859-1", "replace").split("\r\n")
    if not linhas or not linhas[0].strip():
        raise ValueError("requisicao-vazia")
    partes_linha = linhas[0].split(" ", 2)
    if len(partes_linha) < 2:
        raise ValueError("linha-requisicao-invalida")
    metodo = partes_linha[0].upper()
    alvo = partes_linha[1]
    versao = partes_linha[2] if len(partes_linha) > 2 else "HTTP/1.1"
    cabecalhos: list[tuple[str, str]] = []
    for linha in linhas[1:]:
        if ":" not in linha:
            continue
        k, v = linha.split(":", 1)
        cabecalhos.append((k.strip(), v.strip()))
    return metodo, alvo, versao, cabecalhos


def _extrair_token_proxy(cabecalhos: list[tuple[str, str]]) -> str | None:
    for nome, valor in cabecalhos:
        if nome.lower() == "proxy-authorization":
            esq, _, token = valor.partition(" ")
            if esq.lower() == "basic" and token.strip():
                return token.strip()
    return None


def _repassar_tunel(cliente: socket.socket, remoto: socket.socket) -> None:
    pares = (cliente, remoto)
    while True:
        prontos, _, erros = select.select(pares, (), pares, _TIMEOUT_TUNEL_IDLE_S)
        if erros or not prontos:
            return
        for origem in prontos:
            destino = remoto if origem is cliente else cliente
            dados = origem.recv(_BUF_PROXY)
            if not dados:
                return
            destino.sendall(dados)


def _responder_status_proxy(conn: socket.socket, codigo: int, frase: str, extra: str = "") -> None:
    resp = (
        f"HTTP/1.1 {codigo} {frase}\r\n"
        f"{extra}"
        "Content-Length: 0\r\n"
        "Connection: close\r\n\r\n"
    )
    with contextlib.suppress(OSError):
        conn.sendall(resp.encode("ascii"))


def _parsear_alvo_connect(alvo: str) -> tuple[str, int]:
    if alvo.startswith("["):
        fim = alvo.find("]")
        if fim == -1:
            raise ValueError("alvo-connect-invalido")
        host = alvo[1:fim]
        resto = alvo[fim + 1 :]
        porta = int(resto[1:]) if resto.startswith(":") and resto[1:].isdigit() else PORTA_PADRAO["https"]
        return host, porta
    host, sep, porta_s = alvo.rpartition(":")
    if sep and porta_s.isdigit():
        return host, int(porta_s)
    return alvo, PORTA_PADRAO["https"]


def _tratar_connect(
    conn: socket.socket,
    alvo: str,
    sessao: _SessaoProxy,
) -> None:
    try:
        host, porta = _parsear_alvo_connect(alvo)
        destino = julgar_host_porta(
            host,
            porta,
            esquema="https",
            resolvedor=sessao.resolvedor,
            excecoes=sessao.excecoes,
            registrar_conexao=sessao.registrar_conexao,
            trabalho=sessao.trabalho,
            origem="navegador",
        )
    except (ValueError, UrlRecusada):
        _responder_status_proxy(conn, 403, "Forbidden")
        return

    try:
        with socket.create_connection((destino.ip, destino.porta), timeout=CONEXAO_S) as remoto:
            conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            _repassar_tunel(conn, remoto)
    except OSError:
        _responder_status_proxy(conn, 502, "Bad Gateway")


def _tratar_http_direto(
    conn: socket.socket,
    metodo: str,
    alvo: str,
    versao: str,
    cabecalhos: list[tuple[str, str]],
    sobra: bytes,
    sessao: _SessaoProxy,
) -> None:
    encaminhados = [
        (k, v)
        for k, v in cabecalhos
        if k.lower() not in ("proxy-authorization", "proxy-connection", "connection")
    ]
    if not alvo.startswith(("http://", "https://")):
        host_hdr = next((v for k, v in encaminhados if k.lower() == "host"), "")
        url_completa = f"http://{host_hdr}{alvo}" if host_hdr else alvo
    else:
        url_completa = alvo

    try:
        destino = julgar_destino(
            url_completa,
            resolvedor=sessao.resolvedor,
            excecoes=sessao.excecoes,
            cabecalhos=encaminhados,
            registrar_conexao=sessao.registrar_conexao,
            trabalho=sessao.trabalho,
            origem="navegador",
        )
    except UrlRecusada:
        _responder_status_proxy(conn, 403, "Forbidden")
        return

    partes = urlsplit(url_completa)
    caminho = partes.path or "/"
    if partes.query:
        caminho = f"{caminho}?{partes.query}"
    tem_host = any(k.lower() == "host" for k, _ in encaminhados)
    if not tem_host:
        netloc = urlunsplit(("", partes.netloc, "", "", "")).lstrip("/")
        encaminhados.insert(0, ("Host", netloc or destino.host))
    encaminhados.append(("Connection", "close"))

    content_len = 0
    for k, v in encaminhados:
        if k.lower() == "content-length" and v.isdigit():
            content_len = int(v)
            break
    corpo = bytearray(sobra)
    while len(corpo) < content_len:
        pedaco = conn.recv(min(_BUF_PROXY, content_len - len(corpo)))
        if not pedaco:
            break
        corpo.extend(pedaco)

    cab_bytes = (
        f"{metodo} {caminho} {versao}\r\n"
        + "".join(f"{k}: {v}\r\n" for k, v in encaminhados)
        + "\r\n"
    ).encode("iso-8859-1", "replace")

    try:
        with socket.create_connection((destino.ip, destino.porta), timeout=CONEXAO_S) as remoto:
            remoto.settimeout(_TIMEOUT_PROXY_S)
            remoto.sendall(cab_bytes)
            if corpo:
                remoto.sendall(bytes(corpo))
            while True:
                pedaco = remoto.recv(_BUF_PROXY)
                if not pedaco:
                    break
                conn.sendall(pedaco)
    except OSError:
        _responder_status_proxy(conn, 502, "Bad Gateway")


class ProxyLocalGuarda:
    """Proxy HTTP/CONNECT local em 127.0.0.1 com credencial efêmera por trabalho."""

    def __init__(self, *, registrar_global: RegistradorConexao | None = None) -> None:
        self._lock = threading.Lock()
        self._sessoes: dict[str, _SessaoProxy] = {}
        self._registrar_global = registrar_global
        self._servidor = self._criar_servidor()
        self.porta: int = int(self._servidor.server_address[1])
        self._thread = threading.Thread(
            target=self._servidor.serve_forever,
            kwargs={"poll_interval": 0.2},
            name=f"pf-proxy-guarda-{self.porta}",
            daemon=True,
        )
        self._thread.start()

    def _criar_servidor(self) -> socketserver.ThreadingTCPServer:
        proxy_ref = self

        class _Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                conn = self.request
                conn.settimeout(_TIMEOUT_PROXY_S)
                try:
                    bloco, sobra = _ler_bloco_cabecalho(conn)
                    if not bloco:
                        return
                    metodo, alvo, versao, cabecalhos = _parsear_cabecalhos_http(bloco)
                except (OSError, ValueError):
                    return

                token = _extrair_token_proxy(cabecalhos)
                sessao = proxy_ref._autenticar(token)  # noqa: SLF001
                if sessao is None:
                    _emitir_registro(
                        proxy_ref._registrar_global,  # noqa: SLF001
                        decisao="negada",
                        host=alvo,
                        porta=None,
                        ip=None,
                        esquema="proxy",
                        url=alvo,
                        origem="navegador",
                        trabalho=None,
                        causa="proxy-sem-credencial-valida",
                    )
                    _responder_status_proxy(
                        conn,
                        407,
                        "Proxy Authentication Required",
                        'Proxy-Authenticate: Basic realm="pf-coleta"\r\n',
                    )
                    return

                if metodo == "CONNECT":
                    _tratar_connect(conn, alvo, sessao)
                else:
                    _tratar_http_direto(conn, metodo, alvo, versao, cabecalhos, sobra, sessao)

        class _Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        return _Server(("127.0.0.1", 0), _Handler)

    def _autenticar(self, token: str | None) -> _SessaoProxy | None:
        if not token:
            return None
        with self._lock:
            for esperado, sessao in self._sessoes.items():
                if hmac.compare_digest(token, esperado):
                    return sessao
        return None

    def registrar_sessao(
        self,
        trabalho: str,
        *,
        registrar_conexao: RegistradorConexao | None = None,
        excecoes: Collection[ExcecaoInterna] | None = None,
        resolvedor: Resolvedor | None = None,
    ) -> CredencialProxy:
        usuario = f"pf-{secrets.token_hex(8)}"
        senha = secrets.token_hex(24)
        token = base64.b64encode(f"{usuario}:{senha}".encode("ascii")).decode("ascii")
        sessao = _SessaoProxy(
            trabalho=trabalho,
            registrar_conexao=registrar_conexao or self._registrar_global,
            excecoes=_normalizar_excecoes(excecoes),
            resolvedor=resolvedor,
        )
        with self._lock:
            self._sessoes[token] = sessao
        return CredencialProxy(
            servidor=f"http://127.0.0.1:{self.porta}",
            usuario=usuario,
            senha=senha,
            trabalho=trabalho,
            token_basic=token,
        )

    def revogar_sessao(self, cred: CredencialProxy) -> None:
        with self._lock:
            self._sessoes.pop(cred.token_basic, None)

    @contextlib.contextmanager
    def sessao_trabalho(
        self,
        trabalho: str,
        *,
        registrar_conexao: RegistradorConexao | None = None,
        excecoes: Collection[ExcecaoInterna] | None = None,
        resolvedor: Resolvedor | None = None,
    ) -> Iterator[CredencialProxy]:
        cred = self.registrar_sessao(
            trabalho,
            registrar_conexao=registrar_conexao,
            excecoes=excecoes,
            resolvedor=resolvedor,
        )
        try:
            yield cred
        finally:
            self.revogar_sessao(cred)

    def fechar(self) -> None:
        self._servidor.shutdown()
        self._servidor.server_close()
