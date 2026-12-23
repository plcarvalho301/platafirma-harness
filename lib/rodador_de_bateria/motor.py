"""Orquestrador do rodador de bateria: paralelismo, orçamento de 540 s e placar."""
from __future__ import annotations

import concurrent.futures
import time
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Any

from . import (
    FOLGA_DISPARO_S,
    LEITORES_VALIDOS,
    MAX_PARALELO,
    ORCAMENTO_PADRAO_S,
    PARALELO_PADRAO,
    REPETICOES_PADRAO,
    CasoBateria,
    DefinicaoBateria,
    ErroDependencia,
    ErroEntrada,
    RegistroExecucao,
)
from .armazenamento import (
    abrir_ou_retomar_rodada,
    carregar_execucoes,
    localizar_rodada_para_placar,
    salvar_execucao,
    salvar_meta,
)
from .casos import carregar_bateria
from .comparador import fechar_placar
from .despacho import aguardar_execucao, despachar_caso, medir_abertura_direta
from .fontes import ler_documento_casa, ler_fonte

_INSTRUCAO_LEITOR_CHAVE = "instrucao:ler-em-volume-e-devolver-recortes"
# Espaçamento entre submissões paralelas para evitar colisão de segundo na unidade transiente da porta.
_ESPACAMENTO_DISPARO_S = 1.2


def selecionar_casos(
    definicao: DefinicaoBateria,
    filtro_ids: Sequence[str] | None = None,
) -> tuple[CasoBateria, ...]:
    """Filtra a lista de casos pelos identificadores pedidos; falha com saída 2 se desconhecer algum."""
    if not filtro_ids:
        return definicao.casos
    por_id = {c.id: c for c in definicao.casos}
    faltantes = [cid for cid in filtro_ids if cid not in por_id]
    if faltantes:
        raise ErroEntrada(
            "caso-desconhecido",
            f"caso(s) fora da bateria '{definicao.slug}': {', '.join(faltantes)}",
        )
    escolhidos: list[CasoBateria] = []
    vistos: set[str] = set()
    for cid in filtro_ids:
        if cid not in vistos:
            vistos.add(cid)
            escolhidos.append(por_id[cid])
    return tuple(escolhidos)


def _carregar_fontes_dos_casos(
    casos: Sequence[CasoBateria],
    cache_fontes: dict[str, str],
) -> None:
    for caso in casos:
        for fonte in caso.fontes:
            ler_fonte(fonte, cache_fontes)


def _correr_fila(
    trabalhos: Sequence[Callable[[], RegistroExecucao]],
    *,
    paralelo: int,
    prazo_abs: float,
    ao_concluir: Callable[[RegistroExecucao], None],
) -> ErroDependencia | None:
    """Mantém até `paralelo` trabalhos em voo: a vaga que abre recebe logo o próximo.

    Para de abrir trabalho no fim do orçamento ou na primeira falha de dependência, recolhe
    o que já estava em voo e devolve essa falha.
    """
    erro_dep: ErroDependencia | None = None
    proximo = 0
    em_voo: set[concurrent.futures.Future[RegistroExecucao]] = set()
    with concurrent.futures.ThreadPoolExecutor(max_workers=paralelo) as pool:
        while True:
            while (
                erro_dep is None
                and proximo < len(trabalhos)
                and len(em_voo) < paralelo
                and prazo_abs - time.monotonic() > FOLGA_DISPARO_S
            ):
                if proximo > 0:
                    time.sleep(_ESPACAMENTO_DISPARO_S)
                em_voo.add(pool.submit(trabalhos[proximo]))
                proximo += 1
            if not em_voo:
                return erro_dep
            prontos, em_voo = concurrent.futures.wait(
                em_voo, return_when=concurrent.futures.FIRST_COMPLETED
            )
            for fut in prontos:
                try:
                    registro = fut.result()
                except ErroDependencia as exc:
                    erro_dep = erro_dep or exc
                else:
                    ao_concluir(registro)


