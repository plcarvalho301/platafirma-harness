"""Executor de produção da stack que só tem rotina: a agenda instalada e a última execução.

Serve à stack sem serviço nem contêiner, que roda pelo cron da conta. A ficha da rotina diz o
comando e quanto ele pode atrasar; o crontab instalado diz se está agendado e onde grava o
registro; a última linha `<instante> <programa>: fim <saída>` do registro diz quando rodou e como
terminou. Só lê o host.
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import units

from ..tipos import VereditoItem
from .producao_operacao import item_veredito

_TIMEOUT_CRONTAB_S = 10
_CAUDA_BYTES = 65536
_RE_FONTE = re.compile(r"(?:^|\s)platafirma-([a-z-]+)/(\S+)")
_RE_REGISTRO = re.compile(r">>\s*(\S+)")
_RE_FIM = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ) \S+: fim (\d+)\s*$", re.MULTILINE)


def _campo(dados: Mapping[str, Any], chave: str) -> str:
    valor = dados.get(chave)
    if isinstance(valor, list | tuple):
        valor = valor[0] if valor else ""
    return str(valor or "").strip()


def _programa_servido(comando: str) -> str:
    """`bash platafirma-posto/x.sh` vira o caminho de `x.sh` na release servida."""
    achado = _RE_FONTE.search(comando)
    if achado is None:
        return ""
    release = (os.environ.get("PLATAFIRMA_RELEASE") or "/opt/platafirma/current").rstrip("/")
    return f"{release}/{achado.group(1)}/{achado.group(2)}"


def _ler_crontab() -> tuple[list[str], str]:
    """Linhas ativas do crontab da conta e o motivo de não ter lido (vazio quando leu)."""
    rc, saida, erro = units.sh(["crontab", "-l"], timeout=_TIMEOUT_CRONTAB_S)
    if rc != 0 and "no crontab" not in erro:
        return [], erro or f"crontab -l saiu {rc}"
    return [ln for ln in saida.splitlines() if ln.strip() and not ln.lstrip().startswith("#")], ""


def _ultimo_fim(registro: Path) -> tuple[datetime, int] | None:
    with registro.open("rb") as fh:
        tamanho = fh.seek(0, os.SEEK_END)
        fh.seek(max(0, tamanho - _CAUDA_BYTES))
        cauda = fh.read().decode("utf-8", errors="replace")
    fins = _RE_FIM.findall(cauda)
    if not fins:
        return None
    instante, saida = fins[-1]
    return datetime.fromisoformat(instante), int(saida)


def _verificar_rotina(chave: str, dados: Mapping[str, Any], motor: str) -> VereditoItem:
    def item(resultado: str, *apontamento: str, **servido: Any) -> VereditoItem:
        ponto = (apontamento[0], apontamento[1], apontamento[2], apontamento[3]) if apontamento else None
        return item_veredito(chave, resultado, motor, apontamento=ponto, servido=servido)

    programa = _programa_servido(_campo(dados, "comando"))
    if not programa:
        return item("nao-sei", "PR0", chave, "o comando da ficha não aponta arquivo da release",
                    "escreva o comando com o caminho `platafirma-<repositorio>/<arquivo>`")
    linhas, motivo = _ler_crontab()
    if motivo:
        return item("nao-sei", "PR0", "crontab", f"crontab da conta ilegível: {motivo}",
                    "confira o cron no host e repita a verificação")
    linha = next((ln for ln in linhas if programa in ln.split()), "")
    if not linha:
        return item("nao", "PR9", "crontab", f"rotina declarada sem linha no crontab instalado: {programa}",
                    "converja o crontab com `ops subir instancia agenda`")

    destino = _RE_REGISTRO.search(linha)
    if destino is None:
        return item("nao-sei", "PR0", "crontab", "a linha do crontab não grava registro de execução",
                    "grave a saída da rotina no registro do cron")
    registro = Path(destino.group(1))
    try:
        fim = _ultimo_fim(registro)
    except OSError as exc:
        return item("nao-sei", "PR0", str(registro), f"registro da rotina ilegível: {exc}",
                    "confira o registro no host e repita a verificação")
    if fim is None:
        return item("nao-sei", "PR0", str(registro), "o registro não traz fim de execução",
                    "faça a rotina fechar cada execução com a linha `fim <saída>`")

    instante, saida = fim
    servido = {"registro": str(registro), "ultimo_fim": instante.isoformat(), "saida": saida}
    atraso = _campo(dados, "atraso-maximo")
    idade_s = int((datetime.now(UTC) - instante).total_seconds())
    if atraso and idade_s > units.duracao_segundos(atraso):
        return item("nao", "PR9", str(registro),
                    f"última execução terminou há {idade_s // 60} min, além do atraso máximo {atraso}",
                    "leia o registro da rotina e corrija o que a impede de rodar", **servido)
    if saida != 0:
        return item("nao", "PR8", str(registro), f"última execução terminou com saída {saida}",
                    "leia o registro da rotina e corrija a falha", **servido)
    return item("sim", **servido)


def verificar_rotinas_da_stack(
    chave_stack: str,
    fichas_rotina: Mapping[str, Any],
    motor: str,
) -> Sequence[VereditoItem]:
    """Confere no host cada rotina que faz parte da stack."""
    return [
        _verificar_rotina(chave, ficha.dados, motor)
        for chave, ficha in sorted(fichas_rotina.items())
        if chave_stack in ficha.saida.get("faz-parte-de", ())
    ]
