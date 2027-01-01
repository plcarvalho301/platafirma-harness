"""Carregador dinâmico de `biblioteca:meta-motor` em `platafirma-motor` para `stack:verbos`.

Carrega `meta-motor/meta_motor/__init__.py` pelo caminho da release sem import estático entre
repositórios e sem alterar `sys.path`, remove o prefixo de `sys.modules` no `finally`, confere o
protocolo público e a versão maior 1 de `VERSAO_CONTRATO` e mantém a referência em cache de processo.
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import raizes

VERSAO_MAIOR_CONTRATO = 1
_PREFIXO_MODULO = "_pf_harness_meta_motor"
_CAMINHO_RELEASE_PADRAO = Path(
    "/opt/platafirma/current/motor/meta-motor/meta_motor/__init__.py"
)
_REL_PACOTE = Path("meta-motor") / "meta_motor" / "__init__.py"


@runtime_checkable
class BibliotecaMetaMotorProtocol(Protocol):
    """Superfície pública exigida de `biblioteca:meta-motor`."""

    VERSAO_CONTRATO: str
    Pedido: type[Any]
    Resultado: type[Any]
    ler_fala: Callable[..., Any]


@dataclass(frozen=True, slots=True)
class MetaMotorCarregado:
    """Instância imutável da biblioteca carregada em memória."""

    caminho: Path
    versao_contrato: str
    revisao: str
    Pedido: type[Any]
    Resultado: type[Any]
    ler_fala: Callable[..., Any]


_CACHE_LOCK = threading.Lock()
_CACHE_BIBLIOTECA: dict[str, MetaMotorCarregado] = {}


def _candidatos_meta_motor(motor_dir: Path | str | None = None) -> list[Path]:
    cands: list[Path] = []
    if motor_dir is not None:
        cands.append(Path(motor_dir) / _REL_PACOTE)
    env_motor = (os.environ.get("PF_MOTOR_DIR") or "").strip()
    if env_motor:
        cands.append(Path(env_motor) / _REL_PACOTE)
    cands.append(raizes.release() / "motor" / _REL_PACOTE)
    cands.append(_CAMINHO_RELEASE_PADRAO)
    aqui = Path(__file__).resolve()
    for pai in aqui.parents[:4]:
        cands.append(pai / "platafirma-motor" / _REL_PACOTE)
    return cands


def _localizar_pacote(motor_dir: Path | str | None = None) -> Path:
    for cand in _candidatos_meta_motor(motor_dir):
        if cand.is_file():
            return cand.resolve()
    raise FileNotFoundError(
        "biblioteca 'meta-motor/meta_motor/__init__.py' não encontrada na árvore do motor"
    )


def _limpar_prefixo_sys_modules(prefixo: str) -> None:
    alvo = f"{prefixo}."
    for nome in [k for k in list(sys.modules) if k == prefixo or k.startswith(alvo)]:
        sys.modules.pop(nome, None)


def _validar_versao_contrato(versao: Any, caminho: Path) -> str:
    if not isinstance(versao, str) or not versao.strip():
        raise RuntimeError(f"biblioteca meta-motor em '{caminho}' sem VERSAO_CONTRATO válida")
    limpa = versao.strip()
    partes = limpa.split(".")
    if len(partes) != 3 or not all(p.isdigit() for p in partes):
        raise RuntimeError(f"VERSAO_CONTRATO inválida em '{caminho}': {limpa!r}")
    if int(partes[0]) != VERSAO_MAIOR_CONTRATO:
        raise RuntimeError(
            f"VERSAO_CONTRATO incompatível em '{caminho}': esperado "
            f"{VERSAO_MAIOR_CONTRATO}.x.x, obtido {limpa!r}"
        )
    return limpa


def _validar_contrato_modulo(modulo: Any, caminho: Path) -> str:
    if not isinstance(modulo, BibliotecaMetaMotorProtocol):
        raise RuntimeError(
            f"biblioteca meta-motor em '{caminho}' não cumpre o protocolo público "
            "(VERSAO_CONTRATO, Pedido, Resultado, ler_fala)"
        )
    if not isinstance(modulo.Pedido, type) or not isinstance(modulo.Resultado, type):
        raise RuntimeError(f"Pedido ou Resultado inválido em '{caminho}'")
    if not callable(modulo.ler_fala):
        raise RuntimeError(f"ler_fala não chamável em '{caminho}'")
    return _validar_versao_contrato(modulo.VERSAO_CONTRATO, caminho)


def _calcular_revisao(pacote_dir: Path, versao_contrato: str) -> str:
    h = hashlib.sha256()
    for arq in sorted(pacote_dir.glob("*.py")):
        if arq.is_file():
            h.update(arq.name.encode("utf-8"))
            h.update(b"\0")
            h.update(arq.read_bytes())
            h.update(b"\0")
    return f"{versao_contrato}-{h.hexdigest()[:12]}"


def _carregar_pacote_dinamico(init_path: Path) -> MetaMotorCarregado:
    pacote_dir = init_path.parent
    spec = importlib.util.spec_from_file_location(
        _PREFIXO_MODULO,
        str(init_path),
        submodule_search_locations=[str(pacote_dir)],
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"não foi possível criar especificação de pacote para '{init_path}'")
    modulo = importlib.util.module_from_spec(spec)
    _limpar_prefixo_sys_modules(_PREFIXO_MODULO)
    sys.modules[_PREFIXO_MODULO] = modulo
    try:
        spec.loader.exec_module(modulo)
    except BaseException as exc:
        if isinstance(exc, RuntimeError):
            raise
        raise RuntimeError(f"falha ao carregar biblioteca meta-motor em '{init_path}': {exc}") from exc
    finally:
        _limpar_prefixo_sys_modules(_PREFIXO_MODULO)

    versao = _validar_contrato_modulo(modulo, init_path)
    revisao = _calcular_revisao(pacote_dir, versao)
    return MetaMotorCarregado(
        caminho=init_path,
        versao_contrato=versao,
        revisao=revisao,
        Pedido=modulo.Pedido,
        Resultado=modulo.Resultado,
        ler_fala=modulo.ler_fala,
    )


def carregar_meta_motor(motor_dir: Path | str | None = None) -> MetaMotorCarregado:
    """Carrega `biblioteca:meta-motor` em memória e devolve instância imutável em cache."""
    init_path = _localizar_pacote(motor_dir)
    chave = str(init_path)
    with _CACHE_LOCK:
        cached = _CACHE_BIBLIOTECA.get(chave)
        if cached is not None:
            return cached
        carregado = _carregar_pacote_dinamico(init_path)
        _CACHE_BIBLIOTECA[chave] = carregado
        return carregado


def limpar_cache_meta_motor() -> None:
    """Limpa o cache de processo do carregador dinâmico."""
    with _CACHE_LOCK:
        _CACHE_BIBLIOTECA.clear()
