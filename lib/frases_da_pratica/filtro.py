"""Classifica falas cujas frases devem ir para a tabela provisória em espera.

As cinco regras apartam do balde `frases-da-pratica` falas de texto colado ou sinal de espera,
mantendo a exceção para as 26 falas longas escritas pelo dono.
"""
from __future__ import annotations

import re

_RE_TERMINAL_USUARIO_HOST = re.compile(r"^[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+")
_PREFIXO_SUDO = "[sudo] password"
_MARCA_ANEXO = "[anexo]"
_LIMITE_ORACOES_FALA_CURTA = 20

_PREFIXOS_ORDEM_AGENTE = (
    "/plan Você é João-de-Barro",
    "Crie exatamente estas 12 tasks",
    "Você é um leitor de auditoria",
    "NAO chame expediente",
    "INSTRUÇÃO DO ENSAIO:",
    "Gravar lote ",
    "Resolve DT-",
    "<Automated subagent execution update>",
    "# Session title",
    "Você é claudinho-IA.",
    "Você é a fábrica.",
    "Você é um auditor técnico",
    "Monte a sessão com monta_sessao",
)

_CABECALHOS_LOTE_TESAURO = (
    "Card do lote:",
    "Execução do nível 3+ da área",
    "Quero a visão de fora do seu trabalho:",
    "Sessão de topo do tesauro",
)

_FALAS_LONGAS_DO_DONO = frozenset({
    "2026.2019.fala",
    "2026.2405.fala",
    "2026.3610.fala",
    "2026.5342.fala",
    "2026.9132.fala",
    "2026.10320.fala",
    "2026.12574.fala",
    "2026.12692.fala",
    "2026.13060.fala",
    "2026.13763.fala",
    "2026.13929.fala",
    "2026.14201.fala",
    "2026.14310.fala",
    "2026.15546.fala",
    "2026.16092.fala",
    "2026.16130.fala",
    "2026.16157.fala",
    "2026.16192.fala",
    "2026.16193.fala",
    "2026.16196.fala",
    "2026.16199.fala",
    "2026.16829.fala",
    "2026.18282.fala",
    "2026.19526.fala",
    "2026.19528.fala",
    "2026.21300.fala",
})


def motivo_de_espera(fala: str, texto: str, n_oracoes: int) -> str | None:
    """Devolve o motivo pelo qual as frases da fala vão para espera, ou None se ficam no balde."""
    limpo = texto.strip()
    if limpo == _MARCA_ANEXO:
        return "marca-anexo"
    if _RE_TERMINAL_USUARIO_HOST.match(limpo) or limpo.startswith(_PREFIXO_SUDO):
        return "tela-terminal"
    if limpo.startswith(_PREFIXOS_ORDEM_AGENTE):
        return "ordem-agente"
    if any(cabecalho in texto for cabecalho in _CABECALHOS_LOTE_TESAURO):
        return "ordem-lote-tesauro"
    if n_oracoes > _LIMITE_ORACOES_FALA_CURTA and fala not in _FALAS_LONGAS_DO_DONO:
        return "fala-longa-colada"
    return None
