"""Sondas locais de host somente-leitura para o executor de produção (ato:verificar).

Lê diretamente do host sem importar a stack `leitura`, sem depender do banco `casa-db`,
do daemon `leitor.service` nem do verbo `ops`:
- Docker rootless via HTTP GET puro sobre soquete UNIX (`$DOCKER_HOST` ou
  `/run/user/<uid>/docker.sock`);
- systemd de usuário (`systemctl --user`) e unidades de sistema (`systemctl show`),
  derivando `XDG_RUNTIME_DIR` e `DBUS_SESSION_BUS_ADDRESS` pela UID da conta;
- daemons de host com soquete AF_UNIX (quadro `saude`, somente leitura);
- alvos reais de `/opt/platafirma/current` e revisões via `git rev-parse`.
"""
from __future__ import annotations

import hashlib
import http.client
import io
import json
import os
import re
import socket
import struct
import subprocess
import tarfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlparse
from urllib.request import Request, urlopen

from cliente_io.recusa import Recusa

_REGRA_SONDAS = "ato:verificar §Independência na produção"
_RE_SHA = re.compile(r"^[0-9a-fA-F]{7,40}$")
_RE_DIGEST = re.compile(r"sha256:[0-9a-fA-F]{12,64}")
_HTTP_OK = 200
_HTTP_NOT_FOUND = 404
_BYTES_CABECALHO_QUADRO = 4
_MIN_COLUNAS_LIST_UNITS = 4
_MIN_PARTES_SERVICO = 2
_TAM_MAX_QUADRO_SAUDE = 512 * 1024
_LIMITE_BYTES_ARQUIVO_DOCKER = 64 * 1024 * 1024
_BLOCO_LEITURA_DOCKER = 64 * 1024
_VERSAO_FORMATO_PROJECAO = 1

_DAEMONS_SOQUETE_PADRAO: Mapping[str, str] = {
    "leitor.service": "/run/platafirma/leitor/leitor.sock",
    "escritor.service": "/run/platafirma/escritor.sock",
}
_RASTREADOR_BASE_PADRAO = "http://127.0.0.1:8120"
_ROTAS_CRITICAS_RASTREADOR: tuple[str, ...] = (
    "/health",
    "/api/fluxos",
    "/api/itens?nivel=feature",
    "/api/itens?nivel=ideia&estado=captada",
    "/api/espera-dono",
)
_ENV_GATE_PERMITIDAS = frozenset(
    {
        "OAUTH2_PROXY_EMAIL_DOMAINS",
        "OAUTH2_PROXY_AUTHENTICATED_EMAILS_FILE",
    }
)
_PROPS_SYSTEMD = (
    "Id",
    "LoadState",
    "ActiveState",
    "SubState",
    "FragmentPath",
    "ExecStart",
    "MainPID",
    "UnitFileState",
)

ExecutorCmd = Callable[[Sequence[str], Mapping[str, str], float], tuple[int, str, str]]
SondaDocker = Callable[[str, float], Any]
SondaDockerArquivo = Callable[[str, float], bytes | None]
SondaDaemon = Callable[[str, float], Mapping[str, Any] | None]


@dataclass(frozen=True, slots=True)
class AlvoSonda:
    """Identificador imutável de alvo consultado nas sondas locais de host."""

    chave_pedida: str
    chave_canonica: str
    classe: str
    morada: str = "servido"
    endereco: str = ""
    universo_fechado: bool = False
    digest_release: str | None = None


@dataclass(frozen=True, slots=True)
class SeletorSonda:
    """Seletor vazio compatível com o contrato `ler_objeto(alvo, seletor, prazo_ms)`."""

    modo: str = "texto"


@dataclass(frozen=True, slots=True)
class ObjetoSonda:
    """Payload JSON serializado devolvido por `SondasHost.ler_objeto`."""

    alvo: Any
    versao: str
    dados: bytes
    nome_arquivo: str
    total_bytes: int


@dataclass(frozen=True, slots=True)
class ConfigSondasHost:
    """Parâmetros injetáveis das sondas locais de host (todos opcionais)."""

    docker_socket: Path | str | None = None
    release_raiz: Path | str | None = None
    executor_cmd: ExecutorCmd | None = None
    sonda_docker: SondaDocker | None = None
    sonda_docker_arquivo: SondaDockerArquivo | None = None
    sonda_daemon: SondaDaemon | None = None
    daemons_soquete: Mapping[str, str] | None = None
    env: Mapping[str, str] | None = None
    uid: int | None = None


def _recusa_sonda(saida: int, codigo: str, recebido: str, cura: str, proximo: str = "") -> Recusa:
    return Recusa(
        saida=saida,
        codigo=codigo,
        onde="morada:servido",
        recebido=recebido,
        regra=_REGRA_SONDAS,
        cura=cura,
        proximo=proximo,
    )


def _validar_segmento_seguro(valor: str, recebido: str) -> str:
    limpo = valor.strip()
    if (
        not limpo
        or limpo.startswith(("/", "./", "../", "~"))
        or ".." in limpo
        or "\\" in limpo
        or "\x00" in limpo
    ):
        raise _recusa_sonda(
            2,
            "chave-invalida",
            recebido,
            "chave fora da gramática ou caminho solto na sonda de host",
        )
    return limpo


def _filtrar_env_gate(env_bruto: object) -> dict[str, str]:
    """Extrai apenas variáveis de filtro de e-mail do oauth2-proxy, sem expor segredos."""
    if not isinstance(env_bruto, list):
        return {}
    filtrado: dict[str, str] = {}
    for entrada in env_bruto:
        if not isinstance(entrada, str) or "=" not in entrada:
            continue
        chave, valor = entrada.split("=", 1)
        if chave in _ENV_GATE_PERMITIDAS:
            filtrado[chave] = valor
    return filtrado


def derivar_docker_socket(
    env: Mapping[str, str] | None = None,
    *,
    uid: int | None = None,
) -> Path:
    """Resolve o soquete UNIX do Docker rootless sem depender de `ops`."""
    amb = os.environ if env is None else env
    bruto = (amb.get("DOCKER_HOST") or "").strip()
    if bruto.startswith("unix://"):
        caminho = bruto.removeprefix("unix://").strip()
        if caminho:
            return Path(caminho)
    elif bruto.startswith("/"):
        return Path(bruto)
    uid_efetivo = os.getuid() if uid is None else uid
    return Path(f"/run/user/{uid_efetivo}/docker.sock")


