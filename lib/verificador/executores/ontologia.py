"""ontologia — adaptador determinístico do verificador para a Olaria (cards #4398, #4941)."""
from __future__ import annotations

import re
import time
from collections.abc import Mapping, Sequence
from typing import Any

from cliente_io.recusa import Recusa

from ..emissao import resolver_versao_servico_real
from ..tipos import (
    GABARITOS_ONTOLOGIA,
    SERVICO_OLARIA,
    AlvoColhido,
    AlvoVerificado,
    AmbienteVerificacao,
    Apontamento,
    QuesitoResolvido,
    ReguaCasada,
    ReguaFicha,
    ResultadoJulgamento,
    VereditoItem,
)
from .olaria_http import OlariaSemResposta, TransporteOlaria

_REGRA_ONTOLOGIA = "ato:verificar §Contra que régua e como ocorre o casamento?"
_REGRA_ALVO = "ato:verificar §Como o veredito se forma?"
_ANCORA_PARENTESES_RE = re.compile(r"\(([^()\s]+#[^()\s]+)\)\s*$")
_TAM_PAR_RESPOSTA = 2
_HTTP_OK = 200
_HTTP_BAD_REQUEST = 400
_HTTP_UNAUTHORIZED = 401
_HTTP_FORBIDDEN = 403
_HTTP_UNPROCESSABLE = 422
_HTTP_SERVER_ERROR = 500
_HTTP_UNAVAILABLE = 503

_PROXIMO_POR_CODIGO: Mapping[str, str] = {
    "capacidade-inexistente": "busca listar capacidade",
    "estrato-inexistente": "busca listar shape",
    "classe-inexistente": "busca listar shape",
}

_LADOS = ("classe", "ficha")
_LADO_SEM_PECA = "nao-se-aplica"
_VEREDITO_DO_LADO: Mapping[str, tuple[str, str]] = {
    "conforme": ("sim", "conforme"),
    "divergente": ("nao", "divergente"),
    "nao-conferido": ("nao-sei", "inconclusivo"),
}


def _extrair_ancora(erro: Mapping[str, Any]) -> str:
    """Devolve apenas a âncora `<arquivo>#<ancora>` da regra, nunca o texto da regra."""
    ancora = str(erro.get("ancora") or "").strip()
    if ancora:
        return ancora
    regra = str(erro.get("regra") or "").strip()
    match = _ANCORA_PARENTESES_RE.search(regra)
    if match:
        return match.group(1)
    return str(erro.get("codigo") or "").strip()


def _recusa_olaria_indisponivel(alvo_chave: str, detalhe: str) -> Recusa:
    return Recusa(
        3,
        "dependencia-sem-resposta",
        onde="olaria",
        recebido=alvo_chave,
        regra=_REGRA_ONTOLOGIA,
        cura=f"a Olaria não respondeu durante a conferência: {detalhe}",
    )


def _abrir_transporte_olaria() -> TransporteOlaria:
    try:
        return TransporteOlaria.do_ambiente()
    except OlariaSemResposta as exc:
        raise _recusa_olaria_indisponivel("olaria", str(exc)) from exc


