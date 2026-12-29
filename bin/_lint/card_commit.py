"""card_commit — detector do gabarito estado-de-card-contra-commit (CC1).

Código só chega à `main` por card que já chegou à execução. O detector julga de dois lados:

- a mudança que vai subir (`repositorio:<repo>` com `--card`): o card da bancada tem de ter
  chegado à execução. Chave própria da bancada e chave de balde não são card e passam;
- o card (`card:<chave>`): commit de `main` nos últimos 14 dias ou ramo `fabrica/<card>` que o
  cita exige o mesmo.

O estágio do card e a ordem dos estágios vêm do rastreador, por `rastreador.estagio`.
Mora atrás da fachada do serviço de lint (`bin/_lint/servico.py`).
"""
from __future__ import annotations

import re
import subprocess
from collections.abc import Callable

from rastreador.cliente import ClienteRastreador, ErroAPI
from rastreador.estagio import FluxoSemEstagio, motivo_fora_de_execucao, referencia_de_card

from .resultado import Apontamento

CHAVE = "estado-de-card-contra-commit"
JANELA_DIAS = 14
CURA_CC1 = "leve o card à execução com `tarefas mover` antes de subir a mudança, ou use a chave do card que a pediu"
MOTIVO_SEM_REUSO = "estado-do-card-mutavel"

RodarGit = Callable[..., "subprocess.CompletedProcess[str]"]


class FonteSemResposta(RuntimeError):
    """Git ou rastreador não respondeu: o veredito fica inconclusivo, sem apontar."""


def _ref_main(rodar_git: RodarGit) -> str:
    for ref in ("origin/main", "main", "refs/remotes/origin/main", "refs/heads/main"):
        proc = rodar_git("rev-parse", "--verify", f"{ref}^{{commit}}")
        if proc.returncode == 0 and proc.stdout.strip():
            return ref
    raise FonteSemResposta("nem origin/main nem main resolvem na árvore julgada")


def _padroes(ref: str) -> tuple[str, re.Pattern[str]]:
    """(expressão da citação no commit, padrão do ramo) nas formas em que a casa escreve a chave."""
    numero = str(int(ref.removesuffix(".pe").removeprefix("pe-").rsplit(".", 1)[-1]))
    if "pe" in ref:
        formas = rf"(pe-0*{numero}|([0-9]{{4}}|[0-9]{{2}})\.0*{numero}\.pe)"
        citacao = rf"\b{formas}\b"
    else:
        formas = rf"(([0-9]{{4}}|[0-9]{{2}})\.)?0*{numero}"
        citacao = rf"#{formas}\b"
    return citacao, re.compile(rf"(?:^|/)fabrica/{formas}(?:-.*)?$")


def citacoes_do_card(ref: str, rodar_git: RodarGit) -> tuple[list[str], list[str]]:
    """(shas de main que citam o card na janela, ramos `fabrica/<card>`)."""
    citacao, ramo_do_card = _padroes(ref)
    log = rodar_git(
        "log", _ref_main(rodar_git), f"--since={JANELA_DIAS}.days.ago", "-E", "--grep", citacao, "--format=%H"
    )
    if log.returncode != 0:
        raise FonteSemResposta(f"git log falhou ao buscar {ref}: {log.stderr.strip()[:200]}")
    br = rodar_git("for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/remotes")
    if br.returncode != 0:
        raise FonteSemResposta(f"git falhou ao listar os ramos de {ref}: {br.stderr.strip()[:200]}")
    shas = [ln.strip() for ln in log.stdout.splitlines() if ln.strip()]
    ramos = [ln.strip() for ln in br.stdout.splitlines() if ramo_do_card.search(ln.strip())]
    return shas, ramos


def _motivo(cliente: ClienteRastreador, ref: str) -> str | None:
    try:
        return motivo_fora_de_execucao(cliente, ref)
    except (ErroAPI, FluxoSemEstagio) as exc:
        raise FonteSemResposta(f"rastreador não disse o estágio do card {ref}: {exc}") from exc


def _cc1(nome_alvo: str, motivo: str) -> list[Apontamento]:
    return [Apontamento(nome_alvo, 1, f"CC1 {motivo}", CURA_CC1, severidade="bloqueante", id="CC1")]


def verificar_card_da_mudanca(chave: str, *, cliente: ClienteRastreador) -> list[Apontamento]:
    """Aponta CC1 quando a mudança é de card que ainda não chegou à execução."""
    ref = referencia_de_card(chave)
    motivo = _motivo(cliente, ref) if ref else None
    return _cc1(f"card:{ref}", motivo) if motivo else []


def verificar_card_contra_commit(
    chave: str,
    *,
    rodar_git: RodarGit,
    cliente: ClienteRastreador,
) -> list[Apontamento]:
    """Aponta CC1 quando commit ou ramo cita o card e ele ainda não chegou à execução."""
    ref = referencia_de_card(chave)
    if ref is None:
        return []
    shas, ramos = citacoes_do_card(ref, rodar_git)
    motivo = _motivo(cliente, ref) if shas or ramos else None
    if not motivo:
        return []
    onde = [f"commit {shas[0][:7]}"] if shas else []
    onde += [f"ramo {r}" for r in ramos[:3]]
    return _cc1(f"card:{ref}", f"{motivo}, mas a mudança já o cita ({', '.join(onde)})")
