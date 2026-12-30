"""Tradução das falhas de coleta externa em recusa declarada do verbo busca.

O serviço de coleta devolve a mesma forma (`ok: false` e `causa`) para o site de fora que não entregou,
para o destino recusado pela guarda de rede e para a parte da casa que quebrou. As duas primeiras viram
recusa declarada aqui; só a terceira segue como quebra.
"""
from __future__ import annotations

import json
from typing import Any

from cliente_io.recusa import Recusa

REGRA = "interface-de-verbo:busca#coleta-externa-isolada-coletar"
REGRA_GUARDA = "controle-de-seguranca:coleta-rede-sem-rota-para-casa"
_PREFIXO_GUARDA = "guarda-de-rede:"
_PREFIXO_TIPO_NAO_LIDO = "tipo-nao-permitido:"
_SUBATOS_COM_FONTE = frozenset({"consultar", "api", "resolver", "ler", "percorrer", "reter", "historico"})
_CAUSAS_PAGINA_INEXISTENTE = frozenset({"status-404", "status-410"})
_CAUSAS_SEM_MOTOR_WEB = frozenset({"cobertura-web-insuficiente", "nenhum-engine-respondeu"})
_CAUSAS_DA_FONTE = frozenset(
    {
        "api-redirecionou",
        "corpo-acima-do-teto",
        "corpo-vazio",
        "extracao-abaixo-do-piso",
        "limite-de-taxa",
        "pagina-depende-de-javascript",
        "pdf-cifrado",
        "pdf-invalido",
        "redirecionamento-fora-do-dominio",
        "redirecionamento-sem-destino",
        "redirecionamentos-demais",
        "resposta-acima-do-teto",
        "timeout",
    }
)
# A guarda de rede recusa destino proibido, que é regra da casa, e também relata o domínio que não resolve
# e o laço de redirecionamento, que são do site.
_PREFIXOS_DA_FONTE = (
    "cdx-status-",
    "guarda-de-rede:nao-resolve:",
    "guarda-de-rede:redirecionamentos-demais",
    "rede:",
    "registro-fora:",
    "sitemap-",
    "status-",
    _PREFIXO_TIPO_NAO_LIDO,
    "wayback-fora:",
)


def _ler_falha(stdout: bytes) -> dict[str, Any] | None:
    try:
        dados = json.loads(stdout)
    except ValueError:
        return None
    if isinstance(dados, dict) and dados.get("ok") is False and isinstance(dados.get("causa"), str):
        return dados
    return None


def _endereco(dados: dict[str, Any]) -> str:
    for campo in ("url", "alvo"):
        valor = dados.get(campo)
        if isinstance(valor, str) and valor.startswith(("http://", "https://")):
            return valor
    return ""


def recusa_da_fonte(ato: str, subato: str, stdout: bytes) -> Recusa | None:
    """Devolve a recusa da falha que veio de fora, ou None quando a falha não é da fonte externa."""
    dados = _ler_falha(stdout) if subato in _SUBATOS_COM_FONTE else None
    if dados is None:
        return None
    causa = dados["causa"]
    endereco = _endereco(dados)
    fatos = {"causa": causa}
    if causa in _CAUSAS_SEM_MOTOR_WEB:
        codigo = "metabusca-sem-motor-web"
        volta = dados.get("cobertura_web_volta_em")
        if isinstance(volta, str) and volta:
            fatos["volta_em"] = volta
    elif causa in _CAUSAS_PAGINA_INEXISTENTE and endereco:
        codigo = "pagina-externa-inexistente"
        fatos["endereco"] = endereco
    elif causa in _CAUSAS_DA_FONTE or causa.startswith(_PREFIXOS_DA_FONTE):
        codigo = "fonte-externa-falhou"
        if endereco and subato != "historico":
            fatos["endereco"] = endereco
        if causa.startswith(_PREFIXO_TIPO_NAO_LIDO):
            fatos["tipo"] = causa.removeprefix(_PREFIXO_TIPO_NAO_LIDO)
    elif causa.startswith(_PREFIXO_GUARDA):
        if endereco:
            fatos["endereco"] = endereco
        return Recusa(
            4,
            "destino-recusado-pela-guarda",
            onde=f"busca {ato} {subato}",
            recebido=endereco or str(dados.get("alvo") or ""),
            regra=REGRA_GUARDA,
            fatos=fatos,
        )
    else:
        return None
    return Recusa(
        1,
        codigo,
        onde=f"busca {ato} {subato}",
        recebido=endereco or str(dados.get("alvo") or ""),
        regra=REGRA,
        fatos=fatos,
    )
