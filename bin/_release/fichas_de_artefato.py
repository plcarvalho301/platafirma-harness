"""Põe em cada chave de `artefato` que mora na release a ficha dos bytes que estão no host.

O digest é a identidade da classe: bytes novos são outro artefato, e a Olaria recusa trocar o digest de
uma ficha. A chave é apelido e passa da ficha antiga para a nova.
"""
from __future__ import annotations

import hashlib
import re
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
_HEX_NA_CHAVE = 12
_MOTIVO_RETIRADA = "a release no ar traz outro digest neste caminho"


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


def _fichas_da_chave(existentes: Mapping[str, dict[str, Any]], chave: str) -> list[dict[str, Any]]:
    """A ficha da chave e as de nome provisório que uma promoção interrompida tenha deixado."""
    provisoria = re.compile(rf"{re.escape(chave)}-[0-9a-f]{{{_HEX_NA_CHAVE}}}")
    da_chave = [existentes[chave]] if chave in existentes else []
    return da_chave + [ficha for nome, ficha in sorted(existentes.items()) if provisoria.fullmatch(nome)]


def _corpo_da_ficha(chave: str, dados: Mapping[str, Any], ligacoes: Mapping[str, Any]) -> dict[str, Any]:
    corpo: dict[str, Any] = {"classe": CLASSE_ARTEFATO, "chave": chave, "dados": dict(dados)}
    if ligacoes:
        corpo["ligacoes"] = dict(ligacoes)
    return corpo


def _trocar_ficha(
    cli: ClienteDeFichas,
    ficha: Mapping[str, Any],
    dados: Mapping[str, Any],
    ligacoes: Mapping[str, Any],
) -> None:
    chave = str(ficha["chave"])
    corpo = _corpo_da_ficha(chave, dados, ligacoes)
    versao = str(ficha.get("versao") or "")
    _enviar(
        cli,
        "/trocar",
        {"yaml": _yaml_de([corpo]), "versao": versao, "classe": CLASSE_ARTEFATO, "chave": chave},
    )


def _hex_curto(digest: str) -> str:
    return digest.removeprefix("sha256:")[:_HEX_NA_CHAVE]


def _dados_finais(ficha: Mapping[str, Any]) -> dict[str, Any]:
    """Os dados da ficha, com o rótulo sem o sufixo que ele leva enquanto o nome é provisório."""
    dados = dict(ficha.get("dados") or {})
    if isinstance(dados.get("rotulo"), str):
        dados["rotulo"] = dados["rotulo"].removesuffix(f" ({_hex_curto(_digest_da_ficha(ficha))})")
    return dados


def _em_dia(fichas: list[dict[str, Any]], chave: str, digest: str) -> bool:
    """Uma ficha só, com a chave, o digest do host e o rótulo final."""
    ficha = fichas[0]
    return (
        len(fichas) == 1
        and ficha["chave"] == chave
        and _digest_da_ficha(ficha) == digest
        and _dados_finais(ficha) == ficha.get("dados")
    )


def _reapontar(ligacoes: Mapping[str, Any], antigas: set[str], nova: str) -> dict[str, Any]:
    """As mesmas ligações, com `nova` no lugar de cada destino que está em `antigas`."""

    def trocado(item: Any) -> Any:
        if isinstance(item, Mapping):
            return {**item, "alvo": nova} if item.get("alvo") in antigas else item
        return nova if item in antigas else item

    return {
        nome: [trocado(item) for item in destinos] if isinstance(destinos, list) else trocado(destinos)
        for nome, destinos in ligacoes.items()
    }


def _substituir_artefato(
    cli: ClienteDeFichas,
    existentes: Mapping[str, dict[str, Any]],
    chave: str,
    digest: str,
) -> None:
    """Cria a ficha do digest novo, passa a ela quem apontava a antiga, retira a antiga e lhe dá a chave.

    A ficha nova nasce com nome provisório e só então a antiga sai. Assim, uma parada em qualquer ponto deixa
    ao menos uma ficha com os dados, e a promoção seguinte retoma dela. O rótulo é único na classe, e por
    isso o da provisória leva o começo do digest até a antiga sair.
    """
    fichas = _fichas_da_chave(existentes, chave)
    atual = next((ficha for ficha in fichas if _digest_da_ficha(ficha) == digest), None)
    if atual is None:
        modelo = fichas[0]
        nome = f"{chave}-{_hex_curto(digest)}"
        dados = {**_dados_finais(modelo), "digest": digest}
        if isinstance(dados.get("rotulo"), str):
            dados["rotulo"] += f" ({_hex_curto(digest)})"
        _enviar(cli, "/criar", {"yaml": _yaml_de([_corpo_da_ficha(nome, dados, modelo.get("ligacoes") or {})])})
    else:
        nome = str(atual["chave"])

    antigas = [str(ficha["chave"]) for ficha in fichas if ficha["chave"] != nome]
    for vizinha, ficha in existentes.items():
        ligacoes = ficha.get("ligacoes") or {}
        reapontadas = _reapontar(ligacoes, set(antigas), nome)
        if vizinha in antigas or reapontadas == ligacoes:
            continue
        _trocar_ficha(cli, ficha, ficha.get("dados") or {}, reapontadas)
    if antigas:
        demais = [{"classe": CLASSE_ARTEFATO, "chave": antiga} for antiga in antigas[1:]]
        _enviar(
            cli,
            "/apagar",
            {"classe": CLASSE_ARTEFATO, "chave": antigas[0], "motivo": _MOTIVO_RETIRADA, "com": demais},
        )
    if nome != chave:
        _enviar(cli, "/renomear", {"classe": CLASSE_ARTEFATO, "chave": nome, "nova_chave": chave})
    # A versão muda a cada gravação, e a troca do rótulo pede a de agora.
    ficha = _ler_fichas(cli)[chave]
    if _dados_finais(ficha) != ficha.get("dados"):
        _trocar_ficha(cli, ficha, _dados_finais(ficha), ficha.get("ligacoes") or {})


def _avisar(avisos: list[str], mensagem: str) -> None:
    avisos.append(mensagem)
    print(mensagem, file=sys.stderr)


def acertar_fichas_de_artefato(
    cli: ClienteDeFichas,
    prod_raiz: Path,
    *,
    caminho_registro: Path | None = None,
) -> AcertoDeArtefatos:
    """Mede o SHA-256 dos artefatos declarados na release e substitui a ficha quando ele mudou.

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
        fichas = _fichas_da_chave(existentes, origem.chave)
        if not fichas:
            _avisar(avisos, f"fichas de artefato: {origem.chave} ausente no fichário")
            continue
        if not _mora_na_release(fichas[0]):
            _avisar(avisos, f"fichas de artefato: {origem.chave} não declara onde-mora=release")
            continue
        arquivo = prod_raiz / origem.repo / "current" / origem.caminho
        try:
            digest = medir_digest_arquivo(arquivo)
        except OSError as exc:
            _avisar(avisos, f"fichas de artefato: falha ao ler {arquivo} ({origem.chave}): {exc}")
            continue
        if _em_dia(fichas, origem.chave, digest):
            inalteradas.append(origem.chave)
            continue
        try:
            _substituir_artefato(cli, existentes, origem.chave, digest)
        except ErroFichasDeArtefato as exc:
            _avisar(avisos, str(exc))
        else:
            trocadas.append(origem.chave)
        # A substituição muda chaves, ligações e versões que a próxima origem lê.
        existentes = _ler_fichas(cli)

    return AcertoDeArtefatos(
        trocadas=tuple(trocadas),
        inalteradas=tuple(inalteradas),
        avisos=tuple(avisos),
    )
