"""vedacao.py — predicado puro de superfícies vedadas e raízes de morada (stdlib pura)."""
from __future__ import annotations

import os
import posixpath
from pathlib import Path

_NOMES_SEGREDO = frozenset(
    {
        ".credentials.json",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "authorized_keys",
        ".netrc",
        ".pgpass",
        ".git-credentials",
        "sujeitos.yaml",
        "sujeitos.yml",
        "trilha.jsonl",
        "trilha-bruta.jsonl",
        "oplog.jsonl",
    }
)
_SUFIXOS_SEGREDO = frozenset({".key", ".pem", ".asc", ".kdbx"})
_SEGMENTOS_VEDADOS = frozenset({"segredos", "politica-acesso", "trilha-bruta"})
_PARES_VEDADOS = frozenset(
    {
        ("acesso", "politica.yaml"),
        ("acesso", "politica.yml"),
        ("acesso", "sujeitos.yaml"),
        ("acesso", "sujeitos.yml"),
        ("var", "trilha"),
        ("porta", "trilha"),
    }
)
_SUBS_INST_VEDADOS = ("segredos", "trilha", "var/trilha")
_MIN_SEG_SRV_DIRETO = 2
_MIN_SEG_SRV_VAR = 3


def _real(p: Path) -> Path:
    try:
        return p.resolve(strict=False)
    except OSError:
        return p


def bancada(bancada_dir: Path | None = None) -> Path | None:
    """Retorna a raiz da bancada declarada pela conta, ou None se não declarada."""
    if bancada_dir is not None:
        return Path(bancada_dir)
    env_b = (os.environ.get("PLATAFIRMA_BANCADA") or "").strip()
    if env_b:
        return Path(env_b)
    arq_env = (os.environ.get("PLATAFIRMA_ARQUIVO_BANCADA") or "").strip()
    arq = Path(arq_env) if arq_env else (Path.home() / ".config" / "platafirma" / "bancada")
    if arq.is_file():
        try:
            for ln in arq.read_text(encoding="utf-8").splitlines():
                s = ln.strip()
                if s and not s.startswith("#"):
                    return Path(s)
        except OSError:
            return None
    return None


def release_raiz(release_dir: Path | None = None) -> Path:
    """Retorna a raiz de releases servidas no host."""
    if release_dir is not None:
        return Path(release_dir)
    return Path(os.environ.get("PLATAFIRMA_RELEASE_RAIZ", "/opt/platafirma"))


def instancia_raiz(instancia: Path | None = None) -> Path:
    """Retorna a raiz da instância ativa no host."""
    if instancia is not None:
        return Path(instancia)
    return Path(os.environ.get("PLATAFIRMA_INSTANCIA", "/srv/platafirma/casa"))


def _pdp_raizes(pdp: Path | None = None, release_dir: Path | None = None) -> tuple[Path, ...]:
    cands: list[Path] = []
    if pdp is not None:
        cands.append(Path(pdp))
    env_pdp = (os.environ.get("PDP_DIR") or "").strip()
    if env_pdp:
        cands.append(Path(env_pdp))
    rel = release_raiz(release_dir)
    cands.append(rel / "current" / "politica-acesso")
    cands.append(rel / "current" / "core" / "acesso")
    unicas: list[Path] = []
    vistas: set[str] = set()
    for c in cands:
        for v in (c, _real(c)):
            s = str(v)
            if s not in vistas:
                vistas.add(s)
                unicas.append(v)
    return tuple(unicas)


def _normalizar_posix(bruto: str) -> str:
    return posixpath.normpath(bruto.replace("\\", "/"))


def _segmentos_norm(norm: str) -> tuple[str, ...]:
    return tuple(p for p in norm.split("/") if p and p != ".")


def _sob_posix(alvo: str, raiz: str) -> bool:
    r = raiz.rstrip("/")
    return alvo == r or alvo.startswith(r + "/")


def _eh_nome_ou_segmento_vedado(partes: tuple[str, ...], *, relativo: bool) -> bool:
    nome = partes[-1]
    nome_low = nome.lower()
    if nome_low.startswith(".env") or nome in _NOMES_SEGREDO or nome_low in _NOMES_SEGREDO:
        return True
    if any(nome_low.endswith(suf) for suf in _SUFIXOS_SEGREDO):
        return True
    partes_low = tuple(p.lower() for p in partes)
    if any(seg in _SEGMENTOS_VEDADOS or seg.startswith(".env") for seg in partes_low):
        return True
    if any((partes_low[i], partes_low[i + 1]) in _PARES_VEDADOS for i in range(len(partes_low) - 1)):
        return True
    return relativo and partes_low[0] == "trilha"


def _sob_raiz_vedada(
    norm: str,
    *,
    instancia: Path | None,
    pdp: Path | None,
    release_dir: Path | None,
) -> bool:
    inst = _normalizar_posix(str(instancia_raiz(instancia)))
    if any(_sob_posix(norm, f"{inst}/{sub}") for sub in _SUBS_INST_VEDADOS):
        return True
    if any(_sob_posix(norm, _normalizar_posix(str(r))) for r in _pdp_raizes(pdp=pdp, release_dir=release_dir)):
        return True
    if not _sob_posix(norm, "/srv/platafirma"):
        return False
    rel_srv = [p.lower() for p in norm[len("/srv/platafirma") :].split("/") if p]
    direto = len(rel_srv) >= _MIN_SEG_SRV_DIRETO and rel_srv[1] in ("segredos", "trilha")
    em_var = len(rel_srv) >= _MIN_SEG_SRV_VAR and (rel_srv[1], rel_srv[2]) == ("var", "trilha")
    return direto or em_var


def eh_segredo(
    caminho: str | Path,
    *,
    instancia: Path | None = None,
    pdp: Path | None = None,
    release_dir: Path | None = None,
) -> bool:
    """Predicado puro de superfícies vedadas (fail-closed, sem tocar no disco)."""
    bruto = str(caminho) if caminho is not None else ""
    if not bruto or not bruto.strip() or "\x00" in bruto:
        return True
    norm = _normalizar_posix(bruto)
    partes = _segmentos_norm(norm)
    if not partes:
        return norm != "/"
    relativo = not norm.startswith("/")
    if _eh_nome_ou_segmento_vedado(partes, relativo=relativo):
        return True
    return not relativo and _sob_raiz_vedada(
        norm, instancia=instancia, pdp=pdp, release_dir=release_dir
    )
