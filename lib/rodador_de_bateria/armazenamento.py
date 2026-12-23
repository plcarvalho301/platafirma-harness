"""Armazenamento atômico das execuções de bateria em var/bateria da instância."""
from __future__ import annotations

import json
import os
import re
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import raizes

from . import ErroEntrada, RegistroExecucao

_RE_ID_RODADA = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")


def agora_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def raiz_bateria(base_dir: Path | None = None) -> Path:
    """Diretório raiz onde as rodadas moram: <instancia>/var/bateria."""
    if base_dir is not None:
        return base_dir
    return raizes.instancia() / "var" / "bateria"


def _gravar_json_atomico(destino: Path, payload: dict[str, Any]) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    dados = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, tmp_nome = tempfile.mkstemp(dir=str(destino.parent), prefix=f".{destino.stem}.")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(dados)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_nome, destino)
    except Exception:
        try:
            os.unlink(tmp_nome)
        except OSError:
            pass
        raise


def _ler_json(caminho: Path) -> dict[str, Any] | None:
    if not caminho.is_file():
        return None
    try:
        lido = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return lido if isinstance(lido, dict) else None


def gerar_id_rodada() -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{ts}-{uuid.uuid4().hex[:6]}"


def _validar_id_rodada(rodada_id: str) -> str:
    limpo = rodada_id.strip()
    if not _RE_ID_RODADA.fullmatch(limpo):
        raise ErroEntrada("rodada-id-invalido", f"identificador de rodada inválido: {rodada_id!r}")
    return limpo


def _listar_rodadas_da_bateria(pasta_bateria: Path, leitor: str) -> list[tuple[str, Path, dict[str, Any]]]:
    if not pasta_bateria.is_dir():
        return []
    achadas: list[tuple[str, Path, dict[str, Any]]] = []
    for sub in sorted(pasta_bateria.iterdir(), reverse=True):
        if not sub.is_dir():
            continue
        meta = _ler_json(sub / "meta.json")
        if meta is None:
            continue
        if leitor and str(meta.get("leitor") or "") != leitor:
            continue
        achadas.append((sub.name, sub, meta))
    return achadas


def abrir_ou_retomar_rodada(
    bateria_slug: str,
    *,
    fonte: str,
    leitor: str,
    repeticoes: int,
    rodada_id: str | None = None,
    nova: bool = False,
    base_dir: Path | None = None,
) -> tuple[str, Path, dict[str, Any]]:
    """Retoma a rodada em aberto ou abre uma rodada nova sem reaproveitar respostas de outra."""
    pasta_bateria = raiz_bateria(base_dir) / bateria_slug
    pasta_bateria.mkdir(parents=True, exist_ok=True)

    if nova and rodada_id:
        rid = _validar_id_rodada(rodada_id)
        dir_rod = pasta_bateria / rid
        if (dir_rod / "meta.json").exists():
            raise ErroEntrada(
                "rodada-ja-existe",
                f"rodada '{rid}' já existe em {bateria_slug}; escolha outro id ou omita --nova",
            )
    elif nova:
        rid = gerar_id_rodada()
        dir_rod = pasta_bateria / rid
    elif rodada_id:
        rid = _validar_id_rodada(rodada_id)
        dir_rod = pasta_bateria / rid
        meta_ex = _ler_json(dir_rod / "meta.json")
        if meta_ex is not None:
            leitor_ex = str(meta_ex.get("leitor") or "")
            if leitor_ex and leitor_ex != leitor:
                raise ErroEntrada(
                    "rodada-leitor-divergente",
                    f"rodada '{rid}' pertence ao leitor '{leitor_ex}', e não '{leitor}'",
                )
            return rid, dir_rod, meta_ex
    else:
        for rid_ex, dir_ex, meta_ex in _listar_rodadas_da_bateria(pasta_bateria, leitor):
            if meta_ex.get("aberta", True):
                return rid_ex, dir_ex, meta_ex
        rid = gerar_id_rodada()
        dir_rod = pasta_bateria / rid

    meta: dict[str, Any] = {
        "bateria": bateria_slug,
        "rodada_id": rid,
        "fonte": fonte,
        "leitor": leitor,
        "repeticoes": repeticoes,
        "aberta": True,
        "criada_em": agora_utc_iso(),
        "atualizada_em": agora_utc_iso(),
        "abertura_direta": None,
    }
    (dir_rod / "execucoes").mkdir(parents=True, exist_ok=True)
    _gravar_json_atomico(dir_rod / "meta.json", meta)
    return rid, dir_rod, meta


def localizar_rodada_para_placar(
    bateria_slug: str,
    *,
    leitor: str,
    rodada_id: str | None = None,
    base_dir: Path | None = None,
) -> tuple[str, Path, dict[str, Any]]:
    """Localiza a rodada pedida ou a mais recente do leitor informado para leitura de placar."""
    pasta_bateria = raiz_bateria(base_dir) / bateria_slug
    if rodada_id:
        rid = _validar_id_rodada(rodada_id)
        dir_rod = pasta_bateria / rid
        meta = _ler_json(dir_rod / "meta.json")
        if meta is None:
            raise ErroEntrada("rodada-inexistente", f"rodada '{rid}' não encontrada em {bateria_slug}")
        return rid, dir_rod, meta
    existentes = _listar_rodadas_da_bateria(pasta_bateria, leitor)
    if not existentes:
        raise ErroEntrada(
            "rodada-inexistente",
            f"nenhuma rodada encontrada para bateria '{bateria_slug}' e leitor '{leitor or 'qualquer'}'",
        )
    return existentes[0]


def salvar_meta(dir_rodada: Path, meta: dict[str, Any]) -> None:
    atualizado = dict(meta)
    atualizado["atualizada_em"] = agora_utc_iso()
    _gravar_json_atomico(dir_rodada / "meta.json", atualizado)


def _caminho_execucao(dir_rodada: Path, caso_id: str, repeticao: int) -> Path:
    return dir_rodada / "execucoes" / f"{caso_id}__r{repeticao}.json"


def salvar_execucao(dir_rodada: Path, registro: RegistroExecucao) -> Path:
    destino = _caminho_execucao(dir_rodada, registro.caso_id, registro.repeticao)
    _gravar_json_atomico(destino, registro.como_dict())
    return destino


def carregar_execucoes(dir_rodada: Path) -> dict[tuple[str, int], RegistroExecucao]:
    pasta = dir_rodada / "execucoes"
    if not pasta.is_dir():
        return {}
    mapa: dict[tuple[str, int], RegistroExecucao] = {}
    for arq in sorted(pasta.glob("*.json")):
        dados = _ler_json(arq)
        if dados is None:
            continue
        reg = RegistroExecucao.de_dict(dados)
        if reg.caso_id and reg.repeticao >= 1:
            mapa[(reg.caso_id, reg.repeticao)] = reg
    return mapa
