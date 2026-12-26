# componente: componente:verbo-seg
"""Oculta o valor de segredo na resposta do kcadm, o cliente administrativo do Keycloak.

Lê a resposta na entrada padrão e a devolve na saída padrão com `<oculto>` no lugar do valor de cada
campo de segredo. O nome do campo fica, para quem lê saber que o segredo existe.

O formato csv do kcadm não traz o nome das colunas. Para ele, `--valores-de <arquivo>` aponta a mesma
leitura em JSON: os valores dos campos de segredo saem dela e somem do csv onde aparecerem.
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

_TEXTO = r'"(?:[^"\\]|\\.)*"'
_RE_TEXTO = re.compile(_TEXTO)
_RE_CAMPO = re.compile(
    rf"(?P<nome>{_TEXTO})(?P<meio>\s*:\s*)"
    rf"(?P<valor>{_TEXTO}|\[\s*{_TEXTO}(?:\s*,\s*{_TEXTO})*\s*\])"
)
# Configuração de adaptador em XML ou na linguagem do WildFly: `name="secret">x<` e `secret=x`.
_RE_FORA_DO_JSON = re.compile(r"""(?i)((?:secret|password)["']?\s*[>=]\s*["']?)([^\s"'<>,;)]+)""")


def _guarda_segredo(nome: str) -> bool:
    limpo = re.sub(r"[^a-z0-9]", "", nome.lower())
    return limpo in _NOMES_DE_SEGREDO or limpo.endswith(_FINS_DE_SEGREDO)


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


def main(argv: Sequence[str]) -> int:
    """Filtra a entrada padrão; `--valores-de <arquivo>` traz a leitura em JSON que acompanha o csv."""
    sys.stdin.reconfigure(encoding="utf-8", errors="surrogateescape")  # type: ignore[union-attr]
    sys.stdout.reconfigure(encoding="utf-8", errors="surrogateescape")  # type: ignore[union-attr]
    texto = sys.stdin.read()
    if argv and argv[0] == "--valores-de":
        gemea = Path(argv[1]).read_text(encoding="utf-8", errors="surrogateescape")
        texto = ocultar_valores(texto, valores_de_segredo(gemea))
    sys.stdout.write(ocultar(texto))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
