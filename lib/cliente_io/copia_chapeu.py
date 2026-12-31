"""Montagem da cópia do chapéu vestido para o estado da sessão.

Lê a ficha `chapeu:<slug>` (`versao` e ligações `trata-de`) e as citações
`conceito` direto do leitor único da Olaria, sem chamar `bin/acervo` nem ler
arquivos de texto do chapéu. Citações `fora-de-servico` são ignoradas com aviso
limpo sem interromper a abertura da sessão.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .leitor import ClienteLeitor, ContextoChamada, ErroClienteLeitor
from .lousa import CopiaDoChapeu
from .nomes_casa import (
    _alvos_ligacao,
    _parsear_yaml_fichas,
    _primeira_linha,
    _slug_de_chave,
)

_PRAZO_LEITOR_MS = 3_000
_ESTADO_FORA_DE_SERVICO = "fora-de-servico"


def _contexto_leitor() -> ContextoChamada:
    return ContextoChamada(
        sujeito=(os.environ.get("PF_CADEIRA") or os.environ.get("PF_SUJEITO") or "expediente").strip(),
        sessao_id=(os.environ.get("PF_SESSAO") or os.environ.get("PF_SESSAO_ID") or "").strip() or None,
        ordem_id=(os.environ.get("PF_ORDEM_ID") or "").strip() or None,
        verbo="busca",
        origem_autenticada="copia-chapeu",
        origem_declarada="copia-chapeu",
        prazo_ms=_PRAZO_LEITOR_MS,
    )


def _ler_fichas_da_classe(
    classe: str, leitor: Any = None
) -> tuple[list[dict[str, Any]] | None, str | None]:
    cli = leitor if leitor is not None else ClienteLeitor()
    ctx = _contexto_leitor()
    try:
        if hasattr(cli, "ler_fichas_da_classe"):
            resp = cli.ler_fichas_da_classe(ctx, classe)
        else:
            resp = cli.enviar_pedido(ctx, "ler_fichas_da_classe", {"classe": classe})
    except ErroClienteLeitor as exc:
        detalhe = exc.recusa.cura or exc.recusa.codigo or str(exc)
        return None, _primeira_linha(detalhe)
    except OSError as exc:
        return None, _primeira_linha(str(exc))

    if not isinstance(resp, Mapping):
        return None, "resposta ilegível do leitor único"
    if resp.get("ok") is False:
        rec = resp.get("recusa") if isinstance(resp.get("recusa"), Mapping) else {}
        return None, _primeira_linha(str(rec.get("cura") or rec.get("codigo") or "recusa"))

    corpo = resp.get("resultado") if isinstance(resp.get("resultado"), Mapping) else resp
    fichas, erro_yaml = _parsear_yaml_fichas(str(corpo.get("yaml") or ""))
    if erro_yaml is not None:
        return None, erro_yaml
    return fichas, None


def _buscar_ficha_chapeu(
    slug: str, leitor: Any = None
) -> tuple[dict[str, Any] | None, str | None]:
    fichas, erro = _ler_fichas_da_classe("chapeu", leitor=leitor)
    if erro is not None or fichas is None:
        return None, erro or "leitor único indisponível"
    for ficha in fichas:
        chave = str(ficha.get("chave") or "").strip()
        if _slug_de_chave(chave, "chapeu") == slug:
            return ficha, None
    return None, f"ficha chapeu:{slug} ausente no fichário"


def _indexar_conceitos(fichas: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    indice: dict[str, dict[str, Any]] = {}
    for ficha in fichas:
        chave = str(ficha.get("chave") or "").strip()
        slug = _slug_de_chave(chave, "conceito")
        if slug:
            indice[slug] = ficha
        dados = ficha.get("dados")
        if isinstance(dados, Mapping):
            codigo = str(dados.get("codigo") or "").strip()
            if codigo and codigo not in indice:
                indice[codigo] = ficha
    return indice


def _resolver_citacoes_conceitos(
    slug_chapeu: str,
    conceitos_ids: list[str],
    leitor: Any = None,
) -> tuple[tuple[str, ...] | None, tuple[dict[str, str], ...] | None, list[str], str | None]:
    if not conceitos_ids:
        return (), (), [], None

    fichas, erro = _ler_fichas_da_classe("conceito", leitor=leitor)
    if erro is not None or fichas is None:
        return None, None, [], erro or "citações de conceito indisponíveis no fichário"

    indice = _indexar_conceitos(fichas)
    nomes: list[str] = []
    citados: list[dict[str, str]] = []
    codigos_vistos: set[str] = set()
    avisos: list[str] = []

    for ident in conceitos_ids:
        ficha = indice.get(ident)
        if ficha is None:
            avisos.append(f"citação conceito:{ident} ausente no fichário para chapéu '{slug_chapeu}'")
            continue

        dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else {}
        codigo = str(dados.get("codigo") or ident).strip()
        estado = str(ficha.get("estado") or "").strip().casefold()
        if estado == _ESTADO_FORA_DE_SERVICO:
            avisos.append(
                f"citação conceito:{codigo} fora de serviço ignorada no chapéu '{slug_chapeu}'"
            )
            continue

        nome = str(dados.get("nome-preferido") or dados.get("rotulo") or "").strip()
        if not nome:
            avisos.append(
                f"citação conceito:{codigo} sem nome preferido ignorada no chapéu '{slug_chapeu}'"
            )
            continue

        if codigo not in codigos_vistos:
            codigos_vistos.add(codigo)
            citados.append({"codigo": codigo, "nome": nome})
        if nome not in nomes:
            nomes.append(nome)

    return tuple(nomes), tuple(citados), avisos, None


def montar_copia_chapeu(
    slug_chapeu: str,
    *,
    casa_raiz: Path | None = None,
    leitor: Any = None,
) -> tuple[CopiaDoChapeu | None, list[str]]:
    """Monta a cópia do chapéu vestido a partir do fichário oficial sem chamar o acervo.

    `casa_raiz` permanece aceito por compatibilidade de assinatura com chamadores
    da abertura, mas não é lido. Em falha do leitor único, devolve `(None, [aviso])`.
    """
    del casa_raiz
    slug = _slug_de_chave(slug_chapeu, "chapeu")
    if not slug:
        return None, ["peça chapéu indisponível: slug de chapéu vazio"]

    cli = leitor if leitor is not None else ClienteLeitor()
    ficha, erro_ficha = _buscar_ficha_chapeu(slug, leitor=cli)
    if erro_ficha is not None or ficha is None:
        return None, [f"peça chapéu indisponível: {erro_ficha or 'ficha ausente'}"]

    versao_ficha = str(ficha.get("versao") or "").strip()
    conceitos_ids = _alvos_ligacao(ficha, "trata-de", classe_alvo="conceito")
    nomes, citados, avisos, erro_conceitos = _resolver_citacoes_conceitos(
        slug, conceitos_ids, leitor=cli
    )
    if erro_conceitos is not None or nomes is None or citados is None:
        return None, [f"peça chapéu indisponível: {erro_conceitos or 'fichário indisponível'}"]

    copia = CopiaDoChapeu(
        chapeu=slug,
        conceitos=nomes,
        conceitos_citados=citados,
        versao_ficha=versao_ficha,
    )
    return copia, avisos
