"""borda — conversão em passada única de `<verbo> verificar …` num `PedidoVerificacao` (card #4941).

Aplica o padrão Parse, don't validate: recusa flag desconhecida, caminho solto de sistema
de arquivos, combinação de vários alvos com várias réguas ou chave fora da gramática na saída 2, antes de abrir
rede, banco ou disco. Reaproveita `Recusa` de `lib/cliente_io/recusa.py` (teto de 200
caracteres em `recebido` e sanitização de tokens inline).
"""
from __future__ import annotations

import os
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from cliente_io.leitor import sanitizar_recebido
from cliente_io.recusa import Recusa

from .contexto import sessao_atual, sujeito_atual
from .tipos import (
    CHAVE_FIGURA_INLINE,
    CHAVE_PROSA_INLINE,
    CLASSE_FIGURA_INLINE,
    CLASSE_PROSA_INLINE,
    CLASSES_PRODUCAO_COLECAO_ACERVO,
    CLASSES_PRODUCAO_COLECAO_OPS,
    CLASSES_PRODUCAO_COLECAO_SEG,
    CLASSES_PRODUCAO_HOST,
    DENSIDADES_PROSA,
    FORMAS_VERIFICACAO,
    INTENTOS_PROSA,
    LINGUAS_PROSA,
    PRAZO_PADRAO_S,
    REGUA_DECLARADO,
    SUBSTRATOS_COPIA_VALIDOS,
    ContextoVerificacao,
    PedidoVerificacao,
)

_REGRA_BORDA = "ato:verificar §Qual é a forma e a regra de unidade da chamada?"
_RE_CLASSE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_RE_CHAVE = re.compile(r"^[a-z0-9][a-z0-9-]*:[a-z0-9][a-z0-9._:/@-]*$")
_RE_SUBSTRATO = re.compile(r"^[a-z0-9][a-z0-9._@-]*$")
_RE_DRIVE_WIN = re.compile(r"^[A-Za-z]:[\\/]")
_RE_SHA = re.compile(r"^[0-9a-fA-F]{7,40}$")
_RE_CARD = re.compile(r"^#?[sfeSFE]?\d+$")
_RE_CARD_NUM = re.compile(r"^#?\d+$")
_RE_CARD_PE = re.compile(r"^(?:pe-\d+|\d{4}\.\d+\.pe)$", re.IGNORECASE)
_RE_CARD_DT = re.compile(
    r"^[dD][tT]-(?:\d{2}\.)?\d+(?:-(?:\d{2}\.)?\d+)*(?:-[a-zA-Z0-9][a-zA-Z0-9-]*)?$"
)
_RE_CARD_DT_CANONICA = re.compile(
    r"^(?:\d{2}|\d{4})\.\d+\.[a-z][a-z0-9-]*$",
    re.IGNORECASE,
)
_RE_ITEM_LOUSA = re.compile(r"^[A-Za-z][A-Za-z0-9._:-]{2,127}$")
_SUBSTRATOS_CONHECIDOS = frozenset(
    {"instancia", "arvore-da-release", "fichario", "bancada", "balde", "banco", "indice"}
)


@dataclass(slots=True)
class _EstadoFlags:
    reguas: list[str] = field(default_factory=list)
    como_json: bool = False
    card: str | None = None
    sha_main: str | None = None
    servido: str | None = None
    orcamento_guarda_ms: int | None = None
    com_avisos: bool = False
    com_gabarito_movel: bool = False
    classe_prosa: str | None = None
    densidade: str | None = None
    intento: str | None = None
    lingua: str | None = None


def _eh_caminho_solto(token: str) -> bool:
    return (
        token.startswith(("/", "./", "../", "~"))
        or token in (".", "..")
        or bool(_RE_DRIVE_WIN.match(token))
        or "\\" in token
    )


def _normalizar_slug_card_alvo(cand: str) -> str | None:
    limpo = cand.strip()
    if _RE_CARD_NUM.fullmatch(limpo):
        return limpo.lstrip("#")
    if _RE_CARD_PE.fullmatch(limpo):
        return limpo.lower()
    return None


