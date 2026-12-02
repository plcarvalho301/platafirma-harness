"""executor — serviço sem estado de execução de testes por ficha (cards #4454 e #4502).

Julga exatamente uma ficha de teste (`teste:<componente>` ou `teste:<componente>--<alvo>`)
sobre uma árvore da construção, reutilizando o executor isolado, a repetição de erráticos
e a quarentena válida de `lib/suite/esteira.py` e `lib/suite/coletor.py`.

Nunca lê vereditos memoizados nem mantém cache entre chamadas; grava cada veredito que fecha
no contexto efêmero pelo mesmo gravador usado pelo lint.
"""
from __future__ import annotations

import functools
import os
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from analise import Falha as FalhaUnidade

from suite.admissao import OlariaIndisponivelErro
from suite.coletor import (
    CasoSelecionado,
    LinhaBalde,
    ResultadoBrutoCaso,
    estado_quarentena_caso,
)
from suite.esteira import (
    ExecutorIsoladoUnidade,
    _executar_com_repeticao_erratico,
    conferir_entidades_exigidas,
    isolamento_disponivel_no_host,
)
from suite.padroes import PRAZO_QUARENTENA_DIAS
from suite.selecao import descobrir_arquivos_teste
from suite.vinculo import CasoTeste, ler_vinculo

SERVICO_CHAVE = "servico:harness:executor-de-testes"
METODO_DETERMINISTICO = "deterministico"
_MAX_SAIDA_CURA = 300
_EXTENSOES_SCRIPT_CASO_UNICO = frozenset({".mjs", ".js", ".sh"})


class ErroExecutorTestes(Exception):
    """Falha controlada do executor de testes traduzível para as saídas 1, 3 ou 5."""

    def __init__(self, saida: int, codigo: str, detalhe: str) -> None:
        super().__init__(detalhe)
        self.saida = int(saida)
        self.codigo = str(codigo)
        self.detalhe = str(detalhe)


@dataclass(frozen=True, slots=True)
class ApontamentoTeste:
    """Apontamento emitido para cada caso que não concluiu na parada declarada."""

    item: str
    alvo: str
    lugar: str
    exigencia: str
    severidade: str
    cura: str
    duracao_s: float | None = None

    def como_dict(self) -> dict[str, Any]:
        dados: dict[str, Any] = {
            "item": self.item,
            "alvo": self.alvo,
            "lugar": self.lugar,
            "exigencia": self.exigencia,
            "severidade": self.severidade,
            "cura": self.cura,
        }
        if self.duracao_s is not None:
            dados["duracao_s"] = self.duracao_s
        return dados


@dataclass(frozen=True, slots=True)
class VereditoTeste:
    """Veredito unitário devolvido pelo executor de testes para uma ficha."""

    alvo: str
    quesito: str
    resultado: str
    constatacao: str
    modo: str
    apontamentos: tuple[ApontamentoTeste, ...]
    motor: str
    versao_servico: str
    casos_total: int = 0
    casos_quarentena: int = 0
    chave: str = ""
    metodo: str = METODO_DETERMINISTICO
    reutilizavel: bool = True
    motivo_sem_reuso: str = ""
    contexto: str = ""
    paciencia_esgotada: bool = False
    duracoes_casos: tuple[tuple[str, float], ...] = ()
    marca_catraca: Any | None = None


@dataclass(frozen=True, slots=True)
class OpcoesExecucaoTeste:
    """Parâmetros de execução injetáveis do executor de testes e da suíte."""

    alvo: str = ""
    executor_isolado: Callable[[Path, list[str]], Mapping[str, Any]] | None = None
    abertas_quarentena: Sequence[LinhaBalde] = ()
    prazo_s: float = 300.0
    prazo_caso_s: float | None = None
    paciencia_restante_s: float | None = None
    prazo_quarentena_dias: int = PRAZO_QUARENTENA_DIAS
    ficha_confirmada: bool = False
    versao_alvo: str = ""
    versao_ficha: str = "1"
    gravador_contexto: Any | None = None
    sujeito: str | None = None
    sessao: str | None = None
    ambiente: str = "casa/harness"
    sonda_entidade: Callable[[str], bool] | None = None
    stderr: Any | None = None
    repositorio: str = ""


