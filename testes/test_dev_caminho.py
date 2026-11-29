# componente: componente:verbo-repo
"""Testes do caminho até a `main` (`sincronizar`, `base` e `mesclar`) (#4499.t4).

Usa repositório git nu local no papel do forge e dublês apenas para `Mudancas` e `Passes`.
"""
from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
LIB = RAIZ / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from dev.borda import ContextoChamadaDev, executar_chamada
from dev.forge import ConfigForge, Forge
from dev.portas import EstadoMudanca, MoradaSemResposta, PasseGuarda

_TAM_SHA = 40
_TIMEOUT_GIT_TESTE_S = 30
_SAIDA_USO = 2
_SAIDA_INDETERMINAVEL = 5
_ENV_GIT_TESTE = {
    "GIT_AUTHOR_NAME": "Teste Dev",
    "GIT_AUTHOR_EMAIL": "teste@platafirma.interno",
    "GIT_COMMITTER_NAME": "Teste Dev",
    "GIT_COMMITTER_EMAIL": "teste@platafirma.interno",
}


class DubleMudancas:
    """Dublê de `Mudancas` com falha injetável em `juntada`."""

    def __init__(self, *, falhar_em_juntada: bool = False) -> None:
        self.estados: dict[tuple[str, str], EstadoMudanca] = {}
        self.transicoes: list[tuple[EstadoMudanca | None, EstadoMudanca]] = []
        self.falhar_em_juntada = falhar_em_juntada

    def estado(self, repositorio: str, card: str) -> EstadoMudanca | None:
        return self.estados.get((repositorio, card))

    def transitar(self, repositorio: str, card: str, de: EstadoMudanca | None, para: EstadoMudanca, pedido: str | None = None) -> EstadoMudanca:
        if self.falhar_em_juntada and para == "juntada":
            raise MoradaSemResposta("falha simulada pós-push")
        if self.estados.get((repositorio, card)) == para:
            return para
        self.estados[(repositorio, card)] = para
        self.transicoes.append((de, para))
        return para


class DublePasses:
    """Dublê em memória da porta `Passes`."""

    def __init__(self) -> None:
        self._passes: dict[tuple[str, str], PasseGuarda] = {}

    def definir(self, guarda: str, sha: str, resultado: str, *, catraca_fim: str | None = None) -> None:
        self._passes[(guarda, sha)] = PasseGuarda(
            guarda=guarda,
            resultado=resultado,  # type: ignore[arg-type]
            catraca_fim=catraca_fim,
        )

    def passe(self, guarda: str, sha: str) -> PasseGuarda:
        return self._passes.get((guarda, sha), PasseGuarda(guarda=guarda, resultado="ausente"))


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **_ENV_GIT_TESTE},
        timeout=_TIMEOUT_GIT_TESTE_S,
    )
    return proc.stdout.strip()


def _criar_forge(tmp_path: Path) -> tuple[Path, Path, str]:
    bare = tmp_path / "forge" / "platafirma-demo.git"
    bare.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--bare", "--initial-branch=main", str(bare)], check=True, capture_output=True, timeout=_TIMEOUT_GIT_TESTE_S)
    outro = tmp_path / "outro-clone"
    subprocess.run(["git", "clone", str(bare), str(outro)], check=True, capture_output=True, timeout=_TIMEOUT_GIT_TESTE_S)
    _git(outro, "checkout", "-b", "main")
    (outro / "app.txt").write_text("linha 1\n", encoding="utf-8")
    _git(outro, "add", "app.txt")
    _git(outro, "commit", "-m", "chore: base")
    _git(outro, "push", "-u", "origin", "main")
    return bare, outro, _git(outro, "rev-parse", "HEAD")


def _avancar_main_remota(outro: Path, arquivo: str, conteudo: str, msg: str) -> str:
    (outro / arquivo).write_text(conteudo, encoding="utf-8")
    _git(outro, "add", arquivo)
    _git(outro, "commit", "-m", msg)
    _git(outro, "push", "origin", "main")
    return _git(outro, "rev-parse", "HEAD")


