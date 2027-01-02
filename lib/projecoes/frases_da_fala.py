"""Compila a lista de frases e moldes do meta-motor para `projecoes/current/frases-da-fala.json`.

A fonte é o bloco de dados do documento de `ajuste:meta-motor:lista-de-frases`, na árvore de
platafirma-casa. Bloco inválido reprova a compilação, com todos os erros de uma vez. A ordem das
entradas no documento não tem sentido, e a projeção sai em ordem de nome.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from comparador_de_frases import Frase, Molde

from .desfechos import _CarregadorYamlEstrito

FICHA_DA_LISTA = "ajuste:meta-motor:lista-de-frases"
CAMINHO_DO_DOCUMENTO = Path("instancias/ajuste/meta-motor/lista-de-frases.md")
ENDERECO_DO_DOCUMENTO = f"platafirma-casa@{CAMINHO_DO_DOCUMENTO.as_posix()}"

_RE_BLOCO = re.compile(r"^```yaml[ \t]*\n(.*?)^```[ \t]*$", re.MULTILINE | re.DOTALL)
_RE_NOME = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
_RE_PEDACO = re.compile(r"<([a-z][a-z0-9_]*)[^<>]*>")
# A forma do valor de cada parte do laudo, com os pedaços variáveis já trocados por «0».
_VALOR_POR_PARTE = {
    "alvo": re.compile(r"[a-z][a-z0-9-]*:[a-z0-9][a-z0-9:._-]*"),
    "ficha": re.compile(r"[a-z][a-z0-9-]*:[a-z0-9][a-z0-9:._-]*"),
}
_PARTES = ("alvo", "ficha", "tripla")
_LUGARES = ("qualquer", "sozinha", "comeco-da-fala", "comeco-da-oracao")
_CAMPOS = frozenset({"nome", "parte", "valor", "procura", "tripla", "onde", "frases", "moldes"})
_CAMPOS_DA_TRIPLA = ("sujeito", "verbo", "objeto")
_SILENCIO = "nenhuma"
# O que o motor aceita numa procura, conforme biblioteca:meta-motor.
_PARTES_QUE_PROCURAM = ("alvo", "ficha")
_CAMPOS_DA_PROCURA = frozenset({"tipo", "classes", "filtros", "criterio", "limite", "termo"})
_TIPOS_DE_PROCURA = ("alvo-por-extenso", "nome-sem-chave", "grafia")
_CRITERIO = "mais-recente"
_TERMO = "resto-da-oracao"


class ErroCompilacaoFrases(RuntimeError):
    """A lista de frases não pode ser compilada."""

    def __init__(self, erros: list[str]) -> None:
        super().__init__(f"{ENDERECO_DO_DOCUMENTO}: " + "; ".join(erros))


def compilar_frases_da_fala(documento: Path) -> dict[str, Any]:
    """Lê o documento e devolve o endereço e a versão dele com as entradas conferidas."""
    try:
        bruto = documento.read_bytes()
        texto = bruto.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ErroCompilacaoFrases([f"documento ilegível: {exc}"]) from exc
    return {
        "documento": {"endereco": ENDERECO_DO_DOCUMENTO, "versao": _versao_git(bruto)},
        "entradas": _conferir_entradas(_ler_bloco(texto)),
    }


def _versao_git(conteudo: bytes) -> str:
    """O mesmo número que `busca ler` mostra como versão do documento."""
    return hashlib.sha1(b"blob %d\0" % len(conteudo) + conteudo, usedforsecurity=False).hexdigest()


def _ler_bloco(texto: str) -> list[Any]:
    blocos = _RE_BLOCO.findall(texto)
    if len(blocos) != 1:
        raise ErroCompilacaoFrases([f"o documento deve ter um bloco de dados yaml, e tem {len(blocos)}"])
    try:
        dados = yaml.load(blocos[0], Loader=_CarregadorYamlEstrito)  # noqa: S506
    except yaml.YAMLError as exc:
        raise ErroCompilacaoFrases([f"bloco de dados ilegível: {exc}"]) from exc
    if not isinstance(dados, Mapping) or set(dados) != {"entradas"}:
        raise ErroCompilacaoFrases(["o bloco de dados deve ter só a chave entradas"])
    entradas = dados["entradas"]
    if not isinstance(entradas, list) or not entradas:
        raise ErroCompilacaoFrases(["entradas deve ser uma lista com ao menos um item"])
    return entradas


def _conferir_entradas(brutas: list[Any]) -> list[dict[str, Any]]:
    erros: list[str] = []
    por_nome: dict[str, dict[str, Any]] = {}
    dona_da_frase: dict[tuple[str, str], str] = {}
    for posicao, bruta in enumerate(brutas, start=1):
        if not isinstance(bruta, Mapping):
            erros.append(f"entrada {posicao}: não é um mapa")
            continue
        nome = bruta.get("nome")
        if not isinstance(nome, str) or not _RE_NOME.fullmatch(nome):
            erros.append(f"entrada {posicao}: nome ausente ou fora da forma de slug")
            continue
        if nome in por_nome:
            erros.append(f"{nome}: nome repetido")
            continue
        entrada, erros_da_entrada = _conferir_entrada(bruta)
        erros.extend(f"{nome}: {erro}" for erro in erros_da_entrada)
        por_nome[nome] = entrada
        # A mesma frase em duas entradas da mesma parte faria a leitura depender da ordem da lista.
        for texto in (*entrada["frases"], *entrada["moldes"]):
            dona = dona_da_frase.setdefault((str(entrada["parte"]), _forma_de_comparar(texto)), nome)
            if dona != nome:
                erros.append(f"{nome}: {texto!r} já está em {dona}, na mesma parte")
    if erros:
        raise ErroCompilacaoFrases(erros)
    return [por_nome[nome] for nome in sorted(por_nome)]


def _conferir_entrada(bruta: Mapping[Any, Any]) -> tuple[dict[str, Any], list[str]]:
    erros = [f"campo desconhecido {campo!r}" for campo in bruta if campo not in _CAMPOS]
    frases = _ler_textos(bruta, "frases", Frase, erros)
    moldes = _ler_textos(bruta, "moldes", Molde, erros)
    if not frases and not moldes:
        erros.append("sem frase e sem molde")
    onde = bruta.get("onde", _LUGARES[0])
    if onde not in _LUGARES:
        erros.append(f"onde deve ser {', '.join(_LUGARES)}, e veio {onde!r}")
    parte = bruta.get("parte")
    if parte not in _PARTES:
        erros.append(f"parte deve ser {', '.join(_PARTES)}, e veio {parte!r}")
    entrada: dict[str, Any] = {
        "nome": bruta["nome"],
        "parte": parte,
        "onde": onde,
        "frases": frases,
        "moldes": moldes,
    }
    erros.extend(_conferir_destino_entrada(bruta, parte, (*frases, *moldes), entrada))
    return entrada, erros


def _conferir_destino_entrada(
    bruta: Mapping[Any, Any],
    parte: Any,
    padroes: tuple[str, ...],
    entrada: dict[str, Any],
) -> list[str]:
    if parte == "tripla":
        return _conferir_destino_tripla(bruta, entrada)
    erros: list[str] = []
    if "tripla" in bruta:
        erros.append(f"tripla só serve para a parte tripla, e a parte é {parte}")
    if ("valor" in bruta) == ("procura" in bruta):
        erros.append("a entrada deve trazer valor ou procura, e um só")
    forma = _VALOR_POR_PARTE.get(parte) if isinstance(parte, str) else None
    if "valor" in bruta:
        valor = entrada["valor"] = bruta["valor"]
        if forma is not None:
            erros.extend(_conferir_valor(valor, parte, forma, padroes))
    if "procura" in bruta:
        entrada["procura"], erros_da_procura = _conferir_procura(bruta["procura"], parte)
        erros.extend(erros_da_procura)
    return erros


def _conferir_destino_tripla(bruta: Mapping[Any, Any], entrada: dict[str, Any]) -> list[str]:
    erros: list[str] = []
    if "valor" in bruta or "procura" in bruta:
        erros.append("a entrada da parte tripla não pode trazer valor nem procura")
    if "tripla" not in bruta:
        erros.append("a entrada da parte tripla deve trazer o campo tripla")
        return erros
    tripla, erros_da_tripla = _conferir_tripla(bruta["tripla"])
    entrada["tripla"] = tripla
    erros.extend(erros_da_tripla)
    return erros


def _conferir_tripla(crua: Any) -> tuple[Any, list[str]]:
    if crua == _SILENCIO:
        return _SILENCIO, []
    if not isinstance(crua, Mapping):
        return None, ["tripla deve ser um mapa com sujeito, verbo ou objeto, ou o texto nenhuma"]
    erros = [f"tripla: campo desconhecido {campo!r}" for campo in crua if campo not in _CAMPOS_DA_TRIPLA]
    valores: dict[str, str | None] = {}
    for campo in _CAMPOS_DA_TRIPLA:
        bruto = crua.get(campo)
        if bruto is None:
            valores[campo] = None
        elif isinstance(bruto, str) and bruto.strip():
            valores[campo] = bruto.strip()
        else:
            valores[campo] = None
            erros.append(f"tripla: {campo} deve ser texto preenchido ou nulo, e veio {bruto!r}")
    if not any(valores.values()):
        erros.append("tripla: ao menos um de sujeito, verbo ou objeto deve estar preenchido")
    return valores, erros


def _conferir_valor(
    valor: Any, parte: str, forma: re.Pattern[str], padroes: tuple[str, ...]
) -> list[str]:
    if not isinstance(valor, str) or not forma.fullmatch(_RE_PEDACO.sub("0", valor)):
        return [f"valor {valor!r} não serve para a parte {parte}"]
    return _conferir_pedacos(valor, padroes)


def _conferir_procura(crua: Any, parte: Any) -> tuple[dict[str, Any], list[str]]:
    """Confere a procura e a devolve com todos os campos, que o motor exige mesmo quando vazios."""
    if not isinstance(crua, Mapping):
        return {}, ["procura não é um mapa"]
    erros = [f"procura: campo desconhecido {campo!r}" for campo in crua if campo not in _CAMPOS_DA_PROCURA]
    if parte not in _PARTES_QUE_PROCURAM:
        erros.append(f"procura só serve para {' e '.join(_PARTES_QUE_PROCURAM)}, e a parte é {parte}")
    tipo, classes, limite = crua.get("tipo"), crua.get("classes"), crua.get("limite")
    filtros = crua.get("filtros", {})
    criterio, termo = crua.get("criterio"), crua.get("termo")
    if tipo not in _TIPOS_DE_PROCURA:
        erros.append(f"procura: tipo deve ser {', '.join(_TIPOS_DE_PROCURA)}, e veio {tipo!r}")
    if not isinstance(classes, list) or not all(
        isinstance(classe, str) and _RE_NOME.fullmatch(classe) for classe in classes
    ):
        erros.append(f"procura: classes deve ser uma lista de slugs, e veio {classes!r}")
    if not isinstance(filtros, Mapping) or not all(
        isinstance(texto, str) and texto.strip() for par in filtros.items() for texto in par
    ):
        erros.append(f"procura: filtros deve ser um mapa de textos, e veio {filtros!r}")
    # `True` também é int, e não serve de limite.
    if type(limite) is not int or limite < 1:
        erros.append(f"procura: limite deve ser um inteiro a partir de 1, e veio {limite!r}")
    if criterio not in (None, _CRITERIO):
        erros.append(f"procura: criterio deve ser {_CRITERIO} ou nulo, e veio {criterio!r}")
    if termo not in (None, _TERMO):
        erros.append(f"procura: termo deve ser {_TERMO} ou nulo, e veio {termo!r}")
    elif termo is not None and parte != "ficha":
        erros.append("procura: termo só serve para a parte ficha")
    return {
        "tipo": tipo,
        "classes": classes,
        "filtros": filtros,
        "criterio": criterio,
        "limite": limite,
        "termo": termo,
    }, erros


def _ler_textos(
    bruta: Mapping[Any, Any], campo: str, tipo: type[Frase] | type[Molde], erros: list[str]
) -> list[str]:
    valores = bruta.get(campo, [])
    if not isinstance(valores, list):
        erros.append(f"{campo} deve ser uma lista")
        return []
    textos: list[str] = []
    for valor in valores:
        if not isinstance(valor, str) or not valor.strip():
            erros.append(f"{campo} tem item vazio ou que não é texto: {valor!r}")
            continue
        try:
            tipo(valor)
        except ValueError as exc:
            erros.append(str(exc))
            continue
        textos.append(valor)
    return textos


def _conferir_pedacos(valor: str, padroes: tuple[str, ...]) -> list[str]:
    """O valor que cita pedaço variável só se preenche se toda frase ou molde da entrada o trouxer."""
    citados = set(_RE_PEDACO.findall(valor))
    if not citados:
        return []
    return [
        f"{texto!r} não traz o pedaço variável que o valor cita"
        for texto in padroes
        if not citados <= set(_RE_PEDACO.findall(texto))
    ]


def _forma_de_comparar(texto: str) -> str:
    decomposto = unicodedata.normalize("NFD", " ".join(texto.split()).lower())
    return "".join(letra for letra in decomposto if not unicodedata.combining(letra))
