"""conceito.py — resolução de conceitos declarados do tesauro via `api:acervo`.

Consome `ClienteAcervo` (`lib/acervo/cliente.py`) como cliente HTTP único do tesauro,
sem subprocessos do CLI legado nem abertura direta de banco.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from acervo.cliente import ClienteAcervo, ErroAPI

_RE_SLUG_OU_CODIGO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*$")
_RE_CODIGO_TESAURO = re.compile(r"^c\d+$", re.IGNORECASE)
_PRAZO_ACERVO = 4.0
_SAIDA_INDISPONIVEL = 3
_SAIDA_INDETERMINAVEL = 5
_SAIDAS_DEPENDENCIA = (_SAIDA_INDISPONIVEL, _SAIDA_INDETERMINAVEL)
_PREFIXO_CONCEITO = "conceito:"
_PAGINA_CATALOGO = 200
_MAX_PAGINAS_CATALOGO = 50


class ErroDependenciaConceito(Exception):
    """Falha de disponibilidade ou prazo ao consultar a API do acervo."""

    def __init__(self, saida: int, codigo: str, cura: str) -> None:
        super().__init__(cura)
        self.saida = saida
        self.codigo = codigo
        self.cura = cura


@dataclass(frozen=True)
class ConceitoDeclarado:
    """Conceito declarado resolvido pelo tesauro (`api:acervo`)."""

    id: str
    slug: str
    rotulo: str
    definicao: str
    versao: str
    outros_rotulos: tuple[str, ...] = ()
    natureza: str | None = None
    estatuto: str | None = None
    mais_amplo: str | None = None
    mais_amplo_tipo: str | None = None
    obras_vivas: int = 0
    passo: int = 4

    @property
    def chave(self) -> str:
        return f"conceito:{self.slug}"

    @property
    def chave_casa(self) -> str | None:
        return f"conceito:{self.id}" if self.id else None


ResolvedorConceito = Callable[[str], list[ConceitoDeclarado]]


def normalizar_termo(texto: str) -> str:
    """Normalização equivalente a `casa.normalizar`: NFD sem marcas U+0300..U+036F, ASCII minúsculo."""
    decomp = unicodedata.normalize("NFD", texto or "")
    sem_marcas = "".join(ch for ch in decomp if not (0x0300 <= ord(ch) <= 0x036F))
    minusc = "".join(chr(ord(ch) + 32) if "A" <= ch <= "Z" else ch for ch in sem_marcas)
    return re.sub(r"[^a-z0-9]+", " ", minusc).strip()


def _obter_cliente(cliente: ClienteAcervo | None, prazo: float) -> ClienteAcervo:
    return cliente if cliente is not None else ClienteAcervo(prazo_s=prazo)


def _propagar_dependencia(exc: ErroAPI) -> None:
    if exc.saida in _SAIDAS_DEPENDENCIA:
        codigo = "prazo-estourado" if exc.saida == _SAIDA_INDETERMINAVEL else "dependencia-indisponivel"
        raise ErroDependenciaConceito(exc.saida, codigo, f"não consegui olhar o tesauro na API do acervo: {exc}") from None


def _outros_rotulos_de(bruto: Mapping[str, Any]) -> tuple[str, ...]:
    outros: list[str] = []
    for item in bruto.get("nomes") or ():
        if isinstance(item, Mapping) and item.get("tipo") != "preferido":
            txt = item.get("forma")
            if isinstance(txt, str) and txt.strip() and txt.strip() not in outros:
                outros.append(txt.strip())
    for chave in ("rotulos_alternativos", "outros_rotulos"):
        val = bruto.get(chave)
        if isinstance(val, list):
            for item in val:
                txt = item.get("rotulo") if isinstance(item, Mapping) else item
                if isinstance(txt, str) and txt.strip() and txt.strip() not in outros:
                    outros.append(txt.strip())
    return tuple(outros)


def _conceito_de_json(bruto: Mapping[str, Any], *, passo: int = 4) -> ConceitoDeclarado | None:
    codigo = str(bruto.get("codigo") or bruto.get("slug") or "").strip()
    if not codigo:
        return None
    ficha = bruto.get("ficha") if isinstance(bruto.get("ficha"), Mapping) else {}
    verbete = bruto.get("verbete") if isinstance(bruto.get("verbete"), Mapping) else {}
    rotulo = str(ficha.get("nome_preferido") or bruto.get("rotulo") or codigo).strip()
    definicao = str(
        verbete.get("abertura") or ficha.get("pergunta_competencia") or bruto.get("definicao") or ""
    ).strip()
    pais = bruto.get("pais") if isinstance(bruto.get("pais"), list) else []
    primeiro_pai = next((p for p in pais if isinstance(p, Mapping) and int(p.get("profundidade") or 1) == 1), None)
    obras = bruto.get("obras") if isinstance(bruto.get("obras"), list) else []
    obras_vivas = len(obras) if obras else int(bruto.get("obras_vivas") or bruto.get("obras_ancora") or 0)
    return ConceitoDeclarado(
        id=codigo,
        slug=codigo,
        rotulo=rotulo,
        definicao=definicao,
        versao=str(bruto.get("versao") or "").strip() or "0",
        outros_rotulos=_outros_rotulos_de(bruto),
        natureza=str(ficha.get("natureza") or bruto.get("natureza")).strip() if (ficha.get("natureza") or bruto.get("natureza")) else None,
        estatuto=str(ficha.get("estatuto") or bruto.get("estatuto")).strip() if (ficha.get("estatuto") or bruto.get("estatuto")) else None,
        mais_amplo=str(primeiro_pai.get("codigo")).strip() if primeiro_pai and primeiro_pai.get("codigo") else None,
        mais_amplo_tipo=str(primeiro_pai.get("tipo")).strip() if primeiro_pai and primeiro_pai.get("tipo") else None,
        obras_vivas=obras_vivas,
        passo=passo,
    )


def _passo_casamento(norm_termo: str, c: ConceitoDeclarado) -> int | None:
    if normalizar_termo(c.rotulo) == norm_termo:
        return 2
    if any(normalizar_termo(alt) == norm_termo for alt in c.outros_rotulos):
        return 3
    if normalizar_termo(c.slug) == norm_termo:
        return 4
    return None


def ler_conceito(
    chave_ou_slug: str,
    *,
    bin_acervo: Path | None = None,
    prazo: float = _PRAZO_ACERVO,
    cliente: ClienteAcervo | None = None,
) -> ConceitoDeclarado | None:
    """Lê um conceito exato do tesauro por `conceito:<codigo>` ou `<codigo>` via `api:acervo`."""
    del bin_acervo
    bruto = (chave_ou_slug or "").strip()
    if bruto.lower().startswith(_PREFIXO_CONCEITO):
        bruto = bruto[len(_PREFIXO_CONCEITO) :].strip()
    if not bruto or not _RE_SLUG_OU_CODIGO.fullmatch(bruto):
        return None
    cli = _obter_cliente(cliente, prazo)
    try:
        resp = cli.ler_conceito(bruto.lower() if _RE_CODIGO_TESAURO.fullmatch(bruto) else bruto)
    except ErroAPI as exc:
        _propagar_dependencia(exc)
        return None
    dados = resp.dados
    return _conceito_de_json(dados, passo=4) if isinstance(dados, Mapping) else None


def buscar_conceitos_por_nome(
    termo: str,
    *,
    bin_acervo: Path | None = None,
    prazo: float = _PRAZO_ACERVO,
    cliente: ClienteAcervo | None = None,
) -> list[ConceitoDeclarado]:
    """Resolve `termo` por igualdade normalizada contra código, nome preferido ou variantes do tesauro."""
    del bin_acervo
    limpo = (termo or "").strip()
    if not limpo:
        return []

    if limpo.lower().startswith(_PREFIXO_CONCEITO) or _RE_CODIGO_TESAURO.fullmatch(limpo):
        achado = ler_conceito(limpo, prazo=prazo, cliente=cliente)
        return [achado] if achado is not None else []

    norm = normalizar_termo(limpo)
    if not norm:
        return []

    cli = _obter_cliente(cliente, prazo)
    try:
        resp = cli.listar_conceitos({"termo": limpo, "limite": _PAGINA_CATALOGO, "campos": "codigo,ficha,nomes,versao,estado"})
    except ErroAPI as exc:
        _propagar_dependencia(exc)
        return []

    dados = resp.dados if isinstance(resp.dados, Mapping) else {}
    itens = dados.get("itens")
    if not isinstance(itens, list):
        return []

    casados: list[ConceitoDeclarado] = []
    vistos: set[str] = set()
    for it in itens:
        if not isinstance(it, Mapping):
            continue
        parcial = _conceito_de_json(it)
        if parcial is None or parcial.slug in vistos:
            continue
        passo = _passo_casamento(norm, parcial)
        if passo is None:
            continue
        vistos.add(parcial.slug)
        completo = ler_conceito(parcial.slug, prazo=prazo, cliente=cli) or parcial
        casados.append(replace(completo, passo=passo))

    casados.sort(key=lambda c: (c.passo, c.slug))
    return casados


def catalogo_conceitos_para_motor(
    cliente: ClienteAcervo | None = None,
    *,
    prazo: float = _PRAZO_ACERVO,
) -> list[dict[str, Any]]:
    """Pagina o catálogo de conceitos em `api:acervo` no formato aceito por `retorno.resolver_conceitos`."""
    cli = _obter_cliente(cliente, prazo)
    saida: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(_MAX_PAGINAS_CATALOGO):
        params: dict[str, Any] = {"limite": _PAGINA_CATALOGO, "campos": "codigo,ficha,nomes"}
        if cursor is not None:
            params["cursor"] = cursor
        dados = cli.listar_conceitos(params).dados
        if not isinstance(dados, Mapping):
            break
        for it in dados.get("itens") or ():
            if not isinstance(it, Mapping):
                continue
            cod = str(it.get("codigo") or "").strip()
            if not cod:
                continue
            ficha = it.get("ficha") if isinstance(it.get("ficha"), Mapping) else {}
            saida.append({
                "slug": cod,
                "rotulo": str(ficha.get("nome_preferido") or cod).strip(),
                "outros_rotulos": list(_outros_rotulos_de(it)),
            })
        prox = dados.get("proximo")
        if prox is None:
            break
        cursor = str(prox)
    return saida


def montar_ficha_conceito(
    conceito: ConceitoDeclarado,
    *,
    ficha_casa: Mapping[str, Any] | None = None,
    com_ligacoes: bool = True,
) -> dict[str, Any]:
    """Monta a representação estruturada do conceito, combinando tesauro e ligações da casa."""
    corpo: dict[str, Any] = {
        "chave": conceito.chave,
        "classe": "conceito",
        "id": conceito.id,
        "slug": conceito.slug,
        "rotulo": conceito.rotulo,
        "definicao": conceito.definicao,
        "natureza": conceito.natureza,
        "estatuto": conceito.estatuto,
        "mais_amplo": conceito.mais_amplo,
        "mais_amplo_tipo": conceito.mais_amplo_tipo,
        "rotulos_alternativos": list(conceito.outros_rotulos),
        "obras_vivas": conceito.obras_vivas,
        "versao": conceito.versao,
    }
    if ficha_casa and ficha_casa.get("chave"):
        corpo["chave_casa"] = str(ficha_casa["chave"])
    if com_ligacoes:
        ligs = ficha_casa.get("ligacoes") if isinstance(ficha_casa, Mapping) else None
        if isinstance(ligs, Mapping):
            corpo["ligacoes"] = {
                "saida": dict(sorted((ligs.get("saida") or {}).items())),
                "chegada": dict(sorted((ligs.get("chegada") or {}).items())),
            }
        else:
            corpo["ligacoes"] = {"saida": {}, "chegada": {}}
    return corpo
