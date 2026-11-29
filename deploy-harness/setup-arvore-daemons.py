#!/usr/bin/env python3
"""Materializa e confere a árvore root:root imutável dos daemons leitor e escritor (DT #1388).

Uso:
  sudo python3 deploy-harness/setup-arvore-daemons.py [--harness-sha <sha>] [--core-sha <sha>]
  python3 deploy-harness/setup-arvore-daemons.py --check
  python3 deploy-harness/setup-arvore-daemons.py --verificar-ancestral <espelho.git> <sha>
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

_DAEMONS_RAIZ_PADRAO = "/opt/platafirma-daemons"
_SYSTEMD_DIR_PADRAO = "/etc/systemd/system"
_REMOTE_BASE_PADRAO = "https://github.com/plcarvalho301"
_TIMEOUT_GIT_S = 120
_TIMEOUT_UV_S = 300
_TIMEOUT_SYSCTL_S = 30

_CAMINHOS_OBRIGATORIOS_HARNESS = (
    "lib/escrita",
    "lib/leitura",
    "registro/escrita.yaml",
    "registro/vista-alcance.yaml",
)
_CAMINHOS_OBRIGATORIOS_CORE = ("acesso",)
_UNIDADES_DAEMONS = (
    "escritor.service",
    "leitor.service",
    "leitor-extrator@.service",
)


@dataclass(frozen=True)
class ConfigDaemons:
    """Raízes configuráveis da árvore root:root de daemons."""

    daemons_raiz: Path
    systemd_dir: Path
    remote_base: str
    git_bin: str = "git"
    check_sem_dono: bool = False


def _config_do_ambiente() -> ConfigDaemons:
    return ConfigDaemons(
        daemons_raiz=Path(os.environ.get("PF_DAEMONS_RAIZ") or _DAEMONS_RAIZ_PADRAO),
        systemd_dir=Path(os.environ.get("PF_SYSTEMD_DIR") or _SYSTEMD_DIR_PADRAO),
        remote_base=(os.environ.get("PF_DAEMONS_REMOTE_BASE") or _REMOTE_BASE_PADRAO).rstrip("/"),
        git_bin=os.environ.get("PF_GIT_BIN") or "git",
        check_sem_dono=(os.environ.get("PF_CHECK_SEM_DONO") == "1"),
    )


def _rodar(cmd: list[str], *, timeout_s: int, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, env=env, check=False)


def resolver_ref_main(espelho: Path, *, git_bin: str = "git") -> str | None:
    """Resolve a ref `main` autoritativa no espelho bare."""
    for ref in ("refs/remotes/origin/main", "refs/heads/main"):
        proc = _rodar([git_bin, "--git-dir", str(espelho), "rev-parse", "--verify", "-q", ref], timeout_s=_TIMEOUT_GIT_S)
        if proc.returncode == 0:
            return ref
    return None


def verificar_ancestral_main(espelho: Path, sha_in: str = "", *, git_bin: str = "git") -> tuple[int, str, str]:
    """Valida que `sha_in` existe no espelho e descende de `main`; devolve `(rc, sha_full, erro)`."""
    if not espelho.is_dir():
        return 4, "", f"espelho ausente: {espelho}"
    ref_main = resolver_ref_main(espelho, git_bin=git_bin)
    if not ref_main:
        return 4, "", f"espelho sem ref main: {espelho}"
    alvo = f"{sha_in}^{{commit}}" if sha_in else f"{ref_main}^{{commit}}"
    proc = _rodar([git_bin, "--git-dir", str(espelho), "rev-parse", "--verify", alvo], timeout_s=_TIMEOUT_GIT_S)
    if proc.returncode != 0:
        return 4, "", f"commit inexistente no espelho {espelho}: {sha_in or ref_main}"
    sha_full = proc.stdout.strip()
    if sha_in:
        anc = _rodar(
            [git_bin, "--git-dir", str(espelho), "merge-base", "--is-ancestor", sha_full, ref_main],
            timeout_s=_TIMEOUT_GIT_S,
        )
        if anc.returncode != 0:
            return 4, "", f"recusa: {sha_full[:7]} não descende de {ref_main} em {espelho}"
    return 0, sha_full, ""


def _eh_gravavel_por_nao_root(modo: int) -> bool:
    return bool(modo & (stat.S_IWGRP | stat.S_IWOTH))


def _checar_caminho_protegido(alvo: Path, rotulo: str, *, check_sem_dono: bool) -> list[str]:
    erros: list[str] = []
    if not alvo.exists():
        return [f"{rotulo} ausente: {alvo}"]
    st = alvo.stat()
    if not check_sem_dono and (st.st_uid != 0 or st.st_gid != 0):
        erros.append(f"{rotulo} ({alvo}): dono esperado root:root (0:0), encontrado {st.st_uid}:{st.st_gid}")
    modo = stat.S_IMODE(st.st_mode)
    if _eh_gravavel_por_nao_root(modo):
        erros.append(f"{rotulo} ({alvo}): modo {modo:o} permite escrita a grupo/outros")
    return erros


def _checar_unidade(cfg: ConfigDaemons, nome: str) -> list[str]:
    arq = cfg.systemd_dir / nome
    if arq.is_symlink():
        return [f"{arq}: unidade não pode ser symlink"]
    if not arq.is_file():
        return [f"{arq}: unidade não instalada"]
    texto = arq.read_text(encoding="utf-8", errors="replace")
    erros: list[str] = []
    raiz_cur = f"{cfg.daemons_raiz}/current"
    if f"Environment=PYTHONPATH={raiz_cur}/harness/lib" not in texto:
        erros.append(f"{arq}: PYTHONPATH não aponta para {raiz_cur}/harness/lib")
    if f"ExecStart={raiz_cur}/venv/harness/bin/python " not in texto:
        erros.append(f"{arq}: ExecStart não aponta para {raiz_cur}/venv/harness/bin/python")
    if nome == "escritor.service":
        if f"Environment=PF_PDP_DIR={raiz_cur}/core/acesso" not in texto:
            erros.append(f"{arq}: PF_PDP_DIR não aponta para {raiz_cur}/core/acesso")
        if f"Environment=PF_RELEASE_CURRENT={raiz_cur}" not in texto:
            erros.append(f"{arq}: PF_RELEASE_CURRENT não aponta para {raiz_cur}")
    return erros


def rodar_check(cfg: ConfigDaemons) -> int:
    """Confere sem root a árvore protegida e as unidades instaladas (0 conforme, 1 divergente)."""
    raiz = cfg.daemons_raiz
    alvos = (
        (raiz, "raiz da árvore de daemons"),
        (raiz / "current", "diretório current de daemons"),
        (raiz / "current" / "harness" / "lib" / "escrita", "lib/escrita"),
        (raiz / "current" / "harness" / "lib" / "leitura", "lib/leitura"),
        (raiz / "current" / "harness" / "registro" / "escrita.yaml", "registro/escrita.yaml"),
        (raiz / "current" / "harness" / "registro" / "vista-alcance.yaml", "registro/vista-alcance.yaml"),
        (raiz / "current" / "core" / "acesso", "core/acesso"),
        (raiz / "current" / "venv" / "harness" / "bin" / "python", "python do venv de daemons"),
    )
    erros: list[str] = []
    for alvo, rotulo in alvos:
        erros.extend(_checar_caminho_protegido(alvo, rotulo, check_sem_dono=cfg.check_sem_dono))
    for nome in _UNIDADES_DAEMONS:
        erros.extend(_checar_unidade(cfg, nome))
    if erros:
        for e in erros:
            sys.stdout.write(f"divergente: {e}\n")
        return 1
    sys.stdout.write(f"conforme: árvore root:root de daemons em {raiz}\n")
    return 0


def _chown_chmod_ro_root(raiz: Path) -> None:
    """Fixa dono root:root e retira todos os bits de escrita recursivamente."""
    for d, dirs, files in os.walk(raiz, topdown=False):
        dp = Path(d)
        for nome in (*files, *dirs):
            p = dp / nome
            os.lchown(p, 0, 0)
            if not p.is_symlink():
                st = p.stat()
                os.chmod(p, stat.S_IMODE(st.st_mode) & ~0o222)
    os.lchown(raiz, 0, 0)
    os.chmod(raiz, stat.S_IMODE(raiz.stat().st_mode) & ~0o222)


_MODO_DIR_TRAVESSIA = (
    stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH
)


def _garantir_dir_root(pasta: Path) -> None:
    pasta.mkdir(parents=True, exist_ok=True)
    os.chown(pasta, 0, 0)
    os.chmod(pasta, _MODO_DIR_TRAVESSIA)


def _trocar_link_root(alvo: str, link: Path) -> None:
    _garantir_dir_root(link.parent)
    fd, tmp_s = tempfile.mkstemp(prefix=f".{link.name}.", dir=str(link.parent))
    os.close(fd)
    tmp = Path(tmp_s)
    tmp.unlink()
    os.symlink(alvo, tmp)
    os.lchown(tmp, 0, 0)
    os.replace(tmp, link)


def _sincronizar_espelho_root(cfg: ConfigDaemons, repo: str, origem_override: str = "") -> Path:
    espelhos_dir = cfg.daemons_raiz / ".espelhos"
    _garantir_dir_root(espelhos_dir)
    esp = espelhos_dir / f"{repo}.git"
    url = origem_override or f"{cfg.remote_base}/{repo}.git"
    if not esp.is_dir():
        proc = _rodar([cfg.git_bin, "clone", "--bare", "--quiet", url, str(esp)], timeout_s=_TIMEOUT_GIT_S)
        if proc.returncode != 0:
            raise RuntimeError(f"clone do espelho {repo} falhou: {proc.stderr.strip()}")
    else:
        proc = _rodar(
            [cfg.git_bin, "--git-dir", str(esp), "fetch", "--quiet", url, "refs/heads/main:refs/heads/main"],
            timeout_s=_TIMEOUT_GIT_S,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"fetch do espelho {repo} falhou: {proc.stderr.strip()}")
    for d, dirs, files in os.walk(esp):
        os.lchown(d, 0, 0)
        for nome in (*dirs, *files):
            os.lchown(os.path.join(d, nome), 0, 0)
    return esp


def _materializar_arvore_root(cfg: ConfigDaemons, fam: str, esp: Path, sha: str) -> Path:
    pai = cfg.daemons_raiz / fam
    _garantir_dir_root(pai)
    dest = pai / sha
    if dest.is_dir():
        _chown_chmod_ro_root(dest)
        return dest
    tmp = Path(tempfile.mkdtemp(prefix=f".stage-{sha[:12]}.", dir=str(pai)))
    try:
        tar_arq = tmp / ".archive.tar"
        proc = _rodar(
            [cfg.git_bin, "--git-dir", str(esp), "archive", "--format=tar", "-o", str(tar_arq), sha],
            timeout_s=_TIMEOUT_GIT_S,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"git archive {fam}@{sha[:7]} falhou: {proc.stderr.strip()}")
        with tarfile.open(tar_arq, "r") as tf:
            tf.extractall(tmp, filter="data")
        tar_arq.unlink()
        _chown_chmod_ro_root(tmp)
        os.replace(tmp, dest)
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return dest


def _materializar_venv_root(cfg: ConfigDaemons, dir_h: Path, *, venv_origem: str = "") -> Path:
    lock = dir_h / "venvs" / "harness" / "uv.lock"
    if not lock.is_file():
        raise RuntimeError(f"lock ausente na árvore materializada: {lock}")
    chave = hashlib.sha256(lock.read_bytes()).hexdigest()[:12]
    pai = cfg.daemons_raiz / "venv"
    _garantir_dir_root(pai)
    dest = pai / f"harness-{chave}"
    if not dest.is_dir():
        tmp = Path(tempfile.mkdtemp(prefix=f".stage-venv-{chave}.", dir=str(pai)))
        try:
            uv_bin = shutil.which("uv")
            if venv_origem:
                shutil.copytree(venv_origem, tmp, symlinks=True, dirs_exist_ok=True)
            elif uv_bin:
                env_uv = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(tmp)}
                proc = _rodar(
                    [uv_bin, "sync", "--frozen", "--no-dev", "--project", str(lock.parent)],
                    timeout_s=_TIMEOUT_UV_S,
                    env=env_uv,
                )
                if proc.returncode != 0:
                    raise RuntimeError(f"uv sync falhou: {proc.stderr.strip()}")
            else:
                raise RuntimeError("uv ausente no PATH e --venv-origem não informado")
            _chown_chmod_ro_root(tmp)
            os.replace(tmp, dest)
        except Exception:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
    else:
        _chown_chmod_ro_root(dest)
    _trocar_link_root(f"../../venv/harness-{chave}", cfg.daemons_raiz / "current" / "venv" / "harness")
    return dest


def _instalar_unidades_daemons(cfg: ConfigDaemons, dir_h: Path) -> None:
    for nome in _UNIDADES_DAEMONS:
        src = dir_h / "deploy-harness" / nome
        dst = cfg.systemd_dir / nome
        if not src.is_file():
            raise RuntimeError(f"unidade ausente na revisão materializada: {src}")
        if dst.is_symlink():
            raise RuntimeError(f"destino {dst} é symlink — abortado")
        fd, tmp_s = tempfile.mkstemp(prefix=f".{nome}.", dir=str(cfg.systemd_dir))
        os.close(fd)
        tmp = Path(tmp_s)
        shutil.copyfile(src, tmp)
        os.chown(tmp, 0, 0)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dst)


def rodar_instalar(cfg: ConfigDaemons, *, harness_sha: str, core_sha: str, venv_origem: str) -> int:
    """Materializa a árvore root:root a partir de commits verificados de `main` e converge unidades."""
    if os.geteuid() != 0:
        sys.stderr.write(
            "setup-arvore-daemons.py: instalação exige execução como root (use sudo); "
            "para conferir sem root use --check\n"
        )
        return 4

    _garantir_dir_root(cfg.daemons_raiz)

    esp_h = _sincronizar_espelho_root(cfg, "platafirma-harness", os.environ.get("PF_DAEMONS_ORIGEM_HARNESS", ""))
    esp_c = _sincronizar_espelho_root(cfg, "platafirma-core", os.environ.get("PF_DAEMONS_ORIGEM_CORE", ""))

    rc_h, sha_h, err_h = verificar_ancestral_main(esp_h, harness_sha, git_bin=cfg.git_bin)
    if rc_h != 0:
        sys.stderr.write(f"setup-arvore-daemons.py: {err_h}\n")
        return rc_h
    rc_c, sha_c, err_c = verificar_ancestral_main(esp_c, core_sha, git_bin=cfg.git_bin)
    if rc_c != 0:
        sys.stderr.write(f"setup-arvore-daemons.py: {err_c}\n")
        return rc_c

    dir_h = _materializar_arvore_root(cfg, "harness", esp_h, sha_h)
    dir_c = _materializar_arvore_root(cfg, "core", esp_c, sha_c)

    for rel in _CAMINHOS_OBRIGATORIOS_HARNESS:
        if not (dir_h / rel).exists():
            sys.stderr.write(f"setup-arvore-daemons.py: artefato obrigatório ausente: {dir_h / rel}\n")
            return 3
    for rel in _CAMINHOS_OBRIGATORIOS_CORE:
        if not (dir_c / rel).exists():
            sys.stderr.write(f"setup-arvore-daemons.py: artefato obrigatório ausente: {dir_c / rel}\n")
            return 3

    _trocar_link_root(f"../harness/{sha_h}", cfg.daemons_raiz / "current" / "harness")
    _trocar_link_root(f"../core/{sha_c}", cfg.daemons_raiz / "current" / "core")
    _materializar_venv_root(cfg, dir_h, venv_origem=venv_origem)
    _instalar_unidades_daemons(cfg, dir_h)

    if shutil.which("systemctl"):
        _rodar(["systemctl", "daemon-reload"], timeout_s=_TIMEOUT_SYSCTL_S)
        _rodar(["systemctl", "try-restart", "escritor.service", "leitor.service"], timeout_s=_TIMEOUT_SYSCTL_S)

    sys.stdout.write(
        f"instalado: árvore root:root de daemons em {cfg.daemons_raiz} "
        f"(harness={sha_h[:7]} core={sha_c[:7]})\n"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="setup-arvore-daemons.py")
    parser.add_argument("--check", action="store_true", help="Confere sem root a árvore e as unidades")
    parser.add_argument("--verificar-ancestral", nargs=2, metavar=("ESPELHO", "SHA"))
    parser.add_argument("--harness-sha", default="")
    parser.add_argument("--core-sha", default="")
    parser.add_argument("--venv-origem", default="")
    ns = parser.parse_args(argv)

    cfg = _config_do_ambiente()
    if ns.verificar_ancestral:
        rc, sha_full, err = verificar_ancestral_main(
            Path(ns.verificar_ancestral[0]), ns.verificar_ancestral[1], git_bin=cfg.git_bin
        )
        if rc != 0:
            sys.stderr.write(f"setup-arvore-daemons.py: {err}\n")
            return rc
        sys.stdout.write(sha_full + "\n")
        return 0
    if ns.check:
        return rodar_check(cfg)
    return rodar_instalar(cfg, harness_sha=ns.harness_sha, core_sha=ns.core_sha, venv_origem=ns.venv_origem)


if __name__ == "__main__":
    raise SystemExit(main())
