"""servico — serviço sem estado de lint que julga gabaritos determinísticos (card #4454).

Embrulha os detectores de `bin/_lint/` sob uma interface estreita e sem estado:
recebe uma ou mais réguas da forma `gabarito` (concatenadas) e uma lista de alvos
já resolvidos, e devolve um veredito por alvo com apontamentos estruturados e
itens de leitura listados à parte como não julgados.

Não grava veredito em disco, evento ou banco e não mantém cache entre chamadas.
"""
from __future__ import annotations

import functools
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, TextIO

_LIB_DIR = str(Path(__file__).resolve().parents[2] / "lib")
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

from busca.catalogo_db import SQL_FICHA_INTEIRA as _SQL_FICHA_INTEIRA
from busca.catalogo_db import ficha_da_chave as _ficha_da_chave
from cliente_io.recusa import Recusa as _RecusaLeitura
from cliente_io.retrato import Retrato as _RetratoLeitura
from rastreador.cliente import ClienteRastreador
from rastreador.estagio import referencia_de_card
from verificador.contexto import (
    CONTEXTO_GRAVADO,
    CONTEXTO_NAO_GRAVADO,
    EXPIRACAO_CONTEXTO_S,
    GravadorValkey,
    chave_contexto_veredito,
    montar_chave_julgamento,
    montar_registro_veredito,
    sessao_atual,
    sujeito_atual,
)
from verificador.emissao import resolver_versao_servico_real
from verificador.tipos import Apontamento as ApontamentoLint
from verificador.tipos import PREFIXOS_REGUA_ITENS, MarcaCatraca, NaoJulgado

from . import codigo as _codigo
from . import contrato_interface as _contrato_interface
from . import recorte_codigo as _recorte_codigo
from . import front as _front
from . import regua_front as _regua_front
from .acervo import ErroAcervo, medir_acervo
from .alcance import cadeia_de_alcance, politica_dir_padrao, verificar_alcance
from .arranque import verificar_arranque
from .card import CHAVE_FORMA_DE_CARD as _CHAVE_FORMA_DE_CARD
from .card import CardSemResposta as _CardSemResposta
from .card import CardInexistente as _CardInexistente
from .card import ler_card, verificar_discovery, verificar_forma_de_card
from .card_commit import MOTIVO_SEM_REUSO as _MOTIVO_ESTADO_DO_CARD
from .card_commit import FonteSemResposta as _FonteSemRespostaCardCommit
from .card_commit import verificar_card_contra_commit, verificar_card_da_mudanca
from .chapeu import verificar_chapeu
from .codigo import verificar_codigo
from .commit import TIMEOUT_RASTREADOR as _TIMEOUT_RASTREADOR
from .commit import normalizar_base_rastreador as _normalizar_base_rastreador
from .commit import base_rastreador as _base_rastreador
from .commit import declaracao_de_commit, verificar_commit
from .diagrama import EXTENSOES as _EXTENSOES_DIAGRAMA
from .diagrama import compilar as _compilar_diagrama
from .esteira import ContextoGuarda, ErroCatraca, FonteIndisponivel, julgar_esteira, teste_da_familia
from .esteira_admissao import PREDICADOS_ADMISSAO
from .esteira_cadeia import PREDICADOS_CADEIA
from .esteira_cobertura import PREDICADOS_COBERTURA
from .esteira_release import PREDICADOS_RELEASE
from .fossil import verificar_fossil
from .lista import ErroLeituraLista, resolver_lista
from .lista_portao import CHAVE_LISTA as _CHAVE_LISTA_TESTES
from .lista_portao import verificar_testes
from .organizacao import CHAVE_LISTA as _CHAVE_LISTA_ORG
from .organizacao import verificar_organizacao
from .prosa import ESPECIES_REGUA as _ESPECIES_PROSA
from .prosa import verificar_prosa_regua
from .repo import verificar_repo
from .resultado import Apontamento
from .superficie import verificar_superficie
from .vocabulario import verificar_vocabulario

SERVICO_CHAVE = "servico:verbos:lint"
_EXIT_DETECTOR_DEPENDENCIA = 3
_EXIT_DETECTOR_SEM_LISTA = 5
_PRAZO_GIT_S = 30

PREDICADOS_ESTEIRA = {
    **PREDICADOS_ADMISSAO,
    **PREDICADOS_CADEIA,
    **PREDICADOS_RELEASE,
    **PREDICADOS_COBERTURA,
}

# Mapa canônico de slug de gabarito → classe de detector do lint.
MAPA_REGUA_CLASSE: Mapping[str, str] = {
    "marcas-pt-br": "prosa",
    "antipadroes-de-discovery": "card",
    "forma-de-card": "card",
    "estado-de-card-contra-commit": "card-commit",
    "antipadroes-de-organizacao-documental": "organizacao",
    "antipadroes-do-acervo": "acervo",
    "admissao": "esteira",
    "cadeia-de-fornecimento": "esteira",
    "release": "esteira",
    "cobertura": "esteira",
    "conferir-diagramas": "diagrama",
    "front": "front",
    "regua-de-front": "regua-de-front",
    "fossil": "fossil",
    "repo": "repo",
    "superficie": "superficie",
    "arranque": "arranque",
    "commit": "commit",
    "vocabulario": "vocabulario",
    "alcance": "alcance",
    "chapeu": "chapeu",
    "testes": "testes",
    "linha-de-lista-de-portao": "testes",
}

_EXTENSOES_RASTER = frozenset({".png", ".jpg", ".jpeg"})
_SLUGS_PROSA_NOMINAIS = frozenset(
    {
        "marcas-pt-br",
        "comportamento",
        "verbete-conceito",
        "redacao-normativa",
        "card",
    }
)
_PREFIXO_SLUG_PROSA = "prosa-"
_PREFIXO_SLUG_CODIGO = "codigo-"
_SLUGS_CODIGO_NOMINAIS = frozenset(
    {"contrato-de-interface", "desenho-do-componente"}
)
_MARGEM_PRAZO_PROSA_S = 2.0

# Classes do lint sem nenhum detector mecânico: a régua delas se julga por leitura.
CLASSES_SEM_DETECTOR: frozenset[str] = frozenset()


class ErroServicoLint(Exception):
    """Falha controlada do serviço de lint traduzível para a tabela de saídas 1–5."""

    def __init__(
        self,
        saida: int,
        codigo: str,
        detalhe: str,
        *,
        itens_nao_julgados: Sequence[str] = (),
        vereditos_parciais: Sequence[VereditoLint] = (),
    ) -> None:
        super().__init__(detalhe)
        self.saida = int(saida)
        self.codigo = str(codigo)
        self.detalhe = str(detalhe)
        self.itens_nao_julgados = tuple(itens_nao_julgados)
        self.vereditos_parciais = tuple(vereditos_parciais)


@dataclass(frozen=True, slots=True)
class AlvoLint:
    """Alvo já resolvido pelo verificador para julgamento pelo serviço de lint."""

    chave: str
    raiz: Path | None = None
    caminho: str | None = None
    texto: str | None = None
    versao: str = ""
    familia: str = ""
    card: str = ""
    sha: str = ""
    sha_main: str = ""
    sha_anterior: str = ""
    fluxo: str = ""
    fluxo_versao: str = ""
    intento: str = ""
    densidade: str = ""
    lingua: str = ""


@dataclass(frozen=True, slots=True)
class VereditoLint:
    """Veredito unitário devolvido pelo serviço de lint para um alvo."""

    alvo: str
    resultado: str
    constatacao: str
    modo: str
    apontamentos: tuple[ApontamentoLint, ...]
    nao_julgados: tuple[str | NaoJulgado, ...]
    motor: str
    versao_servico: str
    versao_regua: str = ""
    chave: str = ""
    marca_catraca: MarcaCatraca | None = None
    contexto: str = ""
    reutilizavel: bool | None = None
    motivo_sem_reuso: str = ""
    gabaritos_executados: tuple[str, ...] = ()
    avisos_antigos_fora: int = 0
    aviso_recorte: str = ""
    formato_blocos: bool = False


@dataclass(frozen=True, slots=True)
class _ReguaResolvida:
    chave_canonica: str
    slug: str
    classe: str
    lista: Mapping[str, Any] | None
    catraca: Mapping[str, Any] | None = None
    motivo_ilegivel: str = ""


@dataclass(frozen=True, slots=True)
class _ResultadoDetector:
    apontamentos: list[Apontamento]
    versao_regua: str
    nao_julgados: tuple[str, ...] = ()
    inconclusivo: bool = False
    marca_catraca: MarcaCatraca | None = None
    reutilizavel: bool | None = None
    motivo_sem_reuso: str = ""


@dataclass(frozen=True, slots=True)
class _ContextoRodada:
    resolvidas: tuple[_ReguaResolvida, ...]
    fim: float
    rodar: Any
    usa_detector_real: bool
    nao_julgados: tuple[str, ...]
    tem_bloqueante_leitura: bool
    sha_servico: str
    ambiente: str
    gravador: Any
    relogio: Callable[[], date]
    sujeito: str
    sessao: str
    stderr: TextIO
    fichario: Any = None
    rastreador: Any = None
    git: Any = None


def normalizar_chave_regua(regua: str) -> str:
    """Extrai o slug da régua exigindo prefixo explícito `gabarito:<slug>` ou `checklist:<slug>`."""
    limpo = regua.strip()
    if not limpo.startswith(PREFIXOS_REGUA_ITENS):
        raise ErroServicoLint(
            2,
            "regua-incompativel",
            f"a fachada do lint aceita apenas réguas explícitas com prefixo 'gabarito:<slug>' ou 'checklist:<slug>', recebido {regua!r}",
        )
    slug = limpo.split(":", 1)[1].strip()
    if not slug or slug.endswith(":"):
        raise ErroServicoLint(
            2,
            "regua-incompativel",
            f"seletor implícito ou régua vazia não é aceito na fachada do lint: {regua!r}",
        )
    return slug


def _classe_da_regua(slug: str) -> str | None:
    classe = MAPA_REGUA_CLASSE.get(slug)
    if classe is not None:
        return classe
    if slug in _SLUGS_PROSA_NOMINAIS or slug.startswith(_PREFIXO_SLUG_PROSA):
        return "prosa"
    if slug in _SLUGS_CODIGO_NOMINAIS or slug.startswith(_PREFIXO_SLUG_CODIGO):
        return "codigo"
    return None


def tem_detector(regua: str) -> bool:
    """Informa se a régua possui detector determinístico neste serviço."""
    try:
        slug = normalizar_chave_regua(regua)
    except ErroServicoLint:
        return False
    return _classe_da_regua(slug) is not None


def versao_servico() -> str:
    """SHA real da release do harness em que o serviço roda (para a chave do veredito)."""
    return resolver_versao_servico_real()


def _carregar_lista_regua(
    slug: str,
    classe: str,
    *,
    prefixo: str = "gabarito",
) -> dict[str, Any] | None:
    """Resolve a lista da régua uma única vez por chamada, respeitando aliases da classe."""
    if prefixo == "checklist":
        return resolver_lista(slug, especies=("checklist",))
    if classe == "prosa":
        return resolver_lista(slug, especies=_ESPECIES_PROSA)
    lista = resolver_lista(slug)
    if lista is None and classe == "organizacao" and slug != _CHAVE_LISTA_ORG:
        lista = resolver_lista(_CHAVE_LISTA_ORG)
    if lista is None and classe == "testes" and slug != _CHAVE_LISTA_TESTES:
        lista = resolver_lista(_CHAVE_LISTA_TESTES)
    return lista


_RE_DETECTOR_LEITURA = re.compile(r"^`?\s*leitura\b", re.IGNORECASE)


def _analisar_leitura_da_lista(lista: dict[str, Any] | None) -> tuple[list[str], bool]:
    """Identifica itens de `leitura` na régua servida e se algum deles é bloqueante."""
    if not lista:
        return [], False
    nao_julgados: list[str] = []
    tem_bloqueante_leitura = False
    for item in lista.get("itens", []):
        detector = str(item.get("detector", "")).strip()
        if _RE_DETECTOR_LEITURA.match(detector):
            ident = str(item.get("id") or item.get("o_que_fere") or "").strip()
            if ident and ident not in nao_julgados:
                nao_julgados.append(ident)
            if str(item.get("severidade", "")).strip().lower() == "bloqueante":
                tem_bloqueante_leitura = True
    return nao_julgados, tem_bloqueante_leitura


