"""motor_enderecos — endereços da busca e da API do acervo (`api:acervo`).

O endereço da busca sai da ficha de `motor` pelo leitor único (`enderecos.busca`).
O endereço da API do acervo resolve `ACERVO_URL` (padrão `http://127.0.0.1:8105`) pela
função única `lib/acervo/cliente.py::resolver_url_base`.
"""
from __future__ import annotations

import sys
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import fichas_operacionais
from acervo.cliente import ErroAPI, resolver_url_base

INSTANCIA = "rag"


class EnderecoNaoDeclarado(RuntimeError):
    """A ficha do motor não declara o endereço pedido ou o leitor está fora do ar."""


def _endereco(chave: str, instancia: str) -> str:
    try:
        ficha = fichas_operacionais.ficha_do_motor(instancia)
    except fichas_operacionais.LeitorIndisponivel as e:
        raise EnderecoNaoDeclarado(str(e)) from e
    if ficha is None:
        raise EnderecoNaoDeclarado(f"nenhuma ficha de motor declara a instância {instancia} no fichário")
    inst = fichas_operacionais.instancia_do_motor(ficha)
    valor = (inst.get("enderecos") or {}).get(chave)
    if not isinstance(valor, str) or not valor.strip():
        raise EnderecoNaoDeclarado(f"a ficha {ficha.get('chave')} não declara `enderecos.{chave}`")
    return valor.strip().rstrip("/")


def busca(instancia: str = INSTANCIA) -> str:
    """Base de quem chama a busca: `/search`, `/facets`, `/motor/...`."""
    return _endereco("busca", instancia)


def api_acervo(instancia: str = INSTANCIA) -> str:
    """Base da API do acervo (`api:acervo`), resolvida via `ACERVO_URL` (`http://127.0.0.1:8105`)."""
    del instancia
    try:
        return resolver_url_base()
    except ErroAPI as exc:
        raise EnderecoNaoDeclarado(str(exc)) from exc