def _consultar_olaria(
    alvo: AlvoVerificado,
    ambiente: AmbienteVerificacao,
    *,
    gabarito: str,
    prazo_restante_s: float,
    transporte: TransporteOlaria | None = None,
) -> tuple[int, Mapping[str, Any]]:
    if prazo_restante_s <= 0:
        raise Recusa(
            5,
            "tempo-esgotado",
            onde="olaria",
            recebido=alvo.chave,
            regra=_REGRA_ONTOLOGIA,
            cura=f"prazo esgotado antes de consultar a Olaria para '{alvo.chave}'",
        )
    if ambiente.executor_olaria is not None:
        try:
            bruto = ambiente.executor_olaria(alvo.chave, gabarito=gabarito, prazo_s=prazo_restante_s)
        except Recusa:
            raise
        except (OSError, TimeoutError) as exc:
            raise _recusa_olaria_indisponivel(alvo.chave, str(exc)) from exc
        if isinstance(bruto, tuple) and len(bruto) == _TAM_PAR_RESPOSTA:
            status, corpo = bruto
            return int(status), corpo if isinstance(corpo, Mapping) else {}
        status = int(getattr(bruto, "status", _HTTP_UNAVAILABLE))
        corpo = getattr(bruto, "corpo", {})
        return status, corpo if isinstance(corpo, Mapping) else {}

    transporte = transporte or _abrir_transporte_olaria()
    try:
        status, corpo = transporte.raciocinar(alvo.chave, gabarito=gabarito, prazo_s=prazo_restante_s)
    except OlariaSemResposta as exc:
        raise _recusa_olaria_indisponivel(alvo.chave, str(exc)) from exc
    return int(status), corpo if isinstance(corpo, Mapping) else {}


def _item_ontologia(
    alvo_chave: str,
    estado_item: tuple[str, str],
    apontamentos: tuple[Apontamento, ...],
    meta: tuple[str, str, str],
    *,
    lado: str = "",
    nao_julgados: tuple[str, ...] = (),
) -> VereditoItem:
    resultado, constatacao = estado_item
    quesito_str, versao_servico, versao_regua = meta
    return VereditoItem(
        alvo=alvo_chave,
        resultado=resultado,
        constatacao=constatacao,
        apontamentos=apontamentos,
        modo="enquadrou",
        quesito=quesito_str,
        motor=SERVICO_OLARIA,
        versao_servico=versao_servico,
        versao_regua=versao_regua,
        contexto="gravado",
        metodo="deterministico",
        reutilizavel=True,
        lado=lado,
        nao_julgados=nao_julgados,
    )


def _codigo_alvo_inexistente(lista_erros: Sequence[Any]) -> str | None:
    for err in lista_erros:
        if not isinstance(err, Mapping):
            continue
        codigo = str(err.get("codigo") or "").strip()
        if codigo.endswith("-inexistente"):
            return codigo
    return None


def _apontar_erro(alvo_chave: str, erro: Mapping[str, Any]) -> Apontamento:
    return Apontamento(
        item=str(erro.get("codigo") or "divergencia"),
        alvo=alvo_chave,
        lugar=str(erro.get("onde") or alvo_chave),
        exigencia=_extrair_ancora(erro),
        severidade="bloqueante",
        cura=str(erro.get("cura") or ""),
    )


def _apontar_aviso(alvo_chave: str, aviso: Mapping[str, Any]) -> Apontamento:
    regra = str(aviso.get("regra") or _extrair_ancora(aviso)).strip()
    recebido = str(aviso.get("recebido") or "").strip()
    return Apontamento(
        item=f"{str(aviso.get('quesito') or '').strip()} {str(aviso.get('codigo') or 'aviso').strip()}".strip(),
        alvo=alvo_chave,
        lugar=str(aviso.get("onde") or alvo_chave),
        exigencia=f"{regra} (recebido: {recebido})" if recebido else regra,
        severidade="aviso",
        cura=str(aviso.get("cura") or ""),
    )


def _do_lado(corpo: Mapping[str, Any], campo: str, lado: str) -> list[Mapping[str, Any]]:
    itens = corpo.get(campo)
    if not isinstance(itens, list):
        return []
    return [i for i in itens if isinstance(i, Mapping) and i.get("lado") == lado]


