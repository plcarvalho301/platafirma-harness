"""conteudo_casa.py — procura de uma frase nos documentos publicados e nos campos das fichas.

Atende `busca buscar casa --frase "<frase>"`. A comparação é toda da biblioteca
`comparador_de_frases`; aqui moram o que se lê, a autorização por classe e a ordem do retorno.
Nada aqui carrega o motor da biblioteca.

Contrato: platafirma-casa@referencias/instancias/verbo/busca.md, «A procura por frase na casa».
"""
from __future__ import annotations

import dataclasses
import json
import os
import re
import shlex
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from cliente_io.recusa import Recusa, Recusas, escrever_lista
from cliente_io.retrato import PRAZO_CHAMADA
from cliente_io.vedacao import eh_segredo, release_raiz
from comparador_de_frases import Frase

from . import catalogo_db as casa_db
from .pedido import ler_contexto

REGRA = "verbo:busca §A procura por frase na casa"
ALVO = "casa"
VALEM = "documentos-que-valem"
EXPLICAM = "documentos-que-explicam"
CAMPOS = "campos-das-fichas"
LIMITE_PADRAO = 10
LIMITE_MAXIMO = 100

_LARGURA_TRECHO = 160
_REPO_CASA = "platafirma-casa"
_CLASSE_SEGREDO = "segredo"
_EXTENSOES_DE_TEXTO = frozenset(
    {".csv", ".html", ".json", ".jsonl", ".md", ".sql", ".svg", ".toml", ".txt", ".yaml", ".yml"}
)
_FLAGS_DA_BIBLIOTECA = frozenset(
    {
        "--necessidade", "--sem-lint", "--k", "--texto", "--conceito", "--ordem-id", "--origem", "--geracao",
        "--previa", "--rastro", "--piso", "--piso-revisor", "--instrucao", "--filtro", "--juncao", "--explicar",
        "--sem-rerank", "--rerank", "--modelo", "--particao",
    }
)
_RE_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
_TITULOS = {
    VALEM: "documentos que valem",
    EXPLICAM: "documentos que explicam",
    CAMPOS: "campos das fichas",
}


@dataclass(frozen=True, slots=True)
class Pedido:
    """A frase pedida, o teto de achados por fonte e a forma do retorno."""

    frase: str
    limite: int = LIMITE_PADRAO
    como_json: bool = False


@dataclass(frozen=True, slots=True)
class Documento:
    """Um arquivo publicado, com a chave que o nomeia e a classe que autoriza a leitura."""

    chave: str
    classe: str
    classe_autorizada: str
    fonte: str
    repositorio: str
    endereco: str
    caminho: Path


# ==================================================================== a chamada
def chamada_pronta(frase: str) -> str:
    """A chamada que procura a frase nos documentos e nas fichas da casa."""
    return f"busca buscar {ALVO} --frase {shlex.quote(frase)}"


def _combinacao(recebido: str, cura: str, proximo: str) -> Recusa:
    return Recusa(
        2, "combinacao-invalida", onde="busca buscar", recebido=recebido, regra=REGRA, cura=cura, proximo=proximo
    )


def _limite(valor: str) -> int:
    try:
        n = int(valor)
    except ValueError:
        n = 0
    if not 1 <= n <= LIMITE_MAXIMO:
        raise Recusa(
            2,
            "flag-invalida",
            onde="busca buscar casa --limite",
            recebido=valor,
            regra=REGRA,
            fatos={"flag": "--limite"},
            cura=f"--limite pede um número de 1 a {LIMITE_MAXIMO} e vale para cada fonte",
            proximo=f'busca buscar casa --frase "<frase>" --limite {LIMITE_PADRAO}',
        )
    return n


def _separar(args: Sequence[str]) -> tuple[dict[str, str], list[str], bool]:
    """Separa as opções com valor, as palavras soltas e o pedido de JSON."""
    from ajuda.servir import construir_recusa_flag

    opcoes: dict[str, str] = {}
    soltas: list[str] = []
    como_json = False
    i = 0
    while i < len(args):
        nome, igual, colado = args[i].partition("=")
        i += 1
        if not nome.startswith("--"):
            soltas.append(args[i - 1])
        elif nome == "--json":
            como_json = True
        elif nome in ("--frase", "--limite", "--necessidade"):
            if not igual and i < len(args):
                colado = args[i]
                i += 1
            opcoes[nome] = colado
        elif nome in _FLAGS_DA_BIBLIOTECA:
            opcoes[nome] = colado
        else:
            raise construir_recusa_flag("busca", "buscar", nome)
    return opcoes, soltas, como_json


