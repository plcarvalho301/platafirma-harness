# componente: componente:verbo-repo
"""Borda do verbo `dev`: converte a chamada num pedido tipado e emite dado ou recusa.

Regras cumpridas:
- Usa o despachante comum (`ajuda.servir`) para ajuda, atos desconhecidos e opções inválidas.
- Lê os códigos comuns e suas saídas de `registro/atos.yaml` como fonte única.
- Converte a chamada uma vez num `PedidoDev` tipado; recusa conteúdo ou mensagem por argumento.
- Dado vai somente em `stdout`; avisos e recusas vão em `stderr`.
- Toda recusa sai na última linha de `stderr` em JSON com os 6 campos canônicos
  (`codigo`, `onde`, `recebido`, `regra`, `cura`, `proximo`), truncando `recebido` em 200 chars
  e sem nunca vazar conteúdo de arquivo, mensagem de commit ou credencial.
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

import yaml
from ajuda.servir import (
    DetalheRecusaUso,
    avaliar_pedido_ajuda,
    construir_recusa_ato,
    construir_recusa_flag,
    construir_recusa_uso,
)
from cliente_io.recusa import Recusa, escrever_lista

from .bancada import (
    REPOS_DIRETO_EM_MAIN,
    ConfigBancada,
    OpcoesBuscaTexto,
    OpcoesGravacao,
    OpcoesLeituraArquivo,
    PedidoTrazer,
    ResultadoOperacao,
    ServicoBancada,
    resolver_raiz_bancada,
)
from .forge import ConfigForge, Forge
from .portas import (
    BuscaIndisponivel,
    DetalheErro,
    ErroDev,
    ErroForgeServidor,
    ForgeIndisponivel,
    MainAndou,
    MoradaSemResposta,
    Mudancas,
    Passes,
)

ATOS_DECLARADOS = frozenset({
    "abrir",
    "ler",
    "listar",
    "estado",
    "historico",
    "diff",
    "gravar",
    "retirar",
    "restaurar",
    "commitar",
    "sincronizar",
    "base",
    "mesclar",
    "empurrar",
    "atualizar",
    "descartar",
    "trazer",
    "travar",
    "clonar",
    "sanear",
    "apagar",
})

ATOS_PROIBIDOS_NA_BORDA = frozenset({"verificar", "despachar"})
ATOS_COM_STDIN = frozenset({"gravar", "commitar"})

_FLAGS_POR_ATO: dict[str, dict[str, bool]] = {
    "abrir": {"--pedido": True, "--teste": False, "--json": False},
    "ler": {
        "--termo": True,
        "--literal": False,
        "-F": False,
        "--ignore-case": False,
        "-i": False,
        "--linhas": True,
        "--versao": True,
        "--offset": True,
        "--max-bytes": True,
        "--inteiro": False,
        "--numerar": False,
        "-n": False,
        "--json": False,
    },
    "listar": {"--termo": True, "--json": False},
    "estado": {"--json": False},
    "historico": {"--n": True, "--json": False},
    "diff": {"--staged": False, "--json": False},
    "gravar": {"--formato": True, "--pedido": True, "--json": False},
    "retirar": {"--pedido": True, "--json": False},
    "restaurar": {"--pedido": True, "--json": False},
    "commitar": {"--pedido": True, "--json": False},
    "sincronizar": {"--pedido": True, "--json": False},
    "base": {"--pedido": True, "--json": False},
    "mesclar": {"--pedido": True, "--json": False},
    "empurrar": {"--json": False},
    "atualizar": {"--json": False},
    "descartar": {"--pedido": True, "--json": False},
    "trazer": {"--json": False},
    "travar": {"--conferir": False, "--atualizar": True, "--atualizar-tudo": False, "--json": False},
    "clonar": {"--json": False},
    "sanear": {"--relatar": False, "--tudo": False, "--json": False},
    "apagar": {"--pedido": True, "--json": False},
}

_FLAGS_CONTEUDO_PROIBIDAS = frozenset({"-m", "--mensagem", "--message", "--conteudo", "--content"})
_FLAGS_FATIAMENTO_LER = ("--linhas", "--offset", "--max-bytes", "--numerar", "-n")
_FLAGS_SO_TERMO_LER = ("--literal", "-F", "--ignore-case", "-i")
_RE_SEGREDO = re.compile(r"(?i)(bearer\s+\S+|gh[pousr]_[A-Za-z0-9_]+|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)")

_MIN_POS_BANCADA = 2
_MAX_POS_ABRIR = 3
_EXATO_POS_LER_REPO = 2
_EXATO_POS_WEBHOOK = 2
_MAX_POS_GRAVAR_SOBRAS = 2
_MIN_POS_TRAZER_SOBRAS = 3
_MAX_POS_TRAZER_SOBRAS = 4
_POS_LISTAR_REPO = 2
_POS_LISTAR_CARD = 3
_POS_LISTAR_CAMINHO = 4
_SAIDA_USO = 2


@dataclass(frozen=True, slots=True)
class PedidoDev:
    """Chamada validada e tipada na borda do verbo `dev`."""

    ato: str
    posicionais: tuple[str, ...]
    opcoes: dict[str, Any]
    como_json: bool = False
    stdin_texto: str = ""
    prog: str = "dev"


@dataclass(frozen=True, slots=True)
class ContextoChamadaDev:
    """Dependências e fluxos injetáveis para `executar_chamada`."""

    prog: str = "dev"
    stdin: TextIO | None = None
    stdout: TextIO | None = None
    stderr: TextIO | None = None
    env: Mapping[str, str] | None = None
    forge: Forge | None = None
    mudancas: Mudancas | None = None
    passes: Passes | None = None
    arquivos_sessao: Any = None
    arvore: Path | None = None
    usar_escritor: bool = False
    usar_adaptadores: bool = True


@dataclass(frozen=True, slots=True)
class _ServicosDespacho:
    bancada: ServicoBancada
    passes: Passes | None
    arvore: Path | None


def _raiz_arvore(arvore: Path | None) -> Path:
    return arvore if arvore is not None else Path(__file__).resolve().parents[2]


_CLASSE_PARA_SAIDA: dict[str, int] = {
    "fez": 0,
    "engano": 1,
    "erro": 2,
    "quebra": 3,
    "bloqueio": 4,
    "indeterminavel": 5,
}


def _saidas_catalogo_comum(arvore: Path | None) -> dict[str, int]:
    caminho = _raiz_arvore(arvore) / "registro" / "atos.yaml"
    try:
        bruto = yaml.safe_load(caminho.read_text(encoding="utf-8")) or {}
    except OSError as exc:
        raise ErroDev(
            3,
            "dependencia-indisponivel",
            DetalheErro(onde="registro/atos.yaml", recebido=str(caminho), regra=f"Catálogo comum ilegível: {exc}"),
        ) from exc
    saidas: dict[str, int] = {}
    for item in bruto.get("codigos_comuns") or ():
        if not isinstance(item, Mapping) or not item.get("codigo"):
            continue
        classe = item.get("classe_saida")
        if isinstance(classe, str) and classe in _CLASSE_PARA_SAIDA:
            saidas[str(item["codigo"])] = _CLASSE_PARA_SAIDA[classe]
        elif item.get("saida") is not None:
            saidas[str(item["codigo"])] = int(item["saida"])
    return saidas


def _sanitizar_recebido(valor: str) -> str:
    return _RE_SEGREDO.sub("[redigido]", valor)


def _erro_de_recusa(rec: Recusa) -> ErroDev:
    return ErroDev(
        rec.saida,
        rec.codigo,
        DetalheErro(
            onde=rec.onde,
            recebido=rec.recebido,
            regra=rec.regra,
            cura=rec.cura,
            proximo=rec.proximo,
        ),
    )


def _emitir_recusa(recusa: Recusa, *, stderr: TextIO, saidas_comuns: Mapping[str, int]) -> int:
    saida_final = saidas_comuns.get(recusa.codigo, recusa.saida)
    limpa = Recusa(
        saida=saida_final,
        codigo=recusa.codigo,
        onde=recusa.onde,
        recebido=_sanitizar_recebido(recusa.recebido),
        regra=recusa.regra,
        cura=recusa.cura,
        proximo=recusa.proximo,
    )
    escrever_lista([limpa], fluxo=stderr)
    return limpa.saida


@dataclass(frozen=True, slots=True)
class _EstadoFlags:
    ato: str
    permitidas: Mapping[str, bool]
    opcoes: dict[str, Any]
    arvore: Path | None


def _consumir_flag(estado: _EstadoFlags, lista: Sequence[str], idx: int) -> int:
    tok = lista[idx]
    nome, tem_eq, valor_eq = tok.partition("=")
    if nome in _FLAGS_CONTEUDO_PROIBIDAS:
        raise ErroDev(
            _SAIDA_USO,
            "forma-invalida",
            DetalheErro(
                onde=f"dev {estado.ato}",
                recebido=nome,
                regra="Conteúdo de arquivo e mensagem de commit entram exclusivamente pela entrada padrão (stdin).",
                cura=f"Remova '{nome}' e envie o texto pela entrada padrão.",
                proximo=f"dev {estado.ato} --help",
            ),
        )
    if nome not in estado.permitidas:
        raise _erro_de_recusa(construir_recusa_flag("dev", estado.ato, nome, arvore=estado.arvore))
    if not estado.permitidas[nome]:
        estado.opcoes[nome] = True
        return idx + 1
    if tem_eq:
        val = valor_eq
        proximo_idx = idx + 1
    else:
        if idx + 1 >= len(lista):
            raise ErroDev(
                _SAIDA_USO,
                "forma-invalida",
                DetalheErro(
                    onde=f"dev {estado.ato} {nome}",
                    recebido=nome,
                    regra=f"A opção '{nome}' exige um valor.",
                    cura=f"Informe um valor após '{nome}'.",
                    proximo=f"dev {estado.ato} --help",
                ),
            )
        val = lista[idx + 1]
        proximo_idx = idx + 2
    if nome == "--atualizar" or (estado.ato == "ler" and nome == "--termo"):
        estado.opcoes.setdefault(nome, []).append(val)
    else:
        estado.opcoes[nome] = val
    return proximo_idx


def _separar_flags_e_posicionais(
    ato: str,
    resto: Sequence[str],
    *,
    arvore: Path | None,
) -> tuple[list[str], dict[str, Any]]:

    opcoes: dict[str, Any] = {}
    estado = _EstadoFlags(ato=ato, permitidas=_FLAGS_POR_ATO.get(ato, {}), opcoes=opcoes, arvore=arvore)
    posicionais: list[str] = []
    i = 0
    lista = list(resto)
    while i < len(lista):
        tok = lista[i]
        if tok == "--":
            posicionais.extend(lista[i + 1 :])
            break
        if tok.startswith("-") and tok != "-":
            i = _consumir_flag(estado, lista, i)
            continue
        posicionais.append(tok)
        i += 1
    return posicionais, opcoes


def _extrair_bancada(
    ato: str,
    posicionais: Sequence[str],
    *,
    exige_card_em_codigo: bool = True,
) -> tuple[str, str | None, list[str]]:
    if not posicionais or posicionais[0] != "bancada" or len(posicionais) < _MIN_POS_BANCADA:
        raise ErroDev(
            _SAIDA_USO,
            "forma-invalida",
            DetalheErro(
                onde=f"dev {ato}",
                recebido=" ".join(posicionais) or "(ausente)",
                regra=f"O ato '{ato}' exige o substrato 'bancada <repositorio> [<card>]'.",
                cura=f"Use 'dev {ato} bancada <repositorio> [<card>]'.",
                proximo=f"dev {ato} --help",
            ),
        )
    repositorio = posicionais[1]
    resto = list(posicionais[_MIN_POS_BANCADA:])
    if repositorio in REPOS_DIRETO_EM_MAIN:
        return repositorio, None, resto
    if not resto:
        if exige_card_em_codigo:
            raise ErroDev(
                _SAIDA_USO,
                "card-ausente",
                DetalheErro(
                    onde=f"dev {ato}",
                    recebido=repositorio,
                    regra=f"Em repositório de código, '{ato}' pede a chave do item de trabalho: o número do card ou a chave do item da lousa.",
                    cura=f"Informe a chave após '{repositorio}'. Item da lousa serve, sem story (ex.: turno:<id>).",
                    proximo=f"dev {ato} bancada {repositorio} <item>",
                ),
            )
        return repositorio, None, []
    return repositorio, resto[0], resto[1:]


def _inteiro_opcao(opts: Mapping[str, Any], flag: str, *, padrao: int | None = None) -> int | None:
    if flag not in opts:
        return padrao
    try:
        return int(opts[flag])
    except (TypeError, ValueError) as exc:
        raise ErroDev(
            _SAIDA_USO,
            "forma-invalida",
            DetalheErro(onde=flag, recebido=str(opts[flag]), regra=f"{flag} exige um número inteiro."),
        ) from exc


def parsear_pedido(
    argv: Sequence[str],
    *,
    stdin_texto: str = "",
    prog: str = "dev",
    arvore: Path | None = None,
) -> PedidoDev:
    """Converte `argv` uma única vez num `PedidoDev` tipado, levantando `ErroDev` em uso inválido."""
    args = list(argv)
    if not args:
        raise ErroDev(
            _SAIDA_USO,
            "forma-invalida",
            DetalheErro(
                onde=prog,
                recebido="(ausente)",
                regra="Informe o ato desejado.",
                cura="Use 'dev --help' para listar os atos disponíveis.",
                proximo="dev ler --help",
            ),
        )
    ato = args[0]
    if ato in ATOS_PROIBIDOS_NA_BORDA:
        raise ErroDev(
            _SAIDA_USO,
            "ato-desconhecido",
            DetalheErro(
                onde="dev <ato>",
                recebido=ato,
                regra="O verbo dev não aceita verificar nem despachar; julgamento e disparo pertencem ao verbo ops.",
                cura=f"Use o verbo ops para '{ato}'.",
                proximo=f"ops {ato} --help",
            ),
        )
    if ato == "git":
        atos_lista = ", ".join(sorted(ATOS_DECLARADOS))
        raise ErroDev(
            _SAIDA_USO,
            "ato-desconhecido",
            DetalheErro(
                onde="dev <ato>",
                recebido="git",
                regra="o dev não tem git cru; use abrir, trazer, atualizar, commitar ou empurrar",
                cura=f"o dev não tem git cru; use abrir, trazer, atualizar, commitar ou empurrar (atos: {atos_lista})",
                proximo="dev --help",
            ),
        )
    if ato not in ATOS_DECLARADOS:
        raise _erro_de_recusa(construir_recusa_ato("dev", ato, arvore=arvore))

    posicionais, opcoes = _separar_flags_e_posicionais(ato, args[1:], arvore=arvore)
    como_json = bool(opcoes.pop("--json", False))
    return PedidoDev(
        ato=ato,
        posicionais=tuple(posicionais),
        opcoes=opcoes,
        como_json=como_json,
        stdin_texto=stdin_texto,
        prog=prog,
    )


def _ato_abrir(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    pos = ped.posicionais
    if not pos or pos[0] != "bancada" or len(pos) < _MIN_POS_BANCADA or len(pos) > _MAX_POS_ABRIR:
        raise ErroDev(
            _SAIDA_USO,
            "forma-invalida",
            DetalheErro(
                onde="dev abrir",
                recebido=" ".join(pos) or "(ausente)",
                regra="A forma de abrir é 'dev abrir bancada <repositorio> [<card>]'.",
                cura="Informe 'bancada <repositorio>' e o card nos repositórios de código.",
                proximo="dev abrir --help",
            ),
        )
    card = pos[_MIN_POS_BANCADA] if len(pos) == _MAX_POS_ABRIR else None
    return srv.bancada.abrir(
        pos[1],
        card,
        pedido=ped.opcoes.get("--pedido"),
        modo_teste=bool(ped.opcoes.get("--teste", False)),
    )


def _despachar_ler_termo(
    ped: PedidoDev,
    srv: _ServicosDespacho,
    termos: tuple[str, ...],
) -> ResultadoOperacao:
    if not termos or any(not t for t in termos):
        raise ErroDev(
            _SAIDA_USO,
            "forma-invalida",
            DetalheErro(
                onde="dev ler --termo",
                recebido="(vazio)",
                regra="O valor de --termo não pode ser vazio.",
                cura="Informe um padrão não vazio após --termo.",
                proximo="dev ler --help",
            ),
        )
    conflito = next((f for f in _FLAGS_FATIAMENTO_LER if f in ped.opcoes), None)
    if conflito:
        raise ErroDev(
            _SAIDA_USO,
            "forma-invalida",
            DetalheErro(
                onde="dev ler",
                recebido=conflito,
                regra=f"A opção '{conflito}' não pode ser combinada com --termo.",
                cura="Remova as opções de fatiamento ao buscar com --termo.",
                proximo="dev ler --help",
            ),
        )
    pos = ped.posicionais
    versao = ped.opcoes.get("--versao")
    literal = bool(ped.opcoes.get("--literal") or ped.opcoes.get("-F"))
    ignore_case = bool(ped.opcoes.get("--ignore-case") or ped.opcoes.get("-i"))
    if pos[0].startswith("repositorio:"):
        if len(pos) > _EXATO_POS_LER_REPO:
            raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev ler", recebido=" ".join(pos), regra="Use 'dev ler repositorio:<repo> [<caminho>] --termo <padrao>'.", proximo="dev ler --help"))
        caminho = pos[1] if len(pos) == _EXATO_POS_LER_REPO else None
        opts_busca = OpcoesBuscaTexto(termos=termos, caminho=caminho, versao=versao, literal=literal, ignore_case=ignore_case)
        return srv.bancada.procurar_repositorio(pos[0].removeprefix("repositorio:"), opts_busca)
    repo, card, sobras = _extrair_bancada("ler", pos)
    if len(sobras) > 1:
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev ler", recebido=" ".join(pos), regra="Argumentos excedentes em dev ler --termo.", proximo="dev ler --help"))
    opts_busca = OpcoesBuscaTexto(termos=termos, caminho=sobras[0] if sobras else None, versao=versao, literal=literal, ignore_case=ignore_case)
    return srv.bancada.procurar(repo, card, opts_busca)


def _ato_ler(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    pos = ped.posicionais
    if not pos:
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev ler", recebido="(ausente)", regra="Informe bancada ou repositorio:<repo>.", proximo="dev ler --help"))
    if "--termo" in ped.opcoes:
        return _despachar_ler_termo(ped, srv, tuple(ped.opcoes["--termo"]))
    so_termo = next((f for f in _FLAGS_SO_TERMO_LER if f in ped.opcoes), None)
    if so_termo:
        raise ErroDev(
            _SAIDA_USO,
            "forma-invalida",
            DetalheErro(
                onde="dev ler",
                recebido=so_termo,
                regra=f"A opção '{so_termo}' exige --termo.",
                cura="Informe --termo ou remova essa opção.",
                proximo="dev ler --help",
            ),
        )
    opts = OpcoesLeituraArquivo(
        linhas=ped.opcoes.get("--linhas"),
        versao=ped.opcoes.get("--versao"),
        offset=_inteiro_opcao(ped.opcoes, "--offset"),
        max_bytes=_inteiro_opcao(ped.opcoes, "--max-bytes"),
        inteiro=bool(ped.opcoes.get("--inteiro", True)) and "--max-bytes" not in ped.opcoes,
        numerar=bool(ped.opcoes.get("--numerar") or ped.opcoes.get("-n")),
    )
    if pos[0].startswith("repositorio:"):
        if len(pos) != _EXATO_POS_LER_REPO:
            raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev ler", recebido=" ".join(pos), regra="Use 'dev ler repositorio:<repo> <caminho>'.", proximo="dev ler --help"))
        return srv.bancada.ler_arquivo_repositorio(pos[0].removeprefix("repositorio:"), pos[1], opts)
    repo, card, sobras = _extrair_bancada("ler", pos)
    if not sobras:
        return srv.bancada.ler_bancada(repo, card)
    if len(sobras) == 1:
        return srv.bancada.ler_arquivo(repo, card, sobras[0], opts)
    raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev ler", recebido=" ".join(pos), regra="Argumentos excedentes em dev ler.", proximo="dev ler --help"))


def _listar_bancada(pos: Sequence[str], srv: _ServicosDespacho) -> ResultadoOperacao | None:
    if len(pos) == 1:
        return srv.bancada.listar()
    if pos[1] in REPOS_DIRETO_EM_MAIN:
        repo, _, sobras = _extrair_bancada("listar", pos, exige_card_em_codigo=False)
        if len(sobras) <= 1:
            return srv.bancada.listar(repo, None, sobras[0] if sobras else None)
        return None
    if len(pos) == _POS_LISTAR_REPO:
        return srv.bancada.listar(pos[1])
    if len(pos) == _POS_LISTAR_CARD:
        return srv.bancada.listar(pos[1], pos[2])
    if len(pos) == _POS_LISTAR_CAMINHO:
        return srv.bancada.listar(pos[1], pos[2], pos[3])
    return None


def _ato_listar(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    pos = ped.posicionais
    tem_termo = "--termo" in ped.opcoes
    termo = str(ped.opcoes.get("--termo") or "") if tem_termo else None
    if tem_termo and not termo:
        raise ErroDev(
            _SAIDA_USO,
            "forma-invalida",
            DetalheErro(
                onde="dev listar --termo",
                recebido="(vazio)",
                regra="O valor de --termo não pode ser vazio.",
                cura="Informe um filtro não vazio após --termo.",
                proximo="dev listar --help",
            ),
        )
    if pos == ("webhook",):
        return srv.bancada.listar(None, webhook=True, termo=termo)
    if pos and pos[0].startswith("repositorio:"):
        if len(pos) == _EXATO_POS_WEBHOOK and pos[1] == "webhook":
            return srv.bancada.listar(pos[0].removeprefix("repositorio:"), webhook=True, termo=termo)
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev listar", recebido=" ".join(pos), regra="Use 'dev listar repositorio:<repo> webhook [--termo <padrao>]'.", proximo="dev listar --help"))
    if tem_termo:
        raise ErroDev(
            _SAIDA_USO,
            "forma-invalida",
            DetalheErro(
                onde="dev listar",
                recebido="--termo",
                regra="A opção --termo em dev listar vale apenas para webhook.",
                cura="Use 'dev listar webhook --termo <padrao>' ou 'dev listar repositorio:<repo> webhook --termo <padrao>'.",
                proximo="dev listar --help",
            ),
        )
    if not pos:
        return srv.bancada.listar()
    if pos[0] == "bancada":
        res = _listar_bancada(pos, srv)
        if res is not None:
            return res
    raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev listar", recebido=" ".join(pos), regra="Forma inválida para dev listar.", proximo="dev listar --help"))


def _ato_estado(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    pos = ped.posicionais
    if pos == ("bancada",):
        return srv.bancada.estado()
    if len(pos) == _POS_LISTAR_REPO and pos[0] == "bancada":
        return srv.bancada.estado(pos[1])
    repo, card, sobras = _extrair_bancada("estado", pos)
    if sobras:
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev estado", recebido=" ".join(sobras), regra="Argumento excedente.", proximo="dev estado --help"))
    return srv.bancada.estado(repo, card)


def _ato_historico(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    repo, card, sobras = _extrair_bancada("historico", ped.posicionais)
    if len(sobras) > 1:
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev historico", recebido=" ".join(sobras), regra="Argumentos excedentes.", proximo="dev historico --help"))
    n_val = _inteiro_opcao(ped.opcoes, "--n", padrao=20) or 20
    return srv.bancada.historico(repo, card, sobras[0] if sobras else None, n=n_val)


def _ato_diff(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    repo, card, sobras = _extrair_bancada("diff", ped.posicionais)
    if len(sobras) > 1:
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev diff", recebido=" ".join(sobras), regra="Argumentos excedentes.", proximo="dev diff --help"))
    return srv.bancada.diff(repo, card, sobras[0] if sobras else None, staged=bool(ped.opcoes.get("--staged")))


def _ato_gravar(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    repo, card, sobras = _extrair_bancada("gravar", ped.posicionais)
    if not sobras or len(sobras) > _MAX_POS_GRAVAR_SOBRAS:
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev gravar", recebido=" ".join(sobras) or "(ausente)", regra="Use 'dev gravar bancada <repo> [<card>] <caminho> [<versao>]' com stdin.", proximo="dev gravar --help"))
    opts = OpcoesGravacao(
        versao=sobras[1] if len(sobras) == _MAX_POS_GRAVAR_SOBRAS else None,
        formato=str(ped.opcoes.get("--formato") or "inteiro"),
        pedido=ped.opcoes.get("--pedido"),
    )
    return srv.bancada.gravar(repo, card, sobras[0], ped.stdin_texto, opts)


def _ato_retirar(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    repo, card, sobras = _extrair_bancada("retirar", ped.posicionais)
    if len(sobras) != 1:
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev retirar", recebido=" ".join(sobras), regra="Informe exatamente um caminho.", proximo="dev retirar --help"))
    return srv.bancada.retirar(repo, card, sobras[0])


def _ato_restaurar(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    repo, card, sobras = _extrair_bancada("restaurar", ped.posicionais)
    if len(sobras) != 1:
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev restaurar", recebido=" ".join(sobras), regra="Informe exatamente um caminho.", proximo="dev restaurar --help"))
    return srv.bancada.restaurar(repo, card, sobras[0])


def _ato_commitar(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    repo, card, sobras = _extrair_bancada("commitar", ped.posicionais)
    return srv.bancada.commitar(repo, card, ped.stdin_texto, caminhos=sobras or None)


def _ato_empurrar(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    pos = ped.posicionais
    if not pos:
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev empurrar", recebido="(ausente)", regra="Informe bancada ou repositorio:<repo>.", proximo="dev empurrar --help"))
    if pos[0].startswith("repositorio:"):
        ramo = pos[1] if len(pos) >= _MIN_POS_BANCADA else None
        return srv.bancada.empurrar(pos[0].removeprefix("repositorio:"), None, ramo=ramo)
    repo, card, sobras = _extrair_bancada("empurrar", pos)
    return srv.bancada.empurrar(repo, card, ramo=sobras[0] if sobras else None)


def _ato_atualizar(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    repo, card, sobras = _extrair_bancada("atualizar", ped.posicionais)
    if sobras:
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev atualizar", recebido=" ".join(sobras), regra="Argumento excedente.", proximo="dev atualizar --help"))
    return srv.bancada.atualizar(repo, card)


def _ato_descartar(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    repo, card, sobras = _extrair_bancada("descartar", ped.posicionais)
    if sobras:
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev descartar", recebido=" ".join(sobras), regra="Argumento excedente.", proximo="dev descartar --help"))
    return srv.bancada.descartar(repo, card, pedido=ped.opcoes.get("--pedido"))


def _ato_trazer(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    repo, card, sobras = _extrair_bancada("trazer", ped.posicionais)
    if len(sobras) not in (_MIN_POS_TRAZER_SOBRAS, _MAX_POS_TRAZER_SOBRAS):
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev trazer", recebido=" ".join(sobras), regra="Use 'dev trazer bancada <repo> [<card>] <origem> <revisao> <caminho> [<destino>]'.", proximo="dev trazer --help"))
    ped_trazer = PedidoTrazer(
        origem_repo=sobras[0],
        revisao=sobras[1],
        caminho_origem=sobras[2],
        caminho_destino=sobras[3] if len(sobras) == _MAX_POS_TRAZER_SOBRAS else None,
    )
    return srv.bancada.trazer(repo, card, ped_trazer)


def _ato_clonar(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    pos = ped.posicionais
    if len(pos) != 1 or not pos[0].startswith("repositorio:"):
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev clonar", recebido=" ".join(pos), regra="Use 'dev clonar repositorio:<repo>'.", proximo="dev clonar --help"))
    return srv.bancada.clonar(pos[0].removeprefix("repositorio:"))


def _ato_apagar(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    pos = ped.posicionais
    if len(pos) != _EXATO_POS_WEBHOOK or not pos[0].startswith("repositorio:") or not pos[1].startswith("webhook:"):
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev apagar", recebido=" ".join(pos), regra="Use 'dev apagar repositorio:<repo> webhook:<id>'.", proximo="dev apagar --help"))
    return srv.bancada.apagar_webhook(pos[0].removeprefix("repositorio:"), pos[1].removeprefix("webhook:"))


def _ato_caminho(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    try:
        from . import caminho as mod_caminho
    except ImportError as exc:
        raise ErroDev(
            _SAIDA_USO,
            "ato-desconhecido",
            DetalheErro(
                onde=f"dev {ped.ato}",
                recebido=ped.ato,
                regra="A operação pertence ao módulo de caminho até a main.",
                cura=f"Operação '{ped.ato}' ainda não construída nesta bancada.",
                proximo="dev --help",
            ),
        ) from exc
    repo, card, sobras = _extrair_bancada(ped.ato, ped.posicionais)
    if sobras:
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde=f"dev {ped.ato}", recebido=" ".join(sobras), regra="Argumento excedente.", proximo=f"dev {ped.ato} --help"))
    if srv.passes is None:
        raise ErroDev(3, "busca-indisponivel", DetalheErro(onde=f"dev {ped.ato}", recebido="passes", regra="A porta de passes precisa estar ligada.", cura="Verifique a conexão com a busca.", proximo="ops verificar instancia stack:busca --regua declarado"))
    sc = mod_caminho.ServicoCaminho(bancada=srv.bancada, passes=srv.passes)
    fn = getattr(sc, ped.ato)
    return fn(repo, card, pedido=ped.opcoes.get("--pedido"))


def _ato_sanear(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    try:
        from . import saneamento as mod_san
    except ImportError as exc:
        raise ErroDev(
            _SAIDA_USO,
            "ato-desconhecido",
            DetalheErro(
                onde="dev sanear",
                recebido="sanear",
                regra="A operação pertence ao módulo de saneamento.",
                cura="Operação 'sanear' ainda não construída nesta bancada.",
                proximo="dev --help",
            ),
        ) from exc
    if len(ped.posicionais) > 1:
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev sanear", recebido=" ".join(ped.posicionais), regra="Use 'dev sanear [<repositorio>] [--relatar] [--tudo]'.", proximo="dev sanear --help"))
    return mod_san.ServicoSaneamento(bancada=srv.bancada).sanear(
        ped.posicionais[0] if ped.posicionais else None,
        relatar=bool(ped.opcoes.get("--relatar")),
        tudo=bool(ped.opcoes.get("--tudo")),
    )


def _ato_travar(ped: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    try:
        from . import trava as mod_trava
    except ImportError as exc:
        raise ErroDev(
            _SAIDA_USO,
            "ato-desconhecido",
            DetalheErro(
                onde="dev travar",
                recebido="travar",
                regra="A operação pertence ao módulo de trava de pacotes.",
                cura="Operação 'travar' ainda não construída nesta bancada.",
                proximo="dev --help",
            ),
        ) from exc
    repo, card, sobras = _extrair_bancada("travar", ped.posicionais)
    if len(sobras) != 1:
        raise ErroDev(_SAIDA_USO, "forma-invalida", DetalheErro(onde="dev travar", recebido=" ".join(sobras), regra="Use 'dev travar bancada <repo> <card> <projeto>'.", proximo="dev travar --help"))
    opcoes_trava = mod_trava.OpcoesTrava(
        conferir=bool(ped.opcoes.get("--conferir")),
        atualizar=tuple(ped.opcoes.get("--atualizar") or ()),
        atualizar_tudo=bool(ped.opcoes.get("--atualizar-tudo")),
    )
    return mod_trava.ServicoTrava(bancada=srv.bancada).travar(repo, card, sobras[0], opcoes_trava)


_DESPACHO: dict[str, Callable[[PedidoDev, _ServicosDespacho], ResultadoOperacao]] = {
    "abrir": _ato_abrir,
    "ler": _ato_ler,
    "listar": _ato_listar,
    "estado": _ato_estado,
    "historico": _ato_historico,
    "diff": _ato_diff,
    "gravar": _ato_gravar,
    "retirar": _ato_retirar,
    "restaurar": _ato_restaurar,
    "commitar": _ato_commitar,
    "empurrar": _ato_empurrar,
    "atualizar": _ato_atualizar,
    "descartar": _ato_descartar,
    "trazer": _ato_trazer,
    "clonar": _ato_clonar,
    "apagar": _ato_apagar,
    "sincronizar": _ato_caminho,
    "base": _ato_caminho,
    "mesclar": _ato_caminho,
    "sanear": _ato_sanear,
    "travar": _ato_travar,
}


def _ler_stdin_se_necessario(argv: Sequence[str], fluxo: TextIO | None) -> str:
    if fluxo is not None:
        return fluxo.read()
    ato_inicial = argv[0] if argv else ""
    if ato_inicial not in ATOS_COM_STDIN:
        return ""
    if sys.stdin.isatty():
        return ""
    return sys.stdin.read()


def _traduzir_excecao_infra(exc: Exception) -> Recusa:
    if isinstance(exc, ForgeIndisponivel):
        return Recusa(saida=3, codigo="forge-indisponivel", onde="forge", recebido=str(exc), regra="O forge precisa responder antes de efetivar a operação.", cura="Verifique a conectividade do forge antes de repetir.", proximo="ops verificar instancia stack:harness --regua declarado")
    if isinstance(exc, MainAndou):
        return Recusa(saida=2, codigo="main-andou", onde="forge", recebido=str(exc), regra="A main no forge avançou e recusou o avanço direto.", cura="Sincronize novamente a bancada sobre a main atual.", proximo="dev sincronizar bancada <repositorio> <card>")
    if isinstance(exc, BuscaIndisponivel):
        return Recusa(saida=3, codigo="busca-indisponivel", onde="busca", recebido=str(exc), regra="A interface da busca precisa responder para conferir os passes.", cura="Confira a saúde da busca antes de repetir.", proximo="ops verificar instancia stack:busca --regua declarado")
    if isinstance(exc, MoradaSemResposta):
        return Recusa(saida=3, codigo="morada-sem-resposta", onde="fichario", recebido=str(exc), regra="A morada do fichário precisa responder para gravar a transição.", cura="Confira a saúde da Olaria antes de repetir.", proximo="ops verificar instancia stack:harness --regua declarado")
    return Recusa(saida=5, codigo="indeterminavel", onde="forge", recebido=str(exc), regra="O servidor do forge devolveu recusa inesperada.", cura="Inspecione a resposta do servidor antes de repetir.", proximo="")


def _executar_pedido(pedido: PedidoDev, srv: _ServicosDespacho) -> ResultadoOperacao:
    handler = _DESPACHO.get(pedido.ato)
    if handler is None:
        rec = construir_recusa_uso(
            "dev",
            pedido.ato,
            DetalheRecusaUso(codigo="ato-desconhecido", recebido=pedido.ato),
            arvore=srv.arvore,
        )
        raise _erro_de_recusa(rec)
    return handler(pedido, srv)


def _resolver_adaptadores(
    c: ContextoChamadaDev,
    env: Mapping[str, str],
) -> tuple[Mudancas | None, Passes | None]:
    mudancas = c.mudancas
    passes = c.passes
    if not c.usar_adaptadores:
        return mudancas, passes
    from .adaptadores import (
        AdaptadorMudancas,
        AdaptadorPasses,
        ConfigAdaptadorMudancas,
        ConfigAdaptadorPasses,
    )

    if mudancas is None:
        mudancas = AdaptadorMudancas(ConfigAdaptadorMudancas(env=env))
    if passes is None:
        passes = AdaptadorPasses(ConfigAdaptadorPasses(env=env))
    return mudancas, passes


def executar_chamada(
    argv: Sequence[str],
    ctx: ContextoChamadaDev | None = None,
) -> int:
    """Ponto de entrada em processo da borda do verbo `dev`, exercitado pelo executável e pelos testes."""
    c = ctx if ctx is not None else ContextoChamadaDev()
    out = sys.stdout if c.stdout is None else c.stdout
    err = sys.stderr if c.stderr is None else c.stderr
    env = os.environ if c.env is None else c.env
    saidas_comuns = _saidas_catalogo_comum(c.arvore)

    resp_ajuda = avaliar_pedido_ajuda("dev", argv, arvore=c.arvore)
    if resp_ajuda.atendido:
        if resp_ajuda.stderr:
            err.write(resp_ajuda.stderr)
        if resp_ajuda.stdout:
            out.write(resp_ajuda.stdout)
        if resp_ajuda.recusa is not None:
            escrever_lista([resp_ajuda.recusa], fluxo=err)
        return resp_ajuda.saida

    stdin_texto = _ler_stdin_se_necessario(argv, c.stdin)
    try:
        pedido = parsear_pedido(argv, stdin_texto=stdin_texto, prog=c.prog, arvore=c.arvore)
        raiz = resolver_raiz_bancada(env)
        cadeira = env.get("PF_CADEIRA") or env.get("PF_SUJEITO") or "engenharia"
        mudancas_efetivas, passes_efetivos = _resolver_adaptadores(c, env)
        forge_efetivo = c.forge if c.forge is not None else Forge(ConfigForge(env=env))
        bancada_srv = ServicoBancada(
            ConfigBancada(
                raiz_bancada=raiz,
                forge=forge_efetivo,
                cadeira=cadeira,
                mudancas=mudancas_efetivas,
                arquivos_sessao=c.arquivos_sessao,
                env=env,
                usar_escritor=c.usar_escritor,
            )
        )
        resultado = _executar_pedido(
            pedido,
            _ServicosDespacho(bancada=bancada_srv, passes=passes_efetivos, arvore=c.arvore),
        )
    except ErroDev as exc:
        return _emitir_recusa(exc.para_recusa(), stderr=err, saidas_comuns=saidas_comuns)
    except (ForgeIndisponivel, MainAndou, BuscaIndisponivel, MoradaSemResposta, ErroForgeServidor) as exc:
        return _emitir_recusa(_traduzir_excecao_infra(exc), stderr=err, saidas_comuns=saidas_comuns)

    if pedido.como_json:
        payload = dict(resultado.dados or {})
        payload.setdefault("primeira_linha", resultado.primeira_linha)
        out.write(json.dumps(payload, ensure_ascii=False) + "\n")
    else:
        out.write(resultado.texto_stdout())
    out.flush()
    return resultado.saida


def main(argv: Sequence[str] | None = None, *, prog: str = "dev") -> int:
    """Ponto de entrada do executável `bin/dev`."""
    return executar_chamada(
        list(sys.argv[1:] if argv is None else argv),
        ContextoChamadaDev(prog=prog),
    )
