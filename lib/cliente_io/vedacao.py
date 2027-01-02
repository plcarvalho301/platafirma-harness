"""vedacao.py — predicado puro de superfícies vedadas e raízes de morada (stdlib pura)."""
from __future__ import annotations

import os
import posixpath
from dataclasses import dataclass
from pathlib import Path

_REPOS_CORE = frozenset({"core", "platafirma-core"})
_CAMINHO_ARMARIO = "deploy/armario-de-chaves.yaml"
_CAMINHO_CUSTODIA = "deploy/custodia-de-segredos.yaml"
_MIN_SEG_TRILHA_SRV = 4
_PAR_DEPLOY = 2


@dataclass(frozen=True, slots=True)
class RaizesVedacao:
    """Raízes opcionais de instância e release para checagem pura de caminhos."""

    instancia: Path | None = None
    release_dir: Path | None = None


@dataclass(frozen=True, slots=True)
class AlvoReservadoSeg:
    """Morada e chamada no verbo `seg` correspondentes a um caminho reservado."""

    morada: str
    chamada: str
    alvo: str = ""
    bancada: str = ""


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
    }
)
_SUFIXOS_SEGREDO = frozenset({".key", ".pem", ".asc", ".kdbx"})
_SEGMENTOS_VEDADOS = frozenset({"segredos"})
_PARES_VEDADOS: frozenset[tuple[str, str]] = frozenset()
_SUBS_INST_VEDADOS = ("segredos",)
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
    del relativo
    nome = partes[-1]
    nome_low = nome.lower()
    if nome_low.startswith(".env") or nome in _NOMES_SEGREDO or nome_low in _NOMES_SEGREDO:
        return True
    if any(nome_low.endswith(suf) for suf in _SUFIXOS_SEGREDO):
        return True
    partes_low = tuple(p.lower() for p in partes)
    if any(seg in _SEGMENTOS_VEDADOS or seg.startswith(".env") for seg in partes_low):
        return True
    return any((partes_low[i], partes_low[i + 1]) in _PARES_VEDADOS for i in range(len(partes_low) - 1))


def _sob_raiz_vedada(
    norm: str,
    *,
    instancia: Path | None,
    pdp: Path | None,
    release_dir: Path | None,
) -> bool:
    del pdp, release_dir
    inst = _normalizar_posix(str(instancia_raiz(instancia)))
    if any(_sob_posix(norm, f"{inst}/{sub}") for sub in _SUBS_INST_VEDADOS):
        return True
    if not _sob_posix(norm, "/srv/platafirma"):
        return False
    rel_srv = [p.lower() for p in norm[len("/srv/platafirma") :].split("/") if p]
    return len(rel_srv) >= _MIN_SEG_SRV_DIRETO and rel_srv[1] == "segredos"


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


def _eh_repo_core(repositorio: str | None) -> bool:
    return bool(repositorio and repositorio.strip().lower() in _REPOS_CORE)


def _eh_raiz_core(raiz: Path | None, release_dir: Path | None) -> bool:
    if raiz is None:
        return False
    norm = _normalizar_posix(str(_real(raiz)))
    partes = _segmentos_norm(norm)
    if not partes:
        return False
    env_core = (os.environ.get("PF_CORE_DIR") or "").strip()
    if env_core and _sob_posix(norm, _normalizar_posix(str(_real(Path(env_core))))):
        return True
    rel = _normalizar_posix(str(_real(release_raiz(release_dir))))
    if any(_sob_posix(norm, f"{rel}/{sub}") for sub in ("current/core", "core", "platafirma-core")):
        return True
    for idx, seg in enumerate(partes):
        if seg == "platafirma-core":
            return True
        if seg == "core" and idx > 0 and partes[idx - 1] in ("current", "platafirma"):
            return True
    return False


def _relativo_por_raizes_core(norm: str, *, raiz: Path | None, repositorio: str | None, release_dir: Path | None) -> str | None:
    candidatos: list[str] = []
    if raiz is not None and (_eh_repo_core(repositorio) or _eh_raiz_core(raiz, release_dir)):
        candidatos.extend(_normalizar_posix(str(c)) for c in (raiz, _real(raiz)))
    env_core = (os.environ.get("PF_CORE_DIR") or "").strip()
    if env_core:
        candidatos.append(_normalizar_posix(str(_real(Path(env_core)))))
    rel = _normalizar_posix(str(_real(release_raiz(release_dir))))
    candidatos.append(f"{rel}/current/core")
    for base in candidatos:
        if _sob_posix(norm, base):
            return norm[len(base) :].lstrip("/")
    for prefixo in (f"{rel}/platafirma-core/", f"{rel}/core/"):
        if norm.startswith(prefixo):
            _, _, depois = norm[len(prefixo) :].partition("/")
            return depois
    return None