def executar_rodada(
    *,
    fonte: str = "",
    caso_json: str | None = None,
    leitor: str,
    rodada_id: str | None = None,
    nova: bool = False,
    casos_filtro: Sequence[str] | None = None,
    repeticoes: int = REPETICOES_PADRAO,
    paralelo: int = PARALELO_PADRAO,
    orcamento_s: int = ORCAMENTO_PADRAO_S,
    base_dir: Path | None = None,
    despachante: Callable[..., RegistroExecucao] = despachar_caso,
    recolhedor: Callable[..., RegistroExecucao] = aguardar_execucao,
    medidor_abertura: Callable[[float], dict[str, Any]] = medir_abertura_direta,
) -> dict[str, Any]:
    """Executa o que falta numa rodada da bateria dentro do orçamento e devolve o placar."""
    if leitor not in LEITORES_VALIDOS:
        raise ErroEntrada("leitor-invalido", f"leitor {leitor!r} fora de {list(LEITORES_VALIDOS)}")
    if repeticoes < 1:
        raise ErroEntrada("repeticoes-invalido", f"--repeticoes deve ser >= 1 ({repeticoes})")
    if paralelo < 1 or paralelo > MAX_PARALELO:
        raise ErroEntrada(
            "paralelo-invalido",
            f"--paralelo deve estar entre 1 e {MAX_PARALELO} ({paralelo})",
        )
    if orcamento_s < 10:
        raise ErroEntrada("orcamento-invalido", f"--orcamento-s deve ser >= 10 ({orcamento_s})")

    definicao = carregar_bateria(fonte, caso_json=caso_json)
    casos_alvo = selecionar_casos(definicao, casos_filtro)
    casos_ids = {c.id for c in casos_alvo}

    prazo_abs = time.monotonic() + float(orcamento_s)
    rid, dir_rodada, meta = abrir_ou_retomar_rodada(
        definicao.slug,
        fonte=definicao.origem,
        leitor=leitor,
        repeticoes=repeticoes,
        rodada_id=rodada_id,
        nova=nova,
        base_dir=base_dir,
    )
    registros = carregar_execucoes(dir_rodada)
    cache_fontes: dict[str, str] = {}

    if leitor == "direta" and meta.get("abertura_direta") is None:
        meta["abertura_direta"] = medidor_abertura(prazo_abs)
        salvar_meta(dir_rodada, meta)

    # O que ficou em voo na chamada anterior vai primeiro na fila.
    trabalhos: list[Callable[[], RegistroExecucao]] = [
        partial(
            recolhedor,
            caso_id=reg.caso_id,
            repeticao=reg.repeticao,
            leitor=leitor,
            execucao_id=reg.execucao_id,
            prazo_abs=prazo_abs,
        )
        for (caso_id, _), reg in registros.items()
        if caso_id in casos_ids and reg.estado == "em_andamento" and reg.execucao_id
    ]

    pendentes: list[tuple[CasoBateria, int]] = []
    for caso in casos_alvo:
        for rep in range(1, repeticoes + 1):
            reg_ex = registros.get((caso.id, rep))
            if reg_ex is None:
                pendentes.append((caso, rep))

    instrucao_leitor: str | None = None
    if pendentes and leitor == "direta":
        instrucao_leitor = ler_documento_casa(_INSTRUCAO_LEITOR_CHAVE)
        _carregar_fontes_dos_casos([c for c, _ in pendentes], cache_fontes)

    trabalhos.extend(
        partial(
            despachante,
            caso,
            repeticao=rep,
            leitor=leitor,
            prazo_abs=prazo_abs,
            cache_fontes=cache_fontes,
            instrucao_leitor=instrucao_leitor,
        )
        for caso, rep in pendentes
    )

    def _guardar(registro: RegistroExecucao) -> None:
        salvar_execucao(dir_rodada, registro)
        registros[(registro.caso_id, registro.repeticao)] = registro

    erro_dep = _correr_fila(
        trabalhos, paralelo=paralelo, prazo_abs=prazo_abs, ao_concluir=_guardar
    )
    if erro_dep is not None:
        raise erro_dep

    # Fecha a marca `aberta` apenas quando todos os casos da bateria inteira concluíram.
    total_bateria = len(definicao.casos) * repeticoes
    concl_bateria = sum(
        1
        for c in definicao.casos
        for r in range(1, repeticoes + 1)
        if (reg := registros.get((c.id, r))) is not None and reg.estado != "em_andamento"
    )
    meta["aberta"] = concl_bateria < total_bateria
    salvar_meta(dir_rodada, meta)

    casos_com_registro = [
        c
        for c in casos_alvo
        if any(
            (reg := registros.get((c.id, r))) is not None and reg.estado != "em_andamento"
            for r in range(1, repeticoes + 1)
        )
    ]
    _carregar_fontes_dos_casos(casos_com_registro, cache_fontes)

    pediu_caso_unico = bool(casos_filtro and len(casos_alvo) == 1)
    return fechar_placar(
        definicao,
        casos_alvo=casos_alvo,
        registros=registros,
        textos_fontes=cache_fontes,
        repeticoes=repeticoes,
        leitor=leitor,
        rodada_id=rid,
        abertura_direta=meta.get("abertura_direta"),
        incluir_entregas=pediu_caso_unico,
    )


