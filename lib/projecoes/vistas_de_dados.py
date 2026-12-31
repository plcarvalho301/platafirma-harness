"""Compilador da projeção `vistas-de-dados.json` a partir das fichas de `vista`.

Monta uma linha por ficha de classe exatamente `vista`, com o que a ficha declara, as origens
que ela aponta pela ligação `deriva-de` (o conjunto e o substrato lidos na ficha de cada
distribuição, e o que o conjunto diz de si) e as distribuições onde ela se lê. Lê o registro de
cada vista pelo `caminho` da ficha e confere de onde a vista puxa contra as fichas de
distribuição, e a receita da ficha contra o registro das receitas. Nenhuma conferência barra a
compilação: cada uma vira uma linha em `avisos`.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from .compilador import (
    _alvos_ligacao,
    _escalar,
    _lista_texto,
    _primeiro_campo,
    _slug_da_ficha,
)

FICHAS_DA_PROJECAO: tuple[str, ...] = ("classe:vista", "classe:distribuicao", "classe:conjunto-de-dados")
REGISTRO_DAS_RECEITAS = "registro/analise-receitas.json"
_REPOSITORIO_HARNESS = "platafirma-harness"
_RE_CAMINHO_DO_REGISTRO = re.compile(
    r"^(?P<repositorio>platafirma-[a-z0-9]+(?:-[a-z0-9]+)*)"
    r"@(?P<arquivo>registro/vistas/[a-z0-9]+(?:-[a-z0-9]+)*\.yaml)$"
)
_CAMPOS_DA_ORIGEM: tuple[str, ...] = ("conjunto_de_dados", "distribuicao", "substrato")
# O caso que o leitor das receitas aplica quando `receita.yaml` não declara `caso`
# (`CASO_PADRAO` em lib/analise/receita.py); a cópia mostra o mesmo valor.
CASO_PADRAO = "instrucao-cumprida"
_RE_PASTA_DA_RECEITA = re.compile(r"^analise/[a-z0-9][a-z0-9_-]*$")
_RE_REPOSITORIO = re.compile(r"^platafirma-[a-z0-9]+(?:-[a-z0-9]+)*$")


@dataclass(frozen=True, slots=True)
class LugarDosRegistros:
    """Onde se lê a árvore de cada repositório: a pedida na compilação ou, sem ela, a release corrente."""

    raiz_producao: Path
    arvores: Mapping[str, Path] = field(default_factory=dict)

    def arvore_de(self, repositorio: str) -> Path:
        return self.arvores.get(repositorio) or self.raiz_producao / repositorio / "current"


@dataclass(frozen=True, slots=True)
class _Registro:
    """O registro de uma vista: o endereço `<repositorio>@<arquivo>`, o conteúdo lido ou o motivo de não ter lido."""

    endereco: str | None
    conteudo: Mapping[str, Any] | None
    falha: str


def fichas_de_vista(fichas: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Só as fichas de classe exatamente `vista`, ordenadas pela chave; tela, diagrama e índice ficam fora."""
    escolhidas = [
        f
        for f in fichas
        if str(f.get("chave") or "").startswith("vista:") and str(f.get("classe") or "vista") == "vista"
    ]
    return sorted(escolhidas, key=lambda f: str(f.get("chave")))


def _endereco_do_registro(ficha: Mapping[str, Any]) -> str | None:
    for item in _lista_texto(_primeiro_campo(ficha, "caminho")):
        if _RE_CAMINHO_DO_REGISTRO.fullmatch(item):
            return item
    return None


def _arquivo_do_registro(endereco: str, lugar: LugarDosRegistros) -> Path:
    partes = _RE_CAMINHO_DO_REGISTRO.fullmatch(endereco)
    if partes is None:
        raise ValueError(f"endereço de registro fora da forma: {endereco!r}")
    return lugar.arvore_de(partes["repositorio"]) / partes["arquivo"]


