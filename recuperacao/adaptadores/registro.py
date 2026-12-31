"""Adaptador do registro de decisão — leitura da fonte vigente da casa (`platafirma-casa`).

Substitui o acesso legado ao banco antigo do acervo por leitura direta da árvore
publicada de `platafirma-casa` na release vigente, sem subprocessos de contêiner.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from .._raizes import release
from ..envelope import Causa, Item, Procedencia, Versao, VersaoTipo
from ..fontes import Fonte
from .base import Adaptador, FonteIndisponivel

SUPORTE = "platafirma-casa"
SERIES = ("arq", "seg", "ont", "infra", "integracao", "org")
CHAVE_RE = re.compile(r"^(" + "|".join(SERIES) + r"):(\d{1,4})$", re.IGNORECASE)
_ARQ_DECISAO_RE = re.compile(r"^(\d{1,4})(?:[-_].+)?\.md$")
_TITULO_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)


class AdaptadorRegistro(Adaptador):
    """Lê registros de decisão diretamente da árvore publicada da casa na release."""

    fonte = Fonte.REGISTRO
    tem_gold = False

    def __init__(self, raiz_casa: Path | str | None = None) -> None:
        self._raiz_casa = Path(raiz_casa) if raiz_casa is not None else None

    def _diretorio_casa(self) -> Path:
        raiz = self._raiz_casa if self._raiz_casa is not None else (release() / SUPORTE)
        if not raiz.is_dir():
            raise FonteIndisponivel(Causa.SEM_INDICE, f"{SUPORTE} ausente em {raiz}")
        return raiz

    def _arquivos_decisoes(self) -> list[tuple[str, str, Path]]:
        raiz = self._diretorio_casa()
        achados: list[tuple[str, str, Path]] = []
        for serie in SERIES:
            pasta = raiz / "adr" / serie
            if not pasta.is_dir():
                continue
            for arq in sorted(pasta.glob("*.md")):
                m = _ARQ_DECISAO_RE.match(arq.name)
                if m:
                    achados.append((serie, m.group(1).zfill(4), arq))
        pasta_decisoes = raiz / "instancias" / "decisao"
        if pasta_decisoes.is_dir():
            for arq in sorted(pasta_decisoes.rglob("*.md")):
                m = _ARQ_DECISAO_RE.match(arq.name)
                if m:
                    serie = arq.parent.name.lower() if arq.parent != pasta_decisoes else "arq"
                    achados.append((serie, m.group(1).zfill(4), arq))
        return achados

    def _carimbo(self) -> str:
        raiz = self._diretorio_casa()
        arquivos = self._arquivos_decisoes()
        hasher = hashlib.sha256()
        for serie, num, arq in arquivos:
            rel = str(arq.relative_to(raiz))
            hasher.update(f"{serie}:{num}:{rel}:{arq.stat().st_size}\n".encode())
        return f"casa:{hasher.hexdigest()[:12]}"

    def _ler_entrada(self, serie: str, numero: str, arq: Path) -> dict[str, str]:
        corpo = arq.read_text(encoding="utf-8", errors="replace")
        m_tit = _TITULO_RE.search(corpo)
        titulo = m_tit.group(1).strip() if m_tit else arq.stem
        digest = hashlib.sha256(corpo.encode("utf-8")).hexdigest()
        return {
            "chave": f"{serie}:{numero}",
            "serie": serie,
            "numero": numero,
            "titulo": titulo,
            "sha": digest,
            "corpo": corpo,
        }

    def _busca(self, alvo: str, filtros: dict | None, k: int, texto: str) -> list[Item]:
        del k
        filtros = filtros or {}
        series = {s.lower() for s in filtros.get("serie", SERIES)}
        limpo = (alvo or "").strip()
        arquivos = self._arquivos_decisoes()

        m = CHAVE_RE.match(limpo)
        if m:
            serie_alvo, num_alvo = m.group(1).lower(), m.group(2).zfill(4)
            for serie, num, arq in arquivos:
                if serie == serie_alvo and num == num_alvo:
                    return [self._item(self._ler_entrada(serie, num, arq), texto)]
            return []

        termos = [t for t in re.split(r"[\s_-]+", limpo.lower()) if t]
        achados: list[Item] = []
        for serie, num, arq in arquivos:
            if serie not in series:
                continue
            entrada = self._ler_entrada(serie, num, arq)
            alvo_busca = f"{entrada['numero']} {entrada['titulo'].lower()}"
            if not termos or all(t in alvo_busca for t in termos):
                achados.append(self._item(entrada, "nenhum"))
        return achados

    def _item(self, linha: dict[str, str], texto: str) -> Item:
        chave = linha["chave"]
        versao = Versao(tipo=VersaoTipo.DIGEST, valor=linha["sha"][:12])
        proc = Procedencia(fonte=Fonte.REGISTRO, chave=chave, versao=versao)
        if texto == "nenhum":
            return Item(procedencia=proc, ref=f"{chave} — {linha['titulo']}".rstrip(" —"))
        corpo = linha["corpo"]
        if texto == "trecho":
            corpo = corpo[:800] + ("\n[…]" if len(corpo) > 800 else "")
        return Item(procedencia=proc, conteudo=corpo)
