"""resultado — apontamento interno dos detectores de lint e conversão para o tipo canônico."""
from __future__ import annotations

from typing import Any, Optional

from verificador.tipos import Apontamento as ApontamentoVerificador

# O tipo canônico (ato:verificar) só aceita `bloqueante` e `aviso`. O item que ficou sem julgar
# já sai em `nao_julgados` e no sinal `inconclusivo` do resultado; no apontamento ele é aviso.
_SEVERIDADES_CANONICAS = frozenset({"bloqueante", "aviso"})


class Apontamento:
    """Achado emitido por um detector de `bin/_lint/` antes da projeção ao tipo canônico."""

    __slots__ = ("arquivo", "bloco", "cura", "id", "linha", "na_catraca", "o_que_fere", "severidade")

    def __init__(  # noqa: PLR0913 -- construtor compatível dos detectores de lint
        self,
        arquivo: str,
        linha: int,
        o_que_fere: str,
        cura: str,
        severidade: str = "aviso",
        id: Optional[str] = None,
        *,
        na_catraca: bool = False,
        bloco: str = "",
    ) -> None:
        self.arquivo = str(arquivo)
        self.linha = int(linha) if linha else 1
        self.o_que_fere = str(o_que_fere)
        self.cura = str(cura)
        self.severidade = str(severidade)  # 'bloqueante', 'inconclusivo' ou 'aviso'
        self.id = id
        self.na_catraca = bool(na_catraca)
        self.bloco = str(bloco or "")

    def para_canonico(self, chave_alvo: str) -> ApontamentoVerificador:
        """Projeta o apontamento para o registro imutável canônico; `inconclusivo` e o desconhecido viram `aviso`."""
        lugar = f"{self.arquivo}:{self.linha}" if self.arquivo else str(self.linha)
        sev_norm = self.severidade.strip().lower()
        severidade = sev_norm if sev_norm in _SEVERIDADES_CANONICAS else "aviso"
        item_id = (self.id or self.o_que_fere.split(" ", 1)[0] or "item").strip()
        return ApontamentoVerificador(
            item=item_id,
            alvo=chave_alvo,
            lugar=lugar,
            exigencia=self.o_que_fere,
            severidade=severidade,
            cura=self.cura,
            bloco=self.bloco,
        )

    def dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "arquivo": self.arquivo,
            "linha": self.linha,
            "o_que_fere": self.o_que_fere,
            "cura": self.cura,
            "severidade": self.severidade,
        }
        if self.id is not None:
            d["id"] = self.id
        if self.na_catraca:
            d["na_catraca"] = True
        if self.bloco:
            d["bloco"] = self.bloco
        return d

    def __repr__(self) -> str:
        return (
            f"Apontamento({self.arquivo!r}, {self.linha!r}, {self.o_que_fere!r}, "
            f"cura={self.cura!r}, severidade={self.severidade!r})"
        )
