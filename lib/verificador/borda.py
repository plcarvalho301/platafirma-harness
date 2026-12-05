"""borda — conversão em passada única de `<verbo> verificar …` num `PedidoVerificacao` (card #4454).

Aplica o padrão Parse, don't validate: recusa flag desconhecida, caminho solto de sistema
de arquivos ou chave fora da gramática na saída 2, antes de abrir rede, banco ou disco.
Reaproveita `Recusa` de `lib/cliente_io/recusa.py` sem cópia.
"""
from __future__ import annotations

import re
from collections.abc import Sequence

from cliente_io.recusa import Recusa

from .tipos import (
    CLASSES_PRODUCAO_HOST,
    FORMAS_VERIFICACAO,
    REGUA_DECLARADO,
    PedidoVerificacao,
)

_REGRA_BORDA = "ato:verificar §Qual é a forma e a regra de unidade da chamada?"
_RE_CLASSE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_RE_CHAVE = re.compile(r"^[a-z0-9][a-z0-9-]*:[a-z0-9][a-z0-9._:/-]*$")
_RE_SUBSTRATO = re.compile(r"^[a-z0-9][a-z0-9._@-]*$")
_RE_DRIVE_WIN = re.compile(r"^[A-Za-z]:[\\/]")
_RE_SHA = re.compile(r"^[0-9a-fA-F]{7,40}$")
_RE_CARD = re.compile(r"^#?[sfeSFE]?\d+$")
_RE_CARD_DT = re.compile(
    r"^[dD][tT]-(?:\d{2}\.)?\d+(?:-(?:\d{2}\.)?\d+)*(?:-[a-zA-Z0-9][a-zA-Z0-9-]*)?$"
)
_RE_CARD_DT_CANONICA = re.compile(
    r"^(?:\d{2}|\d{4})\.\d+\.(?:dt|achado|desvio)$",
    re.IGNORECASE,
)


def _eh_caminho_solto(token: str) -> bool:
    return (
        token.startswith(("/", "./", "../", "~"))
        or token in (".", "..")
        or bool(_RE_DRIVE_WIN.match(token))
        or "\\" in token
    )


def _normalizar_chave(token: str, *, onde: str, verbo: str) -> str:
    limpo = token.strip()
    if not limpo or _eh_caminho_solto(limpo) or ".." in limpo:
        raise Recusa(
            2,
            "chave-invalida",
            onde=onde,
            recebido=token,
            regra=_REGRA_BORDA,
            cura="informe uma chave canônica <classe>:<slug>, nunca caminho de sistema de arquivos",
            proximo=f"{verbo} verificar <classe>:<slug> --regua <regua>",
        )
    if onde == "alvo" and limpo in CLASSES_PRODUCAO_HOST:
        return f"{limpo}:*"
    if onde == "alvo" and limpo.endswith(":*") and limpo[:-2] in CLASSES_PRODUCAO_HOST:
        return limpo
    if limpo.endswith(":") and ":" not in limpo[:-1]:
        classe = limpo[:-1]
        if _RE_CLASSE.fullmatch(classe):
            return f"shape:{classe}"
    if _RE_CHAVE.fullmatch(limpo):
        return limpo
    raise Recusa(
        2,
        "chave-invalida",
        onde=onde,
        recebido=token,
        regra=_REGRA_BORDA,
        cura="use a gramática <classe>:<slug> ou <classe>:",
        proximo=f"{verbo} verificar <classe>:<slug> --regua <regua>",
    )


