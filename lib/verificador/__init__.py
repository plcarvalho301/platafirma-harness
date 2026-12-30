"""verificador — concretização única do ato `verificar` em sete passos (card #4941).

Encadeia: 1. borda → 2. quesito → 3. portões e casamento → 4. colher → 5. julgar
(despacho declarativo por `apoia-se-em`) → 6. fecho → 7. emissão (chave única + evento
degradável na fila, sem cache e sem gravação no Valkey da sessão).
"""
from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TextIO

# Auto-reexec no Python do venv harness quando chamado via `python3 -m verificador` sem jsonschema.
try:
    import jsonschema as _jsonschema  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover
    _VENV_PY = (
        Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))
        / "venv"
        / "harness"
        / "bin"
        / "python"
    )
    if (
        _VENV_PY.is_file()
        and os.path.abspath(sys.executable) != str(_VENV_PY)
        and os.environ.get("PF_VERIFICADOR_REEXEC") != "1"
    ):
        os.environ["PF_VERIFICADOR_REEXEC"] = "1"
        _reexec_args = (
            [str(_VENV_PY), "-m", "verificador", *sys.argv[1:]]
            if sys.argv and sys.argv[0] in ("-m", "-c")
            else [str(_VENV_PY), *sys.argv]
        )
        os.execv(str(_VENV_PY), _reexec_args)
    raise

from cliente_io.leitor import sanitizar_recebido
from cliente_io.recusa import Recusa, escrever as _escrever_desfecho
from cliente_io.retrato import Retrato

from .agregador import (
    TETO_SAIDA_BYTES,
    agregar_vereditos,
    formatar_json,
    formatar_parciais_json,
    formatar_parciais_texto,
    formatar_texto,
)
from .borda import converter_chamada
from .casamento import (
    RegistroJulgadores,
    agrupar_reguas_codigo,
    casar_regua,
    casar_regua_construcao_offline,
    casar_regua_producao_offline,
    casar_reguas,
    casar_reguas_construcao_offline,
    casar_reguas_producao_offline,
    reguas_tem_fallback_acervo_construcao,
    reguas_tem_fallback_construcao,
    reguas_tem_fallback_prosa,
    registro_julgadores_de,
    resolver_quesito,
)
from .conteudos import (
    FicharioBanco,
    carregar_alvos,
    extrair_arvore_limpa,
    leitor_arvore_release,
    traduzir_recusa_retrato,
)
from .emissao import (
    emitir_veredito,
    fechar_veredito,
    montar_chave_canonica,
    publicar_evento_veredito,
    resolver_versao_servico_real,
)
from .executores import (
    executar_gabarito,
    executar_laudo_motor_frases,
    executar_ontologia,
    executar_producao,
    executar_promocao_suite,
    executar_suite_repositorio,
    executar_teste,
    formatar_laudo_json,
    formatar_laudo_texto,
)
from .portoes import carregar_vista_verificar, conferir_portoes
from .tipos import (
    CHAVE_FIGURA_INLINE,
    CLASSE_PROSA_INLINE,
    CLASSES_PRODUCAO_ACERVO,
    CLASSES_PRODUCAO_HOST,
    CLASSES_PRODUCAO_OPS,
    CLASSES_PRODUCAO_SEG,
    CLASSES_VISUAL,
    FORMAS_ITENS,
    REGUA_ACERVO,
    REGUA_CONFERIR_DIAGRAMAS,
    REGUA_COPIA,
    REGUA_DECLARADO,
    SERVICO_ACERVO,
    SERVICO_OLARIA,
    SERVICO_OPS,
    SERVICO_SEG,
    SERVICO_VISUAL,
    VERSAO_CONTRATO,
    AlvoColhido,
    AlvoVerificado,
    AmbienteVerificacao,
    Apontamento,
    ContextoVerificacao,
    DelegadorSuite,
    ErroVerificacaoParcial,
    JulgadorProtocol,
    LeitorFichario,
    NaoJulgado,
    PedidoVerificacao,
    QuesitoResolvido,
    ReguaCasada,
    ReguaFicha,
    ResultadoJulgamento,
    VereditoEmitido,
    VereditoItem,
    VistaVerificar,
)

__all__ = [
    "VERSAO_CONTRATO",
    "AlvoColhido",
    "AlvoVerificado",
    "AmbienteVerificacao",
    "Apontamento",
    "ContextoVerificacao",
    "DelegadorSuite",
    "JulgadorProtocol",
    "LeitorFichario",
    "NaoJulgado",
    "PedidoVerificacao",
    "QuesitoResolvido",
    "RegistroJulgadores",
    "ReguaCasada",
    "ReguaFicha",
    "ResultadoJulgamento",
    "VereditoEmitido",
    "VereditoItem",
    "VistaVerificar",
    "emitir_veredito",
    "executar",
    "fechar_veredito",
    "montar_chave_canonica",
    "publicar_evento_veredito",
    "resolver_quesito",
    "resolver_versao_servico_real",
    "verificar_pedido",
    "verificar_pedido_reguas",
]


_TETO_RECEBIDO_ERRO = 200
_SAIDAS_TRANSITORIAS = (3, 5)


def _com_causa_da_falta(recusa: Recusa) -> Recusa:
    """Leva aos fatos o motivo que o julgador pôs na cura, porque o registro do verbo só mostra fato."""
    causa = sanitizar_recebido(recusa.cura)
    if recusa.codigo != "dependencia-sem-resposta" or not causa:
        return recusa
    # O registro de `casa` lê `causa`, e o de `ops`, `motivo`.
    return replace(recusa, fatos={"causa": causa, "motivo": causa, **recusa.fatos})


def _escrever_recusa_json(recusa: Recusa, fluxo: TextIO, *, verbo: str = "") -> int:
    return _escrever_desfecho(_com_causa_da_falta(recusa), fluxo=fluxo, verbo=verbo, ato="verificar")


