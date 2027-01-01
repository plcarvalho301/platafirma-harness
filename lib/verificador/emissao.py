"""emissao — passo 6 (quatro regras de fecho) e passo 7 (chave única e evento degradável na fila).

Estado transitório exclusivo na memória do processo: nunca grava no Valkey da sessão
(`mensageria-msg-mem`) e nunca transforma falha na fila após o fecho em saída 3.
"""
from __future__ import annotations

import json
import os
import subprocess
import uuid
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cliente_io.recusa import Recusa
from descanso.guardados import EventosGuardados
from descanso.publicar import (
    PRODUTOR_DA_FILA,
    RE_CHAVE_DE_FICHA,
    GravadorEventos,
    Mensagem,
    nova_origem_da_fila,
)

from .tipos import (
    FORMAS_ITENS,
    VERSAO_CONTRATO,
    AlvoColhido,
    AlvoVerificado,
    AmbienteVerificacao,
    ContextoVerificacao,
    QuesitoResolvido,
    RecorteVisual,
    ResultadoJulgamento,
    VereditoEmitido,
    VereditoItem,
)

_REGRA_EMISSAO = "ato:verificar §Como o pedido atravessa os sete passos e como o estado vive?"
_REGRA_FECHO = "ato:verificar §Quais são os nove tipos de quesito e as quatro regras de fecho?"
_TIMEOUT_FILA_PADRAO_S = 3.0
_DESTINO_EVENTOS = "componente:eventos"
_ETIQUETAS_VEREDITO = ("componente:verificador", "ato:verificar")
_TEXTO_MAX_EVENTO = 512
_ENUNCIADO_MAX_EVENTO = 32768
_VERSOES_PROIBIDAS = frozenset({"", "desenvolvimento", "dev", "unknown", "desconhecida"})

PublicadorFila = Callable[[Mapping[str, Any], float], None]