def _normalizar_regua(token: str, *, verbo: str) -> str:
    """Valida e normaliza a chave de uma régua explícita (`gabarito|teste|bateria|suite:<slug>`)."""
    limpo = token.strip()
    if not limpo or _eh_caminho_solto(limpo) or ".." in limpo:
        raise Recusa(
            2,
            "chave-invalida",
            onde="--regua",
            recebido=token,
            regra=_REGRA_BORDA,
            cura="informe uma régua explícita (gabarito:<slug>, teste:<slug>, bateria:<slug> ou suite:<slug>), nunca caminho de arquivo",
            proximo=f"{verbo} verificar <alvo> --regua gabarito:<slug>",
        )
    if limpo == "declarado":
        return REGUA_DECLARADO
    if limpo.endswith(":") and ":" not in limpo[:-1]:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="--regua",
            recebido=token,
            regra=_REGRA_BORDA,
            cura="seletor implícito de classe não é aceito em --regua; informe uma régua explícita (gabarito:<slug>, teste:<slug>, bateria:<slug> ou suite:<slug>)",
            proximo=f"{verbo} verificar <alvo> --regua gabarito:<slug>",
        )
    if not _RE_CHAVE.fullmatch(limpo):
        raise Recusa(
            2,
            "chave-invalida",
            onde="--regua",
            recebido=token,
            regra=_REGRA_BORDA,
            cura="use uma chave de régua de verificação: gabarito:<slug>, teste:<slug>, bateria:<slug> ou suite:<slug>",
            proximo=f"{verbo} verificar <alvo> --regua gabarito:<slug>",
        )
    prefixo = limpo.split(":", 1)[0]
    if prefixo not in FORMAS_VERIFICACAO:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="--regua",
            recebido=token,
            regra=_REGRA_BORDA,
            cura="a régua deve nomear uma ficha ou suíte explícita com prefixo gabarito, teste, bateria ou suite; seletores implícitos não são aceitos",
            proximo=f"{verbo} verificar <alvo> --regua gabarito:<slug>",
        )
    return limpo


def _normalizar_card(token: str, *, verbo: str) -> str:
    limpo = token.strip()
    if limpo and _RE_CARD.fullmatch(limpo):
        return limpo.lstrip("#")
    if limpo and (_RE_CARD_DT.fullmatch(limpo) or _RE_CARD_DT_CANONICA.fullmatch(limpo)):
        return limpo.lower()
    raise Recusa(
        2,
        "flag-invalida",
        onde="flag --card",
        recebido=token,
        regra=_REGRA_BORDA,
        cura=(
            "informe o número do card (ex.: 4507) ou a chave de entrega pequena "
            "(ex.: dt-1654, dt-1640-1642, 2026.1751.dt, 2026.1751.achado ou 2026.1751.desvio) após --card"
        ),
        proximo=f"{verbo} verificar repositorio:<repo> <sha> --card 4507 --regua gabarito:admissao",
    )


def _normalizar_sha_main(token: str, *, verbo: str) -> str:
    limpo = token.strip()
    if not limpo or not _RE_SHA.fullmatch(limpo):
        raise Recusa(
            2,
            "flag-invalida",
            onde="flag --sha-main",
            recebido=token,
            regra=_REGRA_BORDA,
            cura="informe um SHA hexadecimal (7 a 40 caracteres) após --sha-main",
            proximo=f"{verbo} verificar repositorio:<repo> <sha> --sha-main <sha> --regua gabarito:admissao",
        )
    return limpo


def _extrair_valor_flag(verbo: str, nome: str, arg: str, proximo: str | None) -> tuple[str, bool]:
    if arg == nome:
        if not proximo or proximo.startswith("-"):
            raise Recusa(
                2,
                "flag-invalida",
                onde=f"flag {nome}",
                recebido=arg,
                regra=_REGRA_BORDA,
                cura=f"informe o valor após {nome}",
                proximo=f"{verbo} verificar <alvo> --regua gabarito:<slug>",
            )
        return proximo, True
    valor = arg.split("=", 1)[1]
    if not valor:
        raise Recusa(
            2,
            "flag-invalida",
            onde=f"flag {nome}",
            recebido=arg,
            regra=_REGRA_BORDA,
            cura=f"informe o valor em {nome}=<valor>",
            proximo=f"{verbo} verificar <alvo> --regua gabarito:<slug>",
        )
    return valor, False


