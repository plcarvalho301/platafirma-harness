"""Memória de sessão na lousa (Valkey msg-mem): `sessao:<id>`, `roteiro` e `sessao` sob prazo único de 48 h.

Duas implementações com o mesmo protocolo `MemoriaSessao`:

  Valkey       fala com o Valkey pelo protocolo da lousa (`lib/cliente_io/lousa.py`), sem biblioteca de cliente
  Fixtura      lê e grava um JSON sob `fcntl.flock(<caminho>.lock)` e gravação atômica (`PF_VALKEY_FIXTURE`)

`apagar` remove apenas as chaves da sessão (`sessao:<id>`, `lousa:{<id>}:roteiro`, `lousa:{<id>}:sessao` e
chaves legadas da sessão) e nunca toca em `lousa:trabalho:*` nem em rascunhos de card.
`Fora` sobe quando a memória não responde: quem conta diz «não consegui olhar», e não zero.
"""

from __future__ import annotations

import fcntl
import json
import os
import sys
import tempfile
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

_LIB = Path(__file__).resolve().parents[1]
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

from cliente_io.lousa import Fora, Lousa, TipoIncompativel

PRAZO_SESSAO_S = 172800  # 48 horas (regra 4596.r52)

__all__ = [
    "PRAZO_SESSAO_S",
    "Fixtura",
    "Fora",
    "MemoriaSessao",
    "TipoIncompativel",
    "Valkey",
    "chave_da_sessao",
    "chave_roteiro",
    "chave_secao_sessao",
    "memoria_do_ambiente",
]


def _agora_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def chave_da_sessao(sessao_id: str) -> str:
    """Chave principal de existência da sessão na memória de trabalho."""
    return f"sessao:{sessao_id}"


def chave_roteiro(sessao_id: str) -> str:
    """Chave da seção `roteiro` isolada por sessão na lousa."""
    return f"lousa:{{{sessao_id}}}:roteiro"


def chave_secao_sessao(sessao_id: str) -> str:
    """Chave da seção `sessao` isolada por sessão na lousa."""
    return f"lousa:{{{sessao_id}}}:sessao"


def _chaves_legadas_da_sessao(sessao_id: str) -> tuple[str, ...]:
    return (
        f"lousa:{{{sessao_id}}}:postura",
        f"lousa:{{{sessao_id}}}:ritual",
        f"lousa:{{{sessao_id}}}:cenario",
    )


def _chaves_para_apagar(sessao_id: str) -> tuple[str, ...]:
    return (
        chave_da_sessao(sessao_id),
        chave_roteiro(sessao_id),
        chave_secao_sessao(sessao_id),
        *_chaves_legadas_da_sessao(sessao_id),
    )


def _decodificar_json_mapa(bruto: Any) -> dict[str, Any]:
    if isinstance(bruto, Mapping):
        return dict(bruto)
    if not isinstance(bruto, (str, bytes)) or not bruto:
        return {}
    texto = bruto.decode("utf-8", "replace") if isinstance(bruto, bytes) else bruto
    try:
        carregado = json.loads(texto)
    except ValueError:
        return {}
    return dict(carregado) if isinstance(carregado, Mapping) else {}


def _serializar_campos_hash(mapa: Mapping[str, Any]) -> list[str]:
    """Converte mapa de sessão em pares `[campo, valor, ...]` compatíveis com `porta/sessao_mem.py` e `bin/sessao`."""
    pares: list[str] = []
    for chave, valor in mapa.items():
        if valor is None:
            continue
        if isinstance(valor, bool):
            texto = "true" if valor else "false"
        elif isinstance(valor, (dict, list)):
            texto = json.dumps(valor, ensure_ascii=False)
        else:
            texto = str(valor)
        pares.extend((str(chave), texto))
    return pares


