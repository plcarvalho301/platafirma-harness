"""card_commit — detector do gabarito estado-de-card-contra-commit.

Commits de `main` nos últimos 14 dias ou ramos `fabrica/<n>-*` que citam `#<n>` exigem que o
card já tenha chegado a `em-execucao` ou a estado posterior (ou de mitigação, em incidente).
Mora atrás da fachada do serviço de lint (`bin/_lint/servico.py`), no lugar do executor que
corria à parte em `lib/verificador/executores/card_commit.py`.

O detector não abre git nem rastreador por conta própria: recebe de quem chama a função que
roda git na árvore julgada e a que lê o estado do card, para a fachada controlar prazo e fonte.
"""
from __future__ import annotations

import subprocess
from collections.abc import Callable

from .resultado import Apontamento

CHAVE = "estado-de-card-contra-commit"
JANELA_DIAS = 14
CURA_CC1 = "mova o card para em-execucao antes de commitar ou retire a citação indevida"
_ESTADOS_AVANCADOS = (
    "em execução", "em execucao", "em-execucao",
    "em homologação", "em homologacao", "em-homologacao",
    "entregue", "encerrada", "encerrado", "mitigado", "mitigada",
    "resolvido", "resolvida", "fechado", "fechada",
)

RodarGit = Callable[..., "subprocess.CompletedProcess[str]"]


class FonteSemResposta(RuntimeError):
    """Git ou rastreador não respondeu: o veredito fica inconclusivo, sem apontar."""


def avancou(estado: str) -> bool:
    """O estado do card já chegou a em-execucao ou a estado posterior?"""
    e = (estado or "").strip().lower()
    return bool(e) and any(termo in e for termo in _ESTADOS_AVANCADOS)


def _ref_main(rodar_git: RodarGit) -> str:
    for ref in ("origin/main", "main", "refs/remotes/origin/main", "refs/heads/main"):
        proc = rodar_git("rev-parse", "--verify", f"{ref}^{{commit}}")
        if proc.returncode == 0 and proc.stdout.strip():
            return ref
    raise FonteSemResposta("nem origin/main nem main resolvem na árvore julgada")


def citacoes_do_card(numero: str, rodar_git: RodarGit) -> tuple[list[str], list[str]]:
    """(shas de main que citam #<n> na janela, ramos fabrica/<n>-*)."""
    ref = _ref_main(rodar_git)
    log = rodar_git("log", ref, f"--since={JANELA_DIAS}.days.ago", "-E", "--grep",
                    rf"#{numero}\b", "--format=%H")
    if log.returncode != 0:
        raise FonteSemResposta(f"git log falhou ao buscar #{numero}: {log.stderr.strip()[:200]}")
    shas = [ln.strip() for ln in log.stdout.splitlines() if ln.strip()]
    br = rodar_git("branch", "-a", "--list", f"*fabrica/{numero}-*")
    if br.returncode != 0:
        raise FonteSemResposta(f"git branch falhou ao listar ramos de #{numero}: {br.stderr.strip()[:200]}")
    ramos = [ln.strip().lstrip("* ").strip() for ln in br.stdout.splitlines() if ln.strip()]
    return shas, ramos


def verificar_card_contra_commit(
    numero: str,
    *,
    rodar_git: RodarGit,
    estado_do_card: Callable[[str], str | None],
    nome_alvo: str | None = None,
) -> list[Apontamento]:
    """Aponta CC1 quando commit ou ramo cita o card e o rastreador ainda não o pôs em execução."""
    numero = numero.strip().lstrip("#")
    shas, ramos = citacoes_do_card(numero, rodar_git)
    if not shas and not ramos:
        return []
    estado = str(estado_do_card(numero) or "").strip()
    if avancou(estado):
        return []
    motivo = f"CC1 commit ou ramo cita #{numero}, mas o rastreador diz «{estado or 'sem estado'}»"
    if shas:
        motivo += f" (sha {shas[0][:7]})"
    if ramos:
        motivo += f"; ramo(s): {', '.join(ramos[:3])}"
    return [Apontamento(nome_alvo or f"card:{numero}", 1, motivo, CURA_CC1,
                        severidade="bloqueante", id="CC1")]
