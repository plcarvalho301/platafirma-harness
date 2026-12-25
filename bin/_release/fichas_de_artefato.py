"""Atualiza o `digest` das fichas de `artefato` que moram na release a partir dos bytes no host."""
from __future__ import annotations

import hashlib
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from fichas_de_imagem import ClienteDeFichas

CLASSE_ARTEFATO = "artefato"
ONDE_MORA_RELEASE = "release"
REGISTRO_PADRAO = Path(__file__).resolve().parents[2] / "registro" / "artefatos-da-release.yaml"
_HTTP_OK = 200
_BLOCO_LEITURA = 65536
_PREFIXO_ARTEFATO = "artefato:"
_SEPARADOR_ORIGEM = "@"


class ErroFichasDeArtefato(RuntimeError):
    """Falha ao ler o registro ou atualizar fichas de artefato na Olaria."""


@dataclass(frozen=True)
class OrigemDeArtefato:
    """Ligação declarada entre uma ficha `artefato:*` e o arquivo servido na release."""

    chave: str
    repo: str
    caminho: str


@dataclass(frozen=True)
class AcertoDeArtefatos:
    """Resultado do acerto de digest nas fichas de artefato da release."""

    trocadas: tuple[str, ...] = ()
    inalteradas: tuple[str, ...] = ()
    avisos: tuple[str, ...] = ()


def carregar_origens(caminho_registro: Path | None = None) -> list[OrigemDeArtefato]:
    """Lê `registro/artefatos-da-release.yaml` e valida cada entrada `chave -> repo@caminho`."""
    caminho = caminho_registro or REGISTRO_PADRAO
    try:
        bruto = caminho.read_text(encoding="utf-8")
    except OSError as exc:
        raise ErroFichasDeArtefato(f"fichas de artefato: registro ilegível em {caminho}: {exc}") from exc
    try:
        doc = yaml.safe_load(bruto)
    except yaml.YAMLError as exc:
        raise ErroFichasDeArtefato(f"fichas de artefato: YAML inválido em {caminho}: {exc}") from exc
    mapa = doc.get("artefatos") if isinstance(doc, Mapping) else None
    if not isinstance(mapa, Mapping):
        raise ErroFichasDeArtefato(f"fichas de artefato: bloco 'artefatos' ausente em {caminho}")

    origens: list[OrigemDeArtefato] = []
    for chave_raw, destino_raw in sorted(mapa.items()):
        chave = str(chave_raw or "").strip()
        destino = str(destino_raw or "").strip()
        repo, sep, rel = destino.partition(_SEPARADOR_ORIGEM)
        partes_rel = Path(rel).parts if rel else ()
        if (
            not chave.startswith(_PREFIXO_ARTEFATO)
            or sep != _SEPARADOR_ORIGEM
            or not repo
            or "/" in repo
            or repo in {".", ".."}
            or not rel
            or rel.startswith("/")
            or ".." in partes_rel
        ):
            raise ErroFichasDeArtefato(
                f"fichas de artefato: entrada inválida em {caminho}: {chave!r} -> {destino!r}"
            )
        origens.append(OrigemDeArtefato(chave=chave, repo=repo, caminho=rel))
    return origens


def medir_digest_arquivo(caminho: Path) -> str:
    """Calcula o SHA-256 dos bytes do arquivo no formato `sha256:<64 hex>`."""
    digest = hashlib.sha256()
    with caminho.open("rb") as arquivo:
        for bloco in iter(lambda: arquivo.read(_BLOCO_LEITURA), b""):
            digest.update(bloco)
    return f"sha256:{digest.hexdigest()}"


def _enviar(cli: ClienteDeFichas, rota: str, corpo: Mapping[str, Any]) -> dict[str, Any]:
    status, resposta = cli.post(rota, corpo, pedido="" if rota == "/ler" else cli.novo_pedido())
    if status != _HTTP_OK:
        detalhe = resposta.get("erros") or resposta.get("erro") or resposta.get("estado") or ""
        raise ErroFichasDeArtefato(f"fichas de artefato: {rota} recusado (status {status}): {str(detalhe)[:300]}")
    return resposta


