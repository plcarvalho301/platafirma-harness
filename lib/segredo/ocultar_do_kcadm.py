# componente: componente:verbo-seg
"""Oculta o valor de segredo na resposta e no comando do kcadm, o cliente administrativo do Keycloak.

Lê a resposta na entrada padrão e a devolve na saída padrão com `<oculto>` no lugar do valor de cada
campo de segredo. O nome do campo fica, para quem lê saber que o segredo existe.

O formato csv do kcadm não traz o nome das colunas. Para ele, `--valores-de <arquivo>` aponta a mesma
leitura em JSON: os valores dos campos de segredo saem dela e somem do csv onde aparecerem.

Com `--argumentos`, a entrada é o comando, um argumento por vez separado por NUL, e a saída é a linha
dele para a trilha, com o valor de senha e de segredo oculto.
"""
from __future__ import annotations

import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path

MARCA = "<oculto>"

# O nome do campo se compara em minúsculas e só com letras e algarismos: `client.secret.rotated`
# vira `clientsecretrotated`. `value` é o campo do valor em toda credencial do Keycloak.
_NOMES_DE_SEGREDO = frozenset(
    {"value", "token", "secretdata", "hashedsaltedvalue", "salt", "clientsecretrotated"}
)
_FINS_DE_SEGREDO = ("secret", "password", "privatekey", "accesstoken", "refreshtoken", "credential")
# No comando o nome vem com o caminho na frente (`credentials[0].value`) ou é opção (`--trustpass`).
_FINS_NO_COMANDO = (*_FINS_DE_SEGREDO, *_NOMES_DE_SEGREDO, "pass", "authorization")

_TEXTO = r'"(?:[^"\\]|\\.)*"'
_RE_TEXTO = re.compile(_TEXTO)
_RE_CAMPO = re.compile(
    rf"(?P<nome>{_TEXTO})(?P<meio>\s*:\s*)"
    rf"(?P<valor>{_TEXTO}|\[\s*{_TEXTO}(?:\s*,\s*{_TEXTO})*\s*\])"
)
# Configuração de adaptador em XML ou na linguagem do WildFly: `name="secret">x<` e `secret=x`.
_RE_FORA_DO_JSON = re.compile(r"""(?i)((?:secret|password)["']?\s*[>=]\s*["']?)([^\s"'<>,;)]+)""")
# Argumento do comando: `nome=valor`, e o corpo em JSON sozinho, depois de `nome=` ou colado em `-b`.
_RE_ATRIBUICAO = re.compile(r"(?P<nome>[^={}]+)=.*", re.DOTALL)
_RE_CORPO = re.compile(r"(?P<antes>-\w|[^={}]+=|)(?P<corpo>\s*[\[{].*)", re.DOTALL)
# O começo do mesmo corpo num comando juntado por espaço, em que o espaço separa os argumentos.
_RE_ABERTURA_DE_CORPO = re.compile(r"(?:-\w|[^\s={}]+=|)[^\S ]*(?=[\[{])")
_LEITOR_DE_CORPO = json.JSONDecoder()


def _so_letras_e_algarismos(nome: str) -> str:
    return re.sub(r"[^a-z0-9]", "", nome.lower())


def _guarda_segredo(nome: str) -> bool:
    limpo = _so_letras_e_algarismos(nome)
    return limpo in _NOMES_DE_SEGREDO or limpo.endswith(_FINS_DE_SEGREDO)


def _leva_segredo_no_comando(nome: str) -> bool:
    return _so_letras_e_algarismos(nome).endswith(_FINS_NO_COMANDO)


def _ocultar_campo(campo: re.Match[str]) -> str:
    if not _guarda_segredo(campo["nome"]):
        # Evento administrativo traz a representação do objeto como JSON dentro de um texto.
        if not campo["valor"].startswith('"') or '\\"' not in campo["valor"]:
            return campo[0]
        dentro = json.loads(campo["valor"], strict=False)
        limpo = ocultar(dentro)
        if limpo == dentro:
            return campo[0]
        return f"{campo['nome']}{campo['meio']}{json.dumps(limpo, ensure_ascii=False)}"
    valor = _RE_TEXTO.sub(lambda v: v[0] if v[0] == '""' else f'"{MARCA}"', campo["valor"])
    return f"{campo['nome']}{campo['meio']}{valor}"


def ocultar(texto: str) -> str:
    """Troca pela marca o valor de cada campo de segredo do texto, em JSON ou fora dele."""
    return _RE_FORA_DO_JSON.sub(rf"\g<1>{MARCA}", _RE_CAMPO.sub(_ocultar_campo, texto))


