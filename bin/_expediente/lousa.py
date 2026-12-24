"""Atos de escrita e leitura da lousa servidos pelo verbo `expediente` (#4997, #5024, #5028).

Implementa `anotar` (guarda ponteiros e notas do dono, recusando estágio, critério de fecho,
próxima jogada, ocasião, afirmação e sangria), `riscar` (encerra o item) e a leitura da
lousa (`ler_lousa` e `ler_item`) por cadeira informada ou pela sessão, operando
exclusivamente no Valkey da cadeira (`lousa_da_cadeira()`). A leitura da lousa por
`--cadeira` não exige sessão aberta; nenhum ato aqui abre, remonta ou encerra sessão.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

_REPO_REAL = Path(__file__).resolve().parents[2]
_LIB_DIR = str(_REPO_REAL / "lib")
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

from cliente_io.lousa import (  # noqa: E402
    TETO_CORPO_TOKENS,
    CaminhoRecusado,
    ConflitoDeVersao,
    CorpoExcedido,
    EdicaoDeCorpo,
    Fora,
    ItemDeTrabalho,
    LousaDeTrabalho,
    agora_iso,
    chave_item_trabalho,
    editar_corpo,
    estado_eh_terminal,
    ler_estados_de_cards,
    lousa_da_cadeira,
    medir_item,
    normalizar_card,
    sanear_itens_da_lousa,
)
from cliente_io.recusa import Recusa, escrever_lista  # noqa: E402
from tokenizador import medir_tokens  # noqa: E402

ATOS_LOUSA = ("anotar", "riscar")

_FLAGS_PROIBIDAS_LOUSA: dict[str, str] = {
    "--estagio": "estágio",
    "--proxima-jogada": "próxima jogada",
    "--criterio-fecho": "critério de fecho",
    "--chapeu": "chapéu",
    "--guardar": "ocasião",
    "--ocasiao-card": "ocasião",
    "--ocasiao-pedido": "ocasião",
    "--ocasiao-chapeu": "ocasião",
    "--estado-card": "estado do card",
    "--sangria": "sangria de contexto",
    "--sangria-json": "sangria de contexto",
    "--foco": "foco de sangria",
    "--decisao": "decisão de sangria",
    "--descartado": "caminho descartado de sangria",
    "--afirmar": "afirmação",
    "--retratar": "retratação",
    "--tipo": "tipo de afirmação",
    "--assunto": "assunto de afirmação",
    "--apoio": "apoio de afirmação",
    "--etiqueta": "etiqueta de afirmação",
    "--responde": "revisão de afirmação",
    "--relacao": "relação de afirmação",
    "--motivo": "motivo de afirmação",
    "--independente": "afirmação independente",
}

_FLAGS_COM_VALOR_ANOTAR = frozenset(
    {
        "--card",
        "--turno",
        "--chave",
        "--sessao-id",
        "--ponteiro",
        "--nota",
        "--corpo",
        "--anexar",
        "--acrescentar",
        "--antes",
        "--depois",
        "--substituir",
        "--versao",
    }
)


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
    fatos: Mapping[str, object] = field(default_factory=dict)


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
                fatos=dados.fatos,
            )
        ],
        verbo="expediente",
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
            cura=f"Item {chave} não encontrado na lousa de {cadeira}; confira a chave com `expediente ler lousa`.",
            proximo="expediente ler lousa",
        )
    )


def _encontrar_flag_proibida(tokens: Sequence[str]) -> str | None:
    pos = 0
    total = len(tokens)
    while pos < total:
        atual = tokens[pos]
        if atual == "--":
            return None
        if atual.startswith("-") and atual != "-":
            nome_opt = atual.partition("=")[0]
            if nome_opt in _FLAGS_PROIBIDAS_LOUSA:
                return nome_opt
            if "=" not in atual and nome_opt in _FLAGS_COM_VALOR_ANOTAR:
                pos += 2
                continue
        pos += 1
    return None


def _recusar_campo_proibido(flag: str) -> int:
    return _recusar(
        _DadosRecusa(
            saida=2,
            codigo="campo-proibido-na-lousa",
            onde="expediente anotar",
            recebido=flag,
            regra="shape:lousa · a lousa guarda apenas ponteiros e notas do dono",
            cura=(
                "A lousa guarda apenas ponteiros e notas do dono; estado, critério de fecho, "
                "próxima jogada, ocasião, afirmação e sangria não entram nela. "
                "O estado do trabalho é do card no rastreador e a próxima jogada é da persona. "
                "Grave na lousa apenas ponteiros (--ponteiro) e notas do dono (--nota ou --corpo)."
            ),
            proximo="expediente anotar --help",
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
    idx += 1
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


def _blocos_do_item(item: ItemDeTrabalho) -> list[dict[str, object]]:
    blocos = _projetar_blocos_markdown(item.corpo)
    if item.ponteiros:
        blocos.append({"tipo": "lista", "ordenada": False, "itens": list(item.ponteiros)})
    if item.notas:
        blocos.append({"tipo": "lista", "ordenada": False, "itens": list(item.notas)})
    return blocos


def _item_para_json(item: ItemDeTrabalho) -> dict[str, object]:
    corpo_tokens = medir_tokens(item.corpo).tokens
    dado: dict[str, object] = item.como_dict()
    dado["blocos"] = _blocos_do_item(item)
    dado["corpo_tokens"] = corpo_tokens
    dado["item_tokens"] = sum(medir_item(item).values())
    dado["teto_corpo_tokens"] = TETO_CORPO_TOKENS
    dado["teto_corpo"] = TETO_CORPO_TOKENS
    return dado


def _formatar_cabecalho_item(item: ItemDeTrabalho) -> str:
    item_tokens = sum(medir_item(item).values())
    partes = [item.chave, f"v{item.versao}"]
    if item.ponteiros:
        partes.append(f"[{len(item.ponteiros)} ponteiro(s)]")
    if item.notas:
        partes.append(f"[{len(item.notas)} nota(s)]")
    if item_tokens:
        partes.append(f"(item: {item_tokens}/{TETO_CORPO_TOKENS} tokens)")
    return " ".join(partes)


def _formatar_item(item: ItemDeTrabalho, *, com_corpo: bool = False) -> str:
    linha = _formatar_cabecalho_item(item)
    if not com_corpo:
        return linha
    blocos = [linha]
    if item.ponteiros:
        blocos.append("ponteiros:")
        blocos.extend(f"  - {p}" for p in item.ponteiros)
    if item.notas:
        blocos.append("notas:")
        blocos.extend(f"  - {n}" for n in item.notas)
    if item.corpo:
        blocos.append(f"---\n{item.corpo}")
    if len(blocos) == 1:
        blocos.append("(sem ponteiros nem notas)")
    return "\n".join(blocos)


def _imprimir_item(item: ItemDeTrabalho, *, como_json: bool, com_corpo: bool = True) -> None:
    if como_json:
        _escrever_json(_item_para_json(item))
    else:
        _escrever(_formatar_item(item, com_corpo=com_corpo))


# ---------------------------------------------------------------- ler item


def ler_lousa(
    *,
    cadeira: str,
    chave: str | None = None,
    como_json: bool = False,
) -> int:
    """Devolve os itens ou um item da lousa da cadeira informada, sem exigir sessão aberta."""
    try:
        itens, _ = sanear_itens_da_lousa(cadeira, lousa_da_cadeira())
    except Fora as erro:
        return _recusar_fora("expediente ler", chave or cadeira, erro)
    if chave:
        item = next((i for i in itens if i.chave == chave), None)
        if item is None:
            return _recusar_ausente_lousa("expediente ler", chave, cadeira)
        _imprimir_item(item, como_json=como_json, com_corpo=True)
        return 0
    if como_json:
        _escrever_json([_item_para_json(i) for i in itens])
    elif not itens:
        _escrever("lousa vazia")
    else:
        for item in itens:
            _escrever(_formatar_item(item, com_corpo=True))
    return 0


def ler_item(*, cadeira: str, chave: str, como_json: bool) -> int:
    """Devolve um item da lousa da cadeira com ponteiros e notas, sem alterar sessão nem lousa."""
    return ler_lousa(cadeira=cadeira, chave=chave, como_json=como_json)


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
    parser.add_argument("--ponteiro", dest="ponteiros", action="append", default=[])
    parser.add_argument("--nota", dest="notas", action="append", default=[])
    parser.add_argument("--corpo", dest="corpo")
    parser.add_argument("--anexar", "--acrescentar", dest="anexar")
    parser.add_argument("--antes", dest="antes")
    parser.add_argument("--depois", dest="depois")
    parser.add_argument("--todos", action="store_true")
    # Sem valor, o texto que troca o corpo vem de --stdin.
    parser.add_argument("--substituir", dest="substituir", nargs="?", const=True)
    parser.add_argument("--limpar", action="store_true")
    parser.add_argument("--stdin", action="store_true")
    parser.add_argument("--versao", dest="versao")
    return parser


# ---------------------------------------------------------------- anotar


def _recusa_sem_alteracao() -> _DadosRecusa:
    return _DadosRecusa(
        saida=2,
        codigo="argumento-ausente",
        onde="expediente anotar",
        recebido="(sem alteração)",
        regra="expediente anotar exige ao menos um ponteiro ou uma nota do dono",
        cura="Informe ao menos --ponteiro, --nota, --corpo ou --stdin.",
        proximo="expediente anotar --help",
    )


def _recusa_substituir_sem_texto() -> _DadosRecusa:
    return _DadosRecusa(
        saida=2,
        codigo="argumento-ausente",
        onde="expediente anotar --substituir",
        recebido="(sem texto)",
        regra="--substituir troca o corpo inteiro e exige o texto novo no valor da opção ou em --stdin",
        cura="Envie `--substituir <texto>`, ou `--substituir --stdin` com o texto na entrada padrão.",
        proximo="expediente anotar --help",
    )


def _recusa_so_em_item_existente(chave_alvo: str, o_que: str) -> _DadosRecusa:
    return _DadosRecusa(
        saida=1,
        codigo="item-inexistente",
        onde="expediente anotar",
        recebido=chave_alvo,
        regra=f"{o_que} só vale em item que já está na lousa da cadeira da sessão.",
        cura=f"O item {chave_alvo} ainda não está na lousa; confira com `expediente ler lousa` ou anote-o primeiro com ponteiro ou nota.",
        proximo="expediente ler lousa",
    )


def _tem_edicao_corpo(args: argparse.Namespace) -> bool:
    return any(
        (
            args.corpo is not None,
            args.anexar is not None,
            args.antes is not None,
            args.substituir is not None,
            bool(args.limpar),
            bool(args.stdin),
        )
    )


def _corpo_inicial(args: argparse.Namespace) -> str:
    if args.stdin:
        return sys.stdin.read()
    for valor in (args.corpo, args.substituir, args.anexar):
        if valor is not None:
            return valor
    return ""


def _edicao_corpo_de_args(args: argparse.Namespace) -> EdicaoDeCorpo:
    anexar = args.anexar if args.anexar is not None else args.corpo
    depois = args.depois
    substituir = args.substituir
    if args.stdin:
        texto_stdin = sys.stdin.read()
        if substituir is not None:
            substituir = texto_stdin
        elif args.antes is not None:
            depois = texto_stdin
        else:
            anexar = texto_stdin
    return EdicaoDeCorpo(
        anexar=anexar,
        antes=args.antes,
        depois=depois,
        substituir=substituir,
        limpar=bool(args.limpar),
        todos=bool(args.todos),
    )


@dataclass(frozen=True, slots=True)
class _PedidoAnotar:
    cadeira: str
    chave: str
    ponteiros: tuple[str, ...]
    notas: tuple[str, ...]


def _construir_item_novo(
    args: argparse.Namespace,
    pedido: _PedidoAnotar,
) -> tuple[ItemDeTrabalho | None, _DadosRecusa | None]:
    card_final = normalizar_card(args.card) if args.card else (
        normalizar_card(pedido.chave.split(":", 1)[1]) if pedido.chave.startswith("card:") else None
    )
    turno_final: str | None = None
    if args.turno:
        turno_final = args.turno.strip()
    elif pedido.chave.startswith("turno:"):
        turno_final = pedido.chave.split(":", 1)[1].strip() or None
    corpo_final = _corpo_inicial(args)
    try:
        item = ItemDeTrabalho(
            chave=pedido.chave,
            cadeira=pedido.cadeira,
            card=card_final,
            turno=turno_final,
            ponteiros=pedido.ponteiros,
            notas=pedido.notas,
            corpo=corpo_final,
            atualizado_em=agora_iso(),
            versao=1,
        )
    except ValueError as erro:
        return None, _DadosRecusa(
            saida=2,
            codigo="forma-invalida",
            onde="expediente anotar",
            recebido=pedido.chave,
            regra="shape:lousa · campos obrigatórios do item",
            cura=str(erro),
            proximo="expediente anotar --help",
        )
    return item, None


def _recusar_corpo_excedido(chave: str, erro: CorpoExcedido) -> int:
    """Recusa com o tamanho medido, o teto e a conta de cada parte do item."""
    return _recusar(
        _DadosRecusa(
            saida=2,
            codigo="corpo-excedido",
            onde="expediente anotar",
            recebido=chave,
            regra=f"referencia:lousa · teto de {erro.teto} tokens no item",
            cura=str(erro),
            proximo="expediente anotar --help",
            fatos={"medido": erro.medido, "teto": erro.teto, **erro.partes},
        )
    )


def _anotar_novo(
    args: argparse.Namespace,
    pedido: _PedidoAnotar,
    lousa: LousaDeTrabalho,
) -> int:
    if any((args.antes is not None, args.depois is not None, bool(args.limpar), bool(args.todos))):
        return _recusar(
            _recusa_so_em_item_existente(pedido.chave, "Edição relativa (--antes, --depois, --limpar, --todos)")
        )
    if args.versao is not None:
        return _recusar(_recusa_so_em_item_existente(pedido.chave, "Escrita com --versao esperada"))
    item, rec = _construir_item_novo(args, pedido)
    if rec is not None or item is None:
        return _recusar(rec) if rec is not None else 2
    try:
        gravado = lousa.gravar_trabalho(pedido.cadeira, item)
    except CorpoExcedido as erro:
        return _recusar_corpo_excedido(pedido.chave, erro)
    except Fora as erro:
        return _recusar_fora("expediente anotar", pedido.chave, erro)
    _imprimir_item(gravado, como_json=bool(args.como_json), com_corpo=True)
    return 0


def _anotar_existente(
    args: argparse.Namespace,
    existente: ItemDeTrabalho,
    pedido: _PedidoAnotar,
    lousa: LousaDeTrabalho,
) -> int:
    ponteiros_finais = (
        pedido.ponteiros
        if pedido.ponteiros
        else (() if args.limpar else existente.ponteiros)
    )
    notas_base = () if args.limpar else existente.notas
    try:
        novo_corpo = (
            editar_corpo(existente.corpo, _edicao_corpo_de_args(args))
            if _tem_edicao_corpo(args)
            else existente.corpo
        )
        atualizado = ItemDeTrabalho(
            chave=existente.chave,
            cadeira=existente.cadeira,
            card=existente.card,
            turno=existente.turno,
            ponteiros=ponteiros_finais,
            notas=(*notas_base, *pedido.notas),
            corpo=novo_corpo,
            atualizado_em=agora_iso(),
            versao=existente.versao,
        )
        gravado = lousa.gravar_trabalho(existente.cadeira, atualizado, versao_esperada=args.versao)
    except ConflitoDeVersao as erro:
        return _recusar_conflito_lousa(args.versao, existente.chave, erro)
    except CorpoExcedido as erro:
        return _recusar_corpo_excedido(existente.chave, erro)
    except ValueError as erro:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="forma-invalida",
                onde="expediente anotar",
                recebido=existente.chave,
                regra="edição do item exige operação válida",
                cura=str(erro),
                proximo="expediente anotar --help",
            )
        )
    except Fora as erro:
        return _recusar_fora("expediente anotar", existente.chave, erro)
    _imprimir_item(gravado, como_json=bool(args.como_json), com_corpo=True)
    return 0


def _conflito_edicao_corpo(args: argparse.Namespace) -> str | None:
    if args.corpo is None:
        return None
    conflitos = [
        nome
        for nome, ativo in (
            ("--substituir", args.substituir is not None),
            ("--anexar", args.anexar is not None),
            ("--stdin", bool(args.stdin)),
            ("--antes", args.antes is not None),
            ("--limpar", bool(args.limpar)),
        )
        if ativo
    ]
    return "--corpo + " + " + ".join(conflitos) if conflitos else None


def anotar(argv: Sequence[str], *, cadeira: str, sessao_id: str = "") -> int:
    """Cria ou atualiza ponteiros e notas do dono no item da lousa, recusando campos de estado ou sangria."""
    _ = sessao_id
    flag_proibida = _encontrar_flag_proibida(argv)
    if flag_proibida is not None:
        return _recusar_campo_proibido(flag_proibida)
    args, rc = _parsear(_parser_anotar(), "anotar", list(argv))
    if args is None:
        return rc
    conflito_corpo = _conflito_edicao_corpo(args)
    if conflito_corpo is not None:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="combinacao-invalida",
                onde="expediente anotar",
                recebido=conflito_corpo,
                regra="Use apenas uma forma de edição do corpo por chamada: --corpo e --stdin acrescentam ao item, e --substituir troca o corpo inteiro.",
                cura="Envie só --corpo ou --stdin para acrescentar ao item, ou --substituir, com o texto ou com --stdin, para trocar o corpo inteiro.",
                proximo="expediente anotar --help",
            )
        )
    if args.substituir is True and not args.stdin:
        return _recusar(_recusa_substituir_sem_texto())
    chave_alvo = _extrair_chave_alvo(args)
    if not chave_alvo:
        return _recusar(
            _DadosRecusa(
                saida=2,
                codigo="argumento-ausente",
                onde="expediente anotar",
                recebido="(ausente)",
                regra="expediente anotar exige a chave do trabalho (posicional, --card, --turno ou --chave)",
                cura="Informe a chave do item (ex.: `expediente anotar card:5024 --ponteiro referencia:lousa`).",
                proximo="expediente anotar --help",
            )
        )
    novos_ponteiros = tuple(p.strip() for p in (args.ponteiros or []) if p and p.strip())
    novas_notas = tuple(n.strip() for n in (args.notas or []) if n and n.strip())
    if not (novos_ponteiros or novas_notas or _tem_edicao_corpo(args)):
        return _recusar(_recusa_sem_alteracao())
    pedido = _PedidoAnotar(cadeira=cadeira, chave=chave_alvo, ponteiros=novos_ponteiros, notas=novas_notas)
    lousa = lousa_da_cadeira()
    try:
        existente = lousa.ler_trabalho(cadeira, chave_alvo)
    except Fora as erro:
        return _recusar_fora("expediente anotar", chave_alvo, erro)
    if existente is None:
        return _anotar_novo(args, pedido, lousa)
    return _anotar_existente(args, existente, pedido, lousa)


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
                cura="Informe a chave do item a encerrar (ex.: `expediente riscar card:5024`).",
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
