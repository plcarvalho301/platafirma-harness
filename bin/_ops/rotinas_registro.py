"""Registro local atômico de declarações operacionais de rotinas e eventos de execução.

Guarda declarações ativas, histórico de retiradas e eventos append-only sob
`<instancia>/var/automacao` (ou `PF_ROTINAS_DIR` em testes), mantendo o contrato
de campos e derivação de estado (`viva`, `caida`, `planejada`, `rodando`, `ultimo_evento`)
sem depender da API desligada do acervo antigo.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import secrets
import tempfile
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import raizes
import units

ESPERA_TRAVA_S = 30.0
ESTADOS_VALIDOS = ("viva", "caida", "planejada")
_CAMPOS_COMPARADOS = (
    "roda_tipo",
    "roda_ref",
    "roda_args",
    "trigger_tipo",
    "trigger_arg",
    "dono",
    "slo_janela_max",
)


class ErroRegistro(RuntimeError):
    """Falha de leitura, gravação ou regra de negócio no registro local de rotinas."""

    def __init__(self, codigo: int, msg: str) -> None:
        super().__init__(msg)
        self.codigo = codigo
        self.msg = msg


class DeclaracaoDivergente(ErroRegistro):
    """Slug já possui declaração ativa com atributos diferentes."""

    def __init__(self, msg: str) -> None:
        super().__init__(1, msg)


@dataclass(frozen=True)
class EventoExecucao:
    """Dados de um evento `inicio` ou `fim` de execução de rotina."""

    slug: str
    automacao_id: str
    tipo: str
    exit_code: int | None = None
    unit: str | None = None
    verbo: str | None = None
    ator: str | None = None
    sessao_id: str | None = None
    ordem_id: str | None = None
    sha: str | None = None
    mensagem: str | None = None


def dir_registro(raiz: Path | None = None) -> Path:
    """Devolve o diretório base do registro local de rotinas."""
    if raiz is not None:
        return raiz
    forcado = os.environ.get("PF_ROTINAS_DIR", "").strip()
    if forcado:
        return Path(forcado)
    return raizes.instancia() / "var" / "automacao"


def _validar_slug(slug: str) -> str:
    if not isinstance(slug, str) or not units.SLUG.fullmatch(slug):
        raise ErroRegistro(2, f"slug inválido: {slug!r} (minúsculas, dígitos e hífen entre eles)")
    return slug


def _garantir_pasta(pasta: Path) -> None:
    try:
        pasta.mkdir(parents=True, exist_ok=True, mode=0o750)
    except OSError as exc:
        raise ErroRegistro(3, f"registro de rotinas ({pasta}): não criou diretório ({exc})") from None
    if not pasta.is_dir():
        raise ErroRegistro(3, f"registro de rotinas ({pasta}): caminho não é diretório")


def _escrever_atomico(destino: Path, texto: str) -> None:
    _garantir_pasta(destino.parent)
    try:
        fd, tmp = tempfile.mkstemp(dir=destino.parent, prefix=f".{destino.name}.")
    except OSError as exc:
        raise ErroRegistro(3, f"registro de rotinas ({destino}): não abriu temporário ({exc})") from None
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as arq:
            arq.write(texto)
            arq.flush()
            os.fsync(arq.fileno())
        os.chmod(tmp, 0o640)
        os.replace(tmp, destino)
    except OSError as exc:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise ErroRegistro(3, f"registro de rotinas ({destino}): falha ao gravar ({exc})") from None


def _acrescentar_jsonl(destino: Path, objeto: dict[str, Any]) -> None:
    _garantir_pasta(destino.parent)
    linha = json.dumps(objeto, ensure_ascii=False) + "\n"
    try:
        fd = os.open(destino, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o640)
        try:
            arq = os.fdopen(fd, "w", encoding="utf-8")
        except Exception:
            os.close(fd)
            raise
        with arq:
            arq.write(linha)
            arq.flush()
            os.fsync(arq.fileno())
    except OSError as exc:
        raise ErroRegistro(3, f"registro de rotinas ({destino}): falha ao acrescentar evento ({exc})") from None


@contextlib.contextmanager
def _trava_registro(raiz: Path) -> Iterator[None]:
    _garantir_pasta(raiz)
    caminho = raiz / ".registro.lock"
    try:
        fd = os.open(caminho, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as exc:
        raise ErroRegistro(3, f"registro de rotinas ({caminho}): falha ao abrir trava ({exc})") from None
    try:
        limite = time.monotonic() + ESPERA_TRAVA_S
        espera = 0.05
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= limite:
                    raise ErroRegistro(
                        5,
                        f"registro de rotinas ({caminho}): trava ocupada há mais de {ESPERA_TRAVA_S:g}s",
                    ) from None
                fator = 0.5 + (secrets.randbelow(501) / 1000.0)
                time.sleep(espera * fator)
                espera = min(0.5, espera * 1.5)
        yield
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)


def _parse_ts(valor: object) -> datetime | None:
    if not isinstance(valor, str) or not valor.strip():
        return None
    texto = valor.strip()
    if texto.endswith("Z"):
        texto = texto[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(texto)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _ler_json(caminho: Path) -> dict[str, Any]:
    try:
        bruto = caminho.read_text(encoding="utf-8")
    except OSError as exc:
        raise ErroRegistro(3, f"registro de rotinas ({caminho}): falha ao ler ({exc})") from None
    try:
        dados = json.loads(bruto)
    except ValueError as exc:
        raise ErroRegistro(5, f"registro de rotinas ({caminho}): JSON inválido ({exc})") from None
    if not isinstance(dados, dict):
        raise ErroRegistro(5, f"registro de rotinas ({caminho}): conteúdo fora do contrato (esperado objeto)")
    return dados


def _ler_eventos(raiz: Path, slug: str, automacao_id: str) -> list[dict[str, Any]]:
    caminho = raiz / "eventos" / f"{slug}.jsonl"
    if not caminho.exists():
        return []
    try:
        linhas = caminho.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ErroRegistro(3, f"registro de rotinas ({caminho}): falha ao ler eventos ({exc})") from None
    eventos: list[dict[str, Any]] = []
    for linha in linhas:
        if not linha.strip():
            continue
        try:
            ev = json.loads(linha)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("automacao_id") == automacao_id:
            eventos.append(ev)
    return eventos


def _derivar_estado(
    ficha: dict[str, Any],
    eventos: list[dict[str, Any]],
    *,
    agora: datetime | None = None,
) -> dict[str, Any]:
    instante = agora or datetime.now(UTC)
    ultimo = eventos[-1] if eventos else None
    ultimo_fim = next((ev for ev in reversed(eventos) if ev.get("tipo") == "fim"), None)

    estado: str | None
    if ficha.get("retirada_em"):
        estado = None
    elif ultimo_fim is not None and ultimo_fim.get("exit_code") not in (0, None):
        estado = "caida"
    else:
        slo = ficha.get("slo_janela_max")
        estourou = False
        if isinstance(slo, str) and slo:
            ref_ts = _parse_ts(ultimo_fim.get("ts")) if ultimo_fim else _parse_ts(ficha.get("declarada_em"))
            if ref_ts is not None:
                try:
                    estourou = (instante - ref_ts) > timedelta(seconds=units.duracao_segundos(slo))
                except ValueError:
                    estourou = False
        if estourou:
            estado = "caida"
        elif ultimo_fim is None:
            estado = "planejada"
        else:
            estado = "viva"

    ultimo_evento = (
        {
            "ts": ultimo.get("ts"),
            "tipo": ultimo.get("tipo"),
            "exit_code": ultimo.get("exit_code"),
            "sha": ultimo.get("sha"),
        }
        if ultimo is not None
        else None
    )
    return {
        "id": ficha["id"],
        "slug": ficha["slug"],
        "ciclo": "retirada" if ficha.get("retirada_em") else "ativa",
        "roda_tipo": ficha["roda_tipo"],
        "roda_ref": ficha["roda_ref"],
        "roda_args": list(ficha.get("roda_args") or []),
        "trigger_tipo": ficha["trigger_tipo"],
        "trigger_arg": ficha.get("trigger_arg"),
        "dono": ficha["dono"],
        "slo_janela_max": ficha.get("slo_janela_max"),
        "declarada_por": ficha.get("declarada_por"),
        "declarada_em": ficha.get("declarada_em"),
        "retirada_em": ficha.get("retirada_em"),
        "estado": estado,
        "rodando": bool(ultimo is not None and ultimo.get("tipo") == "inicio"),
        "ultimo_evento": ultimo_evento,
    }


def _slo_normalizado(valor: object) -> int | None:
    if not isinstance(valor, str) or not valor.strip():
        return None
    try:
        return units.duracao_segundos(valor)
    except ValueError:
        return None


def _diferencas(atual: dict[str, Any], nova: dict[str, Any]) -> list[str]:
    diffs: list[str] = []
    for campo in _CAMPOS_COMPARADOS:
        if campo == "slo_janela_max":
            if _slo_normalizado(atual.get(campo)) != _slo_normalizado(nova.get(campo)):
                diffs.append(campo)
        elif atual.get(campo) != nova.get(campo):
            diffs.append(campo)
    return diffs


def ler(slug: str, *, raiz: Path | None = None) -> dict[str, Any] | None:
    """Lê a declaração ativa de `slug` com estado derivado dos eventos, ou `None`."""
    _validar_slug(slug)
    base = dir_registro(raiz)
    arq = base / "declaracoes" / f"{slug}.json"
    if not arq.exists():
        if base.exists() and not base.is_dir():
            raise ErroRegistro(3, f"registro de rotinas ({base}): caminho não é diretório")
        return None
    ficha = _ler_json(arq)
    eventos = _ler_eventos(base, slug, str(ficha.get("id") or ""))
    return _derivar_estado(ficha, eventos)


def listar(*, estado: str | None = None, raiz: Path | None = None) -> list[dict[str, Any]]:
    """Lista declarações ativas de rotina com estado derivado, filtrando por `estado` se informado."""
    if estado is not None and estado not in ESTADOS_VALIDOS:
        raise ErroRegistro(2, f"estado inválido: {estado!r} (use viva, caida ou planejada)")
    base = dir_registro(raiz)
    if base.exists() and not base.is_dir():
        raise ErroRegistro(3, f"registro de rotinas ({base}): caminho não é diretório")
    pasta = base / "declaracoes"
    if not pasta.exists():
        return []
    if not pasta.is_dir():
        raise ErroRegistro(3, f"registro de rotinas ({pasta}): caminho não é diretório")
    try:
        arquivos = sorted(p for p in pasta.iterdir() if p.suffix == ".json" and not p.name.startswith("."))
    except OSError as exc:
        raise ErroRegistro(3, f"registro de rotinas ({pasta}): falha ao listar ({exc})") from None
    itens: list[dict[str, Any]] = []
    agora = datetime.now(UTC)
    for arq in arquivos:
        ficha = _ler_json(arq)
        slug = str(ficha.get("slug") or arq.stem)
        eventos = _ler_eventos(base, slug, str(ficha.get("id") or ""))
        proj = _derivar_estado(ficha, eventos, agora=agora)
        if estado is None or proj["estado"] == estado:
            itens.append(proj)
    itens.sort(key=lambda item: (str(item.get("slug") or ""), str(item.get("id") or "")))
    return itens


def declarar(slug: str, corpo: dict[str, Any], *, raiz: Path | None = None) -> tuple[bool, dict[str, Any]]:
    """Cria declaração ativa ou confirma idempotência; diverge com `DeclaracaoDivergente`."""
    _validar_slug(slug)
    base = dir_registro(raiz)
    nova = {
        "roda_tipo": str(corpo["roda_tipo"]),
        "roda_ref": str(corpo["roda_ref"]),
        "roda_args": [str(a) for a in (corpo.get("roda_args") or [])],
        "trigger_tipo": str(corpo["trigger_tipo"]),
        "trigger_arg": corpo.get("trigger_arg"),
        "dono": str(corpo["dono"]),
        "slo_janela_max": corpo.get("slo_janela_max"),
    }
    with _trava_registro(base):
        arq = base / "declaracoes" / f"{slug}.json"
        if arq.exists():
            atual = _ler_json(arq)
            diffs = _diferencas(atual, nova)
            if diffs:
                detalhes = "; ".join(f"{c} (ficha {atual.get(c)!r}, pedido {nova.get(c)!r})" for c in diffs)
                raise DeclaracaoDivergente(
                    f"rotina '{slug}' já declarada com outra declaração; difere em: {detalhes} — "
                    f"mudar é retirar e criar de novo (ops retirar fichario rotina:{slug})"
                )
            eventos = _ler_eventos(base, slug, str(atual.get("id") or ""))
            return False, _derivar_estado(atual, eventos)

        ficha = {
            "id": str(uuid.uuid4()),
            "slug": slug,
            "ciclo": "ativa",
            **nova,
            "declarada_por": str(corpo["autor"]),
            "declarada_em": datetime.now(UTC).isoformat(),
            "retirada_em": None,
        }
        _escrever_atomico(arq, json.dumps(ficha, ensure_ascii=False, indent=2) + "\n")
        return True, _derivar_estado(ficha, [])


def retirar(slug: str, autor: str, *, raiz: Path | None = None) -> str:
    """Retira a declaração ativa mantendo histórico; devolve `retirada`, `ja_retirada` ou `nunca_declarada`."""
    _validar_slug(slug)
    base = dir_registro(raiz)
    with _trava_registro(base):
        arq = base / "declaracoes" / f"{slug}.json"
        hist = base / "retiradas" / f"{slug}.jsonl"
        if not arq.exists():
            return "ja_retirada" if hist.exists() else "nunca_declarada"
        ficha = _ler_json(arq)
        ficha["ciclo"] = "retirada"
        ficha["retirada_em"] = datetime.now(UTC).isoformat()
        ficha["retirada_por"] = autor
        _acrescentar_jsonl(hist, ficha)
        try:
            arq.unlink()
        except OSError as exc:
            raise ErroRegistro(3, f"registro de rotinas ({arq}): falha ao remover declaração ({exc})") from None
        return "retirada"


def registrar_evento(dados: EventoExecucao, *, raiz: Path | None = None) -> dict[str, Any]:
    """Acrescenta um evento `inicio` ou `fim` no histórico da rotina."""
    _validar_slug(dados.slug)
    base = dir_registro(raiz)
    evento: dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "fonte": dados.slug,
        "automacao_id": dados.automacao_id,
        "ts": datetime.now(UTC).isoformat(),
        "tipo": dados.tipo,
        "exit_code": dados.exit_code,
        "unit": dados.unit,
        "verbo": dados.verbo,
        "sessao_id": dados.sessao_id,
        "ordem_id": dados.ordem_id,
        "sha": dados.sha,
        "ator": dados.ator,
        "mensagem": dados.mensagem[:500] if isinstance(dados.mensagem, str) and dados.mensagem else None,
    }
    with _trava_registro(base):
        _acrescentar_jsonl(base / "eventos" / f"{dados.slug}.jsonl", evento)
    return evento
