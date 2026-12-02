# componente: componente:verbo-repo
"""Trava de testes no verbo `dev`: separa branches de story de branches de teste.

Regras impostas:
- Em branch de story (`fabrica/*`), é proibido criar ou alterar arquivos de teste e listas
  de portão (`VERDES`, `AUTOTESTES`) em `dev gravar`, `dev commitar` e `dev mesclar`.
- Abertura de branch de teste (`teste/<card>` via `dev abrir --teste`) nasce fechada por
  padrão até liberação expressa no host (`testes-liberados.ativo`).
- Quando liberada, `dev abrir --teste` exige card dedicado de teste aprovado no rastreador
  e exclusão mútua com bancadas de story (nos dois sentidos), e `teste/<card>` só aceita
  arquivos de teste e portão.
"""
from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .portas import DetalheErro, ErroDev

_SAIDA_ACESSO = 4
_ARQUIVO_LIBERACAO_PADRAO = "/srv/platafirma/casa/var/run/pontos/testes-liberados.ativo"
_TAREFAS_BASE_PADRAO = "http://127.0.0.1:8120/api"
_DIRS_TESTE = frozenset({"testes", "tests", "__tests__", "test"})
_NOMES_PORTAO = frozenset({"VERDES", "AUTOTESTES", "conftest.py"})
_PREFIXOS_TESTE = ("test_", "prova_")
_SUFIXOS_TESTE = (
    "_test.py",
    "_test.go",
    "_test.ts",
    "_test.js",
    ".test.ts",
    ".test.tsx",
    ".test.js",
    ".test.jsx",
    ".test.mjs",
    ".spec.ts",
    ".spec.tsx",
    ".spec.js",
    ".spec.jsx",
    ".spec.mjs",
)
_ESTADOS_CARD_TESTE = frozenset({"em-execucao", "priorizada"})


def eh_ramo_teste(ramo: str) -> bool:
    """Indica se o ramo git é uma branch dedicada de criação de testes."""
    return ramo.startswith("teste/")


def eh_caminho_de_teste(caminho: str) -> bool:
    """Indica se o caminho pertence a testes ou listas de portão de testes."""
    norm = caminho.replace("\\", "/").lstrip("./")
    if not norm:
        return False
    partes = [p for p in norm.split("/") if p]
    if not partes:
        return False
    nome = partes[-1]
    if any(p in _DIRS_TESTE for p in partes[:-1]):
        return True
    if nome in _NOMES_PORTAO:
        return True
    if any(nome.startswith(pref) for pref in _PREFIXOS_TESTE):
        return True
    return any(nome.endswith(suf) for suf in _SUFIXOS_TESTE)


def testes_suspensos(env: Mapping[str, str] | None = None) -> bool:
    """Retorna True enquanto a criação de testes estiver suspensa por decisão do dono."""
    fonte = env if env is not None else os.environ
    if fonte.get("PF_TESTES_LIBERADOS") == "0":
        return True
    caminho = fonte.get("PF_TESTES_LIBERADOS_ARQUIVO", _ARQUIVO_LIBERACAO_PADRAO).strip()
    if not caminho:
        return True
    return not Path(caminho).is_file()


