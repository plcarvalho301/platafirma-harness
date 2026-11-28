"""Formatação da fatia de campos de classes do catálogo para verbos multiclasse.

Extraído de `bin/_olaria/ajuda.py` para que `ontologia`, `casa` e o despachante
comum (`lib/ajuda/servir.py`) compartilhem uma única implementação.
"""
from __future__ import annotations

import textwrap
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


def _aceita(campo: Mapping[str, Any]) -> str:
    tipo = campo.get("tipo")
    if campo.get("dicionario"):
        valores = [str(v) for v in campo.get("valores") or []]
        lista = f" ({', '.join(valores)})" if valores else ""
        return f"um valor do dicionário {campo['dicionario']}{lista}"
    if tipo == "ligacao":
        destinos = [str(d) for d in campo.get("destinos") or []]
        categorias = [str(c) for c in campo.get("categorias_de_destino") or []]
        if destinos and categorias:
            return f"a chave humana de uma ficha de {', '.join(destinos)} (ou categoria {', '.join(categorias)})"
        if destinos:
            return f"a chave humana de uma ficha de {', '.join(destinos)}"
        if categorias:
            return f"a chave humana de uma ficha de categoria {', '.join(categorias)}"
        return "a chave humana de uma ficha de destino"
    return "texto livre"


def _quantidade(campo: Mapping[str, Any]) -> str:
    minimo = campo.get("minimo") or 0
    maximo = campo.get("maximo")
    return f"{minimo} a {maximo if maximo is not None else 'n'}"


def _campo_de_ficha(campo: Mapping[str, Any]) -> str:
    obrigatorio = "obrigatório" if campo.get("obrigatorio") else "opcional"
    return (
        f"    {campo.get('campo')} · {campo.get('tipo')} · {obrigatorio} · "
        f"{_quantidade(campo)} · {_aceita(campo)} · exemplo {campo.get('exemplo')}"
    )


def _montar_exemplo(slug: str, campos: Sequence[Mapping[str, Any]], *, so_ensaiaveis: bool) -> list[str]:
    uteis = [c for c in campos if c.get("tipo") != "secao"]
    if not uteis:
        return []
    if so_ensaiaveis:
        if any(not c.get("ensaiavel") for c in uteis if c.get("obrigatorio")):
            return []
        uteis = [c for c in uteis if c.get("ensaiavel")]
        if not uteis:
            return []
    dados = [c for c in uteis if c.get("tipo") != "ligacao"]
    ligacoes = [c for c in uteis if c.get("tipo") == "ligacao"]
    linhas = ["fichas:", f"- classe: {slug}", f"  chave: {slug}:exemplo"]
    if dados:
        linhas += ["  dados:"] + [f"    {c['campo']}: {c.get('exemplo')}" for c in dados]
    if ligacoes:
        linhas += ["  ligacoes:"] + [f"    {c['campo']}: {c.get('exemplo')}" for c in ligacoes]
    return linhas


def _exemplo_de_ficha(classes: Mapping[str, Any]) -> list[str]:
    for so_ensaiaveis in (True, False):
        for slug in sorted(classes):
            bruto = classes[slug]
            if not isinstance(bruto, Sequence) or isinstance(bruto, (str, bytes)):
                continue
            campos = [c for c in bruto if isinstance(c, Mapping)]
            linhas = _montar_exemplo(slug, campos, so_ensaiaveis=so_ensaiaveis)
            if linhas:
                return linhas
    return []


def _formatar_catalogo(catalogo: Mapping[str, Any]) -> list[str]:
    saida = ["", "campos dos itens de catálogo (nome · obrigatório ou opcional):"]
    for tipo in sorted(catalogo):
        bloco = catalogo[tipo]
        if not isinstance(bloco, Mapping):
            continue
        saida.append(f"  {tipo}:")
        saida += [f"    {nome} · obrigatório" for nome in bloco.get("obrigatorios") or []]
        saida += [f"    {nome} · opcional" for nome in bloco.get("opcionais") or []]
    return saida


