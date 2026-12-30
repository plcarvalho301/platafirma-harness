"""agy_cli — onde mora o programa do Gemini (Antigravity CLI) que a casa chama.

O `agy` é um executável único, fora de npm e PyPI. A promoção o extrai do pacote declarado na
Olaria e o põe em `terceiros/agy/agy`, na árvore da release (`lib/terceiros.sh`). A versão e o
hash do programa extraído moram em `registro/ferramentas/agy.lock.json`.

O atualizador dele tenta regravar o próprio binário mesmo desligado por variável. Por isso o
programa só é aceito se ninguém puder escrever nele nem na pasta, se o dono não for a conta que o
roda (o dono poderia devolver a si a permissão de escrita) e se o hash bater com o da trava.

Ordem: `PF_AGY_BIN` (só para substituição controlada com dublê) e depois a árvore da release.
Nunca cai para `~/.local/bin/agy` nem para o `PATH`.
"""
from __future__ import annotations

import hashlib
import json
import os
import pwd
import re
import stat
from pathlib import Path
from typing import Any

import raizes

SAIDA_AGY_AUSENTE = 3
CODIGO_AGY_AUSENTE = "agy-ausente"
CAMINHO_MANIFESTO_RELATIVO = Path("registro") / "ferramentas" / "agy.lock.json"
CAMINHO_PROGRAMA_RELATIVO = Path("terceiros") / "agy" / "agy"
CONTA_QUE_RODA = "claudinho"

_TAMANHO_BLOCO_HASH = 1024 * 1024
_MODO_ESCRITA = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
_RE_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_RE_VERSAO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class AgyAusente(RuntimeError):
    """Programa do agy ausente, gravável ou divergente da trava; quem chama sai 3."""


def _arvores_do_harness() -> list[Path]:
    brutas: list[Path] = []
    env_harness = (os.environ.get("PF_HARNESS_DIR") or "").strip()
    if env_harness:
        brutas.append(Path(env_harness))
    brutas.append(Path(__file__).resolve().parents[1])
    brutas.append(raizes.release() / "harness")
    return list(dict.fromkeys(brutas))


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
    if manifesto_path is not None:
        candidatos = [Path(manifesto_path)]
    else:
        candidatos = [arvore / CAMINHO_MANIFESTO_RELATIVO for arvore in _arvores_do_harness()]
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


def _uid_da_conta_que_roda() -> int:
    try:
        return pwd.getpwnam(CONTA_QUE_RODA).pw_uid
    except KeyError as exc:
        raise AgyAusente(f"agy ausente: a conta {CONTA_QUE_RODA}, que roda o agente, não existe") from exc


def _exigir_imutavel(caminho: Path, st: os.stat_result) -> None:
    """Recusa o que a conta do agente poderia trocar: gravável, ou dela."""
    if st.st_uid == _uid_da_conta_que_roda():
        raise AgyAusente(f"agy ausente: {caminho} é da conta {CONTA_QUE_RODA}, que roda o agente e poderia trocá-lo")
    if st.st_mode & _MODO_ESCRITA:
        raise AgyAusente(
            f"agy ausente: {caminho} possui permissão de escrita (modo {stat.S_IMODE(st.st_mode):04o})"
        )


def _validar_executavel(programa: Path, sha256_esperado: str) -> str:
    try:
        real = programa.resolve(strict=True)
        st = real.stat()
        st_pasta = real.parent.stat()
    except OSError as exc:
        raise AgyAusente(f"agy ausente: falha ao inspecionar {programa}: {exc}") from exc
    if not stat.S_ISREG(st.st_mode) or not os.access(real, os.X_OK):
        raise AgyAusente(f"agy ausente: {real} não é arquivo executável")
    _exigir_imutavel(real, st)
    _exigir_imutavel(real.parent, st_pasta)
    sha_medido = _calcular_sha256(real)
    if sha_medido != sha256_esperado:
        raise AgyAusente(
            f"agy ausente: SHA-256 divergente em {real} (medido {sha_medido}, manifesto exige {sha256_esperado})"
        )
    return str(real)


def resolver(manifesto_path: Path | str | None = None) -> str:
    """Caminho absoluto do `agy` conferido contra a trava; levanta `AgyAusente` com o porquê."""
    sob = os.environ.get("PF_AGY_BIN", "").strip()
    if sob:
        return sob

    sha256_esperado = str(ler_manifesto(manifesto_path)["sha256"])
    candidatos = [arvore / CAMINHO_PROGRAMA_RELATIVO for arvore in _arvores_do_harness()]
    for programa in candidatos:
        if programa.exists():
            return _validar_executavel(programa, sha256_esperado)

    caminhos = " nem em ".join(str(c) for c in candidatos)
    raise AgyAusente(
        f"agy ausente: programa não encontrado em {caminhos} — quem o põe lá é a promoção de "
        "platafirma-harness, pela ficha dependencia-externa:storage.googleapis.com:antigravity-cli"
    )
