"""Diz que imagens cada stack usa na release, a partir dos contêineres do host e do compose dela."""
from __future__ import annotations

import re
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_LIB = str(Path(__file__).resolve().parents[2] / "lib")
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)

from topologia import composes_da_stack, stack_do_container  # noqa: E402 -- lib/ entra no caminho logo acima

TRAZIDA = "trazida"
CONSTRUIDA = "construida"
_MARCA_DIGEST = "@sha256:"
_RE_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


def digest_valido(digest: str) -> str:
    """Devolve o digest normalizado em `sha256:<64 hex>` ou vazio quando não está medido."""
    limpo = str(digest or "").strip().lower()
    return limpo if _RE_DIGEST.fullmatch(limpo) else ""


@dataclass(frozen=True)
class EstadoHost:
    """O que o host serve: as releases, os contêineres e o digest de cada imagem local pela etiqueta."""

    releases: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    conteineres: Sequence[Mapping[str, Any]] = ()
    digest_por_etiqueta: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Imagem:
    """Uma imagem em uso, com o nome curto e o valor de `como-nasce` que vão à ficha dela."""

    nome: str
    digest: str
    como_nasce: str


def _repositorio(referencia: str) -> str:
    sem_digest = referencia.split("@", 1)[0]
    caminho, barra, ultimo = sem_digest.rpartition("/")
    return f"{caminho}{barra}{ultimo.split(':', 1)[0]}"


def _digest_da_referencia(referencia: str, host: EstadoHost) -> str:
    """O digest que a referência fixa ou o da imagem que o host tem com a etiqueta dela; vazio sem nenhum."""
    _, marca, hexa = referencia.partition(_MARCA_DIGEST)
    if marca:
        return f"sha256:{hexa}"
    com_etiqueta = referencia if ":" in referencia.rpartition("/")[2] else f"{referencia}:latest"
    return host.digest_por_etiqueta.get(com_etiqueta, "")


def _nome_curto(repositorio: str) -> str:
    registro, barra, resto = repositorio.partition("/")
    if barra and ("." in registro or ":" in registro or registro == "localhost"):
        repositorio = resto
    return repositorio.replace("/", "-").lower()


def _servicos_do_compose(st: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    for caminho in composes_da_stack(dict(st)):
        try:
            doc = yaml.safe_load(Path(caminho).read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            print(f"compose ilegível em {caminho}: {exc.__class__.__name__}", file=sys.stderr)
            continue
        servicos = doc.get("services") if isinstance(doc, Mapping) else None
        if isinstance(servicos, Mapping):
            yield from (s for s in servicos.values() if isinstance(s, Mapping))


def _referencias_trazidas(st: Mapping[str, Any]) -> list[str]:
    return [
        str(servico["image"]).strip()
        for servico in _servicos_do_compose(st)
        if servico.get("image") and not servico.get("build")
    ]


def conteineres_da_stack(
    st: Mapping[str, Any],
    host: EstadoHost,
    topologia: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """Contêineres do host que são da stack, de pé ou parados."""
    alvos = {str(st.get(campo) or "").strip() for campo in ("slug", "projeto")} - {""}
    topo = [dict(s) for s in topologia]
    return [
        c
        for c in host.conteineres
        if str(c.get("projeto") or "").strip() in alvos or stack_do_container(dict(c), topo) in alvos
    ]


def _referencia_do_conteiner(conteiner: Mapping[str, Any]) -> str:
    referencia = str(conteiner.get("imagem") or "").strip()
    # O Docker devolve só o digest quando a etiqueta já passou a outra imagem; o nome que sobra é o
    # que o compose dá por omissão à imagem construída.
    if not referencia or referencia.startswith("sha256:"):
        return f"{conteiner.get('projeto') or ''}-{conteiner.get('servico_compose') or ''}".strip("-")
    return referencia


def imagens_da_stack(
    st: Mapping[str, Any],
    revisao: str,
    host: EstadoHost,
    topologia: Sequence[Mapping[str, Any]],
    *,
    sem_digest: list[str] | None = None,
) -> list[Imagem]:
    """As imagens que a stack usa na release, uma por digest e em ordem de digest.

    Com contêiner ativo, valem as dos ativos. Só com parados, vale a imagem da revisão da release, que
    é a que a próxima subida usa, e a do contêiner quando a da revisão não existe. Sem contêiner neste
    Docker, como a stack parada ou a que roda no Docker de outra conta, valem as que o compose fixa por
    digest e as que ele cita por etiqueta e o host tem.
    """
    referencias_trazidas = _referencias_trazidas(st)
    da_stack = conteineres_da_stack(st, host, topologia)
    ativos = [c for c in da_stack if c.get("ativo")]
    pares: list[tuple[str, str]] = []
    if da_stack:
        for conteiner in ativos or da_stack:
            repositorio = _repositorio(_referencia_do_conteiner(conteiner))
            digest = str(conteiner.get("digest") or "").strip()
            if not ativos:
                digest = host.digest_por_etiqueta.get(f"{repositorio}:{revisao}") or digest
            pares.append((repositorio, digest))
    else:
        pares = [(_repositorio(ref), _digest_da_referencia(ref, host)) for ref in referencias_trazidas]
    slug = str(st.get("slug") or "").strip()
    trazidos = {_repositorio(ref) for ref in referencias_trazidas}
    por_digest: dict[str, Imagem] = {}
    for repo, bruto in pares:
        if not repo:
            continue
        nome = _nome_curto(repo)
        digest = digest_valido(bruto)
        if not digest:
            if sem_digest is not None:
                alvo = f"stack:{slug}/{nome}" if slug else nome
                if alvo not in sem_digest:
                    sem_digest.append(alvo)
            continue
        por_digest[digest] = Imagem(nome, digest, TRAZIDA if repo in trazidos else CONSTRUIDA)
    return [por_digest[digest] for digest in sorted(por_digest)]