def _escrever_recusa_regua(falha: _FalhaEmRegua, fluxo: TextIO, *, verbo: str = "") -> int:
    """Recusa da régua que não fechou, nomeada, com as seguintes listadas como não julgadas."""
    fatos = dict(falha.recusa.fatos)
    fatos["regua"] = falha.regua
    fatos["nao_julgadas"] = list(falha.nao_julgadas)
    rec = replace(falha.recusa, fatos=fatos)
    return _escrever_recusa_json(rec, fluxo, verbo=verbo)


def _eh_candidato_producao(pedido: PedidoVerificacao, classe_alvo: str) -> bool:
    return (
        REGUA_DECLARADO in pedido.reguas
        or (not pedido.reguas and classe_alvo in CLASSES_PRODUCAO_HOST)
        or (
            not pedido.reguas
            and pedido.verbo == "ops"
            and pedido.substrato in (None, "instancia")
            and classe_alvo in CLASSES_PRODUCAO_OPS
        )
        or (
            pedido.verbo == "seg"
            and pedido.substrato in (None, "instancia")
            and classe_alvo in CLASSES_PRODUCAO_SEG
        )
        or (
            pedido.verbo == "acervo"
            and pedido.substrato in (None, "instancia")
            and classe_alvo in CLASSES_PRODUCAO_ACERVO
            and (not pedido.reguas or all(r in (REGUA_ACERVO, REGUA_COPIA) for r in pedido.reguas))
        )
    )


def _tem_fallback_construcao(pedido: PedidoVerificacao, classe_alvo: str) -> bool:
    if classe_alvo in ("repositorio", "componente") and reguas_tem_fallback_construcao(pedido.reguas):
        return True
    if pedido.verbo == "casa" and classe_alvo == CLASSE_PROSA_INLINE:
        return reguas_tem_fallback_prosa(pedido.reguas)
    if pedido.verbo == "casa" and pedido.alvos == (CHAVE_FIGURA_INLINE,):
        return not pedido.reguas or all(r == REGUA_CONFERIR_DIAGRAMAS for r in pedido.reguas)
    if (
        classe_alvo in CLASSES_VISUAL
        and pedido.reguas
        and all(r == REGUA_CONFERIR_DIAGRAMAS for r in pedido.reguas)
    ):
        return True
    if pedido.verbo == "acervo":
        return reguas_tem_fallback_acervo_construcao(pedido.reguas, classe_alvo)
    return False


def _abrir_fichario(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    amb: AmbienteVerificacao,
    pilha: ExitStack,
) -> tuple[LeitorFichario | None, Retrato | None, Recusa | None, bool, bool]:
    eh_plano_producao = _eh_candidato_producao(pedido, classe_alvo)
    tem_fallback_construcao = not eh_plano_producao and _tem_fallback_construcao(pedido, classe_alvo)
    retrato_aberto: Retrato | None = None
    erro_banco: Recusa | None = None
    fichario: LeitorFichario | None = amb.fichario

    if fichario is None and not (eh_plano_producao and amb.fichario_producao is not None):
        try:
            retrato_aberto = pilha.enter_context(Retrato(prazo=amb.prazo_s))
            fichario = FicharioBanco(retrato_aberto)
        except Recusa as exc:
            traduzida = traduzir_recusa_retrato(exc)
            if not eh_plano_producao and not tem_fallback_construcao:
                raise traduzida from exc
            erro_banco = traduzida

    return fichario, retrato_aberto, erro_banco, eh_plano_producao, tem_fallback_construcao


def _abrir_fichario_e_casar(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    amb: AmbienteVerificacao,
    pilha: ExitStack,
) -> tuple[ReguaCasada, LeitorFichario | None, Retrato | None, Recusa | None]:
    fichario, retrato_aberto, erro_banco, eh_plano_producao, tem_fallback_construcao = (
        _abrir_fichario(pedido, classe_alvo, amb, pilha)
    )
    if fichario is None:
        if tem_fallback_construcao:
            regua_casada, fichario = casar_regua_construcao_offline(pedido, classe_alvo)
            return regua_casada, fichario, retrato_aberto, erro_banco
        return casar_regua_producao_offline(pedido, classe_alvo), None, retrato_aberto, erro_banco

    try:
        regua_casada = casar_regua(pedido, classe_alvo, fichario)
    except Recusa as exc:
        if eh_plano_producao and exc.saida in _SAIDAS_TRANSITORIAS:
            return (
                casar_regua_producao_offline(pedido, classe_alvo),
                fichario,
                retrato_aberto,
                exc,
            )
        if tem_fallback_construcao and exc.saida in _SAIDAS_TRANSITORIAS:
            regua_casada, fichario_off = casar_regua_construcao_offline(pedido, classe_alvo)
            return regua_casada, fichario_off, retrato_aberto, erro_banco
        raise

    return regua_casada, fichario, retrato_aberto, erro_banco


def _abrir_fichario_e_casar_reguas(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    amb: AmbienteVerificacao,
    pilha: ExitStack,
) -> tuple[tuple[ReguaCasada, ...], LeitorFichario | None, Retrato | None, Recusa | None]:
    fichario, retrato_aberto, erro_banco, eh_plano_producao, tem_fallback_construcao = (
        _abrir_fichario(pedido, classe_alvo, amb, pilha)
    )
    if fichario is None:
        if tem_fallback_construcao:
            reguas_casadas, fichario = casar_reguas_construcao_offline(pedido, classe_alvo)
            return reguas_casadas, fichario, retrato_aberto, erro_banco
        return casar_reguas_producao_offline(pedido, classe_alvo), None, retrato_aberto, erro_banco

    try:
        reguas_casadas = casar_reguas(pedido, classe_alvo, fichario)
    except Recusa as exc:
        if eh_plano_producao and exc.saida in _SAIDAS_TRANSITORIAS:
            return (
                casar_reguas_producao_offline(pedido, classe_alvo),
                fichario,
                retrato_aberto,
                exc,
            )
        if tem_fallback_construcao and exc.saida in _SAIDAS_TRANSITORIAS:
            reguas_casadas, fichario_off = casar_reguas_construcao_offline(pedido, classe_alvo)
            return reguas_casadas, fichario_off, retrato_aberto, erro_banco
        raise

    return reguas_casadas, fichario, retrato_aberto, erro_banco


