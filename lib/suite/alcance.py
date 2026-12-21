"""Cálculo canônico de alcance da mudança pelo mapa novo da Olaria (regra 2026.5231.r2).

Resolve arquivos alterados pelo `caminho` mais interno do componente (ou da biblioteca),
sobe o aninhamento de componentes (`faz-parte-de` entre componentes), alcança os serviços
por `compoe`, as stacks pela ligação `faz-parte-de` do serviço (nunca pelo prefixo da chave)
e as stacks que importam bibliotecas (`importa` lido ao contrário).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from suite.vinculo import normalizar_componente

ARQUIVOS_RAIO_TOTAL = frozenset(
    {
        "uv.lock",
        "pyproject.toml",
        "package.json",
        "package-lock.json",
        "requirements.txt",
        "requirements-teste.txt",
        "pytest.ini",
        "conftest.py",
        "setup.cfg",
        "tox.ini",
    }
)


@dataclass(frozen=True, slots=True)
class ResultadoAlcance:
    """Alcance calculado para uma lista de arquivos alterados no mapa novo."""

    componentes: tuple[str, ...]
    servicos: tuple[str, ...]
    stacks: tuple[str, ...]
    bibliotecas: tuple[str, ...]
    raio_total: bool
    motivos_raio_total: tuple[str, ...]
    stack_por_componente: Mapping[str, str]

    def como_dict(self) -> dict[str, Any]:
        return {
            "componentes": list(self.componentes),
            "servicos": list(self.servicos),
            "stacks": list(self.stacks),
            "bibliotecas": list(self.bibliotecas),
            "raio_total": self.raio_total,
            "motivos_raio_total": list(self.motivos_raio_total),
        }


@dataclass(frozen=True, slots=True)
class _IndiceMapa:
    prefixos_por_comp: dict[str, list[str]]
    compoe_por_comp: dict[str, set[str]]
    pais_por_comp: dict[str, set[str]]
    stacks_por_servico: dict[str, set[str]]
    bibs_por_comp: dict[str, set[str]]
    bibs_por_srv: dict[str, set[str]]
    prefixos_por_bib: dict[str, list[str]]
    stacks_por_bib: dict[str, set[str]]


def _lista_texto(valor: Any) -> list[str]:
    if valor is None:
        return []
    if isinstance(valor, str):
        limpo = valor.strip()
        return [limpo] if limpo else []
    if isinstance(valor, Mapping):
        alvo = str(valor.get("alvo") or valor.get("chave") or "").strip()
        return [alvo] if alvo else []
    if isinstance(valor, Iterable):
        saida: list[str] = []
        for item in valor:
            saida.extend(_lista_texto(item))
        return saida
    limpo = str(valor).strip()
    return [limpo] if limpo else []


def extrair_ligacoes_saida(ficha: Mapping[str, Any], nomes: Iterable[str]) -> list[str]:
    """Lê alvos de ligação de saída aceitando tanto `ligacoes.saida` quanto mapa plano."""
    ligs = ficha.get("ligacoes")
    if not isinstance(ligs, Mapping):
        return []
    saida = ligs.get("saida")
    encontrados: list[str] = []
    for nome in nomes:
        if isinstance(saida, Mapping):
            encontrados.extend(_lista_texto(saida.get(nome)))
        encontrados.extend(_lista_texto(ligs.get(nome)))
    return list(dict.fromkeys(encontrados))


def extrair_ligacoes_chegada(ficha: Mapping[str, Any], nomes: Iterable[str]) -> list[str]:
    """Lê origens de ligação de chegada em `ligacoes.chegada`."""
    ligs = ficha.get("ligacoes")
    if not isinstance(ligs, Mapping):
        return []
    chegada = ligs.get("chegada")
    if not isinstance(chegada, Mapping):
        return []
    encontrados: list[str] = []
    for nome in nomes:
        encontrados.extend(_lista_texto(chegada.get(nome)))
    return list(dict.fromkeys(encontrados))


def extrair_caminhos_ficha(ficha: Mapping[str, Any], *, repositorio: str = "") -> list[str]:
    """Extrai prefixos normalizados do campo `caminho`, respeitando prefixo `<repo>@` quando presente."""
    dados = ficha.get("dados")
    bruto = dados.get("caminho") if isinstance(dados, Mapping) else ficha.get("caminho")
    limpos: list[str] = []
    for item in _lista_texto(bruto):
        if "@" in item:
            repo_ref, rel = item.split("@", 1)
            repo_limpo = repo_ref.removeprefix("repositorio:").strip()
            if repositorio and repo_limpo and repo_limpo != repositorio:
                continue
            cand = rel.strip().strip("/")
        else:
            cand = item.strip().strip("/")
        if cand:
            limpos.append(cand)
    return list(dict.fromkeys(limpos))


def arquivo_sob_prefixo(arquivo: str, prefixo: str) -> bool:
    """True quando `arquivo` coincide com `prefixo` ou está sob o diretório dele."""
    arq = arquivo.strip("/")
    pref = prefixo.strip("/")
    return bool(pref) and (arq == pref or arq.startswith(f"{pref}/"))


def casar_prefixo_mais_interno(
    arquivo: str,
    prefixos_por_chave: Mapping[str, Sequence[str]],
) -> list[str]:
    """Devolve as chaves cujo `caminho` casa `arquivo` com o prefixo mais específico (mais longo)."""
    melhor_tam = -1
    escolhidos: list[str] = []
    for chave, prefs in prefixos_por_chave.items():
        tam_chave = -1
        for pref in prefs:
            if arquivo_sob_prefixo(arquivo, pref):
                tam_chave = max(tam_chave, len(pref.strip("/")))
        if tam_chave < 0:
            continue
        if tam_chave > melhor_tam:
            melhor_tam = tam_chave
            escolhidos = [chave]
        elif tam_chave == melhor_tam and chave not in escolhidos:
            escolhidos.append(chave)
    return escolhidos


def _norm_comp(valor: str) -> str:
    return normalizar_componente(valor) or valor.strip()


def cadeia_componentes_pai(comp: str, pais_por_comp: Mapping[str, Iterable[str]]) -> set[str]:
    """Retorna `comp` e todos os seus ancestrais via `faz-parte-de` entre componentes."""
    visitados: set[str] = set()
    fila = [comp]
    while fila:
        atual = fila.pop()
        if atual in visitados:
            continue
        visitados.add(atual)
        fila.extend(pai for pai in pais_por_comp.get(atual, ()) if pai not in visitados)
    return visitados


def _algum_componente_tem_repo(fichas_comp: Sequence[Mapping[str, Any]]) -> bool:
    return any(
        isinstance(f, Mapping) and bool(extrair_ligacoes_saida(f, ("versiona-se-em",)))
        for f in fichas_comp
    )


def _componente_no_repositorio(
    ficha: Mapping[str, Any],
    repositorio: str,
    *,
    filtrar_por_repo: bool,
) -> bool:
    if not repositorio or not filtrar_por_repo:
        return True
    repos = extrair_ligacoes_saida(ficha, ("versiona-se-em",))
    return f"repositorio:{repositorio}" in repos or repositorio in repos


def _indexar_componentes_mapa(
    fichas_comp: Sequence[Mapping[str, Any]],
    repositorio: str,
) -> tuple[dict[str, list[str]], dict[str, set[str]], dict[str, set[str]]]:
    filtrar_repo = _algum_componente_tem_repo(fichas_comp)
    prefixos: dict[str, list[str]] = {}
    compoe: dict[str, set[str]] = {}
    pais: dict[str, set[str]] = {}
    for ficha in fichas_comp:
        if not isinstance(ficha, Mapping):
            continue
        chave_raw = str(ficha.get("chave") or "").strip()
        if not chave_raw:
            continue
        comp = _norm_comp(chave_raw)
        compoe.setdefault(comp, set()).update(extrair_ligacoes_saida(ficha, ("compoe",)))
        pais.setdefault(comp, set()).update(
            _norm_comp(a)
            for a in extrair_ligacoes_saida(ficha, ("faz-parte-de",))
            if a.startswith("componente:")
        )
        if _componente_no_repositorio(ficha, repositorio, filtrar_por_repo=filtrar_repo):
            prefixos[comp] = extrair_caminhos_ficha(ficha, repositorio=repositorio)
    return prefixos, compoe, pais


def _indexar_servicos_e_stacks(
    fichas_srv: Sequence[Mapping[str, Any]],
    fichas_stack: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    stacks_por_srv: dict[str, set[str]] = {}
    conhecidos: set[str] = set()
    for ficha_srv in fichas_srv:
        if not isinstance(ficha_srv, Mapping):
            continue
        chave_srv = str(ficha_srv.get("chave") or "").strip()
        if not chave_srv:
            continue
        conhecidos.add(chave_srv)
        stacks = [a for a in extrair_ligacoes_saida(ficha_srv, ("faz-parte-de",)) if a.startswith("stack:")]
        if stacks:
            stacks_por_srv.setdefault(chave_srv, set()).update(stacks)

    stacks_por_bib: dict[str, set[str]] = {}
    for ficha_st in fichas_stack:
        if not isinstance(ficha_st, Mapping):
            continue
        chave_st = str(ficha_st.get("chave") or "").strip()
        if not chave_st:
            continue
        for bib in extrair_ligacoes_saida(ficha_st, ("importa",)):
            if bib.startswith("biblioteca:"):
                stacks_por_bib.setdefault(bib, set()).add(chave_st)
        for origem in extrair_ligacoes_chegada(ficha_st, ("faz-parte-de",)):
            if origem in conhecidos or origem.startswith("servico:"):
                stacks_por_srv.setdefault(origem, set()).add(chave_st)
    return stacks_por_srv, stacks_por_bib


def _indexar_bibliotecas(
    fichas_bib: Sequence[Mapping[str, Any]],
    repositorio: str,
    stacks_por_bib: dict[str, set[str]],
) -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, list[str]]]:
    bibs_comp: dict[str, set[str]] = {}
    bibs_srv: dict[str, set[str]] = {}
    prefixos_bib: dict[str, list[str]] = {}
    for ficha_bib in fichas_bib:
        if not isinstance(ficha_bib, Mapping):
            continue
        chave_bib = str(ficha_bib.get("chave") or "").strip()
        if not chave_bib:
            continue
        caminhos_bib = extrair_caminhos_ficha(ficha_bib, repositorio=repositorio)
        if caminhos_bib:
            prefixos_bib[chave_bib] = caminhos_bib
        for impl in extrair_ligacoes_saida(ficha_bib, ("implementado-por", "apoia-se-em")):
            if impl.startswith("componente:"):
                bibs_comp.setdefault(_norm_comp(impl), set()).add(chave_bib)
            elif impl:
                bibs_srv.setdefault(impl, set()).add(chave_bib)
        for st in extrair_ligacoes_chegada(ficha_bib, ("importa",)):
            if st.startswith("stack:"):
                stacks_por_bib.setdefault(chave_bib, set()).add(st)
    return bibs_comp, bibs_srv, prefixos_bib


def _indexar_mapa_alcance(
    fichas_comp: Sequence[Mapping[str, Any]],
    fichas_srv: Sequence[Mapping[str, Any]],
    fichas_stack: Sequence[Mapping[str, Any]],
    fichas_bib: Sequence[Mapping[str, Any]],
    *,
    repositorio: str = "",
) -> _IndiceMapa:
    prefixos_comp, compoe_comp, pais_comp = _indexar_componentes_mapa(fichas_comp, repositorio)
    stacks_srv, stacks_bib = _indexar_servicos_e_stacks(fichas_srv, fichas_stack)
    bibs_comp, bibs_srv, prefixos_bib = _indexar_bibliotecas(fichas_bib, repositorio, stacks_bib)
    return _IndiceMapa(
        prefixos_por_comp=prefixos_comp,
        compoe_por_comp=compoe_comp,
        pais_por_comp=pais_comp,
        stacks_por_servico=stacks_srv,
        bibs_por_comp=bibs_comp,
        bibs_por_srv=bibs_srv,
        prefixos_por_bib=prefixos_bib,
        stacks_por_bib=stacks_bib,
    )


def _expandir_componente(comp: str, indice: _IndiceMapa) -> tuple[set[str], set[str], set[str]]:
    cadeia = cadeia_componentes_pai(comp, indice.pais_por_comp)
    servicos: set[str] = set()
    bibliotecas: set[str] = set()
    for c in cadeia:
        servicos.update(indice.compoe_por_comp.get(c, ()))
        bibliotecas.update(indice.bibs_por_comp.get(c, ()))
    for srv in servicos:
        bibliotecas.update(indice.bibs_por_srv.get(srv, ()))
    stacks: set[str] = set()
    for srv in servicos:
        stacks.update(indice.stacks_por_servico.get(srv, ()))
    for bib in bibliotecas:
        stacks.update(indice.stacks_por_bib.get(bib, ()))
    return servicos, bibliotecas, stacks


def _mapear_arquivos_no_indice(
    arquivos_mudados: Sequence[str],
    indice: _IndiceMapa,
    vinculo_por_arquivo: Mapping[str, Any] | None,
) -> tuple[set[str], set[str], list[str]]:
    prefixos_combinados: dict[str, list[str]] = {
        **indice.prefixos_por_comp,
        **indice.prefixos_por_bib,
    }
    componentes: set[str] = set()
    bibliotecas_diretas: set[str] = set()
    motivos: list[str] = []

    for arq in arquivos_mudados:
        if Path(arq).name in ARQUIVOS_RAIO_TOTAL:
            motivos.append(f"arquivo-ambiente:{arq}")
        donos = casar_prefixo_mais_interno(arq, prefixos_combinados)
        if donos:
            for dono in donos:
                if dono in indice.prefixos_por_bib:
                    bibliotecas_diretas.add(dono)
                else:
                    componentes.add(dono)
            continue
        vinculo = vinculo_por_arquivo.get(arq) if vinculo_por_arquivo is not None else None
        comp_v = getattr(vinculo, "componente", None) if vinculo is not None else None
        if comp_v and comp_v in indice.prefixos_por_comp:
            componentes.add(comp_v)
            continue
        motivos.append(f"arquivo-fora-de-componente:{arq}")

    return componentes, bibliotecas_diretas, motivos


def calcular_alcance_mapa(
    arquivos_mudados: Sequence[str],
    fichas_comp: Sequence[Mapping[str, Any]],
    fichas_srv: Sequence[Mapping[str, Any]],
    fichas_stack: Sequence[Mapping[str, Any]],
    fichas_bib: Sequence[Mapping[str, Any]],
    *,
    repositorio: str = "",
    vinculo_por_arquivo: Mapping[str, Any] | None = None,
    exigir_compoe: bool = True,
) -> ResultadoAlcance:
    """Calcula componentes, serviços, stacks e bibliotecas alcançados pelos arquivos mudados."""
    indice = _indexar_mapa_alcance(
        fichas_comp,
        fichas_srv,
        fichas_stack,
        fichas_bib,
        repositorio=repositorio,
    )
    comps_mud, bibs_diretas, motivos = _mapear_arquivos_no_indice(
        arquivos_mudados,
        indice,
        vinculo_por_arquivo,
    )

    servicos_alc: set[str] = set()
    bibs_alc: set[str] = set(bibs_diretas)
    stacks_alc: set[str] = set()

    for comp in sorted(comps_mud):
        srvs_c, bibs_c, sts_c = _expandir_componente(comp, indice)
        if exigir_compoe and not srvs_c and not bibs_c:
            motivos.append(f"componente-sem-compoe:{comp}")
        servicos_alc.update(srvs_c)
        bibs_alc.update(bibs_c)
        stacks_alc.update(sts_c)

    for bib in bibs_diretas:
        stacks_alc.update(indice.stacks_por_bib.get(bib, ()))

    stack_por_comp: dict[str, str] = {}
    for comp in indice.compoe_por_comp:
        _, _, sts = _expandir_componente(comp, indice)
        if sts:
            stack_por_comp[comp] = min(sts).removeprefix("stack:")
        else:
            stack_por_comp[comp] = "harness"

    motivos_unicos = tuple(dict.fromkeys(motivos))
    return ResultadoAlcance(
        componentes=tuple(sorted(comps_mud)),
        servicos=tuple(sorted(servicos_alc)),
        stacks=tuple(sorted(stacks_alc)),
        bibliotecas=tuple(sorted(bibs_alc)),
        raio_total=bool(motivos_unicos),
        motivos_raio_total=motivos_unicos,
        stack_por_componente=stack_por_comp,
    )
