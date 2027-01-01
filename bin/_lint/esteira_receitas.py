"""esteira_receitas — predicado AD8 (RECEITA_DE_INDICE_FORA_DO_CONTRATO) do gabarito da admissão.

Recusa a receita de índice em `registro/receitas-de-indice/` que não valida contra o esquema da própria
árvore e a receita cujo `corte.teto_em_tokens` passa da janela efetiva do embedder que ela aponta. A janela
é a menor entre o que a casa deixa o modelo ler (`max_seq_length`) e a do cartão (`janela_modelo_tokens`),
ou só a primeira quando o cartão não foi lido, porque o excedente seria cortado em silêncio no carregamento.
Sem catraca: não há receita legada.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import jsonschema
import tomllib
import yaml

from .esteira import AchadoEsteira, ContextoGuarda, Indeterminado, RetornoPredicado
from .esteira_cadeia import _primeiro_campo

_PASTA_RECEITAS = Path("registro") / "receitas-de-indice"
_ESQUEMA_RECEITA = Path("registro") / "esquemas" / "receita-de-indice.schema.json"
# O registro dos embedders mora no motor, o mesmo repositório das receitas.
_REGISTRO_EMBEDDERS = Path("registro") / "embedders.toml"
_REGISTRO_EMBEDDERS_LEGADO = Path("rag") / "motor_acervo" / "config" / "embedders.toml"
_EXTENSOES_RECEITA = frozenset({".yaml", ".yml"})
_MAX_ERROS_POR_ARQUIVO = 5


class _FonteIlegivel(Exception):
    """Esquema ou registro de embedders da árvore que não se lê: a guarda fica inconclusiva."""


def _coletar_receitas(raiz: Path) -> list[str]:
    pasta = raiz / _PASTA_RECEITAS
    if not pasta.is_dir():
        return []
    return sorted(
        arq.relative_to(raiz).as_posix()
        for arq in pasta.iterdir()
        if arq.is_file() and arq.suffix.lower() in _EXTENSOES_RECEITA
    )


def _validador_do_esquema(raiz: Path) -> jsonschema.Draft202012Validator:
    """Validador do esquema das receitas da árvore; levanta `_FonteIlegivel` se ele falta ou não é esquema."""
    try:
        esquema = json.loads((raiz / _ESQUEMA_RECEITA).read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator.check_schema(esquema)
    except (OSError, ValueError, jsonschema.SchemaError) as exc:
        raise _FonteIlegivel(f"esquema das receitas ilegível em {_ESQUEMA_RECEITA.as_posix()}: {exc}") from exc
    return jsonschema.Draft202012Validator(esquema)


def _caminho_registro_embedders(raiz: Path) -> Path:
    if (raiz / _REGISTRO_EMBEDDERS).is_file():
        return _REGISTRO_EMBEDDERS
    if (raiz / _REGISTRO_EMBEDDERS_LEGADO).is_file():
        return _REGISTRO_EMBEDDERS_LEGADO
    return _REGISTRO_EMBEDDERS


def _janelas_do_registro(raiz: Path) -> dict[str, int]:
    """Janela efetiva de cada embedder do registro, pelo nome do modelo no hub.

    Levanta `_FonteIlegivel` se o registro falta ou não traz a tabela `embedder`.
    """
    rel = _caminho_registro_embedders(raiz)
    try:
        dados = tomllib.loads((raiz / rel).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise _FonteIlegivel(f"registro de embedders ilegível em {rel.as_posix()}: {exc}") from exc
    entradas = dados.get("embedder")
    if not isinstance(entradas, Mapping):
        raise _FonteIlegivel(f"registro de embedders sem a tabela embedder em {rel.as_posix()}")
    janelas: dict[str, int] = {}
    for entrada in entradas.values():
        if not isinstance(entrada, Mapping):
            continue
        modelo = str(entrada.get("modelo") or "").strip()
        aplicada = entrada.get("max_seq_length")
        if not modelo or not isinstance(aplicada, int):
            continue
        cartao = entrada.get("janela_modelo_tokens")
        janelas[modelo] = min(aplicada, cartao) if isinstance(cartao, int) and cartao else aplicada
    return janelas


def _validar_receita(
    raiz: Path, rel: str, validador: jsonschema.Draft202012Validator
) -> tuple[list[AchadoEsteira], Mapping[str, Any] | None]:
    """Achados de forma da receita e, quando ela valida e traz `corte`, a receita para conferir o teto."""
    try:
        doc = yaml.safe_load((raiz / rel).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return [AchadoEsteira(rel, 1, f"YAML ilegível em receita de índice: {exc}")], None
    if not isinstance(doc, Mapping):
        return [AchadoEsteira(rel, 1, "receita de índice deve ser um mapeamento YAML na raiz")], None
    erros = sorted(validador.iter_errors(dict(doc)), key=lambda e: [str(p) for p in e.path])
    achados = [
        AchadoEsteira(
            rel,
            1,
            f"receita fora de {_ESQUEMA_RECEITA.name} ({'/'.join(str(p) for p in err.path) or '<raiz>'}): "
            f"{err.message}",
        )
        for err in erros[:_MAX_ERROS_POR_ARQUIVO]
    ]
    com_corte = doc if not erros and isinstance(doc.get("corte"), Mapping) else None
    return achados, com_corte


def _conferir_tetos(
    ctx: ContextoGuarda, raiz: Path, com_corte: Sequence[tuple[str, Mapping[str, Any]]]
) -> list[AchadoEsteira | Indeterminado]:
    """Teto de cada receita com corte contra a janela do embedder, traduzido pela ficha `embedder:<slug>`."""
    if ctx.fichario is None:
        return [Indeterminado("fichário indisponível para traduzir o embedder das receitas com corte")]
    rel_registro = _caminho_registro_embedders(raiz)
    janelas = _janelas_do_registro(raiz)

    nomes: dict[str, str] = {}
    achados: list[AchadoEsteira | Indeterminado] = []
    for rel, receita in com_corte:
        slug = str(receita["embedder"])
        if slug not in nomes:
            ficha = ctx.fichario.ficha(f"embedder:{slug}")
            nomes[slug] = _primeiro_campo(ficha, "nome-no-hub") if isinstance(ficha, Mapping) else ""
        nome = nomes[slug]
        if not nome:
            achados.append(
                AchadoEsteira(rel, 1, f"embedder '{slug}' sem ficha embedder:{slug} com nome-no-hub no fichário")
            )
            continue
        janela = janelas.get(nome)
        if janela is None:
            achados.append(
                AchadoEsteira(
                    rel, 1, f"embedder '{slug}' ({nome}) fora do registro {rel_registro.as_posix()}"
                )
            )
            continue
        teto = receita["corte"]["teto_em_tokens"]
        if teto > janela:
            achados.append(
                AchadoEsteira(
                    rel,
                    1,
                    f"corte.teto_em_tokens {teto} acima da janela {janela} do embedder '{slug}' ({nome}): "
                    "baixe o teto ou troque o embedder",
                )
            )
    return achados


def receita_de_indice_fora_do_contrato(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """AD8: receita de índice fora do esquema, ou com teto do corte acima da janela do embedder.

    Sem a pasta das receitas na árvore, devolve vazio; só consulta o fichário quando alguma receita
    válida traz o bloco `corte`. Esquema ou registro ilegível e fichário ausente viram `Indeterminado`.
    """
    if ctx.raiz is None:
        return Indeterminado("árvore da mudança indisponível")
    receitas = _coletar_receitas(ctx.raiz)
    if not receitas:
        return []
    try:
        validador = _validador_do_esquema(ctx.raiz)
    except _FonteIlegivel as exc:
        return Indeterminado(str(exc))

    achados: list[AchadoEsteira | Indeterminado] = []
    com_corte: list[tuple[str, Mapping[str, Any]]] = []
    for rel in receitas:
        de_forma, receita = _validar_receita(ctx.raiz, rel, validador)
        achados.extend(de_forma)
        if receita is not None:
            com_corte.append((rel, receita))
    if com_corte:
        try:
            achados.extend(_conferir_tetos(ctx, ctx.raiz, com_corte))
        except _FonteIlegivel as exc:
            achados.append(Indeterminado(str(exc)))
    return achados