def _executar_producao_acervo(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    regua_casada: ReguaCasada,
    amb: AmbienteVerificacao,
) -> VereditoEmitido:
    try:
        from .executores.producao_acervo import executar_producao_acervo
    except ImportError as exc:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="executor",
            recebido=classe_alvo,
            regra="ato:verificar §Como o pedido atravessa os sete passos e como o estado vive?",
            cura="executor de produção do acervo indisponível",
        ) from exc
    return executar_producao_acervo(pedido, classe_alvo, regua_casada, ambiente=amb)


def _executar_visual(
    regua_casada: ReguaCasada,
    alvos: Sequence[AlvoVerificado],
    amb: AmbienteVerificacao,
) -> tuple[VereditoItem, ...]:
    try:
        from .executores.visual import executar_visual
    except ImportError as exc:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="executor",
            recebido=REGUA_CONFERIR_DIAGRAMAS,
            regra="ato:verificar §Como o pedido atravessa os sete passos e como o estado vive?",
            cura="executor visual de conferência de diagramas indisponível",
        ) from exc
    return executar_visual(regua_casada, alvos, amb)


class _JulgadorVisualLazy:
    """Adaptador `JulgadorProtocol` preguiçoso para `servico:verbos:visual` (sem importar Playwright no arranque)."""

    def __init__(self, ambiente: AmbienteVerificacao | None = None) -> None:
        self._ambiente = ambiente

    def com_ambiente(self, ambiente: AmbienteVerificacao) -> _JulgadorVisualLazy:
        return _JulgadorVisualLazy(ambiente)

    def julgar(self, quesito: QuesitoResolvido, alvo: AlvoColhido) -> ResultadoJulgamento:
        try:
            from .executores.visual import JulgadorVisual
        except ImportError as exc:
            raise Recusa(
                3,
                "dependencia-sem-resposta",
                onde="executor",
                recebido=quesito.chave,
                regra="ato:verificar §Como o pedido atravessa os sete passos e como o estado vive?",
                cura="executor visual indisponível",
            ) from exc
        return JulgadorVisual(self._ambiente or AmbienteVerificacao()).julgar(quesito, alvo)


def _tentar_julgador_declarativo(
    pedido: PedidoVerificacao,
    regua_casada: ReguaCasada,
    alvos: Sequence[AlvoVerificado],
    amb: AmbienteVerificacao,
) -> VereditoEmitido | None:
    """Passo 5 declarativo via `JulgadorProtocol` quando o serviço está registrado em `amb.julgadores`."""
    if not amb.julgadores or len(regua_casada.reguas) != 1 or len(alvos) != 1:
        return None
    servico = regua_casada.servico
    julgador = registro_julgadores_de(amb.julgadores).obter(servico)
    if julgador is None:
        return None
    if hasattr(julgador, "com_ambiente"):
        julgador = julgador.com_ambiente(amb)
    quesito = regua_casada.reguas[0].como_quesito_resolvido()
    if quesito.apoia_se_em is None:
        quesito = replace(quesito, apoia_se_em=servico)
    alvo_v = alvos[0]
    retrato = (
        alvo_v.pacote_visual.retrato_com_recorte(alvo_v.recorte)
        if alvo_v.pacote_visual is not None
        else (alvo_v.sha or alvo_v.versao or "vigente")
    )
    alvo_colhido = AlvoColhido(
        chave_canonica=alvo_v.chave,
        classe=alvo_v.classe,
        plano=quesito.contra_o_que,
        retrato_colhido=retrato,
        dados=alvo_v,
    )
    inicio = time.monotonic()
    res_julg = julgador.julgar(quesito, alvo_colhido)
    duracao_ms = int(round((time.monotonic() - inicio) * 1000))
    if res_julg.duracao_ms is None:
        res_julg = replace(res_julg, duracao_ms=duracao_ms)
    ctx = pedido.contexto or ContextoVerificacao(
        verbo=pedido.verbo,
        sujeito=amb.sujeito or "anonimo",
        sessao_id=amb.sessao,
        prazo_restante_ms=max(1, int(round(pedido.prazo_s * 1000))),
    )
    return emitir_veredito(
        quesito,
        alvo_colhido,
        res_julg,
        ctx,
        ambiente=amb,
        orcamento_guarda_ms=pedido.orcamento_guarda_ms,
    )


def _despachar_construcao(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    regua_casada: ReguaCasada,
    alvos: Sequence[AlvoVerificado],
    amb: AmbienteVerificacao,
) -> VereditoEmitido:
    declarativo = _tentar_julgador_declarativo(pedido, regua_casada, alvos, amb)
    if declarativo is not None:
        return declarativo
    pedido_id = pedido.contexto.pedido_id if pedido.contexto is not None else ""
    if (
        classe_alvo == "release"
        and regua_casada.chaves == ("gabarito:cobertura",)
        and pedido.substrato in (None, "arvore-da-release")
    ):
        return executar_promocao_suite(alvos, amb)
    if regua_casada.forma == "suite":
        return executar_suite_repositorio(regua_casada, alvos, amb)
    if regua_casada.forma in FORMAS_ITENS and regua_casada.servico == SERVICO_OLARIA:
        itens = executar_ontologia(regua_casada, alvos, amb)
        return agregar_vereditos(regua_casada, alvos, itens, amb, pedido_id=pedido_id)
    if regua_casada.forma in FORMAS_ITENS and (
        regua_casada.servico == SERVICO_VISUAL
        or (classe_alvo in CLASSES_VISUAL and REGUA_CONFERIR_DIAGRAMAS in regua_casada.chaves)
    ):
        itens = _executar_visual(regua_casada, alvos, amb)
        return agregar_vereditos(regua_casada, alvos, itens, amb, pedido_id=pedido_id)
    if regua_casada.forma in FORMAS_ITENS:
        itens = executar_gabarito(regua_casada, alvos, amb)
        return agregar_vereditos(regua_casada, alvos, itens, amb, pedido_id=pedido_id)
    if regua_casada.forma == "teste":
        res = executar_teste(regua_casada, alvos, amb)
        return (
            res
            if isinstance(res, VereditoEmitido)
            else agregar_vereditos(regua_casada, alvos, res, amb, pedido_id=pedido_id)
        )
    raise Recusa(
        3,
        "dependencia-sem-resposta",
        onde="executor",
        recebido=sanitizar_recebido(regua_casada.forma),
        regra="ato:verificar §Como o pedido atravessa os sete passos e como o estado vive?",
        cura=f"forma '{regua_casada.forma}' não possui julgador registrado",
    )


