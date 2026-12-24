"""Desenho que a cadeira manda a `casa publicar`: vira a imagem que o escritor grava.

A imagem `<svg>` do draw.io passa como está. O `<mxfile>` inteiro e as células soltas, que mudam só o
que trazem sobre a versão aberta, passam antes pelo serviço de redesenho e pela conferência das setas,
que levam o rótulo de um tipo de ligação da Olaria. A Olaria continua a conferir a versão ao gravar: a
leitura daqui só antecipa a recusa.
"""
from __future__ import annotations

import base64
import copy
import json
import re
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from html import unescape
from typing import Any
from urllib.parse import unquote

from cliente_io.leitor import (
    INTEIRO_MAX,
    ClienteLeitor,
    ContextoChamada,
    ErroClienteLeitor,
    SeletorParte,
)
from cliente_io.recusa import Recusa
from cliente_io.redesenho import DesenhoRecusado, RedesenhoSemResposta, pedir_imagem

_ONDE = "casa publicar"
_LIMITE_BYTES = 1_048_576
_LIMITE_DA_PAGINA_ABERTA = 16 * _LIMITE_BYTES
_PRAZO_DA_LEITURA_MS = 2_500
_PRAZO_DAS_LIGACOES_MS = 10_000
_NOMES_NO_RECIBO = 12
_CELULAS = ("mxCell", "object", "UserObject")
_COMPLETADAS = (("--titulo", "titulo"), ("--pergunta", "pergunta"), ("--frase-leitura", "frase_leitura"))
_RE_PRIMEIRO_ELEMENTO = re.compile(r"\s*(?:<\?.*?\?>\s*|<!--.*?-->\s*)*<([A-Za-z][\w:.-]*)", re.DOTALL)
_RE_DECLARACAO_XML = re.compile(r"^\s*<\?xml.*?\?>", re.DOTALL)
_RE_MARCACAO = re.compile(r"<[^>]*>")
# O redesenho troca pela cor o nome que a paleta da Taipa declara; o que sobra na imagem não existe nela.
_RE_NOME_DE_COR = re.compile(rb"var\((--platafirma-[\w-]+)\)")
_RE_ROTULO_DE_LIGACAO = re.compile(r"^ {2}rotulo: (.+)$", re.MULTILINE)


@dataclass(slots=True)
class DesenhoPreparado:
    """Chamada pronta para o escritor e o que o recibo conta além dela."""

    argv: list[str]
    conteudo: bytes
    setas_soltas: tuple[str, ...] = ()
    mudancas: dict[str, list[str]] = field(default_factory=dict)
    cores_sem_troca: tuple[str, ...] = ()
    setas_fora_da_olaria: tuple[str, ...] = ()

    def linhas_do_recibo(self) -> str:
        """Uma linha por mudança havida, e um aviso por seta ou nome de cor que pede conserto."""
        linhas = [f"{nome}: {_resumir(itens)}\n" for nome, itens in self.mudancas.items() if itens]
        linhas += [f"aviso: a seta {ident} tem ponta sem caixa\n" for ident in self.setas_soltas]
        linhas += [f"aviso: a seta {seta} não leva rótulo de ligação da Olaria\n" for seta in self.setas_fora_da_olaria]
        linhas += [f"aviso: a cor {nome} não existe na paleta da casa e ficou sem troca\n" for nome in self.cores_sem_troca]
        return "".join(linhas)

    def campos_do_recibo(self) -> dict[str, dict[str, list[str]]]:
        """O que o recibo em JSON acrescenta; vazio quando nada mudou nem pede conserto."""
        if not (self.mudancas or self.setas_soltas or self.setas_fora_da_olaria):
            return {}
        return {
            "redesenho": {
                **self.mudancas,
                "setas soltas": list(self.setas_soltas),
                "setas fora da Olaria": list(self.setas_fora_da_olaria),
            }
        }


