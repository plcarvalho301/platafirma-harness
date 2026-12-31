"""predicados_acervo — `release conferir acervo`: confere a saúde e o contrato de `api:acervo`.

Substitui o acesso direto ao banco antigo do acervo pela leitura de `GET /health` e das
conferências via `ClienteAcervo`, confrontadas com o contrato OpenAPI publicado em
`platafirma-conhecimento/ofertas/api/acervo.yaml`. Indisponibilidade da API ou do
contrato devolve `Indeterminavel` (saída 5), nunca conforme.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import resultado

_HARNESS_DIR = Path(__file__).resolve().parents[3]
_LIB_DIR = _HARNESS_DIR / "lib"
if str(_LIB_DIR) not in sys.path:
    sys.path.insert(0, str(_LIB_DIR))

from acervo.cliente import ClienteAcervo, ErroAPI  # noqa: E402
from raizes import release, release_raiz  # noqa: E402

ROTAS_OBRIGATORIAS = (
    "/health",
    "/api/obras",
    "/api/tesauro/conceitos",
    "/api/tesauro/mudancas",
    "/api/tesauro/conferencias",
)


class Indeterminavel(Exception):
    """Dependência fora do ar ou contrato ilegível — a conferência não se declara conforme."""


def caminho_contrato_acervo(raiz_release: Path | None = None) -> Path | None:
    """Localiza `ofertas/api/acervo.yaml` na release vigente de `platafirma-conhecimento`."""
    override = (os.environ.get("PF_CONTRATO_ACERVO") or "").strip()
    if override:
        p = Path(override)
        return p if p.is_file() else None
    base = raiz_release or release()
    candidatos = (
        base / "conhecimento" / "ofertas" / "api" / "acervo.yaml",
        base / "platafirma-conhecimento" / "ofertas" / "api" / "acervo.yaml",
        release_raiz() / "platafirma-conhecimento" / "current" / "ofertas" / "api" / "acervo.yaml",
    )
    for cand in candidatos:
        if cand.is_file():
            return cand
    return None


def ler_contrato_publicado(raiz_release: Path | None = None) -> dict[str, Any]:
    """Lê o contrato OpenAPI publicado em `ofertas/api/acervo.yaml`."""
    arq = caminho_contrato_acervo(raiz_release)
    if arq is None:
        raise Indeterminavel("contrato ofertas/api/acervo.yaml não encontrado na release")
    try:
        import yaml  # noqa: PLC0415

        doc = yaml.safe_load(arq.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise Indeterminavel(f"contrato {arq} ilegível: {exc}") from exc
    if not isinstance(doc, Mapping) or not isinstance(doc.get("paths"), Mapping):
        raise Indeterminavel(f"contrato {arq} sem seção 'paths'")
    return dict(doc)


def avaliar_saude_e_contrato(
    cliente: ClienteAcervo | None = None,
    *,
    raiz_release: Path | None = None,
) -> tuple[list[tuple[str, resultado.Veredito]], list[str], dict[str, Any]]:
    """Confere `GET /health`, contrato OpenAPI publicado e conferências do tesauro."""
    cli = cliente if cliente is not None else ClienteAcervo()
    contrato = ler_contrato_publicado(raiz_release)
    try:
        saude_raw = cli.saude().dados
        confs_raw = cli.listar_conferencias().dados
    except ErroAPI as exc:
        raise Indeterminavel(f"api:acervo indisponível: {exc}") from exc

    saude = saude_raw if isinstance(saude_raw, Mapping) else {}
    paths = contrato.get("paths") if isinstance(contrato.get("paths"), Mapping) else {}
    faltando = [r for r in ROTAS_OBRIGATORIAS if r not in paths]

    versao_esquema = str(saude.get("versao_esquema") or "").strip()
    guarda_ok = bool(saude["guarda_ok"]) if "guarda_ok" in saude else bool((saude.get("guarda") or {}).get("ok"))
    ok_geral = bool(saude.get("ok"))

    itens: list[tuple[str, resultado.Veredito]] = []
    avisos: list[str] = []

    if ok_geral and guarda_ok and versao_esquema:
        itens.append(("saúde da api:acervo", resultado.conforme(desde=versao_esquema)))
    else:
        motivo = str(saude.get("motivo") or f"ok={ok_geral}, guarda_ok={guarda_ok}, esquema={versao_esquema or 'ausente'}")
        itens.append(("saúde da api:acervo", resultado.divergente(motivo)))

    versao_api = str((contrato.get("info") or {}).get("version") or "").strip() or None
    if faltando:
        itens.append(
            ("contrato publicado api:acervo", resultado.divergente(f"rotas ausentes: {', '.join(faltando)}", desde=versao_api))
        )
    else:
        itens.append(("contrato publicado api:acervo", resultado.conforme(desde=versao_api)))

    confs = confs_raw.get("itens") if isinstance(confs_raw, Mapping) else (confs_raw if isinstance(confs_raw, list) else [])
    bloq = [
        f"{c.get('regra') or c.get('slug')}={int(c.get('total') or 0)}"
        for c in (confs or ())
        if isinstance(c, Mapping) and c.get("bloqueante") and int(c.get("total") or 0) > 0
    ]
    if bloq:
        itens.append(("conferências bloqueantes do tesauro", resultado.divergente(", ".join(bloq))))
    else:
        itens.append(("conferências bloqueantes do tesauro", resultado.conforme()))

    av_total = sum(
        int(c.get("total") or 0)
        for c in (confs or ())
        if isinstance(c, Mapping) and not c.get("bloqueante")
    )
    if av_total:
        avisos.append(f"tesauro: {av_total} aviso(s) não bloqueante(s) nas conferências")

    detalhes = {
        "versao_esquema": versao_esquema,
        "guarda_ok": guarda_ok,
        "contrato_versao": versao_api,
        "rotas_declaradas": len(paths),
    }
    return itens, avisos, detalhes


def medir(cliente: ClienteAcervo | None = None, *, raiz_release: Path | None = None) -> tuple[list[tuple[str, resultado.Veredito]], list[str], list[str]]:
    """Mede saúde, contrato publicado e conferências da `api:acervo` sem abrir banco."""
    try:
        itens, avisos, _ = avaliar_saude_e_contrato(cliente, raiz_release=raiz_release)
        return itens, avisos, []
    except Indeterminavel as exc:
        return [("api:acervo", resultado.indeterminavel(str(exc)))], [], []


def conferir_acervo(
    alvo: str,
    sha_release: str,
    como_json: bool = False,
    *,
    cliente: ClienteAcervo | None = None,
    raiz_release: Path | None = None,
) -> int:
    """Emite o relatório de `release conferir acervo` apoiado em `api:acervo` e no contrato OpenAPI."""
    itens, avisos, pendencias = medir(cliente, raiz_release=raiz_release)
    extra = {"avisos": avisos, "pendencias": pendencias}
    return resultado.relatorio("acervo", alvo, itens, sha_release, como_json=como_json, extra=extra)
