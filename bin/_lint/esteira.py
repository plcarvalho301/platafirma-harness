"""esteira — núcleo determinístico dos gabaritos da esteira (admissão, release e cobertura).

Lê a cláusula da catraca diretamente do corpo do gabarito servido, despacha cada critério
com detector `predicado <NOME>` para o registro do gabarito e fecha o resultado sem ler
relógio do processo nem rede diretamente (todas as fontes entram por injeção no contexto).
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any, Protocol

from .resultado import Apontamento

_RE_PREDICADO = re.compile(r"\bpredicado\s+([A-Z][A-Z0-9_]+)\b")
_RE_SECAO_CATRACA = re.compile(
    r"^##\s+Cl[aá]usula\s+da\s+catraca\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_RE_PROXIMA_SECAO = re.compile(r"^##\s+", re.MULTILINE)
_RE_ITEM_ID = re.compile(r"\b([A-Z]{2,}\d+)\b")
_RE_DATA_ISO = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_RE_ESCOPO = re.compile(r"^\s*-\s*\*\*Escopo:\*\*\s*(.+)$", re.IGNORECASE)
_RE_MARCA = re.compile(r"^\s*-\s*\*\*Marca\s+no\s+veredito[^:]*:\*\*\s*(.+)$", re.IGNORECASE)

# Predicados cujo resultado depende de estado externo mutável (não da árvore git).
_PREDICADOS_NAO_REUTILIZAVEIS: Mapping[str, str] = {
    "CARD_FORA_DE_EXECUCAO": "estado-do-card-mutavel",
}


class ErroCatraca(Exception):
    """Cláusula da catraca presente no gabarito, mas sem itens de escopo ou sem data ISO."""


class FonteIndisponivel(Exception):
    """Leitor injetado (fichário, rastreador ou git) não conseguiu responder."""


@dataclass(frozen=True, slots=True)
class Indeterminado:
    """Sinal de que o predicado não pôde concluir (fonte indisponível ou alteração ambígua)."""

    motivo: str = ""


@dataclass(frozen=True, slots=True)
class AchadoEsteira:
    """Achado devolvido por um predicado da esteira."""

    arquivo: str
    linha: int
    detalhe: str
    na_catraca: bool = False
    severidade: str | None = None
    reutilizavel: bool = True
    motivo_sem_reuso: str = ""


@dataclass(frozen=True, slots=True)
class Catraca:
    """Cláusula da catraca extraída do corpo do gabarito."""

    itens: frozenset[str]
    data_fim: date | None

    @property
    def ativa(self) -> bool:
        return bool(self.itens and self.data_fim is not None)


@dataclass(frozen=True, slots=True)
class ResultadoEsteira:
    """Resultado fechado pelo núcleo da esteira para um alvo e um gabarito."""

    apontamentos: tuple[Apontamento, ...]
    nao_julgados: tuple[str, ...]
    inconclusivo: bool
    marca_catraca: bool
    data_fim: str
    itens_catraca: tuple[str, ...] = ()
    reutilizavel: bool | None = None
    motivo_sem_reuso: str = ""


def _saida_da_ficha(ficha: Mapping[str, Any]) -> Mapping[str, Any]:
    ligs = ficha.get("ligacoes") if isinstance(ficha.get("ligacoes"), Mapping) else {}
    saida = ligs.get("saida") if isinstance(ligs.get("saida"), Mapping) else {}
    return saida


def teste_da_familia(
    ficha: Mapping[str, Any],
    ler: Callable[[str], Mapping[str, Any] | None],
    repositorio: str,
) -> bool:
    """Diz se a ficha de teste trata de construção versionada em `repositorio:<familia>`.

    `repositorio` aceita a família nua (`platafirma-harness`) ou a chave
    (`repositorio:platafirma-harness`); `ler` resolve a ficha da construção.
    """
    alvo = repositorio if repositorio.startswith("repositorio:") else f"repositorio:{repositorio}"
    for chave in _saida_da_ficha(ficha).get("trata-de") or ():
        construcao = ler(str(chave).strip())
        if construcao is None:
            continue
        if alvo in (_saida_da_ficha(construcao).get("versiona-se-em") or ()):
            return True
    return False


class LeitorFicharioEsteira(Protocol):
    """Interface estreita de leitura do fichário consumida pelos predicados da esteira."""

    def ficha(self, chave: str) -> Mapping[str, Any] | None: ...

    def fichas_de_teste(self, repositorio: str | None = None) -> Sequence[Mapping[str, Any]]: ...

    def vereditos(self, familia: str, sha: str) -> Sequence[Mapping[str, Any]]: ...

    def decisoes_do_dono(self, familia: str, sha: str) -> Sequence[Mapping[str, Any]]: ...


class LeitorRastreadorEsteira(Protocol):
    """Interface estreita de leitura do rastreador consumida pelos predicados da esteira."""

    def estado(self, card: str) -> str | None: ...

    def texto_do_card(self, card: str) -> str | None: ...


class LeitorGitEsteira(Protocol):
    """Interface estreita de leitura git consumida pelos predicados da esteira."""

    def e_ancestral(self, sha: str, ref: str) -> bool: ...

    def base_comum(self, base: str, alvo: str) -> str | None: ...

    def arquivos_alterados(self, base: str, alvo: str) -> Sequence[str]: ...

    def mensagens(self, base: str, alvo: str) -> Sequence[tuple[str, str]]: ...

    def conteudo(self, ref: str, caminho: str) -> str | None: ...


@dataclass(frozen=True, slots=True)
class ContextoGuarda:
    """Contexto imutável da guarda entregue aos predicados da esteira."""

    familia: str
    hoje: date
    card: str = ""
    sha: str = ""
    sha_main: str = ""
    sha_anterior: str = ""
    raiz: Path | None = None
    alvo: str = ""
    fichario: LeitorFicharioEsteira | None = None
    rastreador: LeitorRastreadorEsteira | None = None
    git: LeitorGitEsteira | None = None
    corpo_gabarito: str = ""


RetornoPredicado = Iterable[AchadoEsteira | Indeterminado] | Indeterminado
PredicadoEsteira = Callable[[ContextoGuarda, Mapping[str, Any]], RetornoPredicado]


@dataclass(slots=True)
class _AcumuladorJulgamento:
    apontamentos: list[Apontamento]
    nao_julgados: list[str]
    itens_catraca: list[str]
    inconclusivo_catraca: bool = False
    inconclusivo_fora_catraca: bool = False
    tem_bloqueante: bool = False
    reutilizavel: bool | None = None
    motivo_sem_reuso: str = ""

    def marcar_nao_julgado(self, ident: str, *, eh_bloqueante: bool) -> None:
        if ident and ident not in self.nao_julgados:
            self.nao_julgados.append(ident)
        if eh_bloqueante:
            self.inconclusivo_fora_catraca = True


def _extrair_secao_catraca(corpo: str) -> str | None:
    match = _RE_SECAO_CATRACA.search(corpo)
    if not match:
        return None
    resto = corpo[match.end() :]
    proxima = _RE_PROXIMA_SECAO.search(resto)
    return resto[: proxima.start()] if proxima else resto


def _extrair_ids_escopo(texto_escopo: str) -> frozenset[str]:
    """Lê os IDs cobertos pela catraca na primeira frase de Escopo (evitando frases de exclusão)."""
    primeira_frase = re.split(r"\.(?:\s|$)", texto_escopo, maxsplit=1)[0]
    ids = _RE_ITEM_ID.findall(primeira_frase)
    return frozenset(ids)


def _extrair_data_marca(texto_marca: str) -> date | None:
    match = _RE_DATA_ISO.search(texto_marca)
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(1))
    except ValueError as exc:
        raise ErroCatraca(f"data ISO inválida na cláusula da catraca: {match.group(1)}") from exc


def ler_catraca(corpo: str) -> Catraca:
    """Extrai os itens cobertos e a data de fim da seção `Cláusula da catraca` do gabarito."""
    secao = _extrair_secao_catraca(corpo)
    if secao is None:
        return Catraca(itens=frozenset(), data_fim=None)

    itens: frozenset[str] = frozenset()
    data_fim: date | None = None

    for linha in secao.splitlines():
        m_escopo = _RE_ESCOPO.match(linha)
        if m_escopo:
            itens = _extrair_ids_escopo(m_escopo.group(1))
            continue
        m_marca = _RE_MARCA.match(linha)
        if m_marca:
            data_fim = _extrair_data_marca(m_marca.group(1))

    if not itens:
        raise ErroCatraca("seção Cláusula da catraca sem IDs de item na linha Escopo")
    if data_fim is None:
        raise ErroCatraca("seção Cláusula da catraca sem data ISO (AAAA-MM-DD) na linha Marca no veredito")
    return Catraca(itens=itens, data_fim=data_fim)


def _apontamento_do_achado(
    achado: AchadoEsteira,
    item: Mapping[str, Any],
    nome_predicado: str,
    *,
    severidade_forcada: str | None = None,
) -> Apontamento:
    item_id = str(item.get("id") or nome_predicado).strip()
    o_que_fere = str(item.get("o_que_fere") or "").strip()
    cura = str(item.get("cura") or "corrigir conforme o gabarito").strip()
    severidade = severidade_forcada or achado.severidade or str(item.get("severidade") or "aviso").strip().lower()
    desc = f"{item_id} {o_que_fere} [{nome_predicado}: {achado.detalhe}]".strip()
    return Apontamento(
        arquivo=achado.arquivo,
        linha=achado.linha,
        o_que_fere=desc,
        cura=cura,
        severidade=severidade,
        id=item_id,
    )


def _apontamento_indeterminado(
    item: Mapping[str, Any],
    nome_predicado: str,
    motivo: str,
) -> Apontamento:
    item_id = str(item.get("id") or nome_predicado).strip()
    o_que_fere = str(item.get("o_que_fere") or "").strip()
    cura = str(item.get("cura") or "restabeleça a medição da guarda ou corrija o alvo").strip()
    detalhe = motivo.strip() or "fonte ou contexto indisponível"
    desc = f"{item_id} {o_que_fere} [{nome_predicado}: indeterminado — {detalhe}]".strip()
    return Apontamento(
        arquivo=item_id or nome_predicado,
        linha=1,
        o_que_fere=desc,
        cura=cura,
        severidade="inconclusivo",
        id=item_id or nome_predicado,
    )


def _registrar_indeterminado(
    item: Mapping[str, Any],
    acum: _AcumuladorJulgamento,
    *,
    item_id: str,
    nome_pred: str,
    motivo: str,
    eh_bloqueante: bool,
) -> None:
    acum.marcar_nao_julgado(item_id or nome_pred, eh_bloqueante=eh_bloqueante)
    acum.apontamentos.append(_apontamento_indeterminado(item, nome_pred, motivo))


def _resolver_predicado_item(
    item: Mapping[str, Any],
    predicados: Mapping[str, PredicadoEsteira],
) -> tuple[str, PredicadoEsteira | None, str]:
    detector = str(item.get("detector") or "").strip()
    match = _RE_PREDICADO.search(detector)
    if not match:
        return detector or "item", None, "detector sem predicado reconhecido"
    nome_pred = match.group(1)
    fn = predicados.get(nome_pred)
    if fn is None:
        return nome_pred, None, "predicado não registrado no serviço de lint"
    return nome_pred, fn, ""


def _julgar_item(
    item: Mapping[str, Any],
    ctx: ContextoGuarda,
    predicados: Mapping[str, PredicadoEsteira],
    catraca: Catraca,
    acum: _AcumuladorJulgamento,
) -> None:
    item_id = str(item.get("id") or "").strip()
    eh_bloqueante = str(item.get("severidade") or "aviso").strip().lower() == "bloqueante"
    nome_pred, fn, erro_res = _resolver_predicado_item(item, predicados)
    if fn is None:
        _registrar_indeterminado(
            item, acum, item_id=item_id, nome_pred=nome_pred, motivo=erro_res, eh_bloqueante=eh_bloqueante
        )
        return

    motivo_pred = _PREDICADOS_NAO_REUTILIZAVEIS.get(nome_pred)
    if motivo_pred:
        acum.reutilizavel = False
        if not acum.motivo_sem_reuso:
            acum.motivo_sem_reuso = motivo_pred

    try:
        retorno = fn(ctx, item)
        elementos = [retorno] if isinstance(retorno, Indeterminado) else list(retorno)
    except (FonteIndisponivel, Exception) as exc:  # noqa: BLE001 — borda determinística: falha nunca vira conforme
        _registrar_indeterminado(
            item,
            acum,
            item_id=item_id,
            nome_pred=nome_pred,
            motivo=f"{type(exc).__name__}: {exc}",
            eh_bloqueante=eh_bloqueante,
        )
        return

    for elem in elementos:
        if isinstance(elem, Indeterminado):
            _registrar_indeterminado(
                item, acum, item_id=item_id, nome_pred=nome_pred, motivo=elem.motivo, eh_bloqueante=eh_bloqueante
            )
        elif elem.na_catraca and item_id in catraca.itens:
            acum.inconclusivo_catraca = True
            if item_id not in acum.itens_catraca:
                acum.itens_catraca.append(item_id)
            acum.apontamentos.append(_apontamento_do_achado(elem, item, nome_pred, severidade_forcada="aviso"))
        else:
            ap = _apontamento_do_achado(elem, item, nome_pred)
            acum.apontamentos.append(ap)
            if ap.severidade == "bloqueante":
                acum.tem_bloqueante = True
                if not elem.reutilizavel:
                    acum.reutilizavel = False
                    if not acum.motivo_sem_reuso:
                        acum.motivo_sem_reuso = elem.motivo_sem_reuso or "veredito-nao-reutilizavel"


def julgar_esteira(
    lista: Mapping[str, Any],
    ctx: ContextoGuarda,
    predicados: Mapping[str, PredicadoEsteira],
) -> ResultadoEsteira:
    """Aplica os predicados de um gabarito da esteira sobre `ctx` e fecha o resultado com catraca."""
    corpo = str(lista.get("corpo") or "")
    catraca = ler_catraca(corpo)
    ctx_efetivo = ctx if ctx.corpo_gabarito else replace(ctx, corpo_gabarito=corpo)
    acum = _AcumuladorJulgamento(apontamentos=[], nao_julgados=[], itens_catraca=[])

    for item in lista.get("itens", []):
        _julgar_item(item, ctx_efetivo, predicados, catraca, acum)

    inconclusivo = acum.inconclusivo_catraca or acum.inconclusivo_fora_catraca
    catraca_vigente = (
        acum.inconclusivo_catraca
        and not acum.tem_bloqueante
        and not acum.inconclusivo_fora_catraca
        and catraca.data_fim is not None
        and ctx_efetivo.hoje <= catraca.data_fim
    )
    data_fim_str = catraca.data_fim.isoformat() if catraca_vigente and catraca.data_fim else ""
    itens_cat = tuple(acum.itens_catraca) if catraca_vigente else ()

    return ResultadoEsteira(
        apontamentos=tuple(acum.apontamentos),
        nao_julgados=tuple(acum.nao_julgados),
        inconclusivo=inconclusivo,
        marca_catraca=catraca_vigente,
        data_fim=data_fim_str,
        itens_catraca=itens_cat,
        reutilizavel=acum.reutilizavel,
        motivo_sem_reuso=acum.motivo_sem_reuso,
    )