def preparar(argv: list[str], conteudo: bytes, env: Mapping[str, str]) -> DesenhoPreparado:
    """Troca o desenho da entrada pela imagem dele; levanta `Recusa` antes de qualquer gravação."""
    argv, tirar = _separar_tirar(argv)
    opcoes = _opcoes(argv)
    forma = _primeiro_elemento(conteudo)
    soltas = forma in _CELULAS or (bool(tirar) and not conteudo.strip())
    if tirar and (opcoes.get("--formato") != "drawio" or not soltas):
        raise _invalido("--tirar acompanha só células soltas, em --formato drawio")
    if opcoes.get("--formato") != "drawio" or not (soltas or forma == "mxfile"):
        return DesenhoPreparado(argv, conteudo)
    if len(conteudo) > _LIMITE_BYTES:
        raise Recusa(2, "tamanho-excedido", _ONDE)

    ident = opcoes.get("--id", "")
    if soltas and not ident:
        raise _invalido("célula solta muda um desenho que já existe: informe --id e --versao, ou mande o <mxfile> inteiro")
    aberto = _ler_versao_aberta(ident, opcoes.get("--versao", ""), env) if ident else {}
    era_drawio = aberto.get("formato") == "drawio"
    antes = str(aberto.get("conteudo") or "") if era_drawio else ""
    if soltas:
        if not era_drawio:
            raise _invalido("o desenho gravado não é do draw.io: mande o <mxfile> inteiro")
        mxfile = _juntar(antes, conteudo, tirar)
    else:
        mxfile = conteudo
    try:
        imagem = pedir_imagem(mxfile)
    except DesenhoRecusado as erro:
        raise Recusa(2, "desenho-nao-redesenhado", _ONDE, fatos={"motivo": str(erro)}) from erro
    except RedesenhoSemResposta as erro:
        raise Recusa(3, "redesenho-sem-resposta", _ONDE, fatos={"motivo": str(erro)}) from erro

    depois = mxfile.decode()
    fora_da_olaria = _conferir_setas(antes, depois, env)
    completadas = [
        termo
        for opcao, campo in _COMPLETADAS
        if opcao not in opcoes and aberto.get(campo)
        for termo in (opcao, str(aberto[campo]))
    ]
    return DesenhoPreparado(
        argv=[*argv, *completadas],
        conteudo=imagem.svg,
        setas_soltas=imagem.setas_soltas,
        mudancas=_comparar(antes, depois) if era_drawio else {},
        cores_sem_troca=_cores_sem_troca(imagem.svg),
        setas_fora_da_olaria=fora_da_olaria,
    )


def _cores_sem_troca(svg: bytes) -> tuple[str, ...]:
    return tuple(sorted({nome.decode() for nome in _RE_NOME_DE_COR.findall(svg)}))


def _conferir_setas(antes: str, depois: str, env: Mapping[str, str]) -> tuple[str, ...]:
    """Recusa a seta que entrou ou mudou de rótulo sem levar o de um tipo de ligação da Olaria.

    Devolve as que já estavam assim na versão aberta, para o recibo avisar sem travar a mudança de outra caixa.
    """
    rotulos = _rotulos_das_setas(depois)
    if not rotulos:
        return ()
    ligacoes = _ler_rotulos_de_ligacao(env)
    fora = {chave: rotulo for chave, rotulo in rotulos.items() if rotulo not in ligacoes}
    velhos = _rotulos_das_setas(antes) if fora and antes else {}
    novas = [f"{chave[1]} («{rotulo}»)" for chave, rotulo in fora.items() if velhos.get(chave) != rotulo]
    if novas:
        raise _invalido(
            f"rótulo de seta fora da Olaria: {_resumir(novas)}. Use o rótulo exato de um tipo de ligação "
            "(busca listar tipo-de-ligacao), declare na Olaria o que faltar e deixe sem rótulo a seta que só marca a ordem"
        )
    return tuple(f"{chave[1]} («{rotulo}»)" for chave, rotulo in fora.items())


def _rotulos_das_setas(conteudo: str) -> dict[tuple[int, str], str]:
    """Rótulo de cada seta, menos a que sai de losango, que traz a resposta da pergunta."""
    rotulos: dict[tuple[int, str], str] = {}
    for pagina, modelo in enumerate(_modelos(_abrir_xml(conteudo, "o desenho"))):
        elementos = {e.get("id", ""): e for e in modelo.findall("root/*")}
        celulas = {ident: _celula(e) for ident, e in elementos.items()}
        for ident, elemento in elementos.items():
            # O draw.io guarda o segundo rótulo da seta numa célula de dentro dela.
            dona = ident if celulas[ident].get("edge") == "1" else celulas[ident].get("parent", "")
            seta = celulas.get(dona)
            rotulo = _rotulo(elemento)
            if seta is None or seta.get("edge") != "1" or not rotulo:
                continue
            origem = celulas.get(seta.get("source", ""))
            if origem is None or "rhombus" not in origem.get("style", ""):
                rotulos[pagina, ident] = rotulo
    return rotulos


