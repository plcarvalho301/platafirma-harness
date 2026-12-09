"""Sonda real de POST /mcp em streaming SSE contra a porta de desenvolvimento (card #4894).

Exercita a porta de desenvolvimento pelo soquete Unix com credencial OIDC RS256 efêmera
(servida em JWKS loopback local, sem bypass em `BearerAuth`), validando:
1. Fechamento de autenticação (POST /mcp sem token → HTTP 401);
2. `initialize` legado (MCP 2025-11-25) em streaming SSE;
3. `initialize` canônico (MCP 2026-07-28) em streaming SSE;
4. `tools/list` canônico (MCP 2026-07-28) em streaming SSE.
"""
from __future__ import annotations

import contextlib
import http.server
import json
import os
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

HTTP_OK = 200
HTTP_UNAUTHORIZED = 401
MIN_PARTES_STATUS_HTTP = 2
TIMEOUT_SONDA_MCP_S = 10.0

OIDC_ISSUER_DEV = "https://ensaio-dev.platafirma.local"
OIDC_AUDIENCE_DEV = "ops-mcp-dev"
OIDC_CLIENTE_DEV = "ensaio-dev-mcp"

_VERSAO_MCP_LEGADA = "2025-11-25"
_VERSAO_MCP_CANONICA = "2026-07-28"

_SCRIPT_GERAR_JWT_DEV = """
import base64, json, sys, time
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

iss, aud, azp = sys.argv[1], sys.argv[2], sys.argv[3]
chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
pub = chave.public_key().public_numbers()

def _b64u(n: int) -> str:
    tam = (n.bit_length() + 7) // 8
    return base64.urlsafe_b64encode(n.to_bytes(tam, "big")).rstrip(b"=").decode("ascii")

jwks = {
    "keys": [
        {
            "kty": "RSA",
            "kid": "ensaio-dev-1",
            "use": "sig",
            "alg": "RS256",
            "n": _b64u(pub.n),
            "e": _b64u(pub.e),
        }
    ]
}
agora = int(time.time())
token = jwt.encode(
    {
        "iss": iss,
        "aud": aud,
        "sub": "ensaio-dev",
        "client_id": azp,
        "azp": azp,
        "typ": "Bearer",
        "preferred_username": "ensaio-dev",
        "iat": agora,
        "exp": agora + 300,
    },
    chave,
    algorithm="RS256",
    headers={"kid": "ensaio-dev-1", "typ": "at+jwt"},
)
print(json.dumps({"jwks": jwks, "token": token}))
"""


def _decodificar_chunked(bruto: bytes) -> bytes:
    pos = 0
    out: list[bytes] = []
    while pos < len(bruto):
        fim_tam = bruto.find(b"\r\n", pos)
        if fim_tam < 0:
            break
        tam_str = bruto[pos:fim_tam].split(b";", 1)[0].strip()
        try:
            tam = int(tam_str, 16)
        except ValueError:
            break
        pos = fim_tam + 2
        if tam == 0:
            break
        out.append(bruto[pos : pos + tam])
        pos += tam + 2
    return b"".join(out)


