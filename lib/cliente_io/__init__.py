"""cliente_io — transporte AF_UNIX e envelope de seis campos para stack:verbos (stdlib pura)."""

from __future__ import annotations

import importlib
from typing import Any

from .quadro import VERSAO_PROTOCOLO, enviar_quadro_json, receber_quadro_json
from .recusa import (
    CAMPOS,
    SAIDAS,
    TETO_RECEBIDO,
    Recusa,
    Recusas,
    cortar,
    cortar_recebido,
    escrever,
    escrever_lista,
    formato_lista,
)
from .retrato import PRAZO_CHAMADA, Retrato
from .vedacao import bancada, eh_segredo, instancia_raiz, release_raiz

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
    "ORCAMENTO_PADRAO": ".fatiar",
    "le": ".fatiar",
    "le_memoria": ".fatiar",
    "ler": ".fatiar",
    "ler_conteudo_verbo": ".fatiar",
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
}


def __getattr__(nome: str) -> Any:
    submod = _SUBMODULOS_LAZY.get(nome)
    if submod is not None:
        mod = importlib.import_module(submod, __name__)
        return getattr(mod, nome)
    raise AttributeError(f"module {__name__!r} has no attribute {nome!r}")


__all__ = [
    "CAMPOS",
    "PRAZO_CHAMADA",
    "SAIDAS",
    "TETO_RECEBIDO",
    "VERSAO_PROTOCOLO",
    "Recusa",
    "Recusas",
    "Retrato",
    "bancada",
    "cortar",
    "cortar_recebido",
    "eh_segredo",
    "enviar_quadro_json",
    "escrever",
    "escrever_lista",
    "formato_lista",
    "instancia_raiz",
    "receber_quadro_json",
    "release_raiz",
    *_SUBMODULOS_LAZY.keys(),
]
