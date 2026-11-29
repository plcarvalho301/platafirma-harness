"""Formatação da fatia de campos de classes do catálogo para verbos multiclasse.

Extraído de `bin/_olaria/ajuda.py` para que `ontologia`, `casa` e o despachante
comum (`lib/ajuda/servir.py`) compartilhem uma única implementação.
"""
from __future__ import annotations

import json
import os
import textwrap
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

OLARIA_URL_PADRAO = "http://127.0.0.1:8103"
PRAZO_OLARIA_AJUDA_S = 3.0
HTTP_OK = 200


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


def _carregar_esquema_de_arquivo(caminho: Path) -> Mapping[str, Any] | None:
    try:
        import yaml as _yaml  # noqa: PLC0415
    except ModuleNotFoundError:
        return None
    try:
        texto_arq = caminho.read_text(encoding="utf-8")
    except OSError:
        return None
    if not texto_arq:
        return None
    lido = _yaml.safe_load(texto_arq)
    if isinstance(lido, Mapping) and isinstance(lido.get("esquema_classes"), Mapping):
        return lido["esquema_classes"]
    return None


def _carregar_esquema_olaria_vivo() -> Mapping[str, Any] | None:
    try:
        import terceiros_olaria  # noqa: PLC0415
    except ImportError:
        return None
    segredo = terceiros_olaria._ler_segredo("OLARIA_CHAVE", os.environ)
    if not segredo:
        return None
    base_url = str(os.environ.get("OLARIA_URL") or OLARIA_URL_PADRAO).strip()
    req = urllib.request.Request(
        base_url.rstrip("/") + "/ajuda",
        method="GET",
        headers={"Accept": "application/json", "X-Olaria-Chave": segredo},
    )
    try:
        with urllib.request.urlopen(req, timeout=PRAZO_OLARIA_AJUDA_S) as resp:
            if resp.status != HTTP_OK:
                return None
            bruto = resp.read().decode("utf-8", errors="replace")
        corpo = json.loads(bruto)
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None
    return corpo if isinstance(corpo, Mapping) and isinstance(corpo.get("classes"), Mapping) else None


def renderizar_ajuda_classe(
    verbo: str,
    classe: str,
    *,
    arvore: Path | None = None,
    corpo_ajuda: Mapping[str, Any] | None = None,
) -> tuple[str | None, str]:
    """Renderiza apenas os campos da classe pedida a partir de artefato compilado ou corpo fornecido."""
    corpo = corpo_ajuda
    if corpo is None:
        if arvore is not None:
            corpo = _carregar_esquema_de_arquivo(Path(arvore) / "registro" / "ajuda" / f"{verbo}.yaml")
        if corpo is None:
            override = (os.environ.get("PF_PROJECOES_DIR") or "").strip()
            if override:
                caminho_proj = Path(override) / "current" / "ajuda" / f"{verbo}.yaml"
            else:
                prod_raiz = (
                    os.environ.get("PROD_RAIZ")
                    or os.environ.get("PF_RELEASE_RAIZ")
                    or os.environ.get("PLATAFIRMA_RELEASE_RAIZ")
                    or "/opt/platafirma"
                ).strip()
                caminho_proj = Path(prod_raiz) / "projecoes" / "current" / "ajuda" / f"{verbo}.yaml"
            corpo = _carregar_esquema_de_arquivo(caminho_proj)
        if corpo is None and arvore is not None:
            corpo = _carregar_esquema_olaria_vivo()

    if not isinstance(corpo, Mapping):
        return None, f"esquema de classes indisponível para {verbo}"
    classes = corpo.get("classes")
    if not isinstance(classes, Mapping) or classe not in classes:
        disponiveis = ", ".join(sorted(map(str, classes))) if isinstance(classes, Mapping) else "(nenhuma)"
        return None, f"classe '{classe}' desconhecida em {verbo} (disponíveis: {disponiveis})"
    return texto_dos_campos(corpo, (classe,), prog=verbo).lstrip("\n"), ""