def post_http_unix(
    caminho_sock: Path,
    caminho_http: str,
    headers: Mapping[str, str],
    corpo_bytes: bytes,
    *,
    timeout_s: float = TIMEOUT_SONDA_MCP_S,
) -> tuple[int, dict[str, str], str]:
    """Envia HTTP/1.1 POST sobre soquete Unix e devolve `(status, headers_lower, corpo)`."""
    cabecalhos = [
        f"POST {caminho_http} HTTP/1.1",
        "Host: localhost",
        f"Content-Length: {len(corpo_bytes)}",
        "Connection: close",
    ]
    for chave, valor in headers.items():
        cabecalhos.append(f"{chave}: {valor}")
    requisicao = ("\r\n".join(cabecalhos) + "\r\n\r\n").encode("utf-8") + corpo_bytes
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
        cli.settimeout(timeout_s)
        cli.connect(str(caminho_sock))
        cli.sendall(requisicao)
        partes: list[bytes] = []
        while True:
            bloco = cli.recv(8192)
            if not bloco:
                break
            partes.append(bloco)
    bruto = b"".join(partes)
    cab_b, sep, corpo_b = bruto.partition(b"\r\n\r\n")
    if not sep:
        return 0, {}, bruto.decode("utf-8", errors="replace")
    linhas_cab = cab_b.decode("iso-8859-1", errors="replace").split("\r\n")
    pedacos = linhas_cab[0].split() if linhas_cab else []
    codigo = int(pedacos[1]) if len(pedacos) >= MIN_PARTES_STATUS_HTTP and pedacos[1].isdigit() else 0
    mapa_cab: dict[str, str] = {}
    for linha in linhas_cab[1:]:
        if ":" in linha:
            k, v = linha.split(":", 1)
            mapa_cab[k.strip().lower()] = v.strip()
    if "chunked" in mapa_cab.get("transfer-encoding", "").lower():
        corpo_b = _decodificar_chunked(corpo_b)
    return codigo, mapa_cab, corpo_b.decode("utf-8", errors="replace")


def extrair_jsonrpc_sse(corpo: str) -> dict[str, Any] | None:
    """Extrai o primeiro objeto JSON-RPC de um corpo JSON direto ou stream `text/event-stream`."""
    limpo = corpo.strip()
    if not limpo:
        return None
    if limpo.startswith("{"):
        try:
            obj = json.loads(limpo)
            return obj if isinstance(obj, dict) else None
        except ValueError:
            return None
    for linha in limpo.splitlines():
        if linha.startswith("data:"):
            trecho = linha[5:].strip()
            if not trecho:
                continue
            try:
                obj = json.loads(trecho)
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                continue
    return None


def gerar_credencial_oidc_dev(uvicorn_bin: str) -> tuple[bytes, str] | None:
    """Gera par RSA-2048 efêmero, JWKS e JWT RS256 usando o Python do venv da porta."""
    if (os.environ.get("PF_PORTA_DEV_PULAR_MCP") or "").strip() == "1":
        return None
    py_porta = Path(uvicorn_bin).parent / "python"
    python_exec = str(py_porta) if os.access(py_porta, os.X_OK) else sys.executable
    res = subprocess.run(
        [python_exec, "-c", _SCRIPT_GERAR_JWT_DEV, OIDC_ISSUER_DEV, OIDC_AUDIENCE_DEV, OIDC_CLIENTE_DEV],
        text=True,
        capture_output=True,
        timeout=15,
        check=False,
    )
    if res.returncode != 0:
        detalhe = (res.stderr or res.stdout or "").strip()[-400:]
        raise RuntimeError(
            f"falha ao gerar credencial OIDC efêmera para ensaio POST /mcp (exit={res.returncode}): {detalhe}"
        )
    dados = json.loads(res.stdout)
    jwks_bytes = json.dumps(dados["jwks"]).encode("utf-8")
    return jwks_bytes, str(dados["token"])


@contextlib.contextmanager
def servidor_jwks_dev(jwks_bytes: bytes | None) -> Iterator[str | None]:
    """Serve `/jwks.json` em loopback efêmero durante o ensaio da porta de desenvolvimento."""
    if jwks_bytes is None:
        yield None
        return

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/jwks.json":
                self.send_response(HTTP_OK)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(jwks_bytes)))
                self.end_headers()
                self.wfile.write(jwks_bytes)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            del format, args

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    porta = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{porta}/jwks.json"
    finally:
        srv.shutdown()
        srv.server_close()