def receber(args: Sequence[str]) -> Pedido:
    """Valida a chamada e devolve o pedido; a recusa traz a chamada certa pronta."""
    opcoes, soltas, como_json = _separar(args)
    alvo = soltas[0] if soltas and soltas[0] in (ALVO, "biblioteca", "obra") else None
    frase = opcoes.get("--frase", "").strip()
    if alvo != ALVO:
        if alvo is not None:
            raise _combinacao(
                f"{alvo} --frase",
                "--frase procura nos documentos e nas fichas da casa; a biblioteca se busca pelo sentido, "
                "com --necessidade",
                f"busca buscar biblioteca --necessidade {shlex.quote(frase or '<assunto>')}",
            )
        raise _combinacao(
            "--frase", "--frase pede o alvo casa antes dela", chamada_pronta(frase or "<frase>")
        )
    alheias = sorted(set(opcoes) & _FLAGS_DA_BIBLIOTECA)
    if alheias:
        texto = frase or opcoes.get("--necessidade", "").strip() or "<frase>"
        raise _combinacao(
            f"casa {' '.join(alheias)}",
            f"{', '.join(alheias)} só vale na biblioteca; na casa, a procura é pela frase exata, com --frase",
            chamada_pronta(texto),
        )
    if not frase or len(soltas) > 1:
        raise Recusa(
            2,
            "argumento-ausente",
            onde="busca buscar casa --frase",
            recebido=" ".join(args),
            regra=REGRA,
            fatos={"argumento": "--frase", "formato": "<frase>"},
            cura="informe a frase inteira em --frase, entre aspas",
            proximo=chamada_pronta(" ".join([frase, *soltas[1:]]).strip() or "<frase>"),
        )
    limite = _limite(opcoes["--limite"]) if "--limite" in opcoes else LIMITE_PADRAO
    return Pedido(frase, limite, como_json)


# ==================================================================== o que se lê
def _arquivos_de_texto(base: Path) -> Iterator[tuple[str, Path]]:
    """Percorre a pasta sem seguir elo simbólico; devolve o caminho relativo e o arquivo."""
    pilha = [("", base)]
    while pilha:
        prefixo, pasta = pilha.pop()
        with os.scandir(pasta) as entradas:
            for entrada in entradas:
                if entrada.name.startswith(".") or entrada.is_symlink():
                    continue
                relativo = prefixo + entrada.name
                if entrada.is_dir(follow_symlinks=False):
                    pilha.append((relativo + "/", Path(entrada.path)))
                elif os.path.splitext(entrada.name)[1].lower() in _EXTENSOES_DE_TEXTO:
                    yield relativo, Path(entrada.path)


def _identificar(partes: list[str]) -> tuple[str, str, str]:
    """A chave, a classe e a classe que autoriza, tiradas do caminho dentro de `platafirma-casa`."""
    if partes[:2] == ["referencias", "classes"] and len(partes) > 2:  # noqa: PLR2004 -- pasta, pasta e arquivo
        slug = ":".join(partes[2:])
        return f"referencia:{slug}", "referencia", partes[2]
    dentro = partes[2:] if partes[:2] == ["referencias", "instancias"] else partes[1:]
    if len(dentro) > 1:
        return ":".join(dentro), dentro[0], dentro[0]
    return ":".join(partes), "referencia", "referencia"


def _documentos_da_casa(casa: Path) -> Iterator[Documento]:
    for raiz, fonte in (("instancias", VALEM), ("referencias", EXPLICAM)):
        for relativo, caminho in _arquivos_de_texto(casa / raiz):
            endereco = f"{raiz}/{relativo}"
            partes = os.path.splitext(endereco)[0].split("/")
            chave, classe, autoriza = _identificar(partes)
            yield Documento(chave, classe, autoriza, fonte, _REPO_CASA, endereco, caminho)


