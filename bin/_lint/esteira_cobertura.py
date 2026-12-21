"""esteira_cobertura — predicados do gabarito da cobertura (CB1 a CB4, card #4503).

Implementa os quatro detectores mecânicos nomeados em `gabarito:cobertura`:
- CB1: COMPONENTE_SEM_TESTE
- CB2: VERBO_SEM_TESTE
- CB3: SERVICO_SEM_TESTE_PROMOCAO
- CB4: STACK_SEM_COBERTURA_TESTE
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .esteira import (
    AchadoEsteira,
    ContextoGuarda,
    Indeterminado,
    LeitorFicharioEsteira,
    PredicadoEsteira,
    RetornoPredicado,
)
from .esteira_release import _esta_retirada as _ficha_retirada
from .esteira_release import _sobres_da_ficha_teste as _sobres_da_ficha
from .esteira_release import _tipos_da_ficha_teste as _tipos_da_ficha
from .esteira_release import tipos_validos_do_dicionario

_LIGACOES_SUBSTRATO = ("le", "grava", "escreve", "opera", "acessa-substrato", "toca-substrato")
_MIN_PARTES_RELEASE = 2


def _rotulo_tipos(validos: frozenset[str]) -> str:
    return " ou ".join(sorted(validos))


def _avaliar_cobertura_construcao(
    fichas_teste: Sequence[Mapping[str, Any]],
    construcao: str,
    validos: frozenset[str],
) -> tuple[bool, bool]:
    """Devolve `(tem_vigente, ja_teve_retirada)` para `construcao` nos tipos vigentes."""
    tem_vigente = False
    ja_teve_retirada = False
    for ficha in fichas_teste:
        if construcao not in _sobres_da_ficha(ficha):
            continue
        if not _tipos_da_ficha(ficha, validos):
            continue
        if _ficha_retirada(ficha):
            ja_teve_retirada = True
        else:
            tem_vigente = True
    return tem_vigente, ja_teve_retirada


def _caminhos_do_componente(ficha: Mapping[str, Any]) -> list[str]:
    dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else {}
    bruto = dados.get("caminho") or ficha.get("caminho") or []
    if isinstance(bruto, str):
        return [Path(bruto.strip()).as_posix().rstrip("/")] if bruto.strip() else []
    if isinstance(bruto, (list, tuple)):
        return [Path(str(x).strip()).as_posix().rstrip("/") for x in bruto if str(x).strip()]
    return []


def _arquivo_toca_caminho(arquivo: str, caminhos: Sequence[str]) -> bool:
    arq = Path(arquivo).as_posix()
    for cam in caminhos:
        if arq == cam or arq.startswith(f"{cam}/"):
            return True
    return False


def _componentes_do_contexto(
    ctx: ContextoGuarda,
    fichario: LeitorFicharioEsteira,
) -> list[Mapping[str, Any]]:
    """Coleta fichas de `componente` em escopo (por alvo direto, classe ou repositório)."""
    chaves_vistas: set[str] = set()
    fichas: list[Mapping[str, Any]] = []

    def _adicionar(f: Mapping[str, Any] | None) -> None:
        if not isinstance(f, Mapping):
            return
        ch = str(f.get("chave") or "").strip()
        if ch and ch not in chaves_vistas:
            chaves_vistas.add(ch)
            fichas.append(f)

    if ctx.alvo.startswith("componente:"):
        _adicionar(fichario.ficha(ctx.alvo))

    leitor_classe = getattr(fichario, "fichas_da_classe", None)
    if callable(leitor_classe):
        for f in leitor_classe("componente", ctx.familia):
            _adicionar(f)

    ficha_repo = fichario.ficha(f"repositorio:{ctx.familia}")
    if isinstance(ficha_repo, Mapping):
        cheg = (ficha_repo.get("ligacoes") or {}).get("chegada") or {}
        for ch in cheg.get("versiona-se-em") or []:
            if str(ch).startswith("componente:"):
                _adicionar(fichario.ficha(str(ch)))

    return fichas


def _componentes_alterados(
    ctx: ContextoGuarda,
    fichario: LeitorFicharioEsteira,
) -> tuple[list[Mapping[str, Any]], list[AchadoEsteira]]:
    """Filtra componentes tocados pelo diff e devolve avisos para componentes sem `caminho`."""
    componentes = _componentes_do_contexto(ctx, fichario)
    if ctx.git is None or not ctx.sha_main or not ctx.sha:
        return [c for c in componentes if str(c.get("chave") or "") == ctx.alvo] if ctx.alvo.startswith("componente:") else componentes, []

    alterados = [Path(p).as_posix() for p in ctx.git.arquivos_alterados(ctx.sha_main, ctx.sha)]
    com_caminho: list[tuple[Mapping[str, Any], list[str]]] = []
    avisos: list[AchadoEsteira] = []

    for comp in componentes:
        chave = str(comp.get("chave") or "componente:?").strip()
        caminhos = _caminhos_do_componente(comp)
        if not caminhos:
            avisos.append(
                AchadoEsteira(
                    chave,
                    1,
                    f"componente '{chave}' sem campo 'caminho' na ficha (fora da seleção por diff)",
                    severidade="aviso",
                )
            )
            continue
        com_caminho.append((comp, caminhos))

    tocados_chaves: set[str] = set()
    for arq in alterados:
        melhor_tam = -1
        donos_arq: list[str] = []
        for comp, caminhos in com_caminho:
            chave = str(comp.get("chave") or "").strip()
            tam = max((len(c) for c in caminhos if _arquivo_toca_caminho(arq, (c,))), default=-1)
            if tam < 0:
                continue
            if tam > melhor_tam:
                melhor_tam = tam
                donos_arq = [chave]
            elif tam == melhor_tam and chave not in donos_arq:
                donos_arq.append(chave)
        tocados_chaves.update(donos_arq)

    tocados = [comp for comp, _ in com_caminho if str(comp.get("chave") or "").strip() in tocados_chaves]
    return tocados, avisos


def _stack_do_contexto(ctx: ContextoGuarda) -> str:
    alvo = ctx.alvo.strip()
    if alvo.startswith("release:"):
        partes = alvo.split(":")
        return f"stack:{partes[1]}" if len(partes) >= _MIN_PARTES_RELEASE and partes[1] else ""
    if alvo.startswith("stack:"):
        return alvo
    return ""


def _implementa_verbo(ficha: Mapping[str, Any] | None) -> bool:
    cheg = ((ficha or {}).get("ligacoes") or {}).get("chegada") or {}
    return any(str(a).startswith("verbo:") for a in cheg.get("implementado-por") or [])


def _eh_componente_de_verbo(comp: Mapping[str, Any], fichario: LeitorFicharioEsteira) -> bool:
    """True quando o componente, ou um serviço que ele compõe, implementa um verbo."""
    if str(comp.get("chave") or "").strip().startswith("componente:verbo-") or _implementa_verbo(comp):
        return True
    saida = (comp.get("ligacoes") or {}).get("saida") or {}
    return any(_implementa_verbo(fichario.ficha(str(srv))) for srv in saida.get("compoe") or [])


def _toca_substrato_direto(comp: Mapping[str, Any]) -> bool:
    saida = (comp.get("ligacoes") or {}).get("saida") or {}
    for lig in _LIGACOES_SUBSTRATO:
        if saida.get(lig):
            return True
    dados = comp.get("dados") if isinstance(comp.get("dados"), Mapping) else {}
    return bool(dados.get("substratos") or dados.get("toca-substrato"))


def _achado_cobertura(
    construcao: str,
    mensagem_falta: str,
    *,
    tem_vigente: bool,
    ja_teve_retirada: bool,
) -> AchadoEsteira | None:
    if tem_vigente:
        return None
    if ja_teve_retirada:
        return AchadoEsteira(
            construcao,
            1,
            f"{mensagem_falta} (ficha anterior retirada; fora da catraca)",
            na_catraca=False,
        )
    return AchadoEsteira(construcao, 1, mensagem_falta, na_catraca=True)


# ------------------------------------------------------------------ CB1 a CB4


def componente_sem_teste(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """CB1: componente alterado na sincronização sem ficha de teste vigente."""
    if ctx.fichario is None:
        return Indeterminado("fichário indisponível")
    if ctx.alvo.startswith(("stack:", "release:", "servico:")):
        return []

    validos = tipos_validos_do_dicionario(ctx.fichario)
    fichas_teste = ctx.fichario.fichas_de_teste(ctx.familia)
    tocados, avisos = _componentes_alterados(ctx, ctx.fichario)

    achados: list[AchadoEsteira] = list(avisos)
    for comp in tocados:
        chave = str(comp.get("chave") or "").strip()
        if not chave:
            continue
        tem_vigente, ja_teve = _avaliar_cobertura_construcao(fichas_teste, chave, validos)
        achado = _achado_cobertura(
            chave,
            f"componente '{chave}' sem ficha de teste ({_rotulo_tipos(validos)})",
            tem_vigente=tem_vigente,
            ja_teve_retirada=ja_teve,
        )
        if achado is not None:
            achados.append(achado)
    return achados


def verbo_sem_teste(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """CB2: componente de verbo que toca substrato direto sem ficha de teste vigente."""
    if ctx.fichario is None:
        return Indeterminado("fichário indisponível")
    if ctx.alvo.startswith(("stack:", "release:", "servico:")):
        return []

    validos = tipos_validos_do_dicionario(ctx.fichario)
    fichas_teste = ctx.fichario.fichas_de_teste(ctx.familia)
    tocados, _ = _componentes_alterados(ctx, ctx.fichario)

    achados: list[AchadoEsteira] = []
    for comp in tocados:
        chave = str(comp.get("chave") or "").strip()
        if not chave or not _toca_substrato_direto(comp) or not _eh_componente_de_verbo(comp, ctx.fichario):
            continue
        tem_vigente, ja_teve = _avaliar_cobertura_construcao(fichas_teste, chave, validos)
        achado = _achado_cobertura(
            chave,
            f"componente de verbo '{chave}' sem ficha de teste ({_rotulo_tipos(validos)})",
            tem_vigente=tem_vigente,
            ja_teve_retirada=ja_teve,
        )
        if achado is not None:
            achados.append(achado)
    return achados


def _servicos_da_stack(fichario: LeitorFicharioEsteira, stack_chave: str) -> list[str]:
    servicos: list[str] = []
    leitor_classe = getattr(fichario, "fichas_da_classe", None)
    if callable(leitor_classe):
        for ficha_srv in leitor_classe("servico", ""):
            if not isinstance(ficha_srv, Mapping):
                continue
            chave_srv = str(ficha_srv.get("chave") or "").strip()
            ligs_s = ficha_srv.get("ligacoes") if isinstance(ficha_srv.get("ligacoes"), Mapping) else {}
            saida_s = ligs_s.get("saida") if isinstance(ligs_s.get("saida"), Mapping) else ligs_s
            alvos_st = saida_s.get("faz-parte-de") or []
            if isinstance(alvos_st, str):
                alvos_st = [alvos_st]
            if chave_srv and stack_chave in alvos_st and chave_srv not in servicos:
                servicos.append(chave_srv)

    ficha_stack = fichario.ficha(stack_chave)
    if not isinstance(ficha_stack, Mapping):
        return servicos
    ligs = ficha_stack.get("ligacoes") if isinstance(ficha_stack.get("ligacoes"), Mapping) else {}
    cheg = ligs.get("chegada") if isinstance(ligs.get("chegada"), Mapping) else {}
    saida = ligs.get("saida") if isinstance(ligs.get("saida"), Mapping) else {}
    candidatos = list(cheg.get("faz-parte-de") or []) + list(saida.get("contem") or []) + list(ficha_stack.get("servicos") or [])
    for ch in candidatos:
        chave = str(ch).strip()
        if not chave or chave in servicos or chave.startswith("componente:"):
            continue
        if chave.startswith("servico:"):
            servicos.append(chave)
            continue
        f_item = fichario.ficha(chave)
        if isinstance(f_item, Mapping) and str(f_item.get("classe") or "") == "servico":
            servicos.append(chave)
    return servicos


def servico_sem_teste_promocao(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """CB3: serviço da stack em promoção sem ficha de teste vigente."""
    if ctx.fichario is None:
        return Indeterminado("fichário indisponível")

    if ctx.alvo.startswith("servico:"):
        servicos = [ctx.alvo]
    else:
        stack_chave = _stack_do_contexto(ctx)
        if not stack_chave:
            return []
        servicos = _servicos_da_stack(ctx.fichario, stack_chave)

    validos = tipos_validos_do_dicionario(ctx.fichario)
    fichas_teste = ctx.fichario.fichas_de_teste(ctx.familia)

    achados: list[AchadoEsteira] = []
    for srv in servicos:
        tem_vigente, ja_teve = _avaliar_cobertura_construcao(fichas_teste, srv, validos)
        achado = _achado_cobertura(
            srv,
            f"serviço '{srv}' sem ficha de teste ({_rotulo_tipos(validos)})",
            tem_vigente=tem_vigente,
            ja_teve_retirada=ja_teve,
        )
        if achado is not None:
            achados.append(achado)
    return achados


def stack_sem_cobertura_teste(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """CB4: stack em promoção sem ficha de teste vigente."""
    if ctx.fichario is None:
        return Indeterminado("fichário indisponível")

    stack_chave = _stack_do_contexto(ctx)
    if not stack_chave:
        return []

    validos = tipos_validos_do_dicionario(ctx.fichario)
    fichas_teste = ctx.fichario.fichas_de_teste(ctx.familia)
    tem_vigente, ja_teve = _avaliar_cobertura_construcao(fichas_teste, stack_chave, validos)
    achado = _achado_cobertura(
        stack_chave,
        f"stack '{stack_chave}' sem ficha de teste ({_rotulo_tipos(validos)})",
        tem_vigente=tem_vigente,
        ja_teve_retirada=ja_teve,
    )
    return [achado] if achado is not None else []


PREDICADOS_COBERTURA: dict[str, PredicadoEsteira] = {
    "COMPONENTE_SEM_TESTE": componente_sem_teste,
    "VERBO_SEM_TESTE": verbo_sem_teste,
    "SERVICO_SEM_TESTE_PROMOCAO": servico_sem_teste_promocao,
    "STACK_SEM_COBERTURA_TESTE": stack_sem_cobertura_teste,
}
