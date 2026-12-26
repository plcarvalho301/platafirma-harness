"""motor_enderecos — os dois endereços do motor, lidos da ficha de `motor` pelo leitor único.

Quem chama a BUSCA (o `/search` e as rotas `/motor/...`) e quem chama a API do ACERVO (as rotas `/acervo/...`)
são dois grupos, e cada um lê o seu endereço da ficha do motor, no atributo `enderecos`: `busca` e `api_acervo`.
Nenhum chamador do harness guarda porta literal. Desde a virada da #3844 a busca é o motor-busca (8101) e a API
do acervo é a acervo-guarda (8102); antes, os dois eram o rag-extractor-api (8100).

O ambiente de cada chamador (MOTOR_ACERVO_URL, RAG_API_URL, RAG_API_BASE) continua valendo mais que a ficha:
é o degrau que o teste e a bancada usam. Este módulo só responde o último degrau, o que antes era o literal.

Leitor fora do ar, ficha ausente ou sem a chave: `EnderecoNaoDeclarado`, com a causa. Nunca um default calado,
nunca arquivo local (política 0012).
"""
from __future__ import annotations

import sys
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import fichas_operacionais  # noqa: E402  (a lib da árvore: este módulo também entra como `lib.motor_enderecos`)

INSTANCIA = "rag"


class EnderecoNaoDeclarado(RuntimeError):
    """A ficha do motor não declara o endereço pedido (ou o leitor está fora): sem ele não há onde chamar."""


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
    """Base de quem chama a API do acervo: `/acervo/...`."""
    return _endereco("api_acervo", instancia)
