"""Atos de escrita e leitura da lousa servidos pelo verbo `expediente` (#4997, #5028).

Implementa `anotar` (cria ou atualiza moldura, corpo, afirmação ou sangria), `riscar`
(encerra o item) e a leitura da lousa (`ler_lousa` e `ler_item`) por cadeira informada
ou pela sessão, operando exclusivamente no Valkey da cadeira (`lousa_da_cadeira()`).
A leitura da lousa por `--cadeira` não exige sessão aberta; nenhum ato aqui abre,
remonta ou encerra sessão.

Nasce como cópia adaptada da camada de linha de comando de `bin/_fila/lousa.py`; a regra
de domínio (item, sangria, afirmação, tetos) segue em `lib/cliente_io/lousa.py`. A cópia
da fila se reduz a recusa em #5002.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

_REPO_REAL = Path(__file__).resolve().parents[2]
_LIB_DIR = str(_REPO_REAL / "lib")
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

from cliente_io.lousa import (  # noqa: E402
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
    sanear_itens_da_lousa,
    validar_teto_corpo,
    validar_teto_sangria,
)
from cliente_io.recusa import Recusa, escrever_lista  # noqa: E402
from tokenizador import medir_tokens  # noqa: E402

ATOS_LOUSA = ("anotar", "riscar")
_MODOS = ("moldura", "corpo", "afirmacao", "sangria")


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
            regra="verbo:expediente · Valkey da cadeira indisponível",
            cura=str(erro),
            proximo="ops listar instancia",
        )
    )


def _recusar_conflito_lousa(recebido: str | None, chave: str, erro: Exception) -> int:
    return _recusar(
        _DadosRecusa(
            saida=1,
            codigo="conflito-de-versao",
            onde="expediente anotar",
            recebido=recebido or "(ausente)",
            regra="escrita otimista por versão na lousa",
            cura=f"{erro}; releia com `expediente ler {chave}`.",
            proximo=f"expediente ler {chave}",
        )
    )


def _recusar_ausente_lousa(onde: str, chave: str, cadeira: str) -> int:
    return _recusar(
        _DadosRecusa(
            saida=1,
            codigo="item-inexistente",
            onde=onde,
            recebido=chave,
            regra=f"O item de trabalho pedido não está na lousa da cadeira '{cadeira}'.",
            cura=f"Item {chave} não encontrado na lousa de {cadeira}; confira a chave na pauta de `expediente ler`.",
            proximo="expediente ler",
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


def _parsear(
    parser: argparse.ArgumentParser,
    ato: str,
    argv: list[str],
) -> tuple[argparse.Namespace | None, int]:
    onde = f"expediente {ato}"
    prox = f"expediente {ato} --help"
    flag_desc = _recusar_flag_desconhecida(parser, argv)
    if flag_desc is not None:
        return None, _recusar(
            _DadosRecusa(
                saida=2,
                codigo="flag-desconhecida",
                onde=onde,
                recebido=flag_desc,
                regra=f"O ato `{onde}` só aceita as opções declaradas na sua sinopse.",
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


def chave_do_alvo(
    *,
    alvo: str | None = None,
    card: str | None = None,
    turno: str | None = None,
    chave: str | None = None,
) -> str:
    """Normaliza a chave do item a partir do posicional ou de --card, --turno ou --chave."""
    if chave:
        return _normalizar_chave(chave)
    card_norm = normalizar_card(card)
    turno_norm = (turno or "").strip()
    if card_norm or turno_norm:
        return chave_item_trabalho(card=card_norm, turno=turno_norm or None)
    if alvo:
        return _normalizar_chave(alvo)
    return ""


def _extrair_chave_alvo(args: argparse.Namespace) -> str:
    return chave_do_alvo(
        alvo=getattr(args, "alvo", None),
        card=getattr(args, "card", None),
        turno=getattr(args, "turno", None),
        chave=getattr(args, "chave", None),
    )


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


def _formatar_item(
    item: ItemDeTrabalho,
    *,
    com_corpo: bool = False,
    com_historico: bool = False,
) -> str:
    linha = _formatar_cabecalho_item(item)
    if not com_corpo:
        return linha
    blocos = [linha]
    blocos.append(f"---\n{item.corpo}" if item.corpo else "(corpo vazio)")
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


# ---------------------------------------------------------------- ler item


def ler_lousa(
    *,
    cadeira: str,
    chave: str | None = None,
    situacao: str | None = None,
    com_historico: bool = False,
    como_json: bool = False,
) -> int:
    """Devolve os itens ou um item da lousa da cadeira informada, sem exigir sessão aberta."""
    try:
        itens, _ = sanear_itens_da_lousa(
            cadeira,
            lousa_da_cadeira(),
            situacao=None if chave else situacao,
        )
    except Fora as erro:
        return _recusar_fora("expediente ler", chave or cadeira, erro)
    if chave:
        item = next((i for i in itens if i.chave == chave), None)
        if item is None:
            return _recusar_ausente_lousa("expediente ler", chave, cadeira)
        _imprimir_item(item, como_json=como_json, com_corpo=True, com_historico=com_historico)
        return 0
    if como_json:
        _escrever_json([_item_para_json(i, com_historico=com_historico) for i in itens])
    elif not itens:
        _escrever("lousa vazia")
    else:
        for item in itens:
            _escrever(_formatar_item(item, com_corpo=True, com_historico=com_historico))
    return 0


def ler_item(*, cadeira: str, chave: str, com_historico: bool, como_json: bool) -> int:
    """Devolve um item da lousa da cadeira com corpo e afirmações, sem alterar sessão nem lousa."""
    return ler_lousa(
        cadeira=cadeira, chave=chave, com_historico=com_historico, como_json=como_json
    )


# ---------------------------------------------------------------- parsers


def _parser_base(prog: str) -> _ParserLousa:
    parser = _ParserLousa(prog=prog, add_help=False)
    parser.add_argument("alvo", nargs="?")
    parser.add_argument("--card", dest="card")
    parser.add_argument("--turno", dest="turno")
    parser.add_argument("--chave", dest="chave")
    parser.add_argument("--sessao-id", dest="sessao_id")
    parser.add_argument("--json", dest="como_json", action="store_true")
    return parser


def _parser_anotar() -> _ParserLousa:
    parser = _parser_base("expediente anotar")
    # moldura
    parser.add_argument("--estagio", dest="estagio")
    parser.add_argument("--proxima-jogada", dest="proxima_jogada")
    parser.add_argument("--criterio-fecho", dest="criterio_fecho")
    parser.add_argument("--chapeu", dest="chapeu")
    parser.add_argument("--guardar", action="store_true")
    parser.add_argument("--ocasiao-card", dest="ocasiao_card")
    parser.add_argument("--ocasiao-pedido", dest="ocasiao_pedido")
    parser.add_argument("--ocasiao-chapeu", dest="ocasiao_chapeu")
    parser.add_argument("--estado-card", dest="estado_card")
    # sangria
    parser.add_argument("--sangria", dest="sangria", action="store_true")
    parser.add_argument("--sangria-json", dest="sangria_json")
    parser.add_argument("--foco", dest="sangria_foco")
    parser.add_argument("--decisao", dest="sangria_decisoes", action="append", default=[])
    parser.add_argument("--descartado", dest="sangria_descartados", action="append", default=[])
    parser.add_argument("--ponteiro", dest="sangria_ponteiros", action="append", default=[])
    # corpo
    parser.add_argument("--corpo", dest="corpo")
    parser.add_argument("--anexar", "--acrescentar", dest="anexar")
    parser.add_argument("--antes", dest="antes")
    parser.add_argument("--depois", dest="depois")
    parser.add_argument("--todos", action="store_true")
    parser.add_argument("--substituir", dest="substituir")
    parser.add_argument("--limpar", action="store_true")
    parser.add_argument("--stdin", action="store_true")
    # afirmação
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
    # concorrência
    parser.add_argument("--versao", dest="versao")
    return parser


# ---------------------------------------------------------------- modos de anotar


def _tem_flags_sangria(args: argparse.Namespace) -> bool:
    return any(
        (
            bool(args.sangria),
            args.sangria_json is not None,
            args.sangria_foco is not None,
            bool(args.sangria_decisoes),
            bool(args.sangria_descartados),
            bool(args.sangria_ponteiros),
        )
    )


def _modos_pedidos(args: argparse.Namespace) -> list[str]:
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
            args.corpo is not None,
            args.anexar is not None,
            args.antes is not None,
            args.substituir is not None,
            bool(args.limpar),
            bool(args.stdin),
        )
    )
    tem_afirmacao = any(x is not None for x in (args.afirmar, args.retratar, args.relacao, args.responde))
    marcas = {"moldura": tem_moldura, "corpo": tem_corpo, "afirmacao": tem_afirmacao, "sangria": tem_sangria}
    return [m for m in _MODOS if marcas[m]]


def _recusa_sem_alteracao() -> _DadosRecusa:
    return _DadosRecusa(
        saida=2,
        codigo="argumento-ausente",
        onde="expediente anotar",
        recebido="(sem alteração)",
        regra="expediente anotar exige moldura, corpo, afirmação ou sangria",
        cura="Informe ao menos uma alteração de moldura, corpo, afirmação ou sangria.",
        proximo="expediente anotar --help",
    )


def _recusa_mistura() -> _DadosRecusa:
    return _DadosRecusa(
        saida=2,
        codigo="combinacao-invalida",
        onde="expediente anotar",
        recebido="moldura/corpo/afirmacao/sangria",
        regra="referencia:lousa · em item que já está na lousa, anotar altera um modo por chamada",
        cura="Altere apenas a moldura, apenas o corpo, apenas uma afirmação ou apenas a sangria por chamada.",
        proximo="expediente anotar --help",
    )


# ---------------------------------------------------------------- sangria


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


def _ler_payload_sangria_bruto(
    args: argparse.Namespace, chave_alvo: str
) -> tuple[dict[str, object] | None, _DadosRecusa | None]:
    onde = "expediente anotar"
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


def _construir_sangria(
    args: argparse.Namespace,
    *,
    chave_alvo: str,
    sessao_id: str,
) -> tuple[SangriaDeContexto | None, int, _DadosRecusa | None]:
    onde = "expediente anotar"
    payload, rec_bruto = _ler_payload_sangria_bruto(args, chave_alvo)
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
    # A sessão aberta é a dona da sangria: o recibo vale para o descanso desta sessão.
    payload["sessao_id"] = (sessao_id or "").strip() or None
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


# ---------------------------------------------------------------- anotar: item novo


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


def _recusa_so_em_item_existente(chave_alvo: str, o_que: str) -> _DadosRecusa:
    return _DadosRecusa(
        saida=1,
        codigo="item-inexistente",
        onde="expediente anotar",
        recebido=chave_alvo,
        regra=f"{o_que} só vale em item que já está na lousa da cadeira da sessão.",
        cura=f"O item {chave_alvo} ainda não está na lousa; anote-o primeiro com moldura ou corpo e repita.",
        proximo="expediente ler",
    )


def _corpo_inicial(args: argparse.Namespace) -> str:
    if args.stdin:
        return sys.stdin.read()
    for valor in (args.corpo, args.substituir, args.anexar):
        if valor is not None:
            return valor
    return ""


def _construir_item_novo(
    args: argparse.Namespace,
    cadeira: str,
    chave_alvo: str,
    *,
    sangria: SangriaDeContexto | None,
) -> tuple[ItemDeTrabalho | None, _DadosRecusa | None]:
    card_final = normalizar_card(args.card) if args.card else (
        normalizar_card(chave_alvo.split(":", 1)[1]) if chave_alvo.startswith("card:") else None
    )
    turno_final: str | None = None
    if args.turno:
        turno_final = args.turno.strip()
    elif chave_alvo.startswith("turno:"):
        turno_final = chave_alvo.split(":", 1)[1].strip() or None
    corpo_final = _corpo_inicial(args)
    situacao = "guardado" if args.guardar else "em_curso"
    ocasiao_final: Ocasiao | None = None
    if situacao == "guardado":
        ocasiao_final, msg_oc = _montar_ocasiao(args, None, card_final)
        if msg_oc:
            return None, _DadosRecusa(
                saida=2,
                codigo="ocasiao-ausente",
                onde="expediente anotar",
                recebido=chave_alvo,
                regra="referencia:lousa · item guardado exige ocasião de voltar",
                cura=msg_oc,
                proximo="expediente anotar --help",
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
            onde="expediente anotar",
            recebido=chave_alvo,
            regra=f"referencia:lousa · teto de {TETO_CORPO_TOKENS} tokens no corpo",
            cura=str(erro),
            proximo="expediente anotar --help",
        )
    except (OcasiaoAusente, ValueError) as erro:
        return None, _DadosRecusa(
            saida=2,
            codigo="forma-invalida",
            onde="expediente anotar",
            recebido=chave_alvo,
            regra="referencia:lousa · campos obrigatórios do item",
            cura=str(erro),
            proximo="expediente anotar --help",
        )
    return item, None


def _anotar_novo(
    args: argparse.Namespace,
    *,
    cadeira: str,
    chave_alvo: str,
    sessao_id: str,
    modos: Sequence[str],
    lousa: LousaDeTrabalho,
) -> int:
    if "afirmacao" in modos:
        return _recusar(_recusa_so_em_item_existente(chave_alvo, "Afirmação"))
    if any((args.antes is not None, args.depois is not None, bool(args.limpar), bool(args.todos))):
        return _recusar(_recusa_so_em_item_existente(chave_alvo, "Edição relativa de corpo (--antes, --depois, --limpar, --todos)"))
    if args.versao is not None:
        return _recusar(_recusa_so_em_item_existente(chave_alvo, "Escrita com --versao esperada"))
    sangria_obj: SangriaDeContexto | None = None
    tokens_sangria = 0
    if "sangria" in modos:
        sangria_obj, tokens_sangria, rec_s = _construir_sangria(args, chave_alvo=chave_alvo, sessao_id=sessao_id)
        if rec_s is not None:
            return _recusar(rec_s)
    item, rec = _construir_item_novo(args, cadeira, chave_alvo, sangria=sangria_obj)
    if rec is not None or item is None:
        return _recusar(rec) if rec is not None else 2
    try:
        gravado = lousa.gravar_trabalho(cadeira, item)
    except Fora as erro:
        return _recusar_fora("expediente anotar", chave_alvo, erro)
    if sangria_obj is not None:
        _imprimir_recibo_sangria(gravado, tokens_sangria, como_json=bool(args.como_json))
    else:
        _imprimir_item(gravado, como_json=bool(args.como_json), com_corpo=bool(item.corpo))
    return 0


# ---------------------------------------------------------------- anotar: item existente


def _copiar_item(existente: ItemDeTrabalho, **mudancas: object) -> ItemDeTrabalho:
    base: dict[str, object] = {
        "chave": existente.chave,
        "cadeira": existente.cadeira,
        "situacao": existente.situacao,
        "card": existente.card,
        "turno": existente.turno,
        "estagio": existente.estagio,
        "proxima_jogada": existente.proxima_jogada,
        "corpo": existente.corpo,
        "chapeu": existente.chapeu,
        "ocasiao": existente.ocasiao,
        "guardado_em": existente.guardado_em,
        "atualizado_em": agora_iso(),
        "versao": existente.versao,
        "criterio_fecho": existente.criterio_fecho,
        "sinais_chao_movido": existente.sinais_chao_movido,
        "ponteiros": existente.ponteiros,
        "afirmacoes": existente.afirmacoes,
        "sangria": existente.sangria,
    }
    base.update(mudancas)
    return ItemDeTrabalho(**base)  # type: ignore[arg-type]


def _anotar_moldura(args: argparse.Namespace, existente: ItemDeTrabalho, lousa: LousaDeTrabalho) -> int:
    situacao = "guardado" if args.guardar else existente.situacao
    ocasiao_final: Ocasiao | None = existente.ocasiao if situacao == "guardado" else None
    if situacao == "guardado":
        ocasiao_final, msg_oc = _montar_ocasiao(args, existente, existente.card)
        if msg_oc:
            return _recusar(
                _DadosRecusa(
                    saida=2,
                    codigo="ocasiao-ausente",
                    onde="expediente anotar",
                    recebido=existente.chave,
                    regra="referencia:lousa · item guardado exige ocasião de voltar",
                    cura=msg_oc,
                    proximo="expediente anotar --help",
                )
            )
    agora = agora_iso()
    atualizado = _copiar_item(
        existente,
        situacao=situacao,
        estagio=args.estagio if args.estagio is not None else existente.estagio,
        proxima_jogada=args.proxima_jogada if args.proxima_jogada is not None else existente.proxima_jogada,
        chapeu=args.chapeu if args.chapeu is not None else existente.chapeu,
        ocasiao=ocasiao_final,
        guardado_em=(existente.guardado_em or agora) if situacao == "guardado" else None,
        atualizado_em=agora,
        criterio_fecho=args.criterio_fecho if args.criterio_fecho is not None else existente.criterio_fecho,
    )
    try:
        gravado = lousa.gravar_trabalho(existente.cadeira, atualizado, versao_esperada=args.versao)
    except ConflitoDeVersao as erro:
        return _recusar_conflito_lousa(args.versao, existente.chave, erro)
    except Fora as erro:
        return _recusar_fora("expediente anotar", existente.chave, erro)
    _imprimir_item(gravado, como_json=bool(args.como_json))
    return 0


def _edicao_corpo_de_args(args: argparse.Namespace) -> EdicaoDeCorpo:
    anexar, depois = args.anexar, args.depois
    substituir = args.substituir if args.substituir is not None else args.corpo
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


def _anotar_corpo(args: argparse.Namespace, existente: ItemDeTrabalho, lousa: LousaDeTrabalho) -> int:
    if args.corpo is not None and args.substituir is not None:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="combinacao-invalida",
                onde="expediente anotar",
                recebido="--corpo + --substituir",
                regra="em item que já está na lousa, --corpo substitui o corpo inteiro como --substituir",
                cura="Use só --corpo ou só --substituir.",
                proximo="expediente anotar --help",
            )
        )
    try:
        novo_corpo = editar_corpo(existente.corpo, _edicao_corpo_de_args(args))
        atualizado = _copiar_item(existente, corpo=novo_corpo)
        gravado = lousa.gravar_trabalho(existente.cadeira, atualizado, versao_esperada=args.versao)
    except ConflitoDeVersao as erro:
        return _recusar_conflito_lousa(args.versao, existente.chave, erro)
    except CorpoExcedido as erro:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="corpo-excedido",
                onde="expediente anotar",
                recebido=existente.chave,
                regra=f"referencia:lousa · corpo limitado a {TETO_CORPO_TOKENS} tokens",
                cura=str(erro),
                proximo=f"expediente ler {existente.chave}",
            )
        )
    except ValueError as erro:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="forma-invalida",
                onde="expediente anotar",
                recebido=existente.chave,
                regra="edição do corpo exige exatamente uma operação válida",
                cura=str(erro),
                proximo="expediente anotar --help",
            )
        )
    except Fora as erro:
        return _recusar_fora("expediente anotar", existente.chave, erro)
    _imprimir_item(gravado, como_json=bool(args.como_json), com_corpo=True)
    return 0


def _anotar_afirmacao(
    args: argparse.Namespace,
    existente: ItemDeTrabalho,
    lousa: LousaDeTrabalho,
    *,
    sessao_id: str,
) -> int:
    if args.afirmar is not None and args.retratar is not None:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="combinacao-invalida",
                onde="expediente anotar",
                recebido="--afirmar + --retratar",
                regra="não combine --afirmar com --retratar na mesma chamada",
                cura="Envie --afirmar ou --retratar em chamadas separadas.",
                proximo="expediente anotar --help",
            )
        )
    eh_retrata = args.retratar is not None
    payload: dict[str, object] = {
        "assunto": args.assunto or "",
        "tipo": args.tipo,
        "enunciado": "" if eh_retrata else (args.afirmar or ""),
        "quem": existente.cadeira,
        "correlacao": sessao_id,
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
                onde="expediente anotar",
                recebido=erro.assunto,
                regra="referencia:lousa · substituição explícita sem acúmulo",
                cura=(
                    f"Assunto {erro.assunto!r} já possui afirmação vigente ({erro.vigente_id}); "
                    f"informe --relacao atualiza|corrige|retrata --responde {erro.vigente_id} ou --independente."
                ),
                proximo=(
                    f'expediente anotar {existente.chave} --afirmar "<enunciado>" '
                    f"--relacao atualiza --responde {erro.vigente_id}"
                ),
            )
        )
    except RevisaoInvalida as erro:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="revisao-invalida",
                onde="expediente anotar",
                recebido=str(args.responde or args.retratar or args.relacao or ""),
                regra="referencia:lousa · relação exige alvo e retratação não se revê",
                cura=str(erro),
                proximo=f"expediente ler {existente.chave} --historico",
            )
        )
    except ConflitoDeVersao as erro:
        return _recusar_conflito_lousa(args.versao, existente.chave, erro)
    except (KeyError, ValueError) as erro:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="forma-invalida",
                onde="expediente anotar",
                recebido=existente.chave,
                regra="afirmação inválida para o item da lousa",
                cura=str(erro),
                proximo="expediente anotar --help",
            )
        )
    except Fora as erro:
        return _recusar_fora("expediente anotar", existente.chave, erro)
    _imprimir_item(atualizado, como_json=bool(args.como_json), com_corpo=True)
    return 0


def _anotar_sangria(
    args: argparse.Namespace,
    existente: ItemDeTrabalho,
    lousa: LousaDeTrabalho,
    *,
    sessao_id: str,
) -> int:
    sangria, tokens_sangria, rec = _construir_sangria(args, chave_alvo=existente.chave, sessao_id=sessao_id)
    if rec is not None or sangria is None:
        return _recusar(rec) if rec is not None else 2
    atualizado = _copiar_item(
        existente,
        proxima_jogada=sangria.proxima_jogada,
        ponteiros=sangria.ponteiros_ativos,
        sangria=sangria,
    )
    try:
        gravado = lousa.gravar_trabalho(existente.cadeira, atualizado, versao_esperada=args.versao)
    except ConflitoDeVersao as erro:
        return _recusar_conflito_lousa(args.versao, existente.chave, erro)
    except Fora as erro:
        return _recusar_fora("expediente anotar", existente.chave, erro)
    _imprimir_recibo_sangria(gravado, tokens_sangria, como_json=bool(args.como_json))
    return 0


def anotar(argv: Sequence[str], *, cadeira: str, sessao_id: str) -> int:
    """Cria o item quando a chave não está na lousa; senão atualiza só o modo pedido."""
    args, rc = _parsear(_parser_anotar(), "anotar", list(argv))
    if args is None:
        return rc
    if args.stdin and args.sangria:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="combinacao-invalida",
                onde="expediente anotar",
                recebido="--stdin + --sangria",
                regra="não combine --stdin (corpo) com --sangria (JSON em stdin) na mesma chamada",
                cura="Use --sangria-json ou flags estruturadas se o corpo vier por --stdin.",
                proximo="expediente anotar --help",
            )
        )
    chave_alvo = _extrair_chave_alvo(args)
    if not chave_alvo:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="argumento-ausente",
                onde="expediente anotar",
                recebido="(ausente)",
                regra="expediente anotar exige a chave do trabalho (posicional, --card, --turno ou --chave)",
                cura="Informe a chave do item (ex.: `expediente anotar card:4997 --estagio executando`).",
                proximo="expediente anotar --help",
            )
        )
    modos = _modos_pedidos(args)
    if not modos:
        return _recusar(_recusa_sem_alteracao())
    lousa = lousa_da_cadeira()
    try:
        existente = lousa.ler_trabalho(cadeira, chave_alvo)
    except Fora as erro:
        return _recusar_fora("expediente anotar", chave_alvo, erro)
    if existente is None:
        return _anotar_novo(
            args, cadeira=cadeira, chave_alvo=chave_alvo, sessao_id=sessao_id, modos=modos, lousa=lousa
        )
    if len(modos) > 1:
        return _recusar(_recusa_mistura())
    modo = modos[0]
    if modo == "sangria":
        return _anotar_sangria(args, existente, lousa, sessao_id=sessao_id)
    if modo == "moldura":
        return _anotar_moldura(args, existente, lousa)
    if modo == "corpo":
        return _anotar_corpo(args, existente, lousa)
    return _anotar_afirmacao(args, existente, lousa, sessao_id=sessao_id)


# ---------------------------------------------------------------- riscar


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


def riscar(argv: Sequence[str], *, cadeira: str) -> int:
    """Remove o item da lousa da cadeira da sessão, preservando os demais itens e a sessão."""
    args, rc = _parsear(_parser_base("expediente riscar"), "riscar", list(argv))
    if args is None:
        return rc
    chave_alvo = _extrair_chave_alvo(args)
    if not chave_alvo:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="argumento-ausente",
                onde="expediente riscar",
                recebido="(ausente)",
                regra="expediente riscar exige a chave do trabalho (posicional, --card, --turno ou --chave)",
                cura="Informe a chave do item a encerrar (ex.: `expediente riscar card:4997`).",
                proximo="expediente riscar --help",
            )
        )
    lousa = lousa_da_cadeira()
    removido = False
    rascunhos_removidos = 0
    try:
        removido = lousa.apagar_trabalho(cadeira, chave_alvo)
        if removido and _deve_apagar_rascunhos_ao_encerrar(lousa, chave_alvo):
            rascunhos_removidos = lousa.apagar_rascunhos_trabalho(chave_alvo)
    except CaminhoRecusado:
        rascunhos_removidos = 0
    except Fora as erro:
        return _recusar_fora("expediente riscar", chave_alvo, erro)
    if not removido:
        return _recusar_ausente_lousa("expediente riscar", chave_alvo, cadeira)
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
        _escrever(f"{chave_alvo}: riscado{extra}")
    return 0
