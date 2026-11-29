"""Mapa único da próxima chamada (`proximo`) nas recusas de saída 1.

Calcula a chamada concreta a partir de `(ato, classe, chave)` e das ligações
`aceita` e `alcanca` dos verbos:
- objeto inexistente de classe `obra` -> `busca buscar <termo>`
- objeto inexistente de qualquer classe de ficha -> `busca consultar <nome>`
- classe fora do verbo atual -> verbo dono que aceita o ato e alcança a classe
- classe sem nenhum verbo que a alcance -> `proximo` vazio e `cura` explicando a lacuna no fichário
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

try:
    import yaml as _yaml
except ModuleNotFoundError:  # pragma: no cover
    _yaml = None  # type: ignore[assignment]

_FORMA_PARA_ATO_CATALOGO: dict[str, str] = {
    "ler": "ler",
    "listar": "ler",
    "consultar": "ler",
    "procurar": "ler",
    "buscar": "ler",
    "estado": "ler",
    "gravar": "escrever",
    "criar": "escrever",
    "trocar": "escrever",
    "retirar": "escrever",
    "restaurar": "escrever",
    "escrever": "escrever",
    "editar": "escrever",
    "ensaiar": "escrever",
    "apagar": "apagar",
    "recompor": "apagar",
    "verificar": "verificar",
    "conferir": "verificar",
    "rodar": "verificar",
    "despachar": "despachar",
}


@dataclass(frozen=True, slots=True)
class VinculoVerbo:
    """Ligações `aceita` (slugs de ato) e `alcanca` (slugs de classe) de um verbo."""

    verbo: str
    aceita: frozenset[str]
    alcanca: frozenset[str]


@dataclass(frozen=True, slots=True)
class ContextoMapa:
    """Contexto opcional para resolver a próxima chamada em saída 1."""

    vinculos: Mapping[str, VinculoVerbo] | None = None
    verbo_atual: str = ""
    objeto_inexistente: bool = False
    arvore: Path | None = None


@dataclass(frozen=True, slots=True)
class ResolucaoProximo:
    """Resultado do cálculo de `proximo` e eventual complemento de `cura` na saída 1."""

    proximo: str
    cura_alcance: str = ""


def normalizar_ato_catalogo(ato: str) -> str:
    """Reduz chave `ato:<slug>` ou forma operacional ao slug do ato de catálogo."""
    limpo = ato.strip().removeprefix("ato:")
    return _FORMA_PARA_ATO_CATALOGO.get(limpo, limpo)


def cura_alcance_ausente(classe: str) -> str:
    """Texto de `cura` quando nenhum verbo declara `alcanca` para `classe` no fichário."""
    alvo = classe.strip() or "(sem classe)"
    return (
        f"Falta gravar no fichário qual verbo alcança a classe '{alvo}' "
        f"(ligação `alcanca` na ficha do verbo dono)."
    )


def carregar_mapa_vinculos(arvore: Path | None = None) -> dict[str, VinculoVerbo]:
    """Lê `projecoes/current/ajuda/mapa.yaml` (ou `<arvore>/registro/ajuda/mapa.yaml` em teste), ou devolve mapa vazio."""
    if _yaml is None:
        return {}

    caminho: Path | None = None
    if arvore is not None:
        cand_local = Path(arvore) / "registro" / "ajuda" / "mapa.yaml"
        if cand_local.is_file():
            caminho = cand_local
    if caminho is None:
        override = (os.environ.get("PF_PROJECOES_DIR") or "").strip()
        if override:
            cand_proj = Path(override) / "current" / "ajuda" / "mapa.yaml"
        else:
            prod_raiz = (
                os.environ.get("PROD_RAIZ")
                or os.environ.get("PF_RELEASE_RAIZ")
                or os.environ.get("PLATAFIRMA_RELEASE_RAIZ")
                or "/opt/platafirma"
            ).strip()
            cand_proj = Path(prod_raiz) / "projecoes" / "current" / "ajuda" / "mapa.yaml"
        if cand_proj.is_file():
            caminho = cand_proj
    if caminho is None:
        return {}
    bruto = _yaml.safe_load(caminho.read_text(encoding="utf-8"))
    if not isinstance(bruto, Mapping):
        return {}
    verbos_brutos = bruto.get("verbos")
    if not isinstance(verbos_brutos, Mapping):
        return {}
    saida: dict[str, VinculoVerbo] = {}
    for slug, info in verbos_brutos.items():
        if not isinstance(info, Mapping):
            continue
        aceita_raw = info.get("aceita") or ()
        alcanca_raw = info.get("alcanca") or ()
        aceita = frozenset(str(x).removeprefix("ato:").strip() for x in aceita_raw if str(x).strip())
        alcanca = frozenset(str(x).strip() for x in alcanca_raw if str(x).strip())
        nome = str(slug).strip()
        if nome:
            saida[nome] = VinculoVerbo(verbo=nome, aceita=aceita, alcanca=alcanca)
    return saida


def resolver_saida_1(
    ato: str,
    classe: str,
    chave: str = "",
    *,
    contexto: ContextoMapa | None = None,
) -> ResolucaoProximo:
    """Calcula `proximo` e eventual `cura` de alcance ausente para recusas de saída 1."""
    ctx = contexto or ContextoMapa()
    classe_limpa = classe.strip()
    chave_limpa = chave.strip()

    if ctx.objeto_inexistente:
        alvo_busca = chave_limpa.split(":", 1)[-1].strip() if ":" in chave_limpa else chave_limpa
        if classe_limpa in ("obra", "pagina-de-wiki"):
            termo = alvo_busca or "<termo>"
            return ResolucaoProximo(proximo=f"busca buscar {termo}")
        if classe_limpa == "objeto":
            return ResolucaoProximo(
                proximo="",
                cura_alcance="Objeto do balde é endereçado por sha256 imutável e não é ficha consultável por nome.",
            )
        nome = alvo_busca or classe_limpa or "<nome>"
        return ResolucaoProximo(proximo=f"busca consultar {nome}")

    mapa = dict(ctx.vinculos) if ctx.vinculos is not None else carregar_mapa_vinculos(ctx.arvore)
    if not classe_limpa:
        return ResolucaoProximo(proximo="", cura_alcance=cura_alcance_ausente(classe_limpa))

    alcancam_classe = sorted(
        (v for v in mapa.values() if classe_limpa in v.alcanca),
        key=lambda v: v.verbo,
    )
    if not alcancam_classe:
        return ResolucaoProximo(proximo="", cura_alcance=cura_alcance_ausente(classe_limpa))

    ato_limpo = ato.strip().removeprefix("ato:")
    ato_cat = normalizar_ato_catalogo(ato_limpo)
    candidatos = [
        v for v in alcancam_classe
        if v.verbo != ctx.verbo_atual and (ato_cat in v.aceita or ato_limpo in v.aceita)
    ]
    if not candidatos:
        candidatos = [
            v for v in alcancam_classe
            if ato_cat in v.aceita or ato_limpo in v.aceita
        ]
    if not candidatos:
        return ResolucaoProximo(proximo="")

    dono = candidatos[0].verbo
    verbo_ato = ato_limpo or ato_cat or "ler"
    alvo = chave_limpa or classe_limpa
    return ResolucaoProximo(proximo=f"{dono} {verbo_ato} {alvo}".strip())


def proxima_chamada_saida_1(
    ato: str,
    classe: str,
    chave: str = "",
    *,
    contexto: ContextoMapa | None = None,
) -> str:
    """Devolve apenas a string `proximo` para recusas de saída 1."""
    return resolver_saida_1(ato, classe, chave, contexto=contexto).proximo