def _decodificar_hash_mapa(plano: Any) -> dict[str, Any]:
    """Converte resposta plana de `HGETALL` (ou mapa) em dicionário de sessão."""
    if isinstance(plano, Mapping):
        return dict(plano)
    if not isinstance(plano, list) or not plano:
        return {}
    saida: dict[str, Any] = {}
    for campo, valor in zip(plano[0::2], plano[1::2], strict=False):
        chave = campo.decode("utf-8", "replace") if isinstance(campo, bytes) else str(campo)
        texto = valor.decode("utf-8", "replace") if isinstance(valor, bytes) else str(valor)
        if chave == "canonizada" and texto in ("true", "false"):
            saida[chave] = texto == "true"
            continue
        if texto.startswith(("{", "[")):
            try:
                saida[chave] = json.loads(texto)
                continue
            except ValueError:
                pass
        saida[chave] = texto
    return saida


def _montar_registros_abertura(
    sessao_id: str,
    roteiro: Mapping[str, Any],
    sessao: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    agora = _agora_iso()
    chapeu_raw = roteiro.get("chapeu")
    chapeu = str(chapeu_raw).strip() if isinstance(chapeu_raw, str) and chapeu_raw.strip() else None
    cadeira = str(roteiro.get("cadeira") or "").strip()
    roteiro_reg: dict[str, Any] = {
        "cadeira": cadeira,
        "chapeu": chapeu,
        "revisao": int(roteiro.get("revisao") or 1),
        "conteudo": str(roteiro.get("conteudo") or ""),
        "atualizado_em": str(roteiro.get("atualizado_em") or agora),
    }
    sessao_reg: dict[str, Any] = {
        "ordem_id": str(sessao.get("ordem_id") or ""),
        "superficie": str(sessao.get("superficie") or ""),
        "carimbo": sessao.get("carimbo"),
        "aberto_em": str(sessao.get("aberto_em") or agora),
    }
    sessao_base: dict[str, Any] = {
        "sessao_id": sessao_id,
        "cadeira": cadeira,
        "chapeu": chapeu,
        "ordem_id": sessao_reg["ordem_id"],
        "superficie": sessao_reg["superficie"],
        "aberto_em": sessao_reg["aberto_em"],
    }
    return sessao_base, roteiro_reg, sessao_reg


def _consolidar_sessao(
    sessao_id: str,
    sessao_base: Mapping[str, Any],
    roteiro_reg: Mapping[str, Any],
    sessao_reg: Mapping[str, Any],
) -> dict[str, Any]:
    cadeira = str(roteiro_reg.get("cadeira") or sessao_base.get("cadeira") or "").strip()
    chapeu = roteiro_reg.get("chapeu") if "chapeu" in roteiro_reg else sessao_base.get("chapeu")
    revisao = int(roteiro_reg.get("revisao") or 1)
    roteiro_out = {
        "cadeira": cadeira,
        "chapeu": chapeu,
        "revisao": revisao,
        "conteudo": str(roteiro_reg.get("conteudo") or ""),
        "atualizado_em": str(roteiro_reg.get("atualizado_em") or ""),
    }
    sessao_out = {
        "ordem_id": str(sessao_reg.get("ordem_id") or sessao_base.get("ordem_id") or ""),
        "superficie": str(sessao_reg.get("superficie") or sessao_base.get("superficie") or ""),
        "carimbo": sessao_reg.get("carimbo"),
        "aberto_em": str(sessao_reg.get("aberto_em") or sessao_base.get("aberto_em") or ""),
    }
    return {
        "sessao_id": sessao_id,
        "cadeira": cadeira,
        "chapeu": chapeu,
        "revisao_roteiro": revisao,
        "roteiro": roteiro_out,
        "sessao": sessao_out,
    }


@runtime_checkable
class MemoriaSessao(Protocol):
    """Protocolo tipado de leitura e escrita das seções de sessão na lousa."""

    def existe(self, sessao_id: str) -> bool: ...

    def gravar_abertura(
        self,
        sessao_id: str,
        *,
        roteiro: Mapping[str, Any],
        sessao: Mapping[str, Any],
    ) -> None: ...

    def ler_sessao(self, sessao_id: str) -> dict[str, Any] | None: ...

    def atualizar_roteiro(
        self,
        sessao_id: str,
        *,
        chapeu: str | None,
        conteudo_delta: str = "",
    ) -> dict[str, Any]: ...

    def apagar(self, sessao_id: str) -> bool: ...


class Valkey:
    """Persistência das chaves da sessão no Valkey msg-mem com prazo único de 48 horas."""

    def __init__(self, lousa: Lousa | None = None):
        self._lousa = lousa or Lousa()

    def existe(self, sessao_id: str) -> bool:
        return bool(self._lousa._manda([("EXISTS", chave_da_sessao(sessao_id))])[0])

    def gravar_abertura(
        self,
        sessao_id: str,
        *,
        roteiro: Mapping[str, Any],
        sessao: Mapping[str, Any],
    ) -> None:
        sessao_base, roteiro_reg, sessao_reg = _montar_registros_abertura(sessao_id, roteiro, sessao)
        ttl = str(PRAZO_SESSAO_S)
        chave_sessao = chave_da_sessao(sessao_id)
        pares = _serializar_campos_hash(sessao_base)
        comandos: list[tuple[object, ...]] = []
        if pares:
            comandos.append(("HSET", chave_sessao, *pares))
            comandos.append(("EXPIRE", chave_sessao, ttl))
        comandos.extend(
            [
                ("SET", chave_roteiro(sessao_id), json.dumps(roteiro_reg, ensure_ascii=False), "EX", ttl),
                ("SET", chave_secao_sessao(sessao_id), json.dumps(sessao_reg, ensure_ascii=False), "EX", ttl),
            ]
        )
        self._lousa._manda(comandos)

    def ler_sessao(self, sessao_id: str) -> dict[str, Any] | None:
        res = self._lousa._manda(
            [
                ("HGETALL", chave_da_sessao(sessao_id)),
                ("GET", chave_roteiro(sessao_id)),
                ("GET", chave_secao_sessao(sessao_id)),
            ]
        )
        sessao_base = _decodificar_hash_mapa(res[0])
        if not sessao_base and res[1] is None and res[2] is None:
            return None
        return _consolidar_sessao(
            sessao_id,
            sessao_base,
            _decodificar_json_mapa(res[1]),
            _decodificar_json_mapa(res[2]),
        )

    def atualizar_roteiro(
        self,
        sessao_id: str,
        *,
        chapeu: str | None,
        conteudo_delta: str = "",
    ) -> dict[str, Any]:
        atual = self.ler_sessao(sessao_id)
        if atual is None:
            raise KeyError(sessao_id)
        roteiro_atual = dict(atual["roteiro"])
        chapeu_anterior = roteiro_atual.get("chapeu")
        revisao_nova = int(roteiro_atual.get("revisao") or 1) + 1
        roteiro_atual["chapeu"] = chapeu
        roteiro_atual["revisao"] = revisao_nova
        roteiro_atual["atualizado_em"] = _agora_iso()
        if conteudo_delta:
            roteiro_atual["conteudo_chapeu"] = conteudo_delta
        sessao_base = {
            "sessao_id": sessao_id,
            "cadeira": atual["cadeira"],
            "chapeu": chapeu,
            "ordem_id": atual["sessao"].get("ordem_id", ""),
            "superficie": atual["sessao"].get("superficie", ""),
            "aberto_em": atual["sessao"].get("aberto_em", ""),
        }
        ttl = str(PRAZO_SESSAO_S)
        chave_sessao = chave_da_sessao(sessao_id)
        pares = _serializar_campos_hash(sessao_base)
        comandos: list[tuple[object, ...]] = []
        if pares:
            comandos.append(("HSET", chave_sessao, *pares))
        if chapeu is None:
            comandos.append(("HDEL", chave_sessao, "chapeu"))
        comandos.extend(
            [
                ("EXPIRE", chave_sessao, ttl),
                ("SET", chave_roteiro(sessao_id), json.dumps(roteiro_atual, ensure_ascii=False), "EX", ttl),
                ("EXPIRE", chave_secao_sessao(sessao_id), ttl),
            ]
        )
        self._lousa._manda(comandos)
        return {
            "chapeu_anterior": chapeu_anterior,
            "chapeu_efetivo": chapeu,
            "revisao_roteiro": revisao_nova,
        }

    def apagar(self, sessao_id: str) -> bool:
        removidas = self._lousa._manda([("DEL", *_chaves_para_apagar(sessao_id))])[0]
        return bool(removidas)


class Fixtura:
    """Fixtura JSON compatível com `LousaFixtura` usando `flock(<caminho>.lock)` e gravação atômica."""

    def __init__(self, caminho: str | Path):
        self.caminho = Path(caminho)

    def _ler(self) -> dict[str, Any]:
        try:
            dado = json.loads(self.caminho.read_text(encoding="utf-8"))
        except (OSError, ValueError) as erro:
            raise Fora(f"fixtura da memória ilegível: {erro}") from None
        if not isinstance(dado, dict):
            raise Fora("fixtura da memória fora de forma")
        if dado.get("fora"):
            raise Fora("memória de trabalho fora (fixtura)")
        return dado

    def _gravar(self, dado: dict[str, Any]) -> None:
        pasta = self.caminho.parent
        pasta.mkdir(parents=True, exist_ok=True)
        fd, tmp_nome = tempfile.mkstemp(prefix=".memoria-", suffix=".json", dir=str(pasta))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as arq:
                json.dump(dado, arq, ensure_ascii=False)
                arq.flush()
                os.fsync(arq.fileno())
            os.replace(tmp_nome, self.caminho)
        except OSError as erro:
            try:
                os.unlink(tmp_nome)
            except OSError:
                pass
            raise Fora(f"falha ao gravar fixtura da memória: {erro}") from None

    def _com_lock(self, acao: Callable[[dict[str, Any]], Any], *, criar_se_ausente: bool = False) -> Any:
        lock_path = self.caminho.with_suffix(self.caminho.suffix + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+", encoding="utf-8") as lk:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            try:
                dado = {} if (criar_se_ausente and not self.caminho.exists()) else self._ler()
                return acao(dado)
            finally:
                fcntl.flock(lk.fileno(), fcntl.LOCK_UN)

    def existe(self, sessao_id: str) -> bool:
        dado = self._ler()
        chaves = set(dado.get("chaves") or [])
        roteiros = dado.get("roteiros") if isinstance(dado.get("roteiros"), dict) else {}
        sessao_sec = dado.get("sessao_sec") if isinstance(dado.get("sessao_sec"), dict) else {}
        return (
            chave_da_sessao(sessao_id) in chaves
            or sessao_id in roteiros
            or sessao_id in sessao_sec
        )

    def gravar_abertura(
        self,
        sessao_id: str,
        *,
        roteiro: Mapping[str, Any],
        sessao: Mapping[str, Any],
    ) -> None:
        sessao_base, roteiro_reg, sessao_reg = _montar_registros_abertura(sessao_id, roteiro, sessao)
        roteiro_reg["prazo_s"] = PRAZO_SESSAO_S
        sessao_reg["prazo_s"] = PRAZO_SESSAO_S
        sessao_base["prazo_s"] = PRAZO_SESSAO_S

        def _acao(dado: dict[str, Any]) -> None:
            chaves = list(dado.get("chaves") or [])
            chave_s = chave_da_sessao(sessao_id)
            if chave_s not in chaves:
                chaves.append(chave_s)
            dado["chaves"] = chaves

            sessoes = dado.get("sessoes") if isinstance(dado.get("sessoes"), dict) else {}
            sessoes[sessao_id] = dict(sessao_base)
            dado["sessoes"] = sessoes

            roteiros = dado.get("roteiros") if isinstance(dado.get("roteiros"), dict) else {}
            roteiros[sessao_id] = dict(roteiro_reg)
            dado["roteiros"] = roteiros

            sessao_sec = dado.get("sessao_sec") if isinstance(dado.get("sessao_sec"), dict) else {}
            sessao_sec[sessao_id] = dict(sessao_reg)
            dado["sessao_sec"] = sessao_sec

            self._gravar(dado)

        self._com_lock(_acao, criar_se_ausente=True)

    def ler_sessao(self, sessao_id: str) -> dict[str, Any] | None:
        dado = self._ler()
        chaves = set(dado.get("chaves") or [])
        sessoes = dado.get("sessoes") if isinstance(dado.get("sessoes"), dict) else {}
        roteiros = dado.get("roteiros") if isinstance(dado.get("roteiros"), dict) else {}
        sessao_sec = dado.get("sessao_sec") if isinstance(dado.get("sessao_sec"), dict) else {}
        if (
            chave_da_sessao(sessao_id) not in chaves
            and sessao_id not in roteiros
            and sessao_id not in sessao_sec
        ):
            return None
        return _consolidar_sessao(
            sessao_id,
            _decodificar_json_mapa(sessoes.get(sessao_id)),
            _decodificar_json_mapa(roteiros.get(sessao_id)),
            _decodificar_json_mapa(sessao_sec.get(sessao_id)),
        )

    def atualizar_roteiro(
        self,
        sessao_id: str,
        *,
        chapeu: str | None,
        conteudo_delta: str = "",
    ) -> dict[str, Any]:
        def _acao(dado: dict[str, Any]) -> dict[str, Any]:
            chaves = set(dado.get("chaves") or [])
            sessoes = dado.get("sessoes") if isinstance(dado.get("sessoes"), dict) else {}
            roteiros = dado.get("roteiros") if isinstance(dado.get("roteiros"), dict) else {}
            sessao_sec = dado.get("sessao_sec") if isinstance(dado.get("sessao_sec"), dict) else {}
            if (
                chave_da_sessao(sessao_id) not in chaves
                and sessao_id not in roteiros
                and sessao_id not in sessao_sec
            ):
                raise KeyError(sessao_id)
            atual = _consolidar_sessao(
                sessao_id,
                _decodificar_json_mapa(sessoes.get(sessao_id)),
                _decodificar_json_mapa(roteiros.get(sessao_id)),
                _decodificar_json_mapa(sessao_sec.get(sessao_id)),
            )
            roteiro_novo = dict(atual["roteiro"])
            chapeu_anterior = roteiro_novo.get("chapeu")
            revisao_nova = int(roteiro_novo.get("revisao") or 1) + 1
            roteiro_novo["chapeu"] = chapeu
            roteiro_novo["revisao"] = revisao_nova
            roteiro_novo["atualizado_em"] = _agora_iso()
            roteiro_novo["prazo_s"] = PRAZO_SESSAO_S
            if conteudo_delta:
                roteiro_novo["conteudo_chapeu"] = conteudo_delta
            roteiros[sessao_id] = roteiro_novo
            dado["roteiros"] = roteiros

            sessao_mapa = _decodificar_json_mapa(sessoes.get(sessao_id))
            sessao_mapa["chapeu"] = chapeu
            sessao_mapa["prazo_s"] = PRAZO_SESSAO_S
            sessoes[sessao_id] = sessao_mapa
            dado["sessoes"] = sessoes

            if sessao_id in sessao_sec and isinstance(sessao_sec[sessao_id], dict):
                sessao_sec[sessao_id]["prazo_s"] = PRAZO_SESSAO_S
                dado["sessao_sec"] = sessao_sec

            self._gravar(dado)
            return {
                "chapeu_anterior": chapeu_anterior,
                "chapeu_efetivo": chapeu,
                "revisao_roteiro": revisao_nova,
            }

        return self._com_lock(_acao)

    def apagar(self, sessao_id: str) -> bool:
        alvos_chaves = set(_chaves_para_apagar(sessao_id))

        def _acao(dado: dict[str, Any]) -> bool:
            encontrou = False
            chaves_orig = list(dado.get("chaves") or [])
            chaves_novas = [c for c in chaves_orig if c not in alvos_chaves]
            if len(chaves_novas) != len(chaves_orig):
                encontrou = True
            dado["chaves"] = chaves_novas

            for secao in ("roteiros", "sessao_sec", "sessoes"):
                mapa = dado.get(secao)
                if isinstance(mapa, dict) and sessao_id in mapa:
                    del mapa[sessao_id]
                    encontrou = True

            if encontrou:
                self._gravar(dado)
            return encontrou

        return self._com_lock(_acao)


def memoria_do_ambiente() -> MemoriaSessao:
    """Devolve `Fixtura` quando `PF_VALKEY_FIXTURE` está definido, ou `Valkey`."""
    fixtura = (os.environ.get("PF_VALKEY_FIXTURE") or "").strip()
    return Fixtura(fixtura) if fixtura else Valkey()