def _ler_rotulos_de_ligacao(env: Mapping[str, str]) -> frozenset[str]:
    try:
        resposta = ClienteLeitor().enviar_pedido(
            _contexto_de_leitura(env, _PRAZO_DAS_LIGACOES_MS), "ler_fichas_da_classe", {"classe": "tipo-de-ligacao"}
        )
    except ErroClienteLeitor as erro:
        raise _leitura_falhou("tipos de ligação", str(erro)) from erro
    resultado = resposta.get("resultado")
    texto = str(resultado.get("yaml") or "") if isinstance(resultado, Mapping) else ""
    rotulos = frozenset(rotulo.strip("'\"") for rotulo in _RE_ROTULO_DE_LIGACAO.findall(texto))
    if not rotulos:
        raise _leitura_falhou("tipos de ligação", "resposta sem resultado")
    return rotulos


def _contexto_de_leitura(env: Mapping[str, str], prazo_ms: int) -> ContextoChamada:
    # Sem a sessão: com ela, o leitor pode responder só que o texto já foi lido.
    return ContextoChamada(
        sujeito=env.get("PF_SUJEITO") or "",
        verbo="busca",
        origem_autenticada=_ONDE,
        origem_declarada=_ONDE,
        prazo_ms=prazo_ms,
    )


def _invalido(motivo: str) -> Recusa:
    return Recusa(2, "chave-invalida", _ONDE, fatos={"motivo": motivo})


def _separar_tirar(argv: list[str]) -> tuple[list[str], list[str]]:
    resto: list[str] = []
    tirar: list[str] = []
    fila = iter(argv)
    for termo in fila:
        nome, igual, valor = termo.partition("=")
        if nome != "--tirar":
            resto.append(termo)
            continue
        ident = valor if igual else next(fila, "")
        if not ident:
            raise _invalido("--tirar pede o identificador da caixa ou da seta")
        tirar.append(ident)
    return resto, tirar


def _opcoes(argv: list[str]) -> dict[str, str]:
    opcoes: dict[str, str] = {}
    fila = iter(argv[1:])
    for termo in fila:
        nome, igual, valor = termo.partition("=")
        if nome.startswith("--") and nome != "--json":
            opcoes[nome] = valor if igual else next(fila, "")
    return opcoes


def _primeiro_elemento(conteudo: bytes) -> str:
    achado = _RE_PRIMEIRO_ELEMENTO.match(conteudo.decode(errors="replace").lstrip("\ufeff"))
    return achado[1] if achado else ""


def _ler_versao_aberta(ident: str, versao: str, env: Mapping[str, str]) -> dict[str, Any]:
    """Lê o desenho como está gravado e recusa quando a versão dele não é a que a cadeira abriu."""
    chave = f"desenho:{ident}"
    if not versao:
        raise Recusa(2, "versao-ausente", _ONDE, fatos={"chave": chave})
    contexto = _contexto_de_leitura(env, _PRAZO_DA_LEITURA_MS)
    try:
        resposta = ClienteLeitor().ler(
            contexto, [chave], seletor=SeletorParte(inteiro=True, max_bytes=INTEIRO_MAX)
        )
    except ErroClienteLeitor as erro:
        raise _leitura_falhou("desenho", str(erro)) from erro
    itens = resposta.get("resultados") or [resposta]
    resultado = itens[0].get("resultado")
    if not isinstance(resultado, Mapping):
        recusa = itens[0].get("recusa") or {}
        if str(recusa.get("codigo", "")).endswith(("-inexistente", "-inexistentes")):
            raise _invalido(f"não há desenho gravado em {chave}")
        raise _leitura_falhou("desenho", str(recusa.get("codigo") or "resposta sem resultado"))
    try:
        aberto = json.loads(resultado.get("conteudo") or "")
        atual = int(aberto["versao"])
    except (ValueError, KeyError, TypeError) as erro:
        raise _leitura_falhou("desenho", "desenho ilegível") from erro
    if versao != str(atual):
        detalhe = f"versão enviada {versao}, versão atual {atual}"
        raise Recusa(2, "versao-divergente", _ONDE, detalhe, fatos={"chave": chave, "detalhe": detalhe})
    return aberto


