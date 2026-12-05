"""card_commit — checagem determinística de estado de card contra commits e ramos (story #4761).

Porta a regra de `conferir card` para o verificador único sem acoplar a `bin/_release/conferir/`:
commits em `origin/main` (nos últimos 14 dias) ou ramos `fabrica/<n>-*` que citam `#<n>`
em `platafirma-harness` exigem que o card no rastreador já tenha avançado para `em-execucao`
(ou estado posterior / de mitigação em incidentes).
"""
from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

from cliente_io.recusa import Recusa

from ..tipos import (
    SERVICO_LINT,
    AlvoVerificado,
    AmbienteVerificacao,
    Apontamento,
    ReguaCasada,
    VereditoItem,
)

_REGRA_CARD_COMMIT = "ato:verificar §Como o veredito se forma?"
_ESTADOS_AVANCADOS = ("execu", "homolog", "entreg", "encerr", "mitig", "resolv")
_TIMEOUT_GIT_S = 20.0
_TIMEOUT_RASTREADOR_S = 20.0


def _card_avancou_alem_de_execucao(cabecalho: str) -> bool:
    """Confere se o estado do cabeçalho do card já chegou a `em-execucao` ou posterior."""
    baixo = cabecalho.lower()
    return any(termo in baixo for termo in _ESTADOS_AVANCADOS)


def _bancada_raiz() -> Path | None:
    env_b = (os.environ.get("PLATAFIRMA_BANCADA") or "").strip()
    if env_b and Path(env_b).is_dir():
        return Path(env_b)
    cfg = Path(
        os.environ.get("PLATAFIRMA_ARQUIVO_BANCADA")
        or (Path.home() / ".config" / "platafirma" / "bancada")
    )
    if not cfg.is_file():
        return None
    linhas = cfg.read_text(encoding="utf-8", errors="replace").splitlines()
    if linhas and linhas[0].strip() and Path(linhas[0].strip()).is_dir():
        return Path(linhas[0].strip())
    return None


def _resolver_origem_git_harness() -> tuple[Path, bool] | None:
    """Resolve worktree ou espelho bare de `platafirma-harness` → `(caminho, eh_bare)`."""
    candidatos: list[Path] = []
    env_h = (os.environ.get("PF_HARNESS_DIR") or "").strip()
    if env_h:
        candidatos.append(Path(env_h))
    candidatos.append(Path(__file__).resolve().parents[3])
    rel_raiz = Path(
        os.environ.get("PF_RELEASE_RAIZ")
        or os.environ.get("PLATAFIRMA_RELEASE_RAIZ")
        or "/opt/platafirma"
    )
    candidatos.append(rel_raiz / "platafirma-harness" / ".repo.git")
    bancada = _bancada_raiz()
    if bancada is not None:
        candidatos.append(bancada / "base" / "platafirma-harness.git")

    for cand in candidatos:
        if not cand.is_dir():
            continue
        if (cand / ".git").exists():
            return cand, False
        if (cand / "HEAD").is_file():
            return cand, True
    return None


def _rodar_git(
    origem: Path,
    args: Sequence[str],
    prazo_s: float,
    *,
    eh_bare: bool,
) -> subprocess.CompletedProcess[str]:
    cmd = ["git", "--git-dir", str(origem), *args] if eh_bare else ["git", "-C", str(origem), *args]
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=max(1.0, min(prazo_s, _TIMEOUT_GIT_S)),
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise Recusa(
            5,
            "indeterminavel",
            onde="git",
            recebido=" ".join(args[:3]),
            regra=_REGRA_CARD_COMMIT,
            cura=f"git indisponível ao conferir commits do card: {exc}",
        ) from exc


