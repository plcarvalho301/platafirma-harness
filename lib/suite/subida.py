"""Cálculo de raio e seleção de testes da guarda da subida (#4509).

Módulo estritamente aditivo para o ponto de entrada da guarda da subida no motor
da suíte de testes (`julgar_guarda_subida`), sem alterar nem endurecer o portão
ou a guarda da sincronização vigentes (Políticas 0004 e 0007).
"""
from __future__ import annotations

import ast
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from stack_declara import componentes_declarados, servicos_declarados
from suite.admissao import OlariaIndisponivelErro
from suite.alcance import (
    ARQUIVOS_RAIO_TOTAL,
    cadeia_componentes_pai,
    calcular_alcance_mapa,
    casar_prefixo_mais_interno,
)
from suite.alcance import (
    arquivo_sob_prefixo as _arquivo_sob_prefixo,
    extrair_caminhos_ficha as _extrair_caminhos_ficha,
    extrair_ligacoes_saida as _extrair_ligacoes_saida,
)
from suite.consulta import _resolver_leitor, inferir_classe_entidade
from suite.selecao import PASTAS_IGNORADAS, descobrir_arquivos_teste
from suite.vinculo import VinculoArquivo, ler_vinculo, normalizar_componente

_PASTAS_ALVO_VERIFICA: tuple[str, ...] = (
    "registro/",
    "contratos/",
    "politica-acesso/",
    "instancias/",
    "referencias/",
)
_PREFIXOS_RAIZ_PYTHON: tuple[str, ...] = ("lib/", "src/")
_LIGACOES_EXPOSICAO: tuple[str, ...] = ("expoe", "fornece", "oferece")
# Filhas de `padrao-de-interface` na Olaria. A classe mãe não tem ficha, e a leitura é por classe
# exata; `biblioteca` se lê à parte, no cálculo do alcance.
_CLASSES_INTERFACE: tuple[str, ...] = (
    "api",
    "arranque",
    "declaracao",
    "diagrama",
    "esquema",
    "habilidade",
    "indice",
    "login",
    "recepcao",
    "tela",
    "verbo",
    "vista",
)
_LIGACOES_DONO_INTERFACE: tuple[str, ...] = (
    "implementado-por",
    "apoia-se-em",
    "exposta-por",
    "fornecida-por",
    "pertence-a",
)


class LeitorRaioSubida(Protocol):
    """Protocolo de leitura das fichas da Olaria para o cálculo de raio da subida."""

    def ler_fichas(self, classe: str) -> list[dict[str, Any]]: ...


@dataclass(frozen=True, slots=True)
class ConsumoAusente:
    """Chamada ou importação entre componentes sem ligação `consome` declarada."""

    origem: str
    destino: str
    arquivo: str
    evidencia: str


@dataclass(frozen=True, slots=True)
class RaioSubida:
    """Resultado imutável do cálculo de raio detectado na guarda da subida."""

    componentes_alterados: tuple[str, ...]
    componentes_excedentes: tuple[str, ...]
    consumidores_por_consome: tuple[str, ...]
    consumidores_por_import: tuple[str, ...]
    consumidores_por_verifica: tuple[str, ...]
    dependentes_nao_tocados: tuple[str, ...]
    consumos_ausentes: tuple[ConsumoAusente, ...]
    raio_total: bool
    motivos_raio_total: tuple[str, ...]
    fichas_consumidores: tuple[str, ...]
    fichas_incidentes_no_raio: tuple[str, ...]
    fichas_incidentes_fora_do_raio: tuple[str, ...]
    componente_por_ficha: tuple[tuple[str, str], ...] = ()
    servicos_alcancados: tuple[str, ...] = ()
    stacks_alcancadas: tuple[str, ...] = ()
    bibliotecas_alcancadas: tuple[str, ...] = ()

    def componente_da_ficha(self, chave_ficha: str) -> str | None:
        """Devolve o componente dono da ficha informada, quando mapeado."""
        for ficha, comp in self.componente_por_ficha:
            if ficha == chave_ficha:
                return comp
        return None


@dataclass(slots=True)
class _InfoFichaTeste:
    chave: str
    componente: str
    verifica: str | None
    tem_caso_sem_exige: bool = False
    tem_caso_incidente: bool = False


def _normalizar_chave_componente(valor: str) -> str:
    return normalizar_componente(valor) or valor.strip()