def _leitura_falhou(o_que: str, causa: str) -> Recusa:
    return Recusa(3, "olaria-indisponivel", _ONDE, f"leitura de {o_que}: {causa}")


def _abrir_xml(texto: str, o_que: str) -> ET.Element:
    # Diagrama não declara tipo de documento, e a declaração é a porta das entidades expansíveis.
    if "<!DOCTYPE" in texto:
        raise _invalido(f"{o_que} declara um tipo de documento, e diagrama do draw.io não declara")
    try:
        return ET.fromstring(texto)
    except ET.ParseError as erro:
        linha, coluna = erro.position
        raise _invalido(f"{o_que}: o XML não abre na linha {linha}, coluna {coluna}") from erro


def _modelos(mxfile: ET.Element) -> list[ET.Element]:
    """Modelo de cada página, abrindo no lugar a que veio comprimida."""
    modelos = []
    for pagina in mxfile.findall("diagram"):
        comprimido = (pagina.text or "").strip()
        if pagina.find("mxGraphModel") is None and comprimido:
            try:
                bruto = base64.b64decode(comprimido)
                aberto = zlib.decompressobj(-zlib.MAX_WBITS).decompress(bruto, _LIMITE_DA_PAGINA_ABERTA)
                texto = unquote(aberto.decode(), errors="strict")
            except (ValueError, zlib.error) as erro:
                raise _invalido("uma página do desenho não se deixa descomprimir") from erro
            pagina.append(_abrir_xml(texto, "a página comprimida"))
            pagina.text = None
        modelos += pagina.findall("mxGraphModel")
    return modelos


def _celula(elemento: ET.Element) -> ET.Element:
    """A mxCell do elemento: ele mesmo ou a que vem dentro do embrulho com dados próprios."""
    if elemento.tag == "mxCell":
        return elemento
    dentro = elemento.find("mxCell")
    return dentro if dentro is not None else ET.SubElement(elemento, "mxCell")


def _juntar(antes: str, enviado: bytes, tirar: list[str]) -> bytes:
    """Aplica as retiradas e as células sobre o desenho aberto, sem tocar no resto."""
    mxfile = _abrir_xml(antes, "o desenho gravado")
    raizes = [raiz for modelo in _modelos(mxfile) if (raiz := modelo.find("root")) is not None]
    if len(raizes) != 1 or len(mxfile.findall("diagram")) != 1:
        raise _invalido("célula solta só muda desenho de uma página: mande o <mxfile> inteiro")
    raiz = raizes[0]
    try:
        texto = _RE_DECLARACAO_XML.sub("", enviado.decode().lstrip("\ufeff"))
    except UnicodeDecodeError as erro:
        raise _invalido("as células não estão em UTF-8") from erro
    novas = list(_abrir_xml(f"<root>{texto}</root>", "as células enviadas"))
    for nova in novas:
        if nova.tag not in _CELULAS or not nova.get("id"):
            raise _invalido(f"<{nova.tag}> solto não entra: mande mxCell, object ou UserObject com id")
    for ident in tirar:
        _retirar(raiz, ident)
    camada = _camada_padrao(raiz)
    for nova in novas:
        posicao = next((n for n, e in enumerate(raiz) if e.get("id") == nova.get("id")), None)
        if posicao is None:
            if _celula(nova).get("parent") is None:
                _celula(nova).set("parent", camada)
            raiz.append(nova)
        else:
            raiz[posicao] = _mesclar(raiz[posicao], nova)
    return ET.tostring(mxfile, encoding="unicode").encode()


def _camada_padrao(raiz: ET.Element) -> str:
    ids_da_raiz = {e.get("id") for e in raiz if _celula(e).get("parent") is None}
    return next((e.get("id", "1") for e in raiz if _celula(e).get("parent") in ids_da_raiz), "1")


