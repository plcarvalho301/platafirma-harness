"""Adaptador isolado para Antigravity CLI (`agy`) em delegações (2026.4777.p1, r4, r6, r7, r8).

Executa o binário ELF travado de `agy` (`lib/agy_cli.py`, modo `0555` sob `root:root`)
em ambiente limpo por lista branca (`lib/delegacao/ambiente.py`), com:
- cópia exclusiva em modo `0600` apenas de `antigravity-oauth-token` (e
  `credential-user-scope`, se existir) para `pasta.home`, sem montar nem copiar
  `~/.gemini/` nem `mcp_oauth_tokens.json` humano;
- bloqueio de chaveiro/D-Bus (`DBUS_SESSION_BUS_ADDRESS=disabled:` e
  `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1`) e `AGY_CLI_DISABLE_AUTO_UPDATE=1`;
- `pasta.home/.gemini/config/mcp_config.json` `0600` no formato `serverUrl` + `eager: true`
  apontando exclusivamente para a porta dedicada em loopback (`127.0.0.1:8011/mcp`);
- `--settings` `0600` em modo padrão restrito (`agentMode: ""`, `toolPermission: "request-review"`,
  `allowNonWorkspaceAccess: false`, `enableTerminalSandbox: true`, `disableSlashCommands: true`)
  combinado com gancho `PreToolUse` mínimo em stdlib pura por lista branca `^mcp_delegacao_`
  e `PreInvocation` no teto de turnos;
- entrada por `stdin` em NDJSON (`--input-format stream-json --output-format stream-json`),
  sem `--mode plan`, sem `--dangerously-skip-permissions` e sem prompt em `argv`;
- drenagem dupla de `stdout` e `stderr` em duas threads daemon para fila única,
  `start_new_session=True` e encerramento por grupo (`os.killpg` SIGTERM + folga 5 s + SIGKILL)
  devolvendo `parou-no-teto` em qualquer corte de turnos, `teto-atingido`, silêncio ou prazo.
"""
from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import signal
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import agy_cli

from . import (
    CODIGO_CREDITO,
    DESFECHO_PAROU_NO_TETO,
    SAIDA_DEPENDENCIA,
    SAIDA_INDETERMINAVEL,
    SAIDA_OK,
    ErroDelegacao,
    ResultadoExecucaoDelegacao,
)
from . import ambiente as _ambiente
from .montador import extrair_desfecho

FOLGA_ENCERRAMENTO_S = 5.0
TIMEOUT_ESPERA_KILL_S = 5.0
SILENCIO_AGY_PADRAO_S = 180.0
TEMPO_MAXIMO_PADRAO_S = 600.0
TIMEOUT_GANCHO_S = 5
TIMEOUT_JOIN_THREAD_S = 1.0
MAX_LINHAS_STDERR = 20
MAX_CHARS_ERRO = 500
TIMEOUT_COTA_S = 15.0
FRACAO_PRAZO_COTA = 0.25
RESERVA_SAIDA_S = 3.0
ESPERA_MIN_COTA_S = 1.0
TOKENS_POR_PRECO = 1_000_000
# Textos da recusa por cota ou crédito esgotado; o que não casar segue como `agy-falhou`.
_CREDITO_ESGOTADO: tuple[str, ...] = (
    "resource_exhausted",
    "resource exhausted",
    "quota exceeded",
    "exceeded your current quota",
    "quota reached",
    "insufficient credits",
    "out of credits",
    "credit balance is too low",
)

MODO_DIR_ISOLADO = stat.S_IRWXU
MODO_ARQ_SEGREDO = stat.S_IRUSR | stat.S_IWUSR
MODO_SCRIPT_GANCHO = stat.S_IRWXU

CHAVE_GANCHO_DELEGACAO = "delegacao"
MARCA_CORTE_PRE_INVOCATION = "delegacao: teto de turnos atingido"
CODIGO_TETO_ATINGIDO = "teto-atingido"
# Como a porta diz `fez` no retorno curto (padrao-de-interface:recepcao 2.0.0).
RESULTADO_FEZ = "0-fez"

REGRAS_DENY_AGY: tuple[str, ...] = (
    "command(*)",
    "read_file(*)",
    "write_file(*)",
    "read_url(*)",
    "execute_url(*)",
)

_TOKEN_GOOGLE_REL = Path(".gemini") / "antigravity-cli" / "antigravity-oauth-token"
_USER_SCOPE_REL = Path(".config") / "antigravity" / "credential-user-scope"


@dataclass(frozen=True, slots=True)
class ConfigAdaptadorAgy:
    """Dependências e parâmetros injetáveis para testes determinísticos do adaptador Agy."""

    binario_agy: str | None = None
    manifesto_agy: Path | str | None = None
    origem_home: Path | None = None
    python_gancho: str = "python3"
    popen: Callable[..., subprocess.Popen[str]] = subprocess.Popen
    rodar_cota: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    nome_servidor_mcp: str = _ambiente.NOME_SERVIDOR_MCP_PADRAO
    folga_encerramento_s: float = FOLGA_ENCERRAMENTO_S
    timeout_espera_kill_s: float = TIMEOUT_ESPERA_KILL_S
    silencio_padrao_s: float = SILENCIO_AGY_PADRAO_S
    relogio: Callable[[], float] = time.monotonic


