"""Compilador único e leitor validado de projeções da casa (política 0012).

Centraliza a compilação de todas as projeções da operação em artefatos imutáveis
por digest (`$PROD_RAIZ/projecoes/<digest>/`) com ponteiros atômicos `current` e
`anterior`, cabeçalho de procedência (`versao_formato`, `ficha`, `fornada`,
`revisao`, `digest`, `compilado_em`) e herança com aviso quando o banco ou o
leitor único estiverem inacessíveis.
"""
from __future__ import annotations

from .compilador import (
    SAIDA_COMPILACAO,
    SAIDA_DEPENDENCIA,
    SAIDA_OK,
    SAIDA_USO,
    SAIDA_VERSAO,
    VERSAO_FORMATO,
    ErroCompilacaoProjecao,
    ErroLeitorIndisponivel,
    ErroProjecao,
    ErroVersaoProjecao,
    ResultadoCompilacao,
    ativar_projecao,
    caminho_projecao,
    compilar_bancos,
    compilar_familias,
    compilar_projecoes,
    compilar_stacks,
    compilar_telas,
    compilar_terceiros,
    dir_anterior,
    dir_current,
    ler_manifesto,
    ler_projecao_json,
    raiz_projecoes,
    reverter_projecao,
    validar_versao_formato,
)

__all__ = [
    "SAIDA_COMPILACAO",
    "SAIDA_DEPENDENCIA",
    "SAIDA_OK",
    "SAIDA_USO",
    "SAIDA_VERSAO",
    "VERSAO_FORMATO",
    "ErroCompilacaoProjecao",
    "ErroLeitorIndisponivel",
    "ErroProjecao",
    "ErroVersaoProjecao",
    "ResultadoCompilacao",
    "ativar_projecao",
    "caminho_projecao",
    "compilar_bancos",
    "compilar_familias",
    "compilar_projecoes",
    "compilar_stacks",
    "compilar_telas",
    "compilar_terceiros",
    "dir_anterior",
    "dir_current",
    "ler_manifesto",
    "ler_projecao_json",
    "raiz_projecoes",
    "reverter_projecao",
    "validar_versao_formato",
]