def _traduzir_apontamento(ap: Apontamento, chave_alvo: str) -> ApontamentoLint:
    return ap.para_canonico(chave_alvo)


def _traduzir_erro_detector(exc: ValueError, slug: str) -> ErroServicoLint:
    codigo_num = exc.args[0] if exc.args and isinstance(exc.args[0], int) else None
    msg = str(exc.args[1]) if len(exc.args) > 1 else str(exc)
    if codigo_num == _EXIT_DETECTOR_DEPENDENCIA:
        return ErroServicoLint(3, "dependencia-sem-resposta", msg)
    if codigo_num == _EXIT_DETECTOR_SEM_LISTA:
        return ErroServicoLint(1, "regua-inexistente", msg)
    return ErroServicoLint(3, "dependencia-sem-resposta", f"falha no detector de '{slug}': {msg}")


def _traduzir_apontamentos_acervo(medida: dict[str, Any]) -> tuple[list[Apontamento], tuple[str, ...], bool]:
    apontamentos: list[Apontamento] = []
    for a in medida.get("apontamentos", []):
        cid = str(a.get("id") or "item").strip()
        desc = str(a.get("descricao") or cid).strip()
        apontamentos.append(
            Apontamento(
                arquivo=str(a.get("alvo") or "acervo"),
                linha=1,
                o_que_fere=f"{cid} {desc}",
                cura=str(a.get("cura") or ""),
                severidade=str(a.get("severidade") or "aviso"),
                id=cid,
            )
        )
    nao_rodou = medida.get("nao_rodou") or []
    nao_julgados = tuple(
        dict.fromkeys(str(x.get("id") or "").strip() for x in nao_rodou if str(x.get("id") or "").strip())
    )
    bloq_sem_medida = any(str(x.get("severidade") or "").strip().lower() == "bloqueante" for x in nao_rodou)
    return apontamentos, nao_julgados, bloq_sem_medida


def _arquivos_codigo_no_diff(
    alvo: AlvoLint,
    raiz: Path,
    ctx_rodada: _ContextoRodada,
) -> list[Path] | None:
    """Devolve arquivos existentes alterados no diff `base..sha`, ou None fora de diff."""
    if alvo.caminho or not (alvo.sha and alvo.sha_main) or alvo.sha == alvo.sha_main:
        return None
    git = ctx_rodada.git if ctx_rodada.git is not None else _LeitorGitReal(raiz, fim=ctx_rodada.fim)
    base = git.base_comum(alvo.sha_main, alvo.sha) or alvo.sha_main
    raiz_res = raiz.resolve()
    arquivos: list[Path] = []
    for rel in git.arquivos_alterados(base, alvo.sha):
        cand = raiz_res / rel
        if cand.is_file():
            arquivos.append(cand)
    return arquivos


def _verificar_codigo_no_diff(
    raiz: Path,
    arquivos: list[Path],
    lista: Mapping[str, Any] | None,
    nao_medidos: list[dict[str, str]],
) -> tuple[list[Apontamento], int]:
    """Aplica ruff, shellcheck e predicados apenas aos arquivos alterados no diff."""
    lista_ef = dict(lista) if lista is not None else resolver_lista(_codigo.CHAVE_LISTA)
    if not lista_ef:
        raise ValueError(5, f"indeterminavel — lista de verificacao '{_codigo.CHAVE_LISTA}' nao encontrada no acervo")
    regua_cod = _codigo.ler_regua(lista_ef)
    if not arquivos:
        return [], regua_cod.rev
    raiz_res = raiz.resolve()
    escopo = _codigo._por_lingua(arquivos)
    if not (escopo["python"] or escopo["shell"] or escopo["unit"]):
        return [], regua_cod.rev
    cruza = bool(escopo["python"] and (set(regua_cod.predicados) & _codigo.LEEM_O_REPOSITORIO))
    py_repo = _codigo._por_lingua(_codigo._listar(raiz_res, None))["python"] if cruza else list(escopo["python"])
    ctx_cod = _codigo.Contexto(raiz_res, escopo["python"], escopo["shell"], escopo["unit"], py_repo, {})
    avisos: list[str] = []
    achados = _codigo._ruff(raiz_res, escopo["python"], regua_cod, avisos, nao_medidos)
    achados += _codigo._shellcheck(raiz_res, escopo["shell"], regua_cod, avisos, nao_medidos)
    achados += _codigo._predicados(ctx_cod, regua_cod, avisos, nao_medidos)
    unicos: dict[tuple[str, int, str, str], Apontamento] = {}
    for ap in achados:
        unicos.setdefault((ap.arquivo, ap.linha, ap.id or "", ap.o_que_fere), ap)
    ordenados = sorted(unicos.values(), key=lambda a: (a.arquivo, a.linha, a.id or ""))
    return ordenados, regua_cod.rev


def _adaptar_codigo(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    raiz: Path,
    ctx_rodada: _ContextoRodada,
) -> _ResultadoDetector:
    nao_medidos: list[dict[str, str]] = []
    arquivos_diff = _arquivos_codigo_no_diff(alvo, raiz, ctx_rodada)
    if arquivos_diff is not None:
        apontamentos, rev = _verificar_codigo_no_diff(raiz, arquivos_diff, regua.lista, nao_medidos)
    else:
        apontamentos, _chave, rev, _avisos = verificar_codigo(
            raiz,
            alvo.caminho,
            leitura=False,
            lista=regua.lista,
            nao_medidos=nao_medidos,
        )
    nao_julgados = tuple(
        dict.fromkeys(str(x.get("id") or "").strip() for x in nao_medidos if str(x.get("id") or "").strip())
    )
    bloq_sem_medida = any(
        str(x.get("severidade") or "").strip().lower() == "bloqueante" for x in nao_medidos
    )
    return _ResultadoDetector(
        apontamentos=apontamentos,
        versao_regua=f"rev{rev}",
        nao_julgados=nao_julgados,
        inconclusivo=bloq_sem_medida,
    )


def _adaptar_prosa(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    raiz: Path,
    ctx_rodada: _ContextoRodada,
) -> _ResultadoDetector:
    if not regua.lista:
        raise ErroServicoLint(1, "regua-inexistente", f"régua '{regua.slug}' não encontrada no acervo")
    if alvo.texto is None and not alvo.caminho and not alvo.chave.startswith("repositorio:"):
        raise ErroServicoLint(
            1,
            "alvo-inexistente",
            f"alvo '{alvo.chave}' não trouxe texto nem documento servido para verificação de prosa",
        )
    bruto_restante = max(0.0, ctx_rodada.fim - time.monotonic() - _MARGEM_PRAZO_PROSA_S)
    registro = {
        k: v
        for k, v in (
            ("intento", alvo.intento),
            ("densidade", alvo.densidade),
            ("lingua", alvo.lingua),
        )
        if v
    } or None
    apontamentos, _chave, rev, nao_julgados = verificar_prosa_regua(
        raiz,
        alvo.caminho,
        texto=alvo.texto,
        lista=regua.lista,
        nome_alvo=alvo.caminho or alvo.chave,
        chave_regua=regua.slug,
        prazo_s=bruto_restante,
        registro=registro,
    )
    rev_final = (regua.lista.get("rev") if regua.lista else None) or rev or 1
    return _ResultadoDetector(
        apontamentos=apontamentos,
        versao_regua=f"rev{rev_final}",
        nao_julgados=nao_julgados,
        inconclusivo=False,
    )


def _cliente_rastreador(ctx: _ContextoRodada) -> ClienteRastreador:
    """Cliente do rastreador com o que resta do prazo da rodada."""
    restante = ctx.fim - time.monotonic()
    if restante <= 0:
        raise FonteIndisponivel("prazo esgotado antes de consultar o rastreador")
    return ClienteRastreador(url_base=_base_rastreador(), prazo_s=min(float(_TIMEOUT_RASTREADOR), restante))


def _chave_do_card(alvo: AlvoLint) -> str:
    return (alvo.card or alvo.chave.split(":", 1)[-1]).lstrip("#").strip()


def _adaptar_card(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    _raiz: Path,
    ctx: _ContextoRodada,
) -> _ResultadoDetector:
    if not regua.lista:
        raise ErroServicoLint(1, "regua-inexistente", f"régua '{regua.slug}' não encontrada no acervo")
    ref = referencia_de_card(_chave_do_card(alvo))
    if ref is None:
        raise ErroServicoLint(1, "alvo-incompleto", f"a régua '{regua.slug}' julga card, e '{alvo.chave}' não é chave de card")
    verificar = verificar_forma_de_card if regua.slug == _CHAVE_FORMA_DE_CARD else verificar_discovery
    try:
        cliente = _cliente_rastreador(ctx)
        apontamentos, nao_medidos = verificar(ler_card(cliente, ref), regua.lista, cliente=cliente)
    except _CardInexistente as exc:
        raise ErroServicoLint(1, "alvo-inexistente", str(exc)) from exc
    except _CardSemResposta as exc:
        raise ErroServicoLint(3, "dependencia-sem-resposta", str(exc)) from exc
    return _ResultadoDetector(
        apontamentos=apontamentos,
        versao_regua=f"rev{regua.lista.get('rev') or 1}",
        nao_julgados=nao_medidos,
        reutilizavel=False,
        motivo_sem_reuso=_MOTIVO_ESTADO_DO_CARD,
    )


def _adaptar_card_commit(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    _raiz: Path,
    ctx: _ContextoRodada,
) -> _ResultadoDetector:
    versao = f"rev{(regua.lista.get('rev') if regua.lista else None) or 1}"
    chave = _chave_do_card(alvo)
    try:
        cliente = _cliente_rastreador(ctx)
        if alvo.chave.startswith("card:"):
            git = _LeitorGitReal(Path(__file__).resolve().parents[2], fim=ctx.fim)
            apontamentos = verificar_card_contra_commit(chave, rodar_git=git._rodar, cliente=cliente)
        else:
            apontamentos = verificar_card_da_mudanca(chave, cliente=cliente) if alvo.card else []
    except (FonteIndisponivel, _FonteSemRespostaCardCommit):
        return _ResultadoDetector(
            apontamentos=[], versao_regua=versao, nao_julgados=("CC1",), inconclusivo=True
        )
    return _ResultadoDetector(
        apontamentos=apontamentos,
        versao_regua=versao,
        reutilizavel=False,
        motivo_sem_reuso=_MOTIVO_ESTADO_DO_CARD,
    )


def _adaptar_organizacao(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    raiz: Path,
    _ctx: _ContextoRodada,
) -> _ResultadoDetector:
    apontamentos, _chave, rev = verificar_organizacao(
        raiz,
        alvo.caminho,
        com_bloqueantes=True,
        lista=regua.lista,
    )
    return _ResultadoDetector(apontamentos=apontamentos, versao_regua=f"rev{rev or 1}")


def _adaptar_acervo(
    regua: _ReguaResolvida,
    _alvo: AlvoLint,
    _raiz: Path,
    _ctx: _ContextoRodada,
) -> _ResultadoDetector:
    medida, rev = medir_acervo(lista=regua.lista)
    apontamentos, nao_rodou, bloq_sem_medida = _traduzir_apontamentos_acervo(medida)
    return _ResultadoDetector(
        apontamentos=apontamentos,
        versao_regua=f"rev{rev or 1}",
        nao_julgados=nao_rodou,
        inconclusivo=bloq_sem_medida,
    )