def _ler_fichas_se_existir(leitor: LeitorRaioSubida, classe: str) -> list[dict[str, Any]]:
    try:
        return leitor.ler_fichas(classe)
    except OlariaIndisponivelErro:
        raise
    except Exception:  # noqa: BLE001 — dublês antigos podem não conhecer classes novas
        return []


def _indexar_fichas_componentes(
    fichas_comp: Sequence[Mapping[str, Any]],
    fichas_iface: Sequence[Mapping[str, Any]],
    *,
    repositorio: str = "",
) -> tuple[
    dict[str, list[str]],
    dict[str, set[str]],
    dict[str, set[str]],
]:
    prefixos_por_comp: dict[str, list[str]] = {}
    interfaces_por_comp: dict[str, set[str]] = {}
    consumos_por_comp: dict[str, set[str]] = {}
    comps_por_servico: dict[str, set[str]] = {}
    compoe_por_comp: dict[str, set[str]] = {}
    pais_por_comp: dict[str, set[str]] = {}

    for ficha in fichas_comp:
        if not isinstance(ficha, Mapping):
            continue
        chave_raw = str(ficha.get("chave") or "").strip()
        if not chave_raw:
            continue
        # `caminho` é relativo à raiz do repositório de `versiona-se-em` (referencia:componente):
        # sem o filtro, um prefixo como `deploy` casa arquivo de outro repositório.
        repos_ficha = _extrair_ligacoes_saida(ficha, ("versiona-se-em",))
        if repositorio and f"repositorio:{repositorio}" not in repos_ficha:
            continue
        comp = _normalizar_chave_componente(chave_raw)
        prefixos_por_comp[comp] = _extrair_caminhos_ficha(ficha)
        interfaces_por_comp.setdefault(comp, set()).update(
            _extrair_ligacoes_saida(ficha, _LIGACOES_EXPOSICAO)
        )
        consumos_por_comp.setdefault(comp, set()).update(
            _extrair_ligacoes_saida(ficha, ("consome",))
        )
        compoe_por_comp[comp] = set(_extrair_ligacoes_saida(ficha, ("compoe",)))
        pais_por_comp[comp] = {
            _normalizar_chave_componente(pai)
            for pai in _extrair_ligacoes_saida(ficha, ("faz-parte-de",))
            if pai.startswith("componente:")
        }

    for comp in prefixos_por_comp:
        for ancestral in cadeia_componentes_pai(comp, pais_por_comp):
            for servico in compoe_por_comp.get(ancestral, ()):
                comps_por_servico.setdefault(servico, set()).add(comp)

    for ficha_if in fichas_iface:
        if not isinstance(ficha_if, Mapping):
            continue
        chave_if = str(ficha_if.get("chave") or "").strip()
        if not chave_if:
            continue
        for dono in _extrair_ligacoes_saida(ficha_if, _LIGACOES_DONO_INTERFACE):
            comp_dono = _normalizar_chave_componente(dono)
            if comp_dono in prefixos_por_comp:
                interfaces_por_comp.setdefault(comp_dono, set()).add(chave_if)
            for comp in comps_por_servico.get(dono, ()):
                interfaces_por_comp.setdefault(comp, set()).add(chave_if)

    return prefixos_por_comp, interfaces_por_comp, consumos_por_comp


def _coletar_vinculos_arvore(raiz: Path) -> tuple[dict[str, VinculoArquivo], dict[str, _InfoFichaTeste]]:
    vinculo_por_arquivo: dict[str, VinculoArquivo] = {}
    fichas_por_chave: dict[str, _InfoFichaTeste] = {}

    for arq in descobrir_arquivos_teste(raiz):
        rel = arq.relative_to(raiz).as_posix() if arq.is_relative_to(raiz) else arq.name
        vinculo = ler_vinculo(arq)
        vinculo_por_arquivo[rel] = vinculo
        chave = vinculo.chave_ficha
        comp = vinculo.componente
        if not chave or not comp:
            continue
        info = fichas_por_chave.get(chave)
        if info is None:
            info = _InfoFichaTeste(chave=chave, componente=comp, verifica=vinculo.verifica)
            fichas_por_chave[chave] = info
        if any(not c.exige for c in vinculo.casos):
            info.tem_caso_sem_exige = True
        if any(bool(c.incidentes) for c in vinculo.casos):
            info.tem_caso_incidente = True

    return vinculo_por_arquivo, fichas_por_chave


