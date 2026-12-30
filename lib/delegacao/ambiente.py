"""Ambiente isolado por lista branca e mascaramento de segredos para delegação (2026.4777.r6, r7).

Constrói o ambiente do processo auxiliar exclusivamente a partir de `env = {}`,
cria `HOME`, `cwd` e `TMPDIR` efêmeros com permissão `0700` fora de git e de
`platafirma-posto`, monta o `mcp_config.json` apontando apenas para a porta dedicada em
loopback (`127.0.0.1:8011/mcp`), abre o agente na conta `claudinho` pelo lançador e mascara
tokens em erros e logs.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import IO
from urllib.parse import urlsplit

from isolacao.exec_conta import argv_sob_conta

from . import SAIDA_DEPENDENCIA, SAIDA_RECUSA, SAIDA_USO, ErroDelegacao
from .lancador import MARCA_PASTA

URL_PORTA_DELEGACAO_PADRAO = "http://127.0.0.1:8011/mcp"
PATH_MINIMO_PADRAO = "/usr/local/bin:/usr/bin:/bin"
NOME_SERVIDOR_MCP_PADRAO = "delegacao"
CONTA_DO_AGENTE = "claudinho"
_LANCADOR = Path(__file__).resolve().with_name("lancador.py")

_HOSTS_LOOPBACK: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})

_CHAVES_ENV_PROIBIDAS: frozenset[str] = frozenset(
    {
        "XDG_RUNTIME_DIR",
        "SSH_AUTH_SOCK",
        "GEMINI_API_KEY",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "AGY_ADC_AUTH",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "ANTHROPIC_PROFILE",
    }
)

_PREFIXOS_ENV_PROIBIDOS: tuple[str, ...] = (
    "PF_",
    "OIDC_",
    "MEM_REDIS_",
    "KEYCLOAK_",
)

_MASCARAS_SEGREDOS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"ya29\.[A-Za-z0-9._-]+"), "<token-oauth>"),
    (re.compile(r"1//[A-Za-z0-9._-]+"), "<token-refresh>"),
    (re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*"), "<jwt>"),
    (re.compile(r"sk-ant-[A-Za-z0-9_-]+"), "<chave-anthropic>"),
    (re.compile(r"pfdel\.[A-Za-z0-9._-]+"), "<token-delegacao>"),
    (re.compile(r"pfdel_[A-Za-z0-9._-]+"), "<token-delegacao>"),
    (re.compile(r"(?i)\b(bearer\s+)\S+"), r"\1<token>"),
)

_RE_ID_SEGURO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


@dataclass(frozen=True, slots=True)
class PastaIsolada:
    """Árvore isolada `0700` criada para uma execução delegada."""

    raiz: Path
    home: Path
    cwd: Path
    tmpdir: Path


# A pasta que o lançador cria na conta do agente: o caminho real só existe do lado de lá.
PASTA_DO_AGENTE = PastaIsolada(
    raiz=Path(MARCA_PASTA),
    home=Path(MARCA_PASTA, "home"),
    cwd=Path(MARCA_PASTA, "cwd"),
    tmpdir=Path(MARCA_PASTA, "tmp"),
)


@dataclass(frozen=True, slots=True)
class ArquivoDoAgente:
    """Arquivo que o lançador grava na pasta do agente; `caminho` é relativo a ela."""

    caminho: str
    conteudo: str
    modo: int = 0o600


@dataclass(frozen=True, slots=True)
class PedidoAoLancador:
    """O que o lançador precisa para abrir o agente; `MARCA_PASTA` vale em `argv` e em `env`."""

    argv: Sequence[str]
    env: Mapping[str, str]
    arquivos: Sequence[ArquivoDoAgente]
    tarefa: str
    prazo_s: float


class CanalDoAgente:
    """Ponta do motor no canal com o lançador; fechar o canal encerra o agente."""

    def __init__(self, entrada: IO[str]) -> None:
        self._entrada = entrada
        # A renovação da credencial escreve de outra linha de execução.
        self._trava = threading.Lock()

    def enviar(self, dados: Mapping[str, object]) -> None:
        """Manda uma linha; sem quem leia, não faz nada, porque a saída do lançador diz o motivo."""
        with self._trava:
            if self._entrada.closed:
                return
            try:
                self._entrada.write(json.dumps(dados, ensure_ascii=False) + "\n")
                self._entrada.flush()
            except BrokenPipeError:
                pass

    def regravar(self, arquivo: ArquivoDoAgente) -> None:
        """Troca um arquivo na pasta do agente que já está rodando."""
        self.enviar(asdict(arquivo))

    def fechar(self) -> None:
        """Encerra o agente, se ele ainda roda; repetir não tem efeito."""
        with self._trava:
            try:
                self._entrada.close()
            except BrokenPipeError:
                pass


def abrir_na_conta_do_agente(
    pedido: PedidoAoLancador,
    *,
    popen: Callable[..., subprocess.Popen[str]] = subprocess.Popen,
) -> tuple[subprocess.Popen[str], CanalDoAgente]:
    """Abre o agente na conta `claudinho` e devolve o processo e o canal que o mantém vivo.

    O `stdin` sai do processo devolvido, porque `communicate` o fecharia e encerraria o agente.
    """
    # Só o mínimo atravessa: o ambiente vai em argumento, que toda conta da máquina lê.
    ambiente = {"PATH": PATH_MINIMO_PADRAO, "LANG": "C.UTF-8", "HOME": f"/home/{CONTA_DO_AGENTE}"}
    proc = popen(
        argv_sob_conta([sys.executable, "-I", str(_LANCADOR)], CONTA_DO_AGENTE, ambiente),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd="/",
    )
    canal = CanalDoAgente(proc.stdin)
    proc.stdin = None
    canal.enviar(asdict(pedido))
    return proc, canal


def mascarar_segredos(texto: str) -> str:
    """Remove padrões de tokens e credenciais antes de gravar em erro ou log."""
    resultado = texto
    for padrao, troca in _MASCARAS_SEGREDOS:
        resultado = padrao.sub(troca, resultado)
    return resultado


def validar_url_loopback(url: str) -> str:
    """Recusa qualquer destino MCP fora de loopback HTTP (2026.4777.r7)."""
    limpa = url.strip()
    partes = urlsplit(limpa)
    host = (partes.hostname or "").lower()
    if partes.scheme not in {"http", "https"} or host not in _HOSTS_LOOPBACK:
        raise ErroDelegacao(
            SAIDA_RECUSA,
            "porta-nao-loopback",
            f"url da porta de delegação fora de loopback: {mascarar_segredos(limpa)}",
        )
    return limpa


def exigir_token_bearer(token_bearer: str) -> str:
    """Exige token efêmero de subsessão não vazio para delegação com ferramentas."""
    token_limpo = token_bearer.strip()
    if not token_limpo:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "token-subsessao-ausente",
            "delegação com ferramentas exige token efêmero de subsessão em arquivo 0600",
        )
    return token_limpo


def _validar_chave_env_permitida(chave: str) -> None:
    if chave in _CHAVES_ENV_PROIBIDAS or any(chave.startswith(p) for p in _PREFIXOS_ENV_PROIBIDOS):
        raise ErroDelegacao(
            SAIDA_RECUSA,
            "variavel-ambiente-proibida",
            f"variável proibida no ambiente isolado da delegação: {chave}",
        )


def _garantir_dir_0700(caminho: Path) -> Path:
    caminho.mkdir(parents=True, exist_ok=True)
    os.chmod(caminho, stat.S_IRWXU)
    return caminho


def preparar_pasta_isolada(
    execucao_id: str = "",
    *,
    raiz_existente: Path | None = None,
    base_dir: Path | None = None,
) -> PastaIsolada:
    """Cria ou prepara a árvore `0700` com `home`, `cwd` e `tmp` isolados."""
    if raiz_existente is not None:
        raiz = _garantir_dir_0700(Path(raiz_existente))
    else:
        base = base_dir or Path(
            (os.environ.get("PF_DELEGACAO_TMP_BASE") or "").strip() or tempfile.gettempdir()
        )
        base.mkdir(parents=True, exist_ok=True)
        sufixo = execucao_id.strip()
        if sufixo and not _RE_ID_SEGURO.fullmatch(sufixo):
            raise ErroDelegacao(
                SAIDA_USO,
                "execucao-id-invalido",
                f"identificador de execução inválido para pasta isolada: {sufixo!r}",
            )
        prefixo = f"pf-del-{sufixo}-" if sufixo else "pf-del-"
        raiz = Path(tempfile.mkdtemp(prefix=prefixo, dir=str(base)))
        os.chmod(raiz, stat.S_IRWXU)

    home = _garantir_dir_0700(raiz / "home")
    cwd = _garantir_dir_0700(raiz / "cwd")
    tmpdir = _garantir_dir_0700(raiz / "tmp")
    return PastaIsolada(raiz=raiz, home=home, cwd=cwd, tmpdir=tmpdir)


def gravar_arquivo_restrito(destino: Path, conteudo: str, *, modo: int = 0o600) -> Path:
    """Grava arquivo de credencial ou configuração atomicamente em modo `0600`."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_nome = tempfile.mkstemp(dir=str(destino.parent), prefix=f".{destino.name}.")
    try:
        os.fchmod(fd, modo)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(conteudo)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_nome, destino)
    except Exception:
        try:
            os.unlink(tmp_nome)
        except OSError:
            pass
        raise
    return destino