def _sub_pedido_regua(
    pedido: PedidoVerificacao,
    regua_casada: ReguaCasada,
    restante_s: float,
) -> PedidoVerificacao:
    chave = regua_casada.chaves[0]
    ctx = (
        replace(pedido.contexto, prazo_restante_ms=max(1, round(restante_s * 1000)))
        if pedido.contexto is not None
        else None
    )
    return replace(
        pedido,
        reguas=(chave,),
        quesito=chave,
        prazo_s=restante_s,
        contexto=ctx,
    )


_FORMAS_COM_JULGADOR = FORMAS_ITENS | frozenset({"suite", "teste"})


class _FalhaEmRegua(Exception):
    """Uma régua de um pedido com várias não fechou; leva os vereditos que fecharam antes dela.

    Cada régua tem veredito independente: o que fechou e já foi publicado na fila também chega
    inteiro a quem chamou, e a chamada sai com o código da régua que não fechou.
    """

    def __init__(
        self,
        recusa: Recusa,
        vereditos: Sequence[VereditoEmitido],
        parciais: Sequence[VereditoItem],
        regua: str,
        nao_julgadas: Sequence[str],
    ) -> None:
        super().__init__(getattr(recusa, "cura", "régua não fechou"))
        self.recusa = recusa
        self.vereditos = tuple(vereditos)
        self.parciais = tuple(parciais)
        self.regua = regua
        self.nao_julgadas = tuple(nao_julgadas)


def _conferir_reguas_antes_de_colher(
    reguas_casadas: Sequence[ReguaCasada],
    amb: AmbienteVerificacao,
) -> None:
    """Antes de colher o alvo, toda régua casada tem julgador registrado e a versão real do julgador resolve."""
    for rc in reguas_casadas:
        registro = registro_julgadores_de(amb.julgadores)
        if rc.contra_o_que == "producao":
            if rc.servico in registro or rc.servico in _REGISTRO_DESPACHANTES_PRODUCAO:
                continue
        elif rc.forma in _FORMAS_COM_JULGADOR or rc.servico in registro:
            continue
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="executor",
            recebido=sanitizar_recebido(rc.chaves[0]),
            regra="ato:verificar §Qual é o contrato de retorno e de recusa?",
            cura=f"régua '{rc.chaves[0]}' de forma '{rc.forma}' não possui julgador registrado; nenhuma régua foi julgada",
        )
    if not resolver_versao_servico_real():
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="verificador",
            recebido=sanitizar_recebido(", ".join(rc.chaves[0] for rc in reguas_casadas)),
            regra="ato:verificar §Qual é o contrato de retorno e de recusa?",
            cura="a versão real do serviço julgador não resolveu; nenhuma régua foi julgada",
        )


def _exigir_prazo_restante(deadline: float, chave_regua: str) -> float:
    restante_s = deadline - time.monotonic()
    if restante_s > 0:
        return restante_s
    raise Recusa(
        5,
        "tempo-esgotado",
        onde="verificador",
        recebido=sanitizar_recebido(chave_regua),
        regra="ato:verificar §Qual é o contrato de retorno e de recusa?",
        cura="o prazo monotônico externo da chamada esgotou antes de julgar a régua seguinte",
    )


def _despachar_reguas_em_laco(
    pedido: PedidoVerificacao,
    reguas_casadas: Sequence[ReguaCasada],
    despachar_uma: Callable[[PedidoVerificacao, ReguaCasada, AmbienteVerificacao], VereditoEmitido],
    *,
    amb: AmbienteVerificacao,
    deadline: float,
) -> tuple[VereditoEmitido, ...]:
    vereditos: list[VereditoEmitido] = []
    for indice, rc in enumerate(reguas_casadas):
        chave = rc.chaves[0]
        seguintes = tuple(r.chaves[0] for r in reguas_casadas[indice + 1 :])
        try:
            restante_s = _exigir_prazo_restante(deadline, chave)
            sub_pedido = _sub_pedido_regua(pedido, rc, restante_s)
            sub_amb = replace(amb, prazo_s=restante_s)
            vereditos.append(despachar_uma(sub_pedido, rc, sub_amb))
        except ErroVerificacaoParcial as exc:
            raise _FalhaEmRegua(exc.recusa, vereditos, exc.itens, chave, seguintes) from exc
        except Recusa as exc:
            raise _FalhaEmRegua(exc, vereditos, (), chave, seguintes) from exc
    return tuple(vereditos)


def _colher_alvos_construcao(  # noqa: PLR0913 -- parâmetros de coleta de construção
    pedido: PedidoVerificacao,
    classe_alvo: str,
    fichario: LeitorFichario | None,
    amb: AmbienteVerificacao,
    pilha: ExitStack,
    *,
    reguas_chaves: Sequence[str] = (),
) -> tuple[AlvoVerificado, ...]:
    if fichario is None:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="fichario",
            recebido=sanitizar_recebido(",".join(pedido.alvos)),
            regra="ato:verificar §Como o pedido atravessa os sete passos e como o estado vive?",
            cura="fichário indisponível para o plano construção",
        )
    leitor_arvore = (
        (lambda chave, sub: _leitor_arvore_padrao(chave, sub, pilha=pilha))
        if amb.leitor_arvore is _leitor_arvore_padrao
        else amb.leitor_arvore
    )
    return carregar_alvos(
        pedido,
        classe_alvo,
        fichario,
        leitor_arvore=leitor_arvore,
        rastreador=amb.rastreador,
        reguas_chaves=reguas_chaves,
        pilha=pilha,
        sondas_host=amb.sondas_host,
    )