def _consumir_flag(
    verbo: str,
    arg: str,
    proximo: str | None,
    *,
    reguas: list[str],
    extras: dict[str, str | None],
) -> tuple[bool, bool]:
    """Consome uma flag conhecida. Devolve (consumiu_proximo, como_json)."""
    if arg == "--json":
        return False, True
    if arg == "--regua" or arg.startswith("--regua="):
        valor, consumiu = _extrair_valor_flag(verbo, "--regua", arg, proximo)
        reguas.append(_normalizar_regua(valor, verbo=verbo))
        return consumiu, False
    if arg == "--card" or arg.startswith("--card="):
        valor, consumiu = _extrair_valor_flag(verbo, "--card", arg, proximo)
        extras["card"] = _normalizar_card(valor, verbo=verbo)
        return consumiu, False
    if arg == "--sha-main" or arg.startswith("--sha-main="):
        valor, consumiu = _extrair_valor_flag(verbo, "--sha-main", arg, proximo)
        extras["sha_main"] = _normalizar_sha_main(valor, verbo=verbo)
        return consumiu, False
    raise Recusa(
        2,
        "flag-invalida",
        onde="argumentos",
        recebido=arg,
        regra=_REGRA_BORDA,
        cura="flags aceitas em verificar: --regua <chave>, --card <n>, --sha-main <sha> e --json",
        proximo=f"{verbo} verificar <alvo> [--regua <chave>] [--card <n>] [--sha-main <sha>] [--json]",
    )


def converter_chamada(
    verbo: str,
    argv: Sequence[str],
    *,
    prazo_s: float = 60.0,
) -> PedidoVerificacao:
    """Valida e converte `argv` (após `verificar`) num `PedidoVerificacao` imutável."""
    verbo_limpo = verbo.strip().lower()
    if not verbo_limpo or not _RE_CLASSE.fullmatch(verbo_limpo):
        raise Recusa(
            2,
            "chave-invalida",
            onde="verbo",
            recebido=verbo,
            regra=_REGRA_BORDA,
            cura="informe um nome de verbo válido",
        )

    posicionais: list[str] = []
    reguas: list[str] = []
    extras: dict[str, str | None] = {"card": None, "sha_main": None}
    como_json = False
    idx = 0
    args = list(argv)

    while idx < len(args):
        arg = args[idx]
        if arg.startswith("-"):
            prox = args[idx + 1] if idx + 1 < len(args) else None
            consumiu, eh_json = _consumir_flag(
                verbo_limpo, arg, prox, reguas=reguas, extras=extras
            )
            if eh_json:
                como_json = True
            idx += 2 if consumiu else 1
            continue
        posicionais.append(arg)
        idx += 1

    if not posicionais:
        raise Recusa(
            2,
            "chave-invalida",
            onde="alvo",
            recebido="",
            regra=_REGRA_BORDA,
            cura="informe ao menos um alvo (<classe>:<slug>) ou substrato",
            proximo=f"{verbo_limpo} verificar <classe>:<slug> [--regua <chave>]",
        )

    substrato: str | None = None
    alvos_brutos = posicionais
    primeiro = posicionais[0]
    min_com_substrato = 2
    if (
        len(posicionais) >= min_com_substrato
        and ":" not in primeiro
        and primeiro not in CLASSES_PRODUCAO_HOST
        and not _eh_caminho_solto(primeiro)
        and _RE_SUBSTRATO.fullmatch(primeiro)
    ):
        substrato = primeiro
        alvos_brutos = posicionais[1:]

    revisao: str | None = None
    if len(alvos_brutos) >= min_com_substrato and alvos_brutos[0].startswith("repositorio:") and ":" not in alvos_brutos[1]:
        cand_sha = alvos_brutos[1].strip()
        if len(alvos_brutos) > min_com_substrato or not _RE_SHA.fullmatch(cand_sha):
            raise Recusa(
                2,
                "uso-invalido",
                onde="revisao",
                recebido=alvos_brutos[1],
                regra=_REGRA_BORDA,
                cura="após repositorio:<repo>, informe uma revisão SHA hexadecimal (7 a 40 caracteres)",
                proximo=f"{verbo_limpo} verificar {alvos_brutos[0]} <sha> --regua <regua>",
            )
        revisao = cand_sha
        alvos_brutos = [alvos_brutos[0]]

    alvos = tuple(_normalizar_chave(tok, onde="alvo", verbo=verbo_limpo) for tok in alvos_brutos)

    return PedidoVerificacao(
        verbo=verbo_limpo,
        substrato=substrato,
        alvos=alvos,
        reguas=tuple(reguas),
        como_json=como_json,
        prazo_s=prazo_s,
        revisao=revisao,
        sha=revisao,
        card=extras["card"],
        sha_main=extras["sha_main"],
    )
