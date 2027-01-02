"""cliente_io — transporte AF_UNIX e envelope de seis campos para stack:verbos (stdlib pura)."""

from __future__ import annotations

import importlib
from typing import Any

from .quadro import VERSAO_PROTOCOLO, enviar_quadro_json, receber_quadro_json
from .vedacao import (
    AlvoReservadoSeg,
    RaizesVedacao,
    alvo_reservado_seg,
    bancada,
    eh_reservado_seg,
    eh_segredo,
    instancia_raiz,
    release_raiz,
)

_SUBMODULOS_LAZY: dict[str, str] = {
    "SOCKET_ESCRITOR_PADRAO": ".escritor",
    "ClienteEscritor": ".escritor",
    "ConfigCliente": ".escritor",
    "OpcoesExecucao": ".escritor",
    "TransporteEscritor": ".escritor",
    "consultar_saude": ".escritor",
    "enviar_escrita": ".escritor",
    "executar_ato_escrever": ".escritor",
    "executar_cli": ".escritor",
    "socket_padrao": ".escritor",
    "carregar_politica": ".escritor_borda",
    "desligar_core_dump": ".escritor_borda",
    "eh_uuidv7": ".escritor_borda",
    "gerar_uuidv7": ".escritor_borda",
    "ler_stdin_limitado": ".escritor_borda",
    "ler_token_descritor": ".escritor_borda",
    "parsear_pedido": ".escritor_borda",
    "verbo_esta_ligado": ".escritor_borda",
    "verbo_ligado": ".escritor_borda",
    "CODIGOS_POR_SAIDA": ".escritor_tipos",
    "ContextoEscrita": ".escritor_tipos",
    "ErroEscrita": ".escritor_tipos",
    "HunkPatch": ".escritor_tipos",
    "PatchEstrito": ".escritor_tipos",
    "PedidoEscrita": ".escritor_tipos",
    "PoliticaEscrita": ".escritor_tipos",
    "RecusaEscrita": ".escritor_tipos",
    "ResultadoEscrita": ".escritor_tipos",
    "TrocaTrecho": ".escritor_tipos",
    "emitir_recusa": ".escritor_tipos",
    "proximo_repeticao_pedido": ".escritor_tipos",
    "INTEIRO_MAX": ".fatiar",
    "ORCAMENTO_MAX": ".fatiar",
    "le": ".fatiar",
    "le_memoria": ".fatiar",
    "ler": ".fatiar",
    "ler_conteudo_verbo": ".fatiar",
    "teto_pagina_leitura": ".fatiar",
    "SOCKET_LEITOR_PADRAO": ".leitor",
    "ClienteLeitor": ".leitor",
    "ContextoChamada": ".leitor",
    "CredencialChamador": ".leitor",
    "CursorDecodificado": ".leitor",
    "ErroBorda": ".leitor",
    "ErroClienteLeitor": ".leitor",
    "FiltroCatalogo": ".leitor",
    "ModoLeitura": ".leitor",
    "PedidoLer": ".leitor",
    "PedidoListar": ".leitor",
    "SeletorParte": ".leitor",
    "TipoFiltro": ".leitor",
    "TransporteLeitor": ".leitor",
    "ler_config_leitura": ".leitor",
    "parsear_chamada_ler": ".leitor",
    "validar_chave": ".leitor",
    "CAMPOS": ".recusa",
    "SAIDAS": ".recusa",
    "TETO_RECEBIDO": ".recusa",
    "Recusa": ".recusa",
    "Recusas": ".recusa",
    "cortar": ".recusa",
    "cortar_recebido": ".recusa",
    "escrever": ".recusa",
    "escrever_lista": ".recusa",
    "formato_lista": ".recusa",
    "PRAZO_CHAMADA": ".retrato",
    "Retrato": ".retrato",
}


def __getattr__(nome: str) -> Any:
    submod = _SUBMODULOS_LAZY.get(nome)
    if submod is not None:
        mod = importlib.import_module(submod, __name__)
        return getattr(mod, nome)
    raise AttributeError(f"module {__name__!r} has no attribute {nome!r}")


__all__ = [
    "AlvoReservadoSeg",
    "RaizesVedacao",
    "VERSAO_PROTOCOLO",
    "alvo_reservado_seg",
    "bancada",
    "eh_reservado_seg",
    "eh_segredo",
    "enviar_quadro_json",
    "instancia_raiz",
    "receber_quadro_json",
    "release_raiz",
]
__all__.extend(_SUBMODULOS_LAZY)
