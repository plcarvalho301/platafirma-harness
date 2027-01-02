"""Parser e validação estrita de endereços do verbo `tarefas` antes da rede."""
from __future__ import annotations

import re
from dataclasses import dataclass

from cliente_io.recusa import Recusa

CAMPOS_CORPO: tuple[str, ...] = (
    "pedido",
    "problema",
    "resultado-esperado",
    "premissas",
    "diagnostico",
    "propostas",
    "riscos",
    "compromissos",
    "avaliacao",
)
CAMPOS_CORPO_SET: frozenset[str] = frozenset(CAMPOS_CORPO)

# O lote, o incidente e a ideia levam a sigla: `2027.0001.inc` na chave inteira, `inc-1` na curta.
_CARD = (
    r"(?:(?:(?:\d{4}|\d{2})\.)?\d+(?:\.(?:pe|inc|ideia))?"
    r"|(?:pe|inc|ideia)-(?:(?:\d{4}|\d{2})\.)?\d+)"
)
_RE_CARD_REF = re.compile(rf"^{_CARD}$")
_RE_TAREFA = re.compile(rf"^(?:card:)?({_CARD})\.(t\d+)$")
_RE_CAMPO = re.compile(rf"^(?:card:)?({_CARD})\.([a-z][a-z0-9-]*)$")
_RE_INSUMO = re.compile(r"^insumo:(\d+)$")
_RE_COMENTARIO = re.compile(r"^comentario:(\d+)$")
_RE_FLUXO = re.compile(r"^fluxo:([a-z][a-z0-9-]*)$")
_RE_FIGURA = re.compile(r"^figura:(\d+)$")
_RE_CHAVE_FICHA = re.compile(r"^[a-z][a-z0-9-]*:[a-z0-9][a-z0-9.:/_-]*$")
_RE_SLUG = re.compile(r"^[a-z][a-z0-9-]*$")
ENDERECOS_FIXOS: frozenset[str] = frozenset({"registro", "compromisso", "carimbo"})

FORMAS_ENDERECO_TEXTO = (
    "<n>, <ano>.<n>, pe-<n>, inc-<n>, ideia-<n>, card:<n>, <card>.<campo>, <card>.t<n>, "
    "insumo:<n>, comentario:<n>, fluxo:<slug>, figura:<n>, registro, compromisso ou carimbo"
)


@dataclass(frozen=True)
class Endereco:
    """Endereço tipado do rastreador após validação sintática."""

    tipo: str  # card, campo, tarefa, insumo, comentario, fluxo, figura, registro, compromisso, carimbo
    bruto: str
    ref: str  # referência normalizada (ex.: '5230', '5231.t1', '478', 'entregar-valor')
    card: str = ""
    campo: str = ""
    tarefa_num: str = ""

    @property
    def chave_canonica(self) -> str:
        if self.tipo == "card":
            return self.ref
        if self.tipo == "campo":
            return f"{self.card}.{self.campo}"
        if self.tipo == "tarefa":
            return f"{self.card}.{self.tarefa_num}"
        if self.tipo == "insumo":
            return f"insumo:{self.ref}"
        if self.tipo == "comentario":
            return f"comentario:{self.ref}"
        if self.tipo == "figura":
            return f"figura:{self.ref}"
        if self.tipo in ENDERECOS_FIXOS:
            return self.tipo
        return f"fluxo:{self.ref}"

    @property
    def classe(self) -> str:
        return "card" if self.tipo == "campo" else self.tipo


def _limpar_token(bruto: str) -> str:
    return (bruto or "").strip().lstrip("#")


