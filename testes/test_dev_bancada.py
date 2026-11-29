# componente: componente:verbo-repo
"""Testes da borda, forge e bancada do verbo `dev` (#4499.t1).

Usa um repositório git nu local no papel do forge (dependência gerenciada local),
clone base e worktree reais, e dublê apenas para a porta `Mudancas`.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
LIB = RAIZ / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from dev.borda import ContextoChamadaDev, executar_chamada
from dev.forge import ConfigForge, Forge
from dev.portas import EstadoMudanca

_TAM_SHA = 40
_TIMEOUT_GIT_TESTE_S = 30
_SAIDA_ERRO_USO = 2
_SAIDA_NEGATIVA = 1
_SAIDA_DEP = 3
_SAIDA_ACESSO = 4
_ENV_GIT_TESTE = {
    "GIT_AUTHOR_NAME": "Teste Dev",
    "GIT_AUTHOR_EMAIL": "teste@platafirma.interno",
    "GIT_COMMITTER_NAME": "Teste Dev",
    "GIT_COMMITTER_EMAIL": "teste@platafirma.interno",
}


class DubleMudancas:
    """Dublê em memória da porta `Mudancas` com histórico de transições."""

    def __init__(self) -> None:
        self.estados: dict[tuple[str, str], EstadoMudanca] = {}
        self.historico: list[tuple[str, str, EstadoMudanca | None, EstadoMudanca, str | None]] = []

    def estado(self, repositorio: str, card: str) -> EstadoMudanca | None:
        return self.estados.get((repositorio, card))

    def transitar(self, repositorio: str, card: str, de: EstadoMudanca | None, para: EstadoMudanca, pedido: str | None = None) -> EstadoMudanca:
        if self.estados.get((repositorio, card)) == para:
            return para
        self.estados[(repositorio, card)] = para
        self.historico.append((repositorio, card, de, para, pedido))
        return para


def _git(cwd: Path, *args: str) -> str:
    env = {**os.environ, **_ENV_GIT_TESTE}
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
        env=env,
        timeout=_TIMEOUT_GIT_TESTE_S,
    )
    return proc.stdout.strip()


def _criar_forge_local(tmp_path: Path, nome: str = "platafirma-demo") -> tuple[Path, str]:
    bare = tmp_path / "forge" / f"{nome}.git"
    bare.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "--bare", "--initial-branch=main", str(bare)],
        check=True,
        capture_output=True,
        timeout=_TIMEOUT_GIT_TESTE_S,
    )
    semente = tmp_path / f"semente-{nome}"
    subprocess.run(
        ["git", "clone", str(bare), str(semente)],
        check=True,
        capture_output=True,
        timeout=_TIMEOUT_GIT_TESTE_S,
    )
    _git(semente, "checkout", "-b", "main")
    (semente / "README.md").write_text(f"# {nome}\nlinha 2\nlinha 3\n", encoding="utf-8")
    _git(semente, "add", "README.md")
    _git(semente, "commit", "-m", "chore: commit inicial")
    _git(semente, "push", "-u", "origin", "main")
    return bare, _git(semente, "rev-parse", "HEAD")


def _rodar(
    argv: list[str],
    *,
    bancada_dir: Path,
    forge: Forge,
    mudancas: DubleMudancas | None = None,
    stdin_texto: str = "",
    arquivos_sessao=None,
    env_extra: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    env = {
        **os.environ,
        **_ENV_GIT_TESTE,
        "PLATAFIRMA_BANCADA": str(bancada_dir),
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
            forge=forge,
            mudancas=mudancas,
            arquivos_sessao=arquivos_sessao,
            arvore=RAIZ,
        ),
    )
    return rc, out.getvalue(), err.getvalue()


def _erro_json(stderr: str) -> dict[str, str]:
    linhas = [ln for ln in stderr.splitlines() if ln.strip()]
    assert linhas, f"stderr vazio: {stderr!r}"
    obj = json.loads(linhas[-1])
    assert "erro" in obj
    assert list(obj["erro"].keys()) == ["codigo", "onde", "recebido", "regra", "cura", "proximo"]
    return obj["erro"]


def test_abrir_nova_ja_aberta_sem_card_e_casa(tmp_path: Path) -> None:
    bare_cod, sha_cod = _criar_forge_local(tmp_path, "platafirma-demo")
    bare_casa, sha_casa = _criar_forge_local(tmp_path, "platafirma-casa")
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare_cod), "platafirma-casa": str(bare_casa)}))
    mud = DubleMudancas()
    bdir = tmp_path / "bancada"

    rc, _, err = _rodar(["abrir", "bancada", "platafirma-demo"], bancada_dir=bdir, forge=forge, mudancas=mud)
    assert rc == _SAIDA_ERRO_USO
    assert _erro_json(err)["codigo"] == "card-ausente"

    rc, _, err = _rodar(["abrir", "bancada", "repo-inexistente", "4499"], bancada_dir=bdir, forge=forge, mudancas=mud)
    assert rc == _SAIDA_ERRO_USO
    assert _erro_json(err)["codigo"] == "repositorio-sem-ficha"

    rc, out, err = _rodar(["abrir", "bancada", "platafirma-demo", "4499"], bancada_dir=bdir, forge=forge, mudancas=mud)
    assert rc == 0, err
    assert out.splitlines()[0] == sha_cod
    assert mud.estado("platafirma-demo", "4499") == "escrita"

    rc, out, err = _rodar(["abrir", "bancada", "platafirma-demo", "4499"], bancada_dir=bdir, forge=forge, mudancas=mud)
    assert rc == 0, err
    assert "já aberta" in out.splitlines()[0]
    assert sha_cod in out.splitlines()[0]

    rc, _, err = _rodar(["abrir", "bancada", "platafirma-casa", "4499"], bancada_dir=bdir, forge=forge, mudancas=mud)
    assert rc == _SAIDA_ERRO_USO
    assert _erro_json(err)["codigo"] == "operacao-fora-do-regime"

    rc, out, err = _rodar(["abrir", "bancada", "platafirma-casa"], bancada_dir=bdir, forge=forge, mudancas=mud)
    assert rc == 0, err
    assert out.splitlines()[0] == sha_casa


def test_ler_bancada_e_arquivo_via_leitura_comum_sem_mutacao(tmp_path: Path) -> None:
    bare, sha = _criar_forge_local(tmp_path)
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare)}))
    mud = DubleMudancas()
    bdir = tmp_path / "bancada"

    assert _rodar(["abrir", "bancada", "platafirma-demo", "4499"], bancada_dir=bdir, forge=forge, mudancas=mud)[0] == 0
    antes = list(mud.historico)

    rc, out, err = _rodar(["ler", "bancada", "platafirma-demo", "4499"], bancada_dir=bdir, forge=forge, mudancas=mud)
    assert rc == 0, err
    assert out.splitlines()[0] == sha
    assert "ramo: engenharia/4499" in out
    assert "arvore: limpa" in out
    assert mud.historico == antes

    # Fatiamento --linhas delegado a lib/leitura
    rc, out_arq, err = _rodar(
        ["ler", "bancada", "platafirma-demo", "4499", "README.md", "--linhas", "2-2"],
        bancada_dir=bdir,
        forge=forge,
        mudancas=mud,
    )
    assert rc == 0, err
    assert len(out_arq.splitlines()[0]) == _TAM_SHA
    assert out_arq.splitlines()[1:] == ["linha 2"]

    # Superfície vedada (.env) bloqueada com saída 4 pela camada comum
    wt = bdir / "wt" / "platafirma-demo" / "engenharia" / "4499"
    (wt / ".env").write_text("SEGREDO=1\n", encoding="utf-8")
    rc, _, err = _rodar(["ler", "bancada", "platafirma-demo", "4499", ".env"], bancada_dir=bdir, forge=forge)
    assert rc == _SAIDA_ACESSO
    assert _erro_json(err)["codigo"] == "acesso-negado"


def test_gravar_com_trecho_versao_divergente_e_superficie_vedada(tmp_path: Path) -> None:
    bare, _ = _criar_forge_local(tmp_path)
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare)}))
    bdir = tmp_path / "bancada"

    assert _rodar(["abrir", "bancada", "platafirma-demo", "4499"], bancada_dir=bdir, forge=forge)[0] == 0
    rc, out, err = _rodar(
        ["gravar", "bancada", "platafirma-demo", "4499", "README.md", "--formato", "trecho"],
        bancada_dir=bdir,
        forge=forge,
        stdin_texto=json.dumps({"antes": "linha 2", "depois": "linha dois"}),
    )
    assert rc == 0, err
    novo_blob = out.splitlines()[0]
    assert len(novo_blob) == _TAM_SHA
    wt = bdir / "wt" / "platafirma-demo" / "engenharia" / "4499"
    assert "linha dois" in (wt / "README.md").read_text(encoding="utf-8")

    # Versão divergente sai com código de registro/atos.yaml (1)
    rc, _, err = _rodar(
        ["gravar", "bancada", "platafirma-demo", "4499", "README.md", "deadbeef0000"],
        bancada_dir=bdir,
        forge=forge,
        stdin_texto="novo\n",
    )
    assert rc == _SAIDA_NEGATIVA
    assert _erro_json(err)["codigo"] == "versao-divergente"

    # Gravar em superfície vedada (.env) bloqueado com saída 4
    rc, _, err = _rodar(
        ["gravar", "bancada", "platafirma-demo", "4499", ".env"],
        bancada_dir=bdir,
        forge=forge,
        stdin_texto="TOKEN=abc\n",
    )
    assert rc == _SAIDA_ACESSO
    assert _erro_json(err)["codigo"] == "acesso-negado"


def test_bancada_com_sufixo_e_ambiguidade(tmp_path: Path) -> None:
    bare, _ = _criar_forge_local(tmp_path)
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare)}))
    bdir = tmp_path / "bancada"

    assert _rodar(["abrir", "bancada", "platafirma-demo", "4499-verbo-dev"], bancada_dir=bdir, forge=forge)[0] == 0
    rc, out, err = _rodar(["ler", "bancada", "platafirma-demo", "4499"], bancada_dir=bdir, forge=forge)
    assert rc == 0, err
    assert len(out.splitlines()[0]) == _TAM_SHA

    assert _rodar(["abrir", "bancada", "platafirma-demo", "4499-outro"], bancada_dir=bdir, forge=forge)[0] == 0
    rc, _, err = _rodar(["ler", "bancada", "platafirma-demo", "4499"], bancada_dir=bdir, forge=forge)
    assert rc == _SAIDA_ERRO_USO
    erro = _erro_json(err)
    assert erro["codigo"] == "bancada-ambigua"
    assert "4499-verbo-dev" in erro["recebido"]
    assert "4499-outro" in erro["recebido"]


def test_commitar_escopo_estrito_via_oplog_real_e_recusa_mensagem_arg(tmp_path: Path) -> None:
    bare, _ = _criar_forge_local(tmp_path)
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare)}))
    bdir = tmp_path / "bancada"

    assert _rodar(["abrir", "bancada", "platafirma-demo", "4499"], bancada_dir=bdir, forge=forge)[0] == 0
    wt = bdir / "wt" / "platafirma-demo" / "engenharia" / "4499"

    # Mensagem por -m é recusada na borda
    rc, _, err = _rodar(["commitar", "bancada", "platafirma-demo", "4499", "-m", "msg"], bancada_dir=bdir, forge=forge)
    assert rc == _SAIDA_ERRO_USO
    assert _erro_json(err)["codigo"] == "forma-invalida"

    # Grava dois arquivos; registra apenas "meu.txt" no bruto real do oplog
    (wt / "meu.txt").write_text("da sessao\n", encoding="utf-8")
    (wt / "alheio.txt").write_text("de outra sessao\n", encoding="utf-8")
    hoje = datetime.now(timezone.utc).date().isoformat()
    log_dir = tmp_path / "ops-log"
    log_dir.mkdir()
    evento = {"sessao_id": "sess-4499", "tool": "write_file", "path": str(wt / "meu.txt")}
    (log_dir / f"ops-{hoje}.jsonl").write_text(json.dumps(evento) + "\n", encoding="utf-8")

    rc, out, err = _rodar(
        ["commitar", "bancada", "platafirma-demo", "4499"],
        bancada_dir=bdir,
        forge=forge,
        stdin_texto="feat: arquivo da sessao",
        env_extra={
            "PF_SESSAO": "sess-4499",
            "PF_SESSAO_ABERTA_EM": f"{hoje}T00:00:00+00:00",
            "PF_HOJE": hoje,
            "OPS_LOG_DIR": str(log_dir),
            "PF_ESCRITA_REGISTRO": str(tmp_path / "sem-reg.jsonl"),
        },
    )
    assert rc == 0, err
    commit_sha = out.splitlines()[0]
    assert len(commit_sha) == _TAM_SHA
    assert _git(wt, "show", "--pretty=", "--name-only", commit_sha).splitlines() == ["meu.txt"]
    assert "?? alheio.txt" in _git(wt, "status", "--porcelain")


def test_empurrar_ramo_do_card_e_descartar_com_resgate(tmp_path: Path) -> None:
    bare, _ = _criar_forge_local(tmp_path)
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare)}))
    mud = DubleMudancas()
    bdir = tmp_path / "bancada"

    assert _rodar(["abrir", "bancada", "platafirma-demo", "4499"], bancada_dir=bdir, forge=forge, mudancas=mud)[0] == 0
    wt = bdir / "wt" / "platafirma-demo" / "engenharia" / "4499"
    (wt / "a.txt").write_text("v1\n", encoding="utf-8")
    rc, out, err = _rodar(
        ["commitar", "bancada", "platafirma-demo", "4499", "a.txt"],
        bancada_dir=bdir,
        forge=forge,
        stdin_texto="feat: v1",
    )
    assert rc == 0, err
    sha_v1 = out.splitlines()[0]

    rc, out, err = _rodar(["empurrar", "bancada", "platafirma-demo", "4499"], bancada_dir=bdir, forge=forge)
    assert rc == 0, err
    assert out.splitlines()[0] == sha_v1
    assert _git(bare, "rev-parse", "refs/heads/engenharia/4499") == sha_v1

    (wt / "sobra.txt").write_text("nao perder\n", encoding="utf-8")
    rc, out, err = _rodar(
        ["descartar", "bancada", "platafirma-demo", "4499", "--json"],
        bancada_dir=bdir,
        forge=forge,
        mudancas=mud,
    )
    assert rc == 0, err
    dados = json.loads(out)
    assert dados["descartada"] is True
    assert dados["ramo_resgate"].startswith("wip/engenharia/4499-")
    assert _git(bare, "rev-parse", f"refs/heads/{dados['ramo_resgate']}") == dados["sha"]
    assert "sobra.txt" in _git(bare, "ls-tree", "-r", "--name-only", dados["sha"])
    assert not wt.exists()
    assert mud.estado("platafirma-demo", "4499") == "descartada"


@pytest.mark.parametrize(
    "args_git",
    [
        ["push", "origin", "HEAD:main"],
        ["push", "origin", "HEAD:refs/heads/main"],
        ["push", "--all"],
        ["push", "--mirror"],
        ["push", "origin", "--delete", "main"],
        ["push", "origin", ":main"],
        ["rebase", "origin/main", "main"],
    ],
)
def test_git_com_destino_na_main_recusado(tmp_path: Path, args_git: list[str]) -> None:
    bare, sha_main = _criar_forge_local(tmp_path)
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare)}))
    bdir = tmp_path / "bancada"

    assert _rodar(["abrir", "bancada", "platafirma-demo", "4499"], bancada_dir=bdir, forge=forge)[0] == 0
    rc, _, err = _rodar(["git", "bancada", "platafirma-demo", "4499", *args_git], bancada_dir=bdir, forge=forge)
    assert rc == _SAIDA_ERRO_USO
    assert _erro_json(err)["codigo"] == "destino-proibido"
    assert _git(bare, "rev-parse", "refs/heads/main") == sha_main


def test_git_push_upstream_na_main_e_merge_na_main_recusados(tmp_path: Path) -> None:
    bare, sha_main = _criar_forge_local(tmp_path)
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare)}))
    bdir = tmp_path / "bancada"

    assert _rodar(["abrir", "bancada", "platafirma-demo", "4499"], bancada_dir=bdir, forge=forge)[0] == 0
    wt = bdir / "wt" / "platafirma-demo" / "engenharia" / "4499"

    rc, _, err = _rodar(["empurrar", "bancada", "platafirma-demo", "4499", "main"], bancada_dir=bdir, forge=forge)
    assert rc == _SAIDA_ERRO_USO
    assert _erro_json(err)["codigo"] == "destino-proibido"

    _git(wt, "branch", "--set-upstream-to=origin/main")
    rc, _, err = _rodar(["git", "bancada", "platafirma-demo", "4499", "push"], bancada_dir=bdir, forge=forge)
    assert rc == _SAIDA_ERRO_USO
    assert _erro_json(err)["codigo"] == "destino-proibido"

    _git(wt, "checkout", "-B", "main")
    rc, _, err = _rodar(["git", "bancada", "platafirma-demo", "4499", "merge", "engenharia/4499"], bancada_dir=bdir, forge=forge)
    assert rc == _SAIDA_ERRO_USO
    assert _erro_json(err)["codigo"] == "destino-proibido"
    assert _git(bare, "rev-parse", "refs/heads/main") == sha_main


def test_borda_proibe_verificar_despachar_sem_bancada_e_symlink(tmp_path: Path) -> None:
    bare, _ = _criar_forge_local(tmp_path)
    forge = Forge(ConfigForge(urls_familias={"platafirma-demo": str(bare)}))
    bdir = tmp_path / "bancada"

    for proibido in ("verificar", "despachar"):
        rc, _, err = _rodar([proibido], bancada_dir=bdir, forge=forge)
        assert rc == _SAIDA_ERRO_USO
        assert _erro_json(err)["codigo"] == "ato-desconhecido"

    ausente = tmp_path / "nao-criar"
    out, err = io.StringIO(), io.StringIO()
    rc = executar_chamada(
        ["listar"],
        ContextoChamadaDev(
            stdout=out,
            stderr=err,
            env={"PATH": os.environ.get("PATH", ""), "PLATAFIRMA_ARQUIVO_BANCADA": str(tmp_path / "sem-arq")},
            forge=forge,
            arvore=RAIZ,
        ),
    )
    assert rc == _SAIDA_DEP
    assert _erro_json(err.getvalue())["codigo"] == "dependencia-indisponivel"
    assert not ausente.exists()

    assert _rodar(["abrir", "bancada", "platafirma-demo", "4499"], bancada_dir=bdir, forge=forge)[0] == 0
    wt = bdir / "wt" / "platafirma-demo" / "engenharia" / "4499"
    fora = tmp_path / "fora.txt"
    fora.write_text("segredo\n", encoding="utf-8")
    (wt / "link.txt").symlink_to(fora)

    rc, _, err = _rodar(["ler", "bancada", "platafirma-demo", "4499", "link.txt"], bancada_dir=bdir, forge=forge)
    assert rc == _SAIDA_ERRO_USO
    assert _erro_json(err)["codigo"] == "caminho-fora-da-raiz"
