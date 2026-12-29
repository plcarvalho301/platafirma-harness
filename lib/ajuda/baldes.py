"""Ajuda de cada balde, montada do registro que o declara em `platafirma-core@registros/baldes`.

Campo, obrigatoriedade, repetição, valores, limite e padrão saem só do registro do balde. O registro
do verbo contribui com a frase de cada balde e com a forma de escrever cada valor.
"""
from __future__ import annotations

import hashlib
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from balde_guarda import BALDES_FORA_DA_GUARDA_DE_TESTE

from .degraus import TETO_ATO_BYTES

_RE_PADRAO_SO_CLASSE = re.compile(r"\^([a-z0-9-]+:)\.\+\$?")
_COMUNS_OBRIGATORIAS = (
    ("<texto>", "fato medido, logo depois do nome do balde"),
    ("--medido-em <AAAA-MM-DD>", "data da medição"),
    ("--onde <texto>", "onde foi medido"),
    ("--esperado <texto>", "estado ou comportamento esperado"),
)
_USO_COMUM = '"<texto>" --medido-em <AAAA-MM-DD> --onde "<onde>" --esperado "<esperado>"'


@dataclass(frozen=True, slots=True)
class AjudaDosBaldes:
    """Texto e frase de cada balde ativo; o registro ilegível tem frase e fica sem texto."""

    textos: Mapping[str, str] = field(default_factory=dict)
    frases: Mapping[str, str] = field(default_factory=dict)


def digest_dos_baldes(pasta: Path) -> str:
    """Digest dos arquivos de balde, que diz se a ajuda compilada ainda está em dia."""
    h = hashlib.sha256()
    for arq in sorted(pasta.glob("*.yaml")):
        h.update(arq.name.encode("utf-8"))
        h.update(b"\0")
        try:
            h.update(arq.read_bytes())
        except OSError:
            h.update(b"(ilegivel)")
        h.update(b"\0")
    return h.hexdigest()


def montar_ajuda_dos_baldes(
    pasta: Path | None,
    comando: str,
    declarado: Mapping[str, Any],
) -> AjudaDosBaldes:
    """Monta a ajuda dos baldes ativos de `pasta`.

    `comando` é a chamada até antes do nome do balde, e `declarado`, o bloco `campos_por_balde` do
    registro do verbo. Pasta ausente ou arquivo ilegível vira aviso na saída de erro, sem levantar.
    """
    if pasta is None or not pasta.is_dir():
        _avisar(f"registro dos baldes ausente ({pasta or 'sem árvore de platafirma-core'}); baldes sem ajuda própria")
        return AjudaDosBaldes()
    frases_declaradas = _mapa(declarado.get("frases"))
    formas = _mapa(declarado.get("formas"))
    textos: dict[str, str] = {}
    frases: dict[str, str] = {}
    for arq in sorted(pasta.glob("*.yaml")):
        registro = _ler_registro(arq)
        if registro is None:
            frases[arq.stem] = str(frases_declaradas.get(arq.stem) or arq.stem)
            continue
        if registro.get("status") != "ativo":
            continue
        slug = str(registro["balde"])
        frase = str(frases_declaradas.get(slug) or registro.get("nome") or slug)
        dona = str(_mapa(registro.get("governanca")).get("cadeira_dona") or "").removeprefix("cadeira:")
        frases[slug] = f"{frase} ({dona})" if dona else frase
        aviso = "" if slug in BALDES_FORA_DA_GUARDA_DE_TESTE else "; proibido mencionar testes"
        textos[slug] = _texto_do_balde(
            f"{comando} {slug}", f"{frases[slug]}{aviso}", registro["dados"], formas
        )
    return AjudaDosBaldes(textos=textos, frases=frases)


def _avisar(motivo: str) -> None:
    sys.stderr.write(f"ajuda: aviso: {motivo}\n")


def _mapa(valor: Any) -> Mapping[str, Any]:
    return valor if isinstance(valor, Mapping) else {}