@dataclass(frozen=True, slots=True)
class PedidoAgy:
    """Insumos consolidados para uma invocação do adaptador `agy`."""

    projecao: Mapping[str, Any]
    sistema: str
    tarefa: str
    pasta: _ambiente.PastaIsolada
    url_porta: str
    token_bearer: str
    verbos: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ConfigMcpAgy:
    """Parâmetros de gravação do conector MCP `0600` no formato do `agy`."""

    url_porta: str
    token_bearer: str
    verbos: Sequence[str]
    tempo_maximo: int
    nome_servidor: str = _ambiente.NOME_SERVIDOR_MCP_PADRAO


@dataclass(frozen=True, slots=True)
class _LimitesStreamAgy:
    turnos: int
    tempo_maximo: float
    silencio_s: float
    prazo_abs: float


@dataclass(slots=True)
class _EstadoStreamAgy:
    textos: list[str] = field(default_factory=list)
    stderr_linhas: list[str] = field(default_factory=list)
    final: dict[str, Any] | None = None
    soma: dict[str, int] = field(
        default_factory=lambda: {
            "entrada": 0,
            "saida": 0,
            "entrada_nova": 0,
            "cache_leitura": 0,
            "pensamento": 0,
        }
    )
    turnos_feitos: int = 0
    ferramentas: int = 0
    teto_porta_detectado: bool = False
    turnos_no_teto_porta: int | None = None
    cortado_motivo: str = ""
    corte_pre_invocation: bool = False


def _garantir_dir_0700(caminho: Path) -> Path:
    caminho.mkdir(parents=True, exist_ok=True)
    os.chmod(caminho, MODO_DIR_ISOLADO)
    return caminho


def _garantir_arvore_0700(raiz: Path, rel: Path) -> Path:
    atual = raiz
    for parte in rel.parts:
        atual = _garantir_dir_0700(atual / parte)
    return atual


def _gravar_bytes_restritos(
    destino: Path,
    dados: bytes,
    *,
    modo: int = MODO_ARQ_SEGREDO,
) -> Path:
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_nome = tempfile.mkstemp(dir=str(destino.parent), prefix=f".{destino.name}.")
    try:
        os.fchmod(fd, modo)
        with os.fdopen(fd, "wb") as fh:
            fh.write(dados)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_nome, destino)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_nome)
        raise
    return destino


def _copiar_user_scope_opcional(origem_home: Path, home_isolado: Path) -> None:
    origem_scope = Path(origem_home) / _USER_SCOPE_REL
    try:
        dados_scope = origem_scope.read_bytes()
    except OSError:
        # credential-user-scope é opcional na conta (ausente na conta claudinho).
        return
    if not dados_scope:
        return
    dir_scope = _garantir_arvore_0700(home_isolado, _USER_SCOPE_REL.parent)
    _gravar_bytes_restritos(
        dir_scope / _USER_SCOPE_REL.name,
        dados_scope,
        modo=MODO_ARQ_SEGREDO,
    )


def copiar_credenciais_google(origem_home: Path, home_isolado: Path) -> Path:
    """Copia exclusivamente `antigravity-oauth-token` (e `credential-user-scope` se existir) em `0600`.

    Nunca monta nem copia `~/.gemini/`, `~/.gemini/antigravity-cli/` nem `mcp_oauth_tokens.json`.
    """
    origem_token = Path(origem_home) / _TOKEN_GOOGLE_REL
    try:
        with origem_token.open("rb") as fh:
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode):
                raise ErroDelegacao(
                    SAIDA_DEPENDENCIA,
                    "credencial-google-ausente",
                    f"credencial Google não é arquivo regular: {origem_token}",
                )
            dados_token = fh.read()
    except ErroDelegacao:
        raise
    except OSError as exc:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "credencial-google-ausente",
            _ambiente.mascarar_segredos(
                f"credencial Google ausente ou ilegível em {origem_token}: {exc}"
            ),
        ) from exc

    if not dados_token.strip():
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "credencial-google-ausente",
            f"credencial Google vazia em {origem_token}",
        )

    dir_token = _garantir_arvore_0700(home_isolado, _TOKEN_GOOGLE_REL.parent)
    destino_token = _gravar_bytes_restritos(
        dir_token / _TOKEN_GOOGLE_REL.name,
        dados_token,
        modo=MODO_ARQ_SEGREDO,
    )
    _copiar_user_scope_opcional(origem_home, home_isolado)
    return destino_token


def gravar_mcp_config_agy(home_isolado: Path, cfg_mcp: ConfigMcpAgy) -> Path:
    """Grava `$HOME/.gemini/config/mcp_config.json` `0600` no formato nativo do `agy`."""
    url_valida = _ambiente.validar_url_loopback(cfg_mcp.url_porta)
    dir_cfg = _garantir_arvore_0700(home_isolado, Path(".gemini") / "config")
    destino = dir_cfg / "mcp_config.json"

    verbos_limpos = tuple(str(v).strip() for v in cfg_mcp.verbos if str(v).strip())
    if not verbos_limpos:
        payload: dict[str, Any] = {"mcpServers": {}}
    else:
        token_limpo = _ambiente.exigir_token_bearer(cfg_mcp.token_bearer)
        payload = {
            "mcpServers": {
                cfg_mcp.nome_servidor: {
                    "serverUrl": url_valida,
                    "headers": {"Authorization": f"Bearer {token_limpo}"},
                    "timeoutSeconds": max(1, int(cfg_mcp.tempo_maximo)),
                    "tools": {verbo: {"eager": True} for verbo in verbos_limpos},
                }
            }
        }

    return _ambiente.gravar_arquivo_restrito(
        destino,
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        modo=MODO_ARQ_SEGREDO,
    )


