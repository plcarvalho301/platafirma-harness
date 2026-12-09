#!/usr/bin/env python3
"""A ajuda do verbo `casa` (cards #4214, #4254 e #4766; documento do verbo, referencias/instancias/verbo/casa.md).

Duas partes. A primeira é do verbo e não depende de nada: as formas da usage e os seis códigos de saída. A segunda vem do
serviço (GET /ajuda), que a monta do catálogo gravado: o envelope da mudança, os campos dos itens de catálogo e a lista das
classes gravadas. Os campos da ficha de uma classe saem só quando a chamada nomeia a classe (`casa --help <classe>` ou
`casa <ato> <classe> --help`), porque os campos de todas as classes juntos passam de 130 KB. Com o serviço fora ou a
chave faltando, a primeira parte sai sozinha e sai 0: pedir ajuda nunca falha.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_LIB = Path(__file__).resolve().parents[2] / "lib"
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

from ajuda.classes import texto_dos_campos

from .saida import Saida

USAGE = """\
casa criar [<classe>] [<arquivo.yaml>] [--pedido <id>] [--json]
casa trocar <classe> <chave> <versao> [<arquivo.yaml>] [--pedido <id>] [--json]
casa trocar <arquivo.yaml> [--pedido <id>] [--json]
casa recompor <classe> <versao> [<arquivo.yaml>] [--pedido <id>] [--json]
casa ensaiar [<criar|trocar|recompor>] [<classe>] [<chave>] [<versao>] [<arquivo.yaml>] [--json]
casa renomear <classe> <chave> <nova_chave> [--pedido <id>] [--json]
casa apagar <classe> <chave> <motivo> [--com <classe> <chave>]... [--pedido <id>] [--json]
casa transitar <classe> <chave> <estado> [--pedido <id>] [--json]
casa nomes abrir <termo> <chave> <origem> [--pedido <id>] [--json]
casa nomes encerrar <termo> <chave> [--pedido <id>] [--json]
casa gerar [--json]
casa verificar [<estrato:slug|capacidade:slug|classe>] [--json]
casa --help\
"""

USAGE_CASA = """\
casa criar [<classe>] [<arquivo.yaml>] [--pedido <id>] [--json]
casa trocar <classe> <chave> <versao> [<arquivo.yaml>] [--pedido <id>] [--json]
casa gravar <classe> <chave> [<versao>] [--documento golden|referencia|html] [--formato inteiro|trecho|patch] [--pedido <id>] [--json]
casa retirar <classe> <chave> [<versao>] [--documento golden|referencia|html] [--pedido <id>] [--json]
casa trocar <arquivo.yaml> [--pedido <id>] [--json]
casa recompor <classe> <versao> [<arquivo.yaml>] [--pedido <id>] [--json]
casa ensaiar [<criar|trocar|recompor>] [<classe>] [<chave>] [<versao>] [<arquivo.yaml>] [--json]
casa renomear <classe> <chave> <nova_chave> [--pedido <id>] [--json]
casa apagar <classe> <chave> <motivo> [--com <classe> <chave>]... [--pedido <id>] [--json]
casa transitar <classe> <chave> <estado> [--pedido <id>] [--json]
casa nomes abrir <termo> <chave> <origem> [--pedido <id>] [--json]
casa nomes encerrar <termo> <chave> [--pedido <id>] [--json]
casa gerar [--json]
casa verificar [<estrato:slug|capacidade:slug|classe|alvo>] [--regua <gabarito>] [--json]
casa verificar <prosa|-> [--regua gabarito:marcas-pt-br] [--json]
casa verificar figura [--regua gabarito:conferir-diagramas] [--json]
casa --help\
"""

SAIDAS = (
    (0, "fez o que o ato pede, inclusive listar vazio e repetição de --pedido com mesmo YAML"),
    (1, "não: classe ou ficha inexistente, régua ou raciocinador recusou, versão diferente, pedido com conteúdo diferente, lote em parte"),
    (2, "uso: ato, flag ou chave fora da gramática (`gravar`, variante em escrita, falta de `<versao>`, `parte`, YAML ilegível)"),
    (3, "dependência: Olaria, banco ou raciocinador fora antes de escrita, ou variável OLARIA_URL / OLARIA_CHAVE / PF_CADEIRA ausente"),
    (4, "recusa: política de acesso negou o par (ato, classe)"),
    (5, "indeterminável: prazo estourado ou queda de conexão após o envio; traz o pedido e aponta `casa verificar` em `proximo`"),
)

NOTAS = (
    "O verbo `casa` não lê nem lista (#4488): `ler`, `listar` e `preparar` saem 2 com `proximo` em `busca`. Leia antes de mudar com `busca ler <classe>:<chave>` ou `busca ler shape:<classe> --fichas` para obter a versão.",
    "Em `trocar` de lote com versões distintas, coloque `versao: <uuid7>` em cada item de `classes`, `fichas` ou catálogo no YAML e chame `casa trocar <arquivo.yaml>` (ou passe uma `<versao>` em posição como padrão para os itens sem `versao`).",
    "Para remendo parcial em lote, marque o item existente com `_remendo: true` e `versao: <uuid7>` e envie só os campos alterados (ausente fica como está, `null` remove o campo; listas com chave — `restricoes` por propriedade/sentido, `valores` e `estados` por slug — mesclam pela chave e removem com `_remover: true`; demais listas trocam inteiras). Use `casa ensaiar trocar <arquivo.yaml>` para validar antes de gravar.",
    "Em `shape`, `busca ler shape:<slug>` traz a linhagem e as restrições herdadas, e `busca listar shape` aceita `--filhas <slug>`, `--aponta-para <slug>` ou `--capacidade <slug>`.",
    "Os itens do catálogo leem-se por `busca ler <tipo>:<slug>` e listam-se por `busca listar <tipo>`, com `shape`, `dicionario`, `tipo-de-ligacao`, `axioma` e `tipo-de-evento`.",
    "Para conferir o que já está gravado (estrato, capacidade ou classe), use `casa verificar <estrato:slug|capacidade:slug|classe>`; para conferência visual sob demanda de figura ou diagrama HTML, envie o HTML em stdin para `casa verificar figura [--json]` ou passe `--regua gabarito:conferir-diagramas` em chaves de figura, diagrama ou tela.",
    "Escritas (`criar`, `trocar`, `recompor`, `renomear`, `apagar`, `transitar`) aceitam `--pedido <uuid7>` para repetição idempotente após saída 5.",
    "Fichas que só se apontam entre si saem num pedido só: `apagar <classe> <chave> <motivo> --com <classe> <chave>`, uma fornada e uma transação; ficha apontada por quem está fora do conjunto recusa com `ficha-apontada`.",
    "O YAML pode entrar como caminho `.yaml` (ou `.yml`) ou pela entrada padrão (`-`).",
)

NOTAS_CASA = (
    "O verbo `casa` não expõe leitura nem listagem: use `busca ler <chave>`, `busca consultar` ou `busca listar` para ler fichas e catálogo.",
    "Em `trocar` de lote com versões distintas, coloque `versao: <uuid7>` em cada item de `classes`, `fichas` ou catálogo no YAML e chame `casa trocar <arquivo.yaml>` (ou passe uma `<versao>` em posição como padrão para os itens sem `versao`).",
    "Para remendo parcial em lote, marque o item existente com `_remendo: true` e `versao: <uuid7>` e envie só os campos alterados. Use `casa ensaiar trocar <arquivo.yaml>` para validar antes de gravar.",
    "Para conferir o que já está gravado (estrato, capacidade ou classe), use `casa verificar <estrato:slug|capacidade:slug|classe>`; para conferência visual sob demanda de figura ou diagrama HTML, envie o HTML em stdin para `casa verificar figura [--json]` ou passe `--regua gabarito:conferir-diagramas` em chaves de figura, diagrama ou tela.",
    "Escritas (`criar`, `trocar`, `recompor`, `renomear`, `apagar`, `transitar`) aceitam `--pedido <uuid7>` para repetição idempotente após saída 5.",
    "Fichas que só se apontam entre si saem num pedido só: `casa apagar <classe> <chave> <motivo> --com <classe> <chave>`, uma fornada e uma transação; ficha apontada por quem está fora do conjunto recusa com `ficha-apontada`.",
    "O YAML pode entrar como caminho `.yaml` (ou `.yml`) ou pela entrada padrão (`-`).",
)

HTTP_OK = 200


def texto_do_verbo(prog: str = "casa") -> str:
    """Monta a primeira parte fixa da ajuda de `casa`."""
    saidas = "\n".join(f"  {n}  {texto}" for n, texto in SAIDAS)
    uso_src = USAGE_CASA if prog == "casa" else USAGE
    notas_src = NOTAS_CASA if prog == "casa" else NOTAS
    notas = "\n".join(f"  {n}" for n in notas_src)
    formas = "\n".join(f"  {linha}" for linha in uso_src.splitlines())
    return f"uso:\n{formas}\n\n{notas}\n\nsaídas:\n{saidas}\n"


def ajuda(
    cliente: Any,
    motivo_sem_servico: str = "",
    *,
    prog: str = "casa",
    pedidas: tuple | list = (),
) -> Saida:
    """Combina a usage fixa do verbo com a fatia de campos vinda de `cliente.ajuda()`."""
    base = texto_do_verbo(prog=prog)
    if cliente is None:
        return Saida(0, base + f"\na ajuda dos campos depende do serviço: {motivo_sem_servico}\n")
    from .cliente import PrazoAcabou, SemConexao, SemResposta

    try:
        resposta = cliente.ajuda()
    except (SemConexao, SemResposta, PrazoAcabou) as erro:
        detalhe = erro or type(erro).__name__
        return Saida(0, base + f"\na ajuda dos campos depende do serviço, que não respondeu: {detalhe}\n")
    if resposta.status != HTTP_OK:
        return Saida(0, base + f"\na ajuda dos campos depende do serviço, que respondeu {resposta.status}\n")
    return Saida(0, base + texto_dos_campos(resposta.corpo, pedidas, prog=prog))
