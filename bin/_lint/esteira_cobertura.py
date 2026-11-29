"""esteira_cobertura — predicados do gabarito da cobertura (CB1 a CB4, card #4503).

Implementa os quatro detectores mecânicos nomeados em `gabarito:cobertura`:
- CB1: COMPONENTE_SEM_TESTE_COMPORTAMENTO
- CB2: VERBO_SEM_TESTE_FRONTEIRA
- CB3: SERVICO_SEM_TESTE_PROMOCAO
- CB4: STACK_SEM_COBERTURA_COMPOSICAO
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
from .esteira_release import _norm
from .esteira_release import _sobres_da_ficha_teste as _sobres_da_ficha

_TIPOS_CANONICOS = frozenset({"comportamento", "composicao", "fronteira", "regra"})
_LIGACOES_SUBSTRATO = ("le", "grava", "escreve", "opera", "acessa-substrato", "toca-substrato")
_MIN_PARTES_RELEASE = 2


def _tipos_validos_do_dicionario(fichario: LeitorFicharioEsteira) -> frozenset[str]:
    ficha_dic = fichario.ficha("dicionario:tipo-de-teste")
    if not isinstance(ficha_dic, Mapping):
        return _TIPOS_CANONICOS
    dados = ficha_dic.get("dados") if isinstance(ficha_dic.get("dados"), Mapping) else {}
    valores = dados.get("valores") or dados.get("verbetes") or ficha_dic.get("valores") or []
    if isinstance(valores, (list, tuple, set)):
        lidos = frozenset(_norm(str(v)) for v in valores if str(v).strip())
        if lidos:
            return lidos
    return _TIPOS_CANONICOS


def _tipos_da_ficha(ficha: Mapping[str, Any], validos: frozenset[str]) -> set[str]:
    dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else {}
    bruto = dados.get("tipo-de-teste") or ficha.get("tipo-de-teste") or ficha.get("tipo") or []
    itens = [bruto] if isinstance(bruto, str) else (list(bruto) if isinstance(bruto, (list, tuple, set)) else [])
    return {_norm(str(x)) for x in itens if _norm(str(x)) in validos}


def _eh_fronteira_consumidor(ficha: Mapping[str, Any]) -> bool:
    dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else {}
    lado = _norm(str(dados.get("lado") or ficha.get("lado") or ""))
    return lado == "consumidor"


def _avaliar_cobertura_construcao(
    fichas_teste: Sequence[Mapping[str, Any]],
    construcao: str,
    tipos_aceitos: frozenset[str],
    validos: frozenset[str],
    *,
    excluir_consumidor: bool = False,
) -> tuple[bool, bool]:
    """Devolve `(tem_vigente, ja_teve_retirada)` para `construcao` nos `tipos_aceitos`."""
    tem_vigente = False
    ja_teve_retirada = False
    for ficha in fichas_teste:
        if construcao not in _sobres_da_ficha(ficha):
            continue
        tipos = _tipos_da_ficha(ficha, validos)
        if not (tipos & tipos_aceitos):
            continue
        if excluir_consumidor and tipos == {"fronteira"} and _eh_fronteira_consumidor(ficha):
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
    tocados: list[Mapping[str, Any]] = []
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
        if any(_arquivo_toca_caminho(arq, caminhos) for arq in alterados):
            tocados.append(comp)

    return tocados, avisos


def _stack_do_contexto(ctx: ContextoGuarda) -> str:
    alvo = ctx.alvo.strip()
    if alvo.startswith("release:"):
        partes = alvo.split(":")
        return f"stack:{partes[1]}" if len(partes) >= _MIN_PARTES_RELEASE and partes[1] else ""
    if alvo.startswith("stack:"):
        return alvo
    return ""


def _eh_componente_de_verbo(comp: Mapping[str, Any]) -> bool:
    chave = str(comp.get("chave") or "").strip()
    if chave.startswith("componente:verbo-"):
        return True
    cheg = (comp.get("ligacoes") or {}).get("chegada") or {}
    apoios = cheg.get("apoia-se-em") or []
    return any(str(a).startswith(("verbo:", "interface-de-verbo:")) for a in apoios)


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


def componente_sem_teste_comportamento(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """CB1: componente alterado na sincronização sem ficha de teste do tipo `comportamento`."""
    if ctx.fichario is None:
        return Indeterminado("fichário indisponível")
    if ctx.alvo.startswith(("stack:", "release:", "servico:")):
        return []

    validos = _tipos_validos_do_dicionario(ctx.fichario)
    fichas_teste = ctx.fichario.fichas_de_teste(ctx.familia)
    tocados, avisos = _componentes_alterados(ctx, ctx.fichario)

    achados: list[AchadoEsteira] = list(avisos)
    for comp in tocados:
        chave = str(comp.get("chave") or "").strip()
        if not chave:
            continue
        tem_vigente, ja_teve = _avaliar_cobertura_construcao(
            fichas_teste, chave, frozenset({"comportamento"}), validos
        )
        achado = _achado_cobertura(
            chave,
            f"componente '{chave}' sem ficha de teste do tipo comportamento",
            tem_vigente=tem_vigente,
            ja_teve_retirada=ja_teve,
        )
        if achado is not None:
            achados.append(achado)
    return achados


def verbo_sem_teste_fronteira(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """CB2: componente de verbo que toca substrato direto sem ficha de teste do tipo `fronteira`."""
    if ctx.fichario is None:
        return Indeterminado("fichário indisponível")
    if ctx.alvo.startswith(("stack:", "release:", "servico:")):
        return []

    validos = _tipos_validos_do_dicionario(ctx.fichario)
    fichas_teste = ctx.fichario.fichas_de_teste(ctx.familia)
    tocados, _ = _componentes_alterados(ctx, ctx.fichario)

    achados: list[AchadoEsteira] = []
    for comp in tocados:
        chave = str(comp.get("chave") or "").strip()
        if not chave or not _eh_componente_de_verbo(comp) or not _toca_substrato_direto(comp):
            continue
        tem_vigente, ja_teve = _avaliar_cobertura_construcao(
            fichas_teste, chave, frozenset({"fronteira"}), validos
        )
        achado = _achado_cobertura(
            chave,
            f"componente de verbo '{chave}' sem ficha de teste do tipo fronteira",
            tem_vigente=tem_vigente,
            ja_teve_retirada=ja_teve,
        )
        if achado is not None:
            achados.append(achado)
    return achados


def _servicos_da_stack(fichario: LeitorFicharioEsteira, stack_chave: str) -> list[str]:
    ficha_stack = fichario.ficha(stack_chave)
    if not isinstance(ficha_stack, Mapping):
        return []
    ligs = ficha_stack.get("ligacoes") if isinstance(ficha_stack.get("ligacoes"), Mapping) else {}
    cheg = ligs.get("chegada") if isinstance(ligs.get("chegada"), Mapping) else {}
    saida = ligs.get("saida") if isinstance(ligs.get("saida"), Mapping) else {}
    candidatos = list(cheg.get("faz-parte-de") or []) + list(saida.get("contem") or []) + list(ficha_stack.get("servicos") or [])
    servicos: list[str] = []
    for ch in candidatos:
        chave = str(ch).strip()
        if not chave or chave in servicos:
            continue
        if chave.startswith("servico:"):
            servicos.append(chave)
            continue
        f_item = fichario.ficha(chave)
        if isinstance(f_item, Mapping) and str(f_item.get("classe") or "") == "servico":
            servicos.append(chave)
    return servicos


def servico_sem_teste_promocao(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """CB3: serviço da stack em promoção sem ficha de `composicao` nem `fronteira` fornecedora."""
    if ctx.fichario is None:
        return Indeterminado("fichário indisponível")

    if ctx.alvo.startswith("servico:"):
        servicos = [ctx.alvo]
    else:
        stack_chave = _stack_do_contexto(ctx)
        if not stack_chave:
            return []
        servicos = _servicos_da_stack(ctx.fichario, stack_chave)

    validos = _tipos_validos_do_dicionario(ctx.fichario)
    fichas_teste = ctx.fichario.fichas_de_teste(ctx.familia)

    achados: list[AchadoEsteira] = []
    for srv in servicos:
        tem_vigente, ja_teve = _avaliar_cobertura_construcao(
            fichas_teste,
            srv,
            frozenset({"composicao", "fronteira"}),
            validos,
            excluir_consumidor=True,
        )
        achado = _achado_cobertura(
            srv,
            f"serviço '{srv}' sem ficha de teste de composicao nem fronteira fornecedora",
            tem_vigente=tem_vigente,
            ja_teve_retirada=ja_teve,
        )
        if achado is not None:
            achados.append(achado)
    return achados


def stack_sem_cobertura_composicao(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """CB4: stack em promoção sem ficha de teste do tipo `composicao`."""
    if ctx.fichario is None:
        return Indeterminado("fichário indisponível")

    stack_chave = _stack_do_contexto(ctx)
    if not stack_chave:
        return []

    validos = _tipos_validos_do_dicionario(ctx.fichario)
    fichas_teste = ctx.fichario.fichas_de_teste(ctx.familia)
    tem_vigente, ja_teve = _avaliar_cobertura_construcao(
        fichas_teste, stack_chave, frozenset({"composicao"}), validos
    )
    achado = _achado_cobertura(
        stack_chave,
        f"stack '{stack_chave}' sem ficha de teste do tipo composicao",
        tem_vigente=tem_vigente,
        ja_teve_retirada=ja_teve,
    )
    return [achado] if achado is not None else []


PREDICADOS_COBERTURA: dict[str, PredicadoEsteira] = {
    "COMPONENTE_SEM_TESTE_COMPORTAMENTO": componente_sem_teste_comportamento,
    "VERBO_SEM_TESTE_FRONTEIRA": verbo_sem_teste_fronteira,
    "SERVICO_SEM_TESTE_PROMOCAO": servico_sem_teste_promocao,
    "STACK_SEM_COBERTURA_COMPOSICAO": stack_sem_cobertura_composicao,
}
