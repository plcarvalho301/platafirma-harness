"""commit — verificacao de mensagens de commit contra o rastreador."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Optional

from rastreador.cliente import ClienteRastreador, ErroAPI
from rastreador.estagio import (
    EstagiosDosFluxos,
    FluxoSemEstagio,
    ler_situacao,
    motivo_fora_de_execucao,
    referencia_de_card,
)

from .resultado import Apontamento

DECLARACAO_DE_COMMIT = ".conferir-commit"
BASE_RASTREADOR_PADRAO = "http://127.0.0.1:8120/api"
BASE_RASTREADOR = BASE_RASTREADOR_PADRAO
TIMEOUT_RASTREADOR = 3.0
_RE_TRAILER = re.compile(r"^[ \t]*item[ \t]*:[ \t]*(.+?)[ \t]*$", re.IGNORECASE)
_RE_SEPARADOR = re.compile(r"[\s,;]+")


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


def chaves_citadas(mensagem: str) -> list[str]:
    """Chaves de card citadas nos trailers `item: <chave>`, na ordem e sem repetir.

    Só o trailer conta como citação: `#<n>` em prosa pode ser número de outra coisa. Chave de
    balde e chave própria de bancada não são card e ficam de fora.
    """
    citadas: list[str] = []
    for linha in mensagem.splitlines():
        achado = _RE_TRAILER.match(linha)
        if not achado:
            continue
        for pedaco in _RE_SEPARADOR.split(achado.group(1)):
            ref = referencia_de_card(pedaco.strip("()[]."))
            if ref and ref not in citadas:
                citadas.append(ref)
    return citadas


def motivo_da_recusa(
    cliente: ClienteRastreador, ref: str, estagios: EstagiosDosFluxos
) -> str | None:
    """Por que o commit não pode citar o card (inexistente, fechado ou antes da execução)."""
    situacao = ler_situacao(cliente, ref)
    if situacao is not None and not situacao.aberto:
        return f"{situacao.chave} já fechou em {situacao.estado}"
    return motivo_fora_de_execucao(cliente, ref, estagios=estagios)


def verificar_commit(
    raiz: Path | str,
    alvo: str = "-",
    texto_mensagem: Optional[str] = None,
    *,
    timeout_s: Optional[float] = None,
) -> list[Apontamento]:
    """Confere se os cards citados na mensagem existem, estão abertos e já chegaram à execução (falha fechada)."""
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

    citadas = chaves_citadas(mensagem)
    if not citadas:
        return []
    cliente = ClienteRastreador(url_base=base, prazo_s=timeout)
    try:
        estagios = EstagiosDosFluxos.ler(cliente)
        recusas = [(ref, motivo_da_recusa(cliente, ref, estagios)) for ref in citadas]
    except (ErroAPI, FluxoSemEstagio) as exc:
        raise ValueError(3, f"rastreador indisponível em {base}: {exc}") from exc

    return [
        Apontamento(
            str(alvo),
            1,
            f"recusa do rastreador: {motivo}",
            f"corrija ou retire a citação de {ref} no commit",
            severidade="bloqueante",
            id="ID_RECUSADO",
        )
        for ref, motivo in recusas
        if motivo
    ]