def gravar_settings_agy(
    home_isolado: Path,
    *,
    verbos: Sequence[str],
    nome_servidor: str = _ambiente.NOME_SERVIDOR_MCP_PADRAO,
) -> Path:
    """Grava `agy-settings.json` `0600` com `agentMode: ""` e restrições em falha fechada."""
    verbos_limpos = tuple(str(v).strip() for v in verbos if str(v).strip())
    regras_allow = [f"mcp({nome_servidor}/*)"] if verbos_limpos else []
    payload = {
        "agentMode": "",
        "toolPermission": "request-review",
        "allowNonWorkspaceAccess": False,
        "enableTerminalSandbox": True,
        "disableSlashCommands": True,
        "permissions": {
            "allow": regras_allow,
            "deny": list(REGRAS_DENY_AGY),
        },
    }
    return _ambiente.gravar_arquivo_restrito(
        home_isolado / "agy-settings.json",
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        modo=MODO_ARQ_SEGREDO,
    )


def _codigo_gancho_pre_tool_use(
    *,
    nome_servidor: str,
    permitir_mcp: bool,
) -> str:
    prefixo_regex = f"^mcp_{re.escape(nome_servidor)}_" if permitir_mcp else r"^$"
    return (
        "#!/usr/bin/env python3\n"
        '"""Gancho mínimo de delegação agy (stdlib pura, sem rede)."""\n'
        "from __future__ import annotations\n"
        "import json\n"
        "import re\n"
        "import sys\n"
        "\n"
        f"_RE_PERMITIDA = re.compile({prefixo_regex!r})\n"
        f"_MARCA_TETO = {MARCA_CORTE_PRE_INVOCATION!r}\n"
        "\n"
        "def _tratar_pre_invocation(limite: int) -> None:\n"
        "    bruto = sys.stdin.read().strip()\n"
        "    try:\n"
        "        ev = json.loads(bruto) if bruto else {}\n"
        "    except ValueError:\n"
        "        ev = {}\n"
        "    inv = ev.get('invocationNum') if isinstance(ev, dict) else None\n"
        "    if isinstance(inv, int) and not isinstance(inv, bool) and inv >= limite:\n"
        "        resp = {\n"
        "            'injectSteps': [{'errorMessage': {'userMessage': _MARCA_TETO}}],\n"
        "            'terminationBehavior': 'terminate',\n"
        "        }\n"
        "        sys.stdout.write(json.dumps(resp, ensure_ascii=False) + '\\n')\n"
        "        return\n"
        "    sys.stdout.write('{}\\n')\n"
        "\n"
        "def _tratar_pre_tool_use() -> None:\n"
        "    bruto = sys.stdin.read().strip()\n"
        "    try:\n"
        "        ev = json.loads(bruto) if bruto else {}\n"
        "    except ValueError:\n"
        "        sys.stdout.write(json.dumps({'decision': 'deny', 'reason': 'delegacao: payload invalido'}) + '\\n')\n"
        "        return\n"
        "    chamada = ev.get('toolCall') if isinstance(ev, dict) else None\n"
        "    nome = ''\n"
        "    if isinstance(chamada, dict):\n"
        "        nome = str(chamada.get('name') or '')\n"
        "    elif isinstance(ev, dict):\n"
        "        nome = str(ev.get('toolName') or ev.get('tool_name') or '')\n"
        "    if nome and _RE_PERMITIDA.match(nome):\n"
        "        resp = {'decision': 'allow', 'reason': 'delegacao: ferramenta mcp permitida'}\n"
        "    else:\n"
        "        resp = {'decision': 'deny', 'reason': 'delegacao: ferramenta fora da lista branca'}\n"
        "    sys.stdout.write(json.dumps(resp, ensure_ascii=False) + '\\n')\n"
        "\n"
        "def main() -> None:\n"
        "    args = sys.argv[1:]\n"
        "    if len(args) >= 2 and args[0] == '--pre-invocation':\n"
        "        try:\n"
        "            limite = max(1, int(args[1]))\n"
        "        except ValueError:\n"
        "            limite = 1\n"
        "        _tratar_pre_invocation(limite)\n"
        "        return\n"
        "    _tratar_pre_tool_use()\n"
        "\n"
        "if __name__ == '__main__':\n"
        "    main()\n"
    )


