"""Pacote de execução delegada da casa (stories #4832 e #4833, reutilizado por #4834).

Expõe os contratos comuns do pré-voo enxuto (`montador`), do ambiente isolado por
lista branca (`ambiente`), dos adaptadores de executor (`adaptador_claude` e
`adaptador_ollama` ativos; Agy na story #4834) e do ponto de entrada por processo
(`execucao`) chamado pela unidade transiente da porta.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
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
# Constatado por quem lê a resposta sem linha final; o delegado não pode escrevê-lo.
DESFECHO_SEM_DECLARACAO = "sem-desfecho-declarado"

DESFECHOS_FECHO: tuple[str, ...] = (
    DESFECHO_CONCLUIU,
    DESFECHO_PAROU_NO_TETO,
    DESFECHO_FALTOU_INFORMACAO,
)
# A linha final em que a delegação declara a saída; a última que aparece no texto vale.
RE_DESFECHO = re.compile(rf"(?im)^\s*(?:DESFECHO|FECHO)\s*:\s*({'|'.join(DESFECHOS_FECHO)})\s*$")

# O degrau que abre a cadeira inteira; a júnior e a pleno recebem só o encargo.
SENIORIDADE_SENIOR = "senior"

CODIGO_CREDITO = "credito"
CAMPOS_USO: tuple[str, ...] = ("entrada", "saida", "turnos", "custo_usd", "variacao_uso")


def normalizar_uso(uso: Mapping[str, Any]) -> dict[str, Any]:
    """Garante os cinco campos comuns do uso; o que não foi medido sai nulo, nunca zero."""
    return {**dict.fromkeys(CAMPOS_USO), **uso}


class ErroDelegacao(RuntimeError):
    """Erro estruturado da camada de delegação com código de saída canônico."""

    def __init__(  # noqa: PLR0913 — os campos do envelope de erro
        self,
        saida: int,
        codigo: str,
        detalhe: str,
        *,
        desfecho: str | None = None,
        uso: Mapping[str, Any] | None = None,
        motivo_parada: str = "",
    ) -> None:
        super().__init__(detalhe)
        self.saida = int(saida)
        self.codigo = codigo
        self.detalhe = detalhe
        self.desfecho = desfecho
        self.uso = dict(uso) if uso else {}
        self.motivo_parada = motivo_parada or (CODIGO_CREDITO if codigo == CODIGO_CREDITO else "")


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
    "CAMPOS_USO",
    "CODIGO_CREDITO",
    "DESFECHOS_FECHO",
    "DESFECHO_CONCLUIU",
    "DESFECHO_FALTOU_INFORMACAO",
    "DESFECHO_PAROU_NO_TETO",
    "DESFECHO_SEM_DECLARACAO",
    "RE_DESFECHO",
    "SAIDA_DEPENDENCIA",
    "SAIDA_ENGANO",
    "SAIDA_INDETERMINAVEL",
    "SAIDA_OK",
    "SAIDA_RECUSA",
    "SAIDA_USO",
    "SENIORIDADE_SENIOR",
    "ErroDelegacao",
    "ResultadoExecucaoDelegacao",
    "normalizar_uso",
]