def montar_mcp_config(
    *,
    url_porta: str = URL_PORTA_DELEGACAO_PADRAO,
    token_bearer: str = "",
    verbos: Sequence[str] = (),
    nome_servidor: str = NOME_SERVIDOR_MCP_PADRAO,
) -> str:
    """Texto do `mcp_config.json` do Claude; sem verbo no recorte, sai sem servidor nenhum."""
    url_valida = validar_url_loopback(url_porta)
    if not verbos:
        payload: dict[str, object] = {"mcpServers": {}}
    else:
        token_limpo = exigir_token_bearer(token_bearer)
        payload = {
            "mcpServers": {
                nome_servidor: {
                    "type": "http",
                    "url": url_valida,
                    "headers": {
                        "Authorization": f"Bearer {token_limpo}",
                    },
                }
            }
        }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def ler_token_de_arquivo(caminho: Path) -> str:
    """Lê o token efêmero de um arquivo restrito (`0600`) sem recebê-lo por env/argv."""
    try:
        texto = caminho.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "token-subsessao-ilegivel",
            f"não foi possível ler o token efêmero em {caminho}: {exc}",
        ) from exc
    if not texto:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "token-subsessao-vazio",
            f"arquivo de token efêmero vazio: {caminho}",
        )
    return texto


def construir_env_limpo(
    pasta: PastaIsolada,
    *,
    path_minimo: str = PATH_MINIMO_PADRAO,
    extras: Mapping[str, str] | None = None,
    credencial_do_plano: str = "",
) -> dict[str, str]:
    """Monta o ambiente do filho por lista branca estrita a partir de `env = {}`.

    `credencial_do_plano` é a única entrada da credencial da assinatura Claude; em `extras` ela
    segue recusada, como as outras credenciais.
    """
    env: dict[str, str] = {
        "PATH": path_minimo,
        "HOME": str(pasta.home),
        "TMPDIR": str(pasta.tmpdir),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TZ": "UTC",
        "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    }
    for chave, valor in (extras or {}).items():
        _validar_chave_env_permitida(chave)
        env[chave] = str(valor)
    if credencial_do_plano:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = credencial_do_plano
    return env


def limpar_pasta_isolada(raiz: Path) -> None:
    """Remove recursivamente a árvore isolada da delegação."""
    shutil.rmtree(raiz, ignore_errors=True)
