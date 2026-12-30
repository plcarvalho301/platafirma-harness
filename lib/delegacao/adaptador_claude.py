"""Adaptador `claude -p`, pago pela federação WIF ou pela assinatura (2026.4777.p7, r4, r7, r9).

Executa o binário travado de `@anthropic-ai/claude-code-linux-x64` (`lib/claude_cli.py`)
na conta `claudinho`, pelo lançador, e em ambiente limpo por lista branca
(`lib/delegacao/ambiente.py`), com:
- `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1` e `--setting-sources project,local`;
- `--strict-mcp-config` apontando exclusivamente para a porta dedicada em loopback;
- `--tools ""`, que tira todas as ferramentas embutidas, inclusive as que nascerem em versão nova,
  e não mexe nas da porta; o que não está em `--allowedTools` é negado sem perguntar;
- a entrega é o texto de todas as mensagens do agente, e não só da última;
- instrução, configuração e credencial entregues como arquivo ou ambiente do pedido ao lançador,
  nunca em argumento;
- corte por tempo feito pelo lançador antes de `RuntimeMaxSec`, gravando `parou-no-teto` em vez
  de saída 5.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import claude_cli
import federacao
import raizes
from isolacao.exec_conta import erro_de_conta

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
    PASTA_DO_AGENTE,
    ArquivoDoAgente,
    CanalDoAgente,
    PedidoAoLancador,
    abrir_na_conta_do_agente,
    construir_env_limpo,
    mascarar_segredos,
    montar_mcp_config,
)
from .lancador import AVISO_NAO_ABRIU, AVISO_PRAZO
from .montador import extrair_desfecho

FOLGA_ENCERRAMENTO_S = 5.0

ARQ_MCP = "home/mcp_config.json"
ARQ_INSTRUCAO = "home/instrucao.md"
ARQ_TOKEN_FEDERADO = "home/anthropic-identity-token.jwt"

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
    url_porta: str
    token_bearer: str
    verbos: tuple[str, ...]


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
        "--system-prompt-file",
        str(PASTA_DO_AGENTE.raiz / ARQ_INSTRUCAO),
        "--strict-mcp-config",
        "--mcp-config",
        str(PASTA_DO_AGENTE.raiz / ARQ_MCP),
        "--setting-sources",
        "project,local",
        "--no-session-persistence",
        "--output-format",
        "stream-json",
        "--verbose",
        "--permission-mode",
        "dontAsk",
        "--tools",
        "",
    ]
    if verbos:
        argv.extend(["--allowedTools", f"mcp__{nome_servidor_mcp}__*"])
    return argv


def _ler_eventos_claude(stdout: str) -> tuple[str, dict[str, Any]]:
    """Entrega (o texto de todas as mensagens do agente, na ordem) e o evento final, se houve.

    No corte por tempo a última linha pode vir pela metade e o evento final pode faltar.
    """
    textos: list[str] = []
    final: dict[str, Any] = {}
    # Só a quebra de linha separa evento: `splitlines` partiria o JSON em U+2028 dentro de um texto.
    for linha in stdout.split("\n"):
        try:
            evento = json.loads(linha)
        except ValueError:
            continue
        if not isinstance(evento, dict):
            continue
        if evento.get("type") == "result":
            final = evento
        elif evento.get("type") == "assistant" and not evento.get("parent_tool_use_id"):
            blocos = evento["message"]["content"]
            textos += [b["text"].strip() for b in blocos if b["type"] == "text" and b["text"].strip()]
    return "\n\n".join(textos), final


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
    cfg: ConfigAdaptadorClaude,
) -> tuple[Any, Any]:
    cfg_fed = (
        dict(cfg.config_federacao)
        if cfg.config_federacao is not None
        else carregar_config_federacao(cfg.caminho_config_federacao)
    )
    abrir_fn = cfg.abrir_federacao or federacao.abre
    try:
        cred_ctx = abrir_fn(conta_id, cfg_fed)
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
    *,
    uso: Mapping[str, Any] | None = None,
) -> None:
    falha = getattr(cred_obj, "falha", None) if cred_obj is not None else None
    if falha is None:
        return
    raise ErroDelegacao(
        SAIDA_DEPENDENCIA,
        getattr(falha, "motivo", "emissor"),
        mascarar_segredos(str(falha)),
        uso=uso,
    )


def _interpretar_saida_claude(
    returncode: int,
    entrega: str,
    obj: Mapping[str, Any],
    stderr: str,
    *,
    turnos: int,
    usa_federacao: bool,
    credencial_rotulo: str,
) -> ResultadoExecucaoDelegacao:
    uso = _extrair_uso_claude(obj)
    if str(obj.get("subtype") or "") == "error_max_turns":
        return ResultadoExecucaoDelegacao(
            desfecho=DESFECHO_PAROU_NO_TETO,
            conteudo=entrega or f"Execução interrompida no teto de {turnos} turno(s).",
            exit_code=SAIDA_OK,
            uso=uso,
            credencial=credencial_rotulo,
            motivo_parada=f"max_turns={turnos}",
        )
    if returncode != 0 or obj.get("is_error") or not isinstance(obj.get("result"), str):
        erro = _classificar_falha_claude(returncode, stderr, obj, usa_federacao=usa_federacao)
        erro.uso = uso
        raise erro
    conteudo = entrega or obj["result"]
    return ResultadoExecucaoDelegacao(
        desfecho=extrair_desfecho(conteudo),
        conteudo=conteudo,
        exit_code=SAIDA_OK,
        uso=uso,
        credencial=credencial_rotulo,
    )


def _conferir_abertura(returncode: int, stderr: str) -> None:
    """Separa o agente que nem abriu, por conta ou programa, do que rodou e falhou."""
    motivo = erro_de_conta(returncode, stderr)
    if motivo is None and AVISO_NAO_ABRIU in stderr:
        motivo = stderr.strip()
    if motivo is not None:
        raise ErroDelegacao(SAIDA_DEPENDENCIA, "claude-nao-executou", mascarar_segredos(motivo))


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
    conta_info = projecao.get("conta_pagadora") if isinstance(projecao.get("conta_pagadora"), Mapping) else {}

    turnos = int(teto.get("turnos") or 1)
    tempo_maximo = float(teto.get("tempo_maximo") or 120)
    regime = str(conta_info.get("regime") or "")
    conta_id = str(conta_info.get("id") or "")
    usa_fed = regime == "federacao"
    credencial_do_plano = "" if usa_fed else _ler_credencial_do_plano()

    cred_ctx: Any = None
    cred_obj: Any = None
    env_extras: dict[str, str] = {
        "CLAUDE_CONFIG_DIR": str(PASTA_DO_AGENTE.home),
        "ANTHROPIC_CONFIG_DIR": str(PASTA_DO_AGENTE.home),
        # O servidor de artefatos vem de fábrica, e `--strict-mcp-config` não o tira.
        "CLAUDE_CODE_DISABLE_ARTIFACT": "1",
    }
    arquivos = [
        ArquivoDoAgente(ARQ_INSTRUCAO, pedido.sistema),
        ArquivoDoAgente(
            ARQ_MCP,
            montar_mcp_config(
                url_porta=pedido.url_porta,
                token_bearer=pedido.token_bearer,
                verbos=pedido.verbos,
                nome_servidor=cfg.nome_servidor_mcp,
            ),
        ),
    ]
    if usa_fed:
        cred_ctx, cred_obj = _abrir_credencial_federada(conta_id, cfg)
        env_extras.update(cred_obj.env)
        env_extras["ANTHROPIC_IDENTITY_TOKEN_FILE"] = str(PASTA_DO_AGENTE.raiz / ARQ_TOKEN_FEDERADO)
        arquivos.append(ArquivoDoAgente(ARQ_TOKEN_FEDERADO, cred_obj.token))

    argv = montar_argv_claude(
        binario,
        modelo_execucao=str(modelo_info.get("modelo_execucao") or "sonnet"),
        turnos=turnos,
        verbos=pedido.verbos,
        nome_servidor_mcp=cfg.nome_servidor_mcp,
    )
    ao_lancador = PedidoAoLancador(
        argv=argv,
        env=construir_env_limpo(PASTA_DO_AGENTE, extras=env_extras, credencial_do_plano=credencial_do_plano),
        arquivos=arquivos,
        tarefa=pedido.tarefa,
        prazo_s=max(1.0, tempo_maximo - float(cfg.folga_encerramento_s)),
    )
    credencial_rotulo = (
        f"federacao:{getattr(cred_obj, 'conta_servico', conta_id)}"
        if usa_fed
        else f"{regime or 'plano'}:{conta_id}"
    )

    canal: CanalDoAgente | None = None
    try:
        try:
            proc, canal = abrir_na_conta_do_agente(ao_lancador, popen=cfg.popen)
        except OSError as exc:
            raise ErroDelegacao(
                SAIDA_DEPENDENCIA,
                "claude-nao-executou",
                mascarar_segredos(f"falha ao iniciar claude -p: {exc}"),
            ) from exc

        if cred_obj is not None:
            cred_obj.entregar_a(
                ao_renovar=lambda token: canal.regravar(ArquivoDoAgente(ARQ_TOKEN_FEDERADO, token)),
                ao_falhar=canal.fechar,
            )

        # Sem prazo aqui: quem corta no tempo é o lançador, porque daqui não se alcança o agente.
        stdout, stderr = proc.communicate()
        _conferir_abertura(proc.returncode, stderr)
        entrega, obj = _ler_eventos_claude(stdout)
        uso = _extrair_uso_claude(obj)
        if AVISO_PRAZO in stderr:
            return ResultadoExecucaoDelegacao(
                desfecho=DESFECHO_PAROU_NO_TETO,
                conteudo=entrega or f"Execução interrompida no teto de tempo ({int(tempo_maximo)}s).",
                exit_code=SAIDA_OK,
                uso=uso,
                credencial=credencial_rotulo,
                motivo_parada=f"tempo_maximo={int(tempo_maximo)}s",
            )

        _verificar_falha_renovacao(cred_obj, uso=uso)
        return _interpretar_saida_claude(
            proc.returncode,
            entrega,
            obj,
            stderr,
            turnos=turnos,
            usa_federacao=usa_fed,
            credencial_rotulo=credencial_rotulo,
        )
    finally:
        if canal is not None:
            canal.fechar()
        if cred_ctx is not None:
            with contextlib.suppress(Exception):
                cred_ctx.__exit__(None, None, None)
