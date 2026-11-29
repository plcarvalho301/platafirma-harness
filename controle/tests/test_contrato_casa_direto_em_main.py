# componente: componente:verbo-repo
"""Contrato do regime direto em main em `dev` e `minuta` (migrado de `repo` na #4499).

Git real contra bare local, sem rede e sem gh. Prova:
- `dev abrir bancada platafirma-casa` cria UMA worktree por cadeira em `wt/platafirma-casa/<cadeira>/main`
  e recusa card com `operacao-fora-do-regime`;
- `dev commitar bancada platafirma-casa` (mensagem em stdin) + `dev empurrar bancada platafirma-casa`
  publicam na `main` (inclusive rebaseando sobre `main` avançada), enquanto `dev sincronizar/base/mesclar`
  saem 2 com `operacao-fora-do-regime` apontando `dev empurrar bancada platafirma-casa`;
- `bin/repo` recusa escrita em `platafirma-casa` com `variante-em-escrita` apontando `dev`;
- `minuta escrever`, `circular` e `formalizar` abrem a worktree via `dev abrir bancada platafirma-casa`
  e publicam na `main`.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

BIN = Path(__file__).resolve().parents[2] / "bin"
CASA = "platafirma-casa"
IDENT = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}


def _git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, **IDENT},
    ).stdout.strip()


def _bare(tmp_path: Path, nome: str) -> Path:
    return tmp_path / f"{nome}.git"


def _semente(tmp_path: Path, nome: str) -> Path:
    return tmp_path / f"semente-{nome}"


def _criar_origem(tmp_path: Path, nome: str, arquivos: dict[str, str]) -> None:
    origem, semente = _bare(tmp_path, nome), _semente(tmp_path, nome)
    _git("init", "-q", "--bare", "-b", "main", str(origem))
    _git("init", "-q", "-b", "main", str(semente))
    for rel, texto in arquivos.items():
        (semente / rel).parent.mkdir(parents=True, exist_ok=True)
        (semente / rel).write_text(texto, encoding="utf-8")
    _git("add", ".", cwd=semente)
    _git("commit", "-q", "-m", "semente", cwd=semente)
    _git("remote", "add", "origin", str(origem), cwd=semente)
    _git("push", "-q", "origin", "main", cwd=semente)


def _main_novo(
    tmp_path: Path,
    arquivo: str = "NOVO.md",
    texto: str = "novo\n",
    nome: str = CASA,
    apagar: bool = False,
) -> None:
    semente = _semente(tmp_path, nome)
    _git("pull", "-q", "origin", "main", cwd=semente)
    alvo = semente / arquivo
    if apagar:
        _git("rm", "-q", arquivo, cwd=semente)
    else:
        alvo.parent.mkdir(parents=True, exist_ok=True)
        alvo.write_text(texto, encoding="utf-8")
        _git("add", arquivo, cwd=semente)
    _git("commit", "-q", "-m", f"main: {arquivo}", cwd=semente)
    _git("push", "-q", "origin", "main", cwd=semente)


def _escrever_familias(tmp_path: Path, mapa: dict[str, str]) -> Path:
    arq = tmp_path / "familias.json"
    arq.write_text(
        json.dumps(
            {
                "procedencia": {"versao_formato": 1},
                "familias": {k: {"url": v} for k, v in mapa.items()},
            }
        ),
        encoding="utf-8",
    )
    return arq


def _montar(tmp_path: Path) -> Path:
    bancada = tmp_path / "bancada"
    bancada.mkdir()
    _criar_origem(tmp_path, CASA, {"LEIA.md": "x\n", "minuta/0003-velha.md": "# 0003 — Velha\n"})
    _main_novo(tmp_path, "minuta/0005-fechada.md", "# 0005 — Fechada\n")
    _main_novo(tmp_path, "minuta/0005-fechada.md", apagar=True)
    _git("clone", "-q", str(_bare(tmp_path, CASA)), str(bancada / CASA))
    _criar_origem(tmp_path, "demo", {"LEIA.md": "x\n"})
    _git("clone", "-q", str(_bare(tmp_path, "demo")), str(bancada / "demo"))
    _escrever_familias(tmp_path, {CASA: str(_bare(tmp_path, CASA)), "demo": str(_bare(tmp_path, "demo"))})
    return bancada


def _env(tmp_path: Path, bancada: Path, **extra: str) -> dict[str, str]:
    stubs = tmp_path / "stubs"
    stubs.mkdir(exist_ok=True)
    fila = stubs / "fila"
    if not fila.exists():
        fila.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$FILA_LOG"\ncat >> "$FILA_LOG"\n', encoding="utf-8")
        fila.chmod(0o755)
    return {
        "PATH": f"{stubs}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(tmp_path),
        "PLATAFIRMA_BANCADA": str(bancada),
        "PLATAFIRMA_FAMILIAS": str(tmp_path / "familias.json"),
        "PF_RELEASE_RAIZ": str(tmp_path / "release"),
        "PLATAFIRMA_INSTANCIA": str(tmp_path / "instancia"),
        "PF_CADEIRA": "claudinho-dados",
        "PF_SESSAO": "s1",
        "PF_TAREFAS_BIN": "/bin/true",
        "FILA_LOG": str(tmp_path / "fila.log"),
        **IDENT,
        **extra,
    }


def _dev(tmp_path: Path, bancada: Path, *args: str, stdin_texto: str = "", **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(BIN / "dev"), *args],
        input=stdin_texto,
        env=_env(tmp_path, bancada, **extra),
        capture_output=True,
        text=True,
        check=False,
    )


def _repo(tmp_path: Path, bancada: Path, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(BIN / "repo"), *args],
        env=_env(tmp_path, bancada, **extra),
        capture_output=True,
        text=True,
        check=False,
    )


def _minuta(tmp_path: Path, bancada: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(BIN / "minuta"), *args],
        env=_env(tmp_path, bancada),
        capture_output=True,
        text=True,
        check=False,
    )


def _wt_main(bancada: Path) -> Path:
    return bancada / "wt" / CASA / "dados" / "main"


def _abrir(tmp_path: Path, bancada: Path) -> Path:
    r = _dev(tmp_path, bancada, "abrir", "bancada", CASA)
    assert r.returncode == 0, r.stderr
    return _wt_main(bancada)


def _main_do_origin(tmp_path: Path, nome: str = CASA) -> str:
    return _git("--git-dir", str(_bare(tmp_path, nome)), "rev-parse", "main")


def _no_origin(tmp_path: Path, caminho: str, nome: str = CASA) -> str | None:
    r = subprocess.run(
        ["git", "--git-dir", str(_bare(tmp_path, nome)), "show", f"main:{caminho}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return r.stdout if r.returncode == 0 else None


def _erro_json(stderr: str) -> dict[str, str]:
    linhas = [ln for ln in stderr.splitlines() if ln.strip()]
    return json.loads(linhas[-1])["erro"]


def test_dev_casa_direto_em_main_abrir_commitar_empurrar_e_recusas(tmp_path: Path) -> None:
    bancada = _montar(tmp_path)
    wt = _abrir(tmp_path, bancada)
    assert (wt / ".git").exists()

    # abrir com card na casa recusa com operacao-fora-do-regime
    r_card = _dev(tmp_path, bancada, "abrir", "bancada", CASA, "42")
    assert r_card.returncode == 2
    assert _erro_json(r_card.stderr)["codigo"] == "operacao-fora-do-regime"

    # sincronizar/base/mesclar na casa recusam com proximo dev empurrar bancada platafirma-casa
    for ato in ("sincronizar", "base", "mesclar"):
        r_op = _dev(tmp_path, bancada, ato, "bancada", CASA)
        assert r_op.returncode == 2, (ato, r_op.stderr)
        err = _erro_json(r_op.stderr)
        assert err["codigo"] == "operacao-fora-do-regime"
        assert f"dev empurrar bancada {CASA}" in err["proximo"]

    # commitar só o nomeado e empurrar rebaseando sobre main nova
    (wt / "nota.md").write_text("nota\n", encoding="utf-8")
    (wt / "alheio.md").write_text("de outra mao\n", encoding="utf-8")
    r_c = _dev(tmp_path, bancada, "commitar", "bancada", CASA, "nota.md", stdin_texto="nota")
    assert r_c.returncode == 0, r_c.stderr
    assert _git("show", "--name-only", "--format=", "HEAD", cwd=wt) == "nota.md"
    (wt / "alheio.md").unlink()

    _main_novo(tmp_path)
    r_e = _dev(tmp_path, bancada, "empurrar", "bancada", CASA)
    assert r_e.returncode == 0, r_e.stderr
    assert _main_do_origin(tmp_path) == _git("rev-parse", "HEAD", cwd=wt)
    assert _no_origin(tmp_path, "NOVO.md") == "novo\n"
    assert _no_origin(tmp_path, "nota.md") == "nota\n"

    # variante repo recusa escritas na casa apontando dev
    for argv, esperado in (
        (["abrir", CASA], f"dev abrir bancada {CASA}"),
        (["sincronizar", CASA], f"dev empurrar bancada {CASA}"),
        (["empurrar", CASA], f"dev empurrar bancada {CASA}"),
    ):
        r_v = _repo(tmp_path, bancada, *argv)
        assert r_v.returncode == 2
        err = _erro_json(r_v.stderr)
        assert err["codigo"] == "variante-em-escrita"
        assert esperado in err["proximo"]


def test_minuta_escrever_puxa_antes_de_numerar_commita_e_empurra_para_main(tmp_path: Path) -> None:
    bancada = _montar(tmp_path)
    wt = _abrir(tmp_path, bancada)
    _main_novo(tmp_path, "minuta/0006-outra.md", "# 0006 — Outra\n")
    r = _minuta(
        tmp_path,
        bancada,
        "escrever",
        "processamento-de-texto",
        "--convoca",
        "engenharia,arquiteto",
        "--card",
        "#3060",
    )
    assert r.returncode == 0, r.stderr
    arq = wt / "minuta" / "0007-processamento-de-texto.md"
    assert r.stdout.strip() == str(arq)
    publicado = _no_origin(tmp_path, "minuta/0007-processamento-de-texto.md")
    assert publicado is not None and "Card: #3060" in publicado
    assert "\nEspécie: minuta\n" in publicado.split("\n## ", 1)[0]
    assert _main_do_origin(tmp_path) == _git("rev-parse", "HEAD", cwd=wt)


def test_minuta_escrever_sem_worktree_abre_por_dev_abrir_e_numera_pelo_historico(tmp_path: Path) -> None:
    bancada = _montar(tmp_path)
    r = _minuta(tmp_path, bancada, "escrever", "pauta", "--convoca", "engenharia")
    assert r.returncode == 0, r.stderr
    assert (_wt_main(bancada) / ".git").exists()
    assert r.stdout.strip() == str(_wt_main(bancada) / "minuta" / "0006-pauta.md")
    assert _no_origin(tmp_path, "minuta/0006-pauta.md") is not None


def test_minuta_escrever_sem_forge_sai_3_com_a_chamada_exata(tmp_path: Path) -> None:
    bancada = tmp_path / "bancada"
    bancada.mkdir()
    _escrever_familias(tmp_path, {CASA: str(tmp_path / "nao-ha.git")})
    r = _minuta(tmp_path, bancada, "escrever", "pauta", "--convoca", "engenharia")
    assert r.returncode == 3, r.stdout + r.stderr
    assert f"rode `dev abrir bancada {CASA}`" in r.stderr
    assert r.stdout == ""


def _pauta(convocadas: list[str], secoes: dict[str, str]) -> str:
    corpo = [
        "# 0006 — Pauta",
        "",
        "Aberta por: arquiteto · 2026-09-28",
        f"Convocadas: {', '.join(convocadas)}",
        "Fecha: Pedro",
        "",
        "## Pergunta",
        "Decide?",
        "",
    ]
    for cad, texto in secoes.items():
        corpo += [f"## Posição — {cad}", "", texto, ""]
    corpo += ["## Divergência", "<só o que sobrou>", "", "## Decisão", "<quem fecha>", ""]
    return "\n".join(corpo)


def test_minuta_circular_e_formalizar_sobre_worktree_do_dev(tmp_path: Path) -> None:
    bancada = _montar(tmp_path)
    wt = _abrir(tmp_path, bancada)
    _main_novo(
        tmp_path,
        "minuta/0006-pauta.md",
        _pauta(["engenharia"], {"arquiteto": "posição escrita", "engenharia": "<a preencher pela própria cadeira>"}),
    )
    r_circ = _minuta(tmp_path, bancada, "circular", "6", "produto")
    assert r_circ.returncode == 0, r_circ.stderr
    assert "circulado: minuta 0006 para produto" in r_circ.stdout
    assert "Convocadas: engenharia, produto" in (_no_origin(tmp_path, "minuta/0006-pauta.md") or "")
    assert _main_do_origin(tmp_path) == _git("rev-parse", "HEAD", cwd=wt)

    r_form = _minuta(tmp_path, bancada, "formalizar", "6", "--como", "adr", "--serie", "arq", "--vencido")
    assert r_form.returncode == 0, r_form.stderr
    assert r_form.stdout.strip().endswith("adr/arq/0001-pauta.md")
    assert _no_origin(tmp_path, "minuta/0006-pauta.md") is None
    adr = _no_origin(tmp_path, "adr/arq/0001-pauta.md")
    assert adr is not None and "\nEspécie: adr\n" in adr.split("\n## ", 1)[0]