@functools.lru_cache(maxsize=1)
def versao_servico() -> str:
    """SHA da release do harness em que o executor roda."""
    sha = os.environ.get("PLATAFIRMA_HARNESS_SHA", "").strip()
    if sha:
        return sha
    release_dir = Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))
    for arq in (release_dir / "harness" / ".release-sha", release_dir / "VERSION"):
        try:
            texto = arq.read_text(encoding="utf-8").strip()
            if texto:
                return texto.splitlines()[0].strip()[:12]
        except OSError:
            continue
    res = subprocess.run(
        ["git", "show", "-s", "--format=%h", "HEAD"],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    return res.stdout.strip() if res.returncode == 0 and res.stdout.strip() else "desenvolvimento"


def _coletar_casos_vinculo(raiz: Path, arq: Path, vinculo: Any) -> list[CasoSelecionado]:
    rel = arq.relative_to(raiz).as_posix() if arq.is_relative_to(raiz) else arq.name
    casos_vinculo = vinculo.casos
    if not casos_vinculo and arq.suffix.lower() in _EXTENSOES_SCRIPT_CASO_UNICO:
        casos_vinculo = (
            CasoTeste(
                nome="<arquivo>",
                linha=1,
                exige=vinculo.exige,
                incidentes=vinculo.incidentes,
            ),
        )
    return [
        CasoSelecionado(
            id_caso=f"{rel}::{caso.nome}",
            arquivo=rel,
            nome_caso=caso.nome,
            componente=vinculo.componente or "",
            classe=vinculo.papel or "teste-de-comportamento",
            exige=caso.exige,
            incidentes=caso.incidentes,
            no_alcance=True,
            stack="harness",
        )
        for caso in casos_vinculo
    ]


def _selecionar_casos_da_ficha(raiz: Path, chave_ficha: str) -> tuple[bool, list[CasoSelecionado]]:
    """Seleciona os casos dos arquivos da árvore vinculados a `chave_ficha`."""
    achou_arquivo = False
    selecionados: list[CasoSelecionado] = []
    vinculos = [(arq, ler_vinculo(arq)) for arq in descobrir_arquivos_teste(raiz)]

    for arq, vinculo in vinculos:
        if vinculo.chave_ficha != chave_ficha:
            continue
        achou_arquivo = True
        selecionados.extend(_coletar_casos_vinculo(raiz, arq, vinculo))

    if not achou_arquivo and chave_ficha.startswith("teste:"):
        slug = chave_ficha.removeprefix("teste:").strip().replace("-", "_")
        alvos_stem = {f"test_{slug}", f"{slug}_test"}
        for arq, vinculo in vinculos:
            if vinculo.componente is None or arq.stem not in alvos_stem:
                continue
            achou_arquivo = True
            selecionados.extend(_coletar_casos_vinculo(raiz, arq, vinculo))

    return achou_arquivo, selecionados


def _repositorio_das_opcoes(opcoes: OpcoesExecucaoTeste) -> str | None:
    repo = opcoes.repositorio.strip()
    if repo:
        return repo.removeprefix("repositorio:").strip() or None
    if opcoes.alvo.startswith("repositorio:"):
        return opcoes.alvo.removeprefix("repositorio:").strip() or None
    return None


def _resolver_executor_isolado(
    opcoes: OpcoesExecucaoTeste,
    casos: Sequence[CasoSelecionado],
) -> Callable[[Path, list[str]], Mapping[str, Any]]:
    if opcoes.executor_isolado is not None:
        return opcoes.executor_isolado
    if not isolamento_disponivel_no_host():
        raise ErroExecutorTestes(
            3,
            "ambiente-nao-construiu",
            "isolamento ausente no host (systemd-run e bwrap são exigidos para executar testes)",
        )
    return ExecutorIsoladoUnidade(
        prazo_s=opcoes.prazo_s,
        prazo_caso_s=opcoes.prazo_caso_s,
        casos_com_exige={c.id_caso for c in casos if c.exige},
        repositorio=_repositorio_das_opcoes(opcoes),
    )


def _montar_chave_veredito(
    alvo_chave: str,
    chave_ficha: str,
    sha_servico: str,
    opcoes: OpcoesExecucaoTeste,
) -> str:
    from verificador.contexto import montar_chave_julgamento

    regua_ref = f"{chave_ficha}@{opcoes.versao_ficha}" if opcoes.versao_ficha else chave_ficha
    return montar_chave_julgamento(
        (alvo_chave, opcoes.versao_alvo),
        (SERVICO_CHAVE, sha_servico),
        (regua_ref,),
        opcoes.ambiente,
    )


def _gravar_veredito_contexto(veredito: VereditoTeste, opcoes: OpcoesExecucaoTeste) -> VereditoTeste:
    from verificador.contexto import (
        CONTEXTO_GRAVADO,
        CONTEXTO_NAO_GRAVADO,
        EXPIRACAO_CONTEXTO_S,
        GravadorValkey,
        chave_contexto_veredito,
        montar_registro_veredito,
        sessao_atual,
        sujeito_atual,
    )
    from verificador.tipos import Apontamento as ApontamentoVerificador

    if opcoes.gravador_contexto is None and opcoes.executor_isolado is not None:
        return veredito
    gravador = opcoes.gravador_contexto if opcoes.gravador_contexto is not None else GravadorValkey()
    sujeito = opcoes.sujeito if opcoes.sujeito is not None else sujeito_atual()
    sessao = opcoes.sessao if opcoes.sessao is not None else sessao_atual()
    stderr = opcoes.stderr if opcoes.stderr is not None else sys.stderr
    chave_ctx = chave_contexto_veredito(veredito.chave)
    aponts_contrato = tuple(
        ApontamentoVerificador(
            item=a.item,
            alvo=a.alvo,
            lugar=a.lugar,
            exigencia=a.exigencia,
            severidade=a.severidade,
            cura=a.cura,
        )
        for a in veredito.apontamentos
    )
    registro = montar_registro_veredito(
        chave=veredito.chave,
        alvo=veredito.alvo,
        resultado=veredito.resultado,
        constatacao=veredito.constatacao,
        modo=veredito.modo,
        apontamentos=aponts_contrato,
        nao_julgados=(),
        marca_catraca=veredito.marca_catraca,
        sessao=sessao,
        sujeito=sujeito,
        metodo=veredito.metodo,
    )
    try:
        gravador.gravar(
            chave_ctx,
            registro,
            sujeito=sujeito,
            expiracao_s=EXPIRACAO_CONTEXTO_S,
        )
        estado_ctx = CONTEXTO_GRAVADO
    except Exception as exc:  # noqa: BLE001 — contexto indisponível não muda veredito nem saída
        stderr.write(f"executor-de-testes: contexto nao-gravado para {veredito.alvo}: {exc}\n")
        stderr.flush()
        estado_ctx = CONTEXTO_NAO_GRAVADO

    return VereditoTeste(
        alvo=veredito.alvo,
        quesito=veredito.quesito,
        resultado=veredito.resultado,
        constatacao=veredito.constatacao,
        modo=veredito.modo,
        apontamentos=veredito.apontamentos,
        motor=veredito.motor,
        versao_servico=veredito.versao_servico,
        casos_total=veredito.casos_total,
        casos_quarentena=veredito.casos_quarentena,
        chave=veredito.chave,
        metodo=veredito.metodo,
        reutilizavel=veredito.reutilizavel,
        motivo_sem_reuso=veredito.motivo_sem_reuso,
        contexto=estado_ctx,
        paciencia_esgotada=veredito.paciencia_esgotada,
        duracoes_casos=veredito.duracoes_casos,
        marca_catraca=veredito.marca_catraca,
    )


def _apontamento_para_caso(
    alvo_chave: str,
    chave_ficha: str,
    caso: CasoSelecionado,
    res: ResultadoBrutoCaso,
) -> ApontamentoTeste:
    saida_res = str(res.saida or "").strip()
    if res.medido_erratico:
        exigencia = f"caso {caso.id_caso} da ficha {chave_ficha}: errático medido"
        cura = saida_res[:_MAX_SAIDA_CURA] if saida_res else "estabilizar caso errático ou abrir quarentena"
    elif res.parada == "estourou-prazo":
        exigencia = (
            f"caso {caso.id_caso} da ficha {chave_ficha} estourou o prazo "
            f"em {res.duracao_s:.3f}s"
        )
        cura = saida_res[:_MAX_SAIDA_CURA] if saida_res else f"reduzir o tempo do caso ({res.duracao_s:.3f}s)"
    elif res.parada == "pulou":
        exigencia = f"caso {caso.id_caso} da ficha {chave_ficha} pulou sem declaração"
        cura = saida_res[:_MAX_SAIDA_CURA] if saida_res else "remover skip sem declaração no card"
    else:
        exigencia = f"caso {caso.id_caso} da ficha {chave_ficha} falhou"
        cura = saida_res[:_MAX_SAIDA_CURA] if saida_res else "corrigir o caso que falhou na ficha"

    return ApontamentoTeste(
        item=caso.nome_caso,
        alvo=alvo_chave,
        lugar=caso.arquivo,
        exigencia=exigencia,
        severidade="bloqueante",
        cura=cura,
        duracao_s=res.duracao_s,
    )


@dataclass(frozen=True, slots=True)
class _ContextoFecho:
    alvo_chave: str
    chave_ficha: str
    opcoes: OpcoesExecucaoTeste
    paciencia_esgotada: bool = False


def _fechar_veredito(
    ctx: _ContextoFecho,
    casos: Sequence[CasoSelecionado],
    resultados: Mapping[str, ResultadoBrutoCaso],
) -> VereditoTeste:
    apontamentos: list[ApontamentoTeste] = []
    duracoes: list[tuple[str, float]] = []
    casos_ativos = 0
    casos_quarentena = 0

    for caso in casos:
        estado_q = estado_quarentena_caso(
            caso.id_caso,
            ctx.opcoes.abertas_quarentena,
            prazo_dias=ctx.opcoes.prazo_quarentena_dias,
        )
        if estado_q == "ativa":
            casos_quarentena += 1
            continue

        casos_ativos += 1
        res = resultados.get(caso.id_caso)
        if res is None or res.parada == "nao-coletado":
            detalhe = (
                str(res.saida).strip()
                if res is not None and res.saida
                else f"pytest não coletou o caso pedido '{caso.id_caso}'"
            )
            raise ErroExecutorTestes(5, "coleta-falhou", detalhe)

        duracoes.append((caso.id_caso, float(res.duracao_s)))
        if res.parada == "concluiu" and not res.medido_erratico:
            continue

        apontamentos.append(_apontamento_para_caso(ctx.alvo_chave, ctx.chave_ficha, caso, res))

    sha_servico = versao_servico()
    chave = _montar_chave_veredito(ctx.alvo_chave, ctx.chave_ficha, sha_servico, ctx.opcoes)
    reutilizavel = not ctx.paciencia_esgotada
    motivo_sem_reuso = "nao-por-paciencia" if ctx.paciencia_esgotada else ""
    if casos_ativos == 0:
        resultado, constatacao, aponts_finais = "nao-sei", "inconclusivo", ()
    elif apontamentos:
        resultado, constatacao, aponts_finais = "nao", "divergente", tuple(apontamentos)
    else:
        resultado, constatacao, aponts_finais = "sim", "conforme", ()

    veredito = VereditoTeste(
        alvo=ctx.alvo_chave,
        quesito=ctx.chave_ficha,
        resultado=resultado,
        constatacao=constatacao,
        modo="enquadrou",
        apontamentos=aponts_finais,
        motor=SERVICO_CHAVE,
        versao_servico=sha_servico,
        casos_total=len(casos),
        casos_quarentena=casos_quarentena,
        chave=chave,
        metodo=METODO_DETERMINISTICO,
        reutilizavel=reutilizavel,
        motivo_sem_reuso=motivo_sem_reuso,
        paciencia_esgotada=ctx.paciencia_esgotada,
        duracoes_casos=tuple(duracoes),
    )
    return _gravar_veredito_contexto(veredito, ctx.opcoes)


def _conferir_exige_antes_de_rodar(casos: Sequence[CasoSelecionado], cfg: OpcoesExecucaoTeste) -> None:
    if not any(c.exige for c in casos):
        return
    if cfg.sonda_entidade is None and cfg.executor_isolado is not None:
        return
    faltantes = conferir_entidades_exigidas(casos, sonda_entidade=cfg.sonda_entidade)
    if faltantes:
        raise ErroExecutorTestes(
            5,
            "exige-faltou",
            f"entidades exigidas indisponíveis antes do primeiro caso: {', '.join(faltantes)}",
        )


def _executar_casos_ficha(
    raiz: Path,
    casos: Sequence[CasoSelecionado],
    cfg: OpcoesExecucaoTeste,
    inicio: float,
) -> Mapping[str, ResultadoBrutoCaso]:
    exec_fn = _resolver_executor_isolado(cfg, casos)
    try:
        return _executar_com_repeticao_erratico(
            raiz,
            casos,
            exec_fn,
            cfg.abertas_quarentena,
            prazo_quarentena_dias=cfg.prazo_quarentena_dias,
        )
    except TimeoutError as exc:
        raise ErroExecutorTestes(5, "tempo-esgotado", str(exc) or "prazo esgotado na execução de testes") from exc
    except OlariaIndisponivelErro as exc:
        raise ErroExecutorTestes(3, "catalogo-fora", str(exc)) from exc
    except FalhaUnidade as exc:
        raise ErroExecutorTestes(3, "ambiente-nao-construiu", str(exc)) from exc
    except ErroExecutorTestes:
        raise
    except Exception as exc:  # noqa: BLE001 — fora das 4 causas fechadas vira não com a saída no apontamento
        return {
            c.id_caso: ResultadoBrutoCaso(
                id_caso=c.id_caso,
                aprovado=False,
                parada="falhou",
                duracao_s=round(time.monotonic() - inicio, 6),
                saida=f"{type(exc).__name__}: {exc}",
            )
            for c in casos
        }


def julgar_ficha(
    chave_ficha: str,
    arvore: str | Path,
    *,
    opcoes: OpcoesExecucaoTeste | None = None,
) -> VereditoTeste:
    """Julga uma ficha de teste sobre `arvore` e emite o veredito sem estado."""
    cfg = opcoes or OpcoesExecucaoTeste()
    if cfg.prazo_s <= 0:
        raise ErroExecutorTestes(5, "tempo-esgotado", "prazo esgotado antes de iniciar o executor de testes")
    if not isinstance(chave_ficha, str) or not chave_ficha.strip():
        raise ErroExecutorTestes(1, "regua-inexistente", "chave de ficha de teste vazia ou inválida")

    raiz = Path(arvore).resolve()
    chave = chave_ficha.strip()
    alvo_chave = cfg.alvo or raiz.name
    inicio = time.monotonic()
    fim = inicio + cfg.prazo_s

    try:
        achou_arquivo, casos = _selecionar_casos_da_ficha(raiz, chave)
    except OlariaIndisponivelErro as exc:
        raise ErroExecutorTestes(3, "catalogo-fora", str(exc)) from exc

    if not achou_arquivo and not cfg.ficha_confirmada:
        raise ErroExecutorTestes(
            1,
            "regua-inexistente",
            f"nenhum arquivo na árvore '{raiz.name}' declara cabeçalho para '{chave}'",
        )
    if not casos:
        return _fechar_veredito(_ContextoFecho(alvo_chave, chave, cfg), (), {})

    _conferir_exige_antes_de_rodar(casos, cfg)
    resultados = _executar_casos_ficha(raiz, casos, cfg, inicio)

    agora = time.monotonic()
    if agora >= fim:
        raise ErroExecutorTestes(5, "tempo-esgotado", f"prazo esgotado ao julgar a ficha '{chave}'")

    paciencia_esgotada = (
        cfg.paciencia_restante_s is not None and (agora - inicio) >= cfg.paciencia_restante_s
    )
    return _fechar_veredito(
        _ContextoFecho(alvo_chave, chave, cfg, paciencia_esgotada=paciencia_esgotada),
        casos,
        resultados,
    )
