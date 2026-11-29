"""Compilador da vista de alcance (`registro/vista-alcance.yaml`) a partir da Olaria."""
from __future__ import annotations

from .gerar import (
    SAIDA_COMPILACAO,
    SAIDA_DEPENDENCIA,
    SAIDA_OK,
    SAIDA_USO,
    DadosCatalogoShapes,
    DadosPermitido,
    ErroCompilacaoVista,
    ErroOlariaIndisponivel,
    OpcoesCompilacaoVista,
    ResultadoCompilacaoVista,
    compilar_vista_alcance,
    consultar_permitido_olaria,
    consultar_shapes_olaria,
    derivar_permitido,
    derivar_vista_alcance,
)

__all__ = [
    "SAIDA_COMPILACAO",
    "SAIDA_DEPENDENCIA",
    "SAIDA_OK",
    "SAIDA_USO",
    "DadosCatalogoShapes",
    "DadosPermitido",
    "ErroCompilacaoVista",
    "ErroOlariaIndisponivel",
    "OpcoesCompilacaoVista",
    "ResultadoCompilacaoVista",
    "compilar_vista_alcance",
    "consultar_permitido_olaria",
    "consultar_shapes_olaria",
    "derivar_permitido",
    "derivar_vista_alcance",
]