def _normalizar_alvo_card(limpo: str, token: str) -> str:
    slug = _normalizar_slug_card_alvo(limpo.split(":", 1)[1])
    if slug is None:
        raise Recusa(
            2,
            "chave-invalida",
            onde="alvo",
            recebido=sanitizar_recebido(token),
            regra=_REGRA_BORDA,
            cura="informe uma chave de card válida em card:<n> ou card:pe-<n> (ex.: tarefas verificar card:4748)",
            proximo="tarefas verificar card <n>",
        )
    return f"card:{slug}"


def _normalizar_alvo_copia(limpo: str, token: str, verbo: str) -> str:
    sub = limpo.split(":", 1)[1]
    if sub not in SUBSTRATOS_COPIA_VALIDOS:
        raise Recusa(
            2,
            "chave-invalida",
            onde="alvo",
            recebido=sanitizar_recebido(token),
            regra=_REGRA_BORDA,
            cura="substrato de cópia inválido; use copia, copia:balde, copia:banco ou copia:indice",
            proximo=f"{verbo} verificar copia",
        )
    return limpo


def _recusar_caminhos_soltos(posicionais: Sequence[str], verbo: str) -> None:
    for tok in posicionais:
        limpo = tok.strip()
        if _eh_caminho_solto(limpo) or ".." in limpo:
            raise Recusa(
                2,
                "chave-invalida",
                onde="alvo",
                recebido=sanitizar_recebido(tok),
                regra=_REGRA_BORDA,
                cura="informe uma chave canônica <classe>:<slug>, nunca caminho de sistema de arquivos",
                proximo=f"{verbo} verificar <classe>:<slug>",
            )


def _normalizar_posicionais_especiais(verbo: str, posicionais: list[str]) -> list[str] | None:
    _recusar_caminhos_soltos(posicionais, verbo)
    par = 2
    if verbo == "tarefas":
        if len(posicionais) == par and posicionais[0].strip() == "card":
            slug = _normalizar_slug_card_alvo(posicionais[1])
            if slug is not None:
                return [f"card:{slug}"]
            raise Recusa(
                2,
                "chave-invalida",
                onde="alvo",
                recebido=sanitizar_recebido(posicionais[1]),
                regra=_REGRA_BORDA,
                cura="informe um número ou chave de pequena entrega válida após 'card' (ex.: tarefas verificar card 4748 ou card pe-2142)",
                proximo="tarefas verificar card <n>",
            )
        if len(posicionais) == 1:
            slug = _normalizar_slug_card_alvo(posicionais[0])
            if slug is not None:
                return [f"card:{slug}"]
    if verbo == "acervo" and len(posicionais) == par and posicionais[0].strip() == "copia":
        sub = posicionais[1].strip()
        if sub in SUBSTRATOS_COPIA_VALIDOS:
            return [f"copia:{sub}"]
        raise Recusa(
            2,
            "chave-invalida",
            onde="alvo",
            recebido=sanitizar_recebido(posicionais[1]),
            regra=_REGRA_BORDA,
            cura="substrato de cópia inválido; use balde, banco ou indice",
            proximo="acervo verificar copia:balde",
        )
    if verbo == "casa" and len(posicionais) == 1:
        unico = posicionais[0].strip()
        if unico in ("-", CLASSE_PROSA_INLINE, CHAVE_PROSA_INLINE):
            return [CHAVE_PROSA_INLINE]
        if unico in (CLASSE_FIGURA_INLINE, CHAVE_FIGURA_INLINE):
            return [CHAVE_FIGURA_INLINE]
    return None


