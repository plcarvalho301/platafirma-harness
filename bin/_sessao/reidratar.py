"""bin/_sessao/reidratar.py — grava e consulta o histórico durável de sessões no banco de
eventos (`eventos-api`, rotas `/eventos/sessoes`), e reidrata `sessao:{id}` no Valkey
quando a chave efêmera some do msg-mem.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

TTL_SESSAO_S = 172800  # 48h — mesma constante de bin/sessao e porta/sessao_mem.py
EVENTOS_API_URL_PADRAO = "http://127.0.0.1:8111"
TIPO_SESSAO_TRANSICAO = "acesso.transicao.servico:verbos:seguranca"
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _eventos_url(eventos_url: str | None = None) -> str:
    base = (eventos_url or os.environ.get("EVENTOS_API_URL") or EVENTOS_API_URL_PADRAO).strip()
    return base.rstrip("/")


def _iso_utc(ts: datetime) -> str:
    dt = ts.astimezone(timezone.utc)
    spec = "seconds" if dt.microsecond == 0 else "milliseconds" if dt.microsecond % 1000 == 0 else "microseconds"
    return dt.isoformat(timespec=spec).replace("+00:00", "Z")


def _parse_ts(valor: str | datetime | None) -> datetime:
    if isinstance(valor, datetime):
        return valor if valor.tzinfo is not None else valor.replace(tzinfo=timezone.utc)
    if isinstance(valor, str) and valor.strip():
        texto = valor.strip()
        if texto.endswith("Z"):
            texto = texto[:-1] + "+00:00"
        dt = datetime.fromisoformat(texto)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def uuid_v7_para_ts(ts: datetime, semente: str | None = None) -> str:
    """Constrói um UUID v7 cujo timestamp de 48 bits coincide com o milissegundo de `ts`."""
    ms = int((ts.astimezone(timezone.utc) - _EPOCH) // timedelta(milliseconds=1))
    if semente is not None:
        digest = hashlib.sha256(semente.encode("utf-8")).digest()
        rand_a = int.from_bytes(digest[:2], "big") & 0x0FFF
        rand_b = int.from_bytes(digest[2:10], "big") & ((1 << 62) - 1)
    else:
        rand_a = secrets.randbits(12)
        rand_b = secrets.randbits(62)
    valor = ((ms & 0xFFFFFFFFFFFF) << 80) | (0x7 << 76) | (rand_a << 64) | (0x2 << 62) | rand_b
    return str(uuid.UUID(int=valor))


def evento_abertura(
    sid: str,
    cadeira: str,
    *,
    chapeu: str | None = None,
    superficie: str = "desconhecida",
    sujeito: str | None = None,
    ordem_id: str | None = None,
    aberta_em: str | datetime | None = None,
) -> dict[str, Any]:
    """Monta o evento imutável de abertura de sessão no molde comum de negocio.evento."""
    ts = _parse_ts(aberta_em)
    origem = f"sessao:abertura:{sid}"
    payload = {
        "ato": "abrir",
        "de": None,
        "para": "aberta",
        "sessao_id": sid,
        "cadeira": cadeira,
        "chapeu": chapeu or None,
        "superficie": superficie or "desconhecida",
        "sujeito": sujeito or None,
        "ordem_id": ordem_id or None,
    }
    return {
        "evento_id": uuid_v7_para_ts(ts, origem),
        "ts": _iso_utc(ts),
        "tipo": TIPO_SESSAO_TRANSICAO,
        "classe": "transicao",
        "schema_v": 1,
        "origem": origem,
        "quem": f"cadeira:{cadeira}",
        "superficie": superficie or "desconhecida",
        "sobre": f"sessao:{sid}",
        "correlacao": sid,
        "payload": payload,
    }


def evento_encerramento(
    sid: str,
    *,
    cadeira: str | None = None,
    superficie: str | None = None,
    encerrada_em: str | datetime | None = None,
) -> dict[str, Any]:
    """Monta o evento imutável de encerramento de sessão no molde comum de negocio.evento."""
    ts = _parse_ts(encerrada_em)
    origem = f"sessao:encerramento:{sid}"
    quem = f"cadeira:{cadeira}" if cadeira else "servico:verbos:seguranca"
    return {
        "evento_id": uuid_v7_para_ts(ts, origem),
        "ts": _iso_utc(ts),
        "tipo": TIPO_SESSAO_TRANSICAO,
        "classe": "transicao",
        "schema_v": 1,
        "origem": origem,
        "quem": quem,
        "superficie": superficie or "desconhecida",
        "sobre": f"sessao:{sid}",
        "correlacao": sid,
        "payload": {
            "ato": "encerrar",
            "de": "aberta",
            "para": "encerrada",
            "sessao_id": sid,
        },
    }


def _token_eventos(roda=None) -> tuple[str | None, str | None]:
    direto = (os.environ.get("EVENTOS_NEGOCIO_TOKEN") or "").strip()
    if direto:
        return direto, None
    inst = Path((os.environ.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa").strip())
    arq = inst / "segredos" / "eventos" / "EVENTOS_NEGOCIO_TOKEN"
    try:
        if arq.is_file():
            tok = arq.read_text(encoding="utf-8").strip()
            if tok:
                return tok, None
    except OSError:
        pass
    if callable(roda):
        rc, out, err = roda(["seg", "segredo", "ler", "eventos/EVENTOS_NEGOCIO_TOKEN"], timeout=10)
        if rc == 0 and out.strip():
            return out.strip(), None
        return None, f"seg segredo ler eventos/EVENTOS_NEGOCIO_TOKEN: {(err or out).strip()[:120] or f'exit {rc}'}"
    return None, "EVENTOS_NEGOCIO_TOKEN ausente"


def gravar_eventos_sessao(
    eventos: list[dict[str, Any]],
    roda=None,
    *,
    eventos_url: str | None = None,
    timeout: float = 5.0,
) -> tuple[dict[str, Any] | None, str | None, int]:
    """Envia lote de eventos de sessão para POST /eventos/sessoes.

    Devolve `(corpo_json, motivo_erro, status_http)`. Status 0 indica falha de transporte/credencial.
    """
    if not eventos:
        return {"familia": "sessao", "inseridos": [], "existentes": []}, None, 200
    token, motivo = _token_eventos(roda)
    if not token:
        return None, motivo, 0
    url = f"{_eventos_url(eventos_url)}/eventos/sessoes"
    corpo = json.dumps({"eventos": eventos}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=corpo,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8")), None, int(resp.status)
    except urllib.error.HTTPError as exc:
        try:
            detalhe = exc.read().decode("utf-8", errors="replace")[:240]
        except Exception:  # noqa: BLE001
            detalhe = str(exc)
        return None, f"eventos-api HTTP {exc.code}: {detalhe}", int(exc.code)
    except Exception as exc:  # noqa: BLE001
        return None, f"eventos-api indisponivel ({type(exc).__name__})", 0


def consultar_sessao(
    sid: str,
    *,
    eventos_url: str | None = None,
    timeout: float = 3.0,
) -> dict[str, Any] | None:
    """Consulta uma sessão consolidada via GET /eventos/sessoes/{sid}."""
    url = f"{_eventos_url(eventos_url)}/eventos/sessoes/{urllib.parse.quote(sid, safe='')}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            dados = json.loads(resp.read().decode("utf-8"))
            return dados if isinstance(dados, dict) else None
    except Exception:  # noqa: BLE001
        return None


def consultar_sessoes(
    sids: list[str],
    *,
    eventos_url: str | None = None,
    timeout: float = 5.0,
) -> list[dict[str, Any]]:
    """Consulta sessões consolidadas em lotes via GET /eventos/sessoes?sessao_id=..."""
    resultado: list[dict[str, Any]] = []
    base = _eventos_url(eventos_url)
    for i in range(0, len(sids), 200):
        bloco = sids[i:i + 200]
        qs = urllib.parse.urlencode({"sessao_id": ",".join(bloco)})
        req = urllib.request.Request(f"{base}/eventos/sessoes?{qs}", headers={"Accept": "application/json"}, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            dados = json.loads(resp.read().decode("utf-8"))
            if isinstance(dados, dict) and isinstance(dados.get("sessoes"), list):
                resultado.extend(dados["sessoes"])
    return resultado


def _serializar_hash(campos: dict[str, Any]) -> dict[str, str]:
    saida: dict[str, str] = {}
    for k, v in campos.items():
        if v is None:
            continue
        if isinstance(v, bool):
            saida[str(k)] = "true" if v else "false"
        elif isinstance(v, (dict, list)):
            saida[str(k)] = json.dumps(v, ensure_ascii=False)
        else:
            saida[str(k)] = str(v)
    return saida


def reidratar(
    sid: str,
    rc_mem,
    roda=None,
    pg_porta: str = "5437",
    ttl_padrao: int = TTL_SESSAO_S,
    eventos_url: str | None = None,
) -> dict | None:
    """`sessao:{sid}` ausente do msg-mem: reidrata a partir do banco de eventos (eventos-api).

    Grava `sessao:{sid}` como hash (`HSET` + `EXPIRE`) com o TTL restante.
    """
    _ = (roda, pg_porta)
    reg = consultar_sessao(sid, eventos_url=eventos_url)
    if reg is None:
        return None
    if reg.get("encerrada_em"):
        return None
    aberta_raw = reg.get("aberta_em")
    if not aberta_raw:
        return None
    try:
        aberta_em = _parse_ts(aberta_raw)
    except ValueError:
        return None
    restante = int(ttl_padrao - (datetime.now(timezone.utc) - aberta_em).total_seconds())
    if restante <= 0:
        return None
    ch: dict[str, Any] = {
        "cadeira": reg.get("cadeira"),
        "chapeu": reg.get("chapeu"),
        "superficie": reg.get("superficie") or "desconhecida",
        "canonizada": True,
        "autorizada_por": "reidratada",
        "ordem_id": reg.get("ordem_id") or "-",
        "aberto_em": aberta_em.isoformat(),
        "origem": "reidratada",
    }
    if reg.get("sujeito"):
        ch["sujeito"] = reg["sujeito"]
    chave = f"sessao:{sid}"
    try:
        mapping = _serializar_hash(ch)
        if mapping:
            rc_mem.hset(chave, mapping=mapping)
            rc_mem.expire(chave, restante)
    except Exception:  # noqa: BLE001 — msg-mem mudo no regravar: devolve mesmo assim
        pass
    return ch


def encerrada_em_duravel(
    sid: str,
    roda=None,
    pg_porta: str = "5437",
    eventos_url: str | None = None,
) -> str | None:
    """Devolve o ISO de `encerrada_em` no banco de eventos quando a sessão foi encerrada."""
    _ = (roda, pg_porta)
    reg = consultar_sessao(sid, eventos_url=eventos_url)
    if not reg or not reg.get("encerrada_em"):
        return None
    return str(reg["encerrada_em"])


def reidratar_via_verbo(sid: str, bin_sessao: str, env: dict, timeout: int = 10) -> dict | None:
    """Mesma reidratação de `reidratar()` acima, pelo verbo `sessao ver --json`."""
    try:
        proc = subprocess.run(
            [bin_sessao, "ver", sid, "--json"],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        if proc.returncode != 0:
            return None
        d = json.loads(proc.stdout)
        return d if isinstance(d, dict) else None
    except Exception:  # noqa: BLE001 — reidratar nunca pode travar quem chamou
        return None
