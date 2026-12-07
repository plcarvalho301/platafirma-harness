"""agy_cli — resolvedor do binário ELF travado do Antigravity CLI (2026.4777.r7).

O `agy` é um executável ELF autônomo fora de npm e PyPI cujo `auto_updater.go`
tenta gravar na pasta do próprio binário mesmo com `AGY_CLI_DISABLE_AUTO_UPDATE=1`.
Por isso ele se trava em `registro/ferramentas/agy.lock.json` (versão e SHA-256)
e se instala sob `root:root` em modo `0555` fora do diretório pessoal da conta.

Ordem: `PF_AGY_BIN` (apenas substituição controlada com dublê) e depois o binário
travado da release, validando arquivo regular executável, dono `root` (uid 0),
ausência de bit de escrita no executável e no diretório pai, e SHA-256 idêntico
ao manifesto. Nunca cai para `~/.local/bin/agy` nem para o `PATH`.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import raizes

SAIDA_AGY_AUSENTE = 3
CODIGO_AGY_AUSENTE = "agy-ausente"
CAMINHO_MANIFESTO_RELATIVO = Path("registro") / "ferramentas" / "agy.lock.json"

_TAMANHO_BLOCO_HASH = 1024 * 1024
_MODO_ESCRITA = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
_RE_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_RE_VERSAO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SHA12_TAMANHO = 12
_UID_ROOT = 0


class AgyAusente(RuntimeError):
    """Binário travado do agy ausente, gravável ou divergente; quem chama sai 3."""


def _candidatos_manifesto(manifesto_path: Path | str | None = None) -> list[Path]:
    if manifesto_path is not None:
        return [Path(manifesto_path)]
    brutos: list[Path] = []
    env_harness = (os.environ.get("PF_HARNESS_DIR") or "").strip()
    if env_harness:
        brutos.append(Path(env_harness) / CAMINHO_MANIFESTO_RELATIVO)
    brutos.append(Path(__file__).resolve().parents[1] / CAMINHO_MANIFESTO_RELATIVO)
    brutos.append(raizes.release() / "harness" / CAMINHO_MANIFESTO_RELATIVO)
    vistos: set[Path] = set()
    ordenados: list[Path] = []
    for arq in brutos:
        if arq not in vistos:
            vistos.add(arq)
            ordenados.append(arq)
    return ordenados


def _validar_manifesto(doc: Any, origem: Path) -> dict[str, Any]:
    if not isinstance(doc, dict):
        raise AgyAusente(f"agy ausente: manifesto {origem} malformado (esperado objeto JSON)")
    versao_raw = doc.get("versao")
    sha256_raw = doc.get("sha256")
    if not isinstance(versao_raw, str) or not _RE_VERSAO.fullmatch(versao_raw.strip()):
        raise AgyAusente(f"agy ausente: campo 'versao' inválido ou ausente no manifesto {origem}")
    if not isinstance(sha256_raw, str) or not _RE_SHA256.fullmatch(sha256_raw.strip().lower()):
        raise AgyAusente(f"agy ausente: campo 'sha256' inválido ou ausente no manifesto {origem}")
    normalizado = dict(doc)
    normalizado["versao"] = versao_raw.strip()
    normalizado["sha256"] = sha256_raw.strip().lower()
    return normalizado


def ler_manifesto(manifesto_path: Path | str | None = None) -> dict[str, Any]:
    """Lê e valida `registro/ferramentas/agy.lock.json`."""
    candidatos = _candidatos_manifesto(manifesto_path)
    for arq in candidatos:
        try:
            bruto = arq.read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise AgyAusente(f"agy ausente: falha ao ler manifesto {arq}: {exc}") from exc
        try:
            doc = json.loads(bruto)
        except ValueError as exc:
            raise AgyAusente(f"agy ausente: manifesto {arq} malformado ({exc})") from exc
        return _validar_manifesto(doc, arq)
    caminhos = ", ".join(str(c) for c in candidatos)
    raise AgyAusente(f"agy ausente: manifesto {CAMINHO_MANIFESTO_RELATIVO} não encontrado ({caminhos})")


def _calcular_sha256(caminho: Path) -> str:
    digest = hashlib.sha256()
    try:
        with caminho.open("rb") as fh:
            while bloco := fh.read(_TAMANHO_BLOCO_HASH):
                digest.update(bloco)
    except OSError as exc:
        raise AgyAusente(f"agy ausente: falha ao ler executável {caminho} para SHA-256: {exc}") from exc
    return digest.hexdigest()


def _validar_diretorio_imutavel(diretorio: Path, rotulo: str) -> None:
    try:
        st = diretorio.stat()
    except OSError as exc:
        raise AgyAusente(f"agy ausente: falha ao inspecionar {rotulo} {diretorio}: {exc}") from exc
    if not stat.S_ISDIR(st.st_mode):
        raise AgyAusente(f"agy ausente: {rotulo} {diretorio} não é diretório")
    if st.st_uid != _UID_ROOT:
        raise AgyAusente(
            f"agy ausente: {rotulo} {diretorio} pertence a uid {st.st_uid}, exigido uid 0 (root)"
        )
    if st.st_mode & _MODO_ESCRITA:
        raise AgyAusente(
            f"agy ausente: {rotulo} {diretorio} possui permissão de escrita "
            f"(modo {stat.S_IMODE(st.st_mode):04o}, exigido 0555 sem escrita)"
        )


def _validar_executavel(candidato: Path, sha256_esperado: str) -> str:
    eh_atalho = candidato.is_symlink()
    if eh_atalho:
        _validar_diretorio_imutavel(candidato.parent, "diretório do atalho")
    try:
        caminho_real = candidato.resolve(strict=True)
        st = caminho_real.stat()
    except OSError as exc:
        raise AgyAusente(f"agy ausente: executável inválido ou atalho quebrado em {candidato}: {exc}") from exc

    if not stat.S_ISREG(st.st_mode):
        raise AgyAusente(f"agy ausente: {caminho_real} não é arquivo regular")
    if not (st.st_mode & stat.S_IXUSR) or not os.access(caminho_real, os.X_OK):
        raise AgyAusente(f"agy ausente: {caminho_real} não é executável")
    if st.st_uid != _UID_ROOT:
        raise AgyAusente(
            f"agy ausente: {caminho_real} pertence a uid {st.st_uid}, exigido uid 0 (root)"
        )
    if st.st_mode & _MODO_ESCRITA:
        raise AgyAusente(
            f"agy ausente: {caminho_real} possui permissão de escrita "
            f"(modo {stat.S_IMODE(st.st_mode):04o}, exigido 0555 sem escrita)"
        )

    _validar_diretorio_imutavel(caminho_real.parent, "diretório pai do executável")

    sha_medido = _calcular_sha256(caminho_real)
    if sha_medido != sha256_esperado:
        raise AgyAusente(
            f"agy ausente: SHA-256 divergente em {caminho_real} "
            f"(medido {sha_medido}, manifesto exige {sha256_esperado})"
        )
    return str(caminho_real)


def _candidatos_binario(manifesto: Mapping[str, Any]) -> list[Path]:
    versao = str(manifesto["versao"])
    sha12 = str(manifesto["sha256"])[:_SHA12_TAMANHO]
    brutos = [
        raizes.release() / "ferramentas" / "agy",
        raizes.release_raiz() / "ferramentas" / f"agy-{versao}-{sha12}" / "agy",
    ]
    vistos: set[Path] = set()
    ordenados: list[Path] = []
    for cand in brutos:
        if cand not in vistos:
            vistos.add(cand)
            ordenados.append(cand)
    return ordenados


def resolver(manifesto_path: Path | str | None = None) -> str:
    """Resolve e valida o caminho absoluto do binário `agy` travado.

    Aceita `PF_AGY_BIN` apenas para substituição controlada com dublê.
    Levanta `AgyAusente` (saída 3) se o manifesto ou o executável travado
    faltar, estiver fora de dono `root`, estiver gravável ou divergir do SHA-256.
    """
    sob = os.environ.get("PF_AGY_BIN", "").strip()
    if sob:
        return sob

    manifesto = ler_manifesto(manifesto_path)
    sha256_esperado = str(manifesto["sha256"])
    candidatos = _candidatos_binario(manifesto)

    for cand in candidatos:
        try:
            os.lstat(cand)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise AgyAusente(f"agy ausente: falha ao inspecionar {cand}: {exc}") from exc
        return _validar_executavel(cand, sha256_esperado)

    caminhos = " nem em ".join(str(c) for c in candidatos)
    raise AgyAusente(
        f"agy ausente: executável travado não encontrado em {caminhos} — "
        "instale sob root:root em modo 0555 conforme registro/ferramentas/agy.lock.json"
    )
