# componente: componente:verbo-seg
"""Oculta a senha e a chave no comando do OpenSSL que vai para a trilha do verbo seg.

Com `--argumentos`, a entrada padrão é o comando, um argumento por vez separado por NUL, e a saída é a
linha dele com `<oculto>` no lugar do valor. A opção fica, para quem lê saber o que o comando fez.
"""
from __future__ import annotations

import re
import sys
from collections.abc import Callable, Sequence

MARCA = "<oculto>"

# O OpenSSL aceita a opção com um ou dois traços e o valor separado ou colado por `=`.
_RE_OPCAO = re.compile(r"(?P<opcao>--?(?P<nome>[^=]+))(?:=(?P<valor>.*))?", re.DOTALL)
# Endereço de chave em dispositivo: `pkcs11:object=x?pin-value=1234`.
_RE_PIN = re.compile(r"(?i)(pin-value=)[^&;]*")
_FONTES_SEM_SENHA = ("env:", "file:", "fd:")
_NOMES_DE_CHAVE = frozenset({"key", "pass", "secret"})
# As opções do `passwd` que levam valor. Todo outro argumento sem traço é a própria senha.
_COM_VALOR_NO_PASSWD = frozenset(
    {"salt", "in", "rand", "writerand", "provider", "provider-path", "propquery"}
)


def _ocultar_inteiro(_valor: str) -> str:
    return MARCA


def _ocultar_fonte(valor: str) -> str:
    """Oculta a senha escrita no comando e deixa a fonte que só diz onde ela está."""
    if valor == "stdin" or valor.startswith(_FONTES_SEM_SENHA):
        return valor
    return f"pass:{MARCA}" if valor.startswith("pass:") else MARCA


def _ocultar_par(par: str) -> str:
    nome, separador, _ = par.partition(":")
    e_chave = nome.lower().removeprefix("hex") in _NOMES_DE_CHAVE
    return f"{nome}:{MARCA}" if separador and e_chave else par


def _ocultar_par_com_fonte(par: str) -> str:
    nome, separador, fonte = par.partition(":")
    return f"{nome}:{_ocultar_fonte(fonte)}" if separador else par


def _ocultar_comando_do_dispositivo(comando: str) -> str:
    nome, separador, _ = comando.partition(":")
    return f"{nome}:{MARCA}" if separador else comando


_Ocultar = Callable[[str], str]
_POR_OPCAO: dict[str, _Ocultar] = {
    **dict.fromkeys(
        (
            "pass", "passin", "passout", "password", "passcerts", "dpass", "proxy_pass", "keypass",
            "newkeypass", "otherpass", "tls_keypass", "srv_keypass", "secret", "srv_secret",
        ),
        _ocultar_fonte,
    ),
    **dict.fromkeys(
        ("k", "K", "hmac", "psk", "srppass", "pwri_password", "secretkey"), _ocultar_inteiro
    ),
    **dict.fromkeys(("macopt", "kdfopt", "pkeyopt"), _ocultar_par),
    "pkeyopt_passin": _ocultar_par_com_fonte,
}
# Fora destes subcomandos, `-key` é o arquivo da chave.
_SO_NO_SUBCOMANDO: dict[str, dict[str, _Ocultar]] = {
    "ca": {"key": _ocultar_inteiro},
    "engine": dict.fromkeys(("pre", "post"), _ocultar_comando_do_dispositivo),
}


def _ocultar_no_passwd(argumentos: Sequence[str]) -> list[str]:
    """Oculta do primeiro argumento solto em diante, porque dali o `passwd` não lê mais opção."""
    e_valor = False
    for posicao, argumento in enumerate(argumentos):
        if not e_valor and (argumento == "--" or not argumento.startswith("-")):
            abertura = posicao + (argumento == "--")
            return [*argumentos[:abertura], *[MARCA] * (len(argumentos) - abertura)]
        e_valor = not e_valor and argumento.lstrip("-") in _COM_VALOR_NO_PASSWD
    return list(argumentos)


def ocultar_argumentos(argumentos: Sequence[str]) -> list[str]:
    """Troca pela marca o valor de senha e de chave em cada argumento de um comando do OpenSSL."""
    subcomando = next((a for a in argumentos if not a.startswith("-")), "")
    if subcomando == "passwd":
        depois = argumentos.index(subcomando) + 1
        return [*argumentos[:depois], *_ocultar_no_passwd(argumentos[depois:])]
    por_opcao = _POR_OPCAO | _SO_NO_SUBCOMANDO.get(subcomando, {})
    limpos: list[str] = []
    ocultar_valor: _Ocultar | None = None
    for argumento in argumentos:
        if ocultar_valor is not None:
            limpos.append(ocultar_valor(argumento))
            ocultar_valor = None
            continue
        opcao = _RE_OPCAO.fullmatch(argumento)
        ocultar = por_opcao.get(opcao["nome"]) if opcao else None
        if opcao is None or ocultar is None:
            limpos.append(_RE_PIN.sub(rf"\g<1>{MARCA}", argumento))
        elif opcao["valor"] is None:
            limpos.append(argumento)
            ocultar_valor = ocultar
        else:
            limpos.append(f"{opcao['opcao']}={ocultar(opcao['valor'])}")
    return limpos


def main(argv: Sequence[str]) -> int:
    """Filtra para a trilha o comando que chega na entrada padrão."""
    if list(argv) != ["--argumentos"]:
        sys.stderr.write("uso: ocultar_do_openssl.py --argumentos\n")
        return 2
    sys.stdin.reconfigure(encoding="utf-8", errors="surrogateescape")  # type: ignore[union-attr]
    sys.stdout.reconfigure(encoding="utf-8", errors="surrogateescape")  # type: ignore[union-attr]
    argumentos = sys.stdin.read().removesuffix("\0").split("\0")
    sys.stdout.write(" ".join(ocultar_argumentos(argumentos)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
