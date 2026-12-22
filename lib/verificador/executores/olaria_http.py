"""Transporte do verificador para `POST /raciocinar` da Olaria, em modo leitura e sem gravar fornada.

O endereço e a chave vêm do ambiente (`OLARIA_URL`, `OLARIA_CHAVE`) ou, no processo vivo, do cofre da
instância (`<PLATAFIRMA_INSTANCIA>/segredos/olaria/`). A chave só vai no cabeçalho `X-Olaria-Chave`.
"""
from __future__ import annotations

import http.client
import json
import os
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

URL_PADRAO = "http://127.0.0.1:8103"


class OlariaSemResposta(Exception):
    """A Olaria não pôde ser chamada: ambiente incompleto, conexão recusada ou resposta que não chegou."""


@dataclass(frozen=True, slots=True)
class TransporteOlaria:
    """Endereço, chave e sujeito de uma conferência; um por chamada do executor."""

    url: str
    chave: str
    sujeito: str = ""

    @classmethod
    def do_ambiente(cls, env: Mapping[str, str] | None = None) -> TransporteOlaria:
        do_processo = env is None or env is os.environ
        env = os.environ if env is None else env
        instancia = Path(env.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa")
        url = (env.get("OLARIA_URL") or "").strip()
        chave = (env.get("OLARIA_CHAVE") or "").strip()
        if do_processo:
            url = url or _ler_cofre(instancia / "segredos" / "olaria" / "OLARIA_URL") or URL_PADRAO
            chave = chave or _ler_cofre(instancia / "segredos" / "olaria" / "OLARIA_CHAVE")
        if not url:
            raise OlariaSemResposta("ambiente sem OLARIA_URL")
        if not chave:
            raise OlariaSemResposta("ambiente sem OLARIA_CHAVE")
        return cls(url=url.rstrip("/"), chave=chave, sujeito=env.get("PF_SUJEITO", ""))

    def raciocinar(
        self, alvo: str, *, gabarito: str, prazo_s: float, origem: str = "casa verificar"
    ) -> tuple[int, dict[str, Any]]:
        """Devolve `(status, corpo)` de `POST /raciocinar`; erro HTTP também volta como status."""
        dados = json.dumps({"alvo": alvo, "gabarito": gabarito}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.url + "/raciocinar", data=dados, method="POST")
        req.add_header("X-Olaria-Chave", self.chave)
        req.add_header("Content-Type", "application/json; charset=utf-8")
        req.add_header("User-Agent", "casa-verificar")
        req.add_header("X-Olaria-Origem", origem)
        if self.sujeito:
            req.add_header("X-Olaria-Sujeito", self.sujeito)
        try:
            with urllib.request.urlopen(req, timeout=prazo_s) as r:
                bruto, status = r.read(), r.status
        except urllib.error.HTTPError as erro:
            bruto, status = erro.read(), erro.code
        except urllib.error.URLError as erro:
            raise OlariaSemResposta(f"sem conexão: {erro.reason}") from erro
        except (TimeoutError, http.client.HTTPException, OSError) as erro:
            raise OlariaSemResposta(f"sem resposta: {type(erro).__name__}: {erro}".rstrip(": ")) from erro
        return status, _corpo(bruto)


def _ler_cofre(caminho: Path) -> str:
    try:
        return caminho.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _corpo(bruto: bytes) -> dict[str, Any]:
    try:
        corpo = json.loads(bruto or b"{}")
    except ValueError:
        return {"erro": bruto[:300].decode("utf-8", "replace")}
    return corpo if isinstance(corpo, dict) else {"erro": str(corpo)[:300]}
