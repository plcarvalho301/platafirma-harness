"""gabarito — adaptador do verificador para o serviço de lint (cards #4454, #4941)."""
from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from cliente_io.recusa import Recusa

from ..avisos_desfechos import coletar_apontamentos_desfechos
from ..emissao import resolver_versao_servico_real
from ..tipos import (
    PREFIXOS_REGUA_ITENS,
    SERVICO_LINT,
    AlvoColhido,
    AlvoVerificado,
    AmbienteVerificacao,
    ErroVerificacaoParcial,
    NaoJulgado,
    QuesitoResolvido,
    ReguaCasada,
    ReguaFicha,
    ResultadoJulgamento,
    VereditoItem,
)
from . import traduzir_apontamentos

_REGRA_GABARITO = "ato:verificar §Contra que régua e como ocorre o casamento?"
_SAIDA_INDETERMINAVEL = 5


def _importar_servico_lint() -> Any:
    bin_dir = str(Path(__file__).resolve().parents[3] / "bin")
    if bin_dir not in sys.path:
        sys.path.insert(0, bin_dir)
    from _lint import servico

    return servico


def _validar_chamada_explicita(regua_casada: ReguaCasada) -> None:
    """Garante uma chamada explícita por guarda, um serviço só e recusa seletor implícito."""
    if not regua_casada.reguas:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="regua",
            recebido="",
            regra=_REGRA_GABARITO,
            cura="informe ao menos uma ficha explícita gabarito:<slug> ou checklist:<slug> na chamada",
        )
    for chave in regua_casada.chaves:
        limpo = chave.strip()
        if not limpo.startswith(PREFIXOS_REGUA_ITENS) or limpo.endswith(":") or not limpo.split(":", 1)[1]:
            raise Recusa(
                2,
                "regua-incompativel",
                onde="regua",
                recebido=chave,
                regra=_REGRA_GABARITO,
                cura="o adaptador aceita apenas fichas explícitas gabarito:<slug> ou checklist:<slug>; seletores implícitos são recusados",
            )
    servicos_fichas = {r.garantido_por for r in regua_casada.reguas if r.garantido_por}
    if len(servicos_fichas) > 1 or (servicos_fichas and servicos_fichas != {regua_casada.servico}):
        raise Recusa(
            2,
            "regua-incompativel",
            onde="servico",
            recebido=", ".join(sorted(servicos_fichas | {regua_casada.servico})),
            regra=_REGRA_GABARITO,
            cura="uma chamada de gabarito aceita apenas um serviço por guarda",
        )


def _traduzir_itens(
    lista_vl: Sequence[Any],
    quesito_str: str,
) -> tuple[VereditoItem, ...]:
    return tuple(
        VereditoItem(
            alvo=vl.alvo,
            resultado=vl.resultado,
            constatacao=vl.constatacao,
            apontamentos=traduzir_apontamentos(vl.apontamentos),
            modo=vl.modo,
            quesito=quesito_str,
            chave=getattr(vl, "chave", ""),
            motor=vl.motor,
            versao_servico=resolver_versao_servico_real(getattr(vl, "versao_servico", "")),
            versao_regua=vl.versao_regua,
            nao_julgados=tuple(vl.nao_julgados),
            marca_catraca=getattr(vl, "marca_catraca", None),
            contexto=getattr(vl, "contexto", ""),
            metodo=getattr(vl, "metodo", "deterministico") or "deterministico",
            reutilizavel=getattr(vl, "reutilizavel", None),
            motivo_sem_reuso=getattr(vl, "motivo_sem_reuso", ""),
            servido=getattr(vl, "servido", None),
            gabaritos_executados=tuple(getattr(vl, "gabaritos_executados", ()) or ()),
            avisos_antigos_fora=int(getattr(vl, "avisos_antigos_fora", 0) or 0),
            aviso_recorte=str(getattr(vl, "aviso_recorte", "") or ""),
            formato_blocos=bool(getattr(vl, "formato_blocos", False)),
        )
        for vl in lista_vl
    )


def executar_gabarito(
    regua_casada: ReguaCasada,
    alvos: Sequence[AlvoVerificado],
    ambiente: AmbienteVerificacao,
) -> tuple[VereditoItem, ...]:
    """Aciona o serviço de lint diretamente no processo do verbo e traduz os vereditos."""
    _validar_chamada_explicita(regua_casada)
    if regua_casada.servico != SERVICO_LINT:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="servico",
            recebido=regua_casada.servico,
            regra=_REGRA_GABARITO,
            cura=f"o serviço '{regua_casada.servico}' não possui adaptador determinístico nesta story",
        )

    def _familia_e_sha(a: AlvoVerificado) -> tuple[str, str]:
        if a.classe == "release":
            stack_r, _, sha_r = a.slug.partition(":")
            return a.familia or stack_r.strip(), a.sha or sha_r.strip() or a.versao
        if a.classe == "repositorio":
            return a.familia or a.slug, a.sha or a.versao
        return a.familia, a.sha

    servico = _importar_servico_lint()
    alvos_lint = []
    for a in alvos:
        familia_a, sha_a = _familia_e_sha(a)
        alvos_lint.append(
            servico.AlvoLint(
                chave=a.chave,
                raiz=a.raiz,
                caminho=a.caminho,
                texto=a.texto,
                versao=a.versao,
                familia=familia_a,
                card=a.card,
                sha=sha_a,
                sha_main=a.sha_main,
                sha_anterior=a.sha_anterior,
                fluxo=a.fluxo,
                fluxo_versao=a.fluxo_versao,
                intento=a.intento,
                densidade=a.densidade,
                lingua=a.lingua,
            )
        )

    quesito_str = ", ".join(regua_casada.chaves)

    try:
        if ambiente.executor_lint is not None:
            vereditos_lint = ambiente.executor_lint(
                regua_casada.chaves, alvos_lint, prazo_s=ambiente.prazo_s
            )
        else:
            vereditos_lint = servico.julgar(
                regua_casada.chaves,
                alvos_lint,
                prazo_s=ambiente.prazo_s,
                ambiente=ambiente.ambiente_chave,
                gravador_contexto=ambiente.gravador_contexto,
                relogio=ambiente.relogio,
                sujeito=ambiente.sujeito,
                sessao=ambiente.sessao,
                listas_reguas=ambiente.listas_reguas,
                fichario=ambiente.fichario_lint,
                rastreador=ambiente.rastreador,
                git=ambiente.git,
            )
    except servico.ErroServicoLint as exc:
        codigo = "sem-motor-deterministico" if exc.codigo == "sem-detector" else exc.codigo
        recusa = Recusa(
            exc.saida,
            codigo,
            onde="servico-lint",
            recebido=quesito_str,
            regra=_REGRA_GABARITO,
            cura=exc.detalhe,
        )
        if exc.saida == _SAIDA_INDETERMINAVEL and getattr(exc, "vereditos_parciais", ()):
            raise ErroVerificacaoParcial(
                recusa, _traduzir_itens(exc.vereditos_parciais, quesito_str)
            ) from exc
        raise recusa from exc

    return _juntar_avisos_desfechos(_traduzir_itens(vereditos_lint, quesito_str), alvos)


