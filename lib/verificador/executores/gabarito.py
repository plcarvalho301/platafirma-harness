"""gabarito — adaptador do verificador para o serviço de lint (card #4454)."""
from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from cliente_io.recusa import Recusa

from ..tipos import (
    SERVICO_LINT,
    AlvoVerificado,
    AmbienteVerificacao,
    ErroVerificacaoParcial,
    ReguaCasada,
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
            cura="informe ao menos uma ficha explícita gabarito:<slug> na chamada",
        )
    for chave in regua_casada.chaves:
        limpo = chave.strip()
        if not limpo.startswith("gabarito:") or limpo.endswith(":") or not limpo.split(":", 1)[1]:
            raise Recusa(
                2,
                "regua-incompativel",
                onde="regua",
                recebido=chave,
                regra=_REGRA_GABARITO,
                cura="o adaptador de gabarito aceita apenas fichas explícitas gabarito:<slug>; seletores implícitos são recusados",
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
            )
        )

    quesito_str = ", ".join(regua_casada.chaves)

    def _traduzir_itens(lista_vl: Sequence[Any]) -> tuple[VereditoItem, ...]:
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
                versao_servico=vl.versao_servico,
                versao_regua=vl.versao_regua,
                nao_julgados=tuple(vl.nao_julgados),
                marca_catraca=getattr(vl, "marca_catraca", None),
                contexto=getattr(vl, "contexto", ""),
                reutilizavel=getattr(vl, "reutilizavel", None),
                motivo_sem_reuso=getattr(vl, "motivo_sem_reuso", ""),
            )
            for vl in lista_vl
        )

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
            raise ErroVerificacaoParcial(recusa, _traduzir_itens(exc.vereditos_parciais)) from exc
        raise recusa from exc

    return _traduzir_itens(vereditos_lint)