def _retirar(raiz: ET.Element, ident: str) -> None:
    """Tira a célula, o que está dentro dela e as setas presas a qualquer uma das que saem."""
    if all(e.get("id") != ident for e in raiz):
        raise _invalido(f"--tirar {ident}: não há caixa nem seta com esse identificador")
    saem = {ident}
    while True:
        presas = {
            e.get("id", "")
            for e in raiz
            if saem & {_celula(e).get(p) for p in ("parent", "source", "target")}
        }
        if presas <= saem:
            break
        saem |= presas
    for elemento in [e for e in raiz if e.get("id") in saem]:
        raiz.remove(elemento)


def _mesclar(atual: ET.Element, nova: ET.Element) -> ET.Element:
    """Devolve a célula aberta com os atributos e a geometria que vieram; o omitido fica como estava."""
    if atual.tag == "mxCell" and nova.tag != "mxCell":
        embrulho = ET.Element(nova.tag, {"id": atual.get("id", ""), "label": atual.get("value", "")})
        interna = copy.deepcopy(atual)
        for atributo in ("id", "value"):
            interna.attrib.pop(atributo, None)
        embrulho.append(interna)
        atual = embrulho
    destino, origem = _celula(atual), _celula(nova)
    atributos = dict(origem.attrib)
    if atual is not destino:
        atributos.pop("id", None)
        if "value" in atributos:
            atual.set("label", atributos.pop("value"))
        if nova is not origem:
            atual.attrib.update(nova.attrib)
    destino.attrib.update(atributos)
    _mesclar_geometria(destino, origem.find("mxGeometry"))
    return atual


def _mesclar_geometria(destino: ET.Element, nova: ET.Element | None) -> None:
    if nova is None:
        return
    atual = destino.find("mxGeometry")
    if atual is None:
        destino.append(nova)
        return
    atual.attrib.update(nova.attrib)
    for parte in nova:
        for antiga in [p for p in atual if p.get("as") == parte.get("as")]:
            atual.remove(antiga)
        atual.append(parte)


@dataclass(frozen=True, slots=True)
class _Peca:
    nome: str
    seta: bool
    lugar: tuple[float | str, ...]


def _pecas(conteudo: str) -> dict[tuple[int, str], _Peca]:
    pecas: dict[tuple[int, str], _Peca] = {}
    for pagina, modelo in enumerate(_modelos(_abrir_xml(conteudo, "o desenho"))):
        elementos = {e.get("id", ""): e for e in modelo.find("root") or ()}
        nomes = {ident: _rotulo(e) or ident for ident, e in elementos.items()}
        for ident, elemento in elementos.items():
            celula = _celula(elemento)
            seta = celula.get("edge") == "1"
            if not seta and celula.get("vertex") != "1":
                continue
            nome = nomes[ident]
            if seta:
                pontas = [nomes.get(celula.get(p, ""), "?") for p in ("source", "target")]
                nome = f"seta {' → '.join(pontas)}"
            pecas[pagina, ident] = _Peca(nome, seta, _lugar(celula))
    return pecas


def _rotulo(elemento: ET.Element) -> str:
    bruto = elemento.get("label") or elemento.get("value") or ""
    return " ".join(unescape(_RE_MARCACAO.sub(" ", bruto)).split())


def _lugar(celula: ET.Element) -> tuple[float | str, ...]:
    geometria = celula.find("mxGeometry")
    if geometria is None:
        return ()
    return tuple(_numero(geometria.get(eixo, "0")) for eixo in ("x", "y"))


def _numero(texto: str) -> float | str:
    try:
        return float(texto)
    except ValueError:
        return texto


def _comparar(antes: str, depois: str) -> dict[str, list[str]]:
    velhas, novas = _pecas(antes), _pecas(depois)
    return {
        "entraram": [p.nome for chave, p in novas.items() if chave not in velhas],
        "saíram": [p.nome for chave, p in velhas.items() if chave not in novas],
        "mudaram de lugar": [
            p.nome
            for chave, p in novas.items()
            if not p.seta and chave in velhas and velhas[chave].lugar != p.lugar
        ],
    }


def _resumir(itens: list[str]) -> str:
    sobra = len(itens) - _NOMES_NO_RECIBO
    return "; ".join(itens[:_NOMES_NO_RECIBO]) + (f"; e mais {sobra}" if sobra > 0 else "")
