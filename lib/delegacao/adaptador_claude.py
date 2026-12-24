"""Adaptador `claude -p`, pago pela federação WIF ou pela assinatura (2026.4777.p7, r4, r7, r9).

Executa o binário travado de `@anthropic-ai/claude-code-linux-x64` (`lib/claude_cli.py`)
em ambiente limpo por lista branca (`lib/delegacao/ambiente.py`), com:
- `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1` e `--setting-sources project,local`;
- `--strict-mcp-config` apontando exclusivamente para a porta dedicada em loopback;
- `--tools ""` apenas quando `superficie.verbos` está vazio, e `--disallowedTools`
  bloqueando ferramentas embutidas quando há MCP (evitando ocultar tools MCP);
- `start_new_session=True` e encerramento por grupo (`SIGTERM` + folga 5 s + `SIGKILL`)
  antes de `RuntimeMaxSec`, gravando `parou-no-teto` em vez de saída 5.
"""
from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import claude_cli
import federacao
import raizes

from . import (
    DESFECHO_PAROU_NO_TETO,
    SAIDA_DEPENDENCIA,
    SAIDA_INDETERMINAVEL,
    SAIDA_OK,
    ErroDelegacao,
    ResultadoExecucaoDelegacao,
    normalizar_uso,
)
from .ambiente import (
    NOME_SERVIDOR_MCP_PADRAO,
    PastaIsolada,
    construir_env_limpo,
    mascarar_segredos,
)
from .montador import extrair_desfecho

FOLGA_ENCERRAMENTO_S = 5.0
TIMEOUT_ESPERA_KILL_S = 5.0

FERRAMENTAS_EMBUTIDAS_BLOQUEADAS: tuple[str, ...] = (
    "Bash",
    "Edit",
    "Write",
    "Read",
    "Glob",
    "Grep",
    "NotebookEdit",
    "WebFetch",
    "WebSearch",
    "Agent",
    "Task",
    "TodoWrite",
    "Skill",
    "Workflow",
)

_TROCA_RECUSADA: tuple[str, ...] = ("authentication_error", "Authentication failed")
_CREDITO_ESGOTADO: tuple[str, ...] = ("credit balance is too low", "API usage limits")
_COTA_DO_PLANO_ESGOTADA: tuple[str, ...] = ("hit your", "usage limit")
SEGREDO_DO_PLANO = "CLAUDE_CODE_OAUTH_TOKEN"


@dataclass(frozen=True, slots=True)
class ConfigAdaptadorClaude:
    """Dependências injetáveis para testes determinísticos do adaptador Claude."""

    binario_claude: str | None = None
    config_federacao: Mapping[str, Any] | None = None
    caminho_config_federacao: Path | None = None
    abrir_federacao: Callable[..., Any] | None = None
    popen: Callable[..., subprocess.Popen[str]] = subprocess.Popen
    nome_servidor_mcp: str = NOME_SERVIDOR_MCP_PADRAO
    folga_encerramento_s: float = FOLGA_ENCERRAMENTO_S


@dataclass(frozen=True, slots=True)
class PedidoClaude:
    """Insumos consolidados para uma invocação do adaptador `claude -p`."""

    projecao: Mapping[str, Any]
    sistema: str
    tarefa: str
    pasta: PastaIsolada
    mcp_config: Path