def consultar_placar(
    *,
    fonte: str = "",
    caso_json: str | None = None,
    leitor: str = "",
    rodada_id: str | None = None,
    caso_unico: str | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Recalcula e devolve o placar de uma rodada já gravada, sem disparar delegações."""
    definicao = carregar_bateria(fonte, caso_json=caso_json)
    rid, dir_rodada, meta = localizar_rodada_para_placar(
        definicao.slug,
        leitor=leitor,
        rodada_id=rodada_id,
        base_dir=base_dir,
    )
    leitor_real = str(meta.get("leitor") or leitor)
    repeticoes = int(meta.get("repeticoes") or REPETICOES_PADRAO)
    casos_alvo = selecionar_casos(definicao, [caso_unico] if caso_unico else None)
    registros = carregar_execucoes(dir_rodada)
    cache_fontes: dict[str, str] = {}
    casos_com_registro = [
        c
        for c in casos_alvo
        if any(
            (reg := registros.get((c.id, r))) is not None and reg.estado != "em_andamento"
            for r in range(1, repeticoes + 1)
        )
    ]
    _carregar_fontes_dos_casos(casos_com_registro, cache_fontes)
    return fechar_placar(
        definicao,
        casos_alvo=casos_alvo,
        registros=registros,
        textos_fontes=cache_fontes,
        repeticoes=repeticoes,
        leitor=leitor_real,
        rodada_id=rid,
        abertura_direta=meta.get("abertura_direta"),
        incluir_entregas=bool(caso_unico),
    )


def formatar_placar_texto(placar: dict[str, Any]) -> str:
    """Formata o placar em saída curta para terminal/conversa; entregas só saem para caso único."""
    linhas = [
        f"bateria: {placar['bateria']} · rodada: {placar['rodada_id']} · leitor: {placar['leitor']}",
        (
            f"progresso: {placar['rodadas_concluidas']}/{placar['rodadas_total']} concluídas"
            f" · em andamento: {placar['rodadas_em_andamento']}"
            f" · faltam: {placar['rodadas_faltantes']}"
        ),
        "criterios:",
    ]
    for nome, c in placar["criterios"].items():
        taxa = f"{c['taxa']:.3f}" if c["taxa"] is not None else "-"
        linhas.append(
            f"  {nome}: {c['acertos']}/{c['medidos']} (taxa {taxa}) -> "
            f"{c['resultado']} ({c['constatacao']}) · {c['causa']}"
        )
    linhas.append("por tipo:")
    for tipo, st in placar["por_tipo"].items():
        if st["total"] > 0:
            linhas.append(f"  {tipo}: {st['acertos']}/{st['medidos']} (total {st['total']})")
    emb = placar["embolados"]
    if emb["total"] > 0:
        linhas.append(f"embolados: {emb['acertos']}/{emb['medidos']} (total {emb['total']})")
    g = placar["gasto"]
    custo = f"US$ {g['custo_usd']:.6f}" if g["custo_usd"] is not None else "n/d"
    linhas.append(
        f"gasto: entrada={g['tokens_entrada']} · saida={g['tokens_saida']} · "
        f"entrega≈{g['tokens_entrega_estimados']} tok ({g['bytes_entrega']} B) · "
        f"custo={custo} · dur_media={g['dur_ms_media']} ms"
    )
    linhas.append(
        f"fonte lida: {g['tokens_fonte_estimados']} tok estimados ({g['bytes_fonte']} B), "
        "somada uma vez por execução"
    )
    if g.get("custo_usd_liquido") is not None:
        linhas.append(
            f"gasto liquido (sem abertura): entrada={g['tokens_entrada_liquido']} · "
            f"saida={g['tokens_saida_liquido']} · custo=US$ {g['custo_usd_liquido']:.6f}"
        )
    erros = placar.get("erros") or []
    if erros:
        linhas.append(f"erros ({len(erros)}):")
        for e in erros:
            mot = "; ".join(e["motivos"])
            linhas.append(
                f"  {e['caso_id']} r{e['repeticao']} · {e['execucao_id'] or '(sem id)'} · {mot}"
            )
    else:
        linhas.append("erros: nenhum")
    if placar.get("entregas"):
        linhas.append("entregas:")
        for item in placar["entregas"]:
            linhas.append(
                f"--- {item['caso_id']} r{item['repeticao']} · {item['execucao_id']} · "
                f"{item['modelo_execucao']} ({item['nivel_raciocinio']}) · "
                f"passou={item['veredito']['passou']} ---"
            )
            linhas.append(item["entrega"])
    return "\n".join(linhas)