def _itens_por_lado(
    alvo_chave: str, corpo: Mapping[str, Any], gabarito: str, versao_regua: str
) -> tuple[VereditoItem, ...]:
    """Um item para a classe e outro para a ficha; o que ninguém conferiu sai em não julgados, nunca conforme."""
    lados = corpo.get("lados")
    if corpo.get("gabarito") != gabarito or not isinstance(lados, Mapping):
        raise _recusa_olaria_indisponivel(alvo_chave, f"a Olaria não disse que usou o {gabarito}")
    meta = (gabarito, resolver_versao_servico_real(str(corpo.get("versao") or "")), versao_regua)
    itens: list[VereditoItem] = []
    for lado in _LADOS:
        resumo = lados.get(lado)
        estado = str(resumo.get("estado") or "") if isinstance(resumo, Mapping) else ""
        if estado == _LADO_SEM_PECA:
            continue
        if estado not in _VEREDITO_DO_LADO:
            raise _recusa_olaria_indisponivel(alvo_chave, f"a Olaria não disse o estado da {lado}")
        erros = tuple(_apontar_erro(alvo_chave, e) for e in _do_lado(corpo, "erros", lado))
        avisos = tuple(_apontar_aviso(alvo_chave, a) for a in _do_lado(corpo, "avisos", lado))
        itens.append(
            _item_ontologia(
                alvo_chave,
                _VEREDITO_DO_LADO[estado],
                (*erros, *avisos),
                meta,
                lado=lado,
                nao_julgados=(f"{lado}, que neste nível se confere por leitura",) if estado == "nao-conferido" else (),
            )
        )
    if itens:
        return tuple(itens)
    vazio = Apontamento(
        item="ONT0",
        alvo=alvo_chave,
        lugar=alvo_chave,
        exigencia="nenhuma classe, dicionário, tipo de ligação ou ficha devolvida pela Olaria",
        severidade="aviso",
        cura="confira se a capacidade ou estrato possui peças gravadas na Olaria",
    )
    return (_item_ontologia(alvo_chave, ("nao-sei", "inconclusivo"), (vazio,), meta),)


def _avaliar_resposta_olaria(
    alvo: AlvoVerificado,
    status: int,
    corpo: Mapping[str, Any],
    *,
    gabarito: str,
    versao_regua: str,
) -> tuple[VereditoItem, ...]:
    estado = str(corpo.get("estado") or "").strip()

    if status in (_HTTP_UNAUTHORIZED, _HTTP_FORBIDDEN):
        raise Recusa(
            4,
            "acesso-negado",
            onde="olaria",
            recebido=alvo.chave,
            regra=_REGRA_ONTOLOGIA,
            cura=f"a Olaria negou acesso à conferência (HTTP {status})",
        )
    if status == _HTTP_BAD_REQUEST:
        raise Recusa(
            2,
            "forma-invalida",
            onde="olaria",
            recebido=alvo.chave,
            regra=_REGRA_ONTOLOGIA,
            cura=f"a Olaria recusou o pedido por forma inválida (HTTP {status})",
        )
    if status == _HTTP_UNAVAILABLE or status >= _HTTP_SERVER_ERROR or estado == "fora-do-ar":
        motivos = corpo.get("motivos")
        detalhe = "; ".join(str(m) for m in motivos) if isinstance(motivos, list) and motivos else f"HTTP {status}"
        raise _recusa_olaria_indisponivel(alvo.chave, detalhe)

    if status not in (_HTTP_OK, _HTTP_UNPROCESSABLE):
        raise _recusa_olaria_indisponivel(f"HTTP {status}", f"resposta inesperada (HTTP {status})")

    erros_brutos = corpo.get("erros")
    lista_erros = list(erros_brutos) if isinstance(erros_brutos, list) else []
    # com o nível dito, o alvo foi achado: o erro terminado em -inexistente é achado da conferência
    alvo_ausente = status == _HTTP_UNPROCESSABLE and not corpo.get("gabarito")
    cod_ausente = _codigo_alvo_inexistente(lista_erros) if alvo_ausente else None
    if cod_ausente is not None:
        prox_err = next(
            (str(e.get("proximo") or "").strip() for e in lista_erros if isinstance(e, Mapping) and e.get("proximo")),
            "",
        )
        proximo = prox_err or _PROXIMO_POR_CODIGO.get(cod_ausente, f"busca consultar {alvo.slug}")
        raise Recusa(
            1,
            "alvo-inexistente",
            onde="alvo",
            recebido=alvo.chave,
            regra=_REGRA_ALVO,
            cura=f"o alvo '{alvo.chave}' não existe no fichário ({cod_ausente})",
            proximo=proximo,
        )

    return _itens_por_lado(alvo.chave, corpo, gabarito, versao_regua)


