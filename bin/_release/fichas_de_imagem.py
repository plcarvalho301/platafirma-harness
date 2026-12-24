"""Acerta as fichas de `imagem` com as imagens que as linhas de `release:casa` citam."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import yaml

from imagens_da_stack import Imagem

CLASSE_IMAGEM = "imagem"
_HTTP_OK = 200
_HEX_NA_CHAVE = 12
_MOTIVO_RETIRADA = "a release no ar não usa mais a imagem"


class ErroFichasDeImagem(RuntimeError):
    """A Olaria recusou a leitura ou a gravação das fichas de imagem."""


class ClienteDeFichas(Protocol):
    """O que este módulo usa do cliente da Olaria."""

    def post(self, rota: str, corpo: Mapping[str, Any], pedido: str = "") -> tuple[int, dict[str, Any]]:
        """Envia o pedido e devolve `(status, corpo)`."""
        ...

    def novo_pedido(self) -> str:
        """Devolve um identificador novo de gravação."""
        ...


@dataclass(frozen=True)
class AcertoDeImagens:
    """Chaves gravadas e retiradas, e os digests da release que ficaram sem ficha por falta de nome."""

    criadas: tuple[str, ...] = ()
    trocadas: tuple[str, ...] = ()
    retiradas: tuple[str, ...] = ()
    sem_ficha: tuple[str, ...] = ()


def _hex_curto(digest: str) -> str:
    return digest.removeprefix("sha256:")[:_HEX_NA_CHAVE]


def _stacks_por_digest(linhas: Mapping[str, Mapping[str, Any]]) -> dict[str, list[str]]:
    por_digest: dict[str, list[str]] = {}
    for stack in sorted(linhas):
        for digest in linhas[stack].get("imagens") or ():
            por_digest.setdefault(str(digest), []).append(stack)
    return por_digest


def _enviar(cli: ClienteDeFichas, rota: str, corpo: Mapping[str, Any]) -> dict[str, Any]:
    status, resposta = cli.post(rota, corpo, pedido="" if rota == "/ler" else cli.novo_pedido())
    if status != _HTTP_OK:
        detalhe = resposta.get("erros") or resposta.get("erro") or resposta.get("estado") or ""
        raise ErroFichasDeImagem(f"fichas de imagem: {rota} recusado (status {status}): {str(detalhe)[:300]}")
    return resposta


def _ler_fichas(cli: ClienteDeFichas) -> dict[str, dict[str, Any]]:
    resposta = _enviar(cli, "/ler", {"classe": CLASSE_IMAGEM, "fichas": True})
    try:
        doc = yaml.safe_load(str(resposta.get("yaml") or ""))
    except yaml.YAMLError as exc:
        raise ErroFichasDeImagem(f"fichas de imagem: YAML ilegível da Olaria: {exc}") from exc
    fichas = doc.get("fichas") if isinstance(doc, Mapping) else None
    return {str(f["chave"]): dict(f) for f in fichas or () if isinstance(f, Mapping) and f.get("chave")}


def _stacks_virtualizadas(ficha: Mapping[str, Any]) -> list[str]:
    bruto = (ficha.get("ligacoes") or {}).get("virtualiza") or []
    return sorted([bruto] if isinstance(bruto, str) else bruto)


def _yaml_de(fichas: list[dict[str, Any]]) -> str:
    return yaml.safe_dump({"fichas": fichas}, sort_keys=False, allow_unicode=True)


def _ficha_nova(imagem: Imagem, stacks: list[str]) -> dict[str, Any]:
    return {
        "classe": CLASSE_IMAGEM,
        "chave": f"{CLASSE_IMAGEM}:{imagem.nome}-{_hex_curto(imagem.digest)}",
        "dados": {"como-nasce": imagem.como_nasce, "onde-mora": "instancia", "quem-le": "no-ar"},
        "ligacoes": {"virtualiza": stacks},
    }


def _trocar_ligacao(cli: ClienteDeFichas, ficha: Mapping[str, Any], stacks: list[str]) -> None:
    chave = str(ficha["chave"])
    nova = {
        "classe": CLASSE_IMAGEM,
        "chave": chave,
        "dados": ficha.get("dados") or {},
        "ligacoes": {**(ficha.get("ligacoes") or {}), "virtualiza": stacks},
    }
    _enviar(
        cli,
        "/trocar",
        {"yaml": _yaml_de([nova]), "versao": str(ficha.get("versao") or ""), "classe": CLASSE_IMAGEM, "chave": chave},
    )


def acertar_fichas_de_imagem(
    cli: ClienteDeFichas,
    linhas: Mapping[str, Mapping[str, Any]],
    imagens: Mapping[str, Imagem],
) -> AcertoDeImagens:
    """Deixa uma ficha por imagem citada nas linhas, ligada por `virtualiza` às stacks que a usam.

    `linhas` é o mapa da stack para a linha dela na release, e `imagens`, o do digest para a imagem vista
    no host. A ficha de imagem que nenhuma linha cita sai. Rodar de novo com a mesma release não grava nada.
    Levanta `ErroFichasDeImagem` quando a Olaria recusa; o que já foi gravado fica, e a próxima chamada
    completa o resto.
    """
    desejadas = _stacks_por_digest(linhas)
    existentes = _ler_fichas(cli)
    por_hex = {chave.rsplit("-", 1)[-1]: ficha for chave, ficha in existentes.items()}

    faltantes = {d: stacks for d, stacks in desejadas.items() if _hex_curto(d) not in por_hex}
    novas = [_ficha_nova(imagens[d], stacks) for d, stacks in faltantes.items() if d in imagens]
    if novas:
        _enviar(cli, "/criar", {"yaml": _yaml_de(novas)})

    trocadas: list[str] = []
    for digest, stacks in desejadas.items():
        ficha = por_hex.get(_hex_curto(digest))
        if ficha is not None and _stacks_virtualizadas(ficha) != stacks:
            _trocar_ligacao(cli, ficha, stacks)
            trocadas.append(str(ficha["chave"]))

    citadas = {_hex_curto(d) for d in desejadas}
    sobrando = sorted(str(ficha["chave"]) for hex_, ficha in por_hex.items() if hex_ not in citadas)
    if sobrando and desejadas:
        demais = [{"classe": CLASSE_IMAGEM, "chave": chave} for chave in sobrando[1:]]
        corpo = {"classe": CLASSE_IMAGEM, "chave": sobrando[0], "motivo": _MOTIVO_RETIRADA, "com": demais}
        _enviar(cli, "/apagar", corpo)

    return AcertoDeImagens(
        criadas=tuple(str(f["chave"]) for f in novas),
        trocadas=tuple(trocadas),
        retiradas=tuple(sobrando) if desejadas else (),
        sem_ficha=tuple(sorted(d for d in faltantes if d not in imagens)),
    )