def _normalizar_chave(token: str, *, onde: str, verbo: str) -> str:
    limpo = token.strip()
    if not limpo or _eh_caminho_solto(limpo) or ".." in limpo:
        raise Recusa(
            2,
            "chave-invalida",
            onde=onde,
            recebido=sanitizar_recebido(token),
            regra=_REGRA_BORDA,
            cura="informe uma chave canônica <classe>:<slug>, nunca caminho de sistema de arquivos",
            proximo=f"{verbo} verificar <classe>:<slug> --regua <regua>",
        )
    classes_colecao = (
        CLASSES_PRODUCAO_COLECAO_OPS
        | CLASSES_PRODUCAO_HOST
        | CLASSES_PRODUCAO_COLECAO_SEG
        | CLASSES_PRODUCAO_COLECAO_ACERVO
    )
    if onde == "alvo" and limpo in classes_colecao:
        return f"{limpo}:*"
    if onde == "alvo" and limpo.endswith(":*") and limpo[:-2] in classes_colecao:
        return limpo
    if onde == "alvo" and verbo == "tarefas" and limpo.startswith("card:"):
        return _normalizar_alvo_card(limpo, token)
    if onde == "alvo" and limpo.startswith("copia:"):
        return _normalizar_alvo_copia(limpo, token, verbo)
    if limpo.endswith(":") and ":" not in limpo[:-1]:
        classe = limpo[:-1]
        if _RE_CLASSE.fullmatch(classe):
            return f"shape:{classe}"
    if _RE_CHAVE.fullmatch(limpo):
        return limpo
    if onde == "alvo" and _RE_CLASSE.fullmatch(limpo):
        return f"shape:{limpo}"
    raise Recusa(
        2,
        "chave-invalida",
        onde=onde,
        recebido=sanitizar_recebido(token),
        regra=_REGRA_BORDA,
        cura="use a gramática <classe>:<slug>, <classe>, <classe>: ou uma classe de produção alcançada",
        proximo=f"{verbo} verificar <classe>:<slug> --regua <regua>",
    )


def _normalizar_regua(token: str, *, verbo: str) -> str:
    """Valida e normaliza a chave de uma régua explícita (`gabarito|teste|bateria|suite|regra-direta:<slug>`)."""
    limpo = token.strip()
    if not limpo or _eh_caminho_solto(limpo) or ".." in limpo:
        raise Recusa(
            2,
            "chave-invalida",
            onde="--regua",
            recebido=sanitizar_recebido(token),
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
            recebido=sanitizar_recebido(token),
            regra=_REGRA_BORDA,
            cura="seletor implícito de classe não é aceito em --regua; informe uma régua explícita",
            proximo=f"{verbo} verificar <alvo> --regua gabarito:<slug>",
        )
    if not _RE_CHAVE.fullmatch(limpo):
        raise Recusa(
            2,
            "chave-invalida",
            onde="--regua",
            recebido=sanitizar_recebido(token),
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
            recebido=sanitizar_recebido(token),
            regra=_REGRA_BORDA,
            cura="a régua deve nomear uma ficha explícita com prefixo gabarito, teste, bateria, suite ou regra-direta",
            proximo=f"{verbo} verificar <alvo> --regua gabarito:<slug>",
        )
    return limpo


