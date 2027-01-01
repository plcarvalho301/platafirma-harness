"""bateria — julgador puro de baterias probabilísticas sob `JulgadorProtocol` (card #4941).

Avalia resultados de amostra observando `amostra_minima` e, quando fornecidos por guarda ou
política, `taxa_corte` e `margem` no `QuesitoResolvido`. Devolve `ResultadoJulgamento` com
`medida` estruturada e `metodo="probabilistico"` para fecho em `emissao.fechar_bateria`.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ..emissao import emitir_veredito, resolver_versao_servico_real
from ..tipos import (
    AlvoColhido,
    AlvoVerificado,
    AmbienteVerificacao,
    Apontamento,
    ContextoVerificacao,
    NaoJulgado,
    QuesitoResolvido,
    ReguaCasada,
    ResultadoJulgamento,
    VereditoEmitido,
)

SERVICO_BATERIA = "servico:verbos:bateria"


def _extrair_contagens(
    dados: Any,
    alvo_chave: str,
) -> tuple[int, int, int, int, tuple[Apontamento, ...], tuple[NaoJulgado, ...]]:
    """Extrai contagens e apontamentos de `AlvoColhido.dados` sem realizar I/O."""
    if not isinstance(dados, Mapping):
        return (
            0,
            0,
            0,
            0,
            (),
            (NaoJulgado(item="amostra", motivo="alvo sem mapa de amostra de bateria"),),
        )

    casos = dados.get("casos")
    if isinstance(casos, Sequence) and not isinstance(casos, (str, bytes)):
        passaram = 0
        falharam = 0
        quarentena = 0
        aponts: list[Apontamento] = []
        for idx, caso in enumerate(casos, start=1):
            if not isinstance(caso, Mapping):
                continue
            if caso.get("quarentena"):
                quarentena += 1
                continue
            if caso.get("passou"):
                passaram += 1
            else:
                falharam += 1
                aponts.append(
                    Apontamento(
                        item=str(caso.get("item") or f"caso-{idx}"),
                        alvo=alvo_chave,
                        lugar=str(caso.get("lugar") or f"caso:{idx}"),
                        exigencia=str(caso.get("exigencia") or "caso da bateria falhou"),
                        severidade="aviso",
                        cura=str(caso.get("cura") or "revise o caso reprovado na bateria"),
                    )
                )
        total = passaram + falharam + quarentena
        return total, passaram, falharam, quarentena, tuple(aponts), ()

    passaram = max(0, int(dados.get("casos_passaram") or 0))
    falharam = max(0, int(dados.get("casos_falharam") or 0))
    quarentena = max(0, int(dados.get("casos_quarentena") or 0))
    total = max(passaram + falharam + quarentena, int(dados.get("casos_total") or 0))
    return total, passaram, falharam, quarentena, (), ()


class JulgadorBateria:
    """Implementação pura de `JulgadorProtocol` para quesitos da classe `bateria`."""

    def __init__(
        self,
        *,
        servico: str = SERVICO_BATERIA,
        versao_servico: str | None = None,
    ) -> None:
        self._servico = servico
        self._versao_servico = versao_servico

    def julgar(self, quesito: QuesitoResolvido, alvo: AlvoColhido) -> ResultadoJulgamento:
        total, passaram, falharam, quarentena, aponts, nao_julgados = _extrair_contagens(
            alvo.dados,
            alvo.chave_canonica,
        )
        amostra = passaram + falharam
        taxa = round(passaram / amostra, 6) if amostra > 0 else None
        medida: dict[str, Any] = {
            "casos_total": total,
            "amostra": amostra,
            "casos_passaram": passaram,
            "casos_falharam": falharam,
            "casos_quarentena": quarentena,
            "taxa": taxa,
            "taxa_corte": quesito.taxa_corte,
            "margem": quesito.margem,
            "amostra_minima": quesito.amostra_minima,
        }
        versao = resolver_versao_servico_real(self._versao_servico)
        return ResultadoJulgamento(
            servico=quesito.apoia_se_em or self._servico,
            versao_servico=versao,
            apontamentos=aponts,
            nao_julgados=nao_julgados,
            casos_total=total,
            casos_passaram=passaram,
            casos_falharam=falharam,
            casos_quarentena=quarentena,
            medida=medida,
            modo="ponderou",
            metodo="probabilistico",
        )


def executar_bateria(
    regua_casada: ReguaCasada,
    alvos: Sequence[AlvoVerificado],
    ambiente: AmbienteVerificacao,
    *,
    dados_amostra: Mapping[str, Any] | None = None,
) -> VereditoEmitido:
    """Adaptador de compatibilidade para despachar uma bateria pelo núcleo do verificador."""
    regua = regua_casada.reguas[0]
    quesito = regua.como_quesito_resolvido()
    alvo_v = alvos[0]
    dados = dados_amostra if dados_amostra is not None else {}
    alvo_colhido = AlvoColhido(
        chave_canonica=alvo_v.chave,
        classe=alvo_v.classe,
        plano=quesito.contra_o_que,
        retrato_colhido=alvo_v.sha or alvo_v.versao or "vigente",
        dados=dados,
    )
    julgador = JulgadorBateria(servico=regua_casada.servico or SERVICO_BATERIA)
    res_julg = julgador.julgar(quesito, alvo_colhido)
    ctx = ContextoVerificacao(
        verbo="ops",
        sujeito=ambiente.sujeito or "anonimo",
        sessao_id=ambiente.sessao,
        prazo_restante_ms=max(1, int(round(ambiente.prazo_s * 1000))),
    )
    return emitir_veredito(quesito, alvo_colhido, res_julg, ctx, ambiente=ambiente)