def analisar_endereco(
    bruto: str,
    *,
    aceitos: tuple[str, ...] | None = None,
    ato: str = "",
) -> Endereco:
    """Analisa um endereço do rastreador; recusa em saída 2 antes da rede se malformado."""
    tok = _limpar_token(bruto)
    if not tok:
        raise Recusa(
            2,
            "argumento-ausente",
            onde=f"tarefas {ato}".strip(),
            recebido="",
            regra="verbo:tarefas#o-endereco",
            cura=f"Informe um endereço válido ({FORMAS_ENDERECO_TEXTO}).",
            proximo=f"tarefas {ato} --help".strip(),
            fatos={"esperado": FORMAS_ENDERECO_TEXTO},
        )

    m_insumo = _RE_INSUMO.fullmatch(tok)
    if m_insumo:
        end = Endereco(tipo="insumo", bruto=bruto, ref=m_insumo.group(1))
        return _conferir_tipo(end, aceitos, ato)

    m_com = _RE_COMENTARIO.fullmatch(tok)
    if m_com:
        end = Endereco(tipo="comentario", bruto=bruto, ref=m_com.group(1))
        return _conferir_tipo(end, aceitos, ato)

    m_fluxo = _RE_FLUXO.fullmatch(tok)
    if m_fluxo:
        end = Endereco(tipo="fluxo", bruto=bruto, ref=m_fluxo.group(1))
        return _conferir_tipo(end, aceitos, ato)

    m_fig = _RE_FIGURA.fullmatch(tok)
    if m_fig:
        end = Endereco(tipo="figura", bruto=bruto, ref=m_fig.group(1))
        return _conferir_tipo(end, aceitos, ato)

    if tok in ENDERECOS_FIXOS:
        end = Endereco(tipo=tok, bruto=bruto, ref=tok)
        return _conferir_tipo(end, aceitos, ato)

    m_tarefa = _RE_TAREFA.fullmatch(tok)
    if m_tarefa:
        card_ref, t_part = m_tarefa.group(1), m_tarefa.group(2)
        end = Endereco(
            tipo="tarefa",
            bruto=bruto,
            ref=f"{card_ref}.{t_part}",
            card=card_ref,
            tarefa_num=t_part,
        )
        return _conferir_tipo(end, aceitos, ato)

    # Antes do campo do corpo, porque `2026.2225.pe` também tem a forma de um campo.
    ref = (tok[5:] if tok.startswith("card:") else tok).lower()
    if _RE_CARD_REF.fullmatch(ref):
        end = Endereco(tipo="card", bruto=bruto, ref=ref, card=ref)
        return _conferir_tipo(end, aceitos, ato)

    m_campo = _RE_CAMPO.fullmatch(tok)
    if m_campo:
        card_ref, nome_campo = m_campo.group(1), m_campo.group(2)
        if nome_campo not in CAMPOS_CORPO_SET:
            raise Recusa(
                2,
                "valor-fora-da-lista",
                onde=f"tarefas {ato}".strip(),
                recebido=bruto,
                regra="verbo:tarefas#o-endereco",
                cura=(
                    f"Campo '{nome_campo}' desconhecido em '{bruto}'. "
                    f"Campos aceitos: {', '.join(CAMPOS_CORPO)}."
                ),
                proximo=f"tarefas {ato} --help".strip(),
                fatos={
                    "campo": "campo",
                    "valor": nome_campo,
                    "validos": ", ".join(CAMPOS_CORPO),
                },
            )
        end = Endereco(
            tipo="campo",
            bruto=bruto,
            ref=f"{card_ref}.{nome_campo}",
            card=card_ref,
            campo=nome_campo,
        )
        return _conferir_tipo(end, aceitos, ato)

    raise Recusa(
        2,
        "valor-fora-da-lista",
        onde=f"tarefas {ato}".strip(),
        recebido=bruto,
        regra="verbo:tarefas#o-endereco",
        cura=f"Endereço '{bruto}' fora do formato aceito ({FORMAS_ENDERECO_TEXTO}).",
        proximo=f"tarefas {ato} --help".strip(),
        fatos={
            "campo": "endereco",
            "valor": bruto,
            "validos": FORMAS_ENDERECO_TEXTO,
        },
    )


