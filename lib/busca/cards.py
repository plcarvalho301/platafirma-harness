"""Leitura e listagem de cards e comentários da busca, direto no serviço do rastreador.

O serviço responde pelo card aberto e pelo fechado. Os cards fechados antes da troca de
29/12/2026 só existem como história no banco de eventos, e por isso a falta de um card aqui nunca é
prova de que ele não existiu: a recusa diz isso, e a listagem não se declara universo fechado.

As respostas saem na mesma forma do leitor único, para a borda de `bin/busca` tratar as duas igual.
"""
from __future__ import annotations

import json
import shlex
from collections.abc import Mapping, Sequence
from typing import Any

from cliente_io.fatiar import ORCAMENTO_MAX, le_memoria
from cliente_io.recusa import Recusa
from rastreador.cliente import ClienteRastreador, ErroAPI

from .secao import dobrar_texto

REGRA_LER = "interface-de-verbo:busca#leitura-pela-chave"
REGRA_LISTAR = "interface-de-verbo:busca#listagem-de-chaves"
CLASSE_COMENTARIO = "comentario"
CLASSE_INCIDENTE = "incidente"
CLASSE_TAREFA = "tarefa"
_ALIASES_CLASSE: Mapping[str, str] = {"task": CLASSE_TAREFA}
_NIVEIS = ("epico", "solucao", "feature", "story", "ideia")
CLASSES_DO_RASTREADOR = frozenset(
    {"card", CLASSE_INCIDENTE, CLASSE_COMENTARIO, CLASSE_TAREFA, *_ALIASES_CLASSE, *_NIVEIS}
)


def _normalizar_classe(classe: str) -> str:
    """Resolve aliases de entrada (como `task`) para a classe canônica (`tarefa`)."""
    return _ALIASES_CLASSE.get(classe, classe)
CURA_FORA_DO_RASTREADOR = (
    "O rastreador em uso não tem o card {card}. Isso não prova que ele nunca existiu: a história dos cards "
    "fechados antes da troca de 29/12/2026 está no banco de eventos. Leia-a com acervo consultar eventos "
    "\"SELECT ts, origem, payload FROM negocio.evento WHERE sobre = 'card:<ano>.<número>' ORDER BY ts\"."
)

_PAGINA_MAXIMA = 200
_FILTROS_DE_PROP = ("cadeira", "executor", "carteira", "fluxo", "produto", "capacidade", "selo")
_ORDEM_DAS_SAIDAS = (5, 3, 4, 2, 1)
_STATUS_SEM_CARD = frozenset({404, 410})


def chave_do_rastreador(chave: str, classe: str | None = None) -> tuple[str, str] | None:
    """`(classe, referência)` quando a chave é de card ou comentário; `None` quando é de outra morada."""
    texto = chave.strip()
    if classe:
        cls, ref = classe, texto
    elif ":" in texto and "/" not in texto.split(":", 1)[0]:
        cls, ref = texto.split(":", 1)
    else:
        return None
    cls, ref = cls.strip().lower(), ref.strip().lstrip("#").strip()
    return (_normalizar_classe(cls), ref) if cls in CLASSES_DO_RASTREADOR and ref else None


def _ref_da_api(ref: str) -> str:
    """A referência do card sem o prefixo de classe, como a rota a recebe."""
    limpa = ref.strip()
    return (limpa.split(":", 1)[1] if ":" in limpa else limpa).lstrip("#")


