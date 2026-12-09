"""Cliente HTTP residual da Olaria mantido apenas para consumidores legados.

O verbo `casa` (`bin/_olaria/__main__.py`) não importa mais este módulo nem lê o
cofre da Olaria; toda a superfície de escrita e `gerar` passa pelo escritor único
(card #4914). Permanecem aqui apenas os métodos ainda consumidos fora do raio:
- `raciocinar` para `lib/verificador/executores/ontologia.py` (dt-2006);
- `criar`, `trocar`, `ensaiar` e `novo_id` para `lib/seg_fichas.py` (dt-2012).

Nada aqui imprime a chave: ela só vai no cabeçalho `X-Olaria-Chave`.
"""
from __future__ import annotations

import http.client
import json
import os
import secrets
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

PRAZO_PADRAO_S = 110.0
REENVIO_PADRAO_S = 5.0
_HTTP_OK = 200


class AmbienteIncompleto(Exception):
    """Falta uma variável do ambiente; o nome dela é o argumento."""


class SemConexao(Exception):
    """O serviço não aceitou a conexão (recusada, nome que não resolve, rede fora)."""


class SemResposta(Exception):
    """A conexão abriu, mas a resposta não chegou: passou do tempo da chamada ou a conexão caiu no meio."""


class PrazoAcabou(Exception):
    """O prazo do verbo acabou antes de a resposta chegar."""


@dataclass
class Resposta:
    """Resposta bruta decodificada de uma chamada HTTP à Olaria."""

    status: int
    corpo: dict


def novo_id(agora_ms: int | None = None) -> str:
    """Gera um UUIDv7 com a biblioteca padrão para o cabeçalho `X-Olaria-Fornada`."""
    ms = int(time.time() * 1000) if agora_ms is None else agora_ms
    ao_acaso = int.from_bytes(secrets.token_bytes(10), "big")
    valor = (ms & ((1 << 48) - 1)) << 80
    valor |= 0x7 << 76
    valor |= ((ao_acaso >> 68) & 0xFFF) << 64
    valor |= 0b10 << 62
    valor |= ao_acaso & ((1 << 62) - 1)
    h = f"{valor:032x}"
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


def _ler_cofre(caminho: Path) -> str:
    try:
        return caminho.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