def _rodar(
    argv: list[str],
    *,
    bdir: Path,
    forge: Forge,
    mudancas: DubleMudancas,
    passes: DublePasses,
    stdin_texto: str = "",
) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    env = {**os.environ, **_ENV_GIT_TESTE, "PLATAFIRMA_BANCADA": str(bdir), "PF_CADEIRA": "engenharia"}
    rc = executar_chamada(
        argv,
        ContextoChamadaDev(
            stdin=io.StringIO(stdin_texto),
            stdout=out,
            stderr=err,
            env=env,
            forge=forge,
            mudancas=mudancas,
            passes=passes,
            arvore=RAIZ,
        ),
    )
    return rc, out.getvalue(), err.getvalue()


def _erro_json(stderr: str) -> dict[str, str]:
    linhas = [ln for ln in stderr.splitlines() if ln.strip()]
    return json.loads(linhas[-1])["erro"]


def test_sincronizar_recusa_arvore_suja_passes_invalidos_e_catraca_vencida(tmp_path: Path) -> None:
    bare, outro, _ = _criar_forge(tmp_path)
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare)}))
    mud = DubleMudancas()
    passes = DublePasses()
    bdir = tmp_path / "bancada"

    assert _rodar(["abrir", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)[0] == 0
    wt = bdir / "wt" / "platafirma-demo" / "engenharia" / "4499"
    (wt / "feat.txt").write_text("novo\n", encoding="utf-8")
    rc, out, _ = _rodar(["commitar", "bancada", "platafirma-demo", "4499", "feat.txt"], bdir=bdir, forge=forge, mudancas=mud, passes=passes, stdin_texto="feat: novo")
    assert rc == 0
    sha_ramo = out.splitlines()[0]

    _avancar_main_remota(outro, "outro.txt", "main andou\n", "chore: main avancou")

    # 1. Árvore rastreada suja -> 2 arvore-suja sem tocar no ramo
    (wt / "feat.txt").write_text("editado sem commit\n", encoding="utf-8")
    rc, _, err = _rodar(["sincronizar", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == _SAIDA_USO
    assert _erro_json(err)["codigo"] == "arvore-suja"
    assert _git(wt, "rev-parse", "HEAD") == sha_ramo
    (wt / "feat.txt").write_text("novo\n", encoding="utf-8")

    # 2. Sem passe -> 2 veredito-ausente
    rc, _, err = _rodar(["sincronizar", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == _SAIDA_USO
    assert _erro_json(err)["codigo"] == "veredito-ausente"

    # 3. Passe = nao -> 2 guarda-recusou
    passes.definir("admissao", sha_ramo, "nao")
    rc, _, err = _rodar(["sincronizar", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == _SAIDA_USO
    assert _erro_json(err)["codigo"] == "guarda-recusou"
    assert _erro_json(err)["onde"] == "admissao"

    # 4. Passe = nao-sei-na-catraca com data vencida -> 2 guarda-inconclusiva
    passes.definir("admissao", sha_ramo, "nao-sei-na-catraca", catraca_fim="2020-01-01")
    rc, _, err = _rodar(["sincronizar", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == _SAIDA_USO
    assert _erro_json(err)["codigo"] == "guarda-inconclusiva"

    # 5. Catraca vigente + arquivo solto fora do commit candidato
    (wt / "rascunho-solto.txt").write_text("fora do commit\n", encoding="utf-8")
    passes.definir("admissao", sha_ramo, "nao-sei-na-catraca", catraca_fim="2099-12-31")
    rc, out, err = _rodar(["sincronizar", "bancada", "platafirma-demo", "4499", "--json"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == 0, err
    sha_cand = json.loads(out)["sha"]
    assert sha_cand != sha_ramo
    assert "rascunho-solto.txt" not in _git(wt, "ls-tree", "-r", "--name-only", sha_cand)


def test_fluxo_completo_sincronizar_julgada_base_e_mesclar_com_pre_push(tmp_path: Path) -> None:
    bare, outro, _ = _criar_forge(tmp_path)
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare)}))
    mud = DubleMudancas()
    passes = DublePasses()
    bdir = tmp_path / "bancada"

    assert _rodar(["abrir", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)[0] == 0
    wt = bdir / "wt" / "platafirma-demo" / "engenharia" / "4499"

    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    pre_push = hooks_dir / "pre-push"
    pre_push.write_text("#!/bin/sh\necho 'gancho hostil' >&2\nexit 1\n", encoding="utf-8")
    pre_push.chmod(pre_push.stat().st_mode | stat.S_IXUSR)
    _git(wt, "config", "core.hooksPath", str(hooks_dir))

    (wt / "modulo.py").write_text("x = 1\n", encoding="utf-8")
    rc, out, _ = _rodar(["commitar", "bancada", "platafirma-demo", "4499", "modulo.py"], bdir=bdir, forge=forge, mudancas=mud, passes=passes, stdin_texto="feat: modulo")
    assert rc == 0
    sha_v1 = out.splitlines()[0]

    mud.estados[("platafirma-demo", "4499")] = "julgada"
    passes.definir("admissao", sha_v1, "sim")
    rc, out, err = _rodar(["sincronizar", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == 0, err
    sha_cand = out.splitlines()[0]
    assert ("julgada", "escrita") in mud.transicoes

    rc, _, err = _rodar(["base", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == _SAIDA_USO
    assert _erro_json(err)["codigo"] == "veredito-ausente"

    passes.definir("sincronizacao", sha_cand, "sim")
    _avancar_main_remota(outro, "paralelo.txt", "concorrente\n", "chore: concorrente")
    rc, _, err = _rodar(["base", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == _SAIDA_USO
    assert _erro_json(err)["codigo"] == "main-andou"
    assert mud.estado("platafirma-demo", "4499") == "escrita"

    passes.definir("admissao", sha_cand, "sim")
    rc, out, err = _rodar(["sincronizar", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == 0, err
    sha_cand2 = out.splitlines()[0]

    passes.definir("sincronizacao", sha_cand2, "sim")
    rc, out, err = _rodar(["base", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == 0, err
    assert out.splitlines()[0] == sha_cand2
    assert mud.estado("platafirma-demo", "4499") == "julgada"
    n_trans = len(mud.transicoes)
    assert _rodar(["base", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)[0] == 0
    assert len(mud.transicoes) == n_trans

    main_antes = _git(bare, "rev-parse", "refs/heads/main")
    rc, _, err = _rodar(["mesclar", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == _SAIDA_USO
    assert _erro_json(err)["codigo"] == "veredito-ausente"
    assert _git(bare, "rev-parse", "refs/heads/main") == main_antes

    passes.definir("subida", sha_cand2, "sim")
    rc, out, err = _rodar(["mesclar", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == 0, err
    assert out.splitlines()[0] == sha_cand2
    assert _git(bare, "rev-parse", "refs/heads/main") == sha_cand2
    assert mud.estado("platafirma-demo", "4499") == "juntada"
    assert not wt.exists()


def test_conflito_e_retomada_no_sincronizar(tmp_path: Path) -> None:
    bare, outro, _ = _criar_forge(tmp_path)
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare)}))
    mud = DubleMudancas()
    passes = DublePasses()
    bdir = tmp_path / "bancada"

    assert _rodar(["abrir", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)[0] == 0
    wt = bdir / "wt" / "platafirma-demo" / "engenharia" / "4499"

    (wt / "app.txt").write_text("versao da bancada\n", encoding="utf-8")
    rc, out, _ = _rodar(["commitar", "bancada", "platafirma-demo", "4499", "app.txt"], bdir=bdir, forge=forge, mudancas=mud, passes=passes, stdin_texto="feat: bancada")
    assert rc == 0
    sha_ramo = out.splitlines()[0]

    sha_main_nova = _avancar_main_remota(outro, "app.txt", "versao da main\n", "chore: main")
    passes.definir("admissao", sha_ramo, "sim")

    rc, _, err = _rodar(["sincronizar", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == _SAIDA_USO
    erro = _erro_json(err)
    assert erro["codigo"] == "conflito"
    assert "app.txt" in erro["recebido"]
    assert _git(bare, "rev-parse", "refs/heads/main") == sha_main_nova

    (wt / "app.txt").write_text("versao combinada\n", encoding="utf-8")
    _git(wt, "add", "app.txt")
    rc, out, err = _rodar(["sincronizar", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == 0, err
    assert len(out.splitlines()[0]) == _TAM_SHA


def test_mesclar_corrida_commit_extra_e_repeticao_pos_push(tmp_path: Path) -> None:
    bare, outro, _ = _criar_forge(tmp_path)
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare)}))
    mud = DubleMudancas(falhar_em_juntada=True)
    passes = DublePasses()
    bdir = tmp_path / "bancada"

    assert _rodar(["abrir", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)[0] == 0
    wt = bdir / "wt" / "platafirma-demo" / "engenharia" / "4499"
    (wt / "x.txt").write_text("v1\n", encoding="utf-8")
    _, out, _ = _rodar(["commitar", "bancada", "platafirma-demo", "4499", "x.txt"], bdir=bdir, forge=forge, mudancas=mud, passes=passes, stdin_texto="feat: x")
    sha1 = out.splitlines()[0]
    passes.definir("admissao", sha1, "sim")
    _, out, _ = _rodar(["sincronizar", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    sha_cand = out.splitlines()[0]
    passes.definir("sincronizacao", sha_cand, "sim")
    passes.definir("subida", sha_cand, "sim")

    # Commit extra feito depois do sincronizar -> mesclar recusa com veredito-ausente
    (wt / "y.txt").write_text("extra\n", encoding="utf-8")
    _, out_y, _ = _rodar(["commitar", "bancada", "platafirma-demo", "4499", "y.txt"], bdir=bdir, forge=forge, mudancas=mud, passes=passes, stdin_texto="feat: extra")
    sha_extra = out_y.splitlines()[0]
    rc, _, err = _rodar(["mesclar", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == _SAIDA_USO
    assert _erro_json(err)["codigo"] == "veredito-ausente"

    # Corrida: main anda no forge antes do push do mesclar -> 2 main-andou
    passes.definir("sincronizacao", sha_extra, "sim")
    passes.definir("subida", sha_extra, "sim")
    _avancar_main_remota(outro, "corrida.txt", "ganhou\n", "chore: corrida")
    rc, _, err = _rodar(["mesclar", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == _SAIDA_USO
    assert _erro_json(err)["codigo"] == "main-andou"

    # Ressincroniza, deixa sobra não rastreada e simula falha pós-push -> 5 juncao-incompleta
    passes.definir("admissao", sha_extra, "sim")
    _, out, _ = _rodar(["sincronizar", "bancada", "platafirma-demo", "4499"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    sha_final = out.splitlines()[0]
    passes.definir("sincronizacao", sha_final, "sim")
    passes.definir("subida", sha_final, "escape")
    (wt / "sobra-final.txt").write_text("guardar no resgate\n", encoding="utf-8")

    rc, _, err = _rodar(["mesclar", "bancada", "platafirma-demo", "4499", "--pedido", "p1"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == _SAIDA_INDETERMINAVEL
    assert _erro_json(err)["codigo"] == "juncao-incompleta"
    assert _git(bare, "rev-parse", "refs/heads/main") == sha_final

    # Repete após recuperar a morada -> converge com "já juntada" sem novo push e com sobra salva
    mud.falhar_em_juntada = False
    rc, out, err = _rodar(["mesclar", "bancada", "platafirma-demo", "4499", "--pedido", "p1"], bdir=bdir, forge=forge, mudancas=mud, passes=passes)
    assert rc == 0, err
    assert "já juntada" in out.splitlines()[0]
    assert sha_final in out.splitlines()[0]
    assert mud.estado("platafirma-demo", "4499") == "juntada"
    assert not wt.exists()
    refs_forge = _git(bare, "for-each-ref", "--format=%(refname:short)", "refs/heads/").splitlines()
    assert any(r.startswith("wip/engenharia/4499-") for r in refs_forge)
