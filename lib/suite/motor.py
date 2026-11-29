"""motor — a suíte de testes como motor que reúne o executor de testes como jurado (cards #4454 e #4502).

A suíte não julga caso nenhum: recebe duas ou mais chaves de ficha de teste (por delegação
via ato despachar), aciona o executor de testes uma vez por ficha, preserva cada veredito
como saiu e emite o laudo com o resultado combinado:
- qualquer `nao` ou paciência esgotada → `nao` (`divergente`)
- sem `nao`, qualquer `nao-sei` → `nao-sei` (`inconclusivo`), herdando a catraca quando todos os `nao-sei` a carregam
- todos `sim` → `sim` (`conforme`)

A saída 5 (`tempo-esgotado`) fica reservada ao corte pelo tempo máximo da instrução, sempre
acima da paciência da guarda.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from suite.executor import (
    ApontamentoTeste,
    ErroExecutorTestes,
    OpcoesExecucaoTeste,
    VereditoTeste,
    julgar_ficha,
    versao_servico,
)

MOTOR_CHAVE = "motor:harness:suite-de-testes"
_MAX_CASOS_MAIS_LENTOS = 5


class ErroLaudoSuite(Exception):
    """Falha ao montar o laudo da suíte, preservando os vereditos das fichas já julgadas."""

    def __init__(
        self,
        saida: int,
        codigo: str,
        detalhe: str,
        *,
        vereditos_parciais: Sequence[VereditoTeste] = (),
    ) -> None:
        super().__init__(detalhe)
        self.saida = int(saida)
        self.codigo = str(codigo)
        self.detalhe = str(detalhe)
        self.vereditos_parciais = tuple(vereditos_parciais)


@dataclass(frozen=True, slots=True)
class LaudoSuite:
    """Laudo consolidado emitido pela suíte de testes a partir dos vereditos do jurado."""

    alvo: str
    resultado: str
    constatacao: str
    vereditos: tuple[VereditoTeste, ...]
    motor: str
    versao_motor: str
    apontamentos: tuple[ApontamentoTeste, ...] = ()
    reutilizavel: bool = True
    motivo_sem_reuso: str = ""
    paciencia_esgotada: bool = False
    marca_catraca: Any | None = None
    casos_mais_lentos: tuple[tuple[str, float], ...] = ()


def combinar_resultados(vereditos: Sequence[Any]) -> tuple[str, str]:
    """Combina os vereditos individuais segundo a regra de fecho do laudo."""
    if not vereditos:
        return "nao-sei", "inconclusivo"
    if any(v.resultado == "nao" for v in vereditos):
        return "nao", "divergente"
    if any(v.resultado == "nao-sei" for v in vereditos):
        return "nao-sei", "inconclusivo"
    return "sim", "conforme"


def _herdar_marca_catraca(vereditos: Sequence[Any]) -> Any | None:
    """Herda a marca da catraca quando todos os vereditos `nao-sei` a carregam."""
    inconclusivos = [v for v in vereditos if v.resultado == "nao-sei"]
    if not inconclusivos:
        return None
    marcas = [getattr(v, "marca_catraca", None) for v in inconclusivos]
    if any(m is None for m in marcas):
        return None

    from verificador.tipos import MarcaCatraca

    itens: list[str] = []
    for m in marcas:
        for item in getattr(m, "itens", ()):
            if item not in itens:
                itens.append(item)
    data_fim = min(str(getattr(m, "data_fim", "")) for m in marcas)
    return MarcaCatraca(itens=tuple(itens), data_fim=data_fim)


def _herdar_reuso(
    vereditos: Sequence[Any],
    *,
    paciencia_esgotada: bool,
) -> tuple[bool, str]:
    if paciencia_esgotada:
        return False, "nao-por-paciencia"
    for v in vereditos:
        if getattr(v, "reutilizavel", True) is False:
            motivo = str(getattr(v, "motivo_sem_reuso", "") or "veredito-nao-reutilizavel")
            return False, motivo
    return True, ""


def _top_casos_mais_lentos(
    vereditos: Sequence[Any],
    *,
    limite: int = _MAX_CASOS_MAIS_LENTOS,
) -> tuple[tuple[str, float], ...]:
    todos: list[tuple[str, float]] = []
    for v in vereditos:
        duracoes = getattr(v, "duracoes_casos", ()) or ()
        if duracoes:
            todos.extend((str(cid), float(dur)) for cid, dur in duracoes)
        else:
            for ap in getattr(v, "apontamentos", ()) or ():
                if getattr(ap, "duracao_s", None) is not None:
                    todos.append((f"{ap.lugar}::{ap.item}", float(ap.duracao_s)))
    todos.sort(key=lambda par: par[1], reverse=True)
    return tuple(todos[:limite])


def _apontamentos_paciencia(
    alvo_chave: str,
    paciencia_s: float,
    mais_lentos: Sequence[tuple[str, float]],
) -> tuple[ApontamentoTeste, ...]:
    if not mais_lentos:
        return (
            ApontamentoTeste(
                item="paciencia-esgotada",
                alvo=alvo_chave,
                lugar=MOTOR_CHAVE,
                exigencia=f"paciência da guarda ({paciencia_s:.1f}s) esgotada antes do fim da suíte",
                severidade="bloqueante",
                cura="reduzir o tempo dos casos ou o raio da mudança",
            ),
        )
    return tuple(
        ApontamentoTeste(
            item=cid.split("::", 1)[-1],
            alvo=alvo_chave,
            lugar=cid.split("::", 1)[0],
            exigencia=(
                f"paciência da guarda ({paciencia_s:.1f}s) esgotada; "
                f"caso lento {cid} levou {dur:.3f}s"
            ),
            severidade="bloqueante",
            cura=f"otimizar o caso {cid} ({dur:.3f}s) ou reduzir o raio da guarda",
            duracao_s=dur,
        )
        for cid, dur in mais_lentos
    )


def julgar_laudo(
    chaves_fichas: Sequence[str],
    arvore: str | Path,
    *,
    opcoes: OpcoesExecucaoTeste | None = None,
    jurado_fn: Callable[..., VereditoTeste] | None = None,
    paciencia_s: float | None = None,
) -> LaudoSuite:
    """Aciona o executor de testes para cada ficha em `chaves_fichas` e devolve o laudo."""
    cfg = opcoes or OpcoesExecucaoTeste()
    if cfg.prazo_s <= 0:
        raise ErroLaudoSuite(5, "tempo-esgotado", "prazo esgotado antes de iniciar a suíte de testes")
    if paciencia_s is not None and (isinstance(paciencia_s, bool) or paciencia_s <= 0 or paciencia_s >= cfg.prazo_s):
        raise ErroLaudoSuite(
            2,
            "regua-incompativel",
            f"paciência ({paciencia_s}s) precisa ser positiva e ficar abaixo do tempo máximo ({cfg.prazo_s}s)",
        )
    if not chaves_fichas:
        raise ErroLaudoSuite(1, "regua-inexistente", "nenhuma ficha de teste informada à suíte")

    raiz = Path(arvore).resolve()
    alvo_chave = cfg.alvo or raiz.name
    inicio = time.monotonic()
    fim_prazo = inicio + cfg.prazo_s
    fim_paciencia = inicio + float(paciencia_s) if paciencia_s is not None else None
    chamar_jurado = jurado_fn or julgar_ficha
    vereditos: list[VereditoTeste] = []
    paciencia_esgotada = False

    for chave in chaves_fichas:
        agora = time.monotonic()
        resta_prazo = fim_prazo - agora
        if resta_prazo <= 0:
            raise ErroLaudoSuite(
                5,
                "tempo-esgotado",
                f"prazo esgotado antes de julgar a ficha '{chave}'",
                vereditos_parciais=vereditos,
            )
        if fim_paciencia is not None and agora >= fim_paciencia:
            paciencia_esgotada = True
            break

        resta_paciencia = (fim_paciencia - agora) if fim_paciencia is not None else None
        opcoes_ficha = replace(
            cfg,
            alvo=alvo_chave,
            prazo_s=resta_prazo,
            paciencia_restante_s=resta_paciencia,
        )
        try:
            veredito = chamar_jurado(chave, raiz, opcoes=opcoes_ficha)
        except ErroExecutorTestes as exc:
            raise ErroLaudoSuite(
                exc.saida,
                exc.codigo,
                exc.detalhe,
                vereditos_parciais=vereditos,
            ) from exc
        vereditos.append(veredito)

        if getattr(veredito, "paciencia_esgotada", False) or (
            fim_paciencia is not None and time.monotonic() >= fim_paciencia
        ):
            paciencia_esgotada = True
            break

    if paciencia_esgotada:
        mais_lentos = _top_casos_mais_lentos(vereditos)
        aponts = _apontamentos_paciencia(alvo_chave, float(paciencia_s or 0.0), mais_lentos)
        return LaudoSuite(
            alvo=alvo_chave,
            resultado="nao",
            constatacao="divergente",
            vereditos=tuple(vereditos),
            motor=MOTOR_CHAVE,
            versao_motor=versao_servico(),
            apontamentos=aponts,
            reutilizavel=False,
            motivo_sem_reuso="nao-por-paciencia",
            paciencia_esgotada=True,
            marca_catraca=None,
            casos_mais_lentos=mais_lentos,
        )

    resultado, constatacao = combinar_resultados(vereditos)
    marca_catraca = _herdar_marca_catraca(vereditos) if resultado == "nao-sei" else None
    reutilizavel, motivo_sem_reuso = _herdar_reuso(vereditos, paciencia_esgotada=False)
    return LaudoSuite(
        alvo=alvo_chave,
        resultado=resultado,
        constatacao=constatacao,
        vereditos=tuple(vereditos),
        motor=MOTOR_CHAVE,
        versao_motor=versao_servico(),
        apontamentos=(),
        reutilizavel=reutilizavel,
        motivo_sem_reuso=motivo_sem_reuso,
        paciencia_esgotada=False,
        marca_catraca=marca_catraca,
        casos_mais_lentos=(),
    )