def gravar_ganchos_agy(
    home_isolado: Path,
    *,
    turnos: int,
    verbos: Sequence[str],
    nome_servidor: str = _ambiente.NOME_SERVIDOR_MCP_PADRAO,
    python_gancho: str = "python3",
) -> tuple[Path, Path]:
    """Grava `pre_tool_use.py` (`0700`) e `hooks.json` (`0600`) em `$HOME/.gemini/config/`."""
    dir_cfg = _garantir_arvore_0700(home_isolado, Path(".gemini") / "config")
    script_path = dir_cfg / "pre_tool_use.py"
    permitir_mcp = any(str(v).strip() for v in verbos)
    _ambiente.gravar_arquivo_restrito(
        script_path,
        _codigo_gancho_pre_tool_use(nome_servidor=nome_servidor, permitir_mcp=permitir_mcp),
        modo=MODO_SCRIPT_GANCHO,
    )

    script_str = str(script_path).replace("\\", "/")
    cmd_pre_tool = f'{python_gancho} "{script_str}"'
    cmd_pre_inv = f'{python_gancho} "{script_str}" --pre-invocation {max(1, int(turnos))}'
    hooks_doc = {
        CHAVE_GANCHO_DELEGACAO: {
            "PreInvocation": [
                {
                    "type": "command",
                    "command": cmd_pre_inv,
                    "timeout": TIMEOUT_GANCHO_S,
                }
            ],
            "PreToolUse": [
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": cmd_pre_tool,
                            "timeout": TIMEOUT_GANCHO_S,
                        }
                    ],
                }
            ],
        }
    }
    hooks_path = _ambiente.gravar_arquivo_restrito(
        dir_cfg / "hooks.json",
        json.dumps(hooks_doc, ensure_ascii=False, indent=2) + "\n",
        modo=MODO_ARQ_SEGREDO,
    )
    return script_path, hooks_path


def montar_argv_agy(
    binario: str,
    *,
    settings_path: Path,
    modelo_execucao: str,
    tempo_maximo: int,
    log_path: Path,
) -> list[str]:
    """Monta `argv` isolado do `agy` sem prompt em `argv`, sem `--mode plan` e sem skip."""
    return [
        binario,
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--disable-slash-commands",
        "--sandbox",
        "--settings",
        str(settings_path),
        "--model",
        modelo_execucao,
        "--print-timeout",
        f"{max(1, int(tempo_maximo))}s",
        "--log-file",
        str(log_path),
    ]


def montar_envelope_stdin_agy(sistema: str, tarefa: str) -> str:
    """Monta a linha NDJSON de entrada para `--input-format stream-json`."""
    sis = sistema.strip()
    tar = tarefa.strip()
    conteudo = f"{sis}\n\n---\n\n{tar}" if sis and tar else (sis or tar)
    envelope = {
        "event": "user",
        "message": {
            "role": "user",
            "content": conteudo,
        },
    }
    return json.dumps(envelope, ensure_ascii=False) + "\n"


def _bombear_pipe(
    pipe: Any,
    fila: queue.Queue[tuple[str, str | None]],
    marca: str,
) -> None:
    try:
        if pipe is not None:
            for linha in pipe:
                fila.put((marca, linha))
    except (OSError, ValueError):
        pass
    finally:
        fila.put((marca, None))


def _encerrar_grupo_processo(
    proc: subprocess.Popen[str],
    *,
    timeout_espera_s: float = TIMEOUT_ESPERA_KILL_S,
) -> None:
    """Encerra o grupo inteiro de processos (`SIGTERM`, folga e `SIGKILL`)."""
    with contextlib.suppress(ProcessLookupError, OSError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=timeout_espera_s)
        return
    except subprocess.TimeoutExpired:
        pass
    with contextlib.suppress(ProcessLookupError, OSError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired, OSError):
        proc.wait(timeout=timeout_espera_s)


def _eh_envelope_teto_porta(obj: Mapping[str, Any]) -> bool:
    if obj.get("teto_atingido") is True and str(obj.get("codigo") or "") == CODIGO_TETO_ATINGIDO:
        return True
    resultado = obj.get("resultado")
    if isinstance(resultado, str) and str(obj.get("codigo") or "") == CODIGO_TETO_ATINGIDO:
        return resultado != RESULTADO_FEZ
    desf = obj.get("desfecho")
    return (
        obj.get("recusado") is True
        and isinstance(desf, Mapping)
        and str(desf.get("codigo") or "") == CODIGO_TETO_ATINGIDO
    )


def _contem_teto_atingido_str(texto: str) -> bool:
    if CODIGO_TETO_ATINGIDO not in texto:
        return False
    trecho = texto.strip()
    inicio = trecho.find("{")
    if inicio < 0:
        return False
    with contextlib.suppress(ValueError):
        lido, _ = json.JSONDecoder().raw_decode(trecho, inicio)
        if isinstance(lido, (Mapping, list)):
            return _contem_teto_atingido(lido)
    return False


def _contem_teto_atingido(obj: Any) -> bool:
    """Detecta envelope estruturado `teto-atingido` da porta sem falso positivo em prosa."""
    if isinstance(obj, Mapping):
        if _eh_envelope_teto_porta(obj):
            return True
        desf = obj.get("desfecho")
        if isinstance(desf, Mapping) and desf.get("saida") == 0:
            return False
        if obj.get("resultado") == RESULTADO_FEZ:
            return False
        return any(_contem_teto_atingido(v) for v in obj.values())
    if isinstance(obj, list):
        return any(_contem_teto_atingido(item) for item in obj)
    if isinstance(obj, str):
        return _contem_teto_atingido_str(obj)
    return False