@dataclass
class Ambiente:
    """Endereço, chave e sujeito usados nas chamadas HTTP residuais à Olaria."""

    url: str
    chave: str
    sujeito: str

    @classmethod
    def do_ambiente(cls, env: Mapping | None = None) -> Ambiente:
        """O endereço e a chave vêm do ambiente ou, no processo vivo, do cofre da instância."""
        do_processo = env is None or env is os.environ
        env = os.environ if env is None else env
        instancia = Path(env.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa")
        url = (env.get("OLARIA_URL") or "").strip()
        chave = (env.get("OLARIA_CHAVE") or "").strip()
        if do_processo:
            if not url:
                url = _ler_cofre(instancia / "segredos" / "olaria" / "OLARIA_URL") or "http://127.0.0.1:8103"
            if not chave:
                chave = _ler_cofre(instancia / "segredos" / "olaria" / "OLARIA_CHAVE")
        if not url:
            raise AmbienteIncompleto("OLARIA_URL")
        if not chave:
            raise AmbienteIncompleto("OLARIA_CHAVE")
        return cls(url=url.rstrip("/"), chave=chave, sujeito=env.get("PF_SUJEITO", ""))


def _numero(env: Mapping, nome: str, padrao: float | None) -> float | None:
    bruto = env.get(nome)
    if not bruto:
        return padrao
    try:
        valor = float(bruto)
    except ValueError:
        return padrao
    return valor if valor > 0 else padrao


class Cliente:
    """Cliente HTTP residual da Olaria para verificador (`dt-2006`) e `seg_fichas` (`dt-2012`)."""

    def __init__(
        self,
        ambiente: Ambiente,
        *,
        prazo_s: float = PRAZO_PADRAO_S,
        chamada_s: float | None = None,
        reenvio_s: float = REENVIO_PADRAO_S,
        relogio: Callable[[], float] = time.monotonic,
        dormir: Callable[[float], None] = time.sleep,
    ) -> None:
        self._amb, self._chamada_s, self._reenvio_s = ambiente, chamada_s, reenvio_s
        self._relogio, self._dormir = relogio, dormir
        self.prazo_s = prazo_s
        self._fim = relogio() + prazo_s

    @classmethod
    def do_ambiente(cls, env: Mapping | None = None) -> Cliente:
        """Constrói o cliente a partir do ambiente do processo (ou mapa explícito)."""
        env = os.environ if env is None else env
        return cls(
            Ambiente.do_ambiente(env),
            prazo_s=_numero(env, "OLARIA_PRAZO_S", PRAZO_PADRAO_S) or PRAZO_PADRAO_S,
            chamada_s=_numero(env, "OLARIA_CHAMADA_S", None),
            reenvio_s=_numero(env, "OLARIA_REENVIO_S", REENVIO_PADRAO_S) or REENVIO_PADRAO_S,
        )

    @property
    def sujeito(self) -> str:
        return self._amb.sujeito

    @property
    def url(self) -> str:
        return self._amb.url

    def restante(self) -> float:
        return self._fim - self._relogio()

    def _pedir(
        self,
        metodo: str,
        rota: str,
        corpo: dict | None = None,
        *,
        pedido_id: str = "",
        origem: str = "",
    ) -> Resposta:
        resta = self.restante()
        if resta <= 0:
            raise PrazoAcabou()
        tempo = resta if self._chamada_s is None else min(resta, self._chamada_s)
        dados = None if corpo is None else json.dumps(corpo, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self._amb.url + rota, data=dados, method=metodo)
        req.add_header("X-Olaria-Chave", self._amb.chave)
        req.add_header("Content-Type", "application/json; charset=utf-8")
        req.add_header("User-Agent", "casa-verbo")
        if self._amb.sujeito:
            req.add_header("X-Olaria-Sujeito", self._amb.sujeito)
        if pedido_id:
            req.add_header("X-Olaria-Pedido", pedido_id)
            req.add_header("X-Olaria-Fornada", pedido_id)
        if origem:
            req.add_header("X-Olaria-Origem", origem)
        try:
            with urllib.request.urlopen(req, timeout=tempo) as r:
                bruto, status = r.read(), r.status
        except urllib.error.HTTPError as erro:
            bruto, status = erro.read(), erro.code
        except urllib.error.URLError as erro:
            if isinstance(erro.reason, (TimeoutError, socket.timeout)):
                raise SemResposta(f"{type(erro.reason).__name__}: {erro.reason}") from erro
            raise SemConexao(str(erro.reason)) from erro
        except (TimeoutError, socket.timeout, http.client.HTTPException, OSError) as erro:
            msg = f"{type(erro).__name__}: {erro}" if str(erro) else type(erro).__name__
            raise SemResposta(msg) from erro
        return Resposta(status, _corpo(bruto))

    def _escrever_com_reenvio(
        self, rota: str, corpo: dict, pedido_id: str, origem: str = ""
    ) -> Resposta:
        enviado = False
        while True:
            try:
                r = self._pedir("POST", rota, corpo, pedido_id=pedido_id, origem=origem)
                enviado = True
            except SemConexao:
                if enviado:
                    raise PrazoAcabou() from None
                raise
            except SemResposta:
                enviado = True
                if self.restante() <= self._reenvio_s:
                    raise PrazoAcabou() from None
                self._dormir(self._reenvio_s)
                continue
            if r.status == _HTTP_OK and r.corpo.get("estado") == "em-curso":
                if self.restante() <= self._reenvio_s:
                    raise PrazoAcabou()
                self._dormir(self._reenvio_s)
                continue
            return r

    def ensaiar(self, texto: str, ato: str | None = None, versao: str | None = None) -> Resposta:
        """Aciona POST /ensaiar para `lib/seg_fichas.py` (dt-2012)."""
        corpo: dict = {"yaml": texto}
        if ato:
            corpo["ato"] = ato
        if versao:
            corpo["versao"] = versao
        return self._pedir("POST", "/ensaiar", corpo, origem="seg segredo fichar ensaiar")

    def criar(self, texto: str, pedido_id: str, origem: str = "seg segredo fichar criar") -> Resposta:
        """Aciona POST /criar para `lib/seg_fichas.py` (dt-2012)."""
        return self._escrever_com_reenvio("/criar", {"yaml": texto}, pedido_id, origem)

    def trocar(
        self,
        texto: str,
        versao: str | None,
        pedido_id: str,
        origem: str = "seg segredo fichar trocar",
        *,
        classe: str | None = None,
        chave: str | None = None,
    ) -> Resposta:
        """Aciona POST /trocar para `lib/seg_fichas.py` (dt-2012)."""
        corpo: dict = {"yaml": texto}
        if versao:
            corpo["versao"] = versao
        if classe:
            corpo["classe"] = classe
        if chave:
            corpo["chave"] = chave
        return self._escrever_com_reenvio("/trocar", corpo, pedido_id, origem)

    def raciocinar(self, alvo: str, *, origem: str = "casa verificar") -> Resposta:
        """Aciona POST /raciocinar para `lib/verificador/executores/ontologia.py` (dt-2006)."""
        return self._pedir("POST", "/raciocinar", {"alvo": alvo}, origem=origem)


def _corpo(bruto: bytes) -> dict:
    """Decodifica o JSON da Olaria, caindo para `{"erro": ...}` quando não for objeto."""
    try:
        corpo = json.loads(bruto or b"{}")
    except ValueError:
        return {"erro": bruto[:300].decode("utf-8", "replace")}
    return corpo if isinstance(corpo, dict) else {"erro": str(corpo)[:300]}
