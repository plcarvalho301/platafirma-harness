"""Adaptador de mesa — leitura da prosa de slot no Valkey msg-mem.

O antigo banco de sessão (`sessao.mesa_item` e `sessao.caderno_entrada`) foi aposentado;
a mesa atual mora na lousa operada pelo verbo `expediente`, e este adaptador mantém
apenas a leitura da prosa de slot no Valkey `mem:<sufixo>:*`.
"""

from __future__ import annotations

import hashlib
import json
import os

from .._raizes import instancia
from ..envelope import Causa, Cobertura, Item, LinhaFonte, Procedencia, Versao, VersaoTipo
from ..fontes import Fonte
from .base import Adaptador, FonteIndisponivel, Resultado

HOST = os.environ.get("MEM_REDIS_HOST", "127.0.0.1")
PORTA = int(os.environ.get("MEM_REDIS_PORT", "6380"))  # msg-mem, não a malha


class AdaptadorMesa(Adaptador):
    fonte = Fonte.MESA
    tem_gold = False

    def __init__(self, sufixo: str | None = None, cliente=None, conexao_pg=None) -> None:
        self.sufixo = (sufixo or os.environ.get("PF_CADEIRA", "")).strip().lower()
        if self.sufixo.startswith(("claudinho-", "claudinha-")):
            self.sufixo = self.sufixo.split("-", 1)[1]
        self._cliente = cliente
        self._pg = conexao_pg

    def cliente(self):
        if self._cliente is not None:
            return self._cliente
        try:
            import redis
        except ImportError as exc:
            raise FonteIndisponivel(Causa.SEM_ROTA, "módulo `redis` ausente") from exc
        try:
            from lib.pegar_chave_do_armario import kwargs_redis_msg_mem  # noqa: PLC0415

            auth = kwargs_redis_msg_mem(instancia())
            self._cliente = redis.Redis(
                host=HOST,
                port=PORTA,
                decode_responses=True,
                socket_timeout=1,
                **auth,
            )
            self._cliente.ping()
        except Exception as exc:  # noqa: BLE001
            raise FonteIndisponivel(Causa.FORA_DO_AR, f"{HOST}:{PORTA}") from exc
        return self._cliente

    def pg(self):
        """Banco de sessão aposentado; devolve apenas conexão injetada quando houver."""
        return self._pg

    def _carimbo(self) -> str:
        return f"i:0/0 p:{self._carimbo_prosa()}"

    def _carimbo_prosa(self) -> str:
        try:
            rc = self.cliente()
            chaves = sorted(rc.keys(f"mem:{self.sufixo}:*"))
        except FonteIndisponivel:
            return "?"
        return hashlib.sha256("|".join(str(c) for c in chaves).encode()).hexdigest()[:12]

    def _busca(self, alvo: str, filtros: dict | None, k: int, texto: str) -> list[Item]:
        return self._prosa_filtrada(alvo, filtros, texto)[:k]

    def busca(
        self,
        alvo: str = "",
        filtros: dict | None = None,
        k: int = 8,
        texto: str = "secao",
    ) -> Resultado:
        if not self.sufixo:
            raise FonteIndisponivel(Causa.SEM_CONCESSAO, "mesa é privada da cadeira")
        itens = self._prosa_filtrada(alvo, filtros, texto)[:k]
        return Resultado(
            linha=LinhaFonte(
                fonte=self.fonte,
                cobertura=self.cobertura_com_item() if itens else Cobertura.VAZIA,
                carimbo=self._carimbo(),
                causa=None,
            ),
            itens=itens,
        )

    def _prosa_filtrada(self, alvo: str, filtros: dict | None, texto: str) -> list[Item]:
        """A prosa não tem categoria."""
        return [] if (filtros or {}).get("categoria") else self._prosa(alvo, texto)

    def _prosa(self, alvo: str, texto: str) -> list[Item]:
        rc = self.cliente()
        padrao = f"mem:{self.sufixo}:{alvo}" if alvo else f"mem:{self.sufixo}:*"
        itens = []
        for chave in sorted(rc.keys(padrao)):
            bruto = rc.get(chave)
            if bruto is None:
                continue
            try:
                corpo = json.loads(bruto).get("x", "")
            except (ValueError, AttributeError):
                corpo = bruto
            proc = Procedencia(
                fonte=Fonte.MESA,
                chave=chave,
                versao=Versao(
                    tipo=VersaoTipo.DIGEST,
                    valor=hashlib.sha256(str(bruto).encode()).hexdigest()[:12],
                ),
            )
            if texto == "nenhum":
                itens.append(Item(procedencia=proc, ref=chave))
            else:
                if texto == "trecho":
                    corpo = corpo[:800] + ("\n[…]" if len(corpo) > 800 else "")
                itens.append(Item(procedencia=proc, conteudo=corpo))
        return itens