def _formatar_classes(classes: Mapping[str, Any], pedidas: Sequence[str], prog: str) -> list[str]:
    saida: list[str] = []
    escolhidas = [slug for slug in dict.fromkeys(str(p) for p in pedidas) if slug in classes]
    if escolhidas:
        for slug in escolhidas:
            saida.append("")
            saida.append(
                f"campos da ficha de {slug} (nome · tipo · obrigatoriedade · quantos · valores aceitos · exemplo):"
            )
            bruto = classes[slug]
            if isinstance(bruto, Sequence) and not isinstance(bruto, (str, bytes)):
                saida += [_campo_de_ficha(c) for c in bruto if isinstance(c, Mapping)]
        fonte_do_exemplo: Mapping[str, Any] = {slug: classes[slug] for slug in escolhidas}
    else:
        saida.append("")
        saida.append(f"classes gravadas ({len(classes)}); os campos da ficha de uma saem com `{prog} --help <classe>`:")
        lista = ", ".join(sorted(map(str, classes)))
        quebradas = textwrap.wrap(lista, width=110, break_on_hyphens=False, break_long_words=False)
        saida += [f"  {linha}" for linha in quebradas]
        fonte_do_exemplo = classes

    exemplo = _exemplo_de_ficha(fonte_do_exemplo)
    if exemplo:
        saida += ["", "uma ficha preenchida:"] + [f"  {linha}" for linha in exemplo]
    return saida


def texto_dos_campos(corpo: Mapping[str, Any], pedidas: Sequence[str] = (), *, prog: str = "ontologia") -> str:
    """Formata envelope, catálogo e campos das classes pedidas (ou apenas a lista de classes)."""
    saida = [
        "",
        "a mudança é um mapa com estas chaves, nesta ordem (chave fora delas faz o YAML não se ler):",
        "  " + ", ".join(map(str, corpo.get("envelope") or [])),
    ]
    catalogo = corpo.get("catalogo")
    if isinstance(catalogo, Mapping) and catalogo:
        saida.extend(_formatar_catalogo(catalogo))
    classes = corpo.get("classes")
    if isinstance(classes, Mapping) and classes:
        saida.extend(_formatar_classes(classes, pedidas, prog))
    return "\n".join(saida) + "\n"


def renderizar_ajuda_classe(
    verbo: str,
    classe: str,
    *,
    arvore: Path | None = None,
    corpo_ajuda: Mapping[str, Any] | None = None,
) -> tuple[str | None, str]:
    """Renderiza apenas os campos da classe pedida a partir de artefato compilado ou corpo fornecido."""
    corpo = corpo_ajuda
    if corpo is None and arvore is not None:
        try:
            import yaml as _yaml
        except ModuleNotFoundError:
            _yaml = None  # type: ignore[assignment]
        caminho = Path(arvore) / "registro" / "ajuda" / f"{verbo}.yaml"
        if _yaml is not None:
            try:
                texto_arq = caminho.read_text(encoding="utf-8")
            except OSError:
                texto_arq = ""
            if texto_arq:
                lido = _yaml.safe_load(texto_arq)
                if isinstance(lido, Mapping) and isinstance(lido.get("esquema_classes"), Mapping):
                    corpo = lido["esquema_classes"]

    if not isinstance(corpo, Mapping):
        return None, f"esquema de classes indisponível para {verbo}"
    classes = corpo.get("classes")
    if not isinstance(classes, Mapping) or classe not in classes:
        disponiveis = ", ".join(sorted(map(str, classes))) if isinstance(classes, Mapping) else "(nenhuma)"
        return None, f"classe '{classe}' desconhecida em {verbo} (disponíveis: {disponiveis})"
    return texto_dos_campos(corpo, (classe,), prog=verbo).lstrip("\n"), ""