def _relativo_por_segmentos_core(norm: str) -> str | None:
    partes = _segmentos_norm(norm)
    for idx, seg in enumerate(partes):
        if seg == "wt" and idx + _PAR_DEPLOY < len(partes) and partes[idx + 1] == "platafirma-core":
            return "/".join(partes[idx + 3 :])
        if seg == "platafirma-core":
            return "/".join(partes[idx + 1 :])
    return None


def _relativo_em_core(norm: str, *, raiz: Path | None, repositorio: str | None, release_dir: Path | None) -> str | None:
    if not norm.startswith("/"):
        if _eh_repo_core(repositorio) or _eh_raiz_core(raiz, release_dir):
            return norm.lstrip("./") if norm != "." else ""
        return None
    achado = _relativo_por_raizes_core(norm, raiz=raiz, repositorio=repositorio, release_dir=release_dir)
    if achado is not None:
        return achado
    return _relativo_por_segmentos_core(norm)


def _relativo_trilha_seg(norm: str, *, instancia: Path | None) -> str | None:
    if not norm.startswith("/"):
        limpo = norm.lstrip("./")
        if limpo == "var/log/seg":
            return ""
        if limpo.startswith("var/log/seg/"):
            return limpo[len("var/log/seg/") :]
        return None
    inst = _normalizar_posix(str(instancia_raiz(instancia)))
    base_seg = f"{inst}/var/log/seg"
    if _sob_posix(norm, base_seg):
        return norm[len(base_seg) :].lstrip("/")
    if _sob_posix(norm, "/srv/platafirma"):
        partes = [p for p in norm[len("/srv/platafirma") :].split("/") if p]
        if len(partes) >= _MIN_SEG_TRILHA_SRV and partes[1:_MIN_SEG_TRILHA_SRV] == ["var", "log", "seg"]:
            return "/".join(partes[_MIN_SEG_TRILHA_SRV:])
    return None


def _montar_alvo_seg(morada: str, *, alvo: str = "", bancada_card: str | None = None) -> AlvoReservadoSeg:
    card = (bancada_card or "").strip()
    partes = ["seg", "ler", morada]
    if alvo:
        partes.append(alvo)
    if card and morada != "trilha":
        partes.extend(["--bancada", card])
    return AlvoReservadoSeg(morada=morada, chamada=" ".join(partes), alvo=alvo, bancada=card if morada != "trilha" else "")


def _alvo_no_core(rel_core: str, *, bancada_card: str | None) -> AlvoReservadoSeg | None:
    if rel_core == _CAMINHO_ARMARIO:
        return _montar_alvo_seg("armario", bancada_card=bancada_card)
    if rel_core == _CAMINHO_CUSTODIA:
        return _montar_alvo_seg("custodia", bancada_card=bancada_card)
    if rel_core == "acesso":
        return _montar_alvo_seg("acesso", bancada_card=bancada_card)
    if rel_core.startswith("acesso/"):
        return _montar_alvo_seg("acesso", alvo=rel_core[len("acesso/") :], bancada_card=bancada_card)
    return None


def alvo_reservado_seg(
    caminho: str | Path,
    *,
    raiz: Path | None = None,
    repositorio: str | None = None,
    bancada_card: str | None = None,
    raizes: RaizesVedacao | None = None,
) -> AlvoReservadoSeg | None:
    """Reconhece artefatos reservados ao verbo `seg` e devolve a chamada equivalente."""
    bruto = str(caminho) if caminho is not None else ""
    if not bruto or not bruto.strip() or "\x00" in bruto:
        return None
    inst = raizes.instancia if raizes is not None else None
    rel_dir = raizes.release_dir if raizes is not None else None
    norm = _normalizar_posix(bruto)
    trilha = _relativo_trilha_seg(norm, instancia=inst)
    if trilha is not None:
        return _montar_alvo_seg("trilha", alvo=trilha)
    rel_core = _relativo_em_core(norm, raiz=raiz, repositorio=repositorio, release_dir=rel_dir)
    if rel_core is not None:
        no_core = _alvo_no_core(rel_core, bancada_card=bancada_card)
        if no_core is not None:
            return no_core
    partes = _segmentos_norm(norm)
    if len(partes) >= _PAR_DEPLOY and partes[-_PAR_DEPLOY:] == ("deploy", "armario-de-chaves.yaml"):
        return _montar_alvo_seg("armario", bancada_card=bancada_card)
    if len(partes) >= _PAR_DEPLOY and partes[-_PAR_DEPLOY:] == ("deploy", "custodia-de-segredos.yaml"):
        return _montar_alvo_seg("custodia", bancada_card=bancada_card)
    return None


def eh_reservado_seg(
    caminho: str | Path,
    *,
    raiz: Path | None = None,
    repositorio: str | None = None,
    raizes: RaizesVedacao | None = None,
) -> bool:
    """Indica se o caminho pertence aos artefatos reservados à leitura pelo verbo `seg`."""
    return alvo_reservado_seg(caminho, raiz=raiz, repositorio=repositorio, raizes=raizes) is not None