def _abrir_e_colher_card(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    amb: AmbienteVerificacao,
    pilha: ExitStack,
    pilha_retrato: ExitStack | None = None,
) -> tuple[LeitorFichario, tuple[AlvoVerificado, ...], tuple[str, ...]]:
    fichario, _retrato_aberto, _erro_banco, _, _ = _abrir_fichario(
        pedido, classe_alvo, amb, pilha if pilha_retrato is None else pilha_retrato
    )
    if fichario is None:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="fichario",
            recebido=sanitizar_recebido(",".join(pedido.alvos)),
            regra="ato:verificar §Como o pedido atravessa os sete passos e como o estado vive?",
            cura="fichário indisponível para o plano construção",
        )
    alvos = _colher_alvos_construcao(pedido, classe_alvo, fichario, amb, pilha)
    classes_concretas = tuple(dict.fromkeys(a.classe for a in alvos))
    return fichario, alvos, classes_concretas


@dataclass(frozen=True, slots=True)
class _ContextoDespachoProducao:
    pedido: PedidoVerificacao
    classe_alvo: str
    regua_casada: ReguaCasada
    fichario: LeitorFichario | None
    retrato_aberto: Retrato | None
    erro_banco: Recusa | None
    amb: AmbienteVerificacao
    pilha: ExitStack
    todas_chaves: Sequence[str]
    pilha_retrato: ExitStack | None = None


def _despachar_producao_visual(ctx: _ContextoDespachoProducao) -> VereditoEmitido:
    alvos = _colher_alvos_construcao(
        ctx.pedido, ctx.classe_alvo, ctx.fichario, ctx.amb, ctx.pilha, reguas_chaves=ctx.todas_chaves
    )
    if ctx.pilha_retrato is not None:
        ctx.pilha_retrato.close()
    return _despachar_construcao(ctx.pedido, ctx.classe_alvo, ctx.regua_casada, alvos, ctx.amb)


def _despachar_producao_acervo(ctx: _ContextoDespachoProducao) -> VereditoEmitido:
    if ctx.pilha_retrato is not None:
        ctx.pilha_retrato.close()
    return _executar_producao_acervo(ctx.pedido, ctx.classe_alvo, ctx.regua_casada, ctx.amb)


def _despachar_producao_host(ctx: _ContextoDespachoProducao) -> VereditoEmitido:
    return executar_producao(
        ctx.pedido,
        ctx.classe_alvo,
        ctx.regua_casada,
        retrato=ctx.retrato_aberto,
        erro_banco=ctx.erro_banco,
        ambiente=ctx.amb,
    )


_REGISTRO_DESPACHANTES_PRODUCAO: dict[str, Callable[[_ContextoDespachoProducao], VereditoEmitido]] = {
    SERVICO_VISUAL: _despachar_producao_visual,
    SERVICO_ACERVO: _despachar_producao_acervo,
    SERVICO_OPS: _despachar_producao_host,
    SERVICO_SEG: _despachar_producao_host,
}


def _despachar_producao(ctx: _ContextoDespachoProducao) -> VereditoEmitido:
    """Despacha o plano de produção pelo registro declarativo guiado por `apoia-se-em`."""
    servico = ctx.regua_casada.servico
    if servico == SERVICO_VISUAL:
        return _despachar_producao_visual(ctx)
    registro = registro_julgadores_de(ctx.amb.julgadores)
    if servico in registro and len(ctx.regua_casada.reguas) == 1 and len(ctx.pedido.alvos) == 1:
        chave_alvo = ctx.pedido.alvos[0]
        alvo_prod = AlvoVerificado(
            chave=chave_alvo,
            classe=ctx.classe_alvo,
            slug=chave_alvo.split(":", 1)[-1],
            versao="producao",
        )
        emitido = _tentar_julgador_declarativo(ctx.pedido, ctx.regua_casada, (alvo_prod,), ctx.amb)
        if emitido is not None:
            return emitido
    despachante = _REGISTRO_DESPACHANTES_PRODUCAO.get(servico)
    if despachante is not None:
        return despachante(ctx)
    raise Recusa(
        3,
        "dependencia-sem-resposta",
        onde="executor",
        recebido=sanitizar_recebido(servico or ctx.regua_casada.chaves[0]),
        regra="ato:verificar §Como o pedido atravessa os sete passos e como o estado vive?",
        cura=f"serviço de produção '{servico or '(vazio)'}' não possui julgador registrado em apoia-se-em",
    )


def verificar_pedido(
    pedido: PedidoVerificacao,
    ambiente: AmbienteVerificacao | None = None,
) -> VereditoEmitido:
    """Executa os passos 2 a 7 para um `PedidoVerificacao` já validado na borda."""
    if len(pedido.reguas) > 1:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="--regua",
            recebido=sanitizar_recebido(", ".join(pedido.reguas)),
            regra="ato:verificar §Qual é a forma e a regra de unidade da chamada?",
            cura=(
                "verificar_pedido atende uma única régua; "
                "use verificar_pedido_reguas para várias réguas sobre o mesmo alvo"
            ),
            proximo=f"{pedido.verbo} verificar {pedido.alvo} --regua {pedido.reguas[0]}",
        )
    amb = _ambiente_padrao() if ambiente is None else ambiente
    vista = amb.vista if amb.vista is not None else carregar_vista_verificar(amb.caminho_vista)
    classe_alvo = conferir_portoes(pedido, vista)

    with ExitStack() as pilha:
        if classe_alvo == "card":
            with ExitStack() as pilha_retrato:
                fichario, alvos, classes_concretas = _abrir_e_colher_card(
                    pedido, classe_alvo, amb, pilha, pilha_retrato
                )
                regua_casada = casar_regua(
                    pedido, classe_alvo, fichario, classes_alvos=classes_concretas
                )
            return _despachar_construcao(pedido, classe_alvo, regua_casada, alvos, amb)

        with ExitStack() as pilha_retrato:
            regua_casada, fichario, retrato_aberto, erro_banco = _abrir_fichario_e_casar(
                pedido, classe_alvo, amb, pilha_retrato
            )
            if regua_casada.contra_o_que == "producao":
                return _despachar_producao(
                    _ContextoDespachoProducao(
                        pedido=pedido,
                        classe_alvo=classe_alvo,
                        regua_casada=regua_casada,
                        fichario=fichario,
                        retrato_aberto=retrato_aberto,
                        erro_banco=erro_banco,
                        amb=amb,
                        pilha=pilha,
                        todas_chaves=regua_casada.chaves,
                        pilha_retrato=pilha_retrato,
                    )
                )

            alvos = _colher_alvos_construcao(
                pedido, classe_alvo, fichario, amb, pilha, reguas_chaves=regua_casada.chaves
            )
        return _despachar_construcao(pedido, classe_alvo, regua_casada, alvos, amb)