def _acumular_uso(soma: dict[str, int], u: Mapping[str, Any]) -> None:
    entrada_nova = int(u.get("input_tokens") or 0)
    cache_leitura = int(u.get("cache_read_tokens") or 0)
    saida_tok = int(u.get("output_tokens") or 0)
    pensamento = int(u.get("thinking_tokens") or 0)
    soma["entrada"] += entrada_nova + cache_leitura
    soma["saida"] += saida_tok + pensamento
    soma["entrada_nova"] += entrada_nova
    soma["cache_leitura"] += cache_leitura
    soma["pensamento"] += pensamento


def _eh_evento_ferramenta(ev: Mapping[str, Any], passo: Mapping[str, Any]) -> bool:
    ev_nome = str(ev.get("event") or "").lower()
    step_type = str(passo.get("step_type") or "").lower()
    return "tool" in ev_nome or "tool" in step_type


def _registrar_teto_porta(estado: _EstadoStreamAgy) -> None:
    if not estado.teto_porta_detectado:
        estado.teto_porta_detectado = True
        estado.turnos_no_teto_porta = estado.turnos_feitos
        return
    if estado.turnos_no_teto_porta is not None and estado.turnos_feitos > estado.turnos_no_teto_porta:
        estado.cortado_motivo = estado.cortado_motivo or CODIGO_TETO_ATINGIDO


def _tratar_passo_tool(estado: _EstadoStreamAgy, *, turnos: int) -> None:
    estado.ferramentas += 1
    if estado.turnos_feitos >= turnos:
        estado.cortado_motivo = estado.cortado_motivo or f"turnos={turnos}"
    elif (
        estado.teto_porta_detectado
        and estado.turnos_no_teto_porta is not None
        and estado.turnos_feitos > estado.turnos_no_teto_porta
    ):
        estado.cortado_motivo = estado.cortado_motivo or CODIGO_TETO_ATINGIDO


def _tratar_passo_resposta(
    passo: Mapping[str, Any],
    estado: _EstadoStreamAgy,
    *,
    turnos: int,
) -> None:
    estado.turnos_feitos += 1
    uso_passo = passo.get("usage")
    if isinstance(uso_passo, Mapping):
        _acumular_uso(estado.soma, uso_passo)
    if (
        estado.teto_porta_detectado
        and estado.turnos_no_teto_porta is not None
        and estado.turnos_feitos > estado.turnos_no_teto_porta + 1
    ):
        estado.cortado_motivo = estado.cortado_motivo or CODIGO_TETO_ATINGIDO
    elif estado.turnos_feitos > turnos:
        estado.cortado_motivo = estado.cortado_motivo or f"turnos={turnos}"


def _processar_passo_stream(
    ev: Mapping[str, Any],
    passo: Mapping[str, Any],
    estado: _EstadoStreamAgy,
    *,
    turnos: int,
) -> None:
    step_type = str(passo.get("step_type") or "")
    if step_type == "agent_response" and isinstance(passo.get("text_delta"), str):
        estado.textos.append(passo["text_delta"])

    if _eh_evento_ferramenta(ev, passo) and _contem_teto_atingido(passo):
        _registrar_teto_porta(estado)

    if str(passo.get("state") or "") != "DONE":
        return

    if step_type == "tool":
        _tratar_passo_tool(estado, turnos=turnos)
    elif step_type == "agent_response":
        _tratar_passo_resposta(passo, estado, turnos=turnos)


def _eh_corte_pre_invocation(ev: Mapping[str, Any]) -> bool:
    """Diz se o gancho cortou no teto; a marca dentro do material lido ou da resposta não conta."""
    alvo: Any = ev
    if ev.get("event") == "result":
        res = ev.get("result")
        alvo = [res.get("error"), res.get("status")] if isinstance(res, Mapping) else None
    else:
        lido = ev.get("step_update")
        passo = lido if isinstance(lido, Mapping) else {}
        if _eh_evento_ferramenta(ev, passo) or passo.get("step_type") == "agent_response":
            return False
    return MARCA_CORTE_PRE_INVOCATION in json.dumps(alvo, ensure_ascii=False)


def _processar_evento_stream(
    ev: Mapping[str, Any],
    estado: _EstadoStreamAgy,
    *,
    turnos: int,
) -> None:
    if _eh_corte_pre_invocation(ev):
        estado.corte_pre_invocation = True
        estado.cortado_motivo = estado.cortado_motivo or f"turnos={turnos}"

    if ev.get("event") == "result":
        res = ev.get("result")
        if isinstance(res, Mapping):
            estado.final = dict(res)
        return

    passo = ev.get("step_update")
    if isinstance(passo, Mapping):
        _processar_passo_stream(ev, passo, estado, turnos=turnos)
        return

    if _eh_evento_ferramenta(ev, {}) and _contem_teto_atingido(ev):
        _registrar_teto_porta(estado)


def _calcular_timeout_ou_corte(
    inicio: float,
    ultimo_out: float,
    agora: float,
    limites: _LimitesStreamAgy,
) -> tuple[float, str]:
    restante_abs = limites.prazo_abs - (agora - inicio)
    if restante_abs <= 0:
        return 0.0, f"tempo_maximo={int(limites.tempo_maximo)}s"
    restante_sil = limites.silencio_s - (agora - ultimo_out)
    if restante_sil <= 0:
        return 0.0, f"silencio={int(limites.silencio_s)}s"
    return min(restante_abs, restante_sil), ""