class _LeitorGitReal:
    """Leitor git real sobre a raiz da árvore ou espelho bare `raiz.parent/.repo.git`."""

    def __init__(self, raiz: Path, *, fim: float | None = None) -> None:
        self._raiz = raiz
        self._fim = fim
        self._git_dir = self._resolver_git_dir(raiz)

    @property
    def git_dir(self) -> Path | None:
        return self._git_dir

    @staticmethod
    def _resolver_git_dir(raiz: Path) -> Path | None:
        if (raiz / ".git").exists():
            return None
        if (raiz / "HEAD").is_file():
            return raiz
        espelho = raiz.parent / ".repo.git"
        if espelho.is_dir() and (espelho / "HEAD").is_file():
            return espelho
        return None

    def _rodar(self, *args: str) -> subprocess.CompletedProcess[str]:
        timeout = float(_PRAZO_GIT_S)
        if self._fim is not None:
            restante = self._fim - time.monotonic()
            if restante <= 0:
                raise FonteIndisponivel("prazo esgotado antes de acionar o git")
            timeout = min(timeout, restante)
        cmd = (
            ["git", "--git-dir", str(self._git_dir), *args]
            if self._git_dir is not None
            else ["git", *args]
        )
        cwd = self._git_dir if self._git_dir is not None else self._raiz
        try:
            return subprocess.run(
                cmd,
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise FonteIndisponivel(f"git indisponível: {exc}") from exc

    def e_ancestral(self, sha: str, ref: str) -> bool:
        proc = self._rodar("merge-base", "--is-ancestor", sha, ref)
        if proc.returncode in (0, 1):
            return proc.returncode == 0
        raise FonteIndisponivel(proc.stderr.strip() or "git merge-base falhou")

    def base_comum(self, base: str, alvo: str) -> str | None:
        proc = self._rodar("merge-base", base, alvo)
        if proc.returncode == 0:
            return proc.stdout.strip() or None
        if proc.returncode == 1:
            return None
        raise FonteIndisponivel(proc.stderr.strip() or "git merge-base falhou")

    def arquivos_alterados(self, base: str, alvo: str) -> Sequence[str]:
        proc = self._rodar("diff", "--name-only", f"{base}..{alvo}")
        if proc.returncode != 0:
            raise FonteIndisponivel(proc.stderr.strip() or "git diff falhou")
        return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]

    def diff_u0(self, base: str, alvo: str) -> str:
        proc = self._rodar(
            "-c", "core.quotepath=false", "diff", "-U0", "--no-color", f"{base}..{alvo}"
        )
        if proc.returncode != 0:
            raise FonteIndisponivel(proc.stderr.strip() or "git diff -U0 falhou")
        return proc.stdout

    def mensagens(self, base: str, alvo: str) -> Sequence[tuple[str, str]]:
        proc = self._rodar("log", "--format=%H%x1f%B%x1e", f"{base}..{alvo}")
        if proc.returncode != 0:
            raise FonteIndisponivel(proc.stderr.strip() or "git log falhou")
        saida: list[tuple[str, str]] = []
        for reg in proc.stdout.split("\x1e"):
            limpo = reg.strip()
            if limpo and "\x1f" in limpo:
                sha_c, msg = limpo.split("\x1f", 1)
                saida.append((sha_c.strip(), msg.strip()))
        return saida

    def conteudo(self, ref: str, caminho: str) -> str | None:
        proc = self._rodar("show", f"{ref}:{caminho}")
        return proc.stdout if proc.returncode == 0 else None


# 404 (rota sem o item) e 410 (o rastreador diz que a chave não é item, como o número
# puro de débito do balde) são a mesma resposta para a guarda: o card não existe como
# item. Só falha de transporte ou 5xx vira FonteIndisponivel.
_HTTP_NAO_ENCONTRADO = frozenset({404, 410})
_HTTP_CHAVE_DE_OUTRA_CLASSE = 400


_EVENTOS_API_PADRAO = "http://127.0.0.1:8111"
_RE_CHAVE_BALDE_COMPLETA = re.compile(r"^(\d{4})\.(\d+)\.([a-z][a-z0-9-]*)$", re.IGNORECASE)
_RE_CHAVE_BALDE_ANO_CURTO = re.compile(r"^(?:dt|pe)-(\d{2})\.(\d+)$", re.IGNORECASE)
_RE_CHAVE_BALDE_NUM = re.compile(r"^(?:(?:dt|pe)-)?(\d+)$", re.IGNORECASE)


def _resolver_ref_balde(ref: str) -> tuple[str, str]:
    limpo = ref.strip().lstrip("#")
    casou = _RE_CHAVE_BALDE_COMPLETA.fullmatch(limpo)
    if casou:
        ano, num, suf = int(casou.group(1)), int(casou.group(2)), casou.group(3).lower()
        return f"{ano}.{num:04d}.{suf}", suf
    casou_curto = _RE_CHAVE_BALDE_ANO_CURTO.fullmatch(limpo)
    if casou_curto:
        ano, num = 2000 + int(casou_curto.group(1)), int(casou_curto.group(2))
        return f"{ano}.{num:04d}.dt", "dt"
    casou_num = _RE_CHAVE_BALDE_NUM.fullmatch(limpo)
    if casou_num:
        ano = datetime.now(timezone.utc).year
        num = int(casou_num.group(1))
        return f"{ano}.{num:04d}.dt", "dt"
    return limpo, "dt"


def _normalizar_linha_balde_eventos(item: Mapping[str, Any]) -> dict[str, Any]:
    dados_extra = item.get("dados") if isinstance(item.get("dados"), Mapping) else {}
    estado = str(item.get("estado") or "").strip()
    saiu = bool(estado and estado != "aberta")
    return {
        "balde": item.get("balde"),
        "chave": item.get("chave"),
        "texto": item.get("texto"),
        "esperado": item.get("esperado"),
        "onde": item.get("onde"),
        "raio": dados_extra.get("raio"),
        "saida_jeito": estado if saiu else None,
        "saida_ancora": item.get("ancora") if saiu else None,
        "saida_em": item.get("encerrado_em") if saiu else None,
    }


