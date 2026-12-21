"""esteira_ofertas — predicado AD7 (OFERTA_FORA_DO_ESQUEMA) do gabarito da admissão (2026.2088.dt).

Valida arquivos em `ofertas/<tipo>/<slug>.yaml` contra o esquema JSON Schema 2020-12
correspondente em `registro/esquemas/<tipo>.schema.json`. Arquivos legados já presentes
na `main` e não tocados pelo diff do ramo saem marcados na catraca; qualquer oferta
criada ou alterada fora do esquema reprova a admissão na esteira.
"""
from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import jsonschema
import referencing
import referencing.jsonschema
import yaml

from .esteira import AchadoEsteira, ContextoGuarda, Indeterminado, RetornoPredicado

_EXTENSOES_OFERTA = frozenset({".yaml", ".yml"})
_MAX_ERROS_POR_ARQUIVO = 5


def _coletar_ofertas(raiz: Path) -> list[str]:
    pasta = raiz / "ofertas"
    if not pasta.is_dir():
        return []
    achados: list[str] = []
    for dirpath, dirs, nomes in os.walk(pasta):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        atual = Path(dirpath)
        for nome in sorted(nomes):
            if Path(nome).suffix.lower() in _EXTENSOES_OFERTA:
                achados.append((atual / nome).relative_to(raiz).as_posix())
    return sorted(achados)


def _pastas_esquemas(raiz: Path) -> list[Path]:
    """Pasta do harness e a da mudança, nesta ordem: o esquema da mudança vence o de mesmo nome.

    Repositório que guarda só esquemas próprios não esconde os tipos de oferta, que são do harness.
    """
    candidatas = (
        Path(__file__).resolve().parents[2] / "registro" / "esquemas",
        raiz / "registro" / "esquemas",
    )
    return [pasta for pasta in candidatas if pasta.is_dir()]


def _carregar_esquemas(
    pastas: Sequence[Path],
) -> tuple[dict[str, dict[str, Any]], referencing.Registry]:
    esquemas: dict[str, dict[str, Any]] = {}
    registry: referencing.Registry = referencing.Registry()
    for arq in (a for pasta in pastas for a in sorted(pasta.glob("*.schema.json"))):
        try:
            doc = json.loads(arq.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        slug = arq.name[: -len(".schema.json")]
        esquemas[slug] = doc
        recurso = referencing.Resource.from_contents(
            doc, default_specification=referencing.jsonschema.DRAFT202012
        )
        uri = str(doc.get("$id") or "").strip()
        if uri:
            registry = registry.with_resource(uri, recurso)
    return esquemas, registry


def _base_ramo_git(ctx: ContextoGuarda) -> str:
    if ctx.git is None or not ctx.sha_main or not ctx.sha:
        return ctx.sha_main
    fn = getattr(ctx.git, "base_comum", None)
    if callable(fn):
        comum = fn(ctx.sha_main, ctx.sha)
        if comum:
            return comum
    return ctx.sha_main


def _validar_arquivo_oferta(
    raiz: Path,
    rel: str,
    esquemas: Mapping[str, dict[str, Any]],
    registry: referencing.Registry,
    *,
    na_catraca: bool,
) -> list[AchadoEsteira]:
    partes = Path(rel).parts
    if len(partes) < 3 or partes[0] != "ofertas":
        return [
            AchadoEsteira(
                rel,
                1,
                "oferta fora do endereço canônico ofertas/<tipo>/<slug>.yaml",
                na_catraca=na_catraca,
            )
        ]
    tipo = partes[1]
    esquema = esquemas.get(tipo)
    if esquema is None:
        return [
            AchadoEsteira(
                rel,
                1,
                f"tipo de oferta '{tipo}' sem esquema em registro/esquemas/{tipo}.schema.json",
                na_catraca=na_catraca,
            )
        ]
    try:
        texto_oferta = (raiz / rel).read_text(encoding="utf-8")
        doc = yaml.safe_load(texto_oferta)
    except (OSError, yaml.YAMLError) as exc:
        return [
            AchadoEsteira(
                rel,
                1,
                f"YAML ilegível em oferta: {exc}",
                na_catraca=na_catraca,
            )
        ]
    if not isinstance(doc, Mapping):
        return [
            AchadoEsteira(
                rel,
                1,
                "oferta deve ser um mapeamento YAML na raiz",
                na_catraca=na_catraca,
            )
        ]
    validador = jsonschema.Draft202012Validator(esquema, registry=registry)
    erros = sorted(validador.iter_errors(dict(doc)), key=lambda e: [str(p) for p in e.path])
    achados: list[AchadoEsteira] = []
    for err in erros[:_MAX_ERROS_POR_ARQUIVO]:
        caminho = "/".join(str(p) for p in err.path) or "<raiz>"
        achados.append(
            AchadoEsteira(
                rel,
                1,
                f"oferta fora de {tipo}.schema.json ({caminho}): {err.message}",
                na_catraca=na_catraca,
            )
        )
    from .cadeira_acesso import verificar_texto as verificar_cadeira_acesso

    for apt in verificar_cadeira_acesso(texto_oferta, rel):
        achados.append(
            AchadoEsteira(
                rel,
                apt.linha,
                apt.o_que_fere,
                na_catraca=na_catraca,
            )
        )
    return achados


def oferta_fora_do_esquema(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """AD7: arquivo em `ofertas/<tipo>/<slug>.yaml` não valida contra o esquema do tipo."""
    if ctx.raiz is None:
        return Indeterminado("árvore da mudança indisponível")
    ofertas = _coletar_ofertas(ctx.raiz)
    if not ofertas:
        return []
    pastas = _pastas_esquemas(ctx.raiz)
    if not pastas:
        return Indeterminado("diretório registro/esquemas indisponível")
    esquemas, registry = _carregar_esquemas(pastas)

    alterados: set[str] | None = None
    base_ramo = ""
    if ctx.git is not None and ctx.sha_main and ctx.sha:
        base_ramo = _base_ramo_git(ctx)
        alterados = {Path(p).as_posix() for p in ctx.git.arquivos_alterados(base_ramo, ctx.sha)}

    achados: list[AchadoEsteira] = []
    for rel in ofertas:
        eh_legado = (
            alterados is not None
            and rel not in alterados
            and ctx.git is not None
            and ctx.git.conteudo(base_ramo, rel) is not None
        )
        achados.extend(
            _validar_arquivo_oferta(
                ctx.raiz, rel, esquemas, registry, na_catraca=eh_legado
            )
        )
    return achados
