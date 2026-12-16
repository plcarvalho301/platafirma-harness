"""card_commit — detector do gabarito estado-de-card-contra-commit.

Commits de `main` nos últimos 14 dias ou ramos `fabrica/<n>-*` que citam `#<n>` exigem que o
card já tenha chegado a `em-execucao` ou a estado posterior (ou de mitigação, em incidente).
Mora atrás da fachada do serviço de lint (`bin/_lint/servico.py`), no lugar do executor que
corria à parte em `lib/verificador/executores/card_commit.py`.

O detector lê o conjunto de estados avançados diretamente do vocabulário vivo servido pelo
rastreador (`/api/registro`), derivando os estados a partir dos marcos de execução e mitigação
por ordem de fluxo, sem lista fixa escrita no módulo.
"""
from __future__ import annotations

import json
import re
import subprocess
import unicodedata
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any

from .commit import TIMEOUT_RASTREADOR, base_rastreador
from .resultado import Apontamento

CHAVE = "estado-de-card-contra-commit"
JANELA_DIAS = 14
CURA_CC1 = "mova o card para em-execucao antes de commitar ou retire a citação indevida"
_HTTP_NAO_ENCONTRADO = 404
_MARCO_POR_CLASSE: Mapping[str, str] = {
    "planejado": "em-execucao",
    "incidente": "em-mitigacao",
}
_RE_PARENTESES = re.compile(r"\(.*?\)")
_RE_SEPARADOR = re.compile(r"[\s_]+")

RodarGit = Callable[..., "subprocess.CompletedProcess[str]"]
LeitorVocabulario = Callable[[], Sequence[Mapping[str, Any]]]


class FonteSemResposta(RuntimeError):
    """Git ou rastreador não respondeu: o veredito fica inconclusivo, sem apontar."""


def _normalizar_estado(texto: str) -> str:
    limpo = _RE_PARENTESES.sub("", unicodedata.normalize("NFKD", texto or ""))
    sem_acento = "".join(ch for ch in limpo if not unicodedata.combining(ch))
    return _RE_SEPARADOR.sub("-", sem_acento.strip().lower()).strip("-")


def _rotas_registro(base: str) -> tuple[str, ...]:
    raiz = base.rstrip("/")
    if raiz.endswith("/api"):
        return (f"{raiz}/registro",)
    return (f"{raiz}/api/registro", f"{raiz}/registro")