def _mapear_arquivos_mudados(
    arquivos_mudados: Sequence[str],
    prefixos_por_comp: Mapping[str, Sequence[str]],
    vinculo_por_arquivo: Mapping[str, VinculoArquivo],
) -> tuple[set[str], bool, list[str]]:
    componentes_alterados: set[str] = set()
    motivos_raio_total: list[str] = []

    for arq in arquivos_mudados:
        if Path(arq).name in ARQUIVOS_RAIO_TOTAL:
            motivos_raio_total.append(f"arquivo-ambiente:{arq}")
        donos = casar_prefixo_mais_interno(arq, prefixos_por_comp)
        if donos:
            componentes_alterados.update(donos)
            continue

        vinculo = vinculo_por_arquivo.get(arq)
        if vinculo is not None and vinculo.componente and vinculo.componente in prefixos_por_comp:
            componentes_alterados.add(vinculo.componente)
            continue

        motivos_raio_total.append(f"arquivo-fora-de-componente:{arq}")

    motivos_unicos = list(dict.fromkeys(motivos_raio_total))
    return componentes_alterados, bool(motivos_unicos), motivos_unicos


def _nomes_modulo_para_arquivo(rel_posix: str) -> list[str]:
    if not rel_posix.endswith(".py"):
        return []
    candidatos: list[str] = []
    variantes = [rel_posix]
    for pref in _PREFIXOS_RAIZ_PYTHON:
        if rel_posix.startswith(pref):
            variantes.append(rel_posix.removeprefix(pref))

    for var in variantes:
        sem_ext = var.removesuffix(".py")
        if sem_ext.endswith("/__init__"):
            sem_ext = sem_ext.removesuffix("/__init__")
        elif sem_ext == "__init__":
            continue
        mod = sem_ext.replace("/", ".").strip(".")
        if mod:
            candidatos.append(mod)
    return list(dict.fromkeys(candidatos))


def _coletar_arquivos_py_componentes(
    raiz: Path,
    prefixos_por_comp: Mapping[str, Sequence[str]],
) -> tuple[dict[str, str], dict[str, str]]:
    arquivo_para_comp: dict[str, str] = {}
    modulo_para_comp: dict[str, str] = {}

    for comp, prefixos in prefixos_por_comp.items():
        for pref in prefixos:
            alvo = raiz / pref
            if alvo.is_file():
                if alvo.suffix == ".py":
                    rel = alvo.relative_to(raiz).as_posix()
                    arquivo_para_comp[rel] = comp
                    for mod in _nomes_modulo_para_arquivo(rel):
                        modulo_para_comp[mod] = comp
                continue
            if not alvo.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(alvo):
                dirnames[:] = sorted(
                    d for d in dirnames if d not in PASTAS_IGNORADAS and not d.startswith(".")
                )
                pasta = Path(dirpath)
                for fn in sorted(filenames):
                    if not fn.endswith(".py") or fn.startswith("."):
                        continue
                    arq = pasta / fn
                    rel = arq.relative_to(raiz).as_posix()
                    arquivo_para_comp[rel] = comp
                    for mod in _nomes_modulo_para_arquivo(rel):
                        modulo_para_comp[mod] = comp

    return arquivo_para_comp, modulo_para_comp


def _resolver_import_relativo(rel_posix: str, level: int, module: str | None) -> list[str]:
    if level <= 0:
        return [module] if module else []
    variantes = [rel_posix]
    for pref in _PREFIXOS_RAIZ_PYTHON:
        if rel_posix.startswith(pref):
            variantes.append(rel_posix.removeprefix(pref))

    resolvidos: list[str] = []
    for var in variantes:
        partes_dir = list(Path(var).parent.parts)
        if partes_dir == ["."]:
            partes_dir = []
        subir = level - 1
        if subir > len(partes_dir):
            continue
        base = partes_dir[: len(partes_dir) - subir] if subir else partes_dir
        if module:
            base = [*base, *module.split(".")]
        mod = ".".join(p for p in base if p and p != ".")
        if mod:
            resolvidos.append(mod)
    return list(dict.fromkeys(resolvidos))


