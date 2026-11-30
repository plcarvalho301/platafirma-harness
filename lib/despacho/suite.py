"""suite — delegador da `suíte de testes` pelo ato `despachar` (card #4455, t6).

Implementa `DelegadorSuite` do verificador despachando `motor:harness:suite-de-testes` via
`despacho.cliente` (sem passar pelo motor de lote). Devolve o laudo da suíte convertido em
`VereditoEmitido`, propaga saída `3` (`dependencia-sem-resposta`) quando o `despachar` não
responde e propaga saída `5` (`tempo-esgotado`) quando a suíte excede o prazo do `verificar`.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from cliente_io.recusa import Recusa
from suite.executor import ApontamentoTeste, VereditoTeste
from suite.motor import ErroLaudoSuite, LaudoSuite
from verificador.executores import traduzir_apontamentos
from verificador.tipos import (
    MOTOR_SUITE_TESTES,
    VERSAO_CONTRATO,
    Apontamento,
    MarcaCatraca,
    VereditoEmitido,
    VereditoItem,
)

from .cliente import ConfigClienteDespacho, PedidoClienteDespacho, despachar_pelo_core

SAIDA_OK = 0
SAIDA_DEPENDENCIA = 3
REGRA_DELEGACAO_SUITE = "ato:verificar §Qual é a forma e a regra de unidade da chamada?"


def _reconstruir_veredito_teste(bruto: Mapping[str, Any]) -> VereditoTeste:
    apontamentos = tuple(
        ApontamentoTeste(
            item=str(a.get("item") or ""),
            alvo=str(a.get("alvo") or ""),
            lugar=str(a.get("lugar") or ""),
            exigencia=str(a.get("exigencia") or ""),
            severidade=str(a.get("severidade") or "bloqueante"),
            cura=str(a.get("cura") or ""),
        )
        for a in (bruto.get("apontamentos") or ())
        if isinstance(a, Mapping)
    )
    marca_catraca = _reconstruir_marca_catraca(bruto.get("marca_catraca"))
    return VereditoTeste(
        alvo=str(bruto.get("alvo") or ""),
        quesito=str(bruto.get("quesito") or ""),
        resultado=str(bruto.get("resultado") or "nao-sei"),
        constatacao=str(bruto.get("constatacao") or "inconclusivo"),
        modo=str(bruto.get("modo") or "enquadrou"),
        apontamentos=apontamentos,
        motor=str(bruto.get("motor") or ""),
        versao_servico=str(bruto.get("versao_servico") or ""),
        casos_total=int(bruto.get("casos_total") or 0),
        casos_quarentena=int(bruto.get("casos_quarentena") or 0),
        marca_catraca=marca_catraca,
    )


def _extrair_erro_retorno(dados: Mapping[str, Any], rc: int) -> tuple[str, str]:
    bloco_erro = dados.get("erro")
    if isinstance(bloco_erro, Mapping):
        codigo = str(bloco_erro.get("codigo") or "falha-suite")
        cura = str(bloco_erro.get("cura") or f"suíte encerrou com saída {rc}")
        return codigo, cura
    codigo_topo = str(dados.get("codigo") or "falha-suite")
    cura_topo = str(dados.get("cura") or f"suíte encerrou com saída {rc}")
    return codigo_topo, cura_topo


def _converter_laudo_em_veredito(
    dados: Mapping[str, Any],
    chaves_fichas: Sequence[str],
    alvo: str,
) -> VereditoEmitido:
    vereditos_brutos = dados.get("vereditos")
    resultado = str(dados.get("resultado") or "")
    constatacao = str(dados.get("constatacao") or "")
    motor = str(dados.get("motor") or MOTOR_SUITE_TESTES)
    versao_motor = str(dados.get("versao_motor") or "desenvolvimento")

    if not isinstance(vereditos_brutos, list) or not resultado or not constatacao:
        raise Recusa(
            SAIDA_DEPENDENCIA,
            "dependencia-sem-resposta",
            onde="suite-de-testes",
            recebido=str(dados),
            regra=REGRA_DELEGACAO_SUITE,
            cura="o motor suíte de testes devolveu payload sem os campos do laudo",
        )

    itens: list[VereditoItem] = []
    for bruto in vereditos_brutos:
        if not isinstance(bruto, Mapping):
            continue
        vt = _reconstruir_veredito_teste(bruto)
        itens.append(
            VereditoItem(
                alvo=f"{vt.alvo}::{vt.quesito}",
                resultado=vt.resultado,
                constatacao=vt.constatacao,
                apontamentos=traduzir_apontamentos(vt.apontamentos),
                modo=vt.modo,
                quesito=vt.quesito,
                motor=vt.motor,
                versao_servico=vt.versao_servico,
                marca_catraca=vt.marca_catraca,
            )
        )

    todos_apontamentos_lista = [ap for item in itens for ap in item.apontamentos]
    vistos_ap = {(ap.item, ap.alvo, ap.lugar, ap.exigencia) for ap in todos_apontamentos_lista}
    for raw_ap in dados.get("apontamentos") or ():
        if not isinstance(raw_ap, Mapping):
            continue
        ap_topo = Apontamento(
            item=str(raw_ap.get("item") or ""),
            alvo=str(raw_ap.get("alvo") or alvo),
            lugar=str(raw_ap.get("lugar") or ""),
            exigencia=str(raw_ap.get("exigencia") or ""),
            severidade=str(raw_ap.get("severidade") or "bloqueante"),
            cura=str(raw_ap.get("cura") or ""),
        )
        chave_ap = (ap_topo.item, ap_topo.alvo, ap_topo.lugar, ap_topo.exigencia)
        if chave_ap not in vistos_ap:
            vistos_ap.add(chave_ap)
            todos_apontamentos_lista.append(ap_topo)

    marca_catraca = _reconstruir_marca_catraca(dados.get("marca_catraca"))
    chave_veredito = (
        f"{alvo}|{motor}@{versao_motor}|{'+'.join(chaves_fichas)}|casa:harness"
    )
    return VereditoEmitido(
        versao_contrato=VERSAO_CONTRATO,
        resultado=resultado,
        constatacao=constatacao,
        modo="enquadrou",
        quesito=tuple(chaves_fichas),
        chave=chave_veredito,
        motor=motor,
        itens=tuple(itens),
        apontamentos=tuple(todos_apontamentos_lista),
        marca_catraca=marca_catraca,
    )


def _reconstruir_marca_catraca(bruto: Any) -> MarcaCatraca | None:
    if bruto is None:
        return None
    if not isinstance(bruto, Mapping):
        raise Recusa(
            SAIDA_DEPENDENCIA,
            "dependencia-sem-resposta",
            onde="suite-de-testes",
            recebido=str(bruto),
            regra=REGRA_DELEGACAO_SUITE,
            cura="marca_catraca mal formada no payload da suíte (esperado objeto com itens e data_fim ISO)",
        )
    data_fim_raw = bruto.get("data_fim")
    if not isinstance(data_fim_raw, str) or not data_fim_raw.strip():
        raise Recusa(
            SAIDA_DEPENDENCIA,
            "dependencia-sem-resposta",
            onde="suite-de-testes",
            recebido=str(bruto),
            regra=REGRA_DELEGACAO_SUITE,
            cura="marca_catraca sem data_fim em texto ISO no payload da suíte",
        )
    data_fim = data_fim_raw.strip()
    try:
        date.fromisoformat(data_fim)
    except ValueError as exc:
        raise Recusa(
            SAIDA_DEPENDENCIA,
            "dependencia-sem-resposta",
            onde="suite-de-testes",
            recebido=data_fim,
            regra=REGRA_DELEGACAO_SUITE,
            cura="marca_catraca com data_fim fora do formato ISO AAAA-MM-DD",
        ) from exc
    itens_raw = bruto.get("itens")
    if not isinstance(itens_raw, (list, tuple)):
        raise Recusa(
            SAIDA_DEPENDENCIA,
            "dependencia-sem-resposta",
            onde="suite-de-testes",
            recebido=str(bruto),
            regra=REGRA_DELEGACAO_SUITE,
            cura="marca_catraca com campo itens não iterável no payload da suíte",
        )
    itens = tuple(str(it).strip() for it in itens_raw if str(it).strip())
    if not itens:
        raise Recusa(
            SAIDA_DEPENDENCIA,
            "dependencia-sem-resposta",
            onde="suite-de-testes",
            recebido=str(bruto),
            regra=REGRA_DELEGACAO_SUITE,
            cura="marca_catraca sem itens válidos no payload da suíte",
        )
    return MarcaCatraca(itens=itens, data_fim=data_fim)


def _serializar_apontamento(ap: Any, alvo_padrao: str) -> dict[str, Any]:
    if hasattr(ap, "como_dict"):
        return dict(ap.como_dict())
    dados: dict[str, Any] = {
        "item": str(getattr(ap, "item", "")),
        "alvo": str(getattr(ap, "alvo", "") or alvo_padrao),
        "lugar": str(getattr(ap, "lugar", "")),
        "exigencia": str(getattr(ap, "exigencia", "")),
        "severidade": str(getattr(ap, "severidade", "bloqueante")),
        "cura": str(getattr(ap, "cura", "")),
    }
    dur = getattr(ap, "duracao_s", None)
    if dur is not None:
        dados["duracao_s"] = float(dur)
    return dados


def _serializar_veredito_filho(veredito: Any, alvo_padrao: str) -> dict[str, Any]:
    quesito = str(getattr(veredito, "quesito", "") or "")
    if not quesito:
        quesito = "gabarito:cobertura"
    alvo_item = str(getattr(veredito, "alvo", "") or alvo_padrao)
    aponts = [_serializar_apontamento(a, alvo_item) for a in (getattr(veredito, "apontamentos", ()) or ())]
    item: dict[str, Any] = {
        "alvo": f"{alvo_item}::{quesito}",
        "resultado": str(getattr(veredito, "resultado", "nao-sei")),
        "constatacao": str(getattr(veredito, "constatacao", "inconclusivo")),
        "modo": str(getattr(veredito, "modo", "enquadrou")),
        "quesito": quesito,
        "motor": str(getattr(veredito, "motor", "")),
        "versao_servico": str(getattr(veredito, "versao_servico", "")),
        "apontamentos": aponts,
    }
    chave = str(getattr(veredito, "chave", "") or "")
    if chave:
        item["chave"] = chave
    marca = getattr(veredito, "marca_catraca", None)
    if marca is not None and hasattr(marca, "como_dict"):
        item["marca_catraca"] = marca.como_dict()
    return item


def laudo_para_veredito_guarda(
    laudo: LaudoSuite,
    chaves_reguas: Sequence[str],
    hoje: date | None = None,
) -> dict[str, Any]:
    """Traduz `LaudoSuite` para o envelope JSON v1 lido pelo motor de lote da guarda."""
    del hoje  # catraca é avaliada por porta/despachar/execucao.py sobre marca_catraca.data_fim
    reguas = [str(r) for r in chaves_reguas if str(r).strip()]
    quesito_val: Any = reguas[0] if len(reguas) == 1 else reguas
    chave_veredito = (
        f"{laudo.alvo}|{laudo.motor}@{laudo.versao_motor}|{'+'.join(reguas)}|casa:harness"
    )
    resultado = "nao" if laudo.paciencia_esgotada else laudo.resultado
    constatacao = "paciencia-esgotada" if laudo.paciencia_esgotada else laudo.constatacao

    veredito_obj: dict[str, Any] = {
        "resultado": resultado,
        "constatacao": constatacao,
        "modo": "enquadrou",
        "metodo": "deterministico",
        "quesito": quesito_val,
        "chave": chave_veredito,
        "motor": laudo.motor,
        "reutilizavel": laudo.reutilizavel,
    }
    if laudo.motivo_sem_reuso:
        veredito_obj["motivo_sem_reuso"] = laudo.motivo_sem_reuso
    if laudo.paciencia_esgotada:
        veredito_obj["por_paciencia"] = True
        veredito_obj["casos_mais_lentos"] = [
            {"caso": cid, "duracao_s": dur} for cid, dur in laudo.casos_mais_lentos
        ]
    elif resultado == "nao-sei" and laudo.marca_catraca is not None:
        veredito_obj["marca_catraca"] = laudo.marca_catraca.como_dict()

    itens = [_serializar_veredito_filho(v, laudo.alvo) for v in laudo.vereditos]
    apontamentos: list[dict[str, Any]] = [
        ap for item in itens for ap in item["apontamentos"]
    ]
    for ap_laudo in laudo.apontamentos:
        apontamentos.append(_serializar_apontamento(ap_laudo, laudo.alvo))

    return {
        "versao_contrato": VERSAO_CONTRATO,
        "reutilizavel": laudo.reutilizavel,
        "veredito": veredito_obj,
        "itens": itens,
        "apontamentos": apontamentos,
    }


class DelegadorSuiteDespacho:
    """Implementação de produção de `DelegadorSuite` sobre o ato `despachar`."""

    def __init__(
        self,
        *,
        config_cliente: ConfigClienteDespacho | None = None,
        ident: Mapping[str, Any] | None = None,
    ) -> None:
        self._config = config_cliente
        self._ident = dict(ident or {})

    def despachar_suite(
        self, chaves_fichas: Sequence[str], arvore: Path, *, alvo: str, prazo_s: float
    ) -> VereditoEmitido:
        pedido = PedidoClienteDespacho(
            verbo_entrada="teste",
            alvo_classe="motor",
            alvo_chave=MOTOR_SUITE_TESTES,
            parametros={
                "chaves_fichas": list(chaves_fichas),
                "arvore": str(arvore),
                "alvo": alvo,
            },
            ident=self._ident,
            prazo_espera_s=prazo_s,
        )
        resp = despachar_pelo_core(pedido, config=self._config)

        if resp.exit_code != SAIDA_OK:
            codigo, cura = _extrair_erro_retorno(resp.dados, resp.exit_code)
            if resp.exit_code == SAIDA_DEPENDENCIA or codigo == "passo-dependencia-indisponivel":
                raise Recusa(
                    SAIDA_DEPENDENCIA,
                    "dependencia-sem-resposta",
                    onde="despachar",
                    recebido=", ".join(chaves_fichas),
                    regra=REGRA_DELEGACAO_SUITE,
                    cura=cura,
                )
            parciais_raw = resp.dados.get("vereditos_parciais")
            parciais = (
                tuple(
                    _reconstruir_veredito_teste(p)
                    for p in parciais_raw
                    if isinstance(p, Mapping)
                )
                if isinstance(parciais_raw, list)
                else ()
            )
            raise ErroLaudoSuite(resp.exit_code, codigo, cura, vereditos_parciais=parciais)

        return _converter_laudo_em_veredito(resp.dados, chaves_fichas, alvo)