class _LeitorRastreadorReal:
    """Leitor HTTP local do rastreador (`RASTREADOR_URL`) e de baldes (`EVENTOS_API_URL`)."""

    def __init__(
        self,
        base: str | None = None,
        *,
        fim: float | None = None,
        eventos_base: str | None = None,
    ) -> None:
        self._base = _normalizar_base_rastreador(base or _base_rastreador())
        self._eventos_base = (
            eventos_base or os.environ.get("EVENTOS_API_URL") or _EVENTOS_API_PADRAO
        ).strip().rstrip("/")
        self._fim = fim
        self._cache: dict[str, Mapping[str, Any]] = {}
        self._schemas_baldes: list[Mapping[str, Any]] | None = None

    def _get_json_url(
        self,
        url: str,
        *,
        rotulo: str,
        sem_item: frozenset[int] = _HTTP_NAO_ENCONTRADO,
    ) -> Mapping[str, Any] | None:
        timeout = float(_TIMEOUT_RASTREADOR)
        if self._fim is not None:
            restante = self._fim - time.monotonic()
            if restante <= 0:
                raise FonteIndisponivel(f"prazo esgotado antes de consultar {rotulo}")
            timeout = min(timeout, restante)
        req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                dados = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in sem_item:
                return None
            raise FonteIndisponivel(f"{rotulo} indisponível em {url}: {exc}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise FonteIndisponivel(f"{rotulo} indisponível em {url}: {exc}") from exc
        if not isinstance(dados, Mapping):
            raise FonteIndisponivel(f"resposta inesperada de {rotulo}")
        return dados

    def _ler_schemas_baldes(self) -> list[Mapping[str, Any]]:
        if self._schemas_baldes is not None:
            return self._schemas_baldes
        dado = self._get_json_url(f"{self._eventos_base}/schemas/baldes", rotulo="API de eventos")
        baldes = dado.get("baldes") if isinstance(dado, Mapping) else None
        self._schemas_baldes = [b for b in baldes if isinstance(b, Mapping)] if isinstance(baldes, list) else []
        return self._schemas_baldes

    def _ler_item(self, card: str) -> Mapping[str, Any]:
        num = referencia_de_card(card) or card.strip().lstrip("#")
        chave_cache = f"item:{num}"
        if chave_cache in self._cache:
            return self._cache[chave_cache]
        ref_enc = urllib.parse.quote(num, safe="")
        # Chave que não é de card (a de um balde, por exemplo) volta 400: também é «não há card».
        dados_item = self._get_json_url(
            f"{self._base}/itens/{ref_enc}",
            rotulo="rastreador",
            sem_item=_HTTP_NAO_ENCONTRADO | {_HTTP_CHAVE_DE_OUTRA_CLASSE},
        )
        dados: Mapping[str, Any] = dados_item if dados_item is not None else {"_inexistente": True}
        self._cache[chave_cache] = dados
        return dados

    def _ler_linha_balde(self, num: str) -> Mapping[str, Any]:
        ref = num.strip().lstrip("#")
        chave_cache = f"dt:{ref}"
        if chave_cache in self._cache:
            return self._cache[chave_cache]
        chave_balde, sufixo = _resolver_ref_balde(ref)
        schemas = self._ler_schemas_baldes()
        preferidos: list[str] = []
        outros: list[str] = []
        for sc in schemas:
            slug = str(sc.get("balde") or "").strip()
            if not slug:
                continue
            ident = sc.get("identidade_item") if isinstance(sc.get("identidade_item"), Mapping) else {}
            suf_sc = str(ident.get("sufixo") or "").strip().lower()
            if suf_sc == sufixo:
                preferidos.append(slug)
            else:
                outros.append(slug)
        candidatos = preferidos + outros or ["debito-tecnico"]
        chave_enc = urllib.parse.quote(chave_balde, safe="")
        dados: Mapping[str, Any] = {"_inexistente": True}
        for slug in candidatos:
            slug_enc = urllib.parse.quote(slug, safe="")
            item_ev = self._get_json_url(
                f"{self._eventos_base}/eventos/baldes/{slug_enc}/{chave_enc}",
                rotulo="API de eventos",
            )
            if item_ev is not None:
                dados = _normalizar_linha_balde_eventos(item_ev)
                break
        self._cache[chave_cache] = dados
        return dados

    def estado(self, card: str) -> str | None:
        from .esteira_admissao import extrair_dts_da_chave

        dts = extrair_dts_da_chave(card)
        if dts:
            ultimo_ativo = "aberta"
            for num in dts:
                linha = self._ler_linha_balde(num)
                if linha.get("_inexistente"):
                    return "inexistente"
                jeito = str(linha.get("saida_jeito") or "").strip()
                if jeito == "despachada":
                    ref_item = str(linha.get("chave") or f"dt-{num}").strip()
                    item = self._ler_item(ref_item)
                    if item.get("_inexistente"):
                        return "despachada"
                    est_item = str(item.get("estado") or "").strip()
                    if not item.get("aberto"):
                        return est_item or "despachada"
                    ultimo_ativo = est_item
                elif jeito:
                    return jeito
            return ultimo_ativo
        item = self._ler_item(card)
        if item.get("_inexistente"):
            return "inexistente"
        val = item.get("estado")
        return str(val).strip() if val is not None else None

    def texto_do_card(self, card: str) -> str | None:
        from .esteira_admissao import extrair_dts_da_chave

        dts = extrair_dts_da_chave(card)
        if dts:
            partes: list[str] = []
            for num in dts:
                linha = self._ler_linha_balde(num)
                if linha.get("_inexistente"):
                    continue
                for campo in ("texto", "esperado", "onde"):
                    val = str(linha.get(campo) or "").strip()
                    if val:
                        partes.append(val)
                raio = linha.get("raio")
                if isinstance(raio, list):
                    partes.extend(str(r).strip() for r in raio if str(r).strip())
                elif isinstance(raio, str) and raio.strip():
                    partes.append(raio.strip())
            return "\n".join(partes)
        item = self._ler_item(card)
        if item.get("_inexistente"):
            return ""
        campos = [str(c.get("texto") or "") for c in item.get("campos") or () if isinstance(c, Mapping)]
        return "\n\n".join(p for p in (str(item.get("titulo") or ""), *campos) if p)


_ARQUIVO_ESCAPES_PADRAO = "escapes-do-dono.jsonl"
_MIN_LEN_SHA_PREFIXO = 7
_TIMEOUT_VALKEY_LEITURA_S = 0.5
_TIMEOUT_VALKEY_CONEXAO_S = 0.1
_PARTES_CHAVE_MIN_REGUA = 3


def _sha_corresponde(candidato: str, alvo_sha: str) -> bool:
    c = candidato.strip().lower()
    a = alvo_sha.strip().lower()
    if not c or not a:
        return False
    if c == a:
        return True
    if min(len(c), len(a)) < _MIN_LEN_SHA_PREFIXO:
        return False
    return a.startswith(c) or c.startswith(a)


def _partes_chave_veredito(chave: str) -> tuple[str, str, str, str]:
    limpa = chave.strip()
    if "veredito:" in limpa:
        limpa = limpa.split("veredito:", 1)[1]
    partes = limpa.split("|")
    alvo_ref = partes[0].strip() if partes else ""
    serv_ref = partes[1].strip() if len(partes) > 1 else ""
    reguas_ref = partes[2].strip() if len(partes) >= _PARTES_CHAVE_MIN_REGUA else ""
    alvo_parte, _, versao_parte = alvo_ref.partition("@")
    return alvo_parte.strip(), versao_parte.strip(), serv_ref, reguas_ref


def _registro_casa_familia_sha(reg: Mapping[str, Any], familia: str, sha: str) -> bool:
    chave_ref = str(reg.get("chave") or reg.get("quadrupla") or reg.get("veredito_chave") or "")
    alvo_parte, versao_parte, _, _ = _partes_chave_veredito(chave_ref)
    alvo = str(reg.get("alvo") or alvo_parte).strip()
    fam_reg = str(reg.get("familia") or "").strip()
    sha_reg = str(reg.get("sha") or versao_parte).strip()
    if not sha_reg and alvo.startswith("release:"):
        partes_r = alvo.split(":")
        if len(partes_r) >= _PARTES_CHAVE_MIN_REGUA:
            sha_reg = partes_r[2].strip()
    if not _sha_corresponde(sha_reg, sha):
        return False
    if fam_reg:
        return fam_reg == familia
    if alvo in (familia, f"repositorio:{familia}") or alvo_parte in (familia, f"repositorio:{familia}"):
        return True
    if alvo.startswith("release:"):
        stack_slug = alvo.split(":", 2)[1].strip()
        return stack_slug == familia or f"platafirma-{stack_slug}" == familia
    return False


def _normalizar_veredito_valkey(reg: Mapping[str, Any]) -> dict[str, Any]:
    norm = dict(reg)
    marca = norm.get("marca_catraca")
    if isinstance(marca, Mapping) and not norm.get("data_fim"):
        data_fim = str(marca.get("data_fim") or "").strip()
        if data_fim:
            norm["data_fim"] = data_fim
    if not (norm.get("guarda") or norm.get("regua") or norm.get("quesito")):
        _, _, serv_ref, reguas_ref = _partes_chave_veredito(str(norm.get("chave") or ""))
        if reguas_ref:
            norm["regua"] = reguas_ref
            reg_low = reguas_ref.lower()
            serv_low = serv_ref.lower()
            if "sincronizacao" in reg_low or (
                "cobertura" in reg_low and ("suite-de-testes" in serv_low or "lint" in serv_low)
            ):
                norm["guarda"] = "sincronizacao"
            elif "subida" in reg_low:
                norm["guarda"] = "subida"
    return norm


def _normalizar_decisao_escape(reg: Mapping[str, Any]) -> dict[str, Any] | None:
    norm = dict(reg)
    evento = str(norm.get("evento") or "").strip().lower()
    if evento == "escape-do-dono":
        if not str(norm.get("motivo") or "").strip():
            return None
        if not norm.get("tipo"):
            norm["tipo"] = "escape-do-dono"
        if not norm.get("guarda") and norm.get("guarda_id"):
            norm["guarda"] = str(norm["guarda_id"]).strip()
    return norm


class _LeitorFicharioReal:
    """Leitor real do fichário sobre o leitor único (sem segredos nem escrita)."""

    def __init__(
        self,
        *,
        valkey: Any | None = None,
        arquivo_escapes: Path | None = None,
        instancia_dir: Path | None = None,
    ) -> None:
        self._valkey = valkey
        self._arquivo_escapes = arquivo_escapes
        self._instancia_dir = instancia_dir

    def _obter_valkey(self) -> Any:
        if self._valkey is not None:
            return self._valkey
        try:
            import redis
        except ImportError as exc:
            raise FonteIndisponivel(f"cliente redis/valkey ausente: {exc}") from exc
        host = os.environ.get("FILA_REDIS_HOST", "127.0.0.1")
        porta = int(os.environ.get("FILA_REDIS_PORT", "6379"))
        return redis.Redis(
            host=host,
            port=porta,
            decode_responses=True,
            socket_timeout=_TIMEOUT_VALKEY_LEITURA_S,
            socket_connect_timeout=_TIMEOUT_VALKEY_CONEXAO_S,
        )

    def _caminho_escapes(self) -> Path:
        if self._arquivo_escapes is not None:
            return self._arquivo_escapes
        env_reg = (os.environ.get("PF_ESCAPE_REGISTRO") or "").strip()
        if env_reg:
            return Path(env_reg)
        inst = self._instancia_dir or Path(os.environ.get("PLATAFIRMA_INSTANCIA", "/srv/platafirma/casa"))
        return inst / "var" / "esteira" / _ARQUIVO_ESCAPES_PADRAO

    @staticmethod
    def _rodar_no_retrato(fn: Callable[[Any], Any]) -> Any:
        try:
            with _RetratoLeitura() as retrato:
                return fn(retrato)
        except _RecusaLeitura as exc:
            if exc.codigo != "conexoes-esgotadas":
                raise FonteIndisponivel(f"fichário indisponível: {exc}") from exc
        except OSError as exc:
            raise FonteIndisponivel(f"fichário indisponível: {exc}") from exc
        try:
            with _RetratoLeitura() as retrato:
                return fn(retrato)
        except (_RecusaLeitura, OSError) as exc:
            raise FonteIndisponivel(f"fichário indisponível: {exc}") from exc

    def ficha(self, chave: str) -> Mapping[str, Any] | None:
        def _ler(retrato: Any) -> Mapping[str, Any] | None:
            f = _ficha_da_chave(retrato, chave)
            if f is None:
                return None
            linhas = retrato.consultar(_SQL_FICHA_INTEIRA, f.uuid)
            if not linhas or not isinstance(linhas[0].get("ficha"), Mapping):
                return None
            return dict(linhas[0]["ficha"])

        return self._rodar_no_retrato(_ler)

    def fichas_de_teste(self, repositorio: str | None = None) -> Sequence[Mapping[str, Any]]:
        """Fichas de teste da casa; com `repositorio`, só as da família.

        A ficha de teste é da família quando a construção de que ela trata
        (`trata-de`) se versiona em `repositorio:<familia>` (`versiona-se-em`).
        Sem o recorte, os predicados cobrariam fichas de outras famílias.
        """
        sql = """
            SELECT f.chave_humana AS chave
              FROM casa.ficha f
              JOIN casa.shape c ON c.uuid = f.classe
             WHERE c.slug = 'teste'
             ORDER BY f.chave_humana
        """

        def _listar(retrato: Any) -> list[Mapping[str, Any]]:
            cache: dict[str, Mapping[str, Any] | None] = {}

            def ler(chave: str) -> Mapping[str, Any] | None:
                if chave not in cache:
                    f = _ficha_da_chave(retrato, chave) if chave else None
                    det = retrato.consultar(_SQL_FICHA_INTEIRA, f.uuid) if f is not None else None
                    cache[chave] = (
                        dict(det[0]["ficha"]) if det and isinstance(det[0].get("ficha"), Mapping) else None
                    )
                return cache[chave]

            saida: list[Mapping[str, Any]] = []
            for ln in retrato.consultar(sql):
                ficha = ler(str(ln.get("chave") or "").strip())
                if ficha is None:
                    continue
                if repositorio and not teste_da_familia(ficha, ler, repositorio):
                    continue
                saida.append(ficha)
            return saida

        return self._rodar_no_retrato(_listar)

    def vistas_de_canal(self) -> dict[str, list[str]]:
        """Mapa `{slug_da_tela: [atos...]}` lido das fichas `tela` com `atos` na Olaria."""
        sql = """
            SELECT f.chave_humana AS chave
              FROM casa.ficha f
              JOIN casa.shape c ON c.uuid = f.classe
             WHERE c.slug = 'tela'
             ORDER BY f.chave_humana
        """

        def _listar(retrato: Any) -> dict[str, list[str]]:
            vistas: dict[str, list[str]] = {}
            for ln in retrato.consultar(sql):
                chave = str(ln.get("chave") or "").strip()
                if not chave:
                    continue
                f = _ficha_da_chave(retrato, chave)
                if f is None:
                    continue
                det = retrato.consultar(_SQL_FICHA_INTEIRA, f.uuid)
                if not det or not isinstance(det[0].get("ficha"), Mapping):
                    continue
                ficha = det[0]["ficha"]
                slug = chave.split(":", 1)[1].strip() if ":" in chave else chave
                dados = ficha.get("dados")
                atos_raw = dados.get("atos") if isinstance(dados, Mapping) else None
                if isinstance(atos_raw, list):
                    atos = [str(a).strip() for a in atos_raw if str(a).strip()]
                    if atos:
                        vistas[slug] = atos
            return vistas

        return self._rodar_no_retrato(_listar)

    def vereditos(self, familia: str, sha: str) -> Sequence[Mapping[str, Any]]:
        """Lê vereditos da família/revisão no Valkey e projeta `marca_catraca.data_fim`."""
        try:
            cli = self._obter_valkey()
            chaves = list(cli.scan_iter(match="*veredito:*"))
        except FonteIndisponivel:
            raise
        except Exception as exc:  # noqa: BLE001 — fail closed: falha de leitura vira FonteIndisponivel
            raise FonteIndisponivel(f"valkey indisponível ao ler vereditos: {exc}") from exc

        saida: list[Mapping[str, Any]] = []
        for chave_vk in chaves:
            try:
                bruto = cli.get(chave_vk)
            except Exception as exc:  # noqa: BLE001 — fail closed na leitura de cada chave
                raise FonteIndisponivel(f"valkey falhou ao ler '{chave_vk}': {exc}") from exc
            if bruto is None:
                continue
            try:
                reg = json.loads(bruto) if isinstance(bruto, str) else bruto
            except ValueError as exc:
                raise FonteIndisponivel(f"veredito corrompido no Valkey em '{chave_vk}': {exc}") from exc
            if not isinstance(reg, Mapping):
                raise FonteIndisponivel(f"veredito inesperado no Valkey em '{chave_vk}'")
            if _registro_casa_familia_sha(reg, familia, sha):
                saida.append(_normalizar_veredito_valkey(reg))
        return tuple(saida)

    def decisoes_do_dono(self, familia: str, sha: str) -> Sequence[Mapping[str, Any]]:
        """Lê escapes e decisões gravados em `escapes-do-dono.jsonl` (fail closed se ilegível)."""
        arq = self._caminho_escapes()
        if not arq.exists():
            return ()
        try:
            linhas = arq.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            raise FonteIndisponivel(f"registro de escapes ilegível em {arq}: {exc}") from exc

        saida: list[Mapping[str, Any]] = []
        for lineno, linha in enumerate(linhas, 1):
            txt = linha.strip()
            if not txt:
                continue
            try:
                reg = json.loads(txt)
            except ValueError as exc:
                raise FonteIndisponivel(f"linha {lineno} inválida em {arq}: {exc}") from exc
            if not isinstance(reg, Mapping):
                raise FonteIndisponivel(f"linha {lineno} fora de objeto JSON em {arq}")
            if not _registro_casa_familia_sha(reg, familia, sha):
                continue
            norm = _normalizar_decisao_escape(reg)
            if norm is not None:
                saida.append(norm)
        return tuple(saida)


def _adaptar_esteira(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    raiz: Path,
    ctx_rodada: _ContextoRodada,
) -> _ResultadoDetector:
    if not alvo.familia:
        raise ErroServicoLint(1, "alvo-incompleto", "alvo da esteira exige o campo 'familia'")
    if not alvo.sha:
        raise ErroServicoLint(1, "alvo-incompleto", "alvo da esteira exige o campo 'sha'")
    if not regua.lista:
        raise ErroServicoLint(1, "regua-inexistente", f"régua '{regua.slug}' não encontrada no acervo")

    ctx_guarda = ContextoGuarda(
        familia=alvo.familia,
        hoje=ctx_rodada.relogio(),
        card=alvo.card,
        sha=alvo.sha,
        sha_main=alvo.sha_main,
        sha_anterior=alvo.sha_anterior,
        raiz=raiz,
        alvo=alvo.chave,
        fichario=ctx_rodada.fichario if ctx_rodada.fichario is not None else _LeitorFicharioReal(),
        rastreador=(
            ctx_rodada.rastreador
            if ctx_rodada.rastreador is not None
            else _LeitorRastreadorReal(fim=ctx_rodada.fim)
        ),
        git=ctx_rodada.git if ctx_rodada.git is not None else _LeitorGitReal(raiz, fim=ctx_rodada.fim),
    )
    try:
        res = julgar_esteira(regua.lista, ctx_guarda, PREDICADOS_ESTEIRA)
    except ErroCatraca as exc:
        raise ErroServicoLint(1, "regua-inexistente", str(exc)) from exc

    rev = regua.lista.get("rev") or 1
    marca = (
        MarcaCatraca(itens=res.itens_catraca, data_fim=res.data_fim)
        if res.marca_catraca and res.data_fim
        else None
    )
    return _ResultadoDetector(
        apontamentos=list(res.apontamentos),
        versao_regua=f"rev{rev}",
        nao_julgados=res.nao_julgados,
        inconclusivo=res.inconclusivo,
        marca_catraca=marca,
        reutilizavel=res.reutilizavel,
        motivo_sem_reuso=res.motivo_sem_reuso,
    )


def _figuras_tocadas(alvo: AlvoLint, raiz: Path, ctx_rodada: _ContextoRodada) -> list[str]:
    extensoes = set(_EXTENSOES_DIAGRAMA) | _EXTENSOES_RASTER
    if alvo.sha and alvo.sha_main:
        git = ctx_rodada.git if ctx_rodada.git is not None else _LeitorGitReal(raiz, fim=ctx_rodada.fim)
        caminhos = [Path(p).as_posix() for p in git.arquivos_alterados(alvo.sha_main, alvo.sha)]
    elif alvo.caminho:
        caminhos = [Path(alvo.caminho).as_posix()]
    else:
        return []
    return [
        rel
        for rel in caminhos
        if Path(rel).suffix.lower() in extensoes and (raiz / rel).is_file()
    ]


def _adaptar_diagrama(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    raiz: Path,
    ctx_rodada: _ContextoRodada,
) -> _ResultadoDetector:
    rev = (regua.lista.get("rev") if regua.lista else None) or 1
    tocadas = _figuras_tocadas(alvo, raiz, ctx_rodada)
    if not tocadas:
        return _ResultadoDetector(apontamentos=[], versao_regua=f"rev{rev}")

    apontamentos: list[Apontamento] = []
    for rel in tocadas:
        caminho = raiz / rel
        ext = caminho.suffix.lower()
        if ext in _EXTENSOES_DIAGRAMA:
            status, apt = _compilar_diagrama(caminho)
            if status == "kroki":
                detalhe = apt.o_que_fere if apt is not None else f"Kroki indisponível ao compilar {rel}"
                raise ErroServicoLint(3, "dependencia-sem-resposta", detalhe)
            if status == "quebrado" and apt is not None:
                apontamentos.append(
                    Apontamento(
                        arquivo=rel,
                        linha=apt.linha,
                        o_que_fere=apt.o_que_fere,
                        cura=apt.cura,
                        severidade="bloqueante",
                        id=apt.id or "Diagrama",
                    )
                )
        elif ext in _EXTENSOES_RASTER:
            slide_com_svg = (
                ext == ".png"
                and "slide" in rel.lower()
                and caminho.with_suffix(".svg").is_file()
            )
            if not slide_com_svg:
                apontamentos.append(
                    Apontamento(
                        arquivo=rel,
                        linha=1,
                        o_que_fere=f"Raster: arquivo raster ({ext}) versionado em {rel}",
                        cura="publique o SVG; em slide, guarde o SVG ao lado do PNG",
                        severidade="bloqueante",
                        id="Raster",
                    )
                )
    return _ResultadoDetector(apontamentos=apontamentos, versao_regua=f"rev{rev}")


_CURA_PADRAO_FR1 = (
    "Em modo serviço, remova a cópia de platafirma/ui ou TAIPA_IMAGEM do Dockerfile e "
    "promova a stack da Taipa (ops promover platafirma-ui) para alinhar /taipa/versao.txt. "
    "Em cópia pelo lugar único, declare ARG TAIPA_IMAGEM sem valor padrão com "
    "FROM ${TAIPA_IMAGEM} AS <alias> e COPY --from=<alias>, remova referências literais e "
    "alinhe platafirma-harness@registro/taipa-versao.json à versão em "
    "platafirma-ui/src/base/package.json. "
    "Em cópia literal, alinhe a referência de platafirma/ui no Dockerfile."
)
_CURA_PADRAO_FR2 = (
    "Restaure o Dockerfile legível e a leitura de platafirma-ui/src/base/package.json. "
    "Em modo serviço, declare a origem em registro/consumidores-taipa.json e garanta "
    "resposta HTTP 200 direta (sem 3xx) com platafirma-ui <versao> em /taipa/versao.txt. "
    "Em cópia pelo lugar único, mantenha registro/taipa-versao.json válido. "
    "Em cópia literal, use COPY --from=platafirma/ui:<versao>[@sha256:<digest>] ou "
    "estágio FROM platafirma/ui:<versao>[@sha256:<digest>] AS <alias> pareado com "
    "COPY --from=<alias>."
)
_CURA_PADRAO_FR3 = (
    "Inclua o consumidor em registro/consumidores-taipa.json ou remova a cópia não "
    "declarada de platafirma/ui ou do estágio TAIPA_IMAGEM."
)


def _curas_front(lista: Mapping[str, Any]) -> dict[str, str]:
    curas = {"FR1": _CURA_PADRAO_FR1, "FR2": _CURA_PADRAO_FR2, "FR3": _CURA_PADRAO_FR3}
    for item in lista.get("itens", []):
        ident = str(item.get("id", "")).strip()
        cura = str(item.get("cura", "")).strip()
        if ident in curas and cura:
            curas[ident] = cura
    return curas


def _montar_raizes_front(alvo: AlvoLint) -> dict[str, Path]:
    raizes = _front.raizes_release_padrao()
    familia = alvo.familia or (alvo.chave.split(":", 1)[1] if ":" in alvo.chave else "")
    if alvo.raiz is not None and familia:
        raizes[familia] = Path(alvo.raiz)
    return raizes


def _conferir_front_do_alvo(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
) -> tuple[_front.ResultadoFront, str, dict[str, str]]:
    if not regua.lista:
        raise ErroServicoLint(
            1,
            "regua-inexistente",
            f"régua '{regua.chave_canonica}' não encontrada no acervo",
        )
    rev = regua.lista.get("rev") or 1
    try:
        res = _front.conferir_consumidores(raizes=_montar_raizes_front(alvo))
    except _front.ErroListaConsumidores as exc:
        raise ErroServicoLint(3, "dependencia-sem-resposta", str(exc)) from exc
    return res, f"rev{rev}", _curas_front(regua.lista)


def _adaptar_front(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    _raiz: Path,
    _ctx: _ContextoRodada,
) -> _ResultadoDetector:
    res, versao_regua, curas = _conferir_front_do_alvo(regua, alvo)
    apontamentos: list[Apontamento] = []
    nao_julgados: list[str] = []
    inconclusivo = False
    for item in res.itens:
        if item.estado == _front.ESTADO_DIVERGENTE:
            apontamentos.append(
                Apontamento(
                    arquivo=item.id,
                    linha=item.linha or 1,
                    o_que_fere=item.detalhe,
                    cura=curas["FR1"],
                    severidade="bloqueante",
                    id="FR1",
                )
            )
        elif item.estado == _front.ESTADO_NAO_CONSEGUI_OLHAR:
            apontamentos.append(
                Apontamento(
                    arquivo=item.id,
                    linha=item.linha or 1,
                    o_que_fere=item.detalhe,
                    cura=curas["FR2"],
                    severidade="aviso",
                    id="FR2",
                )
            )
            if "FR2" not in nao_julgados:
                nao_julgados.append("FR2")
            inconclusivo = True
    for nm in res.nao_medidos:
        apontamentos.append(
            Apontamento(
                arquivo=nm.id,
                linha=nm.linha or 1,
                o_que_fere=nm.detalhe,
                cura=curas["FR3"],
                severidade="aviso",
                id="FR3",
            )
        )
        if "FR3" not in nao_julgados:
            nao_julgados.append("FR3")
        inconclusivo = True
    return _ResultadoDetector(
        apontamentos=apontamentos,
        versao_regua=versao_regua,
        nao_julgados=tuple(nao_julgados),
        inconclusivo=inconclusivo,
    )


_TOKENS_ALCANCE = 2
_ARQUIVOS_ACESSO_OBRIGATORIOS = ("sujeitos.yaml", "politica.yaml", "superficies.yaml")


def _versao_regua_lista(regua: _ReguaResolvida) -> str:
    rev = (regua.lista.get("rev") if regua.lista else None) or 1
    return f"rev{rev}"


def _adaptar_fossil(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    raiz: Path,
    _ctx: _ContextoRodada,
) -> _ResultadoDetector:
    apontamentos = verificar_fossil(raiz, alvo=alvo.caminho)
    return _ResultadoDetector(apontamentos=apontamentos, versao_regua=_versao_regua_lista(regua))


def _adaptar_repo(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    raiz: Path,
    _ctx: _ContextoRodada,
) -> _ResultadoDetector:
    apontamentos = verificar_repo(raiz, staged=False, alvo=alvo.caminho)
    return _ResultadoDetector(apontamentos=apontamentos, versao_regua=_versao_regua_lista(regua))


def _adaptar_superficie(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    raiz: Path,
    _ctx: _ContextoRodada,
) -> _ResultadoDetector:
    apontamentos = verificar_superficie(raiz, staged=False, alvo=alvo.caminho)
    return _ResultadoDetector(apontamentos=apontamentos, versao_regua=_versao_regua_lista(regua))


def _adaptar_arranque(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    raiz: Path,
    _ctx: _ContextoRodada,
) -> _ResultadoDetector:
    apontamentos = verificar_arranque(raiz, staged=False, alvo=alvo.caminho)
    return _ResultadoDetector(apontamentos=apontamentos, versao_regua=_versao_regua_lista(regua))


def _adaptar_vocabulario(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    raiz: Path,
    _ctx: _ContextoRodada,
) -> _ResultadoDetector:
    apontamentos = verificar_vocabulario(raiz, alvo=alvo.caminho)
    return _ResultadoDetector(apontamentos=apontamentos, versao_regua=_versao_regua_lista(regua))


def _adaptar_chapeu(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    raiz: Path,
    _ctx: _ContextoRodada,
) -> _ResultadoDetector:
    apontamentos = verificar_chapeu(raiz, alvo=alvo.caminho)
    return _ResultadoDetector(apontamentos=apontamentos, versao_regua=_versao_regua_lista(regua))


def _adaptar_testes(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    raiz: Path,
    _ctx: _ContextoRodada,
) -> _ResultadoDetector:
    apontamentos, _chave, rev = verificar_testes(raiz, alvo=alvo.caminho)
    rev_final = (regua.lista.get("rev") if regua.lista else None) or rev or 1
    return _ResultadoDetector(apontamentos=apontamentos, versao_regua=f"rev{rev_final}")


def _mensagens_commit_do_alvo(
    alvo: AlvoLint,
    raiz: Path,
    ctx: _ContextoRodada,
) -> list[tuple[str, str]]:
    if alvo.texto is not None:
        return [(alvo.caminho or alvo.chave, alvo.texto)]
    if alvo.sha and alvo.sha_main and alvo.sha != alvo.sha_main:
        git = ctx.git if ctx.git is not None else _LeitorGitReal(raiz, fim=ctx.fim)
        base = git.base_comum(alvo.sha_main, alvo.sha) or alvo.sha_main
        return [(sha_c[:12], msg) for sha_c, msg in git.mensagens(base, alvo.sha)]
    restante = ctx.fim - time.monotonic()
    if restante <= 0:
        raise FonteIndisponivel(f"prazo esgotado antes de ler HEAD de {raiz}")
    try:
        proc = subprocess.run(
            ["git", "show", "-s", "--format=%B", "HEAD"],
            cwd=raiz,
            capture_output=True,
            text=True,
            timeout=min(float(_PRAZO_GIT_S), restante),
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise FonteIndisponivel(f"git indisponível ao ler HEAD de {raiz}: {exc}") from exc
    if proc.returncode == 0 and proc.stdout.strip():
        return [("HEAD", proc.stdout)]
    return []


def _adaptar_commit(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    raiz: Path,
    ctx: _ContextoRodada,
) -> _ResultadoDetector:
    versao = _versao_regua_lista(regua)
    decl = declaracao_de_commit(raiz) or {}
    timeout_padrao = float(decl.get("timeout") or _TIMEOUT_RASTREADOR)
    if alvo.texto is None and alvo.caminho:
        caminho = Path(alvo.caminho) if Path(alvo.caminho).is_absolute() else (raiz / alvo.caminho)
        if not caminho.is_file():
            restante = ctx.fim - time.monotonic()
            if restante <= 0:
                raise ErroServicoLint(
                    5,
                    "tempo-esgotado",
                    f"prazo esgotado ao conferir commit '{alvo.caminho}' em '{alvo.chave}'",
                )
            return _ResultadoDetector(
                apontamentos=verificar_commit(
                    raiz,
                    alvo=alvo.caminho,
                    timeout_s=min(timeout_padrao, restante),
                ),
                versao_regua=versao,
            )
        mensagens = [(alvo.caminho, caminho.read_text(encoding="utf-8", errors="replace"))]
    else:
        mensagens = _mensagens_commit_do_alvo(alvo, raiz, ctx)

    if not mensagens:
        return _ResultadoDetector(
            apontamentos=[],
            versao_regua=versao,
            nao_julgados=("commit",),
            inconclusivo=True,
        )

    apontamentos: list[Apontamento] = []
    for rotulo, msg in mensagens:
        restante = ctx.fim - time.monotonic()
        if restante <= 0:
            raise ErroServicoLint(
                5,
                "tempo-esgotado",
                f"prazo esgotado ao conferir commit '{rotulo}' em '{alvo.chave}'",
            )
        apontamentos.extend(
            verificar_commit(
                raiz,
                alvo=rotulo,
                texto_mensagem=msg,
                timeout_s=min(timeout_padrao, restante),
            )
        )
    return _ResultadoDetector(apontamentos=apontamentos, versao_regua=versao)


def _adaptar_alcance(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    raiz: Path,
    _ctx: _ContextoRodada,
) -> _ResultadoDetector:
    versao = _versao_regua_lista(regua)
    pol_dir = Path(politica_dir_padrao())
    faltando = [nome for nome in _ARQUIVOS_ACESSO_OBRIGATORIOS if not (pol_dir / nome).is_file()]
    if faltando:
        raise ErroServicoLint(
            3,
            "dependencia-sem-resposta",
            f"fontes de acesso inacessíveis em {pol_dir}: faltam {', '.join(faltando)}",
        )
    alvo_str = (alvo.caminho or "").strip()
    if not alvo_str:
        return _ResultadoDetector(
            apontamentos=[],
            versao_regua=versao,
            nao_julgados=("alcance",),
            inconclusivo=True,
        )
    apontamentos = verificar_alcance(raiz, alvo=alvo_str)
    tokens = alvo_str.split()
    if len(tokens) < _TOKENS_ALCANCE:
        return _ResultadoDetector(
            apontamentos=apontamentos,
            versao_regua=versao,
            nao_julgados=("alcance",),
            inconclusivo=True,
        )
    cadeia = cadeia_de_alcance(tokens[0], tokens[1], str(raiz), str(pol_dir))
    motivo = str(cadeia.get("motivo") or "")
    if not cadeia.get("saltos") and "ilegivel" in motivo:
        raise ErroServicoLint(3, "dependencia-sem-resposta", motivo)
    inconclusivo = cadeia.get("estado") == "indeterminavel"
    return _ResultadoDetector(
        apontamentos=apontamentos,
        versao_regua=versao,
        nao_julgados=("alcance",) if inconclusivo else (),
        inconclusivo=inconclusivo,
    )


def _nome_repositorio_alvo(alvo: AlvoLint) -> str:
    familia = (alvo.familia or "").strip()
    if familia:
        return familia
    chave = (alvo.chave or "").strip()
    if chave.startswith("repositorio:"):
        chave = chave.split(":", 1)[1].strip()
    return chave.split("@", 1)[0].strip()


def _caminho_no_diretorio(caminho: str, diretorio: str) -> bool:
    cam = caminho.strip("/")
    pref = diretorio.strip("/")
    return cam == pref or cam.startswith(f"{pref}/")


def _carregar_vistas_para_regua(ctx_rodada: _ContextoRodada) -> dict[str, list[str]] | None:
    fichario = ctx_rodada.fichario if ctx_rodada.fichario is not None else _LeitorFicharioReal()
    leitor_vistas = getattr(fichario, "vistas_de_canal", None)
    if not callable(leitor_vistas):
        return None
    brutas = leitor_vistas()
    if not isinstance(brutas, Mapping):
        return None
    return {str(k): [str(a) for a in v] for k, v in brutas.items()}


def _adaptar_regua_front_ui(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    raiz: Path,
    ctx_rodada: _ContextoRodada,
    versao: str,
) -> _ResultadoDetector:
    sha_base: str | None = None
    git_dir: Path | None = None
    if alvo.sha and alvo.sha_main and alvo.sha != alvo.sha_main:
        git = ctx_rodada.git if ctx_rodada.git is not None else _LeitorGitReal(raiz, fim=ctx_rodada.fim)
        sha_base = git.base_comum(alvo.sha_main, alvo.sha) or alvo.sha_main
        git_dir = getattr(git, "git_dir", None)
    elif alvo.sha_main and alvo.sha != alvo.sha_main:
        sha_base = alvo.sha_main

    vistas = _carregar_vistas_para_regua(ctx_rodada)
    opcoes = _regua_front.OpcoesReguaFront(
        sha_base=sha_base,
        sha_alvo=alvo.sha or None,
        git_dir=git_dir,
        vistas=vistas,
        curas=_regua_front.curas_do_gabarito(regua.lista),
    )
    apontamentos, nao_julgados, inconclusivo = _regua_front.verificar_regua_front(
        raiz,
        opcoes=opcoes,
    )
    return _ResultadoDetector(
        apontamentos=apontamentos,
        versao_regua=versao,
        nao_julgados=nao_julgados,
        inconclusivo=inconclusivo,
    )


def _selecionar_entradas_regua_front(
    entradas: Sequence[_regua_front.EntradaMapaTela],
    alvo: AlvoLint,
    raiz: Path,
    ctx_rodada: _ContextoRodada,
) -> list[tuple[str, str]]:
    """Seleciona pares `(perfil, caminho)` de tela afetados pelo diff ou alvo."""
    em_diff = bool(alvo.sha and alvo.sha_main and alvo.sha != alvo.sha_main)
    if em_diff:
        git = ctx_rodada.git if ctx_rodada.git is not None else _LeitorGitReal(raiz, fim=ctx_rodada.fim)
        base = git.base_comum(alvo.sha_main, alvo.sha) or alvo.sha_main
        alterados = [Path(p).as_posix().lstrip("./") for p in git.arquivos_alterados(base, alvo.sha)]
        return [
            (entrada.perfil, entrada.diretorio)
            for entrada in entradas
            if any(_caminho_no_diretorio(rel, entrada.diretorio) for rel in alterados)
            and (raiz / entrada.diretorio).exists()
        ]

    if alvo.caminho:
        cam = Path(alvo.caminho).as_posix().strip("/")
        selecionados: list[tuple[str, str]] = []
        for entrada in entradas:
            if _caminho_no_diretorio(cam, entrada.diretorio) and (raiz / cam).exists():
                selecionados.append((entrada.perfil, cam))
            elif _caminho_no_diretorio(entrada.diretorio, cam) and (raiz / entrada.diretorio).exists():
                selecionados.append((entrada.perfil, entrada.diretorio))
        return selecionados

    return [
        (entrada.perfil, entrada.diretorio)
        for entrada in entradas
        if (raiz / entrada.diretorio).exists()
    ]


def _adaptar_regua_front(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    raiz: Path,
    ctx_rodada: _ContextoRodada,
) -> _ResultadoDetector:
    versao = _versao_regua_lista(regua)
    repo = _nome_repositorio_alvo(alvo)
    entradas = _regua_front.MAPA_TELAS_POR_REPOSITORIO.get(repo)
    if repo != _regua_front.REPOSITORIO_UI and not entradas:
        return _ResultadoDetector(apontamentos=[], versao_regua=versao)
    if not regua.lista:
        raise ErroServicoLint(
            1,
            "regua-inexistente",
            f"régua '{regua.chave_canonica}' não encontrada no acervo",
        )
    if repo == _regua_front.REPOSITORIO_UI:
        return _adaptar_regua_front_ui(regua, alvo, raiz, ctx_rodada, versao)

    selecionados = _selecionar_entradas_regua_front(entradas or (), alvo, raiz, ctx_rodada)
    if not selecionados:
        return _ResultadoDetector(apontamentos=[], versao_regua=versao)

    por_perfil: dict[str, list[str]] = {}
    for perfil, caminho in selecionados:
        por_perfil.setdefault(perfil, []).append(caminho)

    curas = _regua_front.curas_do_gabarito(regua.lista)
    apontamentos_totais: list[Apontamento] = []
    nao_julgados_totais: list[str] = []
    inconclusivo_total = False
    for perfil, alvos_perfil in por_perfil.items():
        opcoes = _regua_front.OpcoesReguaFront(
            perfil=perfil,
            alvos=tuple(dict.fromkeys(alvos_perfil)),
            severidade="aviso",
            curas=curas,
        )
        apontamentos, nao_julgados, inconclusivo = _regua_front.verificar_regua_front(
            raiz,
            opcoes=opcoes,
        )
        apontamentos_totais.extend(apontamentos)
        nao_julgados_totais.extend(nao_julgados)
        inconclusivo_total = inconclusivo_total or inconclusivo

    return _ResultadoDetector(
        apontamentos=apontamentos_totais,
        versao_regua=versao,
        nao_julgados=tuple(dict.fromkeys(nao_julgados_totais)),
        inconclusivo=inconclusivo_total,
    )


REGISTRO_ADAPTADORES: Mapping[
    str,
    Callable[[_ReguaResolvida, AlvoLint, Path, _ContextoRodada], _ResultadoDetector],
] = {
    "codigo": _adaptar_codigo,
    "prosa": _adaptar_prosa,
    "card": _adaptar_card,
    "card-commit": _adaptar_card_commit,
    "organizacao": _adaptar_organizacao,
    "acervo": _adaptar_acervo,
    "esteira": _adaptar_esteira,
    "diagrama": _adaptar_diagrama,
    "front": _adaptar_front,
    "regua-de-front": _adaptar_regua_front,
    "fossil": _adaptar_fossil,
    "repo": _adaptar_repo,
    "superficie": _adaptar_superficie,
    "arranque": _adaptar_arranque,
    "commit": _adaptar_commit,
    "vocabulario": _adaptar_vocabulario,
    "alcance": _adaptar_alcance,
    "chapeu": _adaptar_chapeu,
    "testes": _adaptar_testes,
}


def _executar_detector_real(
    regua: _ReguaResolvida,
    alvo: AlvoLint,
    ctx: _ContextoRodada,
) -> _ResultadoDetector:
    """Aciona o detector real da classe do lint sem saída lateral nem verde falso."""
    raiz = alvo.raiz or Path(".")
    try:
        adaptador = REGISTRO_ADAPTADORES.get(regua.classe)
        if adaptador is None:
            raise ErroServicoLint(5, "sem-detector", f"classe de detector desconhecida: {regua.classe}")
        return adaptador(regua, alvo, raiz, ctx)
    except ErroServicoLint:
        raise
    except (FonteIndisponivel, ErroLeituraLista) as exc:
        raise ErroServicoLint(3, "dependencia-sem-resposta", str(exc)) from exc
    except ValueError as exc:
        raise _traduzir_erro_detector(exc, regua.slug) from exc
    except ErroAcervo as exc:
        saida = 1 if exc.rc == _EXIT_DETECTOR_SEM_LISTA else 3
        codigo = "regua-inexistente" if saida == 1 else "dependencia-sem-resposta"
        raise ErroServicoLint(saida, codigo, exc.msg) from exc
    except OSError as exc:
        raise ErroServicoLint(3, "dependencia-sem-resposta", str(exc)) from exc


def _obter_lista_injetada(
    listas_reguas: Mapping[str, Mapping[str, Any]] | None,
    regua: str,
    slug: str,
) -> Mapping[str, Any] | None:
    if not listas_reguas:
        return None
    prefixo = regua.strip().split(":", 1)[0]
    for chave in (regua, f"{prefixo}:{slug}", slug):
        if chave in listas_reguas:
            return listas_reguas[chave]
    return None


def _resolver_reguas(
    reguas: Sequence[str],
    *,
    carregar_listas: bool,
    listas_reguas: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[_ReguaResolvida, ...]:
    resolvidas: list[_ReguaResolvida] = []
    for regua in reguas:
        slug = normalizar_chave_regua(regua)
        prefixo = regua.strip().split(":", 1)[0]
        classe = _classe_da_regua(slug)
        if classe is None:
            if carregar_listas:
                raise ErroServicoLint(
                    5,
                    "sem-detector",
                    f"régua '{regua}' não possui detector determinístico no serviço de lint",
                )
            classe = slug
        lista = _obter_lista_injetada(listas_reguas, regua, slug)
        motivo_ilegivel = ""
        if lista is None and carregar_listas:
            try:
                lista = _carregar_lista_regua(slug, classe, prefixo=prefixo)
            except ErroLeituraLista as exc:
                msg_exc = str(exc)
                if classe == "codigo" and "transporte do fichário indisponível" not in msg_exc:
                    motivo_ilegivel = msg_exc
                else:
                    raise ErroServicoLint(3, "dependencia-sem-resposta", msg_exc) from exc
            if lista is None and classe == "codigo" and not motivo_ilegivel:
                motivo_ilegivel = f"ficha '{regua}' sem texto legível no fichário"
        catraca = lista.get("catraca") if isinstance(lista, Mapping) else None
        resolvidas.append(
            _ReguaResolvida(
                chave_canonica=f"{prefixo}:{slug}",
                slug=slug,
                classe=classe,
                lista=lista,
                catraca=catraca if isinstance(catraca, Mapping) else None,
                motivo_ilegivel=motivo_ilegivel,
            )
        )
    return tuple(resolvidas)


def _fechar_constatacao(
    apontamentos: Sequence[ApontamentoLint],
    *,
    inconclusivo: bool,
    hoje: date,
    catracas_bloqueantes: Sequence[tuple[str, str]],
    bloqueante_fora_catraca: bool,
) -> tuple[str, str, MarcaCatraca | None]:
    if any(a.severidade == "bloqueante" for a in apontamentos):
        if not bloqueante_fora_catraca and catracas_bloqueantes:
            todas_vigentes = all(hoje <= date.fromisoformat(df) for _, df in catracas_bloqueantes)
            if todas_vigentes:
                itens_marca = tuple(dict.fromkeys(it for it, _ in catracas_bloqueantes))
                data_fim = min(df for _, df in catracas_bloqueantes)
                return "nao-sei", "inconclusivo", MarcaCatraca(itens=itens_marca, data_fim=data_fim)
        return "nao", "divergente", None
    if inconclusivo:
        return "nao-sei", "inconclusivo", None
    return "sim", "conforme", None


@dataclass(slots=True)
class _AcumuladorAlvo:
    chave_alvo: str
    destino: list[ApontamentoLint]
    vistos: set[tuple[str, str, str]]
    catracas_bloqueantes: list[tuple[str, str]]
    bloqueante_fora_catraca: bool = False


def _acumular_apontamentos(
    achados: Sequence[Apontamento],
    catraca: Mapping[str, Any] | None,
    acum: _AcumuladorAlvo,
) -> None:
    """Acumula apontamentos traduzidos e registra se algum bloqueante caiu fora da catraca."""
    catraca_valida = bool(catraca and catraca.get("valida"))
    itens_catraca = set(catraca.get("itens") or ()) if catraca_valida and catraca else set()
    data_fim = str(catraca.get("data_fim") or "") if catraca_valida and catraca else ""

    for ap in achados:
        trad = _traduzir_apontamento(ap, acum.chave_alvo)
        chave_dedup = (trad.item, trad.lugar, trad.exigencia)
        if chave_dedup not in acum.vistos:
            acum.vistos.add(chave_dedup)
            acum.destino.append(trad)
        if trad.severidade == "bloqueante":
            if catraca_valida and getattr(ap, "na_catraca", False) and trad.item in itens_catraca and data_fim:
                acum.catracas_bloqueantes.append((trad.item, data_fim))
            else:
                acum.bloqueante_fora_catraca = True


def _executar_regua_no_alvo(regua: _ReguaResolvida, alvo: AlvoLint, ctx: _ContextoRodada) -> _ResultadoDetector:
    if ctx.usa_detector_real:
        return _executar_detector_real(regua, alvo, ctx)
    achados, v_regua = ctx.rodar(regua.classe, regua.slug, alvo)
    return _ResultadoDetector(apontamentos=list(achados), versao_regua=str(v_regua or ""))


def _gravar_veredito_contexto(veredito: VereditoLint, ctx: _ContextoRodada) -> VereditoLint:
    chave_ctx = chave_contexto_veredito(veredito.chave)
    nao_julgados_str = tuple(
        nj.item if isinstance(nj, NaoJulgado) else str(nj) for nj in veredito.nao_julgados
    )
    registro = montar_registro_veredito(
        chave=veredito.chave,
        alvo=veredito.alvo,
        resultado=veredito.resultado,
        constatacao=veredito.constatacao,
        modo=veredito.modo,
        apontamentos=veredito.apontamentos,
        nao_julgados=nao_julgados_str,
        marca_catraca=veredito.marca_catraca,
        sessao=ctx.sessao,
        sujeito=ctx.sujeito,
        reutilizavel=veredito.reutilizavel,
        motivo_sem_reuso=veredito.motivo_sem_reuso,
    )
    try:
        ctx.gravador.gravar(
            chave_ctx,
            registro,
            sujeito=ctx.sujeito,
            expiracao_s=EXPIRACAO_CONTEXTO_S,
        )
        estado_ctx = CONTEXTO_GRAVADO
    except Exception as exc:  # noqa: BLE001 — contexto indisponível não muda veredito nem saída
        ctx.stderr.write(f"lint: contexto nao-gravado para {veredito.alvo}: {exc}\n")
        ctx.stderr.flush()
        estado_ctx = CONTEXTO_NAO_GRAVADO
    return VereditoLint(
        alvo=veredito.alvo,
        resultado=veredito.resultado,
        constatacao=veredito.constatacao,
        modo=veredito.modo,
        apontamentos=veredito.apontamentos,
        nao_julgados=veredito.nao_julgados,
        motor=veredito.motor,
        versao_servico=veredito.versao_servico,
        versao_regua=veredito.versao_regua,
        chave=veredito.chave,
        marca_catraca=veredito.marca_catraca,
        contexto=estado_ctx,
        reutilizavel=veredito.reutilizavel,
        motivo_sem_reuso=veredito.motivo_sem_reuso,
        gabaritos_executados=veredito.gabaritos_executados,
        avisos_antigos_fora=veredito.avisos_antigos_fora,
        aviso_recorte=veredito.aviso_recorte,
        formato_blocos=veredito.formato_blocos,
    )


def _resolver_diff_codigo(
    alvo: AlvoLint,
    raiz: Path,
    ctx: _ContextoRodada,
) -> tuple[_recorte_codigo.DiffCodigo | None, str, Any, str]:
    if alvo.caminho or not (alvo.sha and alvo.sha_main) or alvo.sha == alvo.sha_main:
        return None, "sem base para comparar: conferido o alvo inteiro", ctx.git, ""
    git = ctx.git if ctx.git is not None else _LeitorGitReal(raiz, fim=ctx.fim)
    try:
        base = git.base_comum(alvo.sha_main, alvo.sha) or alvo.sha_main
        if callable(getattr(git, "diff_u0", None)):
            texto_diff = git.diff_u0(base, alvo.sha)
            return _recorte_codigo.parsear_diff_u0(texto_diff, raiz), "", git, base
        raiz_res = raiz.resolve()
        arqs = tuple(
            raiz_res / rel
            for rel in git.arquivos_alterados(base, alvo.sha)
            if (raiz_res / rel).is_file()
        )
        return (
            _recorte_codigo.DiffCodigo(
                arquivos=arqs,
                arquivos_novos=frozenset(),
                linhas_por_arquivo={},
                trechos_por_arquivo={},
                tem_base=False,
            ),
            "leitor git sem faixas de linha: conferido o arquivo inteiro",
            git,
            base,
        )
    except FonteIndisponivel as exc:
        if isinstance(git, _LeitorGitReal) and git.git_dir is None and not (raiz / ".git").exists():
            return None, "sem base git para comparar: conferido o alvo inteiro", None, ""
        raise ErroServicoLint(3, "dependencia-sem-resposta", str(exc)) from exc


def _executar_detectores_lote_codigo(
    raiz_res: Path,
    arquivos_escopo: Sequence[Path],
    regua_comb: _codigo.Regua,
    slug_ref: str,
) -> tuple[list[Apontamento], list[dict[str, str]]]:
    nao_medidos: list[dict[str, str]] = []
    if not arquivos_escopo:
        return [], nao_medidos
    predicados_cod = {
        k: v
        for k, v in regua_comb.predicados.items()
        if k not in _contrato_interface.PREDICADOS_INTERFACE
    }
    regua_cod = _codigo.Regua(
        rev=regua_comb.rev,
        ruff=regua_comb.ruff,
        ruff_padrao=regua_comb.ruff_padrao,
        shellcheck=regua_comb.shellcheck,
        predicados=predicados_cod,
        leituras=regua_comb.leituras,
        itens_leitura=regua_comb.itens_leitura,
    )
    tem_mecanico = bool(
        regua_cod.ruff or regua_cod.ruff_padrao or regua_cod.shellcheck or regua_cod.predicados
    )
    if not tem_mecanico:
        return [], nao_medidos
    escopo = _codigo._por_lingua(arquivos_escopo)
    if not (escopo["python"] or escopo["shell"] or escopo["unit"]):
        return [], nao_medidos
    cruza = bool(escopo["python"] and (set(regua_cod.predicados) & _codigo.LEEM_O_REPOSITORIO))
    py_repo = _codigo._por_lingua(_codigo._listar(raiz_res, None))["python"] if cruza else list(escopo["python"])
    ctx_cod = _codigo.Contexto(raiz_res, escopo["python"], escopo["shell"], escopo["unit"], py_repo, {})
    avisos: list[str] = []
    try:
        achados = _codigo._ruff(raiz_res, escopo["python"], regua_cod, avisos, nao_medidos)
        achados += _codigo._shellcheck(raiz_res, escopo["shell"], regua_cod, avisos, nao_medidos)
        achados += _codigo._predicados(ctx_cod, regua_cod, avisos, nao_medidos)
    except ValueError as exc:
        raise _traduzir_erro_detector(exc, slug_ref) from exc
    return achados, nao_medidos


def _executar_detectores_interface(
    pedido: _contrato_interface.PedidoInterface,
) -> _contrato_interface.ResultadoInterface:
    if not pedido.predicados_ativos:
        return _contrato_interface.ResultadoInterface(apontamentos=(), nao_conferidos=())
    return _contrato_interface.verificar_contrato_interface(pedido)


def _adicionar_nao_conferido(
    destino: list[NaoJulgado],
    vistos: set[str],
    item: str,
    motivo: str,
) -> None:
    chave = item.strip()
    if chave and chave not in vistos:
        vistos.add(chave)
        destino.append(NaoJulgado(item=chave, motivo=motivo.strip() or "não conferido"))


def _julgar_lote_codigo(
    alvo: AlvoLint,
    ctx: _ContextoRodada,
) -> VereditoLint:
    raiz_res = (alvo.raiz or Path(".")).resolve()
    acum = _AcumuladorAlvo(chave_alvo=alvo.chave, destino=[], vistos=set(), catracas_bloqueantes=[])
    nao_conferidos: list[NaoJulgado] = []
    vistos_nc: set[str] = set()
    inconclusivo = False
    versoes_regua: list[str] = []
    reguas_chave: list[str] = []
    pares_validos: list[tuple[str, Mapping[str, Any]]] = []
    catraca_por_slug: dict[str, Mapping[str, Any] | None] = {}

    for regua in ctx.resolvidas:
        _anotar_catraca_invalida(regua, alvo.chave, acum, usa_detector_real=True)
        if regua.lista is None:
            inconclusivo = True
            _adicionar_nao_conferido(
                nao_conferidos,
                vistos_nc,
                regua.chave_canonica,
                regua.motivo_ilegivel or "ficha sem texto legível",
            )
            reguas_chave.append(regua.chave_canonica)
            continue
        rev = int(regua.lista.get("rev") or 1)
        versoes_regua.append(f"{regua.slug}@rev{rev}")
        reguas_chave.append(f"{regua.chave_canonica}@rev{rev}")
        pares_validos.append((regua.slug, regua.lista))
        catraca_por_slug[regua.slug] = regua.catraca

    diff, aviso_recorte, git_diff, sha_base = _resolver_diff_codigo(alvo, raiz_res, ctx)
    regua_comb, slug_por_item = _codigo.ler_reguas_combinadas(pares_validos)
    arquivos_escopo = (
        list(diff.arquivos)
        if diff is not None and (diff.tem_base or diff.arquivos)
        else _codigo._listar(raiz_res, alvo.caminho)
    )
    achados_mec, nao_medidos = _executar_detectores_lote_codigo(
        raiz_res,
        arquivos_escopo,
        regua_comb,
        ctx.resolvidas[0].slug,
    )
    ativos_iface = {
        k: v
        for k, v in regua_comb.predicados.items()
        if k in _contrato_interface.PREDICADOS_INTERFACE
    }
    res_iface = _executar_detectores_interface(
        _contrato_interface.PedidoInterface(
            raiz=raiz_res,
            predicados_ativos=ativos_iface,
            diff=diff,
            git=git_diff,
            sha_base=sha_base,
            caminho_alvo=alvo.caminho,
        )
    )
    for nm in nao_medidos:
        _adicionar_nao_conferido(
            nao_conferidos,
            vistos_nc,
            str(nm.get("id") or ""),
            str(nm.get("motivo") or "detector não mediu o critério"),
        )
        if str(nm.get("severidade") or "").strip().lower() == "bloqueante":
            inconclusivo = True
    for item_nc, motivo_nc in res_iface.nao_conferidos:
        _adicionar_nao_conferido(nao_conferidos, vistos_nc, item_nc, motivo_nc)

    recorte = _recorte_codigo.classificar_e_recortar_apontamentos(
        achados_mec, slug_por_item, raiz_res, diff
    )
    apontamentos_leia, nc_leitura = _recorte_codigo.avaliar_sinais_leitura(
        regua_comb.itens_leitura, raiz_res, diff, arquivos_escopo
    )
    bloq_leitura_ids = {
        str(it.get("id") or "").strip()
        for it in regua_comb.itens_leitura
        if str(it.get("severidade") or "").strip().lower() == "bloqueante"
    }
    for cid_nc, motivo_nc in nc_leitura:
        _adicionar_nao_conferido(nao_conferidos, vistos_nc, cid_nc, motivo_nc)
        if cid_nc in bloq_leitura_ids:
            inconclusivo = True

    for ap in (*recorte.apontamentos, *res_iface.apontamentos, *apontamentos_leia):
        slug_ap = slug_por_item.get((ap.id or "").strip(), "")
        _acumular_apontamentos([ap], catraca_por_slug.get(slug_ap), acum)

    resultado, constatacao, marca = _fechar_constatacao(
        acum.destino,
        inconclusivo=inconclusivo,
        hoje=ctx.relogio(),
        catracas_bloqueantes=acum.catracas_bloqueantes,
        bloqueante_fora_catraca=acum.bloqueante_fora_catraca,
    )
    chave_julgamento = montar_chave_julgamento(
        (alvo.chave, alvo.versao),
        (SERVICO_CHAVE, ctx.sha_servico),
        reguas_chave,
        ctx.ambiente,
    )
    veredito = VereditoLint(
        alvo=alvo.chave,
        resultado=resultado,
        constatacao=constatacao,
        modo="enquadrou",
        apontamentos=tuple(acum.destino),
        nao_julgados=tuple(nao_conferidos),
        motor=SERVICO_CHAVE,
        versao_servico=ctx.sha_servico,
        versao_regua="+".join(versoes_regua),
        chave=chave_julgamento,
        marca_catraca=marca,
        gabaritos_executados=tuple(r.chave_canonica for r in ctx.resolvidas),
        avisos_antigos_fora=recorte.avisos_antigos_fora,
        aviso_recorte=aviso_recorte,
        formato_blocos=True,
    )
    return _gravar_veredito_contexto(veredito, ctx)


def _julgar_alvo(
    alvo: AlvoLint,
    ctx: _ContextoRodada,
    vereditos_anteriores: Sequence[VereditoLint],
) -> VereditoLint:
    if ctx.usa_detector_real and ctx.resolvidas and all(r.classe == "codigo" for r in ctx.resolvidas):
        return _julgar_lote_codigo(alvo, ctx)
    acum = _AcumuladorAlvo(chave_alvo=alvo.chave, destino=[], vistos=set(), catracas_bloqueantes=[])
    versoes_regua: list[str] = []
    reguas_chave: list[str] = []
    nao_julgados_alvo: list[str] = list(ctx.nao_julgados)
    inconclusivo_fora_catraca = ctx.tem_bloqueante_leitura
    marcas_esteira: list[MarcaCatraca] = []
    reutilizavel_alvo: bool | None = None
    motivo_sem_reuso_alvo = ""

    for regua in ctx.resolvidas:
        if time.monotonic() >= ctx.fim:
            raise ErroServicoLint(
                5,
                "tempo-esgotado",
                f"prazo esgotado ao aplicar a régua '{regua.slug}' sobre '{alvo.chave}'",
                vereditos_parciais=vereditos_anteriores,
            )
        _anotar_catraca_invalida(regua, alvo.chave, acum, usa_detector_real=ctx.usa_detector_real)
        res = _executar_regua_no_alvo(regua, alvo, ctx)
        if res.versao_regua:
            versoes_regua.append(f"{regua.slug}@{res.versao_regua}")
            reguas_chave.append(f"{regua.chave_canonica}@{res.versao_regua}")
        else:
            reguas_chave.append(regua.chave_canonica)
        for nj in res.nao_julgados:
            if nj not in nao_julgados_alvo:
                nao_julgados_alvo.append(nj)
        if res.marca_catraca is not None:
            marcas_esteira.append(res.marca_catraca)
        elif res.inconclusivo:
            inconclusivo_fora_catraca = True
        if res.reutilizavel is False:
            reutilizavel_alvo = False
            if not motivo_sem_reuso_alvo:
                motivo_sem_reuso_alvo = res.motivo_sem_reuso
        _acumular_apontamentos(res.apontamentos, regua.catraca, acum)

    inconclusivo = bool(marcas_esteira) or inconclusivo_fora_catraca
    resultado, constatacao, marca = _fechar_constatacao(
        acum.destino,
        inconclusivo=inconclusivo,
        hoje=ctx.relogio(),
        catracas_bloqueantes=acum.catracas_bloqueantes,
        bloqueante_fora_catraca=acum.bloqueante_fora_catraca,
    )
    if resultado == "nao-sei" and marca is None and marcas_esteira and not inconclusivo_fora_catraca:
        itens_m = tuple(dict.fromkeys(it for m in marcas_esteira for it in m.itens))
        marca = MarcaCatraca(itens=itens_m, data_fim=min(m.data_fim for m in marcas_esteira))
    chave_julgamento = montar_chave_julgamento(
        (alvo.chave, alvo.versao),
        (SERVICO_CHAVE, ctx.sha_servico),
        reguas_chave,
        ctx.ambiente,
    )
    veredito = VereditoLint(
        alvo=alvo.chave,
        resultado=resultado,
        constatacao=constatacao,
        modo="enquadrou",
        apontamentos=tuple(acum.destino),
        nao_julgados=tuple(nao_julgados_alvo),
        motor=SERVICO_CHAVE,
        versao_servico=ctx.sha_servico,
        versao_regua="+".join(versoes_regua),
        chave=chave_julgamento,
        marca_catraca=marca,
        reutilizavel=reutilizavel_alvo,
        motivo_sem_reuso=motivo_sem_reuso_alvo,
    )
    return _gravar_veredito_contexto(veredito, ctx)


def _anotar_catraca_invalida(
    regua: _ReguaResolvida,
    chave_alvo: str,
    acum: _AcumuladorAlvo,
    *,
    usa_detector_real: bool,
) -> None:
    if usa_detector_real and regua.classe == "esteira":
        return
    if not (regua.catraca and regua.catraca.get("presente") and not regua.catraca.get("valida")):
        return
    aviso_catraca = ApontamentoLint(
        item="catraca",
        alvo=chave_alvo,
        lugar=regua.chave_canonica,
        exigencia="seção 'Cláusula da catraca' não se leu (sem item válido da tabela ou sem data AAAA-MM-DD)",
        severidade="aviso",
        cura="informe na seção Cláusula da catraca itens entre crases presentes na tabela e a data de fim AAAA-MM-DD",
    )
    chave_av = (aviso_catraca.item, aviso_catraca.lugar, aviso_catraca.exigencia)
    if chave_av not in acum.vistos:
        acum.vistos.add(chave_av)
        acum.destino.append(aviso_catraca)


def _resolver_relogio(hoje: date | None, relogio: Callable[[], date] | None) -> Callable[[], date]:
    if hoje is not None:
        return functools.partial(date, hoje.year, hoje.month, hoje.day)
    return relogio if relogio is not None else date.today


def _coletar_itens_leitura(resolvidas: Sequence[_ReguaResolvida]) -> tuple[tuple[str, ...], bool]:
    nao_julgados_acum: list[str] = []
    tem_bloqueante = False
    for r in resolvidas:
        if r.classe in ("prosa", "codigo"):
            continue
        itens_leitura, tem_bloq = _analisar_leitura_da_lista(r.lista)
        for item in itens_leitura:
            if item not in nao_julgados_acum:
                nao_julgados_acum.append(item)
        if tem_bloq:
            tem_bloqueante = True
    return tuple(nao_julgados_acum), tem_bloqueante


def julgar(  # noqa: PLR0913 -- parâmetros opcionais de injeção com padrão preservam contrato
    reguas: Sequence[str],
    alvos: Sequence[AlvoLint],
    *,
    prazo_s: float = 60.0,
    executor_detector: Any = None,
    ambiente: str = "casa/harness",
    gravador_contexto: Any = None,
    relogio: Callable[[], date] | None = None,
    sujeito: str | None = None,
    sessao: str | None = None,
    listas_reguas: Mapping[str, Mapping[str, Any]] | None = None,
    stderr: TextIO | None = None,
    fichario: Any = None,
    rastreador: Any = None,
    git: Any = None,
    hoje: date | None = None,
) -> list[VereditoLint]:
    """Julga `alvos` contra a união das `reguas` (forma gabarito) e devolve um veredito por alvo.

    Sem cache: nunca lê o contexto efêmero, apenas grava cada veredito assim que ele fecha.
    Itens bloqueantes fecham `divergente` (`nao`), salvo quando todos caem numa cláusula da
    catraca vigente (antes da data de fim), caso em que fecham `inconclusivo` (`nao-sei`) com
    a marca da catraca. Itens de `aviso` entram nos apontamentos sem alterar `conforme` (`sim`).
    """
    if prazo_s <= 0:
        raise ErroServicoLint(5, "tempo-esgotado", "prazo esgotado antes de iniciar o serviço de lint")
    if not reguas:
        raise ErroServicoLint(1, "regua-inexistente", "nenhuma régua informada ao serviço de lint")

    usa_real = executor_detector is None
    resolvidas = _resolver_reguas(
        reguas,
        carregar_listas=usa_real,
        listas_reguas=listas_reguas,
    )
    if usa_real and all(r.classe in CLASSES_SEM_DETECTOR for r in resolvidas):
        raise ErroServicoLint(
            5,
            "sem-detector",
            "nenhum item de "
            + ", ".join(r.slug for r in resolvidas)
            + " tem detector mecânico no serviço de lint; a régua se julga por leitura",
        )

    nao_julgados_acum, tem_bloqueante_leitura = _coletar_itens_leitura(resolvidas)
    relogio_efetivo = _resolver_relogio(hoje, relogio)

    ctx = _ContextoRodada(
        resolvidas=resolvidas,
        fim=time.monotonic() + prazo_s,
        rodar=executor_detector,
        usa_detector_real=usa_real,
        nao_julgados=tuple(nao_julgados_acum),
        tem_bloqueante_leitura=tem_bloqueante_leitura,
        sha_servico=versao_servico(),
        ambiente=ambiente,
        gravador=gravador_contexto if gravador_contexto is not None else GravadorValkey(),
        relogio=relogio_efetivo,
        sujeito=sujeito if sujeito is not None else sujeito_atual(),
        sessao=sessao if sessao is not None else sessao_atual(),
        stderr=stderr if stderr is not None else sys.stderr,
        fichario=fichario,
        rastreador=rastreador,
        git=git,
    )

    vereditos: list[VereditoLint] = []
    for alvo in alvos:
        if time.monotonic() >= ctx.fim:
            raise ErroServicoLint(
                5,
                "tempo-esgotado",
                f"prazo esgotado ao julgar o alvo '{alvo.chave}' no serviço de lint",
                vereditos_parciais=vereditos,
            )
        vereditos.append(_julgar_alvo(alvo, ctx, vereditos))
    return vereditos
