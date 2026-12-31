"""Adaptador do acervo — busca semântica e leitura de seções pela `api:acervo`.

A busca pelo sentido (quando ativa) devolve endereços de seção, e a leitura do texto
passa exclusivamente por `ClienteAcervo.ler_secao` (`lib/acervo/cliente.py`), sem chamar
rotas da guarda antiga.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from acervo.cliente import ClienteAcervo, ErroAPI, resolver_url_base

from ..envelope import Casamento, Causa, Cobertura, Item, Procedencia, Sinal, Versao, VersaoTipo
from ..fontes import Fonte
from .base import Adaptador, FonteIndisponivel

BASE = (os.environ.get("ACERVO_URL") or resolver_url_base()).rstrip("/")
TIMEOUT_S = float(os.environ.get("ACERVO_TIMEOUT_S", "10"))
CHAVE_CURTA = os.environ.get("PF_ACERVO_CHAVE_CURTA") == "1"

FORMATO_COMPLETO = "completo-v1"
ROTA_BUSCA = "/acervo/trechos/consulta"

COBERTURA = {
    "boa": Cobertura.COBERTA,
    "fraca": Cobertura.FRACA,
    "ausente": Cobertura.AUSENTE,
    "vazia": Cobertura.VAZIA,
}


def _causa_de_erro_api(exc: ErroAPI) -> Causa:
    if exc.saida == 4:
        return Causa.SEM_CONCESSAO
    causa_txt = str(exc.fatos.get("causa") or "")
    if causa_txt == "timeout":
        return Causa.TIMEOUT
    if causa_txt == "conexao-recusada":
        return Causa.SEM_ROTA
    return Causa.FORA_DO_AR


class AdaptadorAcervo(Adaptador):
    """Adaptador de recuperação para o acervo, lendo seções por `ClienteAcervo`."""

    fonte = Fonte.ACERVO
    tem_gold = False

    def __init__(
        self,
        base: str = BASE,
        token: str = "",
        timeout_s: float = TIMEOUT_S,
        chave_curta: bool = CHAVE_CURTA,
        http: Any = None,
        cliente_acervo: ClienteAcervo | None = None,
    ) -> None:
        self.base, self.token, self.timeout_s = base, token, timeout_s
        self.chave_curta = chave_curta
        self._http = http or self._chama
        self._cliente_acervo = cliente_acervo
        self._ultimo: dict[str, Any] = {}
        self._carimbo_cache: str = ""

    def _obter_cliente_acervo(self) -> ClienteAcervo:
        if self._cliente_acervo is not None:
            return self._cliente_acervo
        return ClienteAcervo(url_base=self.base, prazo_s=self.timeout_s)

    def _chama(self, rota: str, corpo: dict[str, Any] | None = None) -> dict[str, Any]:
        dados = json.dumps(corpo).encode() if corpo is not None else None
        req = urllib.request.Request(
            f"{self.base}{rota}",
            data=dados,
            headers={
                "content-type": "application/json",
                **({"authorization": f"Bearer {self.token}"} if self.token else {}),
            },
            method="POST" if corpo is not None else "GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as r:  # noqa: S310
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            corpo_erro = e.read()[:200].decode(errors="replace")
            if e.code in (401, 403):
                raise FonteIndisponivel(Causa.SEM_CONCESSAO, corpo_erro) from e
            if e.code == 503:
                raise FonteIndisponivel(Causa.FORA_DO_AR, "aquecendo") from e
            raise FonteIndisponivel(Causa.FORA_DO_AR, f"HTTP {e.code}: {corpo_erro}") from e
        except (urllib.error.URLError, OSError) as e:
            raise FonteIndisponivel(Causa.SEM_ROTA, f"{self.base}: {e}") from e
        except TimeoutError as e:
            raise FonteIndisponivel(Causa.TIMEOUT, self.base) from e
        except ValueError as e:
            raise FonteIndisponivel(Causa.FORA_DO_AR, "resposta não é JSON") from e

    def _carimbo(self) -> str:
        if self._carimbo_cache:
            return self._carimbo_cache
        if self._http is not self._chama:
            d = self._http("/acervo/facetas")
            sha = ((d.get("indice") or {}).get("acervo_sha") or "").strip()
            if not sha:
                raise FonteIndisponivel(Causa.SEM_INDICE, "/facets sem acervo_sha")
            self._carimbo_cache = f"acervo:{sha[:12]}"
            return self._carimbo_cache
        try:
            saude = self._obter_cliente_acervo().saude().dados
        except ErroAPI as exc:
            raise FonteIndisponivel(_causa_de_erro_api(exc), str(exc)) from exc
        versao = str((saude if isinstance(saude, dict) else {}).get("versao_esquema") or "").strip()
        if not versao:
            raise FonteIndisponivel(Causa.SEM_INDICE, "/health sem versao_esquema")
        self._carimbo_cache = f"acervo:{versao[:12]}"
        return self._carimbo_cache

    def _busca(self, alvo: str, filtros: dict[str, Any] | None, k: int, texto: str) -> list[Item]:
        filtros = filtros or {}
        pergunta = (alvo or "").strip()
        if not pergunta:
            return []
        corpo: dict[str, Any] = {"pergunta": pergunta, "k": k, "texto": "nenhum"}
        for eixo in ("dominio", "subdominio", "frente", "colecao"):
            if filtros.get(eixo):
                corpo[eixo] = filtros[eixo]
        if filtros.get("rerank"):
            corpo["rerank"] = True
        d = self._http(ROTA_BUSCA, corpo)
        if d.get("erro"):
            raise FonteIndisponivel(Causa.FORA_DO_AR, str(d["erro"])[:120])
        self._ultimo = d

        formato = d.get("formato_section_id")
        if formato != FORMATO_COMPLETO and not self.chave_curta:
            raise FonteIndisponivel(
                Causa.SEM_INDICE,
                f"`{formato}` é projeção de exibição, não chave estrutural (§4)",
            )

        carimbo = self._carimbo().removeprefix("acervo:")
        fontes = d.get("fontes") or []
        textos: dict[str, str] = {}
        if texto != "nenhum" and fontes:
            ids = [str(f["secao_id"] or f.get("section_id") or "") for f in fontes if f.get("secao_id") or f.get("section_id")]
            textos = self._le_secoes(ids)
        return [
            self._item(
                f,
                texto,
                carimbo,
                textos.get(str(f.get("secao_id") or f.get("section_id") or "").lower()),
            )
            for f in fontes
        ]

    def _le_secoes(self, ids: list[str]) -> dict[str, str]:
        """Lê o texto de cada seção (`<obra>#<ancora>`) via `ClienteAcervo.ler_secao`."""
        if not ids:
            return {}
        cli = self._obter_cliente_acervo()
        saida: dict[str, str] = {}
        for sid in dict.fromkeys(ids):
            obra_ref, sep, ancora = sid.partition("#")
            if not sep or not obra_ref or not ancora:
                continue
            try:
                resp = cli.ler_secao(obra_ref, ancora)
            except ErroAPI as exc:
                if exc.status == 404 or exc.saida == 1:
                    continue
                raise FonteIndisponivel(_causa_de_erro_api(exc), str(exc)) from exc
            corpo = resp.dados.get("texto") if isinstance(resp.dados, dict) else None
            if isinstance(corpo, str):
                saida[sid.lower()] = corpo
        return saida

    def _item(self, f: dict[str, Any], texto: str, carimbo: str, secao: str | None = None) -> Item:
        sid = (f.get("section_id") or "").strip()
        if not sid:
            raise FonteIndisponivel(Causa.SEM_INDICE, "fonte sem section_id")
        objeto, _, ancora = sid.partition("#")
        chave = f"acervo:{objeto}" + (f"#{ancora}" if ancora else "")
        versao = Versao(tipo=VersaoTipo.DIGEST, valor=(carimbo or "sem-carimbo")[:12])
        proc = Procedencia(fonte=Fonte.ACERVO, chave=chave, versao=versao)
        casamento = Casamento.EXATO if f.get("codigo_exato") else Casamento.APROXIMADO
        if texto == "nenhum" or secao is None:
            trilha = " › ".join(f.get("breadcrumb") or [])
            ref = f"{f.get('obra', '?')}" + (f" — {trilha}" if trilha else "")
            return Item(procedencia=proc, ref=ref, casamento=casamento)
        return Item(procedencia=proc, conteudo=secao, casamento=casamento)

    def sinal(self, itens: list[Item]) -> Sinal | None:
        del itens
        s = (self._ultimo or {}).get("sinal") or {}
        if not s.get("medida"):
            return None
        return Sinal(medida=str(s["medida"]), valor=s.get("valor") or 0.0, piso=s.get("piso") or 0.0)

    def cobertura_com_item(self) -> Cobertura:
        return Cobertura.COBERTA if self.tem_gold else Cobertura.NAO_CALIBRADA

    def cobertura_do_rag(self) -> Cobertura | None:
        return COBERTURA.get((self._ultimo or {}).get("cobertura"))