def _documentos_de_fora(current: Path, moldes: Mapping[str, Sequence[str]]) -> Iterator[Documento]:
    """Os arquivos que o cadastro aponta com `<slug>` nas outras árvores da release."""
    repositorios = sorted(
        p for p in current.iterdir() if p.name != ALVO and not p.name.startswith(".") and p.is_dir()
    )
    for classe, enderecos in moldes.items():
        for molde in enderecos:
            antes, marcador, depois = molde.partition("<slug>")
            pasta, _, comeco = antes.rpartition("/")
            if not marcador or not pasta or "<" in antes + depois or depois.lower() not in _EXTENSOES_DE_TEXTO:
                continue
            for repositorio in repositorios:
                base = repositorio / pasta
                if not base.is_dir():
                    continue
                for relativo, caminho in _arquivos_de_texto(base):
                    if relativo.startswith(comeco) and relativo.endswith(depois):
                        slug = relativo[len(comeco) : -len(depois)].replace("/", ":")
                        yield Documento(
                            f"{classe}:{slug}", classe, classe, VALEM,
                            f"platafirma-{repositorio.name}", f"{pasta}/{relativo}", caminho,
                        )


def levantar_documentos(current: Path, moldes: Mapping[str, Sequence[str]]) -> list[Documento]:
    """Todos os documentos da release, na ordem da chave, sem a classe nem o caminho de segredo."""
    casa = current / ALVO
    if not (casa / "instancias").is_dir() or not (casa / "referencias").is_dir():
        raise Recusa(
            3,
            "dependencia-indisponivel",
            onde="busca buscar casa",
            recebido=_REPO_CASA,
            regra=REGRA,
            fatos={"fonte": "documentos da casa na release"},
            cura="a release no ar não traz os documentos da casa",
            proximo="ops listar arvore-da-release release",
        )
    unicos: dict[str, Documento] = {}
    for doc in (*_documentos_da_casa(casa), *_documentos_de_fora(current, moldes)):
        if doc.classe_autorizada == _CLASSE_SEGREDO or eh_segredo(doc.endereco):
            continue
        unicos.setdefault(os.path.realpath(doc.caminho), doc)
    return sorted(unicos.values(), key=lambda d: (d.chave, d.repositorio, d.endereco))


# ==================================================================== a comparação
def _abrir_documento(doc: Documento, linha: int, com_dono: frozenset[str]) -> str:
    """A chamada que abre o documento na linha; `busca ler` só serve quando a chave leva a este arquivo."""
    pela_chave = doc.repositorio == _REPO_CASA and "/" in doc.endereco.split("/", 1)[1]
    if pela_chave and (doc.fonte == VALEM or doc.chave not in com_dono) and doc.endereco.endswith(".md"):
        return f"busca ler {shlex.quote(doc.chave)} --linhas {linha}-"
    return f"ops ler arvore-da-release {doc.repositorio} {shlex.quote(doc.endereco)} --linhas {linha}-"


def _contagem(fonte: str, *, lidos: int, casaram: int, limite: int) -> dict[str, Any]:
    return {"fonte": fonte, "lida": True, "lidos": lidos, "casaram": casaram, "fora": max(0, casaram - limite)}