def _despachar_regua_unica(  # noqa: PLR0913 -- preserva fluxo de régua única sem duplicação
    pedido: PedidoVerificacao,
    classe_alvo: str,
    unica: ReguaCasada,
    fichario: LeitorFichario | None,
    retrato_aberto: Retrato | None,
    erro_banco: Recusa | None,
    amb: AmbienteVerificacao,
    pilha: ExitStack,
    todas_chaves: Sequence[str],
    pilha_retrato: ExitStack | None = None,
) -> VereditoEmitido:
    if unica.contra_o_que == "producao":
        return _despachar_producao(
            _ContextoDespachoProducao(
                pedido=pedido,
                classe_alvo=classe_alvo,
                regua_casada=unica,
                fichario=fichario,
                retrato_aberto=retrato_aberto,
                erro_banco=erro_banco,
                amb=amb,
                pilha=pilha,
                todas_chaves=todas_chaves,
                pilha_retrato=pilha_retrato,
            )
        )
    alvos = _colher_alvos_construcao(
        pedido, classe_alvo, fichario, amb, pilha, reguas_chaves=todas_chaves
    )
    if pilha_retrato is not None:
        pilha_retrato.close()
    return _despachar_construcao(pedido, classe_alvo, unica, alvos, amb)


def verificar_pedido_reguas(
    pedido: PedidoVerificacao,
    ambiente: AmbienteVerificacao | None = None,
) -> tuple[VereditoEmitido, ...]:
    """Executa os passos 2 a 7 para um alvo com uma ou mais réguas, emitindo um veredito por régua."""
    if len(pedido.alvos) > 1 and len(pedido.reguas) > 1:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="--regua",
            recebido=sanitizar_recebido(", ".join(pedido.reguas)),
            regra="ato:verificar §Qual é a forma e a regra de unidade da chamada?",
            cura=(
                "não combine vários alvos com várias réguas na mesma chamada; "
                "escolha um único alvo ou uma única régua"
            ),
            proximo=f"{pedido.verbo} verificar {pedido.alvos[0]} --regua {pedido.reguas[0]}",
        )
    amb = _ambiente_padrao() if ambiente is None else ambiente
    vista = amb.vista if amb.vista is not None else carregar_vista_verificar(amb.caminho_vista)
    classe_alvo = conferir_portoes(pedido, vista)
    deadline = time.monotonic() + float(pedido.prazo_s or amb.prazo_s)

    with ExitStack() as pilha:
        if classe_alvo == "card":
            with ExitStack() as pilha_retrato:
                fichario, alvos, classes_concretas = _abrir_e_colher_card(
                    pedido, classe_alvo, amb, pilha, pilha_retrato
                )
                reguas_casadas = casar_reguas(
                    pedido, classe_alvo, fichario, classes_alvos=classes_concretas
                )
            if len(reguas_casadas) == 1:
                return (
                    _despachar_construcao(pedido, classe_alvo, reguas_casadas[0], alvos, amb),
                )
            _conferir_reguas_antes_de_colher(reguas_casadas, amb)
            return _despachar_reguas_em_laco(
                pedido,
                reguas_casadas,
                lambda sp, rc, sa: _despachar_construcao(sp, classe_alvo, rc, alvos, sa),
                amb=amb,
                deadline=deadline,
            )

        with ExitStack() as pilha_retrato:
            reguas_casadas, fichario, retrato_aberto, erro_banco = _abrir_fichario_e_casar_reguas(
                pedido, classe_alvo, amb, pilha_retrato
            )
            reguas_casadas = agrupar_reguas_codigo(reguas_casadas)
            todas_chaves = tuple(ch for rc in reguas_casadas for ch in rc.chaves)
            if len(reguas_casadas) == 1:
                return (
                    _despachar_regua_unica(
                        pedido,
                        classe_alvo,
                        reguas_casadas[0],
                        fichario,
                        retrato_aberto,
                        erro_banco,
                        amb,
                        pilha,
                        todas_chaves,
                        pilha_retrato,
                    ),
                )

            _conferir_reguas_antes_de_colher(reguas_casadas, amb)
            if reguas_casadas[0].contra_o_que == "producao":
                return _despachar_reguas_em_laco(
                    pedido,
                    reguas_casadas,
                    lambda sp, rc, sa: _despachar_producao(
                        _ContextoDespachoProducao(
                            pedido=sp,
                            classe_alvo=classe_alvo,
                            regua_casada=rc,
                            fichario=fichario,
                            retrato_aberto=retrato_aberto,
                            erro_banco=erro_banco,
                            amb=sa,
                            pilha=pilha,
                            todas_chaves=rc.chaves,
                            pilha_retrato=None,
                        )
                    ),
                    amb=amb,
                    deadline=deadline,
                )

            alvos = _colher_alvos_construcao(
                pedido, classe_alvo, fichario, amb, pilha, reguas_chaves=todas_chaves
            )
        return _despachar_reguas_em_laco(
            pedido,
            reguas_casadas,
            lambda sp, rc, sa: _despachar_construcao(sp, classe_alvo, rc, alvos, sa),
            amb=amb,
            deadline=deadline,
        )


def _rodar_pedido(
    pedido: PedidoVerificacao,
    amb: AmbienteVerificacao,
) -> tuple[list[VereditoEmitido], bool]:
    if len(pedido.reguas) > 1 or len(pedido.alvos) <= 1:
        return list(verificar_pedido_reguas(pedido, amb)), pedido.como_json
    # Laço de múltiplos alvos na camada comum do verbo: um veredito singular por alvo, sem junção.
    vereditos: list[VereditoEmitido] = []
    for alvo_unico in pedido.alvos:
        sub_pedido = replace(pedido, alvos=(alvo_unico,), alvo=alvo_unico)
        vereditos.extend(verificar_pedido_reguas(sub_pedido, amb))
    return vereditos, pedido.como_json