def executar_ontologia(
    regua_casada: ReguaCasada,
    alvos: Sequence[AlvoVerificado],
    ambiente: AmbienteVerificacao,
) -> tuple[VereditoItem, ...]:
    """Aciona POST /raciocinar na Olaria em modo leitura sem gravar fornada e traduz o retorno."""
    if regua_casada.servico != SERVICO_OLARIA:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="servico",
            recebido=regua_casada.servico,
            regra=_REGRA_ONTOLOGIA,
            cura=f"o adaptador da ontologia atende apenas '{SERVICO_OLARIA}'",
        )
    if len(regua_casada.chaves) != 1 or regua_casada.chaves[0] not in GABARITOS_ONTOLOGIA:
        raise Recusa(
            5,
            "sem-motor-deterministico",
            onde="regua",
            recebido=", ".join(regua_casada.chaves),
            regra=_REGRA_ONTOLOGIA,
            cura=f"a Olaria confere um destes por vez: {', '.join(GABARITOS_ONTOLOGIA)}",
        )

    gabarito = regua_casada.chaves[0]
    versao_regua = "+".join(f"{r.chave}@{r.versao}" for r in regua_casada.reguas)
    limite_mono = time.monotonic() + max(0.5, float(ambiente.prazo_s))
    transporte = _abrir_transporte_olaria() if ambiente.executor_olaria is None else None
    itens: list[VereditoItem] = []

    for alvo in alvos:
        resta = limite_mono - time.monotonic()
        status, corpo = _consultar_olaria(
            alvo,
            ambiente,
            gabarito=gabarito,
            prazo_restante_s=resta,
            transporte=transporte,
        )
        itens.extend(
            _avaliar_resposta_olaria(
                alvo,
                status,
                corpo,
                gabarito=gabarito,
                versao_regua=versao_regua,
            )
        )

    return tuple(itens)


class JulgadorOntologia:
    """Adaptador `JulgadorProtocol` para `servico:olaria:olaria`."""

    def __init__(self, ambiente: AmbienteVerificacao | None = None) -> None:
        self._ambiente = ambiente or AmbienteVerificacao()

    def julgar(self, quesito: QuesitoResolvido, alvo: AlvoColhido) -> ResultadoJulgamento:
        alvo_v = (
            alvo.dados
            if isinstance(alvo.dados, AlvoVerificado)
            else AlvoVerificado(
                chave=alvo.chave_canonica,
                classe=alvo.classe,
                slug=alvo.chave_canonica.split(":", 1)[-1],
                versao=alvo.retrato_colhido,
            )
        )
        regua = ReguaFicha(
            chave=quesito.chave,
            forma=quesito.forma,
            sobre=quesito.trata_de,
            contra_o_que=quesito.contra_o_que,
            garantido_por=SERVICO_OLARIA,
            versao=quesito.versao,
            itens=quesito.itens,
        )
        rc = ReguaCasada(
            forma=quesito.forma,
            servico=SERVICO_OLARIA,
            reguas=(regua,),
            contra_o_que=quesito.contra_o_que,
        )
        itens = executar_ontologia(rc, (alvo_v,), self._ambiente)
        abstencoes = tuple(i.lado or "ontologia-vazia" for i in itens if i.resultado == "nao-sei")
        return ResultadoJulgamento(
            servico=SERVICO_OLARIA,
            versao_servico=resolver_versao_servico_real(itens[0].versao_servico),
            apontamentos=tuple(ap for i in itens for ap in i.apontamentos),
            abstencoes_bloqueantes=abstencoes,
            modo="enquadrou",
            metodo="deterministico",
        )