def carregar_config_federacao(caminho: Path | None = None) -> dict[str, Any]:
    """Lê `registro/federacao-anthropic.json` da árvore do harness ou da release."""
    candidatos: list[Path] = []
    if caminho is not None:
        candidatos.append(Path(caminho))
    env_h = (os.environ.get("PF_HARNESS_DIR") or "").strip()
    if env_h:
        candidatos.append(Path(env_h) / "registro" / "federacao-anthropic.json")
    candidatos.append(Path(__file__).resolve().parents[2] / "registro" / "federacao-anthropic.json")
    candidatos.append(raizes.release() / "harness" / "registro" / "federacao-anthropic.json")
    for arq in candidatos:
        try:
            doc = json.loads(arq.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            raise ErroDelegacao(
                SAIDA_DEPENDENCIA,
                "federacao-config-ilegivel",
                f"falha ao ler {arq}: {mascarar_segredos(str(exc))}",
            ) from exc
        if isinstance(doc, dict):
            return doc
    raise ErroDelegacao(
        SAIDA_DEPENDENCIA,
        "federacao-config-ausente",
        "arquivo registro/federacao-anthropic.json ausente",
    )


def montar_argv_claude(
    binario: str,
    *,
    modelo_execucao: str,
    turnos: int,
    sistema: str,
    mcp_config: Path,
    verbos: tuple[str, ...],
    nome_servidor_mcp: str = NOME_SERVIDOR_MCP_PADRAO,
) -> list[str]:
    """Monta `argv` determinístico para `claude -p` conforme presença ou ausência de MCP."""
    argv = [
        binario,
        "-p",
        "--model",
        modelo_execucao,
        "--max-turns",
        str(turnos),
        "--system-prompt",
        sistema,
        "--strict-mcp-config",
        "--mcp-config",
        str(mcp_config),
        "--setting-sources",
        "project,local",
        "--no-session-persistence",
        "--output-format",
        "json",
        "--disallowedTools",
        ",".join(FERRAMENTAS_EMBUTIDAS_BLOQUEADAS),
    ]
    if not verbos:
        argv.extend(["--tools", ""])
    else:
        argv.extend(["--allowedTools", f"mcp__{nome_servidor_mcp}__*"])
    return argv


def _encerrar_grupo_processo(proc: subprocess.Popen[str]) -> tuple[str, str]:
    """Envia SIGTERM ao grupo de processos com folga e SIGKILL se permanecer vivo."""
    with contextlib.suppress(ProcessLookupError, OSError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        out, err = proc.communicate(timeout=TIMEOUT_ESPERA_KILL_S)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError, OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        try:
            out, err = proc.communicate(timeout=TIMEOUT_ESPERA_KILL_S)
        except subprocess.TimeoutExpired:
            return "", ""
        return out or "", err or ""
    return out or "", err or ""


def _decodificar_json_claude(stdout: str) -> dict[str, Any]:
    texto = (stdout or "").strip()
    if not texto:
        return {}
    try:
        lido = json.loads(texto)
        if isinstance(lido, dict):
            return lido
    except ValueError:
        pass
    for linha in reversed(texto.splitlines()):
        try:
            ev = json.loads(linha)
        except ValueError:
            continue
        if isinstance(ev, dict) and (ev.get("type") == "result" or "result" in ev):
            return ev
    return {}


def _extrair_uso_claude(obj: Mapping[str, Any]) -> dict[str, Any]:
    u = obj.get("usage") if isinstance(obj.get("usage"), Mapping) else {}
    if not u:
        return normalizar_uso({"turnos": obj.get("num_turns"), "custo_usd": obj.get("total_cost_usd")})
    nova = int(u.get("input_tokens") or 0)
    criacao = int(u.get("cache_creation_input_tokens") or 0)
    leitura = int(u.get("cache_read_input_tokens") or 0)
    saida = int(u.get("output_tokens") or 0)
    return {
        "entrada": nova + criacao + leitura,
        "saida": saida,
        "entrada_nova": nova,
        "cache_criacao": criacao,
        "cache_leitura": leitura,
        "turnos": obj.get("num_turns"),
        "custo_usd": obj.get("total_cost_usd"),
        "variacao_uso": None,
    }


def _classificar_falha_claude(
    returncode: int,
    stderr: str,
    obj: Mapping[str, Any],
    *,
    usa_federacao: bool,
) -> ErroDelegacao:
    res_txt = str(obj.get("result") or "")
    combinado = f"{stderr}\n{res_txt}"
    primeira = ""
    for fonte in (stderr, res_txt):
        for linha in fonte.splitlines():
            if linha.strip():
                primeira = mascarar_segredos(linha.strip())[:500]
                break
        if primeira:
            break
    primeira = primeira or f"returncode={returncode}"
    if usa_federacao:
        if any(m in combinado for m in _TROCA_RECUSADA):
            return ErroDelegacao(SAIDA_DEPENDENCIA, "troca", f"federação recusada: {primeira}")
        if any(m.lower() in combinado.lower() for m in _CREDITO_ESGOTADO):
            return ErroDelegacao(SAIDA_DEPENDENCIA, "credito", f"crédito esgotado: {primeira}")
    elif any(m.lower() in combinado.lower() for m in _TROCA_RECUSADA):
        return ErroDelegacao(SAIDA_DEPENDENCIA, "credencial-do-plano", f"assinatura recusada: {primeira}")
    elif any(m in combinado.lower() for m in _COTA_DO_PLANO_ESGOTADA):
        return ErroDelegacao(SAIDA_DEPENDENCIA, "cota", f"cota da assinatura esgotada: {primeira}")
    return ErroDelegacao(
        SAIDA_INDETERMINAVEL,
        "claude-falhou",
        f"claude -p não concluiu (saiu {returncode}): {primeira}",
    )


def _ler_credencial_do_plano() -> str:
    """Lê do cofre do harness o token que `claude setup-token` gera para a assinatura."""
    try:
        valor = (raizes.instancia() / "segredos" / "harness" / SEGREDO_DO_PLANO).read_text(encoding="utf-8").strip()
    except OSError:
        valor = ""
    if not valor:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "credencial-do-plano",
            "a assinatura Claude não tem credencial no cofre; gere com `claude setup-token` e grave "
            f"com `seg segredo gravar harness/{SEGREDO_DO_PLANO}`, ou despache com conta=api",
        )
    return valor


def _abrir_credencial_federada(
    conta_id: str,
    pasta_home: Path,
    cfg: ConfigAdaptadorClaude,
) -> tuple[Any, Any]:
    cfg_fed = (
        dict(cfg.config_federacao)
        if cfg.config_federacao is not None
        else carregar_config_federacao(cfg.caminho_config_federacao)
    )
    abrir_fn = cfg.abrir_federacao or federacao.abre
    try:
        cred_ctx = abrir_fn(conta_id, pasta_home, cfg_fed)
        cred_obj = cred_ctx.__enter__()
    except federacao.FalhaFederacao as exc:
        raise ErroDelegacao(SAIDA_DEPENDENCIA, exc.motivo, mascarar_segredos(str(exc))) from exc
    except Exception as exc:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "emissor",
            mascarar_segredos(f"falha ao abrir federação WIF: {exc}"),
        ) from exc
    return cred_ctx, cred_obj