def _rodar_fluxo(
    verbo: str,
    argv: Sequence[str],
    amb: AmbienteVerificacao,
    como_json_ref: list[bool],
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[list[VereditoEmitido], bool]:
    pedido = converter_chamada(verbo, argv, prazo_s=amb.prazo_s, env=env)
    como_json_ref[0] = pedido.como_json
    return _rodar_pedido(pedido, amb)


def _executar_laudo(
    pedido: PedidoVerificacao,
    amb: AmbienteVerificacao,
    *,
    env: Mapping[str, str] | None,
    teto_linha: int,
) -> str:
    vista = amb.vista if amb.vista is not None else carregar_vista_verificar(amb.caminho_vista)
    if pedido.verbo not in vista.verbos_aceitam:
        raise Recusa(
            2,
            "ato-nao-aceito",
            onde="verbo",
            recebido=sanitizar_recebido(pedido.verbo),
            regra="ato:verificar §Como o pedido atravessa os sete passos e como o estado vive?",
            cura=f"o verbo '{pedido.verbo}' não declara ligação aceita para ato:verificar",
            proximo="casa verificar capacidade:ontologia --laudo",
        )
    laudo = executar_laudo_motor_frases(pedido, amb, env=env)
    return (
        formatar_laudo_json(laudo, teto_bytes=teto_linha)
        if pedido.como_json
        else formatar_laudo_texto(laudo, verboso=pedido.com_verboso)
    )


_TEMPS_ARVORE: list[Path] = []


def _limpar_temps_arvore() -> None:
    for pasta in _TEMPS_ARVORE:
        shutil.rmtree(pasta, ignore_errors=True)


atexit.register(_limpar_temps_arvore)


def _bancada_raiz() -> Path | None:
    env_b = (os.environ.get("PLATAFIRMA_BANCADA") or "").strip()
    if env_b:
        p = Path(env_b)
        if p.is_dir():
            return p
    cfg = Path(
        os.environ.get("PLATAFIRMA_ARQUIVO_BANCADA")
        or (Path.home() / ".config" / "platafirma" / "bancada")
    )
    try:
        linhas = cfg.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if linhas and linhas[0].strip():
        p = Path(linhas[0].strip())
        if p.is_dir():
            return p
    return None


def _head_git(pasta: Path) -> str | None:
    if not (pasta / ".git").exists():
        return None
    proc = subprocess.run(
        ["git", "-C", str(pasta), "rev-parse", "--verify", "HEAD"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else None


def _worktrees_em(pasta: Path) -> list[Path]:
    if not pasta.is_dir():
        return []
    return [d for d in sorted(pasta.iterdir()) if (d / ".git").exists()]


def _candidatas_bancada(repo: str) -> list[Path]:
    out: list[Path] = []
    harness_dir = (os.environ.get("PF_HARNESS_DIR") or "").strip()
    if repo == "platafirma-harness" and harness_dir and Path(harness_dir).is_dir():
        out.append(Path(harness_dir))
    bancada = _bancada_raiz()
    if bancada is None:
        return out
    wt_repo = bancada / "wt" / repo
    out.extend(_worktrees_em(wt_repo))
    return out


def _materializar_espelho(espelho: Path, revisao: str) -> tuple[Path, str] | None:
    if not espelho.is_dir():
        return None
    proc_rev = subprocess.run(
        ["git", "--git-dir", str(espelho), "rev-parse", "--verify", f"{revisao}^{{commit}}"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if proc_rev.returncode != 0 or not proc_rev.stdout.strip():
        return None
    sha_full = proc_rev.stdout.strip()
    tmp = Path(tempfile.mkdtemp(prefix=f"pf-verif-{sha_full[:8]}-"))
    _TEMPS_ARVORE.append(tmp)
    tar_arq = tmp / ".arvore.tar"
    proc_arc = subprocess.run(
        ["git", "--git-dir", str(espelho), "archive", "--format=tar", "-o", str(tar_arq), sha_full],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc_arc.returncode != 0:
        return None
    with tarfile.open(tar_arq, "r") as tf:
        tf.extractall(tmp, filter="data")
    tar_arq.unlink(missing_ok=True)
    return tmp, sha_full


def _achar_revisao_em_release(dir_fam: Path, revisao: str) -> tuple[Path, str] | None:
    exato = dir_fam / revisao
    if exato.is_dir():
        return exato.resolve(), exato.name
    if dir_fam.is_dir():
        cands = [
            d
            for d in sorted(dir_fam.iterdir())
            if d.is_dir()
            and not d.name.startswith(".")
            and d.name != "current"
            and d.name.startswith(revisao)
        ]
        if len(cands) == 1:
            return cands[0].resolve(), cands[0].name
    return None


def _resolver_revisao_explicita(
    dir_fam: Path,
    repo: str,
    revisao: str,
    *,
    pilha: ExitStack | None = None,
) -> tuple[Path, str]:
    achado = _achar_revisao_em_release(dir_fam, revisao)
    if achado is not None:
        return achado
    bancada = _bancada_raiz()
    origens: list[Path] = [*_candidatas_bancada(repo), dir_fam / ".repo.git"]
    if bancada is not None:
        origens.append(bancada / "base" / f"{repo}.git")
    for origem in origens:
        limpa = extrair_arvore_limpa(origem, revisao, pilha=pilha)
        if limpa is not None:
            if pilha is None:
                _TEMPS_ARVORE.append(limpa[0])
            return limpa
    for esp in (
        dir_fam / ".repo.git",
        *((bancada / "base" / f"{repo}.git",) if bancada else ()),
    ):
        mat = _materializar_espelho(esp, revisao)
        if mat is not None:
            return mat
    raise Recusa(
        1,
        "alvo-inexistente",
        onde="revisao",
        recebido=sanitizar_recebido(f"repositorio:{repo} {revisao}"),
        regra="ato:verificar §Como o pedido atravessa os sete passos e como o estado vive?",
        cura=f"a revisão '{revisao}' não foi encontrada na release nem no espelho de '{repo}'",
        proximo=f"ops listar arvore-da-release {repo}",
    )


def _resolver_arvore_repositorio(
    repo: str,
    revisao: str | None,
    *,
    pilha: ExitStack | None = None,
) -> tuple[Path, str]:
    rel_raiz = Path(os.environ.get("PF_RELEASE_RAIZ") or "/opt/platafirma")
    dir_fam = rel_raiz / repo
    if revisao:
        return _resolver_revisao_explicita(dir_fam, repo, revisao, pilha=pilha)
    atual = dir_fam / "current"
    if atual.is_dir():
        real = atual.resolve()
        return real, real.name
    cands_b = _candidatas_bancada(repo)
    if cands_b:
        raiz = cands_b[0].resolve()
        return raiz, _head_git(raiz) or "head"
    raise Recusa(
        1,
        "alvo-inexistente",
        onde="alvo",
        recebido=sanitizar_recebido(f"repositorio:{repo}"),
        regra="ato:verificar §Como o pedido atravessa os sete passos e como o estado vive?",
        cura=f"o repositório '{repo}' não tem árvore servida nem bancada aberta",
        proximo="ops listar arvore-da-release release",
    )


def _leitor_arvore_padrao(
    chave: str,
    substrato: str | None,
    *,
    pilha: ExitStack | None = None,
) -> AlvoVerificado | None:
    classe, _, slug = chave.partition(":")
    if classe == "release" and slug:
        return leitor_arvore_release(chave, substrato)
    if classe == "repositorio" and slug:
        revisao = (
            substrato.removeprefix("revisao:")
            if substrato and substrato.startswith("revisao:")
            else None
        )
        raiz, versao = _resolver_arvore_repositorio(slug, revisao, pilha=pilha)
        return AlvoVerificado(chave=chave, classe=classe, slug=slug, versao=versao, raiz=raiz)
    if classe == "componente" and slug:
        harness_dir = (os.environ.get("PF_HARNESS_DIR") or "").strip()
        if harness_dir and Path(harness_dir).is_dir():
            raiz = Path(harness_dir).resolve()
            return AlvoVerificado(
                chave=chave,
                classe=classe,
                slug=slug,
                versao=_head_git(raiz) or raiz.name,
                raiz=raiz,
            )
        rel_raiz = Path(os.environ.get("PF_RELEASE_RAIZ") or "/opt/platafirma")
        atual = rel_raiz / "platafirma-harness" / "current"
        if atual.is_dir():
            real = atual.resolve()
            return AlvoVerificado(
                chave=chave,
                classe=classe,
                slug=slug,
                versao=real.name,
                raiz=real,
            )
    return None


def _ambiente_padrao() -> AmbienteVerificacao:
    from despacho.suite import DelegadorSuiteDespacho

    return AmbienteVerificacao(
        delegador_suite=DelegadorSuiteDespacho(),
        leitor_arvore=_leitor_arvore_padrao,
        julgadores=RegistroJulgadores({SERVICO_VISUAL: _JulgadorVisualLazy()}),
    )


def executar(
    verbo: str,
    argv: Sequence[str],
    *,
    ambiente: AmbienteVerificacao | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    env: Mapping[str, str] | None = None,
) -> int:
    """Executa `<verbo> verificar <argv…>` e devolve o código de saída (0 a 5)."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    amb = _ambiente_padrao() if ambiente is None else ambiente
    como_json_ref = [False]
    verboso_ref = [False]
    teto_linha = TETO_SAIDA_BYTES - 1

    try:
        pedido = converter_chamada(verbo, argv, prazo_s=amb.prazo_s, env=env)
        como_json_ref[0] = pedido.como_json
        verboso_ref[0] = pedido.com_verboso
        if pedido.com_laudo:
            saida_laudo = _executar_laudo(pedido, amb, env=env, teto_linha=teto_linha)
            out.write(saida_laudo + "\n")
            out.flush()
            return 0
        vereditos, como_json = _rodar_pedido(pedido, amb)
    except _FalhaEmRegua as falha:
        for veredito in falha.vereditos:
            out.write(
                (
                    formatar_json(veredito, teto_bytes=teto_linha)
                    if como_json_ref[0]
                    else formatar_texto(veredito, verboso=verboso_ref[0])
                )
                + "\n"
            )
        if falha.parciais:
            parciais_txt = (
                formatar_parciais_json(falha.parciais, teto_bytes=teto_linha)
                if como_json_ref[0]
                else formatar_parciais_texto(falha.parciais, verboso=verboso_ref[0])
            )
            out.write(parciais_txt + "\n")
        out.flush()
        return _escrever_recusa_regua(falha, err, verbo=verbo)
    except ErroVerificacaoParcial as parcial:
        if parcial.itens:
            parcial_txt = (
                formatar_parciais_json(parcial.itens, teto_bytes=teto_linha)
                if como_json_ref[0]
                else formatar_parciais_texto(parcial.itens, verboso=verboso_ref[0])
            )
            out.write(parcial_txt + "\n")
            out.flush()
        return _escrever_recusa_json(parcial.recusa, err, verbo=verbo)
    except Recusa as recusa:
        return _escrever_recusa_json(recusa, err, verbo=verbo)
    except Exception as exc:  # noqa: BLE001 — borda: falha inesperada vira saída 5, nunca conforme
        recusa_interna = Recusa(
            5,
            "falha-interna",
            onde="verificador",
            recebido=sanitizar_recebido(f"{type(exc).__name__}: {exc}")[:_TETO_RECEBIDO_ERRO],
            regra="ato:verificar §Qual é o contrato de retorno e de recusa?",
            cura="erro interno inesperado no verificador; abra incidente",
        )
        return _escrever_recusa_json(recusa_interna, err, verbo=verbo)

    for veredito in vereditos:
        saida_texto = (
            formatar_json(veredito, teto_bytes=teto_linha)
            if como_json
            else formatar_texto(veredito, verboso=verboso_ref[0])
        )
        out.write(saida_texto + "\n")
    out.flush()
    return 0
