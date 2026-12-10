"""Formas do catálogo sobre lousa e rascunhos servidas pelo verbo `fila` (#4756).

Implementa `ler`, `listar`, `criar`, `trocar` e `apagar` sobre as classes `lousa` e `rascunho`,
operando exclusivamente no Valkey da cadeira (`lousa_da_cadeira()`, porta 6379) sem abrir o
Valkey da sessão (`MEM_REDIS_*`).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

_REPO_REAL = Path(__file__).resolve().parents[2]
_LIB_DIR = str(_REPO_REAL / "lib")
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

from ajuda.servir import DetalheRecusaUso, recusar_flag, recusar_uso
from cliente_io.lousa import (
    RELACOES_REVISAO,
    TETO_CORPO_TOKENS,
    TETO_SANGRIA_TOKENS,
    TIPOS_AFIRMACAO,
    AfirmacaoDeTrabalho,
    CaminhoRecusado,
    ConflitoDeVersao,
    CorpoExcedido,
    EdicaoDeCorpo,
    Fora,
    ItemDeTrabalho,
    LousaDeTrabalho,
    Ocasiao,
    OcasiaoAusente,
    PedidoDivergente,
    RascunhoExcedido,
    RascunhoInexistente,
    RevisaoInvalida,
    SangriaDeContexto,
    SangriaIncompleta,
    SobreposicaoDeAfirmacao,
    afirmacoes_vigentes,
    agora_iso,
    chave_item_trabalho,
    editar_corpo,
    estado_eh_terminal,
    ler_estados_de_cards,
    lousa_da_cadeira,
    normalizar_card,
    normalizar_trabalho_rascunho,
    sanear_itens_da_lousa,
    sanear_rascunhos_abertos,
    validar_nome_rascunho,
    validar_teto_corpo,
    validar_teto_sangria,
)
from cliente_io.recusa import Recusa, escrever_lista
from tokenizador import medir_tokens

CLASSES_LOUSA = ("lousa", "rascunho")
FORMAS_LOUSA = ("ler", "listar", "criar", "trocar", "apagar")


class _ErroParseLousa(Exception):
    """Erro de sintaxe de argparse capturado sem imprimir uso em inglês."""


class _ParserLousa(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise _ErroParseLousa(message)


@dataclass(frozen=True, slots=True)
class _DadosRecusa:
    saida: int
    codigo: str
    onde: str
    recebido: str
    regra: str
    cura: str
    proximo: str


def _escrever(texto: str) -> None:
    sys.stdout.write(texto + "\n")


def _escrever_json(dado: object) -> None:
    sys.stdout.write(json.dumps(dado, ensure_ascii=False) + "\n")


def _recusar(dados: _DadosRecusa) -> int:
    return escrever_lista(
        [
            Recusa(
                saida=dados.saida,
                codigo=dados.codigo,
                onde=dados.onde,
                recebido=dados.recebido,
                regra=dados.regra,
                cura=dados.cura,
                proximo=dados.proximo,
            )
        ]
    )


def _recusar_fora(onde: str, recebido: str, erro: Exception) -> int:
    return _recusar(
        _DadosRecusa(
            saida=3,
            codigo="memoria-fora",
            onde=onde,
            recebido=recebido,
            regra="verbo:fila · Valkey da cadeira indisponível",
            cura=str(erro),
            proximo="ops listar instancia",
        )
    )


def _recusar_conflito_lousa(recebido: str | None, chave: str, erro: Exception) -> int:
    return _recusar(
        _DadosRecusa(
            saida=1,
            codigo="conflito-de-versao",
            onde="fila trocar lousa",
            recebido=recebido or "(ausente)",
            regra="escrita otimista por versão na lousa",
            cura=f"{erro}; releia com `fila ler lousa {chave}`.",
            proximo=f"fila ler lousa {chave}",
        )
    )


def _recusar_ausente_lousa(onde: str, chave: str, cadeira: str) -> int:
    return _recusar(
        _DadosRecusa(
            saida=1,
            codigo="item-inexistente",
            onde=onde,
            recebido=chave,
            regra="Item de trabalho solicitado não existe na lousa da cadeira.",
            cura=f"Item {chave} não encontrado na lousa de {cadeira}.",
            proximo="fila ler lousa",
        )
    )


def _recusar_versao_rascunho(onde: str, trab_norm: str, nome_norm: str) -> int:
    return _recusar(
        _DadosRecusa(
            saida=2,
            codigo="versao-ausente",
            onde=onde,
            recebido=f"{trab_norm}/{nome_norm}",
            regra=f"referencia:ato · {onde} exige --versao lida",
            cura="Leia a versão vigente antes de alterar ou apagar o rascunho.",
            proximo=f"fila ler rascunho {trab_norm} {nome_norm}",
        )
    )


def _recusar_flag_desconhecida(parser: argparse.ArgumentParser, tokens: list[str]) -> str | None:
    pos = 0
    total = len(tokens)
    while pos < total:
        atual = tokens[pos]
        if atual == "--":
            return None
        if atual.startswith("-") and atual != "-":
            nome_opt = atual.partition("=")[0]
            acao = parser._option_string_actions.get(nome_opt)
            if acao is None:
                return atual
            if "=" not in atual and acao.nargs != 0:
                pos += 1 + (acao.nargs if isinstance(acao.nargs, int) else 1)
                continue
        pos += 1
    return None


def _parsear_subcomando(
    parser: argparse.ArgumentParser,
    forma: str,
    classe: str,
    argv: list[str],
) -> tuple[argparse.Namespace | None, int]:
    onde = f"fila {forma} {classe}"
    prox = f"fila {forma} {classe} --help"
    flag_desc = _recusar_flag_desconhecida(parser, argv)
    if flag_desc is not None:
        return None, _recusar(
            _DadosRecusa(
                saida=2,
                codigo="flag-desconhecida",
                onde=onde,
                recebido=flag_desc,
                regra=f"O comando `{onde}` só aceita as opções declaradas na sua sinopse.",
                cura=f"Remova ou corrija a opção {flag_desc!r}.",
                proximo=prox,
            )
        )
    try:
        args, sobra = parser.parse_known_args(argv)
    except _ErroParseLousa as exc:
        return None, _recusar(
            _DadosRecusa(
                saida=2,
                codigo="forma-invalida",
                onde=onde,
                recebido=" ".join(argv) or "(ausente)",
                regra=str(exc),
                cura=f"Confira os argumentos exigidos por `{onde}`.",
                proximo=prox,
            )
        )
    if sobra:
        cod = "flag-desconhecida" if sobra[0].startswith("-") else "forma-invalida"
        return None, _recusar(
            _DadosRecusa(
                saida=2,
                codigo=cod,
                onde=onde,
                recebido=sobra[0],
                regra=f"Argumento inesperado em `{onde}`.",
                cura=f"Remova o argumento inesperado {sobra[0]!r}.",
                proximo=prox,
            )
        )
    return args, 0


def _resolver_cadeira(args: argparse.Namespace, forma: str) -> tuple[str | None, int]:
    cadeira = (getattr(args, "cadeira", None) or os.environ.get("PF_CADEIRA") or "").strip()
    if cadeira:
        return cadeira, 0
    return None, _recusar(
        _DadosRecusa(
            saida=2,
            codigo="cadeira-ausente",
            onde=f"fila {forma} lousa",
            recebido="(ausente)",
            regra=f"fila {forma} lousa exige --cadeira ou PF_CADEIRA",
            cura="Informe --cadeira <slug> ou abra a sessão com expediente abrir.",
            proximo=f"fila {forma} lousa --help",
        )
    )


def _normalizar_chave(bruta: str) -> str:
    s = (bruta or "").strip()
    if not s:
        return ""
    if s.startswith(("card:", "turno:")):
        prefixo, resto = s.split(":", 1)
        if prefixo == "card":
            c = normalizar_card(resto)
            return f"card:{c}" if c else ""
        return f"turno:{resto.strip()}" if resto.strip() else ""
    if s.lstrip("#").isdigit():
        return f"card:{s.lstrip('#')}"
    return s


def _extrair_chave_alvo(args: argparse.Namespace) -> str:
    if getattr(args, "chave", None):
        return _normalizar_chave(args.chave)
    card_norm = normalizar_card(getattr(args, "card", None))
    turno_norm = (getattr(args, "turno", None) or "").strip()
    if card_norm or turno_norm:
        return chave_item_trabalho(card=card_norm, turno=turno_norm or None)
    if getattr(args, "alvo", None):
        return _normalizar_chave(args.alvo)
    return ""


def _estado_texto(info: object) -> str | None:
    if isinstance(info, Mapping):
        est = info.get("estado") or info.get("estado_derivado")
        return str(est).strip() if est else None
    if isinstance(info, str):
        return info.strip() or None
    return None


def _consultar_estado_card(card: str) -> str | None:
    avisos: list[str] = []
    estados = ler_estados_de_cards([card], avisos=avisos)
    for aviso in avisos:
        sys.stderr.write(f"aviso: {aviso}\n")
    estado = _estado_texto(estados.get(card))
    if estado is None and not avisos:
        sys.stderr.write(
            f"aviso: rastreador não devolveu estado do card #{card}; gravando estado_card como null\n"
        )
    return estado


def _formatar_afirmacao(af: AfirmacaoDeTrabalho, *, estado: str = "") -> str:
    sufixo_estado = f" [{estado}]" if estado else ""
    if af.relacao == "retrata":
        cab = f"  - [retrata{sufixo_estado}] {af.assunto} ({af.id}) sobre {af.responde_a}"
        return f"{cab}\n    motivo: {af.motivo}" if af.motivo else cab
    cab = f"  - [{af.tipo}{sufixo_estado}] {af.assunto} ({af.id}): {af.enunciado}"
    if af.relacao in ("atualiza", "corrige") and af.responde_a:
        detalhe = af.motivo or "sem motivo informado"
        return f"{cab}\n    motivo ({af.relacao} {af.responde_a}): {detalhe}"
    return cab


def _formatar_bloco_afirmacoes(item: ItemDeTrabalho, *, com_historico: bool = False) -> list[str]:
    if not item.afirmacoes:
        return []
    vigentes = afirmacoes_vigentes(item.afirmacoes)
    ids_vigentes = {a.id for a in vigentes}
    linhas: list[str] = []
    if vigentes:
        linhas.append("afirmações vigentes:")
        linhas.extend(_formatar_afirmacao(a) for a in vigentes)
    if com_historico:
        linhas.append("histórico de afirmações:")
        for af in item.afirmacoes:
            if af.relacao == "retrata":
                est = "retratacao"
            elif af.id in ids_vigentes:
                est = "vigente"
            else:
                est = "superada"
            linhas.append(_formatar_afirmacao(af, estado=est))
    return linhas


_RE_MD_TITULO = re.compile(r"^(#{1,6})\s+(.*)$")
_RE_MD_BANNER = re.compile(r"^={3,}\s*(.*?)\s*={3,}$")
_RE_MD_UL = re.compile(r"^[-*+]\s+(.*)$")
_RE_MD_OL = re.compile(r"^\d+[.)]\s+(.*)$")
_RE_MD_SEP_TABELA = re.compile(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?$")
_SEPARADORES_MD = frozenset({"---", "***", "___"})


def _celulas_tabela_md(linha: str) -> list[str]:
    miolo = linha.strip().removeprefix("|")
    if miolo.endswith("|") and not miolo.endswith("\\|"):
        miolo = miolo[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", miolo)]


@dataclass
class _EstadoBlocosMd:
    blocos: list[dict[str, object]]
    paragrafo: list[str]
    citacao: list[str]
    lista_ordenada: bool | None = None
    lista_itens: list[str] | None = None

    def fechar_paragrafo(self) -> None:
        if self.paragrafo:
            self.blocos.append({"tipo": "paragrafo", "texto": " ".join(self.paragrafo)})
            self.paragrafo.clear()

    def fechar_citacao(self) -> None:
        if self.citacao:
            self.blocos.append({"tipo": "citacao", "texto": " ".join(self.citacao)})
            self.citacao.clear()

    def fechar_lista(self) -> None:
        if self.lista_itens:
            self.blocos.append(
                {
                    "tipo": "lista",
                    "ordenada": bool(self.lista_ordenada),
                    "itens": list(self.lista_itens),
                }
            )
        self.lista_ordenada = None
        self.lista_itens = None

    def fechar_tudo(self) -> None:
        self.fechar_paragrafo()
        self.fechar_citacao()
        self.fechar_lista()


def _consumir_bloco_codigo(linhas: list[str], idx: int, abertura: str) -> tuple[dict[str, object], int]:
    linguagem = abertura[3:].strip()
    codigo_linhas: list[str] = []
    while idx < len(linhas) and not linhas[idx].strip().startswith("```"):
        codigo_linhas.append(linhas[idx])
        idx += 1
    if idx < len(linhas):
        idx += 1
    return {"tipo": "codigo", "linguagem": linguagem, "texto": "\n".join(codigo_linhas)}, idx


def _consumir_tabela(linhas: list[str], idx: int, linha_cab: str) -> tuple[dict[str, object], int]:
    cabecalho = _celulas_tabela_md(linha_cab)
    n_cols = len(cabecalho)
    idx += 1  # salta separador | --- |
    linhas_corpo: list[list[str]] = []
    while idx < len(linhas) and linhas[idx].strip().startswith("|"):
        celulas = _celulas_tabela_md(linhas[idx])
        linhas_corpo.append((celulas + [""] * n_cols)[:n_cols])
        idx += 1
    return {"tipo": "tabela", "cabecalho": cabecalho, "linhas": linhas_corpo}, idx


def _tentar_titulo_ou_separador(crua: str) -> dict[str, object] | None:
    if crua in _SEPARADORES_MD:
        return {"tipo": "separador"}
    match_banner = _RE_MD_BANNER.match(crua)
    if match_banner:
        return {"tipo": "titulo", "nivel": 3, "texto": match_banner.group(1).strip()}
    match_h = _RE_MD_TITULO.match(crua)
    if match_h:
        return {"tipo": "titulo", "nivel": len(match_h.group(1)), "texto": match_h.group(2).strip()}
    return None


def _acumular_linha_fluxo(est: _EstadoBlocosMd, bruta: str, crua: str) -> None:
    if crua.startswith(">"):
        est.fechar_paragrafo()
        est.fechar_lista()
        est.citacao.append(crua.lstrip(">").strip())
        return
    match_ul = _RE_MD_UL.match(crua)
    match_ol = None if match_ul else _RE_MD_OL.match(crua)
    match_item = match_ul or match_ol
    if match_item:
        ordenada = match_ol is not None
        est.fechar_paragrafo()
        est.fechar_citacao()
        if est.lista_itens is not None and est.lista_ordenada != ordenada:
            est.fechar_lista()
        if est.lista_itens is None:
            est.lista_ordenada = ordenada
            est.lista_itens = []
        est.lista_itens.append(match_item.group(1).strip())
        return
    if est.lista_itens and bruta[:1] in (" ", "\t"):
        est.lista_itens[-1] += " " + crua
        return
    est.fechar_lista()
    est.fechar_citacao()
    est.paragrafo.append(crua)


def _projetar_blocos_markdown(texto: str) -> list[dict[str, object]]:
    """Converte Markdown cru em blocos estruturados de dados puros, sem HTML embutido."""
    if not texto or not texto.strip():
        return []
    linhas = str(texto).replace("\r\n", "\n").split("\n")
    est = _EstadoBlocosMd(blocos=[], paragrafo=[], citacao=[])
    idx = 0
    while idx < len(linhas):
        bruta = linhas[idx].rstrip()
        crua = bruta.strip()
        idx += 1
        if crua.startswith("```"):
            est.fechar_tudo()
            bloco_cod, idx = _consumir_bloco_codigo(linhas, idx, crua)
            est.blocos.append(bloco_cod)
            continue
        if not crua:
            est.fechar_paragrafo()
            est.fechar_citacao()
            continue
        bloco_direto = _tentar_titulo_ou_separador(crua)
        if bloco_direto is not None:
            est.fechar_tudo()
            est.blocos.append(bloco_direto)
            continue
        if crua.startswith("|") and idx < len(linhas) and _RE_MD_SEP_TABELA.match(linhas[idx].strip()):
            est.fechar_tudo()
            bloco_tab, idx = _consumir_tabela(linhas, idx, crua)
            est.blocos.append(bloco_tab)
            continue
        _acumular_linha_fluxo(est, bruta, crua)
    est.fechar_tudo()
    return est.blocos


def _item_para_json(item: ItemDeTrabalho, *, com_historico: bool = False) -> dict[str, object]:
    corpo_tokens = medir_tokens(item.corpo).tokens
    vigentes = afirmacoes_vigentes(item.afirmacoes)
    dado: dict[str, object] = item.como_dict()
    dado["blocos"] = _projetar_blocos_markdown(item.corpo)
    dado["corpo_tokens"] = corpo_tokens
    dado["teto_corpo_tokens"] = TETO_CORPO_TOKENS
    dado["teto_corpo"] = TETO_CORPO_TOKENS
    dado["afirmacoes_vigentes"] = [a.como_dict() for a in vigentes]
    if item.sangria is not None:
        dado["sangria_tokens"] = medir_tokens(
            json.dumps(item.sangria.como_dict(), ensure_ascii=False)
        ).tokens
        dado["teto_sangria_tokens"] = TETO_SANGRIA_TOKENS
    if com_historico:
        dado["afirmacoes_historico"] = [a.como_dict() for a in item.afirmacoes]
    return dado


def _formatar_ocasiao_partes(ocasiao: Ocasiao | None) -> str:
    if ocasiao is None:
        return ""
    oc = [
        texto
        for cond, texto in (
            (ocasiao.card, f"card #{ocasiao.card}"),
            (ocasiao.chapeu, f"chapéu {ocasiao.chapeu}"),
            (ocasiao.pedido, f"pedido: {ocasiao.pedido}"),
        )
        if cond
    ]
    return f"— ocasião: {', '.join(oc)}" if oc else ""


def _formatar_cabecalho_item(item: ItemDeTrabalho) -> str:
    corpo_tokens = medir_tokens(item.corpo).tokens
    partes = [item.chave, f"({item.situacao})", f"v{item.versao}"]
    if item.estagio:
        partes.append(f"[{item.estagio}]")
    if item.proxima_jogada:
        partes.append(item.proxima_jogada)
    if item.criterio_fecho:
        partes.append(f"— fecho: {item.criterio_fecho}")
    trecho_oc = _formatar_ocasiao_partes(item.ocasiao)
    if trecho_oc:
        partes.append(trecho_oc)
    partes.append(f"(corpo: {corpo_tokens}/{TETO_CORPO_TOKENS} tokens)")
    qtd_vig = len(afirmacoes_vigentes(item.afirmacoes))
    if qtd_vig:
        partes.append(f"[{qtd_vig} afirmação(ões)]")
    if item.sangria is not None:
        partes.append("[sangria]")
    return " ".join(partes)


def _formatar_item(
    item: ItemDeTrabalho,
    *,
    com_corpo: bool = False,
    com_historico: bool = False,
    marcar_corpo_vazio: bool = True,
) -> str:
    linha = _formatar_cabecalho_item(item)
    if not com_corpo:
        return linha
    blocos = [linha]
    if item.corpo:
        blocos.append(f"---\n{item.corpo}")
    elif marcar_corpo_vazio:
        blocos.append("(corpo vazio)")
    if item.sangria is not None:
        blocos.extend(_formatar_bloco_sangria(item.sangria))
    blocos.extend(_formatar_bloco_afirmacoes(item, com_historico=com_historico))
    return "\n".join(blocos)


def _imprimir_item(
    item: ItemDeTrabalho,
    *,
    como_json: bool,
    com_corpo: bool = False,
    com_historico: bool = False,
) -> None:
    if como_json:
        _escrever_json(_item_para_json(item, com_historico=com_historico))
    else:
        _escrever(_formatar_item(item, com_corpo=com_corpo, com_historico=com_historico))


def _parser_lousa_base(prog: str) -> argparse.ArgumentParser:
    parser = _ParserLousa(prog=prog, add_help=False)
    parser.add_argument("alvo", nargs="?")
    parser.add_argument("--card", dest="card")
    parser.add_argument("--turno", dest="turno")
    parser.add_argument("--chave", dest="chave")
    parser.add_argument("--cadeira", "--eu", dest="cadeira")
    parser.add_argument("--sessao-id", dest="sessao_id")
    parser.add_argument("--json", dest="como_json", action="store_true")
    return parser


def _lousa_ler(argv: list[str]) -> int:
    parser = _parser_lousa_base("fila ler lousa")
    parser.add_argument("--situacao", choices=["em_curso", "guardado"])
    parser.add_argument("--historico", action="store_true")
    args, rc = _parsear_subcomando(parser, "ler", "lousa", argv)
    if args is None:
        return rc
    cadeira, rc_cad = _resolver_cadeira(args, "ler")
    if cadeira is None:
        return rc_cad
    chave_alvo = _extrair_chave_alvo(args)
    try:
        itens, _ = sanear_itens_da_lousa(
            cadeira,
            lousa_da_cadeira(),
            situacao=None if chave_alvo else args.situacao,
        )
    except Fora as erro:
        return _recusar_fora("fila ler lousa", chave_alvo or cadeira, erro)
    if chave_alvo:
        item = next((i for i in itens if i.chave == chave_alvo), None)
        if item is None:
            return _recusar_ausente_lousa("fila ler lousa", chave_alvo, cadeira)
        _imprimir_item(item, como_json=bool(args.como_json), com_corpo=True, com_historico=bool(args.historico))
        return 0
    if args.como_json:
        _escrever_json([_item_para_json(i, com_historico=bool(args.historico)) for i in itens])
    elif not itens:
        _escrever("lousa vazia")
    else:
        for item in itens:
            _escrever(
                _formatar_item(
                    item,
                    com_corpo=True,
                    com_historico=bool(args.historico),
                    marcar_corpo_vazio=False,
                )
            )
    return 0


def _lousa_listar(argv: list[str]) -> int:
    parser = _ParserLousa(prog="fila listar lousa", add_help=False)
    parser.add_argument("--situacao", choices=["em_curso", "guardado"])
    parser.add_argument("--historico", action="store_true")
    parser.add_argument("--cadeira", "--eu", dest="cadeira")
    parser.add_argument("--sessao-id", dest="sessao_id")
    parser.add_argument("--json", dest="como_json", action="store_true")
    args, rc = _parsear_subcomando(parser, "listar", "lousa", argv)
    if args is None:
        return rc
    cadeira, rc_cad = _resolver_cadeira(args, "listar")
    if cadeira is None:
        return rc_cad
    try:
        itens, _ = sanear_itens_da_lousa(cadeira, lousa_da_cadeira(), situacao=args.situacao)
    except Fora as erro:
        return _recusar_fora("fila listar lousa", cadeira, erro)
    if args.como_json:
        _escrever_json([_item_para_json(i, com_historico=bool(args.historico)) for i in itens])
    elif not itens:
        _escrever("lousa vazia")
    else:
        for item in itens:
            _escrever(_formatar_item(item, com_corpo=bool(args.historico), com_historico=bool(args.historico)))
    return 0


def _montar_ocasiao(
    args: argparse.Namespace,
    existente: ItemDeTrabalho | None,
    card_final: str | None,
) -> tuple[Ocasiao | None, str | None]:
    tem_flag = any([args.ocasiao_card, args.ocasiao_pedido, args.ocasiao_chapeu])
    oc_prev = existente.ocasiao if existente else None
    if args.guardar and not tem_flag and not (oc_prev and not oc_prev.vazia()):
        return None, "ocasião de voltar falta: informe --ocasiao-card, --ocasiao-pedido ou --ocasiao-chapeu"
    oc_card = normalizar_card(args.ocasiao_card) if args.ocasiao_card else (oc_prev.card if oc_prev else None)
    oc_pedido = args.ocasiao_pedido if args.ocasiao_pedido is not None else (oc_prev.pedido if oc_prev else None)
    oc_chapeu = args.ocasiao_chapeu if args.ocasiao_chapeu is not None else (oc_prev.chapeu if oc_prev else None)
    estado_card = args.estado_card if args.estado_card is not None else (oc_prev.estado_card if oc_prev else None)
    card_para_estado = oc_card or card_final
    if estado_card is None and card_para_estado:
        estado_card = _consultar_estado_card(card_para_estado)
    ocasiao = Ocasiao(card=oc_card, pedido=oc_pedido, chapeu=oc_chapeu, estado_card=estado_card)
    if ocasiao.vazia():
        return None, "ocasião de voltar falta: informe --ocasiao-card, --ocasiao-pedido ou --ocasiao-chapeu"
    return ocasiao, None


def _formatar_bloco_sangria(sangria: SangriaDeContexto) -> list[str]:
    linhas = [f"sangria ({sangria.gravada_em}):", f"  foco: {sangria.foco}"]
    if sangria.sessao_id:
        linhas.append(f"  sessao_id: {sangria.sessao_id}")
    linhas.append("  decisões firmadas: " + "; ".join(sangria.decisoes_firmadas))
    descs = "; ".join(f"{c.caminho} ({c.motivo})" for c in sangria.caminhos_descartados)
    linhas.append(f"  caminhos descartados: {descs}")
    linhas.append("  ponteiros ativos: " + ", ".join(sangria.ponteiros_ativos))
    linhas.append(f"  próxima jogada: {sangria.proxima_jogada}")
    return linhas


def _adicionar_flags_moldura(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--estagio", dest="estagio")
    parser.add_argument("--proxima-jogada", "--ato", dest="proxima_jogada")
    parser.add_argument("--criterio-fecho", dest="criterio_fecho")
    parser.add_argument("--chapeu", dest="chapeu")
    parser.add_argument("--guardar", action="store_true")
    parser.add_argument("--ocasiao-card", dest="ocasiao_card")
    parser.add_argument("--ocasiao-pedido", dest="ocasiao_pedido")
    parser.add_argument("--ocasiao-chapeu", dest="ocasiao_chapeu")
    parser.add_argument("--estado-card", dest="estado_card")


def _adicionar_flags_sangria(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--sangria", dest="sangria", action="store_true")
    parser.add_argument("--sangria-json", dest="sangria_json")
    parser.add_argument("--foco", dest="sangria_foco")
    parser.add_argument("--decisao", dest="sangria_decisoes", action="append", default=[])
    parser.add_argument("--descartado", dest="sangria_descartados", action="append", default=[])
    parser.add_argument("--ponteiro", dest="sangria_ponteiros", action="append", default=[])


def _tem_flags_sangria(args: argparse.Namespace) -> bool:
    return any(
        (
            bool(getattr(args, "sangria", False)),
            getattr(args, "sangria_json", None) is not None,
            getattr(args, "sangria_foco", None) is not None,
            bool(getattr(args, "sangria_decisoes", None)),
            bool(getattr(args, "sangria_descartados", None)),
            bool(getattr(args, "sangria_ponteiros", None)),
        )
    )


def _parsear_descartado_flag(bruto: str) -> dict[str, str]:
    texto = (bruto or "").strip()
    if texto.startswith("{"):
        try:
            obj = json.loads(texto)
            if isinstance(obj, Mapping):
                return {"caminho": str(obj.get("caminho") or "").strip(), "motivo": str(obj.get("motivo") or "").strip()}
        except ValueError:
            pass
    for sep in ("::", " — ", " - ", ":"):
        if sep in texto:
            cam, mot = texto.split(sep, 1)
            return {"caminho": cam.strip(), "motivo": mot.strip()}
    return {"caminho": texto, "motivo": ""}


def _ler_payload_sangria_bruto(args: argparse.Namespace, onde: str, chave_alvo: str) -> tuple[dict[str, object] | None, _DadosRecusa | None]:
    bruto_txt: str | None = None
    if args.sangria_json is not None:
        bruto_txt = args.sangria_json
    elif args.sangria:
        bruto_txt = "" if sys.stdin is None else sys.stdin.read()
    if bruto_txt is None:
        return {}, None
    if not bruto_txt.strip():
        return None, _DadosRecusa(
            saida=2,
            codigo="sangria-incompleta",
            onde=onde,
            recebido=chave_alvo,
            regra="referencia:lousa · --sangria exige JSON com os cinco campos mínimos na entrada padrão",
            cura="Envie JSON válido com foco, decisoes_firmadas, caminhos_descartados, ponteiros_ativos e proxima_jogada.",
            proximo=f"{onde} --help",
        )
    try:
        carregado = json.loads(bruto_txt)
    except ValueError as erro:
        return None, _DadosRecusa(
            saida=2,
            codigo="forma-invalida",
            onde=onde,
            recebido=chave_alvo,
            regra="referencia:lousa · pacote de sangria deve ser um objeto JSON válido",
            cura=f"JSON inválido em sangria: {erro}.",
            proximo=f"{onde} --help",
        )
    if not isinstance(carregado, Mapping):
        return None, _DadosRecusa(
            saida=2,
            codigo="forma-invalida",
            onde=onde,
            recebido=chave_alvo,
            regra="referencia:lousa · pacote de sangria deve ser um objeto JSON",
            cura="Envie um objeto JSON com foco, decisoes_firmadas, caminhos_descartados, ponteiros_ativos e proxima_jogada.",
            proximo=f"{onde} --help",
        )
    return dict(carregado), None


def _construir_sangria_de_args(
    args: argparse.Namespace,
    *,
    onde: str,
    chave_alvo: str,
) -> tuple[SangriaDeContexto | None, int, _DadosRecusa | None]:
    payload, rec_bruto = _ler_payload_sangria_bruto(args, onde, chave_alvo)
    if rec_bruto is not None or payload is None:
        return None, 0, rec_bruto
    if args.sangria_foco is not None:
        payload["foco"] = args.sangria_foco
    if args.sangria_decisoes:
        payload["decisoes_firmadas"] = list(args.sangria_decisoes)
    if args.sangria_descartados:
        payload["caminhos_descartados"] = [_parsear_descartado_flag(d) for d in args.sangria_descartados]
    if args.sangria_ponteiros:
        payload["ponteiros_ativos"] = list(args.sangria_ponteiros)
    if args.proxima_jogada is not None and not payload.get("proxima_jogada"):
        payload["proxima_jogada"] = args.proxima_jogada
    sessao_origem = (args.sessao_id or str(payload.get("sessao_id") or "") or os.environ.get("PF_SESSAO") or "").strip()
    payload["sessao_id"] = sessao_origem or None
    try:
        sangria = SangriaDeContexto.de_dict(payload)
        medicao = validar_teto_sangria(sangria)
    except SangriaIncompleta as erro:
        return None, 0, _DadosRecusa(
            saida=2,
            codigo="sangria-incompleta",
            onde=onde,
            recebido=chave_alvo,
            regra="referencia:lousa · sangria exige foco, decisoes_firmadas, caminhos_descartados (com motivo), ponteiros_ativos e proxima_jogada",
            cura=f"Preencha os campos faltantes da sangria: {', '.join(erro.faltantes)}.",
            proximo=f"{onde} --help",
        )
    except CorpoExcedido as erro:
        return None, 0, _DadosRecusa(
            saida=2,
            codigo="corpo-excedido",
            onde=onde,
            recebido=chave_alvo,
            regra=f"referencia:lousa · sangria limitada a {TETO_SANGRIA_TOKENS} tokens",
            cura=str(erro),
            proximo=f"{onde} --help",
        )
    return sangria, medicao.tokens, None


def _imprimir_recibo_sangria(item: ItemDeTrabalho, tokens_sangria: int, *, como_json: bool) -> None:
    if como_json:
        dado = _item_para_json(item)
        dado["sangria_valida"] = True
        dado["tokens_sangria"] = tokens_sangria
        dado["teto_sangria_tokens"] = TETO_SANGRIA_TOKENS
        dado["sessao_id"] = item.sangria.sessao_id if item.sangria is not None else None
        _escrever_json(dado)
        return
    _escrever(_formatar_item(item, com_corpo=False))
    sid = item.sangria.sessao_id if item.sangria is not None and item.sangria.sessao_id else "-"
    _escrever(f"sangria_valida: true · {tokens_sangria}/{TETO_SANGRIA_TOKENS} tokens · sessao_id: {sid}")


def _resolver_chave_criar(args: argparse.Namespace) -> str:
    chave_explicita = _extrair_chave_alvo(args)
    if chave_explicita:
        return chave_explicita
    card_norm = normalizar_card(args.card)
    turno_ref = (args.turno or os.environ.get("PF_ORDEM_ID") or os.environ.get("PF_SESSAO") or "").strip()
    if not card_norm and not turno_ref:
        return ""
    return chave_item_trabalho(card=card_norm, turno=turno_ref or None)


def _construir_item_novo(
    args: argparse.Namespace,
    cadeira: str,
    chave_alvo: str,
    *,
    sangria: SangriaDeContexto | None = None,
) -> tuple[ItemDeTrabalho | None, _DadosRecusa | None]:
    card_final = normalizar_card(args.card) if args.card else (
        normalizar_card(chave_alvo.split(":", 1)[1]) if chave_alvo.startswith("card:") else None
    )
    turno_env = (
        None
        if card_final
        else (os.environ.get("PF_ORDEM_ID") or os.environ.get("PF_SESSAO") or "").strip() or None
    )
    turno_final = args.turno.strip() if args.turno else turno_env
    corpo_final = sys.stdin.read() if args.stdin else (args.corpo or "")
    situacao = "guardado" if args.guardar else "em_curso"
    ocasiao_final: Ocasiao | None = None
    if situacao == "guardado":
        ocasiao_final, msg_oc = _montar_ocasiao(args, None, card_final)
        if msg_oc:
            return None, _DadosRecusa(
                saida=2,
                codigo="ocasiao-ausente",
                onde="fila criar lousa",
                recebido=chave_alvo,
                regra="referencia:lousa · item guardado exige ocasião de voltar",
                cura=msg_oc,
                proximo="fila criar lousa --help",
            )
    agora = agora_iso()
    try:
        validar_teto_corpo(corpo_final)
        item = ItemDeTrabalho(
            chave=chave_alvo,
            cadeira=cadeira,
            situacao=situacao,
            card=card_final,
            turno=turno_final,
            estagio=args.estagio or "",
            proxima_jogada=args.proxima_jogada or (sangria.proxima_jogada if sangria is not None else ""),
            corpo=corpo_final,
            chapeu=args.chapeu,
            ocasiao=ocasiao_final,
            guardado_em=agora if situacao == "guardado" else None,
            atualizado_em=agora,
            versao=1,
            criterio_fecho=args.criterio_fecho or "",
            ponteiros=sangria.ponteiros_ativos if sangria is not None else (),
            sangria=sangria,
        )
    except CorpoExcedido as erro:
        return None, _DadosRecusa(
            saida=2,
            codigo="corpo-excedido",
            onde="fila criar lousa",
            recebido=chave_alvo,
            regra="referencia:lousa · teto de 1.500 tokens no corpo",
            cura=str(erro),
            proximo="fila criar lousa --help",
        )
    except (OcasiaoAusente, ValueError) as erro:
        return None, _DadosRecusa(
            saida=2,
            codigo="forma-invalida",
            onde="fila criar lousa",
            recebido=chave_alvo,
            regra="referencia:lousa · campos obrigatórios do item",
            cura=str(erro),
            proximo="fila criar lousa --help",
        )
    return item, None


def _lousa_criar(argv: list[str]) -> int:
    parser = _parser_lousa_base("fila criar lousa")
    _adicionar_flags_moldura(parser)
    _adicionar_flags_sangria(parser)
    parser.add_argument("--corpo", dest="corpo")
    parser.add_argument("--stdin", action="store_true")
    args, rc = _parsear_subcomando(parser, "criar", "lousa", argv)
    if args is None:
        return rc
    if args.stdin and args.sangria:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="combinacao-invalida",
                onde="fila criar lousa",
                recebido="--stdin + --sangria",
                regra="não combine --stdin (corpo) com --sangria (JSON em stdin) na mesma chamada",
                cura="Use --sangria-json ou flags estruturadas se o corpo vier por --stdin.",
                proximo="fila criar lousa --help",
            )
        )
    cadeira, rc_cad = _resolver_cadeira(args, "criar")
    if cadeira is None:
        return rc_cad
    chave_alvo = _resolver_chave_criar(args)
    if not chave_alvo:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="argumento-ausente",
                onde="fila criar lousa",
                recebido="(ausente)",
                regra="fila criar lousa exige chave do trabalho (--card, --turno, --chave ou posicional)",
                cura="Informe --card <n>, --turno <id> ou a chave do trabalho.",
                proximo="fila criar lousa --help",
            )
        )
    lousa = lousa_da_cadeira()
    try:
        existente = lousa.ler_trabalho(cadeira, chave_alvo)
    except Fora as erro:
        return _recusar_fora("fila criar lousa", chave_alvo, erro)
    if existente is not None:
        return _recusar(
            _DadosRecusa(
                saida=1,
                codigo="item-existente",
                onde="fila criar lousa",
                recebido=chave_alvo,
                regra="referencia:ato · criar recusa chave já existente na lousa",
                cura=f"Já existe item {chave_alvo} (v{existente.versao}); use `fila trocar lousa {chave_alvo}`.",
                proximo=f"fila ler lousa {chave_alvo}",
            )
        )
    return _persistir_item_criado(args, cadeira, chave_alvo, lousa)


def _persistir_item_criado(
    args: argparse.Namespace,
    cadeira: str,
    chave_alvo: str,
    lousa: LousaDeTrabalho,
) -> int:
    sangria_obj: SangriaDeContexto | None = None
    tokens_sangria = 0
    if _tem_flags_sangria(args):
        sangria_obj, tokens_sangria, rec_s = _construir_sangria_de_args(
            args, onde="fila criar lousa", chave_alvo=chave_alvo
        )
        if rec_s is not None:
            return _recusar(rec_s)
    item, rec = _construir_item_novo(args, cadeira, chave_alvo, sangria=sangria_obj)
    if rec is not None or item is None:
        return _recusar(rec) if rec is not None else 2
    try:
        gravado = lousa.gravar_trabalho(cadeira, item)
    except Fora as erro:
        return _recusar_fora("fila criar lousa", chave_alvo, erro)
    if sangria_obj is not None:
        _imprimir_recibo_sangria(gravado, tokens_sangria, como_json=bool(args.como_json))
    else:
        _imprimir_item(gravado, como_json=bool(args.como_json))
    return 0


def _parser_lousa_trocar() -> argparse.ArgumentParser:
    parser = _parser_lousa_base("fila trocar lousa")
    _adicionar_flags_moldura(parser)
    _adicionar_flags_sangria(parser)
    parser.add_argument("--anexar", "--acrescentar", dest="anexar")
    parser.add_argument("--antes", dest="antes")
    parser.add_argument("--depois", dest="depois")
    parser.add_argument("--todos", action="store_true")
    parser.add_argument("--substituir", dest="substituir")
    parser.add_argument("--limpar", action="store_true")
    parser.add_argument("--stdin", action="store_true")
    parser.add_argument("--versao", dest="versao")
    parser.add_argument("--afirmar", dest="afirmar")
    parser.add_argument("--retratar", dest="retratar")
    parser.add_argument("--tipo", dest="tipo", choices=sorted(TIPOS_AFIRMACAO), default="afirmacao")
    parser.add_argument("--assunto", dest="assunto")
    parser.add_argument("--apoio", dest="apoio", action="append", default=[])
    parser.add_argument("--etiqueta", dest="etiqueta", action="append", default=[])
    parser.add_argument("--responde", dest="responde")
    parser.add_argument("--relacao", dest="relacao", choices=sorted(RELACOES_REVISAO))
    parser.add_argument("--motivo", dest="motivo")
    parser.add_argument("--independente", action="store_true")
    return parser


def _detectar_modo_trocar(args: argparse.Namespace) -> tuple[str | None, _DadosRecusa | None]:
    tem_sangria = _tem_flags_sangria(args)
    tem_moldura = any(
        (
            args.estagio is not None,
            args.proxima_jogada is not None and not tem_sangria,
            args.criterio_fecho is not None,
            args.chapeu is not None,
            bool(args.guardar),
            args.ocasiao_card is not None,
            args.ocasiao_pedido is not None,
            args.ocasiao_chapeu is not None,
            args.estado_card is not None,
        )
    )
    tem_corpo = any(
        (
            args.anexar is not None,
            args.antes is not None,
            args.substituir is not None,
            bool(args.limpar),
            bool(args.stdin),
        )
    )
    tem_afirmacao = any(x is not None for x in (args.afirmar, args.retratar, args.relacao, args.responde))
    ativos = sum(bool(x) for x in (tem_moldura, tem_corpo, tem_afirmacao, tem_sangria))
    if ativos > 1:
        return None, _DadosRecusa(
            saida=2,
            codigo="combinacao-invalida",
            onde="fila trocar lousa",
            recebido="moldura/corpo/afirmacao/sangria",
            regra="referencia:lousa · não misture moldura, corpo, afirmação e sangria na mesma chamada",
            cura="Altere apenas a moldura, apenas o corpo, apenas uma afirmação ou apenas a sangria por chamada.",
            proximo="fila trocar lousa --help",
        )
    if ativos == 0:
        return None, _DadosRecusa(
            saida=2,
            codigo="argumento-ausente",
            onde="fila trocar lousa",
            recebido="(sem alteração)",
            regra="fila trocar lousa exige moldura, edição de corpo, afirmação ou sangria",
            cura="Informe ao menos uma alteração de moldura, corpo, afirmação ou sangria.",
            proximo="fila trocar lousa --help",
        )
    if tem_sangria:
        return "sangria", None
    if tem_moldura:
        return "moldura", None
    if tem_corpo:
        return "corpo", None
    return "afirmacao", None


def _trocar_moldura(
    args: argparse.Namespace,
    existente: ItemDeTrabalho,
    lousa: LousaDeTrabalho,
) -> int:
    situacao = "guardado" if args.guardar else existente.situacao
    ocasiao_final: Ocasiao | None = existente.ocasiao if situacao == "guardado" else None
    if situacao == "guardado":
        ocasiao_final, msg_oc = _montar_ocasiao(args, existente, existente.card)
        if msg_oc:
            return _recusar(
                _DadosRecusa(
                    saida=2,
                    codigo="ocasiao-ausente",
                    onde="fila trocar lousa",
                    recebido=existente.chave,
                    regra="referencia:lousa · item guardado exige ocasião de voltar",
                    cura=msg_oc,
                    proximo="fila trocar lousa --help",
                )
            )
    agora = agora_iso()
    atualizado = ItemDeTrabalho(
        chave=existente.chave,
        cadeira=existente.cadeira,
        situacao=situacao,
        card=existente.card,
        turno=existente.turno,
        estagio=args.estagio if args.estagio is not None else existente.estagio,
        proxima_jogada=args.proxima_jogada if args.proxima_jogada is not None else existente.proxima_jogada,
        corpo=existente.corpo,
        chapeu=args.chapeu if args.chapeu is not None else existente.chapeu,
        ocasiao=ocasiao_final,
        guardado_em=(existente.guardado_em or agora) if situacao == "guardado" else None,
        atualizado_em=agora,
        versao=existente.versao,
        criterio_fecho=args.criterio_fecho if args.criterio_fecho is not None else existente.criterio_fecho,
        sinais_chao_movido=existente.sinais_chao_movido,
        ponteiros=existente.ponteiros,
        afirmacoes=existente.afirmacoes,
        sangria=existente.sangria,
    )
    try:
        gravado = lousa.gravar_trabalho(existente.cadeira, atualizado, versao_esperada=args.versao)
    except ConflitoDeVersao as erro:
        return _recusar_conflito_lousa(args.versao, existente.chave, erro)
    except Fora as erro:
        return _recusar_fora("fila trocar lousa", existente.chave, erro)
    _imprimir_item(gravado, como_json=bool(args.como_json))
    return 0


def _edicao_corpo_de_args(args: argparse.Namespace) -> EdicaoDeCorpo:
    anexar, substituir, depois = args.anexar, args.substituir, args.depois
    if args.stdin:
        texto_stdin = sys.stdin.read()
        if anexar is not None:
            anexar = texto_stdin
        elif substituir is not None:
            substituir = texto_stdin
        elif args.antes is not None:
            depois = texto_stdin
        else:
            substituir = texto_stdin
    return EdicaoDeCorpo(
        anexar=anexar,
        antes=args.antes,
        depois=depois,
        substituir=substituir,
        limpar=bool(args.limpar),
        todos=bool(args.todos),
    )


def _trocar_corpo(
    args: argparse.Namespace,
    existente: ItemDeTrabalho,
    lousa: LousaDeTrabalho,
) -> int:
    try:
        novo_corpo = editar_corpo(existente.corpo, _edicao_corpo_de_args(args))
        atualizado = ItemDeTrabalho(
            chave=existente.chave,
            cadeira=existente.cadeira,
            situacao=existente.situacao,
            card=existente.card,
            turno=existente.turno,
            estagio=existente.estagio,
            proxima_jogada=existente.proxima_jogada,
            corpo=novo_corpo,
            chapeu=existente.chapeu,
            ocasiao=existente.ocasiao,
            guardado_em=existente.guardado_em,
            atualizado_em=agora_iso(),
            versao=existente.versao,
            criterio_fecho=existente.criterio_fecho,
            sinais_chao_movido=existente.sinais_chao_movido,
            ponteiros=existente.ponteiros,
            afirmacoes=existente.afirmacoes,
            sangria=existente.sangria,
        )
        gravado = lousa.gravar_trabalho(existente.cadeira, atualizado, versao_esperada=args.versao)
    except ConflitoDeVersao as erro:
        return _recusar_conflito_lousa(args.versao, existente.chave, erro)
    except CorpoExcedido as erro:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="corpo-excedido",
                onde="fila trocar lousa",
                recebido=existente.chave,
                regra="referencia:lousa · corpo limitado a 1.500 tokens",
                cura=str(erro),
                proximo=f"fila ler lousa {existente.chave}",
            )
        )
    except ValueError as erro:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="forma-invalida",
                onde="fila trocar lousa",
                recebido=existente.chave,
                regra="edição do corpo exige exatamente uma operação válida",
                cura=str(erro),
                proximo="fila trocar lousa --help",
            )
        )
    except Fora as erro:
        return _recusar_fora("fila trocar lousa", existente.chave, erro)
    _imprimir_item(gravado, como_json=bool(args.como_json), com_corpo=True)
    return 0


def _trocar_afirmacao(
    args: argparse.Namespace,
    existente: ItemDeTrabalho,
    lousa: LousaDeTrabalho,
) -> int:
    if args.afirmar is not None and args.retratar is not None:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="combinacao-invalida",
                onde="fila trocar lousa",
                recebido="--afirmar + --retratar",
                regra="não combine --afirmar com --retratar na mesma chamada",
                cura="Envie --afirmar ou --retratar em chamadas separadas.",
                proximo="fila trocar lousa --help",
            )
        )
    correlacao = (os.environ.get("PF_SESSAO") or os.environ.get("PF_ORDEM_ID") or "").strip()
    eh_retrata = args.retratar is not None
    payload: dict[str, object] = {
        "assunto": args.assunto or "",
        "tipo": args.tipo,
        "enunciado": "" if eh_retrata else (args.afirmar or ""),
        "quem": existente.cadeira,
        "correlacao": correlacao,
        "sobre": existente.chave,
        "apoio": list(args.apoio or []),
        "etiqueta": list(args.etiqueta or []),
        "responde_a": args.retratar if eh_retrata else args.responde,
        "relacao": "retrata" if eh_retrata else args.relacao,
        "motivo": args.motivo,
    }
    try:
        atualizado, _ = lousa.registrar_afirmacao(
            existente.cadeira,
            existente.chave,
            payload,
            independente=bool(args.independente),
            versao_esperada=args.versao,
        )
    except SobreposicaoDeAfirmacao as erro:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="sobreposicao-de-afirmacao",
                onde="fila trocar lousa",
                recebido=erro.assunto,
                regra="referencia:lousa · substituição explícita sem acúmulo",
                cura=(
                    f"Assunto {erro.assunto!r} já possui afirmação vigente ({erro.vigente_id}); "
                    f"informe --relacao atualiza|corrige|retrata --responde {erro.vigente_id} ou --independente."
                ),
                proximo=(
                    f'fila trocar lousa {existente.chave} --afirmar "<enunciado>" '
                    f"--relacao atualiza --responde {erro.vigente_id}"
                ),
            )
        )
    except RevisaoInvalida as erro:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="revisao-invalida",
                onde="fila trocar lousa",
                recebido=str(args.responde or args.retratar or args.relacao or ""),
                regra="referencia:lousa · relação exige alvo e retratação não se revê",
                cura=str(erro),
                proximo=f"fila ler lousa {existente.chave} --historico",
            )
        )
    except ConflitoDeVersao as erro:
        return _recusar_conflito_lousa(args.versao, existente.chave, erro)
    except (KeyError, ValueError) as erro:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="forma-invalida",
                onde="fila trocar lousa",
                recebido=existente.chave,
                regra="afirmação inválida para o item da lousa",
                cura=str(erro),
                proximo="fila trocar lousa --help",
            )
        )
    except Fora as erro:
        return _recusar_fora("fila trocar lousa", existente.chave, erro)
    _imprimir_item(atualizado, como_json=bool(args.como_json), com_corpo=True)
    return 0


def _trocar_sangria(
    args: argparse.Namespace,
    existente: ItemDeTrabalho,
    lousa: LousaDeTrabalho,
) -> int:
    sangria, tokens_sangria, rec = _construir_sangria_de_args(
        args, onde="fila trocar lousa", chave_alvo=existente.chave
    )
    if rec is not None or sangria is None:
        return _recusar(rec) if rec is not None else 2
    atualizado = ItemDeTrabalho(
        chave=existente.chave,
        cadeira=existente.cadeira,
        situacao=existente.situacao,
        card=existente.card,
        turno=existente.turno,
        estagio=existente.estagio,
        proxima_jogada=sangria.proxima_jogada,
        corpo=existente.corpo,
        chapeu=existente.chapeu,
        ocasiao=existente.ocasiao,
        guardado_em=existente.guardado_em,
        atualizado_em=agora_iso(),
        versao=existente.versao,
        criterio_fecho=existente.criterio_fecho,
        sinais_chao_movido=existente.sinais_chao_movido,
        ponteiros=sangria.ponteiros_ativos,
        afirmacoes=existente.afirmacoes,
        sangria=sangria,
    )
    try:
        gravado = lousa.gravar_trabalho(existente.cadeira, atualizado, versao_esperada=args.versao)
    except ConflitoDeVersao as erro:
        return _recusar_conflito_lousa(args.versao, existente.chave, erro)
    except Fora as erro:
        return _recusar_fora("fila trocar lousa", existente.chave, erro)
    _imprimir_recibo_sangria(gravado, tokens_sangria, como_json=bool(args.como_json))
    return 0


def _lousa_trocar(argv: list[str]) -> int:
    args, rc = _parsear_subcomando(_parser_lousa_trocar(), "trocar", "lousa", argv)
    if args is None:
        return rc
    cadeira, rc_cad = _resolver_cadeira(args, "trocar")
    if cadeira is None:
        return rc_cad
    chave_alvo = _extrair_chave_alvo(args)
    if not chave_alvo:
        return recusar_uso(
            "fila",
            "trocar",
            DetalheRecusaUso(
                codigo="argumento-ausente",
                onde="fila trocar lousa",
                recebido="(ausente)",
                regra="fila trocar lousa exige a chave, --card ou --turno do item",
                cura="Informe a chave do item (ex.: `fila trocar lousa card:4756 --estagio ...`).",
                proximo="fila trocar lousa --help",
            ),
        )
    modo, rec_modo = _detectar_modo_trocar(args)
    if rec_modo is not None or modo is None:
        return _recusar(rec_modo) if rec_modo is not None else 2
    lousa = lousa_da_cadeira()
    try:
        existente = lousa.ler_trabalho(cadeira, chave_alvo)
    except Fora as erro:
        return _recusar_fora("fila trocar lousa", chave_alvo, erro)
    if existente is None:
        return _recusar_ausente_lousa("fila trocar lousa", chave_alvo, cadeira)
    if modo == "sangria":
        return _trocar_sangria(args, existente, lousa)
    if modo == "moldura":
        return _trocar_moldura(args, existente, lousa)
    if modo == "corpo":
        return _trocar_corpo(args, existente, lousa)
    return _trocar_afirmacao(args, existente, lousa)


def _deve_apagar_rascunhos_ao_encerrar(lousa: object, chave_alvo: str) -> bool:
    if not chave_alvo.startswith("card:"):
        return True
    cadeiras_fn = getattr(lousa, "cadeiras_com_trabalho", None)
    if callable(cadeiras_fn) and not cadeiras_fn(chave_alvo):
        return True
    card = chave_alvo.split(":", 1)[1].strip()
    if not card:
        return False
    estados = ler_estados_de_cards([card])
    return estado_eh_terminal(estados.get(card))


def _lousa_apagar(argv: list[str]) -> int:
    args, rc = _parsear_subcomando(_parser_lousa_base("fila apagar lousa"), "apagar", "lousa", argv)
    if args is None:
        return rc
    cadeira, rc_cad = _resolver_cadeira(args, "apagar")
    if cadeira is None:
        return rc_cad
    chave_alvo = _extrair_chave_alvo(args)
    if not chave_alvo:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="argumento-ausente",
                onde="fila apagar lousa",
                recebido="(ausente)",
                regra="fila apagar lousa exige a chave, --card ou --turno do item",
                cura="Informe a chave do item a encerrar (ex.: `fila apagar lousa card:4756`).",
                proximo="fila apagar lousa --help",
            )
        )
    lousa = lousa_da_cadeira()
    try:
        removido = lousa.apagar_trabalho(cadeira, chave_alvo)
        rascunhos_removidos = (
            lousa.apagar_rascunhos_trabalho(chave_alvo)
            if removido and _deve_apagar_rascunhos_ao_encerrar(lousa, chave_alvo)
            else 0
        )
    except CaminhoRecusado:
        rascunhos_removidos = 0
    except Fora as erro:
        return _recusar_fora("fila apagar lousa", chave_alvo, erro)
    if not removido:
        return _recusar_ausente_lousa("fila apagar lousa", chave_alvo, cadeira)
    if args.como_json:
        _escrever_json(
            {
                "ok": True,
                "chave": chave_alvo,
                "removido": True,
                "rascunhos_removidos": rascunhos_removidos,
            }
        )
    else:
        extra = f" ({rascunhos_removidos} rascunho(s) apagado(s))" if rascunhos_removidos else ""
        _escrever(f"{chave_alvo}: removido{extra}")
    return 0


def _recortar_linhas(conteudo: str, faixa: str | None) -> tuple[str, int, int, int]:
    linhas = conteudo.splitlines()
    total = len(linhas)
    if not faixa:
        return conteudo, (1 if total else 0), total, total
    texto = faixa.strip()
    if "-" not in texto:
        if not texto.isdigit() or int(texto) < 1:
            raise ValueError(f"faixa de linhas inválida: {faixa!r}")
        ini = fim = int(texto)
    else:
        p_ini, p_fim = texto.split("-", 1)
        if (p_ini and not p_ini.isdigit()) or (p_fim and not p_fim.isdigit()) or (not p_ini and not p_fim):
            raise ValueError(f"faixa de linhas inválida: {faixa!r}")
        ini = int(p_ini) if p_ini else 1
        fim = int(p_fim) if p_fim else total
        if ini < 1 or (p_fim and fim < ini):
            raise ValueError(f"faixa de linhas inválida: {faixa!r}")
    recorte = linhas[ini - 1 : fim]
    fim_efetivo = min(fim, total) if recorte else 0
    ini_efetivo = ini if recorte else 0
    return "\n".join(recorte), ini_efetivo, fim_efetivo, total


def _normalizar_par_rascunho(trabalho: str, nome: str, onde: str) -> tuple[str, str, int]:
    try:
        return normalizar_trabalho_rascunho(trabalho), validar_nome_rascunho(nome), 0
    except CaminhoRecusado as exc:
        return "", "", _recusar(
            _DadosRecusa(
                saida=2,
                codigo="caminho-recusado",
                onde=onde,
                recebido=f"{trabalho} {nome}",
                regra="referencia:lousa · trabalho e nome não aceitam caminho físico",
                cura=f"{exc}; informe <trabalho> <nome> lógicos sem caminho físico.",
                proximo=f"{onde} --help",
            )
        )


def _rascunho_ler(argv: list[str]) -> int:
    parser = _ParserLousa(prog="fila ler rascunho", add_help=False)
    parser.add_argument("trabalho")
    parser.add_argument("nome")
    parser.add_argument("--linhas", dest="linhas")
    parser.add_argument("--json", dest="como_json", action="store_true")
    args, rc = _parsear_subcomando(parser, "ler", "rascunho", argv)
    if args is None:
        return rc
    trab_norm, nome_norm, rc_norm = _normalizar_par_rascunho(args.trabalho, args.nome, "fila ler rascunho")
    if rc_norm:
        return rc_norm
    try:
        rasc = lousa_da_cadeira().ler_rascunho(trab_norm, nome_norm)
    except Fora as exc:
        return _recusar_fora("fila ler rascunho", f"{trab_norm}/{nome_norm}", exc)
    if rasc is None:
        return _recusar(
            _DadosRecusa(
                saida=1,
                codigo="rascunho-inexistente",
                onde="fila ler rascunho",
                recebido=f"{trab_norm}/{nome_norm}",
                regra="rascunho não encontrado na memória de trabalho",
                cura=f"Rascunho {trab_norm}/{nome_norm} não encontrado.",
                proximo=f"fila listar rascunho {trab_norm}",
            )
        )
    try:
        texto, ini, fim, total = _recortar_linhas(rasc.conteudo, args.linhas)
    except ValueError as exc:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="faixa-invalida",
                onde="fila ler rascunho",
                recebido=args.linhas or "",
                regra="faixa de linhas deve seguir N, N-M, N- ou -N",
                cura=str(exc),
                proximo=f"fila ler rascunho {trab_norm} {nome_norm}",
            )
        )
    if args.como_json:
        _escrever_json(
            {
                "chave": rasc.chave,
                "trabalho": rasc.trabalho,
                "nome": rasc.nome,
                "versao": rasc.versao,
                "autor_cadeira": rasc.autor_cadeira,
                "autor_sessao": rasc.autor_sessao,
                "linhas": [ini, fim],
                "linhas_total": total,
                "conteudo": texto,
            }
        )
    else:
        _escrever(
            f"{rasc.trabalho} · {rasc.nome} · versão {rasc.versao} · "
            f"autor {rasc.autor_cadeira} ({rasc.autor_sessao}) · linhas {ini}-{fim} de {total}"
        )
        if texto:
            _escrever(texto)
    return 0


def _rascunho_listar(argv: list[str]) -> int:
    parser = _ParserLousa(prog="fila listar rascunho", add_help=False)
    parser.add_argument("trabalho", nargs="?")
    parser.add_argument("--json", dest="como_json", action="store_true")
    args, rc = _parsear_subcomando(parser, "listar", "rascunho", argv)
    if args is None:
        return rc
    trab_norm: str | None = None
    if args.trabalho is not None:
        try:
            trab_norm = normalizar_trabalho_rascunho(args.trabalho)
        except CaminhoRecusado as exc:
            return _recusar(
                _DadosRecusa(
                    saida=2,
                    codigo="caminho-recusado",
                    onde="fila listar rascunho",
                    recebido=args.trabalho,
                    regra="referencia:lousa · trabalho não aceita caminho físico",
                    cura=f"{exc}; informe <trabalho> lógico sem caminho físico.",
                    proximo="fila listar rascunho --help",
                )
            )
    try:
        itens = sanear_rascunhos_abertos(lousa_da_cadeira(), trabalho=trab_norm)
    except Fora as exc:
        return _recusar_fora("fila listar rascunho", trab_norm or "*", exc)
    if args.como_json:
        _escrever_json({"total": len(itens), "rascunhos": [r.como_dict(incluir_conteudo=False) for r in itens]})
    elif not itens:
        _escrever("0 rascunhos")
    else:
        _escrever(f"{len(itens)} rascunho(s)")
        for r in itens:
            _escrever(f"{r.chave} · versão {r.versao} · autor {r.autor_cadeira} · {r.atualizado_em}")
    return 0


def _gravar_rascunho_com_forma(
    forma: str,
    args: argparse.Namespace,
    trab_norm: str,
    nome_norm: str,
    versao: str | None,
) -> int:
    onde = f"fila {forma} rascunho"
    conteudo = "" if sys.stdin is None else sys.stdin.read()
    if not conteudo.strip():
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="conteudo-vazio",
                onde=onde,
                recebido="(stdin vazio)",
                regra="conteúdo do rascunho vem pela entrada padrão e não pode ser vazio",
                cura="Envie o texto do rascunho pela entrada padrão.",
                proximo=f"{onde} {trab_norm} {nome_norm}",
            )
        )
    autor_cadeira = (
        getattr(args, "cadeira", None) or os.environ.get("PF_CADEIRA") or os.environ.get("PF_SUJEITO") or "sessao"
    ).strip()
    autor_sessao = (os.environ.get("PF_SESSAO") or "-").strip()
    try:
        res = lousa_da_cadeira().gravar_rascunho(
            trab_norm,
            nome_norm,
            conteudo,
            autor_cadeira=autor_cadeira,
            autor_sessao=autor_sessao,
            versao=versao,
            pedido=args.pedido,
        )
    except RascunhoExcedido as exc:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="rascunho-excedido",
                onde=onde,
                recebido=f"{trab_norm}/{nome_norm}",
                regra="referencia:lousa · rascunho limitado a 256 KiB",
                cura=str(exc),
                proximo=f"{onde} --help",
            )
        )
    except ConflitoDeVersao as exc:
        if forma == "criar":
            cod, regra = "rascunho-existente", "referencia:ato · criar recusa rascunho já existente"
        elif exc.versao_atual is None:
            cod, regra = "rascunho-inexistente", "referencia:ato · trocar exige rascunho já existente"
        else:
            cod, regra = "conflito-de-versao", "referencia:ato · versão otimista divergente"
        return _recusar(
            _DadosRecusa(
                saida=1,
                codigo=cod,
                onde=onde,
                recebido=versao or f"{trab_norm}/{nome_norm}",
                regra=regra,
                cura=str(exc),
                proximo=f"fila ler rascunho {trab_norm} {nome_norm}",
            )
        )
    except PedidoDivergente as exc:
        return _recusar(
            _DadosRecusa(
                saida=1,
                codigo="pedido-divergente",
                onde=onde,
                recebido=args.pedido or "",
                regra="referencia:ato · mesmo --pedido exige mesmo conteúdo SHA-256",
                cura=str(exc),
                proximo=f"fila ler rascunho {trab_norm} {nome_norm}",
            )
        )
    except Fora as exc:
        return _recusar_fora(onde, f"{trab_norm}/{nome_norm}", exc)
    r = res.rascunho
    status = "já gravado" if res.ja_gravado else ("criado" if res.criado else "atualizado")
    if args.como_json:
        _escrever_json(
            {
                "chave": r.chave,
                "trabalho": r.trabalho,
                "nome": r.nome,
                "versao": r.versao,
                "autor_cadeira": r.autor_cadeira,
                "autor_sessao": r.autor_sessao,
                "status": status,
                "ja_gravado": res.ja_gravado,
                "atualizado_em": r.atualizado_em,
            }
        )
    else:
        _escrever(f"{r.chave} · versão {r.versao} · autor {r.autor_cadeira} ({r.autor_sessao}) · {status}")
    return 0


def _rascunho_criar(argv: list[str]) -> int:
    parser = _ParserLousa(prog="fila criar rascunho", add_help=False)
    parser.add_argument("trabalho")
    parser.add_argument("nome")
    parser.add_argument("--pedido", dest="pedido")
    parser.add_argument("--cadeira", "--eu", dest="cadeira")
    parser.add_argument("--sessao-id", dest="sessao_id")
    parser.add_argument("--json", dest="como_json", action="store_true")
    args, rc = _parsear_subcomando(parser, "criar", "rascunho", argv)
    if args is None:
        return rc
    trab_norm, nome_norm, rc_norm = _normalizar_par_rascunho(args.trabalho, args.nome, "fila criar rascunho")
    if rc_norm:
        return rc_norm
    return _gravar_rascunho_com_forma("criar", args, trab_norm, nome_norm, versao=None)


def _rascunho_trocar(argv: list[str]) -> int:
    parser = _ParserLousa(prog="fila trocar rascunho", add_help=False)
    parser.add_argument("trabalho")
    parser.add_argument("nome")
    parser.add_argument("--versao", dest="versao")
    parser.add_argument("--pedido", dest="pedido")
    parser.add_argument("--cadeira", "--eu", dest="cadeira")
    parser.add_argument("--sessao-id", dest="sessao_id")
    parser.add_argument("--json", dest="como_json", action="store_true")
    args, rc = _parsear_subcomando(parser, "trocar", "rascunho", argv)
    if args is None:
        return rc
    trab_norm, nome_norm, rc_norm = _normalizar_par_rascunho(args.trabalho, args.nome, "fila trocar rascunho")
    if rc_norm:
        return rc_norm
    if not args.versao:
        return _recusar_versao_rascunho("fila trocar rascunho", trab_norm, nome_norm)
    return _gravar_rascunho_com_forma("trocar", args, trab_norm, nome_norm, versao=args.versao)


def _rascunho_apagar(argv: list[str]) -> int:
    parser = _ParserLousa(prog="fila apagar rascunho", add_help=False)
    parser.add_argument("trabalho")
    parser.add_argument("nome")
    parser.add_argument("--versao", dest="versao")
    parser.add_argument("--json", dest="como_json", action="store_true")
    args, rc = _parsear_subcomando(parser, "apagar", "rascunho", argv)
    if args is None:
        return rc
    trab_norm, nome_norm, rc_norm = _normalizar_par_rascunho(args.trabalho, args.nome, "fila apagar rascunho")
    if rc_norm:
        return rc_norm
    if not args.versao:
        return _recusar_versao_rascunho("fila apagar rascunho", trab_norm, nome_norm)
    try:
        lousa_da_cadeira().apagar_rascunho(trab_norm, nome_norm, versao=args.versao)
    except RascunhoInexistente as exc:
        return _recusar(
            _DadosRecusa(
                saida=1,
                codigo="rascunho-inexistente",
                onde="fila apagar rascunho",
                recebido=f"{trab_norm}/{nome_norm}",
                regra="rascunho não encontrado na memória de trabalho",
                cura=str(exc),
                proximo=f"fila ler rascunho {trab_norm} {nome_norm}",
            )
        )
    except ConflitoDeVersao as exc:
        return _recusar(
            _DadosRecusa(
                saida=1,
                codigo="conflito-de-versao",
                onde="fila apagar rascunho",
                recebido=args.versao,
                regra="referencia:ato · versão otimista divergente ao apagar",
                cura=str(exc),
                proximo=f"fila ler rascunho {trab_norm} {nome_norm}",
            )
        )
    except Fora as exc:
        return _recusar_fora("fila apagar rascunho", f"{trab_norm}/{nome_norm}", exc)
    if args.como_json:
        _escrever_json({"ok": True, "chave": f"{trab_norm}/{nome_norm}", "removido": True})
    else:
        _escrever(f"{trab_norm}/{nome_norm}: apagado")
    return 0


_DESPACHO_LOUSA = {
    ("ler", "lousa"): _lousa_ler,
    ("listar", "lousa"): _lousa_listar,
    ("criar", "lousa"): _lousa_criar,
    ("trocar", "lousa"): _lousa_trocar,
    ("apagar", "lousa"): _lousa_apagar,
    ("ler", "rascunho"): _rascunho_ler,
    ("listar", "rascunho"): _rascunho_listar,
    ("criar", "rascunho"): _rascunho_criar,
    ("trocar", "rascunho"): _rascunho_trocar,
    ("apagar", "rascunho"): _rascunho_apagar,
}


def executar_forma_lousa(forma: str, argv: list[str]) -> int:
    """Despacha uma forma do catálogo (`ler`, `listar`, `criar`, `trocar`, `apagar`) sobre `lousa` ou `rascunho`."""
    if not argv:
        return recusar_uso(
            "fila",
            forma,
            DetalheRecusaUso(
                codigo="classe-ausente",
                onde=f"fila {forma}",
                recebido="(ausente)",
                regra=f"fila {forma} exige a classe alvo: lousa ou rascunho",
                cura=f"Informe a classe alvo: `fila {forma} lousa` ou `fila {forma} rascunho`.",
                proximo=f"fila {forma} --help",
            ),
        )
    classe, resto = argv[0], argv[1:]
    if classe.startswith("-"):
        return recusar_flag("fila", forma, classe)
    tratador = _DESPACHO_LOUSA.get((forma, classe))
    if tratador is None:
        return recusar_uso(
            "fila",
            forma,
            DetalheRecusaUso(
                codigo="classe-invalida",
                onde=f"fila {forma}",
                recebido=classe,
                regra=f"fila {forma} aceita apenas as classes lousa e rascunho",
                cura=f"Use `fila {forma} lousa` ou `fila {forma} rascunho`.",
                proximo=f"fila {forma} --help",
            ),
        )
    return tratador(resto)