def _ler_registro(arq: Path) -> Mapping[str, Any] | None:
    try:
        lido = yaml.safe_load(arq.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        _avisar(f"{arq.name} não se lê ({type(exc).__name__}); balde sem ajuda própria")
        return None
    if not isinstance(lido, Mapping) or not lido.get("balde") or not isinstance(lido.get("dados"), Mapping):
        _avisar(f"{arq.name} sem nome ou sem dados; balde sem ajuda própria")
        return None
    return lido


def _texto_do_balde(
    chamada: str,
    frase: str,
    dados: Mapping[str, Any],
    formas: Mapping[str, Any],
) -> str:
    obrigatorios = _mapa(dados.get("obrigatorios"))
    opcionais = _mapa(dados.get("opcionais"))
    linhas_de_opcao = [(opcao, f"obrigatório · {resumo}") for opcao, resumo in _COMUNS_OBRIGATORIAS]
    for campos, presenca in ((obrigatorios, "obrigatório"), (opcionais, "opcional")):
        for nome, bruto in campos.items():
            regra = _regra_do_campo(_mapa(bruto))
            linhas_de_opcao.append((f"--dado {nome}=", f"{presenca} · {regra}" if regra else presenca))
    largura = max(len(opcao) for opcao, _ in linhas_de_opcao)
    corpo = [f"  {opcao.ljust(largura)}  {resumo}" for opcao, resumo in linhas_de_opcao]

    exigidos = [_par_do_exemplo(nome, _mapa(bruto), formas) for nome, bruto in obrigatorios.items()]
    exemplo = " ".join([chamada, _USO_COMUM, *exigidos])

    def montar(linha_do_exemplo: str) -> str:
        linhas = [
            f"uso: {chamada} \"<texto>\" <opções>",
            "",
            f"admite {frase}",
            "",
            "opções:",
            *corpo,
            f"  as demais opções: {chamada.rsplit(' ', 1)[0]} --help",
            "",
            "exemplo (troque o que está entre < e >):",
            f"  {linha_do_exemplo}",
        ]
        return "\n".join(linhas) + "\n"

    for nome, bruto in opcionais.items():
        maior = f"{exemplo} {_par_do_exemplo(nome, _mapa(bruto), formas)}"
        if _bytes(montar(maior)) <= TETO_ATO_BYTES:
            exemplo = maior
    texto = montar(exemplo)
    if _bytes(texto) > TETO_ATO_BYTES:
        _avisar(f"ajuda de '{chamada}' tem {_bytes(texto)} bytes, acima de {TETO_ATO_BYTES}")
    return texto


def _bytes(texto: str) -> int:
    return len(texto.encode("utf-8"))


def _regra_do_campo(campo: Mapping[str, Any]) -> str:
    tipo = str(campo.get("tipo") or "")
    partes: list[str] = []
    if tipo.startswith("lista_"):
        partes.append(f"um por --dado, {campo.get('min_itens', 0)} a {campo.get('max_itens', 64)}")
    if tipo == "enum":
        partes.append("|".join(map(str, campo.get("valores") or ())))
    if tipo == "data":
        partes.append("AAAA-MM-DD")
    if tipo.endswith("chave_ficha"):
        classe = _classe_do_padrao(campo)
        chave = f"chave {classe}<slug>" if classe else "chave de ficha"
        partes.append(chave if campo.get("exigir_existencia", True) else f"{chave}, que pode ainda não existir")
    if campo.get("max") is not None:
        partes.append(f"até {campo['max']} caracteres")
    if campo.get("padrao") and not _classe_do_padrao(campo):
        partes.append(f"padrão {campo['padrao']}")
    return " · ".join(partes)


def _classe_do_padrao(campo: Mapping[str, Any]) -> str:
    """Prefixo `<classe>:` quando o padrão do campo só prende a classe da chave."""
    casou = _RE_PADRAO_SO_CLASSE.fullmatch(str(campo.get("padrao") or ""))
    return casou[1] if casou else ""


def _par_do_exemplo(nome: str, campo: Mapping[str, Any], formas: Mapping[str, Any]) -> str:
    return f"--dado {nome}={formas.get(nome) or _forma_pelo_tipo(nome, campo)}"


def _forma_pelo_tipo(nome: str, campo: Mapping[str, Any]) -> str:
    tipo = str(campo.get("tipo") or "")
    if tipo == "enum":
        return f"\"<{'|'.join(map(str, campo.get('valores') or ()))}>\""
    if tipo == "data":
        return "<AAAA-MM-DD>"
    if tipo.endswith("chave_ficha"):
        return f"{_classe_do_padrao(campo) or '<classe>:'}<slug>"
    return f'"<{nome}>"'