def _verificar_falha_renovacao(
    cred_obj: Any,
    causa: BaseException | None = None,
    *,
    uso: Mapping[str, Any] | None = None,
) -> None:
    falha = getattr(cred_obj, "falha", None) if cred_obj is not None else None
    if falha is None:
        return
    erro = ErroDelegacao(
        SAIDA_DEPENDENCIA,
        getattr(falha, "motivo", "emissor"),
        mascarar_segredos(str(falha)),
        uso=uso,
    )
    if causa is not None:
        raise erro from causa
    raise erro


def _interpretar_saida_claude(
    returncode: int,
    stdout: str,
    stderr: str,
    *,
    turnos: int,
    usa_federacao: bool,
    credencial_rotulo: str,
) -> ResultadoExecucaoDelegacao:
    obj = _decodificar_json_claude(stdout)
    uso = _extrair_uso_claude(obj)
    if str(obj.get("subtype") or "") == "error_max_turns":
        conteudo_teto = str(obj.get("result") or "").strip()
        return ResultadoExecucaoDelegacao(
            desfecho=DESFECHO_PAROU_NO_TETO,
            conteudo=conteudo_teto or f"Execução interrompida no teto de {turnos} turno(s).",
            exit_code=SAIDA_OK,
            uso=uso,
            credencial=credencial_rotulo,
            motivo_parada=f"max_turns={turnos}",
        )
    if returncode != 0 or obj.get("is_error") or not isinstance(obj.get("result"), str):
        erro = _classificar_falha_claude(returncode, stderr, obj, usa_federacao=usa_federacao)
        erro.uso = uso
        raise erro
    conteudo = str(obj["result"])
    return ResultadoExecucaoDelegacao(
        desfecho=extrair_desfecho(conteudo),
        conteudo=conteudo,
        exit_code=SAIDA_OK,
        uso=uso,
        credencial=credencial_rotulo,
    )