def _extrair_modulos_importados(arq: Path, rel_posix: str) -> list[str]:
    try:
        texto = arq.read_text(encoding="utf-8", errors="replace")
        arvore_ast = ast.parse(texto, filename=rel_posix)
    except (OSError, SyntaxError, ValueError):
        return []

    modulos: list[str] = []
    for node in ast.walk(arvore_ast):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name:
                    modulos.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            bases = _resolver_import_relativo(rel_posix, node.level, node.module)
            if not bases:
                continue
            for base in bases:
                modulos.append(base)
                for alias in node.names:
                    if alias.name and alias.name != "*":
                        modulos.append(f"{base}.{alias.name}")
    return list(dict.fromkeys(modulos))


def _resolver_componente_do_modulo(modulo: str, modulo_para_comp: Mapping[str, str]) -> str | None:
    atual = modulo.strip(".")
    while atual:
        achado = modulo_para_comp.get(atual)
        if achado is not None:
            return achado
        if "." not in atual:
            break
        atual = atual.rsplit(".", 1)[0]
    return None


def _analisar_grafo_imports(
    raiz: Path,
    componentes_alterados: set[str],
    prefixos_por_comp: Mapping[str, Sequence[str]],
) -> tuple[set[str], list[ConsumoAusente]]:
    if not componentes_alterados:
        return set(), []

    arquivo_para_comp, modulo_para_comp = _coletar_arquivos_py_componentes(raiz, prefixos_por_comp)
    consumidores_import: set[str] = set()

    for rel, comp_origem in sorted(arquivo_para_comp.items()):
        for mod in _extrair_modulos_importados(raiz / rel, rel):
            comp_destino = _resolver_componente_do_modulo(mod, modulo_para_comp)
            if comp_destino is None or comp_destino == comp_origem:
                continue
            if comp_destino in componentes_alterados and comp_origem not in componentes_alterados:
                consumidores_import.add(comp_origem)

    return consumidores_import, []


def _alvos_verifica_alterados(
    arquivos_mudados: Sequence[str],
    componentes_alterados: set[str],
    interfaces_por_comp: Mapping[str, set[str]],
    fichas_teste_arvore: Mapping[str, _InfoFichaTeste],
    leitor: LeitorRaioSubida,
) -> set[str]:
    alvos_mudados: set[str] = set(componentes_alterados)
    for comp in componentes_alterados:
        alvos_mudados.update(interfaces_por_comp.get(comp, set()))

    alvos_fichas = {info.verifica for info in fichas_teste_arvore.values() if info.verifica}
    if not alvos_fichas:
        return alvos_mudados

    classes_alvo = {
        inferir_classe_entidade(alvo, papel="verifica")
        for alvo in alvos_fichas
        if alvo not in alvos_mudados
    }
    ficha_por_alvo: dict[str, Mapping[str, Any]] = {}
    for cls in sorted(classes_alvo):
        if cls in ("componente", "interface"):
            continue
        for ficha in leitor.ler_fichas(cls):
            if isinstance(ficha, Mapping) and ficha.get("chave"):
                chave = str(ficha["chave"])
                if chave in alvos_fichas:
                    ficha_por_alvo[chave] = ficha

    for alvo in alvos_fichas:
        if alvo in alvos_mudados:
            continue
        ficha = ficha_por_alvo.get(alvo)
        caminhos = _extrair_caminhos_ficha(ficha) if ficha is not None else []
        if caminhos and any(_arquivo_sob_prefixo(arq, p) for arq in arquivos_mudados for p in caminhos):
            alvos_mudados.add(alvo)
            continue
        slug = alvo.split(":", 1)[-1].strip()
        if not caminhos and slug and any(
            arq.startswith(_PASTAS_ALVO_VERIFICA)
            and (Path(arq).stem == slug or slug in Path(arq).stem)
            for arq in arquivos_mudados
        ):
            alvos_mudados.add(alvo)

    return alvos_mudados


@dataclass(frozen=True, slots=True)
class _DadosMapaSubida:
    fichas_comp: Sequence[Mapping[str, Any]]
    fichas_srv: Sequence[Mapping[str, Any]]
    fichas_stack: Sequence[Mapping[str, Any]]
    interfaces_por_comp: Mapping[str, set[str]]
    consumos_por_comp: Mapping[str, set[str]]