def derivar_ambiente_systemd(
    env: Mapping[str, str] | None = None,
    *,
    uid: int | None = None,
) -> dict[str, str]:
    """Deriva `XDG_RUNTIME_DIR` e `DBUS_SESSION_BUS_ADDRESS` pela UID da conta."""
    amb = dict(os.environ if env is None else env)
    uid_efetivo = os.getuid() if uid is None else uid
    runtime_proprio = f"/run/user/{uid_efetivo}"
    xdg_atual = (amb.get("XDG_RUNTIME_DIR") or "").strip()

    trocou_xdg = False
    if not xdg_atual:
        amb["XDG_RUNTIME_DIR"] = runtime_proprio
        trocou_xdg = True
    else:
        try:
            st = os.stat(xdg_atual)
            if st.st_uid != uid_efetivo:
                amb["XDG_RUNTIME_DIR"] = runtime_proprio
                trocou_xdg = True
        except OSError:
            if uid is None and Path(runtime_proprio).is_dir():
                amb["XDG_RUNTIME_DIR"] = runtime_proprio
                trocou_xdg = True

    dbus_atual = (amb.get("DBUS_SESSION_BUS_ADDRESS") or "").strip()
    precisa_dbus = (trocou_xdg or not dbus_atual) and (
        not dbus_atual or (bool(xdg_atual) and xdg_atual in dbus_atual)
    )
    if precisa_dbus:
        amb["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={amb['XDG_RUNTIME_DIR']}/bus"
    return amb


class _ConexaoHTTPUnix(http.client.HTTPConnection):
    """Conexão HTTP sobre soquete AF_UNIX restrita ao verbo GET."""

    def __init__(self, socket_path: Path, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = str(socket_path)

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self._socket_path)
        except OSError:
            sock.close()
            raise
        self.sock = sock


def http_get_docker_unix(socket_path: Path, caminho: str, timeout_s: float) -> Any:
    """Executa HTTP GET somente-leitura sobre o soquete UNIX do Docker."""
    if not caminho.startswith("/"):
        raise _recusa_sonda(2, "chave-invalida", caminho, "caminho de consulta Docker inválido")
    conn = _ConexaoHTTPUnix(socket_path, timeout=max(0.1, float(timeout_s)))
    try:
        conn.request("GET", caminho, headers={"Host": "localhost", "Accept": "application/json"})
        resp = conn.getresponse()
        corpo = resp.read()
    except TimeoutError as exc:
        raise _recusa_sonda(
            5,
            "tempo-esgotado",
            str(socket_path),
            f"tempo esgotado ao consultar soquete Docker ({exc})",
        ) from exc
    except OSError as exc:
        raise _recusa_sonda(
            3,
            "morada-sem-resposta",
            str(socket_path),
            f"soquete Docker indisponível em {socket_path}: {exc}",
        ) from exc
    finally:
        conn.close()

    if resp.status == _HTTP_NOT_FOUND:
        return None
    if resp.status != _HTTP_OK:
        raise _recusa_sonda(
            3,
            "morada-sem-resposta",
            f"{caminho} -> HTTP {resp.status}",
            f"soquete Docker respondeu HTTP {resp.status} em {caminho}",
        )
    try:
        return json.loads(corpo.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise _recusa_sonda(
            3,
            "morada-sem-resposta",
            caminho,
            f"resposta JSON inválida do soquete Docker: {exc}",
        ) from exc


def _validar_caminho_conteiner(caminho: str) -> str:
    limpo = caminho.strip()
    if (
        not limpo
        or not limpo.startswith("/")
        or "\x00" in limpo
        or "\n" in limpo
        or "\r" in limpo
        or "\\" in limpo
        or ".." in Path(limpo).parts
    ):
        raise _recusa_sonda(2, "chave-invalida", caminho, "caminho de arquivo em contêiner inválido")
    return limpo


def _ler_corpo_tar_limitado(
    resp: http.client.HTTPResponse,
    *,
    caminho: str,
    teto: int,
    limite_mono: float,
) -> bytes:
    buf = bytearray()
    while True:
        if time.monotonic() > limite_mono:
            raise TimeoutError("prazo excedido durante leitura do fluxo TAR")
        bloco = resp.read(_BLOCO_LEITURA_DOCKER)
        if not bloco:
            return bytes(buf)
        if len(buf) + len(bloco) > teto:
            raise _recusa_sonda(
                3,
                "dependencia-sem-resposta",
                caminho,
                f"arquivo extraído do contêiner excedeu o teto de {teto} bytes",
            )
        buf.extend(bloco)


def http_get_docker_unix_bytes(
    socket_path: Path,
    caminho: str,
    timeout_s: float,
    *,
    limite_bytes: int = _LIMITE_BYTES_ARQUIVO_DOCKER,
) -> bytes:
    """Executa HTTP GET somente-leitura para fluxo binário (TAR) no soquete UNIX do Docker."""
    if not caminho.startswith("/"):
        raise _recusa_sonda(2, "chave-invalida", caminho, "caminho de consulta Docker inválido")
    teto = max(1, int(limite_bytes))
    prazo = max(0.1, float(timeout_s))
    limite_mono = time.monotonic() + prazo
    conn = _ConexaoHTTPUnix(socket_path, timeout=prazo)
    try:
        conn.request("GET", caminho, headers={"Host": "localhost", "Accept": "application/x-tar"})
        resp = conn.getresponse()
        if resp.status == _HTTP_NOT_FOUND:
            raise _recusa_sonda(
                3,
                "dependencia-sem-resposta",
                caminho,
                f"caminho inexistente no contêiner ({caminho} -> HTTP 404)",
            )
        if resp.status != _HTTP_OK:
            raise _recusa_sonda(
                3,
                "morada-sem-resposta",
                f"{caminho} -> HTTP {resp.status}",
                f"soquete Docker respondeu HTTP {resp.status} em {caminho}",
            )
        return _ler_corpo_tar_limitado(resp, caminho=caminho, teto=teto, limite_mono=limite_mono)
    except Recusa:
        raise
    except TimeoutError as exc:
        raise _recusa_sonda(
            5,
            "tempo-esgotado",
            str(socket_path),
            f"tempo esgotado ao ler arquivo do contêiner no soquete Docker ({exc})",
        ) from exc
    except OSError as exc:
        raise _recusa_sonda(
            3,
            "morada-sem-resposta",
            str(socket_path),
            f"soquete Docker indisponível em {socket_path}: {exc}",
        ) from exc
    finally:
        conn.close()


def _caminho_dentro_de(alvo: Path, raiz: Path) -> bool:
    try:
        alvo.relative_to(raiz)
        return True
    except ValueError:
        return False


def _validar_membro_tar(membro: tarfile.TarInfo, destino_real: Path, recebido: str) -> Path:
    nome = membro.name
    if not nome or "\x00" in nome or nome.startswith("/") or "\\" in nome:
        raise _recusa_sonda(3, "dependencia-sem-resposta", recebido, f"entrada TAR insegura: {nome!r}")
    if ".." in Path(nome).parts:
        raise _recusa_sonda(3, "dependencia-sem-resposta", recebido, f"travessia de diretório no TAR: {nome!r}")
    alvo = (destino_real / nome).resolve(strict=False)
    if not _caminho_dentro_de(alvo, destino_real):
        raise _recusa_sonda(3, "dependencia-sem-resposta", recebido, f"entrada TAR fora do destino: {nome!r}")
    if not (membro.isfile() or membro.isdir() or membro.issym() or membro.islnk()):
        raise _recusa_sonda(3, "dependencia-sem-resposta", recebido, f"arquivo especial recusado no TAR: {nome!r}")
    if membro.size < 0:
        raise _recusa_sonda(3, "dependencia-sem-resposta", recebido, f"tamanho inválido no TAR: {nome!r}")
    if membro.issym() or membro.islnk():
        link = membro.linkname or ""
        if not link or "\x00" in link or link.startswith("/") or "\\" in link:
            raise _recusa_sonda(3, "dependencia-sem-resposta", recebido, f"enlace inseguro no TAR: {nome!r}")
        base_link = alvo.parent if membro.issym() else destino_real
        alvo_link = (base_link / link).resolve(strict=False)
        if not _caminho_dentro_de(alvo_link, destino_real):
            raise _recusa_sonda(3, "dependencia-sem-resposta", recebido, f"enlace fora do destino no TAR: {nome!r}")
    return alvo


def _gravar_membro_tar(
    tf: tarfile.TarFile,
    membro: tarfile.TarInfo,
    alvo: Path,
    *,
    destino_real: Path,
    teto: int,
    lidos_ate_agora: int,
    rotulo: str,
) -> int:
    if membro.isdir():
        alvo.mkdir(parents=True, exist_ok=True)
        return lidos_ate_agora
    if membro.isfile():
        alvo.parent.mkdir(parents=True, exist_ok=True)
        origem = tf.extractfile(membro)
        if origem is None:
            return lidos_ate_agora
        total = lidos_ate_agora
        with origem, alvo.open("wb") as saida:
            while True:
                bloco = origem.read(_BLOCO_LEITURA_DOCKER)
                if not bloco:
                    return total
                total += len(bloco)
                if total > teto:
                    raise _recusa_sonda(
                        3,
                        "dependencia-sem-resposta",
                        rotulo,
                        f"extração TAR excedeu o teto real de {teto} bytes",
                    )
                saida.write(bloco)
    alvo.parent.mkdir(parents=True, exist_ok=True)
    if alvo.exists() or alvo.is_symlink():
        alvo.unlink()
    if membro.issym():
        os.symlink(membro.linkname, alvo)
        return lidos_ate_agora
    origem_link = (destino_real / membro.linkname).resolve(strict=False)
    if not origem_link.exists() or not _caminho_dentro_de(origem_link, destino_real):
        raise _recusa_sonda(3, "dependencia-sem-resposta", rotulo, f"enlace físico inválido no TAR: {membro.name!r}")
    os.link(origem_link, alvo)
    return lidos_ate_agora


def extrair_tar_seguro(
    dados_tar: bytes,
    destino: Path,
    *,
    limite_bytes: int = _LIMITE_BYTES_ARQUIVO_DOCKER,
    recebido: str = "",
) -> Path:
    """Valida todos os membros de um TAR em memória e extrai com segurança em `destino`."""
    teto = max(1, int(limite_bytes))
    destino_real = Path(destino).resolve(strict=False)
    destino_real.mkdir(parents=True, exist_ok=True)
    rotulo = recebido or str(destino_real)
    try:
        with tarfile.open(fileobj=io.BytesIO(dados_tar), mode="r:*") as tf:
            total_declarado = 0
            alvos: list[tuple[tarfile.TarInfo, Path]] = []
            for membro in tf.getmembers():
                alvo = _validar_membro_tar(membro, destino_real, rotulo)
                if membro.isfile():
                    total_declarado += membro.size
                    if total_declarado > teto:
                        raise _recusa_sonda(
                            3,
                            "dependencia-sem-resposta",
                            rotulo,
                            f"conteúdo TAR excedeu o teto de {teto} bytes",
                        )
                alvos.append((membro, alvo))
            lidos = 0
            for membro, alvo in alvos:
                lidos = _gravar_membro_tar(
                    tf,
                    membro,
                    alvo,
                    destino_real=destino_real,
                    teto=teto,
                    lidos_ate_agora=lidos,
                    rotulo=rotulo,
                )
    except Recusa:
        raise
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise _recusa_sonda(
            3,
            "dependencia-sem-resposta",
            rotulo,
            f"falha ao validar ou extrair fluxo TAR do contêiner: {exc}",
        ) from exc
    return destino_real


def _executar_cmd_padrao(
    args: Sequence[str],
    env: Mapping[str, str],
    timeout_s: float,
) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            list(args),
            capture_output=True,
            text=True,
            env=dict(env),
            timeout=max(0.2, float(timeout_s)),
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as exc:
        raise _recusa_sonda(
            5,
            "tempo-esgotado",
            " ".join(args[:3]),
            f"tempo esgotado ao executar {args[0]}: {exc}",
        ) from exc
    except OSError as exc:
        raise _recusa_sonda(
            3,
            "morada-sem-resposta",
            args[0] if args else "cmd",
            f"falha ao executar comando somente-leitura {args[0] if args else ''}: {exc}",
        ) from exc


def _ler_exato(sock: socket.socket, total: int) -> bytes | None:
    buf = b""
    while len(buf) < total:
        bloco = sock.recv(total - len(buf))
        if not bloco:
            return None
        buf += bloco
    return buf


def sondar_daemon_unix(caminho_sock: str, timeout_s: float = 2.0) -> Mapping[str, Any] | None:
    """Envia quadro `saude` (versao=1) ao soquete AF_UNIX de daemon de host."""
    try:
        existe = Path(caminho_sock).exists()
    except PermissionError as exc:
        return {"ok": False, "erro": str(exc), "sem_permissao": True}
    if not existe:
        return None
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(max(0.1, float(timeout_s)))
    try:
        sock.connect(caminho_sock)
        payload = json.dumps({"versao": 1, "tipo": "saude"}).encode("utf-8")
        sock.sendall(struct.pack("!I", len(payload)) + payload)
        cab = _ler_exato(sock, _BYTES_CABECALHO_QUADRO)
        if cab is None:
            return {"ok": False, "erro": "conexao encerrada antes do cabecalho"}
        (tam,) = struct.unpack("!I", cab)
        if tam <= 0 or tam > _TAM_MAX_QUADRO_SAUDE:
            return {"ok": False, "erro": f"quadro de saude invalido: {tam} bytes"}
        corpo = _ler_exato(sock, tam)
        if corpo is None:
            return {"ok": False, "erro": "conexao encerrada antes do corpo"}
        dados = json.loads(corpo.decode("utf-8"))
        return dados if isinstance(dados, Mapping) else {"ok": False, "erro": "payload invalido"}
    except PermissionError as exc:
        return {"ok": False, "erro": str(exc), "sem_permissao": True}
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return {"ok": False, "erro": str(exc)}
    finally:
        sock.close()


def _extrair_sha_texto(valor: object) -> str:
    texto = str(valor or "").strip().rstrip("/")
    if not texto:
        return ""
    cand = os.path.basename(texto)
    return cand.lower() if _RE_SHA.fullmatch(cand) else ""


def _extrair_digest_imagem(image_id: str, repo_digests: Sequence[str]) -> str:
    for item in repo_digests:
        m = _RE_DIGEST.search(str(item))
        if m:
            return m.group(0).lower()
    m_id = _RE_DIGEST.search(str(image_id))
    if m_id:
        return m_id.group(0).lower()
    limpo = str(image_id or "").strip().lower()
    if limpo and _RE_SHA.fullmatch(limpo):
        return f"sha256:{limpo}"
    return limpo


def _saude_de_status(status: str, state_obj: Mapping[str, Any] | None = None) -> str | None:
    if isinstance(state_obj, Mapping):
        health = state_obj.get("Health")
        if isinstance(health, Mapping) and health.get("Status"):
            return str(health["Status"]).strip().lower()
    baixo = status.lower()
    for marca in ("healthy", "unhealthy", "starting"):
        if f"({marca})" in baixo:
            return marca
    return None


def _parse_systemctl_show(texto: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for linha in texto.splitlines():
        if "=" not in linha:
            continue
        chave, valor = linha.split("=", 1)
        out[chave.strip()] = valor.strip()
    return out


def _parse_list_units_saida(texto: str) -> list[dict[str, Any]]:
    stripped = texto.strip()
    if stripped.startswith("["):
        try:
            bruto = json.loads(stripped)
            if isinstance(bruto, list):
                return [
                    {
                        "unidade": str(u.get("unit") or ""),
                        "escopo": "user",
                        "load_state": str(u.get("load") or ""),
                        "active_state": str(u.get("active") or ""),
                        "sub_state": str(u.get("sub") or ""),
                        "ativo": str(u.get("active") or "") == "active",
                        "descricao": str(u.get("description") or ""),
                    }
                    for u in bruto
                    if isinstance(u, Mapping) and u.get("unit")
                ]
        except ValueError:
            pass
    units: list[dict[str, Any]] = []
    for linha in texto.splitlines():
        partes = linha.split(None, _MIN_COLUNAS_LIST_UNITS)
        if len(partes) < _MIN_COLUNAS_LIST_UNITS:
            continue
        nome, load, active, sub = partes[0], partes[1], partes[2], partes[3]
        desc = partes[_MIN_COLUNAS_LIST_UNITS] if len(partes) > _MIN_COLUNAS_LIST_UNITS else ""
        units.append(
            {
                "unidade": nome,
                "escopo": "user",
                "load_state": load,
                "active_state": active,
                "sub_state": sub,
                "ativo": active == "active",
                "descricao": desc,
            }
        )
    return units


class SondasHost:
    """Sondas locais somente-leitura para o estado servido no host."""

    def __init__(self, config: ConfigSondasHost | None = None) -> None:
        cfg = config or ConfigSondasHost()
        self._env = dict(os.environ if cfg.env is None else cfg.env)
        self._uid = cfg.uid
        self._docker_socket = (
            Path(cfg.docker_socket)
            if cfg.docker_socket is not None
            else derivar_docker_socket(self._env, uid=cfg.uid)
        )
        if cfg.release_raiz is not None:
            self._release_raiz = Path(cfg.release_raiz)
        else:
            raiz_env = (
                self._env.get("PF_RELEASE_RAIZ")
                or self._env.get("PLATAFIRMA_RELEASE_RAIZ")
                or "/opt/platafirma"
            ).strip()
            self._release_raiz = Path(raiz_env)
        self._executor_cmd = cfg.executor_cmd or _executar_cmd_padrao
        self._sonda_docker = cfg.sonda_docker
        self._sonda_docker_arquivo = cfg.sonda_docker_arquivo
        self._sonda_daemon = cfg.sonda_daemon or sondar_daemon_unix
        self._daemons_soquete = dict(_DAEMONS_SOQUETE_PADRAO)
        if cfg.daemons_soquete:
            self._daemons_soquete.update(cfg.daemons_soquete)

    def _get_docker(self, caminho: str, prazo_ms: int) -> Any:
        timeout_s = max(0.5, prazo_ms / 1000.0)
        if self._sonda_docker is not None:
            return self._sonda_docker(caminho, timeout_s)
        return http_get_docker_unix(self._docker_socket, caminho, timeout_s)

    def _imagens_por_id(
        self, prazo_ms: int
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        bruto = self._get_docker("/images/json", prazo_ms)
        if not isinstance(bruto, list):
            return [], {}
        lista: list[dict[str, Any]] = []
        por_id: dict[str, dict[str, Any]] = {}
        for img in bruto:
            if not isinstance(img, Mapping):
                continue
            img_id = str(img.get("Id") or "").strip()
            tags = [str(t) for t in (img.get("RepoTags") or []) if t and t != "<none>:<none>"]
            digests = [
                str(d) for d in (img.get("RepoDigests") or []) if d and "<none>" not in str(d)
            ]
            item = {
                "id": img_id,
                "digest": _extrair_digest_imagem(img_id, digests),
                "repo_tags": tags,
                "repo_digests": digests,
                "tamanho": img.get("Size"),
            }
            lista.append(item)
            if img_id:
                por_id[img_id] = item
        return lista, por_id

    def _normalizar_conteiner(
        self,
        bruto: Mapping[str, Any],
        imagens_por_id: Mapping[str, Mapping[str, Any]],
    ) -> dict[str, Any]:
        nomes_brutos = bruto.get("Names") or []
        if isinstance(nomes_brutos, list) and nomes_brutos:
            nome = str(nomes_brutos[0]).lstrip("/")
        else:
            nome = str(bruto.get("Name") or "").lstrip("/")

        cfg = bruto.get("Config") if isinstance(bruto.get("Config"), Mapping) else None
        labels = bruto.get("Labels")
        if not isinstance(labels, Mapping):
            labels = cfg.get("Labels") if cfg is not None else {}
        labels_dict = {str(k): str(v) for k, v in (labels or {}).items()}

        image_id = str(bruto.get("ImageID") or bruto.get("Image") or "").strip()
        if cfg is not None and cfg.get("Image"):
            imagem_ref = str(cfg["Image"]).strip()
            image_id = str(bruto.get("Image") or image_id).strip()
        else:
            imagem_ref = str(bruto.get("Image") or "").strip()

        img_info = imagens_por_id.get(image_id, {})
        repo_digests = list(img_info.get("repo_digests") or [])
        digest = str(img_info.get("digest") or _extrair_digest_imagem(image_id, repo_digests))

        state_obj = bruto.get("State") if isinstance(bruto.get("State"), Mapping) else None
        if state_obj is not None:
            estado = str(state_obj.get("Status") or "").strip().lower()
            status_txt = estado
        else:
            estado = str(bruto.get("State") or "").strip().lower()
            status_txt = str(bruto.get("Status") or "").strip()

        dados: dict[str, Any] = {
            "id": str(bruto.get("Id") or "").strip(),
            "nome": nome,
            "imagem": imagem_ref,
            "imagem_id": image_id,
            "digest": digest,
            "repo_digests": repo_digests,
            "estado": estado,
            "ativo": estado == "running",
            "status": status_txt,
            "criado_em": str(bruto.get("Created") or ""),
            "saude": _saude_de_status(status_txt, state_obj),
            "projeto": labels_dict.get("com.docker.compose.project", ""),
            "servico_compose": labels_dict.get("com.docker.compose.service", ""),
            "config_files": labels_dict.get("com.docker.compose.project.config_files", ""),
            "working_dir": labels_dict.get("com.docker.compose.project.working_dir", ""),
            "labels": labels_dict,
        }
        if cfg is not None:
            cmd_bruto = cfg.get("Cmd")
            dados["cmd"] = [str(a) for a in cmd_bruto] if isinstance(cmd_bruto, list) else []
            dados["env_gate"] = _filtrar_env_gate(cfg.get("Env"))
        return dados

    def digest_por_etiqueta(self, prazo_ms: int) -> dict[str, str]:
        """O digest de cada imagem local do host, pela etiqueta completa `repositorio:etiqueta`."""
        imagens, _ = self._imagens_por_id(prazo_ms)
        return {etiqueta: img["digest"] for img in imagens for etiqueta in img["repo_tags"]}

    def listar_conteineres(self, prazo_ms: int) -> list[dict[str, Any]]:
        """Lista todos os contêineres Docker do host em modo somente-leitura."""
        bruto = self._get_docker("/containers/json?all=1", prazo_ms)
        if not isinstance(bruto, list):
            return []
        try:
            _, imagens_por_id = self._imagens_por_id(prazo_ms)
        except Recusa:
            imagens_por_id = {}
        return [
            self._normalizar_conteiner(item, imagens_por_id)
            for item in bruto
            if isinstance(item, Mapping)
        ]

    def inspecionar_conteiner(self, id_ou_nome: str, prazo_ms: int) -> dict[str, Any] | None:
        """Inspeciona um contêiner específico via GET /containers/<id>/json."""
        alvo = _validar_segmento_seguro(id_ou_nome, id_ou_nome)
        bruto = self._get_docker(f"/containers/{quote(alvo, safe='')}/json", prazo_ms)
        if not isinstance(bruto, Mapping):
            return None
        try:
            _, imagens_por_id = self._imagens_por_id(prazo_ms)
        except Recusa:
            imagens_por_id = {}
        return self._normalizar_conteiner(bruto, imagens_por_id)

    def extrair_arquivo_conteiner(
        self,
        id_ou_nome: str,
        caminho_conteiner: str,
        destino: Path,
        prazo_ms: int,
        *,
        limite_bytes: int = _LIMITE_BYTES_ARQUIVO_DOCKER,
    ) -> Path:
        """Extrai arquivo ou diretório de um contêiner via GET /containers/<id>/archive."""
        alvo = _validar_segmento_seguro(id_ou_nome, id_ou_nome)
        caminho_ok = _validar_caminho_conteiner(caminho_conteiner)
        rota = f"/containers/{quote(alvo, safe='')}/archive?path={quote(caminho_ok, safe='/')}"
        timeout_s = max(0.5, prazo_ms / 1000.0)
        if self._sonda_docker_arquivo is not None:
            dados_tar = self._sonda_docker_arquivo(rota, timeout_s)
            if dados_tar is None:
                raise _recusa_sonda(
                    3,
                    "dependencia-sem-resposta",
                    f"{alvo}:{caminho_ok}",
                    f"caminho inexistente no contêiner ({alvo}:{caminho_ok})",
                )
        else:
            dados_tar = http_get_docker_unix_bytes(
                self._docker_socket,
                rota,
                timeout_s,
                limite_bytes=limite_bytes,
            )
        destino_real = extrair_tar_seguro(
            dados_tar,
            Path(destino),
            limite_bytes=limite_bytes,
            recebido=f"{alvo}:{caminho_ok}",
        )
        nome_base = Path(caminho_ok.rstrip("/")).name
        if nome_base:
            candidato = destino_real / nome_base
            if candidato.exists():
                return candidato
        return destino_real

    def inspecionar_gate_oauth2(self, id_ou_nome: str, prazo_ms: int) -> dict[str, Any] | None:
        """Retorna Cmd e variáveis sanitizadas de filtro de e-mail de um contêiner gate."""
        det = self.inspecionar_conteiner(id_ou_nome, prazo_ms)
        if det is None:
            return None
        return {
            "nome": det.get("nome", ""),
            "servico_compose": det.get("servico_compose", ""),
            "imagem": det.get("imagem", ""),
            "cmd": list(det.get("cmd") or []),
            "env_gate": dict(det.get("env_gate") or {}),
        }

    def sondar_daemons_leitor_escritor(
        self,
        nomes: Sequence[str] | None = None,
        *,
        prazo_ms: int = 2000,
    ) -> dict[str, dict[str, Any]]:
        """Sonda o quadro `saude` dos daemons de host leitor e escritor no soquete UNIX."""
        alvos = tuple(nomes) if nomes else ("leitor", "escritor")
        timeout_s = min(2.0, max(0.2, prazo_ms / 1000.0))
        saida: dict[str, dict[str, Any]] = {}
        for nome in alvos:
            unidade = f"{nome}.service"
            sock_path = self._daemons_soquete.get(unidade, "")
            if not sock_path:
                continue
            resp = self._sonda_daemon(sock_path, timeout_s)
            if resp is None:
                saida[nome] = {
                    "unidade": unidade,
                    "soquete": sock_path,
                    "disponivel": False,
                    "ok": False,
                    "sha_servido": "",
                    "erro": f"soquete ausente em {sock_path}",
                    "sem_permissao": False,
                }
                continue
            sha = _extrair_sha_texto(resp.get("sha")) or _extrair_sha_texto(resp.get("release"))
            saida[nome] = {
                "unidade": unidade,
                "soquete": sock_path,
                "disponivel": True,
                "ok": bool(resp.get("ok")),
                "sha_servido": sha,
                "release_bruta": str(resp.get("release") or ""),
                "erro": str(resp.get("erro") or ""),
                "sem_permissao": bool(resp.get("sem_permissao")),
            }
        return saida

    @staticmethod
    def _base_rastreador(env: Mapping[str, str]) -> str:
        bruta = (
            env.get("RASTREADOR_URL")
            or env.get("TAREFAS_BASE")
            or env.get("PF_RASTREADOR_BASE")
            or _RASTREADOR_BASE_PADRAO
        ).strip()
        base = bruta.rstrip("/")
        return base.removesuffix("/api") if base.endswith("/api") else base

    @staticmethod
    def _resposta_tem_item_id(rota: str, dados: Any) -> bool:
        if rota.startswith("/api/itens"):
            itens = (
                dados
                if isinstance(dados, list)
                else (dados.get("itens") if isinstance(dados, Mapping) else None)
            )
            return isinstance(itens, list) and any(
                isinstance(it, Mapping) and "id" in it for it in itens
            )
        if rota.startswith("/api/espera-dono") and isinstance(dados, Mapping):
            do_dono = dados.get("do_dono")
            com_cadeiras = dados.get("com_cadeiras")
            listas: list[Any] = []
            if isinstance(do_dono, Mapping):
                for chave_l in ("prontos_para_aposta", "em_homologacao", "regras_pendentes"):
                    listas.append(do_dono.get(chave_l))
            if isinstance(com_cadeiras, Mapping):
                listas.append(com_cadeiras.get("cards"))
            return any(
                isinstance(it, Mapping) and "id" in it
                for lista in listas
                if isinstance(lista, list)
                for it in lista
            )
        return False

    @classmethod
    def _sondar_uma_rota_rastreador(cls, base: str, rota: str, timeout_s: float) -> dict[str, Any]:
        url = f"{base}{rota}"
        inicio = time.monotonic()
        base_res = {
            "rota": rota,
            "url": url,
            "disponivel": False,
            "status": None,
            "latencia_ms": 0.0,
            "json_valido": False,
            "tem_item_id": False,
            "erro": "",
        }
        if urlparse(url).scheme not in {"http", "https"}:
            return {**base_res, "erro": f"esquema inválido em {url}"}
        req = Request(
            url,
            headers={"Accept": "application/json", "x-auth-request-preferred-username": "ti"},
            method="GET",
        )
        try:
            with urlopen(req, timeout=timeout_s) as resp:  # noqa: S310 -- loopback local validado
                status = int(resp.status)
                corpo = resp.read().decode("utf-8", "replace")
        except HTTPError as exc:
            lat = round((time.monotonic() - inicio) * 1000.0, 1)
            return {
                **base_res,
                "disponivel": True,
                "status": int(exc.code),
                "latencia_ms": lat,
                "erro": f"HTTP {exc.code}",
            }
        except (URLError, TimeoutError, OSError) as exc:
            lat = round((time.monotonic() - inicio) * 1000.0, 1)
            return {**base_res, "latencia_ms": lat, "erro": str(exc)}
        lat = round((time.monotonic() - inicio) * 1000.0, 1)
        try:
            dados = json.loads(corpo) if corpo.strip() else {}
        except ValueError as exc:
            return {
                **base_res,
                "disponivel": True,
                "status": status,
                "latencia_ms": lat,
                "erro": f"JSON inválido: {exc}",
            }
        return {
            **base_res,
            "disponivel": True,
            "status": status,
            "latencia_ms": lat,
            "json_valido": True,
            "tem_item_id": cls._resposta_tem_item_id(rota, dados),
        }

    def sondar_rotas_rastreador(
        self,
        rotas: Sequence[str] | None = None,
        *,
        prazo_ms: int = 5000,
    ) -> list[dict[str, Any]]:
        """Sonda com GET somente-leitura as rotas críticas da API do rastreador no host."""
        alvos = tuple(rotas) if rotas else _ROTAS_CRITICAS_RASTREADOR
        base = self._base_rastreador(self._env)
        restante_s = max(0.5, prazo_ms / 1000.0)
        timeout_rota = min(5.0, max(0.5, restante_s / max(1, len(alvos))))
        return [self._sondar_uma_rota_rastreador(base, rota, timeout_rota) for rota in alvos]

    @staticmethod
    def _erro_estrutura_projecao(
        dados: Any,
        caminho: Path,
        chaves_obrigatorias: Sequence[str],
    ) -> tuple[str, str]:
        if not isinstance(dados, dict):
            return "", f"raiz inválida em {caminho}"
        proc = dados.get("procedencia")
        versao = dados.get("versao_formato")
        if versao is None and isinstance(proc, Mapping):
            versao = proc.get("versao_formato")
        if isinstance(versao, bool) or versao != _VERSAO_FORMATO_PROJECAO:
            return "", f"versao_formato inválida ({versao!r}) em {caminho}"
        declarado = str(proc.get("digest") or "").strip() if isinstance(proc, Mapping) else ""
        if not declarado:
            return "", f"procedencia.digest ausente em {caminho}"
        faltando = [ch for ch in chaves_obrigatorias if ch not in dados]
        if faltando:
            return declarado, f"campos obrigatórios ausentes em {caminho}: {', '.join(faltando)}"
        return declarado, ""

    @classmethod
    def _validar_projecao_disco(
        cls,
        caminho: Path,
        *,
        chaves_obrigatorias: Sequence[str],
    ) -> tuple[bool, str, str]:
        if not caminho.is_file():
            return False, "", f"arquivo ausente em {caminho}"
        try:
            dados = json.loads(caminho.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return False, "", f"JSON ilegível em {caminho}: {exc}"
        declarado, erro_est = cls._erro_estrutura_projecao(dados, caminho, chaves_obrigatorias)
        if erro_est:
            return False, declarado, erro_est
        conteudo = {k: v for k, v in dados.items() if k not in ("versao_formato", "procedencia")}
        serializado = json.dumps(conteudo, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        calculado = hashlib.sha256(serializado.encode("utf-8")).hexdigest()
        if calculado != declarado:
            return (
                False,
                declarado,
                f"digest divergente em {caminho} (declarado {declarado[:12]}, calculado {calculado[:12]})",
            )
        return True, declarado, ""

    @staticmethod
    def _sondar_health_projecao(base: str, timeout_s: float) -> dict[str, Any]:
        url = f"{base}/health"
        res: dict[str, Any] = {
            "url": url,
            "disponivel": False,
            "status": None,
            "json_valido": False,
            "digest_servido": None,
            "erro": "",
        }
        if urlparse(url).scheme not in {"http", "https"}:
            return {**res, "erro": f"esquema inválido em {url}"}
        req = Request(
            url,
            headers={"Accept": "application/json", "x-auth-request-preferred-username": "ti"},
            method="GET",
        )
        try:
            with urlopen(req, timeout=timeout_s) as resp:  # noqa: S310 -- loopback local validado
                status = int(resp.status)
                corpo = resp.read().decode("utf-8", "replace")
        except HTTPError as exc:
            return {**res, "disponivel": True, "status": int(exc.code), "erro": f"HTTP {exc.code}"}
        except (URLError, TimeoutError, OSError) as exc:
            return {**res, "erro": str(exc)}
        try:
            dados = json.loads(corpo) if corpo.strip() else {}
        except ValueError as exc:
            return {**res, "disponivel": True, "status": status, "erro": f"JSON inválido: {exc}"}
        digest_bruto = dados.get("projecao_digest") if isinstance(dados, Mapping) else None
        digest_servido = str(digest_bruto).strip() if isinstance(digest_bruto, str) and digest_bruto.strip() else None
        return {
            **res,
            "disponivel": True,
            "status": status,
            "json_valido": True,
            "digest_servido": digest_servido,
        }

    def sondar_projecao_rastreador(self, *, prazo_ms: int = 5000) -> dict[str, Any]:
        """Confere rastreador.json e mapa-capacidades.json em disco e consulta /health do rastreador."""
        override = (self._env.get("PF_PROJECOES_DIR") or "").strip()
        proj_dir = Path(override) if override else (self._release_raiz / "projecoes")
        cur_dir = proj_dir / "current"
        arq_rast = cur_dir / "rastreador.json"
        arq_mapa = cur_dir / "mapa-capacidades.json"
        rast_ok, digest_disco, erro_rast = self._validar_projecao_disco(
            arq_rast,
            chaves_obrigatorias=("fluxos", "predicados_fechados"),
        )
        mapa_ok, digest_mapa, erro_mapa = self._validar_projecao_disco(
            arq_mapa,
            chaves_obrigatorias=("capacidades", "caminhos", "matriz", "notas_transversais"),
        )
        base = self._base_rastreador(self._env)
        timeout_s = min(5.0, max(0.5, prazo_ms / 1000.0))
        saude = self._sondar_health_projecao(base, timeout_s)
        return {
            **saude,
            "caminho_rastreador": str(arq_rast),
            "caminho_mapa": str(arq_mapa),
            "rastreador_integro": rast_ok,
            "erro_rastreador": erro_rast,
            "mapa_integro": mapa_ok,
            "erro_mapa": erro_mapa,
            "digest_disco": digest_disco,
            "digest_mapa_disco": digest_mapa,
        }

    def listar_units_usuario(self, prazo_ms: int) -> list[dict[str, Any]]:
        """Lista units de serviço do systemd de usuário em modo somente-leitura."""
        env_sd = derivar_ambiente_systemd(self._env, uid=self._uid)
        timeout_s = max(0.5, prazo_ms / 1000.0)
        rc, out, err = self._executor_cmd(
            [
                "systemctl",
                "--user",
                "list-units",
                "--type=service",
                "--all",
                "--no-pager",
                "--no-legend",
                "--plain",
                "--output=json",
            ],
            env_sd,
            timeout_s,
        )
        if rc != 0:
            raise _recusa_sonda(
                3,
                "morada-sem-resposta",
                "systemctl --user list-units",
                f"systemd de usuário indisponível: {(err or out).strip() or f'rc={rc}'}",
            )
        return _parse_list_units_saida(out)

    def _consultar_systemctl_escopos(
        self,
        args: Sequence[str],
        env_sd: Mapping[str, str],
        timeout_s: float,
        parse: Callable[[str, str], Any],
    ) -> Any:
        for escopo, prefixo in (("user", ["systemctl", "--user"]), ("system", ["systemctl"])):
            try:
                rc, out, _ = self._executor_cmd([*prefixo, *args], env_sd, timeout_s)
            except Recusa:
                if escopo == "user":
                    continue
                raise
            if rc != 0 or not out.strip():
                continue
            achado = parse(escopo, out)
            if achado is not None:
                return achado
        return None

    def _consultar_unit_systemctl(
        self, unidade: str, env_sd: Mapping[str, str], timeout_s: float
    ) -> dict[str, Any] | None:
        props_arg = f"--property={','.join(_PROPS_SYSTEMD)}"

        def _parse_show(escopo: str, out: str) -> dict[str, Any] | None:
            props = _parse_systemctl_show(out)
            load = props.get("LoadState", "")
            active = props.get("ActiveState", "")
            if load in ("", "not-found") and active in ("", "inactive"):
                return None
            return {
                "unidade": props.get("Id") or unidade,
                "escopo": escopo,
                "load_state": load,
                "active_state": active,
                "sub_state": props.get("SubState", ""),
                "ativo": active == "active",
                "fragment_path": props.get("FragmentPath", ""),
                "exec_start": props.get("ExecStart", ""),
                "main_pid": props.get("MainPID", ""),
                "unit_file_state": props.get("UnitFileState", ""),
            }

        return self._consultar_systemctl_escopos(
            ["show", unidade, props_arg], env_sd, timeout_s, _parse_show
        )

    def _consultar_unit_file_systemctl(
        self, unidade: str, env_sd: Mapping[str, str], timeout_s: float
    ) -> tuple[str, str] | None:
        def _parse_unit_files(escopo: str, out: str) -> tuple[str, str] | None:
            for linha in out.splitlines():
                partes = linha.split()
                if len(partes) >= _MIN_PARTES_SERVICO and partes[0] == unidade:
                    return escopo, partes[1]
            return None

        return self._consultar_systemctl_escopos(
            ["list-unit-files", "--no-pager", "--no-legend", "--plain", unidade],
            env_sd,
            timeout_s,
            _parse_unit_files,
        )

    def _consultar_unit_template_systemctl(
        self, unidade: str, env_sd: Mapping[str, str], timeout_s: float
    ) -> dict[str, Any] | None:
        unit_file = self._consultar_unit_file_systemctl(unidade, env_sd, timeout_s)
        unidade_soquete = f"{unidade.removesuffix('@.service')}.socket"
        dados_soquete = self._consultar_unit_systemctl(unidade_soquete, env_sd, timeout_s)
        if unit_file is None and dados_soquete is None:
            return None
        if unit_file is None or unit_file[1] in {"masked", "masked-runtime", "bad"}:
            return {
                "unidade": unidade,
                "unidade_soquete": unidade_soquete,
                "template": True,
                "escopo": (dados_soquete or {}).get("escopo")
                or (unit_file[0] if unit_file else "system"),
                "load_state": "masked" if unit_file is not None else "not-found",
                "active_state": "inactive",
                "sub_state": "dead",
                "ativo": False,
                "unit_file_state": unit_file[1] if unit_file is not None else "not-found",
            }
        if dados_soquete is None:
            return {
                "unidade": unidade,
                "unidade_soquete": unidade_soquete,
                "template": True,
                "escopo": unit_file[0],
                "load_state": "loaded",
                "active_state": "inactive",
                "sub_state": "dead",
                "ativo": False,
                "unit_file_state": unit_file[1],
            }
        return {
            "unidade": unidade,
            "unidade_soquete": dados_soquete.get("unidade") or unidade_soquete,
            "template": True,
            "escopo": dados_soquete.get("escopo") or unit_file[0],
            "load_state": dados_soquete.get("load_state", "loaded"),
            "active_state": dados_soquete.get("active_state", ""),
            "sub_state": dados_soquete.get("sub_state", ""),
            "ativo": bool(dados_soquete.get("ativo")),
            "fragment_path": dados_soquete.get("fragment_path", ""),
            "exec_start": dados_soquete.get("exec_start", ""),
            "main_pid": dados_soquete.get("main_pid", ""),
            "unit_file_state": unit_file[1],
        }

    def inspecionar_unit(
        self,
        nome: str,
        *,
        prazo_ms: int,
        soquete: str | None = None,
    ) -> dict[str, Any] | None:
        """Lê propriedades de uma unit systemd (`--user` e fallback sistema) sem mutação."""
        unidade = _validar_segmento_seguro(nome, nome)
        if "." not in unidade:
            unidade = f"{unidade}.service"
        env_sd = derivar_ambiente_systemd(self._env, uid=self._uid)
        timeout_s = max(0.5, prazo_ms / 1000.0)
        if unidade.endswith("@.service"):
            achado = self._consultar_unit_template_systemctl(unidade, env_sd, timeout_s)
        else:
            achado = self._consultar_unit_systemctl(unidade, env_sd, timeout_s)

        sock_alvo = soquete or self._daemons_soquete.get(unidade)
        if not sock_alvo:
            return achado
        resp = self._sonda_daemon(sock_alvo, min(2.0, timeout_s))
        if resp is None:
            return achado
        if achado is None:
            achado = {
                "unidade": unidade,
                "escopo": "system",
                "load_state": "loaded" if resp.get("ok") else "not-found",
                "active_state": "active" if resp.get("ok") else "inactive",
                "sub_state": "running" if resp.get("ok") else "dead",
                "ativo": bool(resp.get("ok")),
            }
        achado["soquete"] = sock_alvo
        achado["saude_soquete"] = dict(resp)
        sha_daemon = _extrair_sha_texto(resp.get("sha")) or _extrair_sha_texto(resp.get("release"))
        if sha_daemon:
            achado["sha_servido"] = sha_daemon
        return achado

    def _git_rev_parse(self, pasta: Path, prazo_ms: int) -> str:
        if not (pasta / ".git").exists() and not (pasta / "HEAD").is_file():
            return ""
        timeout_s = min(5.0, max(0.5, prazo_ms / 1000.0))
        rc, out, _ = self._executor_cmd(
            ["git", "-C", str(pasta), "rev-parse", "--verify", "HEAD"],
            self._env,
            timeout_s,
        )
        return out.strip().lower() if rc == 0 and _RE_SHA.fullmatch(out.strip()) else ""

    def _registrar_atalho_release(
        self,
        entrada: Path,
        nome: str,
        familia: str,
        prazo_ms: int,
    ) -> dict[str, Any] | None:
        try:
            real = entrada.resolve()
        except OSError:
            return None
        sha = _extrair_sha_texto(real.name)
        if not sha:
            try:
                sha = self._git_rev_parse(real, prazo_ms)
            except Recusa:
                sha = ""
        return {
            "nome": nome,
            "familia": familia,
            "atalho": str(entrada),
            "alvo_real": str(real),
            "sha": sha,
        }

    def ler_releases_servidas(self, prazo_ms: int) -> dict[str, dict[str, Any]]:
        """Lê alvos reais de `/opt/platafirma/current` e `*/current` sem chamar `ops`."""
        resultado: dict[str, dict[str, Any]] = {}
        current_dir = Path(
            (self._env.get("PLATAFIRMA_RELEASE") or "").strip()
            or str(self._release_raiz / "current")
        )
        if current_dir.is_dir():
            for entrada in sorted(current_dir.iterdir()):
                if entrada.name.startswith("."):
                    continue
                try:
                    real = entrada.resolve()
                except OSError:
                    continue
                fam = (
                    real.parent.name if real.parent.name.startswith("platafirma-") else entrada.name
                )
                reg = self._registrar_atalho_release(entrada, entrada.name, fam, prazo_ms)
                if reg is None:
                    continue
                resultado[entrada.name] = reg
                if fam != entrada.name:
                    resultado.setdefault(fam, reg)

        if self._release_raiz.is_dir():
            for entrada in sorted(self._release_raiz.iterdir()):
                if not entrada.is_dir() or entrada.name in ("current", "projecoes"):
                    continue
                cur = entrada / "current"
                if not cur.exists():
                    continue
                curta = entrada.name.removeprefix("platafirma-")
                reg = self._registrar_atalho_release(cur, curta, entrada.name, prazo_ms)
                if reg is None:
                    continue
                resultado.setdefault(entrada.name, reg)
                resultado.setdefault(curta, reg)
        return resultado

    def _retrato_host(self, prazo_ms: int) -> dict[str, Any]:
        erros: dict[str, str] = {}
        conteineres: list[dict[str, Any]] = []
        imagens: list[dict[str, Any]] = []
        units_usuario: list[dict[str, Any]] = []

        try:
            conteineres = self.listar_conteineres(prazo_ms)
        except Recusa as exc:
            erros["docker"] = exc.cura
        try:
            imagens, _ = self._imagens_por_id(prazo_ms)
        except Recusa as exc:
            erros.setdefault("docker", exc.cura)
        try:
            units_usuario = self.listar_units_usuario(prazo_ms)
        except Recusa as exc:
            erros["systemd_user"] = exc.cura

        releases = self.ler_releases_servidas(prazo_ms)
        if erros and not conteineres and not units_usuario and not releases:
            raise _recusa_sonda(
                3,
                "morada-sem-resposta",
                "host",
                "; ".join(f"{k}: {v}" for k, v in sorted(erros.items())),
            )
        return {
            "conteineres": conteineres,
            "imagens": imagens,
            "units_usuario": units_usuario,
            "releases": releases,
            "erros_parciais": erros,
        }

    def _ler_conteiner_alvo(self, slug: str, prazo_ms: int) -> dict[str, Any] | None:
        detalhe = self.inspecionar_conteiner(slug, prazo_ms)
        if detalhe is not None:
            return detalhe
        for c in self.listar_conteineres(prazo_ms):
            if c["nome"] == slug or c["id"].startswith(slug):
                return c
        return None

    def _ler_imagem_alvo(self, slug: str, prazo_ms: int) -> dict[str, Any] | None:
        imagens, _ = self._imagens_por_id(prazo_ms)
        for img in imagens:
            if (
                img["digest"] == slug
                or img["id"] == slug
                or img["id"].removeprefix("sha256:").startswith(slug)
                or slug in img["repo_tags"]
                or slug in img["repo_digests"]
            ):
                return img
        return None

    def _ler_stack_ou_servico(self, classe: str, slug: str, prazo_ms: int) -> dict[str, Any]:
        retrato = self._retrato_host(prazo_ms)
        if classe == "stack":
            conts = [
                c
                for c in retrato["conteineres"]
                if c["projeto"] == slug or c["nome"].startswith(f"{slug}-")
            ]
            rel = retrato["releases"].get(slug) or retrato["releases"].get(f"platafirma-{slug}")
            return {
                "stack": slug,
                "conteineres": conts,
                "units_usuario": retrato["units_usuario"],
                "release": rel,
                "erros_parciais": retrato["erros_parciais"],
            }
        partes = slug.split(":", 1)
        stack_nome, svc_nome = (
            (partes[0], partes[1]) if len(partes) == _MIN_PARTES_SERVICO else ("", slug)
        )
        conts = [
            c
            for c in retrato["conteineres"]
            if c["nome"] == svc_nome
            or c["servico_compose"] == svc_nome
            or (stack_nome and c["projeto"] == stack_nome and c["servico_compose"] == svc_nome)
        ]
        unit = self.inspecionar_unit(f"{svc_nome}.service", prazo_ms=prazo_ms)
        rel = (
            retrato["releases"].get(stack_nome)
            or retrato["releases"].get(f"platafirma-{stack_nome}")
            if stack_nome
            else None
        )
        return {
            "servico": slug,
            "stack": stack_nome,
            "nome": svc_nome,
            "conteineres": conts,
            "unidade": unit,
            "release": rel,
            "erros_parciais": retrato["erros_parciais"],
        }

    def _ler_por_classe(self, alvo: Any, prazo_ms: int) -> dict[str, Any] | None:
        classe = alvo.classe.strip()
        slug = alvo.endereco.strip() or (
            alvo.chave_canonica.split(":", 1)[1]
            if ":" in alvo.chave_canonica
            else alvo.chave_canonica
        )
        if classe != "host" or slug:
            slug = _validar_segmento_seguro(slug, alvo.chave_pedida)

        leitores: dict[str, Callable[[], dict[str, Any] | None]] = {
            "host": lambda: self._retrato_host(prazo_ms),
            "conteiner": lambda: self._ler_conteiner_alvo(slug, prazo_ms),
            "unidade": lambda: self.inspecionar_unit(slug, prazo_ms=prazo_ms),
            "unit": lambda: self.inspecionar_unit(slug, prazo_ms=prazo_ms),
            "release": lambda: (
                self.ler_releases_servidas(prazo_ms).get(slug.split(":", 1)[0])
                or self.ler_releases_servidas(prazo_ms).get(f"platafirma-{slug.split(':', 1)[0]}")
            ),
            "imagem": lambda: self._ler_imagem_alvo(slug, prazo_ms),
            "stack": lambda: self._ler_stack_ou_servico("stack", slug, prazo_ms),
            "servico": lambda: self._ler_stack_ou_servico("servico", slug, prazo_ms),
        }
        fn = leitores.get(classe)
        if fn is None:
            raise _recusa_sonda(
                1,
                "classe-inexistente",
                classe,
                f"classe '{classe}' não existe na sonda de host",
            )
        return fn()

    def ler_objeto(
        self,
        alvo: Any,
        seletor: Any,
        prazo_ms: int,
    ) -> ObjetoSonda:
        """Lê um objeto do estado servido no host sob o contrato `ler_objeto`."""
        del seletor
        _validar_segmento_seguro(alvo.chave_canonica, alvo.chave_pedida)
        dados_obj = self._ler_por_classe(alvo, prazo_ms)
        if dados_obj is None:
            raise _recusa_sonda(
                1,
                "alvo-inexistente",
                alvo.chave_pedida,
                f"alvo '{alvo.chave_pedida}' não encontrado no estado servido",
            )
        bruto = json.dumps(dados_obj, ensure_ascii=False, sort_keys=True).encode("utf-8")
        versao = hashlib.sha256(bruto).hexdigest()[:16]
        nome_arq = f"{alvo.chave_canonica.replace(':', '_')}.json"
        return ObjetoSonda(
            alvo=alvo,
            versao=versao,
            dados=bruto,
            nome_arquivo=nome_arq,
            total_bytes=len(bruto),
        )


_RE_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_HTTP_REDIR = 300
_MAX_LOGS_PDP = 3
_PORTA_PG_RAG_PADRAO = 5432
_PORTA_PG_SESSAO_PADRAO = 5437
_PG_CONNECT_TIMEOUT_S = 5
_PG_STATEMENT_TIMEOUT_MS_PADRAO = 15000
_PG_OPTIONS_RO = (
    f"-c default_transaction_read_only=on -c statement_timeout={_PG_STATEMENT_TIMEOUT_MS_PADRAO}"
)


def _pg_options_ro(prazo_s: float | None = None) -> str:
    timeout_ms = (
        max(1000, int(prazo_s * 1000))
        if prazo_s is not None
        else _PG_STATEMENT_TIMEOUT_MS_PADRAO
    )
    return f"-c default_transaction_read_only=on -c statement_timeout={timeout_ms}"

LINHA_DE_BASE_SESSAO_ORFA: Mapping[str, int] = {
    "acervo.evento_recuperacao": 3,
    "acervo.voto_humano": 0,
    "acervo.registro": 0,
    "acervo.log(sessao_id)": 64,
    "acervo.log(origem_sessao)": 0,
    "sessao.fita": 1,
}

TABELAS_SESSAO_ORFA: tuple[tuple[str, str, str], ...] = (
    (
        "acervo.evento_recuperacao",
        "rag",
        (
            "SELECT sessao_id::text, count(*) FROM acervo.evento_recuperacao "
            "WHERE sessao_id IS NOT NULL AND sessao_id::text != '' GROUP BY sessao_id"
        ),
    ),
    (
        "acervo.voto_humano",
        "rag",
        (
            "SELECT sessao_id::text, count(*) FROM acervo.voto_humano "
            "WHERE sessao_id IS NOT NULL AND sessao_id::text != '' GROUP BY sessao_id"
        ),
    ),
    (
        "acervo.registro",
        "rag",
        (
            "SELECT sessao_id::text, count(*) FROM acervo.registro "
            "WHERE sessao_id IS NOT NULL GROUP BY sessao_id"
        ),
    ),
    (
        "acervo.log(sessao_id)",
        "rag",
        (
            "SELECT sessao_id::text, count(*) FROM acervo.log "
            "WHERE sessao_id IS NOT NULL GROUP BY sessao_id"
        ),
    ),
    (
        "acervo.log(origem_sessao)",
        "rag",
        (
            "SELECT origem_sessao::text, count(*) FROM acervo.log "
            "WHERE origem_sessao IS NOT NULL GROUP BY origem_sessao"
        ),
    ),
    (
        "sessao.fita",
        "sessao",
        (
            "SELECT sessao_id::text, count(*) FROM sessao.fita "
            "WHERE sessao_id IS NOT NULL AND sessao_id != '' GROUP BY sessao_id"
        ),
    ),
)


def servidores_pdp_padrao(instancia_dir: str) -> tuple[dict[str, str], ...]:
    """Lista canônica dos servidores com ponto de obediência (PEP) no host."""
    return (
        {
            "nome": "porta",
            "tipo": "systemd",
            "esperado": "/opt/platafirma/current/core/acesso",
            "health_url": "http://127.0.0.1:8010/health",
            "log_dir": os.path.join(instancia_dir, "var", "log", "ops"),
            "unit": "porta.service",
        },
        {
            "nome": "wiki-mcp",
            "tipo": "compose",
            "esperado": "/opt/platafirma/current/core/acesso",
            "health_url": "http://127.0.0.1:8090/health",
            "log_dir": os.path.join(instancia_dir, "var", "log", "wiki-mcp"),
            "container": "plataforma-wiki-mcp-1",
            "container_pdp": "/opt/pf/politica-acesso",
        },
        {
            "nome": "rastreador-api",
            "tipo": "compose",
            "esperado": "/opt/platafirma/current/core/acesso",
            "health_url": "http://127.0.0.1:8120/health",
            "log_dir": "",
            "container": "rastreador-api",
            "container_pdp": "/app/politica-acesso",
        },
    )


def _resumo_pdp_dir(pdp_dir: str) -> str | None:
    """Calcula SHA-256 de `politica.yaml + \0 + sujeitos.yaml` num diretório."""
    raiz = Path(pdp_dir)
    arq_pol = raiz / "politica.yaml"
    arq_suj = raiz / "sujeitos.yaml"
    if not (arq_pol.is_file() and arq_suj.is_file()):
        return None
    try:
        digest = hashlib.sha256(arq_pol.read_bytes() + b"\0" + arq_suj.read_bytes()).hexdigest()
    except OSError:
        return None
    return digest


def _extrair_resumo_jsonl(arquivo: Path) -> str | None:
    if not arquivo.is_file():
        return None
    linhas = arquivo.read_text(encoding="utf-8", errors="replace").splitlines()
    for linha in reversed(linhas):
        if "pep_politica_carregada" not in linha:
            continue
        try:
            reg = json.loads(linha)
        except ValueError:
            continue
        res = str(reg.get("resumo") or "").strip()
        if _RE_SHA256.fullmatch(res):
            return res
    return None


def _resumo_pdp_auditoria(log_dir: str) -> str | None:
    """Procura o último evento `pep_politica_carregada` nos logs JSONL do serviço."""
    pasta = Path(log_dir) if log_dir else None
    if pasta is None or not pasta.is_dir():
        return None
    arquivos = sorted(pasta.glob("*.jsonl"), reverse=True)
    for arq in arquivos[:_MAX_LOGS_PDP]:
        achado = _extrair_resumo_jsonl(arq)
        if achado:
            return achado
    return None


def _sondar_pdp_health(url: str, timeout_s: float) -> tuple[bool, str | None, str]:
    try:
        with urlopen(url, timeout=timeout_s) as resp:
            status = getattr(resp, "status", _HTTP_OK)
            health_ok = _HTTP_OK <= status < _HTTP_REDIR
            hdr = (resp.headers.get("x-pf-pdp-resumo") or "").strip()
            if _RE_SHA256.fullmatch(hdr):
                return health_ok, hdr, "/health:x-pf-pdp-resumo"
            corpo = resp.read().decode("utf-8", errors="replace").strip()
            if corpo.startswith("{"):
                dados = json.loads(corpo)
                res = str(dados.get("pdp_resumo") or dados.get("resumo_pdp") or "").strip()
                if _RE_SHA256.fullmatch(res):
                    return health_ok, res, "/health:json"
            return health_ok, None, ""
    except (OSError, URLError, ValueError) as exc:
        return False, None, f"/health inacessivel ({exc})"


def _sondar_pdp_mount_container(
    container: str,
    container_pdp: str,
    socket_path: Path,
    timeout_s: float,
) -> tuple[str | None, str]:
    """Inspeciona o mount do contêiner via HTTP GET no soquete Docker, sem docker exec."""
    try:
        dados = http_get_docker_unix(
            socket_path,
            f"/containers/{quote(container, safe='')}/json",
            timeout_s,
        )
    except Recusa:
        return None, ""
    if not isinstance(dados, Mapping):
        return None, ""
    mounts = dados.get("Mounts")
    if not isinstance(mounts, list):
        return None, ""
    alvo_dest = container_pdp.rstrip("/")
    for mount in mounts:
        if not isinstance(mount, Mapping):
            continue
        dest = str(mount.get("Destination") or "").rstrip("/")
        src = str(mount.get("Source") or "").strip()
        if dest == alvo_dest and src:
            res = _resumo_pdp_dir(src)
            if res:
                return res, f"mount:{container}:{container_pdp}"
    return None, ""


def _sondar_pdp_proc_systemd(
    unit: str,
    esperado: str,
    env: Mapping[str, str],
    timeout_s: float,
) -> tuple[str | None, str]:
    env_sd = derivar_ambiente_systemd(env)
    try:
        rc, out, _ = _executar_cmd_padrao(
            ["systemctl", "--user", "show", unit, "-p", "MainPID", "--value"],
            env_sd,
            timeout_s,
        )
    except Recusa:
        return None, ""
    pid = out.strip()
    if rc == 0 and pid.isdigit() and int(pid) > 0:
        res = _resumo_pdp_dir(f"/proc/{pid}/root{esperado}")
        if res:
            return res, f"proc:{unit}"
    return None, ""


def _sondar_um_servidor_pdp(
    srv: Mapping[str, str],
    socket_path: Path,
    env: Mapping[str, str],
    timeout_s: float,
) -> dict[str, Any]:
    nome = srv["nome"]
    url = srv.get("health_url", "")
    health_ok = False
    if url:
        health_ok, resumo, fonte = _sondar_pdp_health(url, min(2.0, timeout_s))
        if resumo:
            return {"nome": nome, "esperado": srv["esperado"], "resumo": resumo, "fonte": fonte, "nao_olhado": False, "erro": ""}
        if not health_ok:
            return {"nome": nome, "esperado": srv["esperado"], "resumo": None, "fonte": fonte, "nao_olhado": True, "erro": fonte}

    res_log = _resumo_pdp_auditoria(srv.get("log_dir", ""))
    if res_log:
        return {"nome": nome, "esperado": srv["esperado"], "resumo": res_log, "fonte": "auditoria:pep_politica_carregada", "nao_olhado": False, "erro": ""}

    if health_ok and srv.get("tipo") == "compose" and srv.get("container") and srv.get("container_pdp"):
        res_m, fonte_m = _sondar_pdp_mount_container(srv["container"], srv["container_pdp"], socket_path, timeout_s)
        if res_m:
            return {"nome": nome, "esperado": srv["esperado"], "resumo": res_m, "fonte": fonte_m, "nao_olhado": False, "erro": ""}

    if health_ok and srv.get("tipo") == "systemd" and srv.get("unit"):
        res_p, fonte_p = _sondar_pdp_proc_systemd(srv["unit"], srv["esperado"], env, timeout_s)
        if res_p:
            return {"nome": nome, "esperado": srv["esperado"], "resumo": res_p, "fonte": fonte_p, "nao_olhado": False, "erro": ""}

    motivo = f"sem resumo exposto por {nome}"
    return {"nome": nome, "esperado": srv["esperado"], "resumo": None, "fonte": motivo, "nao_olhado": True, "erro": motivo}


def sondar_pdp_servidores(
    servidores_alvo: Sequence[str] | None = None,
    *,
    prazo_s: float = 15.0,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Sonda o resumo SHA-256 de `politica.yaml + \0 + sujeitos.yaml` nos PEPs em execução."""
    amb = dict(os.environ if env is None else env)
    current_link = (amb.get("PF_CURRENT_LINK") or amb.get("PLATAFIRMA_RELEASE") or "/opt/platafirma/current").strip()
    instancia_dir = (amb.get("PF_INSTANCIA_DIR") or amb.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa").strip()
    socket_path = derivar_docker_socket(amb)

    tag_current: str | None = None
    resumo_esperado: str | None = None
    erro_current = ""
    if os.path.exists(current_link):
        real_curr = os.path.realpath(current_link)
        tag_current = os.path.basename(real_curr)
        resumo_esperado = _resumo_pdp_dir(os.path.join(real_curr, "core", "acesso"))
        if not resumo_esperado:
            erro_current = f"politica.yaml ou sujeitos.yaml ilegivel em {real_curr}/core/acesso"
    else:
        erro_current = f"release em current nao encontrada em {current_link}"

    catalogo = servidores_pdp_padrao(instancia_dir)
    filtro = set(servidores_alvo) if servidores_alvo else None
    selecionados = [s for s in catalogo if filtro is None or s["nome"] in filtro]
    timeout_item = max(1.0, min(5.0, float(prazo_s) / max(1, len(selecionados))))
    limite_mono = time.monotonic() + max(0.5, float(prazo_s))

    resultados: list[dict[str, Any]] = []
    for srv in selecionados:
        if erro_current:
            resultados.append(
                {"nome": srv["nome"], "esperado": srv["esperado"], "resumo": None, "fonte": erro_current, "nao_olhado": True, "erro": erro_current}
            )
        else:
            restante = limite_mono - time.monotonic()
            if restante <= 0.0:
                resultados.append(
                    {
                        "nome": srv["nome"],
                        "esperado": srv["esperado"],
                        "resumo": None,
                        "fonte": "tempo-esgotado",
                        "nao_olhado": True,
                        "erro": "tempo esgotado ao sondar PDP",
                    }
                )
                continue
            resultados.append(
                _sondar_um_servidor_pdp(srv, socket_path, amb, min(timeout_item, max(0.2, restante)))
            )
    return {
        "tag_current": tag_current,
        "resumo_esperado": resumo_esperado,
        "erro_current": erro_current,
        "servidores": resultados,
    }


def _ler_segredo_interno(caminho: Path) -> str:
    if not caminho.is_file() or not os.access(caminho, os.R_OK):
        return ""
    return caminho.read_text(encoding="utf-8").strip()


_RE_PG_URI_SENHA = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@]+:)([^@\s/]+)(@)")
_RE_PG_CONNINFO_SENHA = re.compile(
    r"(\bpassword\s*=\s*)(?:'(?:\\.|[^'])*'|\"(?:\\.|[^\"])*\"|\S+)",
    re.IGNORECASE,
)


def _extrair_senhas_dsn(dsn: str) -> list[str]:
    """Extrai senhas embutidas em DSN Postgres (URI ou conninfo) para mascaramento."""
    achadas: list[str] = []
    try:
        parsed = urlparse(dsn)
    except ValueError:
        parsed = None
    if parsed is not None and parsed.password:
        achadas.extend((parsed.password, unquote(parsed.password)))
    if parsed is not None and "@" in parsed.netloc:
        userinfo = parsed.netloc.rsplit("@", 1)[0]
        if ":" in userinfo:
            raw_pwd = userinfo.split(":", 1)[1]
            achadas.extend((raw_pwd, unquote(raw_pwd)))

    for match in _RE_PG_CONNINFO_SENHA.finditer(dsn):
        bruto = match.group(0)[len(match.group(1)) :]
        if (bruto.startswith("'") and bruto.endswith("'")) or (bruto.startswith('"') and bruto.endswith('"')):
            interno = bruto[1:-1]
            achadas.extend((interno, re.sub(r"\\(.)", r"\1", interno)))
        else:
            achadas.append(bruto)

    return list(dict.fromkeys(s for s in achadas if s))


def _sanitizar_erro_pg(exc: Exception, senhas: Sequence[str]) -> str:
    texto = " ".join(str(exc).splitlines()).strip() or type(exc).__name__
    for senha in sorted((s for s in senhas if s), key=len, reverse=True):
        if senha in texto:
            texto = texto.replace(senha, "<oculto>")
    texto = _RE_PG_URI_SENHA.sub(r"\1<oculto>\3", texto)
    texto = _RE_PG_CONNINFO_SENHA.sub(r"\1<oculto>", texto)
    return texto[:240]


def _candidatos_conexao_pg(
    banco: str,
    env: Mapping[str, str],
    *,
    prazo_s: float | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    connect_timeout = max(1, min(_PG_CONNECT_TIMEOUT_S, int(prazo_s))) if prazo_s is not None else _PG_CONNECT_TIMEOUT_S
    pg_options = _pg_options_ro(prazo_s)
    instancia = Path((env.get("PF_INSTANCIA_DIR") or env.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa").strip())
    cofre = Path((env.get("SEG_SECRETS_DIR") or str(instancia / "segredos")).strip())
    if banco == "sessao":
        dsn_env = (env.get("SEG_SESSAO_PG_DSN") or "").strip()
        user_env = (env.get("SEG_SESSAO_PG_USER") or "").strip()
        pwd_env = (env.get("SEG_SESSAO_PG_PASSWORD") or "").strip()
        porta = int(env.get("SEG_SESSAO_PG_PORT") or env.get("SESSAO_PG_PORT") or _PORTA_PG_SESSAO_PADRAO)
        dbname = (env.get("SEG_SESSAO_PG_DB") or env.get("SESSAO_PG_DB") or "sessao").strip()
        pares_cofre = [
            ("sessao", cofre / "harness-sessao" / "SESSAO_PG_PASSWORD"),
            ("sessao_leitor", cofre / "harness-sessao" / "SESSAO_LEITOR_PASSWORD"),
        ]
    else:
        dsn_env = (env.get("SEG_RAG_PG_DSN") or "").strip()
        user_env = (env.get("SEG_RAG_PG_USER") or "").strip()
        pwd_env = (env.get("SEG_RAG_PG_PASSWORD") or "").strip()
        porta = int(env.get("SEG_RAG_PG_PORT") or _PORTA_PG_RAG_PADRAO)
        dbname = (env.get("SEG_RAG_PG_DB") or "rag_extractor").strip()
        pares_cofre = [
            ("analise_origem", cofre / "rag" / "ANALISE_ORIGEM_PASSWORD"),
            ("rag", cofre / "rag" / "POSTGRES_PASSWORD"),
        ]

    candidatos: list[dict[str, Any]] = []
    senhas: list[str] = []
    if dsn_env:
        senhas.extend(_extrair_senhas_dsn(dsn_env))
        candidatos.append({"conninfo": dsn_env, "connect_timeout": connect_timeout, "options": pg_options})
        return candidatos, senhas
    if user_env and pwd_env:
        senhas.append(pwd_env)
        candidatos.append(
            {"host": "127.0.0.1", "port": porta, "dbname": dbname, "user": user_env, "password": pwd_env, "connect_timeout": connect_timeout, "options": pg_options}
        )
        return candidatos, senhas
    for usr, arq in pares_cofre:
        if user_env and usr != user_env:
            continue
        senha = _ler_segredo_interno(arq)
        if not senha:
            continue
        senhas.append(senha)
        candidatos.append(
            {"host": "127.0.0.1", "port": porta, "dbname": dbname, "user": usr, "password": senha, "connect_timeout": connect_timeout, "options": pg_options}
        )
    return candidatos, senhas


def _abrir_conexao_ro(
    banco: str,
    env: Mapping[str, str],
    *,
    prazo_s: float | None = None,
) -> tuple[Any | None, list[str], str]:
    try:
        import psycopg
    except ImportError:
        return None, [], f"driver psycopg ausente para consultar banco '{banco}'"
    candidatos, senhas = _candidatos_conexao_pg(banco, env, prazo_s=prazo_s)
    if not candidatos:
        return None, senhas, f"credencial de leitura ausente para o banco '{banco}' no cofre ou ambiente"
    ultimo_erro = ""
    for kwargs in candidatos:
        try:
            conn = psycopg.connect(**kwargs)
            return conn, senhas, ""
        except Exception as exc:  # noqa: BLE001 — erro de conexão PG vira nao-olhado (saída 5)
            ultimo_erro = _sanitizar_erro_pg(exc, senhas)
    return None, senhas, f"falha ao conectar em '{banco}' via loopback: {ultimo_erro}"


def _consultar_grupos_orfaos(
    conn: Any,
    sql: str,
    sessoes_validas: set[str],
    senhas: Sequence[str],
) -> tuple[int, int, str]:
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            linhas = cur.fetchall()
    except Exception as exc:  # noqa: BLE001 — permissão negada ou falha SQL vira nao-olhado (saída 5)
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001, S110
            pass
        return 0, 0, _sanitizar_erro_pg(exc, senhas)
    total_com_sessao = 0
    total_orfaos = 0
    for sid_bruto, qtd_bruto in linhas:
        sid = str(sid_bruto or "").strip()
        qtd = int(qtd_bruto or 0)
        total_com_sessao += qtd
        if sid not in sessoes_validas:
            total_orfaos += qtd
    return total_com_sessao, total_orfaos, ""


def _base_sessao_orfa(nome: str) -> int:
    return LINHA_DE_BASE_SESSAO_ORFA.get(nome, 0)


def sondar_sessao_orfa(
    tabelas_alvo: Sequence[tuple[str, str, str]] | None = None,
    *,
    prazo_s: float = 15.0,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Conta `sessao_id` órfãos via `psycopg` somente-leitura em loopback, sem docker exec."""
    amb = dict(os.environ if env is None else env)
    tabelas = tuple(tabelas_alvo) if tabelas_alvo is not None else TABELAS_SESSAO_ORFA
    itens: list[dict[str, Any]] = []
    erros: list[tuple[str, str]] = []
    limite_mono = time.monotonic() + max(0.5, float(prazo_s))

    conn_sessao, senhas_sessao, err_sessao = _abrir_conexao_ro("sessao", amb, prazo_s=prazo_s)
    if conn_sessao is None:
        return {"itens": itens, "erros": [("(banco de sessao)", err_sessao)]}

    conn_rag: Any | None = None
    senhas_rag: list[str] = []
    err_rag = ""
    try:
        try:
            with conn_sessao.cursor() as cur:
                cur.execute("SELECT sessao_id::text FROM sessao.sessao WHERE sessao_id IS NOT NULL")
                sessoes_validas = {str(r[0]).strip() for r in cur.fetchall() if r and r[0]}
        except Exception as exc:  # noqa: BLE001 — erro ao ler sessao.sessao invalida toda a checagem
            return {"itens": itens, "erros": [("sessao.sessao", _sanitizar_erro_pg(exc, senhas_sessao))]}

        precisa_rag = any(banco == "rag" for _, banco, _ in tabelas)
        if precisa_rag:
            restante_rag = max(0.5, limite_mono - time.monotonic())
            conn_rag, senhas_rag, err_rag = _abrir_conexao_ro("rag", amb, prazo_s=restante_rag)

        for nome, banco, sql in tabelas:
            if time.monotonic() > limite_mono:
                erros.append((nome, "tempo esgotado ao consultar banco"))
                continue
            conn = conn_sessao if banco == "sessao" else conn_rag
            senhas = senhas_sessao if banco == "sessao" else senhas_rag
            if conn is None:
                erros.append((nome, err_rag or f"banco '{banco}' indisponivel"))
                continue
            total, orfaos, err_sql = _consultar_grupos_orfaos(conn, sql, sessoes_validas, senhas)
            if err_sql:
                erros.append((nome, err_sql))
                continue
            itens.append(
                {
                    "tabela": nome,
                    "base": _base_sessao_orfa(nome),
                    "total_com_sessao": total,
                    "total_orfaos": orfaos,
                }
            )
    finally:
        conn_sessao.close()
        if conn_rag is not None:
            conn_rag.close()

    return {"itens": itens, "erros": erros}