def carregar_vocabulario_estados(
    base: str | None = None,
    *,
    timeout: float | None = None,
) -> tuple[Mapping[str, Any], ...]:
    """Lê a lista viva de estados do vocabulário do rastreador (`GET /api/registro`)."""
    raiz = (base or base_rastreador()).rstrip("/")
    prazo = float(TIMEOUT_RASTREADOR if timeout is None else timeout)
    rotas = _rotas_registro(raiz)
    for idx, url in enumerate(rotas):
        req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=prazo) as resp:
                dados = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == _HTTP_NAO_ENCONTRADO and idx + 1 < len(rotas):
                continue
            raise FonteSemResposta(
                f"rastreador não serviu vocabulário de estados em {url}: HTTP {exc.code}"
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise FonteSemResposta(
                f"rastreador indisponível ao ler vocabulário de estados em {url}: {exc}"
            ) from exc
        estados = dados.get("estados") if isinstance(dados, Mapping) else None
        if not isinstance(estados, list) or not estados:
            raise FonteSemResposta(
                f"vocabulário de estados vazio ou mal formado em {url}"
            )
        return tuple(item for item in estados if isinstance(item, Mapping))
    raise FonteSemResposta(f"rota de registro de estados não encontrada em {raiz}")


def estados_avancados_do_vocabulario(
    estados: Sequence[Mapping[str, Any]],
) -> frozenset[str]:
    """Deriva os estados avançados a partir da ordem dos marcos no vocabulário vivo."""
    pisos: dict[str, int] = {}
    for item in estados:
        slug = _normalizar_estado(str(item.get("estado") or ""))
        classe = _normalizar_estado(str(item.get("classe") or ""))
        ordem = item.get("ordem")
        if not isinstance(ordem, int):
            continue
        if classe in _MARCO_POR_CLASSE and slug == _MARCO_POR_CLASSE[classe]:
            pisos[classe] = ordem

    faltam = sorted(set(_MARCO_POR_CLASSE) - set(pisos))
    if faltam:
        raise FonteSemResposta(
            f"vocabulário do rastreador sem marco de fluxo para classe(s): {', '.join(faltam)}"
        )

    avancados: set[str] = set()
    for item in estados:
        classe = _normalizar_estado(str(item.get("classe") or ""))
        ordem = item.get("ordem")
        if classe not in pisos or not isinstance(ordem, int) or ordem < pisos[classe]:
            continue
        for campo in ("estado", "nome"):
            norm = _normalizar_estado(str(item.get(campo) or ""))
            if norm:
                avancados.add(norm)
    return frozenset(avancados)


def avancou(
    estado: str,
    *,
    estados_avancados: AbstractSet[str] | None = None,
    vocabulario_estados: LeitorVocabulario | None = None,
) -> bool:
    """O estado do card já chegou a em-execucao (ou em-mitigacao) ou a estado posterior?"""
    norm = _normalizar_estado(estado)
    if not norm:
        return False
    if estados_avancados is None:
        leitor = vocabulario_estados or carregar_vocabulario_estados
        conjunto = estados_avancados_do_vocabulario(leitor())
    else:
        conjunto = frozenset(_normalizar_estado(item) for item in estados_avancados if item)
    return norm in conjunto


def _ref_main(rodar_git: RodarGit) -> str:
    for ref in ("origin/main", "main", "refs/remotes/origin/main", "refs/heads/main"):
        proc = rodar_git("rev-parse", "--verify", f"{ref}^{{commit}}")
        if proc.returncode == 0 and proc.stdout.strip():
            return ref
    raise FonteSemResposta("nem origin/main nem main resolvem na árvore julgada")


def citacoes_do_card(numero: str, rodar_git: RodarGit) -> tuple[list[str], list[str]]:
    """(shas de main que citam #<n> na janela, ramos fabrica/<n>-*)."""
    ref = _ref_main(rodar_git)
    log = rodar_git(
        "log",
        ref,
        f"--since={JANELA_DIAS}.days.ago",
        "-E",
        "--grep",
        rf"#{numero}\b",
        "--format=%H",
    )
    if log.returncode != 0:
        raise FonteSemResposta(f"git log falhou ao buscar #{numero}: {log.stderr.strip()[:200]}")
    shas = [ln.strip() for ln in log.stdout.splitlines() if ln.strip()]
    br = rodar_git("branch", "-a", "--list", f"*fabrica/{numero}-*")
    if br.returncode != 0:
        raise FonteSemResposta(
            f"git branch falhou ao listar ramos de #{numero}: {br.stderr.strip()[:200]}"
        )
    ramos = [ln.strip().lstrip("* ").strip() for ln in br.stdout.splitlines() if ln.strip()]
    return shas, ramos


def verificar_card_contra_commit(
    numero: str,
    *,
    rodar_git: RodarGit,
    estado_do_card: Callable[[str], str | None],
    nome_alvo: str | None = None,
    vocabulario_estados: LeitorVocabulario | None = None,
) -> list[Apontamento]:
    """Aponta CC1 quando commit ou ramo cita o card e o rastreador ainda não o pôs em execução."""
    numero = numero.strip().lstrip("#")
    shas, ramos = citacoes_do_card(numero, rodar_git)
    if not shas and not ramos:
        return []
    estado = str(estado_do_card(numero) or "").strip()
    if avancou(estado, vocabulario_estados=vocabulario_estados):
        return []
    motivo = f"CC1 commit ou ramo cita #{numero}, mas o rastreador diz «{estado or 'sem estado'}»"
    if shas:
        motivo += f" (sha {shas[0][:7]})"
    if ramos:
        motivo += f"; ramo(s): {', '.join(ramos[:3])}"
    return [
        Apontamento(
            nome_alvo or f"card:{numero}",
            1,
            motivo,
            CURA_CC1,
            severidade="bloqueante",
            id="CC1",
        )
    ]
