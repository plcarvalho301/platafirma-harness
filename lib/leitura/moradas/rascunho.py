"""Adaptador da morada `rascunho` para artefatos temporários da fita (`var/tmp/<ordem_id>/`)."""
from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path

from . import ErroMorada, montar_pagina_bruta, normalizar_termo
from ..morada import eh_segredo, instancia_raiz
from ..tipos import (
    AlvoResolvido,
    CursorDecodificado,
    FiltroCatalogo,
    ObjetoBruto,
    PaginaBruta,
    Recusa,
    SeletorParte,
)


_MIN_PARTES_RASCUNHO = 2


class AdaptadorRascunho:
    """Lê e lista artefatos de rascunho da fita sob `<instancia>/var/tmp/<ordem_id>/<arquivo>`."""

    def __init__(self, *, raiz_tmp: Path | None = None, instancia: Path | None = None) -> None:
        self._raiz_tmp = Path(raiz_tmp) if raiz_tmp is not None else (instancia_raiz(instancia) / "var" / "tmp")

    def _resolver_caminho(self, chave_canonica: str, chave_pedida: str) -> Path:
        rel = chave_canonica.split(":", 1)[1] if ":" in chave_canonica else chave_canonica
        partes = [p for p in rel.split("/") if p]
        if (
            not rel
            or rel.startswith("/")
            or "\\" in rel
            or "\x00" in rel
            or len(partes) < _MIN_PARTES_RASCUNHO
            or any(p in (".", "..") for p in partes)
        ):
            raise ErroMorada(
                Recusa(
                    saida=2,
                    codigo="chave-mal-formada",
                    onde="chave",
                    recebido=chave_pedida,
                    regra="chave-rascunho-ordem-arquivo",
                    cura="use a chave lógica rascunho:<ordem_id>/<arquivo> sem '..' nem '/' inicial",
                    proximo="busca listar rascunho",
                )
            )
        raiz_real = self._raiz_tmp.resolve(strict=False)
        candidato = self._raiz_tmp.joinpath(*partes)
        alvo_real = candidato.resolve(strict=False)
        if alvo_real != raiz_real and raiz_real not in alvo_real.parents:
            raise ErroMorada(
                Recusa(
                    saida=4,
                    codigo="acesso-negado",
                    onde="morada:rascunho",
                    recebido=chave_pedida,
                    regra="confinamento-rascunho-var-tmp",
                    cura="o rascunho deve permanecer dentro de var/tmp/<ordem_id>/",
                    proximo="",
                )
            )
        if eh_segredo(alvo_real):
            raise ErroMorada(
                Recusa(
                    saida=4,
                    codigo="acesso-negado",
                    onde="morada:rascunho",
                    recebido=chave_pedida,
                    regra="superficie-vedada",
                    cura="superfície vedada não é legível pela morada rascunho",
                    proximo="",
                )
            )
        return alvo_real

    def ler_objeto(
        self,
        alvo: AlvoResolvido,
        seletor: SeletorParte,
        prazo_ms: int,
    ) -> ObjetoBruto:
        del prazo_ms
        caminho = self._resolver_caminho(alvo.chave_canonica, alvo.chave_pedida)
        if not caminho.is_file():
            raise ErroMorada(
                Recusa(
                    saida=1,
                    codigo="chave-inexistente",
                    onde="morada:rascunho",
                    recebido=alvo.chave_pedida,
                    regra="objeto-no-rascunho",
                    cura=f"artefato {alvo.chave_canonica!r} não encontrado no rascunho da fita",
                    proximo="busca listar rascunho",
                )
            )
        try:
            dados = caminho.read_bytes()
            st = caminho.stat()
        except OSError as exc:
            raise ErroMorada(
                Recusa(
                    saida=3,
                    codigo="morada-sem-resposta",
                    onde="morada:rascunho",
                    recebido=alvo.chave_pedida,
                    regra="leitura-arquivo-rascunho",
                    cura=f"falha ao ler rascunho: {exc}",
                    proximo="",
                )
            ) from exc

        versao = hashlib.sha256(dados).hexdigest()[:16]
        if seletor.versao_pedida and seletor.versao_pedida != versao:
            raise ErroMorada(
                Recusa(
                    saida=2,
                    codigo="versao-divergente",
                    onde="--versao",
                    recebido=seletor.versao_pedida,
                    regra="versao-vigente-no-rascunho",
                    cura=f"a versão vigente é {versao}, diferente de {seletor.versao_pedida}",
                    proximo=f"busca ler {alvo.chave_canonica}",
                )
            )
        return ObjetoBruto(
            alvo=alvo,
            versao=versao,
            dados=dados,
            nome_arquivo=caminho.name,
            total_bytes=len(dados),
            mtime_ns=st.st_mtime_ns,
        )

    def listar_chaves(  # noqa: PLR0913 -- assinatura fixa do protocolo AdaptadorMorada
        self,
        classe: str,
        filtros: Sequence[FiltroCatalogo],
        termo: str | None,
        limite: int,
        cursor: CursorDecodificado | None,
        prazo_ms: int,
    ) -> PaginaBruta:
        del filtros, prazo_ms
        itens: list[dict[str, str]] = []
        termo_n = normalizar_termo(termo) if termo else None
        if self._raiz_tmp.is_dir():
            raiz_real = self._raiz_tmp.resolve(strict=False)
            for p in sorted(self._raiz_tmp.rglob("*")):
                if not p.is_file():
                    continue
                real = p.resolve(strict=False)
                if raiz_real not in real.parents or eh_segredo(real):
                    continue
                rel = p.relative_to(self._raiz_tmp).as_posix()
                if "/" not in rel:
                    continue
                chave = f"{classe}:{rel}"
                if termo_n and termo_n not in normalizar_termo(chave):
                    continue
                itens.append({"chave": chave, "rotulo": p.name, "resumo_curto": rel})
        return montar_pagina_bruta(
            classe,
            itens,
            limite=limite,
            cursor=cursor,
            universo_fechado=False,
        )