def executar_claude(
    pedido: PedidoClaude,
    *,
    config: ConfigAdaptadorClaude | None = None,
) -> ResultadoExecucaoDelegacao:
    """Executa uma delegação em `claude -p` em ambiente limpo, com a credencial da conta pagadora."""
    cfg = config or ConfigAdaptadorClaude()
    try:
        binario = cfg.binario_claude or claude_cli.resolver()
    except claude_cli.ClaudeAusente as exc:
        raise ErroDelegacao(SAIDA_DEPENDENCIA, "claude-ausente", mascarar_segredos(str(exc))) from exc

    projecao = pedido.projecao
    modelo_info = projecao.get("modelo") if isinstance(projecao.get("modelo"), Mapping) else {}
    teto = projecao.get("teto") if isinstance(projecao.get("teto"), Mapping) else {}
    superficie = projecao.get("superficie") if isinstance(projecao.get("superficie"), Mapping) else {}
    conta_info = projecao.get("conta_pagadora") if isinstance(projecao.get("conta_pagadora"), Mapping) else {}

    turnos = int(teto.get("turnos") or 1)
    tempo_maximo = float(teto.get("tempo_maximo") or 120)
    verbos = tuple(str(v) for v in (superficie.get("verbos") or ()))
    regime = str(conta_info.get("regime") or "")
    conta_id = str(conta_info.get("id") or "")
    usa_fed = regime == "federacao"
    credencial_do_plano = "" if usa_fed else _ler_credencial_do_plano()

    cred_ctx: Any = None
    cred_obj: Any = None
    env_extras: dict[str, str] = {
        "CLAUDE_CONFIG_DIR": str(pedido.pasta.home),
        "ANTHROPIC_CONFIG_DIR": str(pedido.pasta.home),
    }
    if usa_fed:
        cred_ctx, cred_obj = _abrir_credencial_federada(conta_id, pedido.pasta.home, cfg)
        env_extras.update(cred_obj.env)

    argv = montar_argv_claude(
        binario,
        modelo_execucao=str(modelo_info.get("modelo_execucao") or "sonnet"),
        turnos=turnos,
        sistema=pedido.sistema,
        mcp_config=pedido.mcp_config,
        verbos=verbos,
        nome_servidor_mcp=cfg.nome_servidor_mcp,
    )
    env_limpo = construir_env_limpo(pedido.pasta, extras=env_extras, credencial_do_plano=credencial_do_plano)
    prazo_exec_s = max(1.0, tempo_maximo - float(cfg.folga_encerramento_s))
    credencial_rotulo = (
        f"federacao:{getattr(cred_obj, 'conta_servico', conta_id)}"
        if usa_fed
        else f"{regime or 'plano'}:{conta_id}"
    )

    try:
        try:
            proc = cfg.popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=str(pedido.pasta.cwd),
                env=env_limpo,
                start_new_session=True,
            )
        except OSError as exc:
            raise ErroDelegacao(
                SAIDA_DEPENDENCIA,
                "claude-nao-executou",
                mascarar_segredos(f"falha ao iniciar claude -p: {exc}"),
            ) from exc

        if cred_obj is not None and hasattr(cred_obj, "registra_processo"):
            cred_obj.registra_processo(proc)

        try:
            stdout, stderr = proc.communicate(input=pedido.tarefa, timeout=prazo_exec_s)
        except subprocess.TimeoutExpired as exc:
            stdout, _ = _encerrar_grupo_processo(proc)
            _verificar_falha_renovacao(cred_obj, causa=exc)
            obj_parcial = _decodificar_json_claude(stdout)
            conteudo_parcial = str(obj_parcial.get("result") or "").strip()
            return ResultadoExecucaoDelegacao(
                desfecho=DESFECHO_PAROU_NO_TETO,
                conteudo=conteudo_parcial or f"Execução interrompida no teto de tempo ({int(tempo_maximo)}s).",
                exit_code=SAIDA_OK,
                uso=_extrair_uso_claude(obj_parcial),
                credencial=credencial_rotulo,
                motivo_parada=f"tempo_maximo={int(tempo_maximo)}s",
            )

        _verificar_falha_renovacao(cred_obj, uso=_extrair_uso_claude(_decodificar_json_claude(stdout or "")))
        return _interpretar_saida_claude(
            proc.returncode,
            stdout or "",
            stderr or "",
            turnos=turnos,
            usa_federacao=usa_fed,
            credencial_rotulo=credencial_rotulo,
        )
    finally:
        if cred_ctx is not None:
            with contextlib.suppress(Exception):
                cred_ctx.__exit__(None, None, None)