def _ref_main_git(origem: Path, prazo_s: float, *, eh_bare: bool) -> str:
    for ref in ("origin/main", "main", "refs/remotes/origin/main", "refs/heads/main"):
        proc = _rodar_git(
            origem, ("rev-parse", "--verify", f"{ref}^{{commit}}"), prazo_s, eh_bare=eh_bare
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return ref
    raise Recusa(
        5,
        "indeterminavel",
        onde="git",
        recebido="origin/main",
        regra=_REGRA_CARD_COMMIT,
        cura="não foi possível resolver origin/main nem main em platafirma-harness",
    )


def _buscar_evidencias_git(
    ident: str,
    ambiente: AmbienteVerificacao,
) -> tuple[list[tuple[str, str]], list[str]]:
    if ambiente.git is not None and callable(getattr(ambiente.git, "citacoes_card", None)):
        achados, ramos = ambiente.git.citacoes_card(ident)
        return list(achados), list(ramos)

    resolvido = _resolver_origem_git_harness()
    if resolvido is None:
        raise Recusa(
            5,
            "indeterminavel",
            onde="git",
            recebido=f"card:{ident}",
            regra=_REGRA_CARD_COMMIT,
            cura="repositório git de platafirma-harness inacessível para conferir estado contra commit",
        )
    origem, eh_bare = resolvido
    ref_main = _ref_main_git(origem, ambiente.prazo_s, eh_bare=eh_bare)

    proc_log = _rodar_git(
        origem,
        (
            "log",
            ref_main,
            "--since=14.days.ago",
            "-E",
            "--grep",
            rf"#{ident}\b",
            "--format=%H %cI",
        ),
        ambiente.prazo_s,
        eh_bare=eh_bare,
    )
    if proc_log.returncode != 0:
        raise Recusa(
            5,
            "indeterminavel",
            onde="git",
            recebido=f"card:{ident}",
            regra=_REGRA_CARD_COMMIT,
            cura=f"git log falhou ao buscar citações de #{ident}: {proc_log.stderr.strip()}",
        )
    achados: list[tuple[str, str]] = []
    for linha in proc_log.stdout.splitlines():
        limpa = linha.strip()
        if not limpa:
            continue
        sha, _, quando = limpa.partition(" ")
        achados.append((sha, quando))

    proc_br = _rodar_git(
        origem,
        ("branch", "-a", "--list", f"*fabrica/{ident}-*"),
        ambiente.prazo_s,
        eh_bare=eh_bare,
    )
    if proc_br.returncode != 0:
        raise Recusa(
            5,
            "indeterminavel",
            onde="git",
            recebido=f"card:{ident}",
            regra=_REGRA_CARD_COMMIT,
            cura=f"git branch falhou ao listar ramos de #{ident}: {proc_br.stderr.strip()}",
        )
    ramos = [ln.strip().lstrip("* ").strip() for ln in proc_br.stdout.splitlines() if ln.strip()]
    return achados, ramos


def _tarefas_bin() -> str:
    sob = (os.environ.get("PF_LINT_TAREFAS") or "").strip()
    if sob:
        return sob
    local = Path(__file__).resolve().parents[3] / "bin" / "tarefas"
    return str(local) if local.is_file() else "tarefas"


def _ler_cabecalho_card(ident: str, ambiente: AmbienteVerificacao) -> str:
    if ambiente.rastreador is not None and callable(getattr(ambiente.rastreador, "ler_cabecalho", None)):
        cab = str(ambiente.rastreador.ler_cabecalho(ident) or "").strip()
        if cab:
            return cab
        raise Recusa(
            5,
            "indeterminavel",
            onde="rastreador",
            recebido=f"card:{ident}",
            regra=_REGRA_CARD_COMMIT,
            cura=f"rastreador não devolveu cabeçalho para #{ident}",
        )

    try:
        proc = subprocess.run(
            [_tarefas_bin(), "ler", ident, "--cabecalho"],
            capture_output=True,
            text=True,
            timeout=max(1.0, min(float(ambiente.prazo_s), _TIMEOUT_RASTREADOR_S)),
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise Recusa(
            5,
            "indeterminavel",
            onde="rastreador",
            recebido=f"card:{ident}",
            regra=_REGRA_CARD_COMMIT,
            cura=f"rastreador inacessível ao conferir #{ident}: {exc}",
        ) from exc

    linhas_cab = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    cab = next((ln for ln in linhas_cab if ln.startswith(f"#{ident} ")), "")
    if proc.returncode != 0 or not cab:
        msg = ((proc.stderr or proc.stdout).strip().splitlines() or [f"exit {proc.returncode}"])[0]
        raise Recusa(
            5,
            "indeterminavel",
            onde="rastreador",
            recebido=f"card:{ident}",
            regra=_REGRA_CARD_COMMIT,
            cura=f"commit(s)/ramo citam #{ident}, mas tarefas ler não devolveu cabeçalho: {msg[:200]}",
        )
    return cab


def _item_conforme(alvo_chave: str, quesito_str: str, versao_regua: str) -> VereditoItem:
    return VereditoItem(
        alvo=alvo_chave,
        resultado="sim",
        constatacao="conforme",
        apontamentos=(),
        modo="enquadrou",
        quesito=quesito_str,
        motor=SERVICO_LINT,
        versao_servico="vigente",
        versao_regua=versao_regua,
    )


def _verificar_card_unico(
    alvo: AlvoVerificado,
    quesito_str: str,
    versao_regua: str,
    ambiente: AmbienteVerificacao,
) -> VereditoItem:
    ident = (alvo.card or alvo.slug or alvo.chave.split(":", 1)[-1]).lstrip("#").strip()
    achados, ramos = _buscar_evidencias_git(ident, ambiente)
    if not achados and not ramos:
        return _item_conforme(alvo.chave, quesito_str, versao_regua)

    cab = _ler_cabecalho_card(ident, ambiente)
    if _card_avancou_alem_de_execucao(cab):
        return _item_conforme(alvo.chave, quesito_str, versao_regua)

    motivo = f"commit/ramo cita #{ident}, mas o rastreador ainda diz: {cab[:160]}"
    if achados:
        motivo += f" (sha {achados[0][0][:7]})"
    if ramos:
        motivo += f"; ramo(s): {', '.join(ramos[:3])}"
    apontamento = Apontamento(
        item="CC1",
        alvo=alvo.chave,
        lugar=f"card:{ident}",
        exigencia=motivo,
        severidade="bloqueante",
        cura=f"mova o card #{ident} para em-execucao antes de commitar ou retire a citação indevida",
    )
    return VereditoItem(
        alvo=alvo.chave,
        resultado="nao",
        constatacao="divergente",
        apontamentos=(apontamento,),
        modo="enquadrou",
        quesito=quesito_str,
        motor=SERVICO_LINT,
        versao_servico="vigente",
        versao_regua=versao_regua,
    )


def executar_card_commit(
    regua_casada: ReguaCasada,
    alvos: Sequence[AlvoVerificado],
    ambiente: AmbienteVerificacao,
) -> tuple[VereditoItem, ...]:
    """Confronta commits/ramos de `platafirma-harness` com o estado de cada card no rastreador."""
    quesito_str = ", ".join(regua_casada.chaves)
    versao_regua = "+".join(f"{r.chave}@{r.versao}" for r in regua_casada.reguas)
    return tuple(
        _verificar_card_unico(alvo, quesito_str, versao_regua, ambiente)
        for alvo in alvos
    )