def _registrar_linha_stderr(linha: str, estado: _EstadoStreamAgy) -> None:
    txt = linha.strip()
    if not txt:
        return
    estado.stderr_linhas.append(txt)
    if len(estado.stderr_linhas) > MAX_LINHAS_STDERR:
        del estado.stderr_linhas[:-MAX_LINHAS_STDERR]


def _consumir_linha_stdout(linha: str, estado: _EstadoStreamAgy, *, turnos: int) -> None:
    try:
        ev = json.loads(linha)
    except ValueError:
        return
    if isinstance(ev, Mapping):
        _processar_evento_stream(ev, estado, turnos=turnos)


def _aguardar_encerramento_stream(
    proc: subprocess.Popen[str],
    threads: Sequence[threading.Thread],
    *,
    timeout_espera_s: float,
) -> None:
    if proc.poll() is None:
        try:
            proc.wait(timeout=timeout_espera_s)
        except subprocess.TimeoutExpired:
            _encerrar_grupo_processo(proc, timeout_espera_s=timeout_espera_s)
    for th in threads:
        th.join(timeout=TIMEOUT_JOIN_THREAD_S)


def _consumir_stream_agy(
    proc: subprocess.Popen[str],
    limites: _LimitesStreamAgy,
    cfg: ConfigAdaptadorAgy,
) -> _EstadoStreamAgy:
    fila: queue.Queue[tuple[str, str | None]] = queue.Queue()
    threads = [
        threading.Thread(target=_bombear_pipe, args=(proc.stdout, fila, "out"), daemon=True),
        threading.Thread(target=_bombear_pipe, args=(proc.stderr, fila, "err"), daemon=True),
    ]
    for th in threads:
        th.start()

    estado = _EstadoStreamAgy()
    abertos = {"out", "err"}
    inicio = cfg.relogio()
    ultimo_out = inicio

    try:
        while abertos:
            espera_s, motivo_tempo = _calcular_timeout_ou_corte(
                inicio, ultimo_out, cfg.relogio(), limites
            )
            if motivo_tempo:
                estado.cortado_motivo = motivo_tempo
                _encerrar_grupo_processo(proc, timeout_espera_s=cfg.timeout_espera_kill_s)
                break
            try:
                marca, linha = fila.get(timeout=espera_s)
            except queue.Empty:
                continue
            if linha is None:
                abertos.discard(marca)
                continue
            if marca == "err":
                _registrar_linha_stderr(linha, estado)
                continue
            ultimo_out = cfg.relogio()
            _consumir_linha_stdout(linha, estado, turnos=limites.turnos)
            if estado.cortado_motivo:
                _encerrar_grupo_processo(proc, timeout_espera_s=cfg.timeout_espera_kill_s)
                break
    finally:
        _aguardar_encerramento_stream(
            proc, threads, timeout_espera_s=cfg.timeout_espera_kill_s
        )

    return estado


def _campo(obj: Mapping[str, Any], nome: str) -> Any:
    """Lê a chave em snake_case ou camelCase."""
    if nome in obj:
        return obj[nome]
    cabeca, *resto = nome.split("_")
    return obj.get(cabeca + "".join(p.capitalize() for p in resto))


def _achar_grupos_cota(obj: Any) -> list[Mapping[str, Any]]:
    """Primeira lista `groups` do retorno, em qualquer nível."""
    if not isinstance(obj, Mapping):
        return []
    grupos = obj.get("groups")
    if isinstance(grupos, list):
        return [g for g in grupos if isinstance(g, Mapping)]
    for valor in obj.values():
        if achados := _achar_grupos_cota(valor):
            return achados
    return []


def _restante_do_limite(limite: Mapping[str, Any]) -> float | None:
    restante = _campo(limite, "remaining")
    if isinstance(restante, Mapping):
        restante = _campo(restante, "remaining_fraction")
    fracao = _campo(limite, "remaining_fraction")
    valor = fracao if fracao is not None else restante
    return float(valor) if isinstance(valor, (int, float)) and not isinstance(valor, bool) else None


def _cota_do_modelo(texto: str, modelo_execucao: str) -> tuple[str, dict[str, float]] | None:
    """Grupo do modelo e o que resta em cada janela, tirados de `agy usage --json`."""
    try:
        doc = json.loads(texto)
    except ValueError:
        return None
    familia = modelo_execucao.split("-", 1)[0].lower()
    for grupo in _achar_grupos_cota(doc):
        nome = str(_campo(grupo, "display_name") or grupo.get("name") or "")
        if not familia or familia not in nome.lower():
            continue
        limites = grupo.get("buckets")
        janelas: dict[str, float] = {}
        for limite in limites if isinstance(limites, list) else ():
            if not isinstance(limite, Mapping):
                continue
            janela = str(limite.get("window") or _campo(limite, "display_name") or _campo(limite, "bucket_id") or "")
            restante = _restante_do_limite(limite)
            if janela and restante is not None:
                janelas[janela] = restante
        if janelas:
            return nome, janelas
    return None


