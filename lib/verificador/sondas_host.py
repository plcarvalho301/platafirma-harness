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
import json
import os
import re
import socket
import struct
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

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

_DAEMONS_SOQUETE_PADRAO: Mapping[str, str] = {
    "leitor.service": "/run/platafirma/leitor/leitor.sock",
    "escritor.service": "/run/platafirma/escritor.sock",
}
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
        sock.connect(self._socket_path)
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