def _agora_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def resolver_versao_servico_real(versao_informada: str | None = None) -> str:
    """Resolve a revisão real do serviço servido; devolve vazio se não houver revisão válida."""
    limpa = (versao_informada or "").strip()
    if limpa.lower() not in _VERSOES_PROIBIDAS:
        return limpa
    for var in ("PF_VERSAO_SERVICO", "PF_RELEASE_SHA", "PLATAFIRMA_RELEASE_SHA"):
        cand = (os.environ.get(var) or "").strip()
        if cand and cand.lower() not in _VERSOES_PROIBIDAS:
            return cand
    rel_raiz = Path(
        (os.environ.get("PF_RELEASE_RAIZ") or os.environ.get("PLATAFIRMA_RELEASE_RAIZ") or "/opt/platafirma").strip()
    )
    atual = rel_raiz / "platafirma-harness" / "current"
    try:
        if atual.exists():
            nome = atual.resolve().name.strip()
            if nome and nome.lower() not in _VERSOES_PROIBIDAS and nome != "current":
                return nome
    except OSError:
        pass
    raiz_repo = Path(__file__).resolve().parents[2]
    if (raiz_repo / ".git").exists():
        try:
            proc = subprocess.run(
                ["git", "-C", str(raiz_repo), "rev-parse", "--short=12", "HEAD"],
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            sha = proc.stdout.strip()
            if proc.returncode == 0 and sha and sha.lower() not in _VERSOES_PROIBIDAS:
                return sha
        except (OSError, subprocess.SubprocessError):
            pass
    return ""


def exigir_versao_servico(versao_servico: str, *, servico: str) -> str:
    """Exige revisão real do serviço julgador; versão vazia ou placeholder sai 2."""
    limpa = (versao_servico or "").strip()
    if limpa.lower() in _VERSOES_PROIBIDAS:
        raise Recusa(
            2,
            "versao-servico-ausente",
            onde="versao_servico",
            recebido=f"{servico}@{limpa or '(vazia)'}",
            regra=_REGRA_EMISSAO,
            cura=f"o serviço julgador '{servico}' não declarou revisão real servida; versão vazia ou 'desenvolvimento' é recusada",
            proximo="ops listar arvore-da-release release",
        )
    return limpa


def compor_retrato_colhido(
    retrato_base: str,
    recorte: RecorteVisual | None = None,
) -> str:
    """Compõe `retrato_colhido` com a assinatura normalizada do recorte visual."""
    base = (retrato_base or "").strip() or "vigente"
    if recorte is None:
        return base
    assinatura = recorte.assinatura()
    return base if assinatura in base else f"{base};{assinatura}"


def montar_chave_canonica(
    *,
    alvo: str,
    retrato_colhido: str,
    servico: str,
    versao_servico: str,
    quesito: str,
    versao_quesito: str,
    ambiente: str,
    recorte: RecorteVisual | None = None,
) -> str:
    """Monta a chave canônica única do veredito com linhagem do retrato colhido."""
    versao_ok = exigir_versao_servico(versao_servico, servico=servico)
    retrato_ef = compor_retrato_colhido(retrato_colhido, recorte) if recorte is not None else retrato_colhido
    alvo_ref = f"{alvo}@{retrato_ef}" if retrato_ef else alvo
    serv_ref = f"{servico}@{versao_ok}"
    quesito_ref = f"{quesito}@{versao_quesito}" if versao_quesito else quesito
    return f"{alvo_ref}|{serv_ref}|{quesito_ref}|{ambiente}"


def _checar_limites_execucao(
    resultado_julg: ResultadoJulgamento,
    orcamento_guarda_ms: int | None,
) -> tuple[str, str | None, str] | None:
    if (
        orcamento_guarda_ms is not None
        and resultado_julg.duracao_ms is not None
        and resultado_julg.duracao_ms > orcamento_guarda_ms
    ):
        return (
            "nao",
            "divergente",
            f"orcamento da guarda excedido ({resultado_julg.duracao_ms} ms > {orcamento_guarda_ms} ms)",
        )
    if resultado_julg.paciencia_esgotada:
        return (
            "nao-sei",
            "inconclusivo",
            resultado_julg.causa or "paciencia do julgador esgotada",
        )
    return None


def fechar_gabarito(
    resultado_julg: ResultadoJulgamento,
    *,
    orcamento_guarda_ms: int | None = None,
) -> tuple[str, str, str]:
    """Regra de fecho de gabarito e checklist: bloqueante divergente > abstenção bloqueante > conforme."""
    limite = _checar_limites_execucao(resultado_julg, orcamento_guarda_ms)
    if limite is not None:
        return limite[0], limite[1] or "inconclusivo", limite[2]
    bloqueantes = [a for a in resultado_julg.apontamentos if a.severidade == "bloqueante"]
    if bloqueantes:
        return (
            "nao",
            "divergente",
            resultado_julg.causa or f"{len(bloqueantes)} apontamento(s) bloqueante(s)",
        )
    if resultado_julg.abstencoes_bloqueantes:
        return (
            "nao-sei",
            "inconclusivo",
            resultado_julg.causa or f"abstencao em item bloqueante: {', '.join(resultado_julg.abstencoes_bloqueantes)}",
        )
    return "sim", "conforme", resultado_julg.causa or "todos os itens bloqueantes atendidos"


def fechar_teste(
    resultado_julg: ResultadoJulgamento,
    *,
    orcamento_guarda_ms: int | None = None,
) -> tuple[str, str, str]:
    """Regra de fecho de teste: tudo ou nada, ignorando casos em quarentena válida."""
    limite = _checar_limites_execucao(resultado_julg, orcamento_guarda_ms)
    if limite is not None:
        return limite[0], limite[1] or "inconclusivo", limite[2]
    if resultado_julg.casos_falharam > 0:
        return (
            "nao",
            "divergente",
            resultado_julg.causa or f"{resultado_julg.casos_falharam} caso(s) de teste falharam",
        )
    ativos = resultado_julg.casos_passaram + resultado_julg.casos_falharam
    if ativos <= 0:
        return (
            "nao-sei",
            "inconclusivo",
            resultado_julg.causa or "nenhum caso de teste ativo julgou o alvo",
        )
    return "sim", "conforme", resultado_julg.causa or f"{resultado_julg.casos_passaram} caso(s) de teste passaram"


def fechar_bateria(
    quesito: QuesitoResolvido,
    resultado_julg: ResultadoJulgamento,
    *,
    orcamento_guarda_ms: int | None = None,
) -> tuple[str, str, str]:
    """Regra de fecho de bateria: mede taxa com amostra mínima; aplica corte e margem quando informados."""
    limite = _checar_limites_execucao(resultado_julg, orcamento_guarda_ms)
    if limite is not None:
        return limite[0], limite[1] or "inconclusivo", limite[2]
    amostra = resultado_julg.casos_passaram + resultado_julg.casos_falharam
    if amostra < quesito.amostra_minima:
        return (
            "nao-sei",
            "inconclusivo",
            resultado_julg.causa or f"amostra abaixo da minima ({amostra} < {quesito.amostra_minima})",
        )
    taxa = resultado_julg.casos_passaram / amostra
    if quesito.taxa_corte is None:
        return (
            "sim",
            "conforme",
            resultado_julg.causa
            or f"taxa medida {taxa:.4f} ({resultado_julg.casos_passaram}/{amostra}, sem piso de corte)",
        )
    margem = quesito.margem or 0.0
    if margem > 0 and abs(taxa - quesito.taxa_corte) < margem:
        return (
            "nao-sei",
            "inconclusivo",
            resultado_julg.causa or f"taxa {taxa:.4f} dentro da margem de {quesito.taxa_corte:.4f}",
        )
    if taxa >= quesito.taxa_corte:
        return "sim", "conforme", resultado_julg.causa or f"taxa {taxa:.4f} >= corte {quesito.taxa_corte:.4f}"
    return "nao", "divergente", resultado_julg.causa or f"taxa {taxa:.4f} < corte {quesito.taxa_corte:.4f}"


def fechar_regra_direta(
    resultado_julg: ResultadoJulgamento,
    *,
    orcamento_guarda_ms: int | None = None,
) -> tuple[str, None, str]:
    """Regra de fecho direta (quesito que não é verificação): sim ou nao, constatacao=None."""
    if (
        orcamento_guarda_ms is not None
        and resultado_julg.duracao_ms is not None
        and resultado_julg.duracao_ms > orcamento_guarda_ms
    ):
        return "nao", None, "orcamento da guarda excedido"
    if resultado_julg.regra_permitiu is True:
        return "sim", None, resultado_julg.causa or "regra direta permitiu"
    return "nao", None, resultado_julg.causa or "sem regra direta que permita"


def fechar_veredito(
    quesito: QuesitoResolvido,
    resultado_julg: ResultadoJulgamento,
    *,
    orcamento_guarda_ms: int | None = None,
) -> tuple[str, str | None, str]:
    """Despacha o passo 6 para uma das quatro regras fechadas de `ato:verificar`."""
    if quesito.forma in FORMAS_ITENS:
        return fechar_gabarito(resultado_julg, orcamento_guarda_ms=orcamento_guarda_ms)
    if quesito.forma == "teste":
        return fechar_teste(resultado_julg, orcamento_guarda_ms=orcamento_guarda_ms)
    if quesito.forma == "bateria":
        return fechar_bateria(quesito, resultado_julg, orcamento_guarda_ms=orcamento_guarda_ms)
    if quesito.forma == "regra-direta":
        return fechar_regra_direta(resultado_julg, orcamento_guarda_ms=orcamento_guarda_ms)
    raise Recusa(
        2,
        "regua-incompativel",
        onde="forma",
        recebido=quesito.forma,
        regra=_REGRA_FECHO,
        cura="forma de quesito fora das quatro regras fechadas (gabarito, checklist, teste, bateria, regra-direta)",
    )


def _montar_assunto_veredito(evento: Mapping[str, Any]) -> str:
    resultado = str(evento.get("resultado") or "").strip() or "nao-sei"
    constatacao = str(evento.get("constatacao") or "").strip()
    alvo = str(evento.get("alvo") or "").strip()
    quesito = str(evento.get("quesito") or "").strip()
    estado = f"{resultado} ({constatacao})" if constatacao else resultado
    partes = [f"veredito {estado}"]
    if alvo:
        partes.append(f"em {alvo}")
    if quesito:
        partes.append(f"contra {quesito}")
    return " ".join(partes)[:_TEXTO_MAX_EVENTO]


def _montar_apoios_veredito(evento: Mapping[str, Any]) -> list[str]:
    candidatos: list[str] = []
    chave = str(evento.get("chave") or "").strip()
    pedido_id = str(evento.get("pedido_id") or "").strip()
    quesito = str(evento.get("quesito") or "").strip()
    servico = str(evento.get("servico") or "").strip()
    if chave:
        candidatos.append(f"chave:{chave}")
    if pedido_id:
        candidatos.append(f"pedido:{pedido_id}")
    if quesito:
        candidatos.append(quesito)
    if servico:
        candidatos.append(servico)
    saida: list[str] = []
    for item in candidatos:
        if len(item) <= _TEXTO_MAX_EVENTO and not item.startswith("-") and item not in saida:
            saida.append(item)
    return saida


def _montar_corpo_veredito(evento: Mapping[str, Any], assunto: str) -> str:
    dado = dict(evento)
    corpo = json.dumps(dado, ensure_ascii=False, separators=(",", ":"))
    limite_corpo = _ENUNCIADO_MAX_EVENTO - len(assunto) - 2
    if len(corpo) <= limite_corpo:
        return corpo
    causa = str(dado.get("causa") or "")
    excesso = len(corpo) - limite_corpo
    if causa and excesso < len(causa):
        dado["causa"] = causa[: max(0, len(causa) - excesso - 3)] + "..."
        return json.dumps(dado, ensure_ascii=False, separators=(",", ":"))
    dado["causa"] = ""
    return json.dumps(dado, ensure_ascii=False, separators=(",", ":"))[:limite_corpo]


def _evento_de_mensagem(evento: Mapping[str, Any], cadeira: str) -> dict[str, Any]:
    """O veredito na forma da família `mensagem`, igual à que `fila enviar componente:eventos` monta."""
    assunto = _montar_assunto_veredito(evento)
    sessao = (os.environ.get("PF_SESSAO") or "").strip()
    alvo = str(evento.get("alvo") or "").strip()
    if len(alvo) > _TEXTO_MAX_EVENTO:
        alvo = ""
    alvo_e_ficha = RE_CHAVE_DE_FICHA.fullmatch(alvo) is not None
    mensagem = Mensagem.de_dict(
        {
            "enunciado": f"{assunto}\n\n{_montar_corpo_veredito(evento, assunto)}",
            "quem": cadeira,
            "destinatario": [_DESTINO_EVENTOS],
            "tipo-de-mensagem": "afirmacao",
            "ocorrido_em": evento["hora"],
            "sobre": alvo if alvo_e_ficha else _DESTINO_EVENTOS,
            "etiqueta": list(_ETIQUETAS_VEREDITO),
            "apoio": _montar_apoios_veredito(evento),
        },
        sessao=sessao if sessao != "-" else None,
    )
    return GravadorEventos().evento_de(
        mensagem,
        produtor=PRODUTOR_DA_FILA,
        origem=nova_origem_da_fila(cadeira, datetime.now(timezone.utc)),
        payload={"ref": alvo} if alvo and not alvo_e_ficha else None,
    )


def _guardar_para_entrega(evento: Mapping[str, Any], _timeout_s: float) -> None:
    """Guarda o evento em disco, sem esperar o banco de eventos; a passada do `sinal` o entrega."""
    cadeira = (os.environ.get("PF_CADEIRA") or "").strip()
    if not cadeira:
        raise RuntimeError("sem cadeira na sessão (PF_CADEIRA ausente)")
    EventosGuardados().guardar(_evento_de_mensagem(evento, cadeira))


def publicar_evento_veredito(
    evento: Mapping[str, Any],
    *,
    publicador: PublicadorFila | None = None,
    timeout_s: float = _TIMEOUT_FILA_PADRAO_S,
) -> tuple[bool, str | None]:
    """Guarda o evento do veredito para entrega, ou o passa ao `publicador`, sem nunca derrubar a verificação.

    `timeout_s` só vale para o `publicador` recebido, porque guardar não fala com a rede.
    """
    desligado = (os.environ.get("PF_VERIFICADOR_SEM_FILA") or "").strip().lower() in {"1", "true", "sim"}
    if desligado and publicador is None:
        return False, "publicacao na fila desabilitada por ambiente"
    fn = publicador if publicador is not None else _guardar_para_entrega
    try:
        fn(evento, timeout_s)
        return True, None
    except Exception as exc:  # noqa: BLE001 — degradacao explicita exigida pelo contrato (ato:verificar)
        msg = " ".join(str(exc).splitlines()).strip() or type(exc).__name__
        return False, msg[:200]


def emitir_veredito(
    quesito: QuesitoResolvido,
    alvo: AlvoColhido,
    resultado_julg: ResultadoJulgamento,
    contexto: ContextoVerificacao,
    *,
    ambiente: AmbienteVerificacao | None = None,
    orcamento_guarda_ms: int | None = None,
    publicador_fila: PublicadorFila | None = None,
    timeout_fila_s: float = _TIMEOUT_FILA_PADRAO_S,
) -> VereditoEmitido:
    """Executa passo 6 (fecho) e passo 7 (chave única + evento degradável na fila)."""
    amb = ambiente or AmbienteVerificacao()
    resultado, constatacao, causa = fechar_veredito(
        quesito,
        resultado_julg,
        orcamento_guarda_ms=orcamento_guarda_ms,
    )
    servico = resultado_julg.servico or quesito.apoia_se_em or ""
    versao_servico = exigir_versao_servico(resultado_julg.versao_servico, servico=servico)
    recorte = alvo.dados.recorte if isinstance(alvo.dados, AlvoVerificado) else None
    retrato_ef = (
        compor_retrato_colhido(alvo.retrato_colhido, recorte)
        if recorte is not None
        else alvo.retrato_colhido
    )
    chave = montar_chave_canonica(
        alvo=alvo.chave_canonica,
        retrato_colhido=retrato_ef,
        servico=servico,
        versao_servico=versao_servico,
        quesito=quesito.chave,
        versao_quesito=quesito.versao,
        ambiente=amb.ambiente_chave,
    )
    hora = _agora_utc_iso()
    pedido_id = contexto.pedido_id or uuid.uuid4().hex
    evento_payload = {
        "tipo": "veredito",
        "chave": chave,
        "pedido_id": pedido_id,
        "sessao_id": contexto.sessao_id,
        "verbo": contexto.verbo,
        "sujeito": contexto.sujeito,
        "alvo": alvo.chave_canonica,
        "retrato_colhido": retrato_ef,
        "quesito": quesito.chave,
        "versao_quesito": quesito.versao,
        "servico": servico,
        "versao_servico": versao_servico,
        "resultado": resultado,
        "constatacao": constatacao,
        "modo": resultado_julg.modo,
        "metodo": resultado_julg.metodo,
        "hora": hora,
        "causa": causa,
    }
    if recorte is not None:
        evento_payload["recorte"] = recorte.assinatura()
    pub_fn = publicador_fila if publicador_fila is not None else amb.publicador_fila
    evento_publicado, motivo_nao_pub = publicar_evento_veredito(
        evento_payload,
        publicador=pub_fn,
        timeout_s=timeout_fila_s,
    )
    item = VereditoItem(
        alvo=alvo.chave_canonica,
        resultado=resultado,
        constatacao=constatacao,
        apontamentos=resultado_julg.apontamentos,
        modo=resultado_julg.modo,
        quesito=quesito.chave,
        chave=chave,
        motor=servico,
        versao_servico=versao_servico,
        versao_regua=quesito.versao,
        nao_julgados=tuple(nj.item for nj in resultado_julg.nao_julgados),
        marca_catraca=resultado_julg.marca_catraca,
        contexto=resultado_julg.contexto,
        metodo=resultado_julg.metodo,
        servido=resultado_julg.servido,
        retrato_colhido=retrato_ef,
    )
    return VereditoEmitido(
        versao_contrato=VERSAO_CONTRATO,
        resultado=resultado,
        constatacao=constatacao,
        modo=resultado_julg.modo,
        quesito=quesito.chave,
        chave=chave,
        motor=servico,
        itens=(item,),
        apontamentos=resultado_julg.apontamentos,
        nao_julgados=resultado_julg.nao_julgados,
        marca_catraca=resultado_julg.marca_catraca,
        metodo=resultado_julg.metodo,
        versao_quesito=quesito.versao,
        servico=servico,
        versao_servico=versao_servico,
        alvo=alvo.chave_canonica,
        retrato_colhido=retrato_ef,
        hora=hora,
        causa=causa,
        medida=resultado_julg.medida,
        evento_publicado=evento_publicado,
        motivo_nao_publicacao=motivo_nao_pub,
        pedido_id=pedido_id,
        sessao_id=contexto.sessao_id,
    )