def _ler_cota_agy(
    binario: str,
    pasta: _ambiente.PastaIsolada,
    env: Mapping[str, str],
    cfg: ConfigAdaptadorAgy,
    *,
    espera_s: float,
) -> str:
    """Retorno bruto de `agy usage --json`; vazio quando falha, porque a execução segue sem ele."""
    if espera_s < ESPERA_MIN_COTA_S:
        return ""
    try:
        proc = cfg.rodar_cota(
            [binario, "usage", "--json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=min(TIMEOUT_COTA_S, espera_s),
            check=False,
            cwd=str(pasta.cwd),
            env=dict(env),
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    return proc.stdout or proc.stderr or ""


def _variacao_da_cota(antes: str, depois: str, modelo_execucao: str) -> tuple[dict[str, Any] | None, str]:
    """Variação da assinatura e o aviso de por que ela não foi medida."""
    lida_antes = _cota_do_modelo(antes, modelo_execucao)
    lida_depois = _cota_do_modelo(depois, modelo_execucao)
    if lida_antes is None or lida_depois is None:
        bruto = antes if lida_antes is None else depois
        amostra = _ambiente.mascarar_segredos(" ".join(bruto.split()))[:MAX_CHARS_ERRO]
        return None, f"variação da assinatura não medida: {amostra or 'agy usage sem retorno'}"
    return {"grupo": lida_antes[0], "antes": lida_antes[1], "depois": lida_depois[1]}, ""


def _custo_estimado(soma: Mapping[str, int], preco: Any) -> float | None:
    """Tokens vezes o preço público por milhão, em dólar; nulo quando o modelo não tem preço."""
    if not isinstance(preco, Mapping):
        return None
    total = (
        soma["entrada_nova"] * float(preco["entrada"])
        + soma["cache_leitura"] * float(preco["cache"])
        + soma["saida"] * float(preco["saida"])
    )
    return round(total / TOKENS_POR_PRECO, 6)


def _montar_uso_agy(
    estado: _EstadoStreamAgy,
    *,
    preco: Any = None,
    variacao: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    soma = dict(estado.soma)
    final = estado.final or {}
    if soma["entrada"] == 0 and soma["saida"] == 0:
        uso_final = final.get("usage")
        if isinstance(uso_final, Mapping):
            _acumular_uso(soma, uso_final)
    contou = bool(soma["entrada"] or soma["saida"])
    return {
        **{campo: valor if contou else None for campo, valor in soma.items()},
        "turnos": estado.turnos_feitos,
        "custo_usd": _custo_estimado(soma, preco) if contou else None,
        "variacao_uso": dict(variacao) if variacao else None,
        "ferramentas": estado.ferramentas,
        "conversa_agy": final.get("conversation_id"),
    }


def _primeira_linha_erro_agy(returncode: int | None, estado: _EstadoStreamAgy) -> str:
    final = estado.final or {}
    for candidato in (
        *estado.stderr_linhas,
        str(final.get("error") or ""),
        str(final.get("status") or ""),
    ):
        limpo = candidato.strip()
        if limpo:
            return _ambiente.mascarar_segredos(limpo)[:MAX_CHARS_ERRO]
    return f"returncode={returncode}"


def _recusou_por_credito(estado: _EstadoStreamAgy) -> bool:
    final = estado.final or {}
    textos = (*estado.stderr_linhas, str(final.get("error") or ""), str(final.get("status") or ""))
    combinado = "\n".join(textos).lower()
    return any(marca in combinado for marca in _CREDITO_ESGOTADO)


def _interpretar_resultado_agy(
    returncode: int | None,
    estado: _EstadoStreamAgy,
    *,
    turnos: int,
    credencial_rotulo: str,
    uso: dict[str, Any],
) -> ResultadoExecucaoDelegacao:
    final = estado.final or {}
    resposta = str(final.get("response") or "").strip() or "".join(estado.textos).strip()

    if any(MARCA_CORTE_PRE_INVOCATION in ln for ln in estado.stderr_linhas):
        estado.corte_pre_invocation = True
        estado.cortado_motivo = estado.cortado_motivo or f"turnos={turnos}"

    if estado.cortado_motivo:
        conteudo = resposta or f"Execução interrompida no teto ({estado.cortado_motivo})."
        return ResultadoExecucaoDelegacao(
            desfecho=DESFECHO_PAROU_NO_TETO,
            conteudo=conteudo,
            exit_code=SAIDA_OK,
            uso=uso,
            credencial=credencial_rotulo,
            motivo_parada=estado.cortado_motivo,
        )

    if estado.teto_porta_detectado:
        conteudo = resposta or "Execução interrompida após teto de chamadas na porta dedicada."
        return ResultadoExecucaoDelegacao(
            desfecho=DESFECHO_PAROU_NO_TETO,
            conteudo=conteudo,
            exit_code=SAIDA_OK,
            uso=uso,
            credencial=credencial_rotulo,
            motivo_parada=CODIGO_TETO_ATINGIDO,
        )

    status = str(final.get("status") or "")
    if returncode != 0 or (final and status != "SUCCESS") or not resposta:
        detalhe = _primeira_linha_erro_agy(returncode, estado)
        if _recusou_por_credito(estado):
            raise ErroDelegacao(SAIDA_DEPENDENCIA, CODIGO_CREDITO, f"crédito ou cota esgotada: {detalhe}", uso=uso)
        raise ErroDelegacao(
            SAIDA_INDETERMINAVEL,
            "agy-falhou",
            f"agy não concluiu (saiu {returncode}): {detalhe}",
            uso=uso,
        )

    return ResultadoExecucaoDelegacao(
        desfecho=extrair_desfecho(resposta),
        conteudo=resposta,
        exit_code=SAIDA_OK,
        uso=uso,
        credencial=credencial_rotulo,
    )


def _resolver_binario_agy(cfg: ConfigAdaptadorAgy) -> str:
    try:
        return cfg.binario_agy or agy_cli.resolver(cfg.manifesto_agy)
    except agy_cli.AgyAusente as exc:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            agy_cli.CODIGO_AGY_AUSENTE,
            _ambiente.mascarar_segredos(str(exc)),
        ) from exc


def executar_agy(
    pedido: PedidoAgy,
    *,
    config: ConfigAdaptadorAgy | None = None,
) -> ResultadoExecucaoDelegacao:
    """Executa uma delegação em `agy` travado (`0555`) com ambiente limpo e contenção local."""
    cfg = config or ConfigAdaptadorAgy()
    inicio = cfg.relogio()
    binario = _resolver_binario_agy(cfg)

    projecao = pedido.projecao
    modelo_info = projecao.get("modelo") if isinstance(projecao.get("modelo"), Mapping) else {}
    teto = projecao.get("teto") if isinstance(projecao.get("teto"), Mapping) else {}
    superficie = projecao.get("superficie") if isinstance(projecao.get("superficie"), Mapping) else {}
    conta_info = (
        projecao.get("conta_pagadora")
        if isinstance(projecao.get("conta_pagadora"), Mapping)
        else {}
    )

    turnos = max(1, int(teto.get("turnos") or 1))
    tempo_maximo = float(teto.get("tempo_maximo") or TEMPO_MAXIMO_PADRAO_S)
    silencio_s = float(teto.get("silencio_segundos") or cfg.silencio_padrao_s)
    verbos = (
        tuple(str(v) for v in pedido.verbos if str(v).strip())
        if pedido.verbos
        else tuple(str(v) for v in (superficie.get("verbos") or ()) if str(v).strip())
    )
    modelo_execucao = str(modelo_info.get("modelo_execucao") or "gemini-4-neon-high").strip()
    credencial_rotulo = (
        f"{conta_info.get('regime') or 'plano'}:{conta_info.get('id') or 'conta-google'}"
    )

    origem_home = Path(cfg.origem_home) if cfg.origem_home is not None else Path.home()
    copiar_credenciais_google(origem_home, pedido.pasta.home)
    gravar_mcp_config_agy(
        pedido.pasta.home,
        ConfigMcpAgy(
            url_porta=pedido.url_porta,
            token_bearer=pedido.token_bearer,
            verbos=verbos,
            tempo_maximo=int(tempo_maximo),
            nome_servidor=cfg.nome_servidor_mcp,
        ),
    )
    settings_path = gravar_settings_agy(
        pedido.pasta.home,
        verbos=verbos,
        nome_servidor=cfg.nome_servidor_mcp,
    )
    gravar_ganchos_agy(
        pedido.pasta.home,
        turnos=turnos,
        verbos=verbos,
        nome_servidor=cfg.nome_servidor_mcp,
        python_gancho=cfg.python_gancho,
    )

    env_limpo = _ambiente.construir_env_limpo(
        pedido.pasta,
        extras={
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
            "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "1",
            "AGY_CLI_DISABLE_AUTO_UPDATE": "1",
        },
    )
    cota_antes = _ler_cota_agy(
        binario,
        pedido.pasta,
        env_limpo,
        cfg,
        espera_s=tempo_maximo * FRACAO_PRAZO_COTA,
    )
    argv = montar_argv_agy(
        binario,
        settings_path=settings_path,
        modelo_execucao=modelo_execucao,
        tempo_maximo=int(tempo_maximo),
        log_path=pedido.pasta.raiz / "agy.log",
    )
    entrada_ndjson = montar_envelope_stdin_agy(pedido.sistema, pedido.tarefa)

    try:
        proc = cfg.popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            cwd=str(pedido.pasta.cwd),
            env=env_limpo,
            start_new_session=True,
        )
    except OSError as exc:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "agy-nao-executou",
            _ambiente.mascarar_segredos(f"falha ao iniciar agy: {exc}"),
        ) from exc

    try:
        if proc.stdin is not None:
            proc.stdin.write(entrada_ndjson)
            proc.stdin.close()
    except (BrokenPipeError, OSError):
        pass

    limites = _LimitesStreamAgy(
        turnos=turnos,
        tempo_maximo=tempo_maximo,
        silencio_s=silencio_s,
        prazo_abs=max(1.0, tempo_maximo - float(cfg.folga_encerramento_s) - (cfg.relogio() - inicio)),
    )
    estado = _consumir_stream_agy(proc, limites, cfg)
    cota_depois = _ler_cota_agy(
        binario,
        pedido.pasta,
        env_limpo,
        cfg,
        espera_s=tempo_maximo - RESERVA_SAIDA_S - (cfg.relogio() - inicio),
    )
    variacao, aviso = _variacao_da_cota(cota_antes, cota_depois, modelo_execucao)
    resultado = _interpretar_resultado_agy(
        proc.returncode,
        estado,
        turnos=turnos,
        credencial_rotulo=credencial_rotulo,
        uso=_montar_uso_agy(estado, preco=modelo_info.get("preco"), variacao=variacao),
    )
    return replace(resultado, aviso=aviso) if aviso else resultado
