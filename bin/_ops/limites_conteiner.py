"""Limites efetivos dos contêineres de pé (`ops ler instancia [<alvo>] --limites`).

Teto de memória e de processos vêm do cgroup do contêiner, as capacidades vêm do processo
principal em /proc e a rotação de log vem da configuração que o daemon aplicou ao criar o
contêiner. O valor declarado sai ao lado do lido no kernel. Só lê.
"""
from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

_LIB_DIR = Path(__file__).resolve().parents[2] / "lib"
if str(_LIB_DIR) not in sys.path:
    sys.path.insert(0, str(_LIB_DIR))

from cliente_io.recusa import Recusa, escrever

_PROC = Path("/proc")
_CGROUP = Path("/sys/fs/cgroup")
_TIMEOUT_DOCKER_S = 20
_MIB = 1 << 20
_SEM_TETO = "max"
_PREFIXO_CGROUP_V2 = "0::"

# Ordem dos bits em include/uapi/linux/capability.h.
_CAPACIDADES: tuple[str, ...] = (
    "CHOWN", "DAC_OVERRIDE", "DAC_READ_SEARCH", "FOWNER", "FSETID", "KILL", "SETGID", "SETUID",
    "SETPCAP", "LINUX_IMMUTABLE", "NET_BIND_SERVICE", "NET_BROADCAST", "NET_ADMIN", "NET_RAW",
    "IPC_LOCK", "IPC_OWNER", "SYS_MODULE", "SYS_RAWIO", "SYS_CHROOT", "SYS_PTRACE", "SYS_PACCT",
    "SYS_ADMIN", "SYS_BOOT", "SYS_NICE", "SYS_RESOURCE", "SYS_TIME", "SYS_TTY_CONFIG", "MKNOD",
    "LEASE", "AUDIT_WRITE", "AUDIT_CONTROL", "SETFCAP", "MAC_OVERRIDE", "MAC_ADMIN", "SYSLOG",
    "WAKE_ALARM", "BLOCK_SUSPEND", "AUDIT_READ", "PERFMON", "BPF", "CHECKPOINT_RESTORE",
)


class DaemonSemResposta(Exception):
    """O Docker não respondeu ou devolveu inspeção ilegível."""


@dataclass(frozen=True, slots=True)
class Teto:
    """Teto lido no cgroup, ao lado do declarado; `valor` nulo com `lido` quer dizer sem teto."""

    lido: bool
    valor: int | None
    declarado: int | None


@dataclass(frozen=True, slots=True)
class RotacaoLog:
    """Rotação aplicada pelo daemon; `rotaciona` nulo quando o driver guarda o log fora do host."""

    driver: str
    rotaciona: bool | None
    tamanho_maximo: str | None
    arquivos_maximo: str | None


@dataclass(frozen=True, slots=True)
class LimitesConteiner:
    """Limites efetivos de um contêiner de pé."""

    nome: str
    memoria_bytes: Teto
    processos: Teto
    capacidades_permitidas: tuple[str, ...] | None
    capacidades_em_uso: tuple[str, ...] | None
    log: RotacaoLog


