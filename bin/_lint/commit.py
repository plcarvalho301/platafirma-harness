"""commit — verificacao de mensagens de commit contra o rastreador."""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .resultado import Apontamento

DECLARACAO_DE_COMMIT = ".conferir-commit"
BASE_RASTREADOR_PADRAO = "http://127.0.0.1:8120/api"
BASE_RASTREADOR = os.environ.get("RASTREADOR_URL") or os.environ.get("TAREFAS_BASE") or os.environ.get("PF_RASTREADOR_BASE", BASE_RASTREADOR_PADRAO)
TIMEOUT_RASTREADOR = 3.0


def normalizar_base_rastreador(bruta: str) -> str:
    """Normaliza a URL base do rastreador para terminar em `/api`."""
    base = (bruta or BASE_RASTREADOR_PADRAO).strip().rstrip("/")
    if not base:
        return BASE_RASTREADOR_PADRAO
    return base if base.endswith("/api") else f"{base}/api"


def base_rastreador() -> str:
    """Lê `RASTREADOR_URL` (com recuo para `TAREFAS_BASE` e `PF_RASTREADOR_BASE`) normalizado com `/api`."""
    bruta = (
        os.environ.get("RASTREADOR_URL")
        or os.environ.get("TAREFAS_BASE")
        or os.environ.get("PF_RASTREADOR_BASE")
        or BASE_RASTREADOR_PADRAO
    )
    return normalizar_base_rastreador(bruta)


def declaracao_de_commit(raiz: Path | str) -> Optional[dict]:
    """`.conferir-commit` na raiz do repo: opt-in do gate, e onde o rastreador responde.
    None quando o arquivo nao existe: nao e erro, e "este repo nao pediu gate".
    Modulo unico: lint commit, o hook commit-msg e conferir commit leem daqui.
    """
    caminho = Path(raiz) / DECLARACAO_DE_COMMIT
    if not caminho.is_file():
        return None
    config = {"base": base_rastreador(), "timeout": TIMEOUT_RASTREADOR}
    try:
        for linha in caminho.read_text(encoding="utf-8").splitlines():
            linha = linha.split("#", 1)[0].strip()
            if not linha or ":" not in linha:
                continue
            k, v = [x.strip() for x in linha.split(":", 1)]
            if k == "base" and v:
                config["base"] = normalizar_base_rastreador(v)
            elif k == "timeout" and v:
                try:
                    config["timeout"] = float(v)
                except ValueError:
                    pass
    except OSError:
        pass
    return config


def pergunta_ao_rastreador(base: str, mensagem: str, timeout: float = TIMEOUT_RASTREADOR) -> tuple[Optional[dict], Optional[str]]:
    """Manda a mensagem e devolve (veredito, erro). Um dos dois e None, nunca os dois."""
    raiz = normalizar_base_rastreador(base)
    corpo = json.dumps({"mensagem": mensagem}).encode("utf-8")
    req = urllib.request.Request(
        f"{raiz}/revisoes/conferir", data=corpo, method="POST",
        headers={"content-type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 — loopback declarado
            return json.loads(r.read().decode("utf-8")), None
    except urllib.error.HTTPError as e:
        return None, f"{base} respondeu HTTP {e.code}"
    except urllib.error.URLError as e:
        return None, f"{base} nao respondeu ({e.reason})"
    except (TimeoutError, OSError) as e:
        return None, f"{base} nao respondeu ({type(e).__name__})"
    except (ValueError, KeyError) as e:
        return None, f"{base} respondeu o que nao e veredito ({type(e).__name__})"


def verificar_commit(
    raiz: Path | str,
    alvo: str = "-",
    texto_mensagem: Optional[str] = None,
    *,
    timeout_s: Optional[float] = None,
) -> list[Apontamento]:
    """Verifica se mensagem de commit cita IDs válidos e abertos no rastreador (fail closed)."""
    raiz = Path(raiz)
    if texto_mensagem is not None:
        mensagem = texto_mensagem
    elif alvo == "-":
        mensagem = sys.stdin.read()
    else:
        caminho = Path(alvo) if Path(alvo).is_absolute() else (raiz / alvo)
        try:
            mensagem = caminho.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            return [
                Apontamento(
                    str(alvo),
                    1,
                    f"nao consegui ler arquivo de mensagem: {e}",
                    "fornecer arquivo legivel ou usar '-' para ler de stdin",
                    severidade="bloqueante",
                )
            ]

    decl = declaracao_de_commit(raiz)
    base = decl["base"] if decl else base_rastreador()
    timeout = float(decl["timeout"]) if decl else TIMEOUT_RASTREADOR
    if timeout_s is not None:
        timeout = max(0.5, min(timeout, float(timeout_s)))

    veredito, erro = pergunta_ao_rastreador(base, mensagem, timeout)
    if veredito is None:
        raise ValueError(3, f"rastreador indisponível em {base}: {erro}")

    apontamentos: list[Apontamento] = []
    recusas = veredito.get("recusas") or []
    avisos = veredito.get("avisos") or []

    for r in recusas:
        item_id = r.get("id", "?")
        texto_recusa = r.get("texto") or f"item #{item_id} invalido ou fechado"
        apontamentos.append(
            Apontamento(
                str(alvo),
                1,
                f"recusa do rastreador: {texto_recusa}",
                f"corrigir ou remover a citacao #{item_id} no commit",
                severidade="bloqueante",
                id="ID_RECUSADO",
            )
        )

    for a in avisos:
        texto_aviso = a.get("texto", str(a))
        apontamentos.append(
            Apontamento(
                str(alvo),
                1,
                f"aviso do rastreador: {texto_aviso}",
                "revisar citacao de card no commit",
                severidade="aviso",
                id="ID_AVISO",
            )
        )

    return apontamentos