def _sondas_mcp(token_jwt: str) -> tuple[tuple[str, dict[str, str], bytes, str], ...]:
    cab_base = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    meta_canonico = {
        "io.modelcontextprotocol/protocolVersion": _VERSAO_MCP_CANONICA,
        "io.modelcontextprotocol/clientInfo": {"name": "ensaio-dev", "version": "1.0"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    corpo_legado = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": _VERSAO_MCP_LEGADA,
                "capabilities": {},
                "clientInfo": {"name": "ensaio-dev", "version": "1.0"},
            },
        }
    ).encode("utf-8")
    corpo_canonico = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "initialize",
            "params": {
                "protocolVersion": _VERSAO_MCP_CANONICA,
                "capabilities": {},
                "clientInfo": {"name": "ensaio-dev", "version": "1.0"},
                "_meta": meta_canonico,
            },
        }
    ).encode("utf-8")
    corpo_tools = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/list",
            "params": {"_meta": meta_canonico},
        }
    ).encode("utf-8")
    return (
        (
            f"POST /mcp initialize ({_VERSAO_MCP_LEGADA})",
            {**cab_base, "Authorization": f"Bearer {token_jwt}", "MCP-Protocol-Version": _VERSAO_MCP_LEGADA},
            corpo_legado,
            "serverInfo",
        ),
        (
            f"POST /mcp initialize ({_VERSAO_MCP_CANONICA})",
            {
                **cab_base,
                "Authorization": f"Bearer {token_jwt}",
                "MCP-Protocol-Version": _VERSAO_MCP_CANONICA,
                "Mcp-Method": "initialize",
            },
            corpo_canonico,
            "serverInfo",
        ),
        (
            f"POST /mcp tools/list ({_VERSAO_MCP_CANONICA})",
            {
                **cab_base,
                "Authorization": f"Bearer {token_jwt}",
                "MCP-Protocol-Version": _VERSAO_MCP_CANONICA,
                "Mcp-Method": "tools/list",
            },
            corpo_tools,
            "tools",
        ),
    )


def ensaiar_mcp_porta_dev(
    sock_path: Path,
    log_arq: Path,
    token_jwt: str,
    *,
    familia: str,
    mascarar: Callable[[str], str],
) -> None:
    """Executa sondas reais de POST /mcp (401 sem token + SSE legado e 2026-07-28); levanta ValueError em falha."""
    def _falhar(etapa: str, detalhe: str) -> None:
        cauda = ""
        with contextlib.suppress(OSError):
            cauda = mascarar(log_arq.read_text(encoding="utf-8", errors="replace")[-1200:]).strip()
        sufixo = f" | log: {cauda}" if cauda else ""
        raise ValueError(f"porta de desenvolvimento de {familia} falhou em {etapa}: {detalhe}{sufixo}")

    cab_sem_token = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    corpo_ping = b'{"jsonrpc":"2.0","id":0,"method":"initialize","params":{}}'
    try:
        st_sem, _, _ = post_http_unix(sock_path, "/mcp", cab_sem_token, corpo_ping)
    except OSError as exc:
        _falhar("POST /mcp sem token", str(exc))
    if st_sem != HTTP_UNAUTHORIZED:
        _falhar("POST /mcp sem token", f"esperado HTTP 401, veio HTTP {st_sem}")

    for rotulo, cab, corpo_req, chave_esperada in _sondas_mcp(token_jwt):
        try:
            status, _, corpo_resp = post_http_unix(sock_path, "/mcp", cab, corpo_req)
        except OSError as exc:
            _falhar(rotulo, str(exc))
        if status != HTTP_OK:
            _falhar(rotulo, f"esperado HTTP 200, veio HTTP {status}: {corpo_resp[:300]}")
        msg = extrair_jsonrpc_sse(corpo_resp)
        if not msg or "error" in msg or not isinstance(msg.get("result"), dict):
            _falhar(rotulo, f"payload SSE/JSON-RPC inválido: {corpo_resp[:300]}")
        if chave_esperada not in msg["result"]:
            _falhar(rotulo, f"result sem chave '{chave_esperada}': {corpo_resp[:300]}")