def _recusa_do_servico(exc: ErroAPI, *, chave: str, ref: str, regra: str) -> Recusa:
    """Traduz a recusa do rastreador para o vocabulário da busca."""
    if exc.saida == 3:
        return Recusa(
            3, "dependencia-indisponivel", onde="rastreador", recebido=chave, regra=regra,
            cura=f"o rastreador não respondeu ({exc})", proximo="ops listar instancia",
        )
    if exc.saida == 4:
        return Recusa(4, "acesso-negado", onde="rastreador", recebido=chave, regra=regra, cura=str(exc), proximo="")
    if exc.codigo == "card-inexistente":
        return Recusa(
            1, "card-fora-do-rastreador", onde="rastreador", recebido=chave, regra=REGRA_LER,
            cura=CURA_FORA_DO_RASTREADOR.format(card=ref), proximo="busca listar card", fatos={"card": ref},
        )
    if exc.status in _STATUS_SEM_CARD:
        return Recusa(
            1, "chave-inexistente", onde="rastreador", recebido=chave, regra=regra, cura=str(exc),
            proximo="busca listar card", fatos={"chave": chave},
        )
    if exc.fatos.get("campo") == "cursor":
        return Recusa(
            2, "continuacao-ilegivel", onde="--cursor", recebido=str(exc.fatos.get("valor") or ""), regra=regra,
            cura="use o cursor da página anterior ou reinicie a listagem sem --cursor", proximo="busca listar card",
        )
    if exc.fatos.get("campo") == "ref":
        return Recusa(
            2, "chave-mal-formada", onde="chave", recebido=chave, regra=regra,
            cura=f"{exc}; use a chave do card, como card:2026.5401 ou card:5401", proximo="busca listar card",
        )
    if exc.saida == 5:
        return Recusa(
            5, "falha-interna", onde="rastreador", recebido=chave, regra=regra, cura=str(exc),
            proximo="ops listar instancia",
        )
    aceitos = exc.fatos.get("aceitos")
    lista = f"; aceitos: {', '.join(map(str, aceitos))}" if isinstance(aceitos, (list, tuple)) else ""
    return Recusa(
        2, "flag-invalida", onde=f"--{exc.fatos.get('campo') or 'filtro'}",
        recebido=str(exc.fatos.get("valor") or chave), regra=regra, cura=f"{exc}{lista}",
        proximo="busca listar --help",
    )


# ==================================================================== ler


def _buscar_objeto(cliente: ClienteRastreador, classe: str, ref: str) -> Mapping[str, Any]:
    if classe == CLASSE_COMENTARIO:
        # `comentario:<card>/<numero>` segue aceito; o número já é único no serviço.
        dados = cliente.obter_comentario(ref.rsplit("/", 1)[-1]).dados
    else:
        dados = cliente.obter_item(ref).dados
    if not isinstance(dados, Mapping):
        raise ErroAPI(saida=3, codigo="rastreador-indisponivel", detail=f"resposta sem dados para {classe}:{ref}")
    return dados


def _aviso_de_nivel(classe: str, objeto: Mapping[str, Any]) -> list[str]:
    """Avisa quando a classe pedida não é o nível do card que a chave abriu."""
    cls_canon = _normalizar_classe(classe)
    nivel = str(objeto.get("nivel") or "")
    if (cls_canon not in _NIVEIS and cls_canon != CLASSE_TAREFA) or not nivel or nivel == cls_canon:
        return []
    return [f"a chave pediu {cls_canon}, e o card é de nível {nivel}"]


def _linhas_do_termo(texto: str, termo: str) -> tuple[str, int]:
    alvo = dobrar_texto(termo)
    achadas = [f"L{n}: {ln}" for n, ln in enumerate(texto.splitlines(), 1) if alvo in dobrar_texto(ln)]
    return "".join(f"{ln}\n" for ln in achadas), len(achadas)


def _parte(fatia: Mapping[str, Any]) -> str:
    sufixo = " (parcial)" if fatia.get("parcial") else ""
    if fatia.get("linhas"):
        ini, fim = fatia["linhas"]
        return f"linhas {ini}-{fim} de {fatia['linhas_total']}{sufixo}"
    ini, fim = fatia["bytes"]
    return f"bytes {ini}-{fim} de {fatia['bytes_total']}{sufixo}"


def _faixa(seletor: Any) -> str | None:
    if seletor.cauda_linhas is not None:
        return f"-{seletor.cauda_linhas}"
    if seletor.linhas is None:
        return None
    ini, fim = seletor.linhas
    return f"{ini}-{'' if fim is None else fim}"


def _proximo(fatia: Mapping[str, Any]) -> str | None:
    if not fatia.get("parcial"):
        return None
    linhas, fim_bytes = fatia.get("linhas"), fatia["bytes"][1]
    # Uma linha maior que a página não fecha: a continuação sai do byte em que o corte caiu.
    if not linhas or not str(fatia["conteudo"]).endswith("\n"):
        return f"--offset {fim_bytes}"
    return f"--linhas {linhas[1] + 1}-"