def _consumidores_pelo_mapa(
    componentes_alterados: set[str],
    servicos_alcancados: set[str],
    bibliotecas_alcancadas: set[str],
    dados: _DadosMapaSubida,
) -> set[str]:
    alvos_expostos = set(componentes_alterados) | set(servicos_alcancados) | set(bibliotecas_alcancadas)
    for comp in componentes_alterados:
        alvos_expostos.update(dados.interfaces_por_comp.get(comp, set()))
    for ficha_srv in dados.fichas_srv:
        if not isinstance(ficha_srv, Mapping):
            continue
        chave_srv = str(ficha_srv.get("chave") or "").strip()
        if chave_srv in servicos_alcancados:
            alvos_expostos.update(_extrair_ligacoes_saida(ficha_srv, _LIGACOES_EXPOSICAO))

    servicos_de_importadoras: set[str] = set()
    componentes_de_importadoras: set[str] = set()
    if bibliotecas_alcancadas:
        for ficha_st in dados.fichas_stack:
            if not isinstance(ficha_st, Mapping):
                continue
            importadas = set(_extrair_ligacoes_saida(ficha_st, ("importa",)))
            if importadas & bibliotecas_alcancadas:
                servicos_de_importadoras.update(servicos_declarados(ficha_st))
                componentes_de_importadoras.update(
                    _normalizar_chave_componente(c) for c in componentes_declarados(ficha_st)
                )

    servicos_consumidores: set[str] = set()
    for ficha_srv in dados.fichas_srv:
        if not isinstance(ficha_srv, Mapping):
            continue
        chave_srv = str(ficha_srv.get("chave") or "").strip()
        if not chave_srv:
            continue
        cons_srv = set(_extrair_ligacoes_saida(ficha_srv, ("consome", "chama")))
        if (cons_srv & alvos_expostos) or chave_srv in servicos_de_importadoras:
            servicos_consumidores.add(chave_srv)

    dependentes: set[str] = {
        comp
        for comp, consumos in dados.consumos_por_comp.items()
        if comp not in componentes_alterados and bool(consumos & alvos_expostos)
    }
    for ficha in dados.fichas_comp:
        if not isinstance(ficha, Mapping):
            continue
        chave_raw = str(ficha.get("chave") or "").strip()
        if not chave_raw:
            continue
        comp = _normalizar_chave_componente(chave_raw)
        if comp in componentes_alterados:
            continue
        compoe = set(_extrair_ligacoes_saida(ficha, ("compoe",)))
        if compoe & servicos_consumidores or comp in componentes_de_importadoras:
            dependentes.add(comp)
    return dependentes


def _selecionar_fichas_subida(
    fichas_teste_arvore: Mapping[str, _InfoFichaTeste],
    *,
    componentes_alterados: set[str],
    dependentes_nao_tocados: set[str],
    alvos_verifica_mudados: set[str],
    raio_total: bool,
) -> tuple[list[str], list[str], list[str], set[str]]:
    fichas_consumidores: list[str] = []
    fichas_inc_no_raio: list[str] = []
    fichas_inc_fora: list[str] = []
    consumidores_verifica: set[str] = set()
    componentes_no_raio = componentes_alterados | dependentes_nao_tocados

    for chave in sorted(fichas_teste_arvore):
        info = fichas_teste_arvore[chave]
        toca_verifica = bool(info.verifica and info.verifica in alvos_verifica_mudados)
        if toca_verifica and info.componente not in componentes_alterados:
            consumidores_verifica.add(info.componente)

        eh_consumidor = (
            raio_total
            or info.componente in dependentes_nao_tocados
            or (toca_verifica and info.componente not in componentes_alterados)
        )
        if eh_consumidor and info.tem_caso_sem_exige:
            fichas_consumidores.append(chave)

        if info.tem_caso_incidente:
            if raio_total or info.componente in componentes_no_raio or toca_verifica:
                fichas_inc_no_raio.append(chave)
            else:
                fichas_inc_fora.append(chave)

    return fichas_consumidores, fichas_inc_no_raio, fichas_inc_fora, consumidores_verifica