def procurar_nos_documentos(
    frase: Frase, documentos: Sequence[Documento], limite: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Compara a frase com cada documento; devolve achados, contagem por fonte e avisos."""
    com_dono = frozenset(d.chave for d in documentos if d.fonte == VALEM and d.repositorio == _REPO_CASA)
    achados: dict[str, list[dict[str, Any]]] = {VALEM: [], EXPLICAM: []}
    lidos = dict.fromkeys(achados, 0)
    casaram = dict.fromkeys(achados, 0)
    avisos: list[str] = []
    for doc in documentos:
        try:
            texto = doc.caminho.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            avisos.append(f"não li {doc.repositorio}@{doc.endereco}: o arquivo está ilegível")
            continue
        lidos[doc.fonte] += 1
        comparacao = frase.comparar(texto, limite=1, largura=_LARGURA_TRECHO)
        if not comparacao.total:
            continue
        casaram[doc.fonte] += 1
        if len(achados[doc.fonte]) >= limite:
            continue
        primeiro = comparacao.achados[0]
        achados[doc.fonte].append(
            {
                "chave": doc.chave,
                "classe": doc.classe,
                "fonte": doc.fonte,
                "repositorio": doc.repositorio,
                "endereco": doc.endereco,
                "linha": primeiro.linha,
                "trecho": primeiro.trecho,
                "vezes": comparacao.total,
                "abrir": _abrir_documento(doc, primeiro.linha, com_dono),
            }
        )
    fontes = [_contagem(f, lidos=lidos[f], casaram=casaram[f], limite=limite) for f in achados]
    return [*achados[VALEM], *achados[EXPLICAM]], fontes, avisos


def _textos(valor: Any) -> Iterator[str]:
    """Os textos de dentro do campo, um a um; o identificador de outra ficha não é texto."""
    if isinstance(valor, str):
        if valor and not _RE_UUID.fullmatch(valor):
            yield valor
    elif isinstance(valor, Mapping):
        for item in valor.values():
            yield from _textos(item)
    elif isinstance(valor, list):
        for item in valor:
            yield from _textos(item)


def _chave_da_ficha(chave: str, classe: str) -> str:
    return chave if ":" in chave else f"{classe}:{chave}"


def _abrir_ficha(chave: str, classe: str) -> str:
    """A chamada que mostra o campo; em classe e dicionário, a consulta não traz a definição."""
    ato = "ler" if classe in {"shape", "dicionario"} else "consultar"
    return f"busca {ato} {shlex.quote(chave)}"


def procurar_nas_fichas(
    frase: Frase, linhas: Sequence[Mapping[str, Any]], limite: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Compara a frase com cada texto de cada campo; o achado é um campo de uma ficha."""
    ordenadas = sorted(
        linhas, key=lambda ln: (_chave_da_ficha(str(ln["chave"]), str(ln["classe"])), str(ln["campo"]))
    )
    achados: list[dict[str, Any]] = []
    casaram = 0
    for ln in ordenadas:
        vezes = 0
        trecho = ""
        for texto in _textos(ln["valor"]):
            comparacao = frase.comparar(texto, limite=1, largura=_LARGURA_TRECHO)
            if comparacao.total and not vezes:
                trecho = comparacao.achados[0].trecho
            vezes += comparacao.total
        if not vezes:
            continue
        casaram += 1
        if len(achados) < limite:
            chave = _chave_da_ficha(str(ln["chave"]), str(ln["classe"]))
            achados.append(
                {
                    "chave": chave,
                    "classe": str(ln["classe"]),
                    "fonte": CAMPOS,
                    "campo": str(ln["campo"]),
                    "trecho": trecho,
                    "vezes": vezes,
                    "abrir": _abrir_ficha(chave, str(ln["classe"])),
                }
            )
    return achados, _contagem(CAMPOS, lidos=len(ordenadas), casaram=casaram, limite=limite)


def procurar(sessao: casa_db.SessaoLeitura, pedido: Pedido, release: Path) -> dict[str, Any]:
    """Procura a frase nas três fontes, com a decisão de acesso tomada antes de qualquer leitura."""
    moldes = sessao.classes_com_documento_servido()
    documentos = levantar_documentos(release / "current", moldes)
    permitida = sessao.autorizar_lote([*moldes, *(d.classe_autorizada for d in documentos)])
    frase = Frase(pedido.frase)

    negados: dict[str, int] = {}
    for doc in documentos:
        if not permitida[doc.classe_autorizada]:
            negados[doc.classe_autorizada] = negados.get(doc.classe_autorizada, 0) + 1
    avisos = [f"acesso negado à classe {c}: {n} documento(s) não lido(s)" for c, n in sorted(negados.items())]

    legiveis = [d for d in documentos if permitida[d.classe_autorizada]]
    achados, fontes, ilegiveis = procurar_nos_documentos(frase, legiveis, pedido.limite)
    avisos.extend(ilegiveis)

    desfecho: str | None = None
    classes = [c for c in moldes if permitida[c] and c != _CLASSE_SEGREDO]
    try:
        das_fichas, contagem = procurar_nas_fichas(frase, sessao.textos_das_fichas(classes), pedido.limite)
        achados.extend(das_fichas)
    except (Recusa, Recusas) as exc:
        causa = exc.primeiro if isinstance(exc, Recusas) else exc
        desfecho = "fonte-nao-lida"
        contagem = {"fonte": CAMPOS, "lida": False, "lidos": 0, "casaram": 0, "fora": 0}
        avisos.append(f"não li os campos das fichas: {causa.cura or causa.codigo}")
    fontes.append(contagem)
    return {
        "versao": 1,
        "alvo": ALVO,
        "desfecho": desfecho,
        "frase": pedido.frase,
        "limite": pedido.limite,
        "total": sum(int(f["casaram"]) for f in fontes),
        "achados": achados,
        "fontes": fontes,
        "avisos": avisos,
    }


# ==================================================================== a saída
def _linha_da_fonte(fonte: Mapping[str, Any]) -> str:
    titulo = _TITULOS[str(fonte["fonte"])]
    if not fonte["lida"]:
        return f"{titulo}: não lidos"
    return f"{titulo}: {fonte['lidos']} lidos · {fonte['casaram']} com a frase · {fonte['fora']} fora desta lista"


def renderizar(ret: Mapping[str, Any]) -> str:
    """O retorno em texto: as contagens primeiro, depois cada achado com o trecho e a chamada."""
    linhas = [f"frase «{ret['frase']}» · total {ret['total']}"]
    linhas.extend(_linha_da_fonte(f) for f in ret["fontes"])
    for a in ret["achados"]:
        lugar = f"linha {a['linha']}" if "linha" in a else f"campo {a['campo']}"
        linhas += ["", f"{a['chave']} · {lugar} · {a['vezes']}x", f"  {a['trecho']}", f"  abrir: {a['abrir']}"]
    if any(f["fora"] for f in ret["fontes"]) and ret["limite"] < LIMITE_MAXIMO:
        linhas += ["", f"proximo: {chamada_pronta(str(ret['frase']))} --limite {LIMITE_MAXIMO}"]
    linhas.extend(f"aviso: {a}" for a in ret["avisos"])
    return "\n".join(linhas) + "\n"


def _indisponivel(rec: Recusa) -> Recusa:
    """Dá um código só à dependência fora do ar, qualquer que seja a peça que a acusou."""
    if rec.saida != 3 or rec.codigo == "dependencia-indisponivel":  # noqa: PLR2004 -- saída 3: a casa falhou
        return rec
    return Recusa(
        3,
        "dependencia-indisponivel",
        onde="busca buscar casa",
        recebido=rec.codigo,
        regra=REGRA,
        fatos={"fonte": "fichário"},
        cura=rec.cura or "sem o fichário não há decisão de acesso por classe nem lista completa",
        proximo="ops listar instancia",
    )


def executar(
    args: Sequence[str],
    *,
    saida: TextIO | None = None,
    erro: TextIO | None = None,
    env: Mapping[str, str] | None = None,
    release: Path | None = None,
    abrir_sessao: Callable[..., casa_db.SessaoLeitura] = casa_db.retrato,
) -> int:
    """Entrada de `busca buscar casa`, igual no caminho rápido e no comum."""
    saida = sys.stdout if saida is None else saida
    erro = sys.stderr if erro is None else erro
    raiz = release_raiz(release)
    try:
        pedido = receber(args)
        contexto, origem = ler_contexto(env)
        with abrir_sessao(
            dataclasses.asdict(contexto), ("ler", None), PRAZO_CHAMADA, origem=origem, release=raiz
        ) as sessao:
            ret = procurar(sessao, pedido, raiz)
    except Recusas as exc:
        return escrever_lista([_indisponivel(r) for r in exc.erros], fluxo=erro, verbo="busca", ato="buscar")
    except Recusa as rec:
        return escrever_lista([_indisponivel(rec)], fluxo=erro, verbo="busca", ato="buscar")
    saida.write(json.dumps(ret, ensure_ascii=False) + "\n" if pedido.como_json else renderizar(ret))
    saida.flush()
    return 0