def _montar_leitura(chave: str, classe: str, objeto: Mapping[str, Any], seletor: Any) -> dict[str, Any]:
    versao = str(objeto.get("mudado_em") or objeto.get("criado_em") or "")
    if seletor.modo != "texto":
        raise Recusa(
            2, "flag-invalida", onde="--modo", recebido=str(seletor.modo), regra=REGRA_LER,
            cura="card e comentário se leem só em --modo texto", proximo=f"busca ler {shlex.quote(chave)}",
        )
    if seletor.versao_pedida and seletor.versao_pedida != versao:
        raise Recusa(
            2, "versao-divergente", onde="--versao", recebido=seletor.versao_pedida, regra=REGRA_LER,
            cura=f"a versão atual no rastreador é {versao}", proximo=f"busca ler {shlex.quote(chave)}",
        )
    texto = json.dumps(objeto, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
    rotulo_do_termo = ""
    if seletor.termo:
        texto, achadas = _linhas_do_termo(texto, seletor.termo)
        rotulo_do_termo = f"termo '{seletor.termo}' ({achadas} ocorrência(s))"
    teto = None if seletor.inteiro else min(int(seletor.max_bytes), ORCAMENTO_MAX)
    fatia = le_memoria(
        texto.encode("utf-8"), linhas=_faixa(seletor), offset=seletor.offset, max_bytes=teto, inteiro=seletor.inteiro
    )
    if "conteudo" not in fatia:
        raise Recusa(
            2, "flag-invalida", onde="--linhas" if seletor.offset is None else "--offset",
            recebido=str(_faixa(seletor) if seletor.offset is None else seletor.offset), regra=REGRA_LER,
            cura=str(fatia.get("erro") or "faixa além do fim"), proximo=f"busca ler {shlex.quote(chave)}",
        )
    parte = " · ".join(p for p in (rotulo_do_termo, _parte(fatia) if fatia.get("parcial") else "") if p) or _parte(fatia)
    return {
        "cabecalho": f"{chave} · versão {versao} · {parte}",
        "chave": chave,
        "chave_canonica": f"{classe}:{objeto.get('chave') or objeto.get('id') or objeto.get('numero') or ''}",
        "classe": classe,
        "morada": "rastreador",
        "versao": versao,
        "parte": parte,
        "parcial": bool(fatia.get("parcial")),
        "avisos": _aviso_de_nivel(classe, objeto),
        "conteudo": fatia["conteudo"],
        "bytes": fatia["bytes"],
        "total_bytes": fatia["bytes_total"],
        "linhas": fatia.get("linhas"),
        "linhas_total": fatia.get("linhas_total"),
        "proximo": _proximo(fatia),
        "exit_code": 0,
    }


def _ler_um(cliente: ClienteRastreador, classe: str, ref: str, seletor: Any) -> dict[str, Any]:
    chave = f"{classe}:{ref}"
    try:
        try:
            objeto = _buscar_objeto(cliente, classe, ref)
        except ErroAPI as exc:
            raise _recusa_do_servico(exc, chave=chave, ref=ref, regra=REGRA_LER) from exc
        return _montar_leitura(chave, classe, objeto, seletor)
    except Recusa as rec:
        return {"chave": chave, "exit_code": rec.saida, "recusa": {**rec.campos(), "fatos": dict(rec.fatos)}}


def _saida_do_lote(itens: Sequence[Mapping[str, Any]]) -> int:
    saidas = {int(it.get("exit_code") or 0) for it in itens}
    return next((s for s in _ORDEM_DAS_SAIDAS if s in saidas), 0)


def ler(cliente: ClienteRastreador, alvos: Sequence[tuple[str, str]], seletor: Any) -> list[dict[str, Any]]:
    """Lê cada card ou comentário e devolve um item de lote por alvo, na ordem do pedido."""
    return [_ler_um(cliente, classe, ref, seletor) for classe, ref in alvos]


def montar_resposta(itens: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Fecha os itens na forma do leitor: resultado único para uma chave, lote para várias."""
    if len(itens) == 1:
        item = dict(itens[0])
        saida = int(item.get("exit_code") or 0)
        if isinstance(item.get("recusa"), Mapping):
            return {"ok": False, "exit_code": saida or 5, "recusa": item["recusa"]}
        return {"ok": True, "exit_code": 0, "resultado": item}
    saida = _saida_do_lote(itens)
    falhas = sum(1 for it in itens if isinstance(it.get("recusa"), Mapping))
    return {
        "ok": saida == 0,
        "exit_code": saida,
        "itens": list(itens),
        "resumo": {"total": len(itens), "ok": len(itens) - falhas, "falhas": falhas, "exit_code": saida},
    }


# ==================================================================== listar


def _recusa_de_filtro(classe: str, filtro: Any) -> Recusa:
    nome = str(filtro.nome) if filtro.tipo in ("prop", "ligacao") else ""
    opcao = f"--{str(filtro.tipo).replace('_', '-')}"
    return Recusa(
        2, "filtro-nao-suportado", onde=opcao, recebido=nome or str(filtro.nome), regra=REGRA_LISTAR,
        cura=(
            f"{classe} se filtra por --estado, --termo, --capacidade, --filhas <card> e --prop com "
            f"{', '.join(_FILTROS_DE_PROP)}"
        ),
        proximo=f"busca listar {classe}",
    )


def _parametros(classe: str, filtros: Sequence[Any], termo: str | None) -> dict[str, Any]:
    params: dict[str, Any] = {"termo": termo}
    if classe == CLASSE_INCIDENTE:
        params["selo"] = CLASSE_INCIDENTE
    elif classe in _NIVEIS:
        params["nivel"] = classe
    for f in filtros:
        if f.tipo == "estado":
            params["estado"] = f.nome
        elif f.tipo == "capacidade":
            params["capacidade"] = f.nome
        elif f.tipo == "filhas":
            if f.nome != "sim":
                params["pai"] = _ref_da_api(f.nome)
        elif f.tipo == "prop" and f.nome in _FILTROS_DE_PROP:
            params[f.nome] = f.valor
        else:
            raise _recusa_de_filtro(classe, f)
    return params


def _paginar(
    cliente: ClienteRastreador, params: Mapping[str, Any], *, ref: str | None, limite: int, cursor: str | None
) -> tuple[list[Mapping[str, Any]], int, str | None]:
    """Junta as páginas do serviço até o limite pedido, porque ele devolve no máximo 200 por vez."""
    itens: list[Mapping[str, Any]] = []
    total, proximo = 0, cursor
    while len(itens) < limite:
        pagina = {**params, "limite": min(limite - len(itens), _PAGINA_MAXIMA), "cursor": proximo}
        resposta = cliente.listar_itens(pagina) if ref is None else cliente.listar_comentarios(ref, pagina)
        dados = resposta.dados
        if not isinstance(dados, Mapping):
            raise ErroAPI(saida=3, codigo="rastreador-indisponivel", detail="listagem sem dados")
        itens += [it for it in dados.get("itens") or () if isinstance(it, Mapping)]
        total = int(dados.get("total") or 0)
        proximo = str(dados["proximo"]) if dados.get("proximo") is not None else None
        if proximo is None:
            break
    return itens, total, proximo


def _item_da_lista(classe: str, it: Mapping[str, Any]) -> dict[str, str]:
    if classe == CLASSE_COMENTARIO:
        primeira = next(iter(str(it.get("texto") or "").strip().splitlines()), "")
        numero = it.get("numero") or it.get("id")
        return {"chave": f"{classe}:{numero}", "rotulo": primeira[:120], "resumo_curto": str(it.get("criado_em") or "")}
    return {
        "chave": f"{classe}:{it.get('chave')}",
        "rotulo": str(it.get("titulo") or ""),
        "resumo_curto": str(it.get("estado") or ""),
    }


def _chamada_da_proxima(classe: str, pedido: Any, cursor: str) -> str:
    partes = ["busca", "listar", classe, "--limite", str(pedido.limite)]
    for f in pedido.filtros:
        valor = f"{f.nome}={f.valor}" if f.tipo in ("prop", "ligacao") else str(f.nome)
        partes += [f"--{str(f.tipo).replace('_', '-')}", valor]
    if pedido.termo:
        partes += ["--termo", pedido.termo]
    return shlex.join([*partes, "--cursor", cursor])


def _card_dos_comentarios(filtros: Sequence[Any]) -> str:
    if len(filtros) == 1 and filtros[0].tipo == "filhas" and filtros[0].nome != "sim":
        return _ref_da_api(filtros[0].nome)
    raise Recusa(
        2, "filtro-nao-suportado", onde="busca listar comentario", recebido=CLASSE_COMENTARIO, regra=REGRA_LISTAR,
        cura="comentário se lista pelo card dele, com --filhas <card>",
        proximo="busca listar comentario --filhas card:<chave>",
    )


def _card_e_params_das_tarefas(classe_pedida: str, filtros: Sequence[Any]) -> tuple[str, dict[str, Any]]:
    ref: str | None = None
    params: dict[str, Any] = {}
    for f in filtros:
        if f.tipo == "filhas" and f.nome != "sim":
            ref = _ref_da_api(f.nome)
        elif f.tipo == "estado":
            params["estado"] = f.nome
        elif f.tipo == "prop" and f.nome == "com_quem_esta":
            params["com_quem_esta"] = f.valor
        else:
            raise _recusa_de_filtro(CLASSE_TAREFA, f)
    if not ref:
        raise Recusa(
            2, "filtro-nao-suportado", onde=f"busca listar {classe_pedida}", recebido=classe_pedida, regra=REGRA_LISTAR,
            cura="tarefa se lista pelo card dela, com --filhas <card>",
            proximo="busca listar tarefa --filhas card:<chave>",
        )
    return ref, params


def _listar_tarefas(
    cliente: ClienteRastreador, ref: str, params: Mapping[str, Any], *, termo: str | None, limite: int
) -> tuple[list[Mapping[str, Any]], int, str | None]:
    dados = cliente.listar_tarefas_card(ref, params).dados
    if not isinstance(dados, Mapping):
        raise ErroAPI(saida=3, codigo="rastreador-indisponivel", detail="listagem de tarefas sem dados")
    itens = [it for it in dados.get("itens") or () if isinstance(it, Mapping)]
    if termo:
        alvo = dobrar_texto(termo)
        itens = [
            it for it in itens
            if alvo in dobrar_texto(f"{it.get('titulo') or ''} {it.get('texto') or ''}")
        ]
        total = len(itens)
    else:
        total = int(dados.get("total") or len(itens))
    proximo = str(dados["proximo"]) if dados.get("proximo") is not None else None
    return itens[:limite], total, proximo


def listar(cliente: ClienteRastreador, classe: str, pedido: Any, cursor: str | None) -> dict[str, Any]:
    """Lista uma página de cards, tarefas ou comentários na forma do leitor único."""
    classe_canon = _normalizar_classe(classe)
    try:
        ref: str | None = None
        params: dict[str, Any] = {}
        try:
            if classe_canon == CLASSE_TAREFA:
                ref, params = _card_e_params_das_tarefas(classe, pedido.filtros)
                itens, total, proximo = _listar_tarefas(
                    cliente, ref, params, termo=pedido.termo, limite=pedido.limite
                )
            else:
                ref = _card_dos_comentarios(pedido.filtros) if classe_canon == CLASSE_COMENTARIO else None
                params = {} if ref is not None else _parametros(classe_canon, pedido.filtros, pedido.termo)
                itens, total, proximo = _paginar(cliente, params, ref=ref, limite=pedido.limite, cursor=cursor)
        except ErroAPI as exc:
            alvo = str(exc.fatos.get("ref") or ref or params.get("pai") or "")
            raise _recusa_do_servico(exc, chave=f"listar:{classe_canon}", ref=alvo, regra=REGRA_LISTAR) from exc
    except Recusa as rec:
        return {
            "ok": False, "exit_code": rec.saida, "recusa": {**rec.campos(), "fatos": dict(rec.fatos)},
        }
    return {
        "ok": True,
        "exit_code": 0,
        "resultado": {
            "cabecalho": f"{classe_canon} · {len(itens)} de {total}{' (parcial)' if proximo else ''}",
            "classe": classe_canon,
            "versao": max((str(it.get("mudado_em") or it.get("criado_em") or "") for it in itens), default=""),
            "universo_fechado": False,
            "total": total,
            "itens": [_item_da_lista(classe_canon, it) for it in itens],
            "parcial": proximo is not None,
            "avisos": list(pedido.avisos_borda),
            "proximo": _chamada_da_proxima(classe_canon, pedido, proximo) if proximo else None,
            "cursor": proximo,
        },
    }