def _ramo_de_wt(wt: Path) -> str:
    proc = subprocess.run(
        ["git", "-C", str(wt), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


def listar_bancadas_por_modo(raiz: Path) -> tuple[list[str], list[str]]:
    """Retorna `(stories_abertas, testes_abertos)` sob `raiz/wt`."""
    stories: list[str] = []
    testes: list[str] = []
    wt_root = raiz / "wt"
    if not wt_root.is_dir():
        return stories, testes
    for repo_dir in sorted(wt_root.iterdir()):
        if not repo_dir.is_dir() or repo_dir.name.startswith("."):
            continue
        for wt in sorted(repo_dir.iterdir()):
            if not wt.is_dir() or not (wt / ".git").exists():
                continue
            ramo = _ramo_de_wt(wt)
            rotulo = f"{repo_dir.name} {wt.name} ({ramo or '?'})"
            if eh_ramo_teste(ramo):
                testes.append(rotulo)
            elif ramo.startswith("fabrica/"):
                stories.append(rotulo)
    return stories, testes


def _card_eh_dedicado_a_teste(dados: Mapping[str, Any]) -> bool:
    if str(dados.get("tipo_demanda") or "").strip().lower() == "teste":
        return True
    if str(dados.get("origem") or "").strip().lower() == "teste":
        return True
    titulo = str(dados.get("titulo") or "").lower()
    descricao = str(dados.get("descricao") or "").lower()
    return "[teste]" in titulo or "modo: teste" in descricao


def verificar_card_de_teste(card: str, env: Mapping[str, str] | None = None) -> None:
    """Confere no rastreador que o card existe e está autorizado como card dedicado de teste."""
    fonte = env if env is not None else os.environ
    base = fonte.get("TAREFAS_BASE", _TAREFAS_BASE_PADRAO).rstrip("/")
    url = f"{base}/itens/{card}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            dados = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ErroDev(
            _SAIDA_ACESSO,
            "card-nao-autorizado-para-teste",
            DetalheErro(
                onde="dev trava-testes",
                recebido=card,
                regra="Branch de teste exige conferência de card dedicado de teste no rastreador.",
                cura="Confirme o número do card de teste e a disponibilidade do rastreador.",
                proximo=f"tarefas ler {card}",
            ),
        ) from exc
    estado = str(dados.get("estado") or "").strip().lower()
    if estado not in _ESTADOS_CARD_TESTE or not _card_eh_dedicado_a_teste(dados):
        raise ErroDev(
            _SAIDA_ACESSO,
            "card-nao-autorizado-para-teste",
            DetalheErro(
                onde="dev trava-testes",
                recebido=f"card {card} (estado={estado or '?'})",
                regra="Branch de teste só pode abrir e mesclar para card dedicado de teste aprovado pelo dono em execução.",
                cura="Use um card de teste aprovado (com tipo_demanda=teste ou marcador [teste]); story de código não abre branch de teste.",
                proximo=f"tarefas ler {card}",
            ),
        )


def validar_abertura_modo(
    raiz: Path,
    card: str,
    *,
    modo_teste: bool,
    env: Mapping[str, str] | None = None,
) -> None:
    """Valida a abertura de bancada contra a trava global, autorização do card e exclusão mútua."""
    stories, testes = listar_bancadas_por_modo(raiz)
    if modo_teste:
        if testes_suspensos(env):
            raise ErroDev(
                _SAIDA_ACESSO,
                "testes-suspensos",
                DetalheErro(
                    onde="dev abrir",
                    recebido=f"--teste {card}",
                    regra="A criação de testes está suspensa por decisão do dono; nenhuma cadeira pode abrir branch de teste.",
                    cura="Trabalhe sem criar testes até liberação expressa do dono.",
                    proximo="dev estado bancada",
                ),
            )
        if stories:
            raise ErroDev(
                _SAIDA_ACESSO,
                "bancada-story-aberta",
                DetalheErro(
                    onde="dev abrir",
                    recebido=", ".join(stories[:5]),
                    regra="Não é permitido abrir branch de teste enquanto houver bancada de story aberta para a cadeira.",
                    cura="Mescle ou descarte as bancadas de story abertas antes de abrir branch de teste.",
                    proximo="dev estado bancada",
                ),
            )
        verificar_card_de_teste(card, env)
        return

    if testes:
        raise ErroDev(
            _SAIDA_ACESSO,
            "bancada-teste-aberta",
            DetalheErro(
                onde="dev abrir",
                recebido=", ".join(testes[:5]),
                regra="Não é permitido abrir branch de story enquanto houver bancada de teste aberta para a cadeira.",
                cura="Mescle ou descarte a bancada de teste aberta antes de abrir story.",
                proximo="dev estado bancada",
            ),
        )


def validar_escrita_caminho(
    ramo: str,
    caminho: str,
    ato: str,
    *,
    env: Mapping[str, str] | None = None,
) -> None:
    """Impede gravar teste em branch de story e impede gravar código de produção em branch de teste."""
    eh_teste = eh_caminho_de_teste(caminho)
    if eh_ramo_teste(ramo):
        if testes_suspensos(env):
            raise ErroDev(
                _SAIDA_ACESSO,
                "testes-suspensos",
                DetalheErro(
                    onde=f"dev {ato}",
                    recebido=caminho,
                    regra="A criação de testes está suspensa por decisão do dono.",
                    cura="Aguarde liberação expressa do dono antes de alterar branch de teste.",
                    proximo="dev estado bancada",
                ),
            )
        if not eh_teste:
            raise ErroDev(
                _SAIDA_ACESSO,
                "codigo-proibido-em-branch-de-teste",
                DetalheErro(
                    onde=f"dev {ato}",
                    recebido=caminho,
                    regra="Branch de teste (teste/*) só pode alterar arquivos de teste e listas de portão.",
                    cura="Mantenha mudanças de código de produção numa branch de story (fabrica/*).",
                    proximo="dev estado bancada",
                ),
            )
        return

    if eh_teste:
        raise ErroDev(
            _SAIDA_ACESSO,
            "teste-proibido-em-story",
            DetalheErro(
                onde=f"dev {ato}",
                recebido=caminho,
                regra="É proibido criar ou alterar arquivos de teste e listas de portão (VERDES, AUTOTESTES) em branch de story.",
                cura="Não crie nem pendure testes em branch de story; testes só entram em branch dedicada após liberação do dono.",
                proximo="dev estado bancada",
            ),
        )


def validar_mudancas_ramo(
    ramo: str,
    mudancas: Sequence[tuple[str, str]],
    ato: str,
    *,
    card: str | None = None,
    env: Mapping[str, str] | None = None,
) -> None:
    """Valida a lista `(status, caminho)` em `dev commitar` e `dev mesclar`."""
    if eh_ramo_teste(ramo):
        if testes_suspensos(env):
            raise ErroDev(
                _SAIDA_ACESSO,
                "testes-suspensos",
                DetalheErro(
                    onde=f"dev {ato}",
                    recebido=ramo,
                    regra="A criação de testes está suspensa por decisão do dono.",
                    cura="Aguarde liberação expressa do dono antes de commitar ou mesclar branch de teste.",
                    proximo="dev estado bancada",
                ),
            )
        if ato == "mesclar" and card:
            verificar_card_de_teste(card, env)
        fora = [cam for _st, cam in mudancas if not eh_caminho_de_teste(cam)]
        if fora:
            raise ErroDev(
                _SAIDA_ACESSO,
                "codigo-proibido-em-branch-de-teste",
                DetalheErro(
                    onde=f"dev {ato}",
                    recebido=", ".join(fora[:5]),
                    regra="Branch de teste (teste/*) só pode conter arquivos de teste e listas de portão.",
                    cura="Remova arquivos fora de testes/portão desta branch antes de prosseguir.",
                    proximo="dev estado bancada",
                ),
            )
        return

    proibidos = [cam for st, cam in mudancas if not st.startswith("D") and eh_caminho_de_teste(cam)]
    if proibidos:
        raise ErroDev(
            _SAIDA_ACESSO,
            "teste-proibido-em-story",
            DetalheErro(
                onde=f"dev {ato}",
                recebido=", ".join(proibidos[:5]),
                regra="É proibido criar ou alterar arquivos de teste e listas de portão (VERDES, AUTOTESTES) em branch de story.",
                cura="Remova os arquivos de teste desta branch de story antes de commitar ou mesclar.",
                proximo="dev estado bancada",
            ),
        )


def parsear_name_status(saida_git: str) -> list[tuple[str, str]]:
    """Converte saída de `git diff --name-status` em pares `(status, caminho)`."""
    pares: list[tuple[str, str]] = []
    for linha in saida_git.splitlines():
        partes = linha.strip().split("\t")
        if len(partes) < 2:
            continue
        status = partes[0].strip()
        caminho = partes[-1].strip()
        if caminho:
            pares.append((status, caminho))
    return pares
