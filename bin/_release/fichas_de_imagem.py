"""Acerta as fichas de `imagem` com as imagens que as stacks têm no ar."""
from __future__ import annotations

import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import yaml

from imagens_da_stack import Imagem, digest_valido

CLASSE_IMAGEM = "imagem"
_HTTP_OK = 200
_HEX_NA_CHAVE = 12
_MOTIVO_RETIRADA = "nenhuma stack no ar usa mais a imagem"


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
    """Chaves das fichas criadas, trocadas, retiradas e imagens sem digest medido."""

    criadas: tuple[str, ...] = ()
    trocadas: tuple[str, ...] = ()
    retiradas: tuple[str, ...] = ()
    sem_digest: tuple[str, ...] = ()


def _hex_curto(digest: str) -> str:
    return digest.removeprefix("sha256:")[:_HEX_NA_CHAVE]


def _chaves_sobrando(chaves: Iterable[str], digests_no_ar: Iterable[str], sem_digest: Iterable[str]) -> list[str]:
    """As fichas de imagem fora do ar, menos as de nome igual ao de uma imagem que não se mediu."""
    no_ar = {_hex_curto(d) for d in digests_no_ar}
    nomes_sem_digest = {alvo.rpartition("/")[2] for alvo in sem_digest}
    sobrando = []
    for chave in sorted(chaves):
        nome, _, hexa = chave.removeprefix(f"{CLASSE_IMAGEM}:").rpartition("-")
        if hexa not in no_ar and nome not in nomes_sem_digest:
            sobrando.append(chave)
    return sobrando


def _stacks_por_digest(imagens_por_stack: Mapping[str, Sequence[Imagem]]) -> dict[str, list[str]]:
    por_digest: dict[str, list[str]] = {}
    for stack in sorted(imagens_por_stack):
        for imagem in imagens_por_stack[stack]:
            por_digest.setdefault(imagem.digest, []).append(stack)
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


def _digest_da_ficha(ficha: Mapping[str, Any]) -> str:
    bruto = (ficha.get("dados") or {}).get("digest")
    if isinstance(bruto, list):
        bruto = bruto[0] if bruto else ""
    return str(bruto or "").strip().lower()


def _yaml_de(fichas: list[dict[str, Any]]) -> str:
    return yaml.safe_dump({"fichas": fichas}, sort_keys=False, allow_unicode=True)


def _ficha_nova(imagem: Imagem, stacks: list[str]) -> dict[str, Any]:
    digest = digest_valido(imagem.digest)
    if not digest:
        raise ErroFichasDeImagem(f"fichas de imagem: imagem '{imagem.nome}' sem digest medido")
    return {
        "classe": CLASSE_IMAGEM,
        "chave": f"{CLASSE_IMAGEM}:{imagem.nome}-{_hex_curto(digest)}",
        "dados": {
            "como-nasce": imagem.como_nasce,
            "onde-mora": "instancia",
            "digest": digest,
        },
        "ligacoes": {"virtualiza": stacks},
    }


def _trocar_ficha(
    cli: ClienteDeFichas,
    ficha: Mapping[str, Any],
    digest: str,
    stacks: list[str],
) -> None:
    chave = str(ficha["chave"])
    nova = {
        "classe": CLASSE_IMAGEM,
        "chave": chave,
        "dados": {**(ficha.get("dados") or {}), "digest": digest},
        "ligacoes": {**(ficha.get("ligacoes") or {}), "virtualiza": stacks},
    }
    _enviar(
        cli,
        "/trocar",
        {"yaml": _yaml_de([nova]), "versao": str(ficha.get("versao") or ""), "classe": CLASSE_IMAGEM, "chave": chave},
    )


def acertar_fichas_de_imagem(
    cli: ClienteDeFichas,
    imagens_por_stack: Mapping[str, Sequence[Imagem]],
    *,
    sem_digest_previos: Sequence[str] = (),
) -> AcertoDeImagens:
    """Deixa uma ficha por imagem no ar, ligada por `virtualiza` às stacks que a usam, e retira as demais.

    `imagens_por_stack` é o mapa completo da casa, da chave da stack para as imagens dela. Imagens sem
    digest medido em `sha256:<64 hex>` não nascem como ficha, são relatadas em stderr e seguram as fichas
    de mesmo nome, porque uma delas pode ser a imagem em uso. Vazio, nada muda, porque a falta de leitura
    do host não prova que as imagens saíram. Rodar de novo com o mesmo mapa não grava nada. Levanta
    `ErroFichasDeImagem` quando a Olaria recusa; o que já foi gravado fica, e a próxima chamada completa
    o resto.
    """
    sem_digest = list(dict.fromkeys(str(item) for item in sem_digest_previos if str(item).strip()))
    validas_por_stack: dict[str, list[Imagem]] = {}
    for stack in sorted(imagens_por_stack):
        validas: list[Imagem] = []
        for imagem in imagens_por_stack[stack]:
            digest = digest_valido(imagem.digest)
            if not digest:
                alvo = f"{stack}/{imagem.nome}"
                if alvo not in sem_digest:
                    sem_digest.append(alvo)
                continue
            validas.append(Imagem(imagem.nome, digest, imagem.como_nasce))
        if validas:
            validas_por_stack[stack] = validas

    if sem_digest:
        print(
            f"fichas de imagem: digest não medido para {', '.join(sem_digest)}; ficha não criada",
            file=sys.stderr,
        )

    desejadas = _stacks_por_digest(validas_por_stack)
    if not desejadas:
        return AcertoDeImagens(sem_digest=tuple(sem_digest))
    imagens = {i.digest: i for da_stack in validas_por_stack.values() for i in da_stack}
    existentes = _ler_fichas(cli)
    por_hex = {chave.rsplit("-", 1)[-1]: ficha for chave, ficha in existentes.items()}

    novas = [_ficha_nova(imagens[d], stacks) for d, stacks in desejadas.items() if _hex_curto(d) not in por_hex]
    if novas:
        _enviar(cli, "/criar", {"yaml": _yaml_de(novas)})

    trocadas: list[str] = []
    for digest, stacks in desejadas.items():
        ficha = por_hex.get(_hex_curto(digest))
        if ficha is not None and (_stacks_virtualizadas(ficha) != stacks or _digest_da_ficha(ficha) != digest):
            _trocar_ficha(cli, ficha, digest, stacks)
            trocadas.append(str(ficha["chave"]))

    sobrando = _chaves_sobrando(existentes, desejadas, sem_digest)
    if sobrando:
        demais = [{"classe": CLASSE_IMAGEM, "chave": chave} for chave in sobrando[1:]]
        corpo = {"classe": CLASSE_IMAGEM, "chave": sobrando[0], "motivo": _MOTIVO_RETIRADA, "com": demais}
        _enviar(cli, "/apagar", corpo)

    return AcertoDeImagens(
        criadas=tuple(str(f["chave"]) for f in novas),
        trocadas=tuple(trocadas),
        retiradas=tuple(sobrando),
        sem_digest=tuple(sem_digest),
    )