def _conferir_tipo(
    end: Endereco, aceitos: tuple[str, ...] | None, ato: str
) -> Endereco:
    if aceitos is None or end.tipo in aceitos:
        return end
    if ato == "apagar":
        dica = (
            "apagar aceita apenas insumo:<n>. "
            "Card fecha com 'tarefas encerrar <card> descartada', "
            "tarefa fecha com 'tarefas encerrar <card>.t<n> cancelada' "
            "e comentário não se apaga."
        )
    else:
        dica = (
            f"O ato '{ato}' não aceita endereço do tipo '{end.tipo}' "
            f"(aceitos: {', '.join(aceitos)})."
        )
    raise Recusa(
        2,
        "combinacao-invalida",
        onde=f"tarefas {ato}".strip(),
        recebido=end.bruto,
        regra="verbo:tarefas#o-endereco",
        cura=dica,
        proximo=f"tarefas {ato} --help".strip(),
        fatos={
            "combinacao": f"{ato} {end.tipo}",
            "recebido": end.bruto,
            "esperado": ", ".join(aceitos),
        },
    )


def normalizar_chave_com_classe(valor: str, classe: str, *, campo: str, ato: str) -> str:
    """Completa o prefixo `<classe>:` quando o chamador informa apenas o slug."""
    limpo = (valor or "").strip()
    if not limpo:
        raise Recusa(
            2,
            "valor-fora-da-lista",
            onde=f"tarefas {ato}".strip(),
            recebido=valor,
            regra="verbo:tarefas#o-documento",
            cura=f"O campo '{campo}' não aceita valor vazio.",
            proximo=f"tarefas {ato} --help".strip(),
            fatos={"campo": campo, "valor": valor, "validos": f"<slug> ou {classe}:<slug>"},
        )
    if ":" in limpo:
        prefixo, _, resto = limpo.partition(":")
        if prefixo != classe or not resto:
            raise Recusa(
                2,
                "valor-fora-da-lista",
                onde=f"tarefas {ato}".strip(),
                recebido=limpo,
                regra="verbo:tarefas#o-documento",
                cura=f"Em '{campo}', use slug ou chave da classe '{classe}:<slug>'.",
                proximo=f"tarefas {ato} --help".strip(),
                fatos={"campo": campo, "valor": limpo, "validos": f"{classe}:<slug>"},
            )
        return limpo
    if not _RE_SLUG.fullmatch(limpo):
        raise Recusa(
            2,
            "valor-fora-da-lista",
            onde=f"tarefas {ato}".strip(),
            recebido=limpo,
            regra="verbo:tarefas#o-documento",
            cura=f"Valor '{limpo}' inválido para '{campo}'; use slug ou {classe}:<slug>.",
            proximo=f"tarefas {ato} --help".strip(),
            fatos={"campo": campo, "valor": limpo, "validos": f"{classe}:<slug>"},
        )
    return f"{classe}:{limpo}"


def validar_chave_inteira(
    valor: str,
    *,
    campo: str,
    ato: str,
    aceita_classe_solta: bool = False,
) -> str:
    """Confere forma de chave inteira `<classe>:<slug>` ou `card:<chave>` (e classe solta em `gera`)."""
    limpo = (valor or "").strip()
    if aceita_classe_solta and _RE_SLUG.fullmatch(limpo):
        return limpo
    if _RE_CHAVE_FICHA.fullmatch(limpo):
        return limpo
    esperado = (
        "<classe>:<slug>, card:<chave> ou <classe>"
        if aceita_classe_solta
        else "<classe>:<slug> ou card:<chave>"
    )
    raise Recusa(
        2,
        "valor-fora-da-lista",
        onde=f"tarefas {ato}".strip(),
        recebido=limpo,
        regra="verbo:tarefas#o-documento",
        cura=f"Em '{campo}', informe a chave inteira ({esperado}).",
        proximo=f"tarefas {ato} --help".strip(),
        fatos={"campo": campo, "valor": limpo, "validos": esperado},
    )