def _juntar_avisos_desfechos(
    itens: tuple[VereditoItem, ...],
    alvos: Sequence[AlvoVerificado],
) -> tuple[VereditoItem, ...]:
    alvos_por_chave = {a.chave: a for a in alvos}
    saida: list[VereditoItem] = []
    for idx, item in enumerate(itens):
        alvo = alvos_por_chave.get(item.alvo) or (alvos[idx] if idx < len(alvos) else None)
        if alvo is None:
            saida.append(item)
            continue
        extras = coletar_apontamentos_desfechos(alvo)
        if not extras:
            saida.append(item)
            continue
        tem_bloq = any(ap.severidade == "bloqueante" for ap in extras)
        mudou_resultado = tem_bloq and item.resultado != "nao"
        saida.append(
            VereditoItem(
                alvo=item.alvo,
                resultado="nao" if tem_bloq else item.resultado,
                constatacao="divergente" if tem_bloq else item.constatacao,
                apontamentos=(*item.apontamentos, *extras),
                modo=item.modo,
                quesito=item.quesito,
                chave="" if mudou_resultado else item.chave,
                motor=item.motor,
                versao_servico=item.versao_servico,
                versao_regua=item.versao_regua,
                nao_julgados=item.nao_julgados,
                marca_catraca=None if mudou_resultado else item.marca_catraca,
                contexto=item.contexto,
                metodo=item.metodo,
                reutilizavel=False if mudou_resultado else item.reutilizavel,
                motivo_sem_reuso=(
                    "resultado alterado por apontamento bloqueante de desfechos"
                    if mudou_resultado
                    else item.motivo_sem_reuso
                ),
                servido=item.servido,
                retrato_colhido=item.retrato_colhido,
                gabaritos_executados=item.gabaritos_executados,
                avisos_antigos_fora=item.avisos_antigos_fora,
                aviso_recorte=item.aviso_recorte,
                formato_blocos=item.formato_blocos,
            )
        )
    return tuple(saida)


class JulgadorGabarito:
    """Adaptador `JulgadorProtocol` para `servico:verbos:lint`."""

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
                texto=alvo.dados if isinstance(alvo.dados, str) else None,
            )
        )
        regua = ReguaFicha(
            chave=quesito.chave,
            forma=quesito.forma,
            sobre=quesito.trata_de,
            contra_o_que=quesito.contra_o_que,
            garantido_por=quesito.apoia_se_em or SERVICO_LINT,
            versao=quesito.versao,
            itens=quesito.itens,
        )
        rc = ReguaCasada(
            forma=quesito.forma,
            servico=quesito.apoia_se_em or SERVICO_LINT,
            reguas=(regua,),
            contra_o_que=quesito.contra_o_que,
        )
        itens = executar_gabarito(rc, (alvo_v,), self._ambiente)
        if not itens:
            return ResultadoJulgamento(
                servico=SERVICO_LINT,
                versao_servico=resolver_versao_servico_real(),
                abstencoes_bloqueantes=("sem-resultado-lint",),
                causa="serviço de lint não devolveu veredito para o alvo",
            )
        primeiro = itens[0]
        nao_julgados_obj = tuple(
            nj if isinstance(nj, NaoJulgado) else NaoJulgado(item=str(nj))
            for nj in primeiro.nao_julgados
        )
        abstencoes = (
            tuple(nj.item for nj in nao_julgados_obj) or ("inconclusivo",)
            if primeiro.resultado == "nao-sei"
            else ()
        )
        return ResultadoJulgamento(
            servico=primeiro.motor or SERVICO_LINT,
            versao_servico=resolver_versao_servico_real(primeiro.versao_servico),
            apontamentos=primeiro.apontamentos,
            nao_julgados=nao_julgados_obj,
            abstencoes_bloqueantes=abstencoes,
            marca_catraca=primeiro.marca_catraca,
            modo="ponderou" if primeiro.modo == "ponderou" else "enquadrou",
            metodo="probabilistico" if primeiro.metodo == "probabilistico" else "deterministico",
        )
