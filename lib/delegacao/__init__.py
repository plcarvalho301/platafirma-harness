"""Pacote de execução delegada da casa (stories #4832 e #4833, reutilizado por #4834).

Expõe os contratos comuns do pré-voo enxuto (`montador`), do ambiente isolado por
lista branca (`ambiente`), dos adaptadores de executor (`adaptador_claude` e
`adaptador_ollama` ativos; Agy na story #4834) e do ponto de entrada por processo
(`execucao`) chamado pela unidade transiente da porta.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

SAIDA_OK = 0
SAIDA_ENGANO = 1
SAIDA_USO = 2
SAIDA_DEPENDENCIA = 3
SAIDA_RECUSA = 4
SAIDA_INDETERMINAVEL = 5

DESFECHO_CONCLUIU = "concluiu"
DESFECHO_PAROU_NO_TETO = "parou-no-teto"
DESFECHO_FALTOU_INFORMACAO = "faltou-informacao"

DESFECHOS_FECHO: tuple[str, ...] = (
    DESFECHO_CONCLUIU,
    DESFECHO_PAROU_NO_TETO,
    DESFECHO_FALTOU_INFORMACAO,
)
# A linha final em que a delegação declara a saída; a última que aparece no texto vale.
RE_DESFECHO = re.compile(rf"(?im)^\s*(?:DESFECHO|FECHO)\s*:\s*({'|'.join(DESFECHOS_FECHO)})\s*$")


class ErroDelegacao(RuntimeError):
    """Erro estruturado da camada de delegação com código de saída canônico."""

    def __init__(
        self,
        saida: int,
        codigo: str,
        detalhe: str,
        *,
        desfecho: str | None = None,
    ) -> None:
        super().__init__(detalhe)
        self.saida = int(saida)
        self.codigo = codigo
        self.detalhe = detalhe
        self.desfecho = desfecho


@dataclass(frozen=True, slots=True)
class ResultadoExecucaoDelegacao:
    """Resultado normalizado devolvido por qualquer adaptador de delegação."""

    desfecho: str
    conteudo: str
    exit_code: int = SAIDA_OK
    uso: dict[str, Any] = field(default_factory=dict)
    credencial: str = ""
    aviso: str = ""
    erro: str = ""
    motivo_parada: str = ""


__all__ = [
    "DESFECHOS_FECHO",
    "DESFECHO_CONCLUIU",
    "DESFECHO_FALTOU_INFORMACAO",
    "DESFECHO_PAROU_NO_TETO",
    "RE_DESFECHO",
    "SAIDA_DEPENDENCIA",
    "SAIDA_ENGANO",
    "SAIDA_INDETERMINAVEL",
    "SAIDA_OK",
    "SAIDA_RECUSA",
    "SAIDA_USO",
    "ErroDelegacao",
    "ResultadoExecucaoDelegacao",
]