def _normalizar_card(token: str, *, verbo: str) -> str:
    limpo = token.strip()
    if limpo and _RE_CARD.fullmatch(limpo):
        return limpo.lstrip("#")
    if limpo and (_RE_CARD_DT.fullmatch(limpo) or _RE_CARD_DT_CANONICA.fullmatch(limpo)):
        return limpo.lower()
    if limpo.lower().startswith("card:") and _RE_CARD.fullmatch(limpo[len("card:"):]):
        return limpo[len("card:"):].lstrip("#")
    if limpo and _RE_ITEM_LOUSA.fullmatch(limpo):
        return limpo.replace(":", "-")
    raise Recusa(
        2,
        "flag-invalida",
        onde="flag --card",
        recebido=sanitizar_recebido(token),
        regra=_REGRA_BORDA,
        cura=(
            "informe após --card a chave do item de trabalho: o número do card (ex.: 4507), "
            "a chave de entrega pequena (ex.: dt-1654, 2026.1751.dt, 2026.0050.iface) "
            "ou a chave do item da lousa (ex.: turno:o20261209T015719-cf98db)"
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
            recebido=sanitizar_recebido(token),
            regra=_REGRA_BORDA,
            cura="informe um SHA hexadecimal (7 a 40 caracteres) após --sha-main",
            proximo=f"{verbo} verificar repositorio:<repo> <sha> --sha-main <sha> --regua gabarito:admissao",
        )
    return limpo


def _normalizar_servido(token: str, *, verbo: str) -> str:
    limpo = token.strip()
    if not limpo or "\x00" in limpo or "\n" in limpo or "\r" in limpo:
        raise Recusa(
            2,
            "flag-invalida",
            onde="flag --servido",
            recebido=sanitizar_recebido(token),
            regra=_REGRA_BORDA,
            cura="informe o carimbo ou blob servido da skill após --servido",
            proximo=f"{verbo} verificar instancia skill:<nome> --servido <blob>",
        )
    return limpo


def _normalizar_orcamento_ms(token: str, *, verbo: str) -> int:
    limpo = token.strip()
    if not limpo.isdigit() or int(limpo) <= 0:
        raise Recusa(
            2,
            "flag-invalida",
            onde="flag --orcamento-ms",
            recebido=sanitizar_recebido(token),
            regra=_REGRA_BORDA,
            cura="informe um inteiro positivo em milissegundos após --orcamento-ms",
            proximo=f"{verbo} verificar <alvo> --orcamento-ms 5000",
        )
    return int(limpo)


def _normalizar_classe_prosa(token: str, *, verbo: str) -> str:
    limpo = token.strip()
    if not limpo or not _RE_CLASSE.fullmatch(limpo):
        raise Recusa(
            2,
            "flag-invalida",
            onde="flag --classe",
            recebido=sanitizar_recebido(token),
            regra=_REGRA_BORDA,
            cura="informe um slug de classe válido em minúsculas, sem acento e com hífen após --classe (ex.: --classe capacidade)",
            proximo=f"{verbo} verificar prosa --classe capacidade",
        )
    return limpo


def _normalizar_alavanca_registro(
    token: str,
    *,
    flag: str,
    permitidos: frozenset[str],
    verbo: str,
) -> str:
    limpo = token.strip()
    if limpo not in permitidos:
        valores = ", ".join(sorted(permitidos))
        raise Recusa(
            2,
            "flag-invalida",
            onde=f"flag {flag}",
            recebido=sanitizar_recebido(token),
            regra=_REGRA_BORDA,
            cura=f"valor inválido para {flag}; valores aceitos: {valores}",
            proximo=f"{verbo} verificar prosa {flag} {sorted(permitidos)[0]}",
        )
    return limpo


def _extrair_valor_flag(verbo: str, nome: str, arg: str, proximo: str | None) -> tuple[str, bool]:
    if arg == nome:
        if not proximo or proximo.startswith("-"):
            raise Recusa(
                2,
                "flag-invalida",
                onde=f"flag {nome}",
                recebido=sanitizar_recebido(arg),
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
            recebido=sanitizar_recebido(arg),
            regra=_REGRA_BORDA,
            cura=f"informe o valor em {nome}=<valor>",
            proximo=f"{verbo} verificar <alvo> --regua gabarito:<slug>",
        )
    return valor, False


def _consumir_flag_prosa(
    verbo: str,
    arg: str,
    proximo: str | None,
    estado: _EstadoFlags,
) -> bool | None:
    if arg == "--classe" or arg.startswith("--classe="):
        valor, consumiu = _extrair_valor_flag(verbo, "--classe", arg, proximo)
        estado.classe_prosa = _normalizar_classe_prosa(valor, verbo=verbo)
        return consumiu
    opcoes_registro = (
        ("--densidade", "densidade", DENSIDADES_PROSA),
        ("--intento", "intento", INTENTOS_PROSA),
        ("--lingua", "lingua", LINGUAS_PROSA),
    )
    for nome_flag, attr, permitidos in opcoes_registro:
        if arg == nome_flag or arg.startswith(f"{nome_flag}="):
            valor, consumiu = _extrair_valor_flag(verbo, nome_flag, arg, proximo)
            setattr(
                estado,
                attr,
                _normalizar_alavanca_registro(valor, flag=nome_flag, permitidos=permitidos, verbo=verbo),
            )
            return consumiu
    return None


def _consumir_flag(
    verbo: str,
    arg: str,
    proximo: str | None,
    estado: _EstadoFlags,
) -> bool:
    """Consome uma flag conhecida e devolve se o argumento seguinte foi consumido."""
    if arg == "--json":
        estado.como_json = True
        return False
    if arg == "--avisos":
        estado.com_avisos = True
        return False
    if arg == "--gabarito-movel":
        estado.com_gabarito_movel = True
        return False
    if arg == "--regua" or arg.startswith("--regua="):
        valor, consumiu = _extrair_valor_flag(verbo, "--regua", arg, proximo)
        estado.reguas.append(_normalizar_regua(valor, verbo=verbo))
        return consumiu
    if arg == "--orcamento-ms" or arg.startswith("--orcamento-ms="):
        valor, consumiu = _extrair_valor_flag(verbo, "--orcamento-ms", arg, proximo)
        estado.orcamento_guarda_ms = _normalizar_orcamento_ms(valor, verbo=verbo)
        return consumiu
    if arg == "--card" or arg.startswith("--card="):
        valor, consumiu = _extrair_valor_flag(verbo, "--card", arg, proximo)
        estado.card = _normalizar_card(valor, verbo=verbo)
        return consumiu
    if arg == "--sha-main" or arg.startswith("--sha-main="):
        valor, consumiu = _extrair_valor_flag(verbo, "--sha-main", arg, proximo)
        estado.sha_main = _normalizar_sha_main(valor, verbo=verbo)
        return consumiu
    if arg == "--servido" or arg.startswith("--servido="):
        valor, consumiu = _extrair_valor_flag(verbo, "--servido", arg, proximo)
        estado.servido = _normalizar_servido(valor, verbo=verbo)
        return consumiu
    prosa_res = _consumir_flag_prosa(verbo, arg, proximo, estado)
    if prosa_res is not None:
        return prosa_res
    raise Recusa(
        2,
        "flag-invalida",
        onde="argumentos",
        recebido=sanitizar_recebido(arg),
        regra=_REGRA_BORDA,
        cura=(
            "flags aceitas em verificar: --regua <chave>, --orcamento-ms <n>, --card <n>, "
            "--sha-main <sha>, --servido <blob>, --classe <slug>, --densidade <slug>, "
            "--intento <slug>, --lingua <slug>, --avisos, --gabarito-movel e --json"
        ),
        proximo=(
            f"{verbo} verificar <alvo> [--regua <chave>] [--orcamento-ms <n>] [--json]"
        ),
    )


def _montar_contexto(
    verbo: str,
    *,
    prazo_s: float,
    env: Mapping[str, str] | None = None,
    pedido_id: str | None = None,
    sujeito_jwt: bytes | None = None,
) -> ContextoVerificacao:
    fonte = os.environ if env is None else env
    suj = sujeito_atual(fonte) or (fonte.get("USER") or "").strip() or "anonimo"
    ses = sessao_atual(fonte) or None
    prazo_ms = max(1, int(round(float(prazo_s) * 1000)))
    return ContextoVerificacao(
        verbo=verbo,
        sujeito=suj,
        sujeito_jwt=sujeito_jwt,
        pedido_id=pedido_id or uuid.uuid4().hex,
        sessao_id=ses,
        prazo_restante_ms=prazo_ms,
    )


def converter_chamada(
    verbo: str,
    argv: Sequence[str],
    *,
    prazo_s: float = PRAZO_PADRAO_S,
    conteudo_ensaio: bytes | None = None,
    permitir_multiplos_alvos: bool = True,
    env: Mapping[str, str] | None = None,
    pedido_id: str | None = None,
    sujeito_jwt: bytes | None = None,
) -> PedidoVerificacao:
    """Valida e converte `argv` (após `verificar`) num `PedidoVerificacao` imutável."""
    verbo_limpo = verbo.strip().lower()
    if not verbo_limpo or not _RE_CLASSE.fullmatch(verbo_limpo):
        raise Recusa(
            2,
            "chave-invalida",
            onde="verbo",
            recebido=sanitizar_recebido(verbo),
            regra=_REGRA_BORDA,
            cura="informe um nome de verbo válido",
        )

    posicionais: list[str] = []
    estado = _EstadoFlags()
    idx = 0
    args = list(argv)

    while idx < len(args):
        arg = args[idx]
        if arg.startswith("-") and not (verbo_limpo == "casa" and arg == "-"):
            prox = args[idx + 1] if idx + 1 < len(args) else None
            consumiu = _consumir_flag(verbo_limpo, arg, prox, estado)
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
            cura="informe ao menos um alvo (<classe>:<slug>), classe de produção ou substrato",
            proximo=f"{verbo_limpo} verificar <classe>:<slug> [--regua <chave>]",
        )

    substrato: str | None = None
    alvos_brutos = posicionais
    min_com_substrato = 2
    especiais = _normalizar_posicionais_especiais(verbo_limpo, posicionais)
    if especiais is not None:
        alvos_brutos = especiais
    else:
        primeiro = posicionais[0].strip()
        if (
            len(posicionais) == 1
            and ":" not in primeiro
            and primeiro in _SUBSTRATOS_CONHECIDOS
        ):
            substrato = primeiro
            alvos_brutos = [f"{primeiro}:*"]
        elif (
            len(posicionais) >= min_com_substrato
            and ":" not in primeiro
            and primeiro not in CLASSES_PRODUCAO_HOST
            and primeiro not in CLASSES_PRODUCAO_COLECAO_OPS
            and primeiro not in CLASSES_PRODUCAO_COLECAO_SEG
            and primeiro not in CLASSES_PRODUCAO_COLECAO_ACERVO
            and not _eh_caminho_solto(primeiro)
            and _RE_SUBSTRATO.fullmatch(primeiro)
        ):
            substrato = primeiro
            alvos_brutos = posicionais[1:]

    revisao: str | None = None
    if (
        len(alvos_brutos) >= min_com_substrato
        and alvos_brutos[0].startswith("repositorio:")
        and ":" not in alvos_brutos[1]
    ):
        cand_sha = alvos_brutos[1].strip()
        if len(alvos_brutos) > min_com_substrato or not _RE_SHA.fullmatch(cand_sha):
            raise Recusa(
                2,
                "chave-invalida",
                onde="revisao",
                recebido=sanitizar_recebido(alvos_brutos[1]),
                regra=_REGRA_BORDA,
                cura="após repositorio:<repo>, informe uma revisão SHA hexadecimal (7 a 40 caracteres)",
                proximo=f"{verbo_limpo} verificar {alvos_brutos[0]} <sha> --regua <regua>",
            )
        revisao = cand_sha
        alvos_brutos = [alvos_brutos[0]]

    alvos = tuple(_normalizar_chave(tok, onde="alvo", verbo=verbo_limpo) for tok in alvos_brutos)
    reguas_unicas = tuple(dict.fromkeys(estado.reguas))
    if len(alvos) > 1 and len(reguas_unicas) > 1:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="--regua",
            recebido=sanitizar_recebido(", ".join(reguas_unicas)),
            regra=_REGRA_BORDA,
            cura=(
                "não é permitido combinar vários alvos com várias réguas na mesma chamada; "
                "informe um único alvo para várias réguas ou uma única régua para vários alvos"
            ),
            proximo=f"{verbo_limpo} verificar {alvos[0]} --regua {reguas_unicas[0]}",
        )
    if not permitir_multiplos_alvos and len(alvos) > 1:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="alvo",
            recebido=sanitizar_recebido(", ".join(alvos)),
            regra=_REGRA_BORDA,
            cura="a unidade do ato verificar é um único alvo por chamada quando vários alvos estão desabilitados",
            proximo=f"{verbo_limpo} verificar {alvos[0]}",
        )

    contexto = _montar_contexto(
        verbo_limpo,
        prazo_s=prazo_s,
        env=env,
        pedido_id=pedido_id,
        sujeito_jwt=sujeito_jwt,
    )
    return PedidoVerificacao(
        verbo=verbo_limpo,
        substrato=substrato,
        alvos=alvos,
        reguas=reguas_unicas,
        como_json=estado.como_json,
        prazo_s=prazo_s,
        revisao=revisao,
        sha=revisao,
        card=estado.card,
        sha_main=estado.sha_main,
        servido=estado.servido,
        com_avisos=estado.com_avisos,
        com_gabarito_movel=estado.com_gabarito_movel,
        quesito=reguas_unicas[0] if len(reguas_unicas) == 1 else None,
        alvo=alvos[0],
        conteudo_ensaio=conteudo_ensaio,
        orcamento_guarda_ms=estado.orcamento_guarda_ms,
        classe_prosa=estado.classe_prosa,
        densidade=estado.densidade,
        intento=estado.intento,
        lingua=estado.lingua,
        contexto=contexto,
    )