def _inspecionar(nomes: Sequence[str]) -> list[dict[str, Any]]:
    try:
        proc = subprocess.run(
            ["docker", "inspect", "--type", "container", *nomes],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_TIMEOUT_DOCKER_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DaemonSemResposta(type(exc).__name__) from exc
    # Contêiner que saiu entre a lista e a inspeção dá código 1, com os outros na saída.
    if proc.returncode != 0 and "no such container" not in proc.stderr.lower():
        raise DaemonSemResposta(proc.stderr.strip() or f"docker inspect saiu {proc.returncode}")
    try:
        dados = json.loads(proc.stdout or "[]")
    except ValueError as exc:
        raise DaemonSemResposta("docker inspect devolveu JSON ilegível") from exc
    return [d for d in dados if isinstance(d, dict)]


def _pasta_cgroup(pid: int, identificador: str) -> Path | None:
    """Pasta do cgroup v2 do processo, só quando ela é mesmo a do contêiner."""
    try:
        linhas = (_PROC / str(pid) / "cgroup").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for linha in linhas:
        if linha.startswith(_PREFIXO_CGROUP_V2) and identificador and identificador in linha:
            return _CGROUP / linha.removeprefix(_PREFIXO_CGROUP_V2).lstrip("/")
    return None


def _ler_teto(pasta: Path | None, arquivo: str, declarado: object) -> Teto:
    decl = declarado if isinstance(declarado, int) and declarado > 0 else None
    if pasta is None:
        return Teto(lido=False, valor=None, declarado=decl)
    try:
        bruto = (pasta / arquivo).read_text(encoding="utf-8").strip()
        valor = None if bruto == _SEM_TETO else int(bruto)
    except (OSError, ValueError):
        return Teto(lido=False, valor=None, declarado=decl)
    return Teto(lido=True, valor=valor, declarado=decl)


def _nomes_capacidades(mascara: int) -> tuple[str, ...]:
    return tuple(
        _CAPACIDADES[bit] if bit < len(_CAPACIDADES) else f"BIT_{bit}"
        for bit in range(mascara.bit_length())
        if mascara >> bit & 1
    )


def _ler_capacidades(pid: int) -> dict[str, tuple[str, ...]]:
    """Máscaras `CapBnd` e `CapEff` do processo; vazio quando /proc não deixa ler."""
    try:
        linhas = (_PROC / str(pid) / "status").read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    achadas: dict[str, tuple[str, ...]] = {}
    for linha in linhas:
        campo, _, valor = linha.partition(":")
        if campo in ("CapBnd", "CapEff"):
            achadas[campo] = _nomes_capacidades(int(valor.strip(), 16))
    return achadas


def _rotacao(config: Mapping[str, Any]) -> RotacaoLog:
    driver = str(config.get("Type") or "")
    # Só as duas opções de rotação saem: as outras podem trazer credencial do driver.
    opcoes = config.get("Config") or {}
    tamanho, arquivos = opcoes.get("max-size"), opcoes.get("max-file")
    rotaciona: bool | None = None
    if driver == "json-file":
        rotaciona = bool(tamanho) and tamanho != "-1"
    elif driver == "local":
        rotaciona = True
    return RotacaoLog(driver, rotaciona, tamanho, arquivos)


def _limites(dados: Mapping[str, Any]) -> LimitesConteiner:
    host = dados.get("HostConfig") or {}
    pid = int((dados.get("State") or {}).get("Pid") or 0)
    pasta = _pasta_cgroup(pid, str(dados.get("Id") or "")) if pid else None
    # Sem o cgroup confirmado, o pid pode já ser de outro processo.
    caps = _ler_capacidades(pid) if pasta is not None else {}
    return LimitesConteiner(
        nome=str(dados.get("Name") or "").lstrip("/"),
        memoria_bytes=_ler_teto(pasta, "memory.max", host.get("Memory")),
        processos=_ler_teto(pasta, "pids.max", host.get("PidsLimit")),
        capacidades_permitidas=caps.get("CapBnd"),
        capacidades_em_uso=caps.get("CapEff"),
        log=_rotacao(host.get("LogConfig") or {}),
    )


def _texto_teto(teto: Teto, *, em_mib: bool = False) -> str:
    def formatar(valor: int | None) -> str:
        if valor is None:
            return "sem teto"
        return f"{valor / _MIB:.0f} MiB" if em_mib else str(valor)

    if not teto.lido:
        return f"não lido no kernel (declarado: {formatar(teto.declarado)})"
    if teto.valor != teto.declarado:
        return f"{formatar(teto.valor)} (declarado: {formatar(teto.declarado)})"
    return formatar(teto.valor)


def _texto_capacidades(nomes: tuple[str, ...] | None) -> str:
    if nomes is None:
        return "não lidas no kernel"
    return ", ".join(nomes) or "nenhuma"


def _texto_log(log: RotacaoLog) -> str:
    if log.rotaciona is None:
        return f"{log.driver or 'driver não informado'}, rotação fora do daemon"
    if not log.rotaciona:
        return f"{log.driver}, sem rotação"
    return f"{log.driver}, até {log.tamanho_maximo or 'padrão'} por arquivo, {log.arquivos_maximo or 'padrão'} arquivo(s)"


def _imprimir(itens: Sequence[LimitesConteiner]) -> None:
    if not itens:
        print("nenhum contêiner de pé")
    for item in itens:
        print(f"== {item.nome}")
        print(f"memória: {_texto_teto(item.memoria_bytes, em_mib=True)}")
        print(f"processos: {_texto_teto(item.processos)}")
        print(f"capacidades permitidas: {_texto_capacidades(item.capacidades_permitidas)}")
        print(f"capacidades em uso pelo processo principal: {_texto_capacidades(item.capacidades_em_uso)}")
        print(f"log: {_texto_log(item.log)}")


def main(argv: Sequence[str]) -> int:
    """Lê os contêineres nomeados em `argv`; `--json` troca o texto pelo objeto estruturado."""
    nomes = [a for a in argv if a != "--json"]
    try:
        itens = [_limites(d) for d in _inspecionar(nomes)] if nomes else []
    except DaemonSemResposta as exc:
        recusa = Recusa(
            saida=3,
            codigo="dependencia-sem-resposta",
            onde="ops ler instancia --limites",
            recebido=str(exc),
            fatos={"dependencia": "docker", "ato": "ler"},
        )
        return escrever(recusa, verbo="ops", ato="ler")
    if "--json" in argv:
        print(json.dumps({"conteineres": [asdict(i) for i in itens]}, ensure_ascii=False))
    else:
        _imprimir(itens)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