def _ler_registro(ficha: Mapping[str, Any], lugar: LugarDosRegistros) -> _Registro:
    endereco = _endereco_do_registro(ficha)
    if endereco is None:
        return _Registro(
            None, None, "o campo caminho da ficha não aponta <repositorio>@registro/vistas/<slug>.yaml"
        )
    arquivo = _arquivo_do_registro(endereco, lugar)
    try:
        conteudo = yaml.safe_load(arquivo.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        return _Registro(endereco, None, f"o registro {endereco} não se lê em {arquivo}: {exc}")
    if not isinstance(conteudo, Mapping):
        return _Registro(endereco, None, f"o registro {endereco} em {arquivo} não é um mapa")
    return _Registro(endereco, conteudo, "")


def _ler_receitas(lugar: LugarDosRegistros) -> tuple[dict[str, Mapping[str, Any]] | None, str]:
    """O registro das receitas, de nome para a entrada dele (tipo, repositório e pasta), ou o motivo da falha."""
    arquivo = lugar.arvore_de(_REPOSITORIO_HARNESS) / REGISTRO_DAS_RECEITAS
    try:
        documento = json.loads(arquivo.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"o registro das receitas não se lê em {arquivo}: {exc}"
    if not isinstance(documento, Mapping):
        return None, f"o registro das receitas em {arquivo} não é um mapa de receitas"
    return {
        str(nome): (entrada if isinstance(entrada, Mapping) else {})
        for nome, entrada in documento.items()
    }, ""


def _arquivo_da_receita(entrada: Mapping[str, Any], lugar: LugarDosRegistros) -> Path | None:
    """O `receita.yaml` da entrada do registro, ou None quando repositório ou pasta saem da forma."""
    repositorio = str(entrada.get("repositorio") or "")
    pasta = str(entrada.get("caminho") or "")
    if not (_RE_REPOSITORIO.fullmatch(repositorio) and _RE_PASTA_DA_RECEITA.fullmatch(pasta)):
        return None
    return lugar.arvore_de(repositorio) / pasta / "receita.yaml"


def _caso_da_receita(
    nome: str, entrada: Mapping[str, Any] | None, lugar: LugarDosRegistros
) -> tuple[dict[str, Any] | None, str]:
    """O caso que a receita declara, `{caso, declarado}`, ou o aviso de não ter lido `receita.yaml`.

    Sem o campo `caso`, vale `CASO_PADRAO` com `declarado: false`. A receita fora do registro
    fica sem caso, porque o aviso dela já sai na conferência da vista.
    """
    if entrada is None:
        return None, ""
    arquivo = _arquivo_da_receita(entrada, lugar)
    if arquivo is None:
        return None, f"o receita.yaml de {nome} não se lê: o registro não aponta <repositorio> e analise/<slug>"
    try:
        conteudo = yaml.safe_load(arquivo.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        return None, f"o receita.yaml de {nome} não se lê em {arquivo}: {exc}"
    if not isinstance(conteudo, Mapping):
        return None, f"o receita.yaml de {nome} em {arquivo} não é um mapa"
    caso = str(conteudo.get("caso") or "").strip()
    return ({"caso": caso, "declarado": True} if caso else {"caso": CASO_PADRAO, "declarado": False}), ""


def _casos_da_vista(
    ficha: Mapping[str, Any],
    receitas: Mapping[str, Mapping[str, Any]] | None,
    lugar: LugarDosRegistros,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """O caso de cada receita da ficha e o aviso de cada `receita.yaml` que não se leu."""
    casos: dict[str, dict[str, Any]] = {}
    avisos: list[str] = []
    if receitas is None:
        return casos, avisos
    for nome in _lista_texto(_primeiro_campo(ficha, "receita-de-analise")):
        caso, aviso = _caso_da_receita(nome, receitas.get(nome), lugar)
        if caso is not None:
            casos[nome] = caso
        if aviso:
            avisos.append(aviso)
    return casos, avisos


def digest_dos_registros(fichas: Sequence[Mapping[str, Any]], lugar: LugarDosRegistros) -> str:
    """Digest dos registros de vista, do registro das receitas e do `receita.yaml` de cada receita citada.

    O registro de outro repositório muda sem trocar a fornada nem as fontes do harness: sem este
    digest, a cópia seria reaproveitada com o conteúdo antigo.
    """
    lidos = {REGISTRO_DAS_RECEITAS: lugar.arvore_de(_REPOSITORIO_HARNESS) / REGISTRO_DAS_RECEITAS}
    receitas, _ = _ler_receitas(lugar)
    for ficha in fichas_de_vista(fichas):
        endereco = _endereco_do_registro(ficha)
        if endereco is not None:
            lidos[endereco] = _arquivo_do_registro(endereco, lugar)
        for nome in _lista_texto(_primeiro_campo(ficha, "receita-de-analise")):
            entrada = (receitas or {}).get(nome)
            arquivo = _arquivo_da_receita(entrada, lugar) if entrada is not None else None
            if arquivo is not None:
                lidos[f"receita:{nome}"] = arquivo
    h = hashlib.sha256()
    for rotulo, arquivo in sorted(lidos.items()):
        h.update(rotulo.encode("utf-8"))
        h.update(b"\0")
        try:
            h.update(arquivo.read_bytes())
        except OSError:
            h.update(b"\0ausente")
        h.update(b"\0")
    return h.hexdigest()


def _indexar(fichas: Sequence[Mapping[str, Any]], classe: str) -> dict[str, Mapping[str, Any]]:
    return {slug: f for f in fichas if (slug := _slug_da_ficha(f, classe))}


def _slugs_alvo(ficha: Mapping[str, Any], ligacao: str, classe: str) -> set[str]:
    prefixo = f"{classe}:"
    return {a.removeprefix(prefixo) for a in _alvos_ligacao(ficha, ligacao) if a.startswith(prefixo)}


def _texto(ficha: Mapping[str, Any], nome: str) -> str | None:
    valor = _escalar(_primeiro_campo(ficha, nome), None)
    texto = "" if valor is None else str(valor).strip()
    return texto or None


def _para_json(valor: Any) -> Any:
    """O YAML do leitor traz data como `date`; a cópia guarda o texto dela."""
    if isinstance(valor, Mapping):
        return {str(k): _para_json(v) for k, v in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [_para_json(v) for v in valor]
    if isinstance(valor, date):
        return valor.isoformat()
    return valor


def _lacunas(conjunto: Mapping[str, Any]) -> list[Any]:
    bruto = _primeiro_campo(conjunto, "lacuna", padrao=[])
    lista = bruto if isinstance(bruto, list) else [bruto]
    return [_para_json(item) for item in lista if item]


def _origens_da_ficha(
    ficha: Mapping[str, Any],
    distribuicoes: Mapping[str, Mapping[str, Any]],
    conjuntos: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Uma origem por conjunto de cada distribuição que a ficha aponta em `deriva-de`."""
    origens: list[dict[str, Any]] = []
    for slug_dist in sorted(_slugs_alvo(ficha, "deriva-de", "distribuicao")):
        dist = distribuicoes.get(slug_dist, {})
        substratos = sorted(_slugs_alvo(dist, "mora-em", "substrato"))
        for slug_conj in sorted(_slugs_alvo(dist, "distribui", "conjunto-de-dados")) or [None]:
            conjunto = conjuntos.get(slug_conj, {}) if slug_conj else {}
            origens.append(
                {
                    "distribuicao": slug_dist,
                    "conjunto_de_dados": slug_conj,
                    "substrato": substratos[0] if substratos else None,
                    "existe_desde": _texto(conjunto, "existe-desde"),
                    "lacunas": _lacunas(conjunto),
                }
            )
    return origens


def _linha_da_vista(
    ficha: Mapping[str, Any],
    registro: _Registro,
    distribuicoes: Mapping[str, Mapping[str, Any]],
    conjuntos: Mapping[str, Mapping[str, Any]],
    caso_por_receita: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    return {
        "chave": str(ficha.get("chave")),
        "rotulo": _texto(ficha, "rotulo"),
        "recorte": _texto(ficha, "recorte"),
        "publico": _texto(ficha, "publico"),
        "necessidade": _texto(ficha, "necessidade"),
        "raio": _texto(ficha, "raio"),
        "decisoes_que_informa": _lista_texto(_primeiro_campo(ficha, "decisoes-que-informa")),
        "receitas": _lista_texto(_primeiro_campo(ficha, "receita-de-analise")),
        "caso_por_receita": {nome: dict(caso) for nome, caso in caso_por_receita.items()},
        "conta": _texto(ficha, "conta"),
        "conferida_em": _texto(ficha, "conferida-em"),
        "conferida_contra": _texto(ficha, "conferida-contra"),
        "defeito": _lista_texto(_primeiro_campo(ficha, "defeito")),
        "origens": _origens_da_ficha(ficha, distribuicoes, conjuntos),
        "onde_ler": sorted(_slugs_alvo(ficha, "expoe", "distribuicao")),
        "registro": registro.endereco,
    }


def _origens_do_registro(conteudo: Mapping[str, Any]) -> tuple[dict[str, dict[str, str]], list[str]]:
    """As origens bem formadas do registro e o aviso de cada uma mal formada."""
    bruto = conteudo.get("origens")
    if bruto is None:
        return {}, []
    if not isinstance(bruto, Mapping):
        return {}, ["o bloco origens do registro não é um mapa de nome para origem"]
    boas: dict[str, dict[str, str]] = {}
    avisos: list[str] = []
    for nome, origem in bruto.items():
        campos = origem if isinstance(origem, Mapping) else {}
        faltam = [c for c in _CAMPOS_DA_ORIGEM if not str(campos.get(c) or "").strip()]
        if faltam:
            avisos.append(f"origem {nome}: falta {', '.join(faltam)}")
            continue
        boas[str(nome)] = {c: str(campos[c]).strip() for c in _CAMPOS_DA_ORIGEM}
    return boas, avisos


def _conferir_origem(
    nome: str,
    origem: Mapping[str, str],
    distribuicoes: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    slug_dist = origem["distribuicao"]
    dist = distribuicoes.get(slug_dist)
    if dist is None:
        return [f"origem {nome}: a distribuição {slug_dist} não tem ficha"]
    avisos: list[str] = []
    conjuntos = _slugs_alvo(dist, "distribui", "conjunto-de-dados")
    if origem["conjunto_de_dados"] not in conjuntos:
        avisos.append(
            f"origem {nome}: a distribuição {slug_dist} não distribui o conjunto "
            f"{origem['conjunto_de_dados']} (distribui: {', '.join(sorted(conjuntos)) or 'nenhum'})"
        )
    substratos = _slugs_alvo(dist, "mora-em", "substrato")
    if origem["substrato"] not in substratos:
        avisos.append(
            f"origem {nome}: a distribuição {slug_dist} não mora no substrato "
            f"{origem['substrato']} (mora em: {', '.join(sorted(substratos)) or 'nenhum'})"
        )
    return avisos


def _conferir_registro(
    ficha: Mapping[str, Any],
    registro: _Registro,
    distribuicoes: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    if registro.conteudo is None:
        return [registro.falha]
    origens, avisos = _origens_do_registro(registro.conteudo)
    if not origens and not avisos:
        if registro.conteudo.get("deriva_de"):
            avisos.append("o registro só diz deriva_de, que está descontinuado; falta o bloco origens")
        else:
            avisos.append("o registro não diz de onde a vista puxa: falta o bloco origens")
    for nome, origem in origens.items():
        avisos.extend(_conferir_origem(nome, origem, distribuicoes))
    da_ficha = _slugs_alvo(ficha, "deriva-de", "distribuicao")
    do_registro = {o["distribuicao"] for o in origens.values()}
    if origens and _alvos_ligacao(ficha, "deriva-de") and da_ficha != do_registro:
        avisos.append(
            f"a ficha aponta em deriva-de as distribuições {', '.join(sorted(da_ficha)) or 'nenhuma'}, "
            f"e o registro declara {', '.join(sorted(do_registro))}"
        )
    return avisos


def _conferir_vista(
    ficha: Mapping[str, Any],
    registro: _Registro,
    distribuicoes: Mapping[str, Mapping[str, Any]],
    receitas: Mapping[str, Mapping[str, Any]] | None,
) -> list[str]:
    avisos = _conferir_registro(ficha, registro, distribuicoes)
    if not _alvos_ligacao(ficha, "deriva-de"):
        avisos.append("a ficha não tem a ligação deriva-de, que diz de onde a vista puxa")
    if receitas is not None:
        avisos.extend(
            f"a receita {nome} do campo receita-de-analise não está em {REGISTRO_DAS_RECEITAS}"
            for nome in _lista_texto(_primeiro_campo(ficha, "receita-de-analise"))
            if nome not in receitas
        )
    return avisos


def compilar_vistas_de_dados(
    por_classe: Mapping[str, Sequence[Mapping[str, Any]]],
    lugar: LugarDosRegistros,
) -> dict[str, Any]:
    """Monta a cópia das fichas de vista e a lista dos avisos de origem e de receita."""
    distribuicoes = _indexar(por_classe.get("distribuicao", ()), "distribuicao")
    conjuntos = _indexar(por_classe.get("conjunto-de-dados", ()), "conjunto-de-dados")
    receitas, falha_receitas = _ler_receitas(lugar)
    avisos: list[dict[str, Any]] = []
    if falha_receitas:
        avisos.append({"vista": None, "aviso": falha_receitas})
    vistas: list[dict[str, Any]] = []
    for ficha in fichas_de_vista(por_classe.get("vista", ())):
        registro = _ler_registro(ficha, lugar)
        casos, avisos_de_caso = _casos_da_vista(ficha, receitas, lugar)
        vistas.append(_linha_da_vista(ficha, registro, distribuicoes, conjuntos, casos))
        chave = str(ficha.get("chave"))
        avisos.extend(
            {"vista": chave, "aviso": texto}
            for texto in [*_conferir_vista(ficha, registro, distribuicoes, receitas), *avisos_de_caso]
        )
    return {"vistas": vistas, "avisos": avisos}