def _ler_fichas(cli: ClienteDeFichas) -> dict[str, dict[str, Any]]:
    resposta = _enviar(cli, "/ler", {"classe": CLASSE_ARTEFATO, "fichas": True})
    try:
        doc = yaml.safe_load(str(resposta.get("yaml") or ""))
    except yaml.YAMLError as exc:
        raise ErroFichasDeArtefato(f"fichas de artefato: YAML ilegível da Olaria: {exc}") from exc
    fichas = doc.get("fichas") if isinstance(doc, Mapping) else None
    return {str(f["chave"]): dict(f) for f in fichas or () if isinstance(f, Mapping) and f.get("chave")}


def _mora_na_release(ficha: Mapping[str, Any]) -> bool:
    bruto = (ficha.get("dados") or {}).get("onde-mora")
    if isinstance(bruto, list):
        return any(str(item or "").strip().lower() == ONDE_MORA_RELEASE for item in bruto)
    return str(bruto or "").strip().lower() == ONDE_MORA_RELEASE


def _digest_da_ficha(ficha: Mapping[str, Any]) -> str:
    bruto = (ficha.get("dados") or {}).get("digest")
    if isinstance(bruto, list):
        bruto = bruto[0] if bruto else ""
    return str(bruto or "").strip().lower()


def _yaml_de(fichas: list[dict[str, Any]]) -> str:
    return yaml.safe_dump({"fichas": fichas}, sort_keys=False, allow_unicode=True)


def _trocar_digest(cli: ClienteDeFichas, ficha: Mapping[str, Any], digest: str) -> None:
    chave = str(ficha["chave"])
    nova: dict[str, Any] = {
        "classe": CLASSE_ARTEFATO,
        "chave": chave,
        "dados": {**(ficha.get("dados") or {}), "digest": digest},
    }
    ligacoes = ficha.get("ligacoes")
    if isinstance(ligacoes, Mapping) and ligacoes:
        nova["ligacoes"] = dict(ligacoes)
    _enviar(
        cli,
        "/trocar",
        {"yaml": _yaml_de([nova]), "versao": str(ficha.get("versao") or ""), "classe": CLASSE_ARTEFATO, "chave": chave},
    )


def _avisar(avisos: list[str], mensagem: str) -> None:
    avisos.append(mensagem)
    print(mensagem, file=sys.stderr)


def acertar_fichas_de_artefato(
    cli: ClienteDeFichas,
    prod_raiz: Path,
    *,
    caminho_registro: Path | None = None,
) -> AcertoDeArtefatos:
    """Mede o SHA-256 dos artefatos declarados na release e grava na ficha quando mudou.

    Falhas pontuais de leitura no host ou de atualização na Olaria geram aviso em stderr e não
    impedem o processamento das demais fichas nem derrubam a promoção.
    """
    origens = carregar_origens(caminho_registro)
    if not origens:
        return AcertoDeArtefatos()
    existentes = _ler_fichas(cli)
    trocadas: list[str] = []
    inalteradas: list[str] = []
    avisos: list[str] = []

    for origem in origens:
        ficha = existentes.get(origem.chave)
        if ficha is None:
            _avisar(avisos, f"fichas de artefato: {origem.chave} ausente no fichário")
            continue
        if not _mora_na_release(ficha):
            _avisar(avisos, f"fichas de artefato: {origem.chave} não declara onde-mora=release")
            continue
        arquivo = prod_raiz / origem.repo / "current" / origem.caminho
        try:
            digest = medir_digest_arquivo(arquivo)
        except OSError as exc:
            _avisar(avisos, f"fichas de artefato: falha ao ler {arquivo} ({origem.chave}): {exc}")
            continue
        if _digest_da_ficha(ficha) == digest:
            inalteradas.append(origem.chave)
            continue
        try:
            _trocar_digest(cli, ficha, digest)
        except ErroFichasDeArtefato as exc:
            _avisar(avisos, str(exc))
            continue
        trocadas.append(origem.chave)

    return AcertoDeArtefatos(
        trocadas=tuple(trocadas),
        inalteradas=tuple(inalteradas),
        avisos=tuple(avisos),
    )
