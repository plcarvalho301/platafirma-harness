"""ontologia — adaptador determinístico do verificador para a Olaria (cards #4398, #4941)."""
from __future__ import annotations

import re
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from cliente_io.recusa import Recusa

from ..emissao import resolver_versao_servico_real
from ..tipos import (
    CHAVE_GABARITO_ONTOLOGIA,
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


def _importar_cliente_olaria() -> Any:
    bin_dir = str(Path(__file__).resolve().parents[3] / "bin")
    if bin_dir not in sys.path:
        sys.path.insert(0, bin_dir)
    from _olaria import cliente

    return cliente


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


def _abrir_cliente_olaria(prazo_s: float) -> tuple[Any, Any]:
    cliente_mod = _importar_cliente_olaria()
    try:
        amb_olaria = cliente_mod.Ambiente.do_ambiente()
        cli = cliente_mod.Cliente(amb_olaria, prazo_s=prazo_s)
    except (
        cliente_mod.AmbienteIncompleto,
        cliente_mod.SemConexao,
        cliente_mod.SemResposta,
        cliente_mod.PrazoAcabou,
        OSError,
        TimeoutError,
    ) as exc:
        raise _recusa_olaria_indisponivel("olaria", str(exc)) from exc
    return cliente_mod, cli


def _consultar_olaria(
    alvo: AlvoVerificado,
    ambiente: AmbienteVerificacao,
    *,
    prazo_restante_s: float,
    cliente_reuso: tuple[Any, Any] | None = None,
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
            bruto = ambiente.executor_olaria(alvo.chave, prazo_s=prazo_restante_s)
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

    cliente_mod, cli = cliente_reuso or _abrir_cliente_olaria(prazo_restante_s)
    if hasattr(cli, "prazo_s"):
        cli.prazo_s = prazo_restante_s
    try:
        resp = cli.raciocinar(alvo.chave, origem="casa verificar")
    except (
        cliente_mod.AmbienteIncompleto,
        cliente_mod.SemConexao,
        cliente_mod.SemResposta,
        cliente_mod.PrazoAcabou,
        OSError,
        TimeoutError,
    ) as exc:
        raise _recusa_olaria_indisponivel(alvo.chave, str(exc)) from exc
    return int(resp.status), resp.corpo if isinstance(resp.corpo, Mapping) else {}


def _item_ontologia(
    alvo_chave: str,
    estado_item: tuple[str, str],
    apontamentos: tuple[Apontamento, ...],
    meta: tuple[str, str, str],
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
    )


def _codigo_alvo_inexistente(lista_erros: Sequence[Any]) -> str | None:
    for err in lista_erros:
        if not isinstance(err, Mapping):
            continue
        codigo = str(err.get("codigo") or "").strip()
        if codigo.endswith("-inexistente"):
            return codigo
    return None


def _avaliar_resposta_olaria(
    alvo: AlvoVerificado,
    status: int,
    corpo: Mapping[str, Any],
    *,
    quesito_str: str,
    versao_regua: str,
) -> VereditoItem:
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
    cod_ausente = _codigo_alvo_inexistente(lista_erros) if status == _HTTP_UNPROCESSABLE else None
    if cod_ausente is not None:
        proximo = _PROXIMO_POR_CODIGO.get(cod_ausente, f"busca consultar {alvo.slug}")
        raise Recusa(
            1,
            "alvo-inexistente",
            onde="alvo",
            recebido=alvo.chave,
            regra=_REGRA_ALVO,
            cura=f"o alvo '{alvo.chave}' não existe no fichário ({cod_ausente})",
            proximo=proximo,
        )

    versao_servico = resolver_versao_servico_real(str(corpo.get("versao") or ""))
    meta = (quesito_str, versao_servico, versao_regua)

    if status == _HTTP_OK and estado == "conforme" and not lista_erros:
        classes_raw = corpo.get("classes")
        if isinstance(classes_raw, list) and not classes_raw:
            ap_vazio = Apontamento(
                item="ONT0",
                alvo=alvo.chave,
                lugar=alvo.chave,
                exigencia="nenhuma classe no alvo devolvida pela Olaria",
                severidade="aviso",
                cura="confira se a capacidade ou estrato possui classes gravadas na Olaria",
            )
            return _item_ontologia(alvo.chave, ("nao-sei", "inconclusivo"), (ap_vazio,), meta)
        return _item_ontologia(alvo.chave, ("sim", "conforme"), (), meta)

    apontamentos = tuple(
        Apontamento(
            item=str(err.get("codigo") or "divergencia"),
            alvo=alvo.chave,
            lugar=str(err.get("onde") or alvo.chave),
            exigencia=_extrair_ancora(err),
            severidade="bloqueante",
            cura=str(err.get("cura") or ""),
        )
        for err in lista_erros
        if isinstance(err, Mapping)
    )
    if not apontamentos:
        apontamentos = (
            Apontamento(
                item="ONT1",
                alvo=alvo.chave,
                lugar=alvo.chave,
                exigencia=f"Olaria devolveu estado '{estado or 'desconhecido'}' sem lista de erros",
                severidade="bloqueante",
                cura="inspecione o retorno de POST /raciocinar na Olaria para este alvo",
            ),
        )
    return _item_ontologia(alvo.chave, ("nao", "divergente"), apontamentos, meta)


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
    if regua_casada.chaves != (CHAVE_GABARITO_ONTOLOGIA,):
        raise Recusa(
            5,
            "sem-motor-deterministico",
            onde="regua",
            recebido=", ".join(regua_casada.chaves),
            regra=_REGRA_ONTOLOGIA,
            cura=f"a Olaria confere apenas '{CHAVE_GABARITO_ONTOLOGIA}'",
        )

    quesito_str = ", ".join(regua_casada.chaves)
    versao_regua = "+".join(f"{r.chave}@{r.versao}" for r in regua_casada.reguas)
    limite_mono = time.monotonic() + max(0.5, float(ambiente.prazo_s))
    cliente_reuso = (
        _abrir_cliente_olaria(max(0.5, float(ambiente.prazo_s)))
        if ambiente.executor_olaria is None
        else None
    )
    itens: list[VereditoItem] = []

    for alvo in alvos:
        resta = limite_mono - time.monotonic()
        status, corpo = _consultar_olaria(
            alvo,
            ambiente,
            prazo_restante_s=resta,
            cliente_reuso=cliente_reuso,
        )
        itens.append(
            _avaliar_resposta_olaria(
                alvo,
                status,
                corpo,
                quesito_str=quesito_str,
                versao_regua=versao_regua,
            )
        )

    return tuple(itens)


class JulgadorOntologia:
    """Adaptador `JulgadorProtocol` para `olaria:olaria`."""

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
        primeiro = itens[0]
        abstencoes = ("ontologia-vazia",) if primeiro.resultado == "nao-sei" else ()
        return ResultadoJulgamento(
            servico=SERVICO_OLARIA,
            versao_servico=resolver_versao_servico_real(primeiro.versao_servico),
            apontamentos=primeiro.apontamentos,
            abstencoes_bloqueantes=abstencoes,
            modo="enquadrou",
            metodo="deterministico",
        )