def calcular_raio_subida(
    arvore: str | Path,
    arquivos_mudados: Sequence[str],
    *,
    abrange: Sequence[str] | None = None,
    leitor: LeitorRaioSubida | None = None,
    repositorio: str = "",
) -> RaioSubida:
    """Calcula o raio detectado da guarda da subida e seleciona fichas de consumidores e incidentes.

    Propaga `OlariaIndisponivelErro` sem degradar para raio total quando o catálogo
    está fora do ar. Não modifica nem endurece nenhuma chamada do portão vigente.
    """
    raiz = Path(arvore).resolve()
    leitor_efetivo: LeitorRaioSubida = _resolver_leitor(raiz, leitor)
    arquivos_norm = sorted({str(p).strip().lstrip("./") for p in arquivos_mudados if str(p).strip()})

    fichas_comp = leitor_efetivo.ler_fichas("componente")
    fichas_iface = [
        ficha for classe in _CLASSES_INTERFACE for ficha in _ler_fichas_se_existir(leitor_efetivo, classe)
    ]
    fichas_srv = _ler_fichas_se_existir(leitor_efetivo, "servico")
    fichas_stack = _ler_fichas_se_existir(leitor_efetivo, "stack")
    fichas_bib = _ler_fichas_se_existir(leitor_efetivo, "biblioteca")

    prefixos_por_comp, interfaces_por_comp, consumos_por_comp = _indexar_fichas_componentes(
        fichas_comp,
        [*fichas_iface, *fichas_bib],
        repositorio=repositorio,
    )
    vinculo_por_arquivo, fichas_teste_arvore = _coletar_vinculos_arvore(raiz)
    alcance = calcular_alcance_mapa(
        arquivos_norm,
        fichas_comp,
        fichas_stack,
        fichas_bib,
        repositorio=repositorio,
        vinculo_por_arquivo=vinculo_por_arquivo,
    )
    componentes_alterados = set(alcance.componentes)
    raio_total = alcance.raio_total
    motivos_raio_total = list(alcance.motivos_raio_total)

    componentes_excedentes: list[str] = []
    if abrange is not None:
        abrange_norm = {_normalizar_chave_componente(c) for c in abrange if str(c).strip()}
        componentes_excedentes = sorted(c for c in componentes_alterados if c not in abrange_norm)

    cons_por_consome = _consumidores_pelo_mapa(
        componentes_alterados,
        set(alcance.servicos),
        set(alcance.bibliotecas),
        _DadosMapaSubida(
            fichas_comp=fichas_comp,
            fichas_srv=fichas_srv,
            fichas_stack=fichas_stack,
            interfaces_por_comp=interfaces_por_comp,
            consumos_por_comp=consumos_por_comp,
        ),
    )
    cons_por_import, consumos_ausentes = _analisar_grafo_imports(
        raiz,
        componentes_alterados,
        prefixos_por_comp,
    )
    alvos_verifica_mudados = _alvos_verifica_alterados(
        arquivos_norm,
        componentes_alterados,
        interfaces_por_comp,
        fichas_teste_arvore,
        leitor_efetivo,
    )
    alvos_verifica_mudados.update(alcance.servicos)
    alvos_verifica_mudados.update(alcance.stacks)
    alvos_verifica_mudados.update(alcance.bibliotecas)

    dependentes_iniciais = cons_por_consome | cons_por_import
    fichas_cons, fichas_inc_raio, fichas_inc_fora, cons_por_verifica = _selecionar_fichas_subida(
        fichas_teste_arvore,
        componentes_alterados=componentes_alterados,
        dependentes_nao_tocados=dependentes_iniciais,
        alvos_verifica_mudados=alvos_verifica_mudados,
        raio_total=raio_total,
    )
    dependentes_todos = sorted(dependentes_iniciais | cons_por_verifica)
    comp_por_ficha = tuple(
        sorted((chave, info.componente) for chave, info in fichas_teste_arvore.items())
    )

    return RaioSubida(
        componentes_alterados=alcance.componentes,
        componentes_excedentes=tuple(componentes_excedentes),
        consumidores_por_consome=tuple(sorted(cons_por_consome)),
        consumidores_por_import=tuple(sorted(cons_por_import)),
        consumidores_por_verifica=tuple(sorted(cons_por_verifica)),
        dependentes_nao_tocados=tuple(dependentes_todos),
        consumos_ausentes=tuple(consumos_ausentes),
        raio_total=raio_total,
        motivos_raio_total=tuple(motivos_raio_total),
        fichas_consumidores=tuple(fichas_cons),
        fichas_incidentes_no_raio=tuple(fichas_inc_raio),
        fichas_incidentes_fora_do_raio=tuple(fichas_inc_fora),
        componente_por_ficha=comp_por_ficha,
        servicos_alcancados=alcance.servicos,
        stacks_alcancadas=alcance.stacks,
        bibliotecas_alcancadas=alcance.bibliotecas,
    )