def valores_de_segredo(texto_json: str) -> set[str]:
    """Colhe do JSON os valores não vazios dos campos de segredo."""
    return {
        json.loads(literal, strict=False)
        for campo in _RE_CAMPO.finditer(texto_json)
        if _guarda_segredo(campo["nome"])
        for literal in _RE_TEXTO.findall(campo["valor"])
    } - {""}


def ocultar_valores(texto: str, valores: set[str]) -> str:
    """Troca pela marca cada valor dado, também nas formas com aspas escapadas ou dobradas."""
    formas = {f for v in valores for f in (v, json.dumps(v)[1:-1], v.replace('"', '""'))}
    for forma in sorted(formas, key=len, reverse=True):
        texto = texto.replace(forma, MARCA)
    return texto


def _ocultar_no_corpo(no: object, *, guarda: bool = False) -> object:
    if isinstance(no, dict):
        return {nome: _ocultar_no_corpo(v, guarda=guarda or _guarda_segredo(nome)) for nome, v in no.items()}
    if isinstance(no, list):
        return [_ocultar_no_corpo(v, guarda=guarda) for v in no]
    if guarda and no not in ("", None):
        return MARCA
    return ocultar(no) if isinstance(no, str) else no


def _ocultar_argumento(argumento: str) -> str:
    atribuicao = _RE_ATRIBUICAO.fullmatch(argumento)
    if atribuicao and _leva_segredo_no_comando(atribuicao["nome"]):
        return f"{atribuicao['nome']}={MARCA}"
    if argumento.startswith("-p") and argumento != "-p":
        return f"-p{MARCA}"
    com_corpo = _RE_CORPO.fullmatch(argumento)
    if not com_corpo:
        return ocultar(argumento)
    try:
        corpo = json.loads(com_corpo["corpo"])
    except ValueError:
        # Corpo que não é JSON não diz onde está o segredo: some inteiro.
        return f"{com_corpo['antes']}{MARCA}"
    limpo = _ocultar_no_corpo(corpo)
    if limpo == corpo:
        return argumento
    return f"{com_corpo['antes']}{json.dumps(limpo, ensure_ascii=False)}"


def separar_argumentos(comando: str) -> list[str]:
    """Refaz os argumentos de um comando que a trilha guardou juntados por espaço.

    O corpo em JSON volta inteiro, com os espaços dele. O que abre como JSON e não se lê vai até o fim
    do comando, porque não há como saber onde acaba.
    """
    argumentos: list[str] = []
    inicio = 0
    while True:
        fim = inicio
        if abertura := _RE_ABERTURA_DE_CORPO.match(comando, inicio):
            try:
                _, fim = _LEITOR_DE_CORPO.raw_decode(comando, abertura.end())
            except ValueError:
                fim = len(comando)
        espaco = comando.find(" ", fim)
        if espaco < 0:
            return [*argumentos, comando[inicio:]]
        argumentos.append(comando[inicio:espaco])
        inicio = espaco + 1


def ocultar_argumentos(argumentos: Sequence[str]) -> list[str]:
    """Troca pela marca o valor de senha e de segredo em cada argumento de um comando do kcadm."""
    limpos: list[str] = []
    e_valor_de_segredo = False
    for argumento in argumentos:
        if e_valor_de_segredo:
            limpos.append(MARCA)
            e_valor_de_segredo = False
            continue
        limpos.append(_ocultar_argumento(argumento))
        # `-p` é a senha nova em `set-password`; as demais opções de segredo só têm a forma longa.
        e_valor_de_segredo = argumento == "-p" or (
            argumento.startswith("--") and "=" not in argumento and _leva_segredo_no_comando(argumento)
        )
    return limpos


def main(argv: Sequence[str]) -> int:
    """Filtra a entrada padrão: a resposta do kcadm ou, com `--argumentos`, o comando dele.

    `--valores-de <arquivo>` traz a leitura em JSON que acompanha o csv.
    """
    sys.stdin.reconfigure(encoding="utf-8", errors="surrogateescape")  # type: ignore[union-attr]
    sys.stdout.reconfigure(encoding="utf-8", errors="surrogateescape")  # type: ignore[union-attr]
    texto = sys.stdin.read()
    if argv and argv[0] == "--argumentos":
        sys.stdout.write(" ".join(ocultar_argumentos(texto.removesuffix("\0").split("\0"))))
        return 0
    if argv and argv[0] == "--valores-de":
        gemea = Path(argv[1]).read_text(encoding="utf-8", errors="surrogateescape")
        texto = ocultar_valores(texto, valores_de_segredo(gemea))
    sys.stdout.write(ocultar(texto))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
