# componente: componente:verbo-repo
"""Apoio compartilhado (repositório nu local e executor em processo) para testes do verbo `dev`."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parents[1]
LIB = RAIZ / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from dev.borda import ContextoChamadaDev, executar_chamada
from dev.forge import ConfigForge, Forge
from dev.portas import EstadoMudanca, MoradaSemResposta, PasseGuarda

TAM_SHA = 40
SAIDA_NEGATIVA = 1
SAIDA_USO = 2
SAIDA_DEP = 3
SAIDA_ACESSO = 4
SAIDA_INDETERMINAVEL = 5
TIMEOUT_GIT_TESTE_S = 30
ENV_GIT_TESTE: dict[str, str] = {
    "GIT_AUTHOR_NAME": "Teste Dev",
    "GIT_AUTHOR_EMAIL": "teste@platafirma.interno",
    "GIT_COMMITTER_NAME": "Teste Dev",
    "GIT_COMMITTER_EMAIL": "teste@platafirma.interno",
}


class DubleMudancas:
    """Dublê em memória da porta `Mudancas` com histórico e falha opcional em `juntada`."""

    def __init__(self, *, falhar_em_juntada: bool = False, componente_inicial: str | None = "componente:demo") -> None:
        self.estados: dict[tuple[str, str], EstadoMudanca] = {}
        self.altera: dict[tuple[str, str], frozenset[str]] = {}
        # Os testes que não tratam do primeiro commit partem de uma mudança já ligada a um componente.
        self.componente_inicial = componente_inicial
        self.historico: list[tuple[str, str, EstadoMudanca | None, EstadoMudanca, str | None]] = []
        self.falhar_em_juntada = falhar_em_juntada

    def estado(self, repositorio: str, card: str) -> EstadoMudanca | None:
        return self.estados.get((repositorio, card))

    def transitar(self, repositorio: str, card: str, de: EstadoMudanca | None, para: EstadoMudanca, pedido: str | None = None) -> EstadoMudanca:
        if self.falhar_em_juntada and para == "juntada":
            raise MoradaSemResposta("falha simulada pós-push")
        if self.estados.get((repositorio, card)) == para:
            return para
        self.estados[(repositorio, card)] = para
        self.historico.append((repositorio, card, de, para, pedido))
        return para

    def componentes(self, repositorio: str, card: str) -> frozenset[str]:
        padrao = frozenset({self.componente_inicial}) if self.componente_inicial else frozenset()
        return self.altera.get((repositorio, card), padrao)

    def ligar_componentes(
        self, repositorio: str, card: str, componentes: frozenset[str], pedido: str | None = None
    ) -> frozenset[str]:
        del pedido
        todos = self.componentes(repositorio, card) | componentes
        self.altera[(repositorio, card)] = todos
        return todos


class DublePasses:
    """Dublê em memória da porta `Passes`."""

    def __init__(self) -> None:
        self._passes: dict[tuple[str, str], tuple[str | None, PasseGuarda]] = {}
        self.consultas: list[tuple[str, str, str]] = []

    def definir(
        self,
        guarda: str,
        sha: str,
        resultado: str,
        *,
        catraca_fim: str | None = None,
        repositorio: str | None = None,
    ) -> None:
        """Grava o passe; com `repositorio`, só responde ao alvo daquele repositório."""
        self._passes[(guarda, sha)] = (
            repositorio,
            PasseGuarda(
                guarda=guarda,
                resultado=resultado,  # type: ignore[arg-type]
                catraca_fim=catraca_fim,
            ),
        )

    def passe(self, guarda: str, repositorio: str, sha: str) -> PasseGuarda:
        self.consultas.append((guarda, repositorio, sha))
        gravado = self._passes.get((guarda, sha))
        if gravado is None or (gravado[0] is not None and gravado[0] != repositorio):
            return PasseGuarda(guarda=guarda, resultado="ausente")
        return gravado[1]


@dataclass(frozen=True, slots=True)
class AmbienteTesteDev:
    """Ambiente isolado de execução em processo para testes do verbo `dev`."""

    bancada_dir: Path
    forge: Forge
    mudancas: DubleMudancas | None = None
    passes: DublePasses | None = None
    arquivos_sessao: Any = None
    usar_escritor: bool = False
    usar_adaptadores: bool = False

    def rodar(
        self,
        argv: list[str],
        *,
        stdin_texto: str = "",
        env_extra: Mapping[str, str] | None = None,
    ) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        env = {
            **os.environ,
            **ENV_GIT_TESTE,
            "PLATAFIRMA_BANCADA": str(self.bancada_dir),
            "PF_CADEIRA": "engenharia",
        }
        if env_extra:
            env.update(env_extra)
        rc = executar_chamada(
            argv,
            ContextoChamadaDev(
                stdin=io.StringIO(stdin_texto),
                stdout=out,
                stderr=err,
                env=env,
                forge=self.forge,
                mudancas=self.mudancas,
                passes=self.passes,
                arquivos_sessao=self.arquivos_sessao,
                arvore=RAIZ,
                usar_escritor=self.usar_escritor,
                usar_adaptadores=self.usar_adaptadores,
            ),
        )
        return rc, out.getvalue(), err.getvalue()


def git_teste(cwd: Path, *args: str, env_extra: Mapping[str, str] | None = None) -> str:
    """Executa git com identidade determinística e timeout fixo."""
    env = {**os.environ, **ENV_GIT_TESTE}
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
        env=env,
        timeout=TIMEOUT_GIT_TESTE_S,
    )
    return proc.stdout.strip()


def criar_forge_local(
    tmp_path: Path,
    nome: str = "platafirma-demo",
    *,
    arquivo_inicial: str = "README.md",
    conteudo_inicial: str | None = None,
) -> tuple[Path, Path, str]:
    """Cria repositório nu local com commit inicial em `main` e devolve `(bare, clone_semente, sha)`."""
    bare = tmp_path / "forge" / f"{nome}.git"
    bare.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "--bare", "--initial-branch=main", str(bare)],
        check=True,
        capture_output=True,
        timeout=TIMEOUT_GIT_TESTE_S,
    )
    semente = tmp_path / f"semente-{nome}"
    subprocess.run(
        ["git", "clone", str(bare), str(semente)],
        check=True,
        capture_output=True,
        timeout=TIMEOUT_GIT_TESTE_S,
    )
    git_teste(semente, "checkout", "-b", "main")
    texto = conteudo_inicial if conteudo_inicial is not None else f"# {nome}\nlinha 2\nlinha 3\n"
    (semente / arquivo_inicial).write_text(texto, encoding="utf-8")
    git_teste(semente, "add", arquivo_inicial)
    git_teste(semente, "commit", "-m", "chore: commit inicial")
    git_teste(semente, "push", "-u", "origin", "main")
    return bare, semente, git_teste(semente, "rev-parse", "HEAD")


def criar_ambiente(
    tmp_path: Path,
    urls: Mapping[str, str],
    *,
    mudancas: DubleMudancas | None = None,
    passes: DublePasses | None = None,
) -> AmbienteTesteDev:
    """Monta `AmbienteTesteDev` com `Forge` apontando para os repositórios locais."""
    return AmbienteTesteDev(
        bancada_dir=tmp_path / "bancada",
        forge=Forge(ConfigForge(urls_familias=urls)),
        mudancas=mudancas,
        passes=passes,
    )


def erro_json(stderr: str) -> dict[str, str]:
    """Lê e valida a linha final JSON de seis campos canônicos em `stderr`."""
    linhas = [ln for ln in stderr.splitlines() if ln.strip()]
    assert linhas, f"stderr vazio: {stderr!r}"
    obj = json.loads(linhas[-1])
    assert "erro" in obj
    assert list(obj["erro"].keys()) == ["codigo", "onde", "recebido", "regra", "cura", "proximo"]
    return obj["erro"]
