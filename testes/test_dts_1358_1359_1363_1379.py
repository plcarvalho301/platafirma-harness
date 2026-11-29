# componente: componente:verbo-repo
"""Regressões dos DTs 1358, 1359, 1363 e 1379."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import httpx
import pytest

HARNESS = Path(__file__).resolve().parents[1]
for p in (str(HARNESS), str(HARNESS / "bin"), str(HARNESS / "lib")):
    if p not in sys.path:
        sys.path.insert(0, p)

REPO_BIN = HARNESS / "bin" / "repo"
HOOK_PREPUSH = HARNESS / "hooks" / "pre-push"
IDENT = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}


def _git(*args: str, cwd: Path | None = None) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, **IDENT},
    )
    return res.stdout.strip()


def _montar_repo(tmp_path: Path) -> tuple[Path, Path]:
    origem = tmp_path / "origem.git"
    semente = tmp_path / "semente"
    bancada = tmp_path / "bancada"
    _git("init", "--bare", "-b", "main", str(origem))
    _git("init", "-b", "main", str(semente))
    (semente / "LEIA.md").write_text("x\n", encoding="utf-8")
    _git("add", "LEIA.md", cwd=semente)
    _git("commit", "-m", "semente", cwd=semente)
    _git("remote", "add", "origin", str(origem), cwd=semente)
    _git("push", "origin", "main", cwd=semente)
    bancada.mkdir()
    _git("clone", str(origem), str(bancada / "demo"))
    return bancada, origem


def _repo(
    tmp_path: Path,
    bancada: Path,
    *args: str,
    extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "PLATAFIRMA_BANCADA": str(bancada),
        "PF_RELEASE_RAIZ": str(tmp_path / "release"),
        "PLATAFIRMA_INSTANCIA": str(tmp_path / "instancia"),
        "PF_CADEIRA": "claudinho-engenharia",
        "PF_SESSAO": "s1",
        "PF_TAREFAS_BIN": "/bin/true",
        "PF_INFRA_BIN": "/bin/true",
        "PF_HOOK_PREPUSH": "/nao-existe/pre-push",
        **IDENT,
        **(extra or {}),
    }
    return subprocess.run(
        [str(REPO_BIN), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


# ------------------------------------------------------------------ DT 1358


def test_dt1358_repo_git_bloqueia_flags_globais_push_no_verify_e_add_amplo(tmp_path: Path) -> None:
    bancada, _ = _montar_repo(tmp_path)
    r_abrir = _repo(tmp_path, bancada, "abrir", "demo", "42", "--slug", "x", "--sem-mover")
    assert r_abrir.returncode == 0, r_abrir.stderr
    wt = bancada / "wt" / "demo" / "engenharia" / "42-x"
    (wt / "a.txt").write_text("oi\n", encoding="utf-8")

    # Flags globais antes do subcomando são recusadas
    for cmd in (
        ("git", "demo", "-c", "core.hooksPath=/dev/null", "commit", "-m", "contorno"),
        ("git", "demo", "--no-pager", "log", "-1"),
        ("git", "demo", "-C", str(wt), "status"),
    ):
        r = _repo(tmp_path, bancada, *cmd)
        assert r.returncode == 4, (cmd, r.stdout, r.stderr)
        assert "flag antes do subcomando" in r.stderr

    # push e subcomandos fora da allowlist são recusados
    for cmd in (
        ("git", "demo", "push", "origin", "HEAD:refs/heads/main"),
        ("git", "demo", "config", "core.hooksPath", "/dev/null"),
        ("git", "demo", "remote", "set-url", "origin", "https://example.invalid"),
        ("git", "demo", "update-ref", "refs/heads/main", "HEAD"),
    ):
        r = _repo(tmp_path, bancada, *cmd)
        assert r.returncode == 4, (cmd, r.stdout, r.stderr)

    # add amplo e commit com -a/--all/-n/--no-verify são recusados
    for cmd in (
        ("git", "demo", "add", "."),
        ("git", "demo", "add", "./"),
        ("git", "demo", "add", "-A"),
        ("git", "demo", "add", "--all"),
        ("git", "demo", "add", "-u"),
        ("git", "demo", "add", "--", "."),
        ("git", "demo", "commit", "--no-verify", "-m", "x"),
        ("git", "demo", "commit", "-n", "-m", "x"),
        ("git", "demo", "commit", "-a", "-m", "x"),
        ("git", "demo", "commit", "-am", "x"),
        ("git", "demo", "commit", "-nm", "x"),
        ("git", "demo", "rebase", "-x", "id", "HEAD"),
    ):
        r = _repo(tmp_path, bancada, *cmd)
        assert r.returncode == 4, (cmd, r.stdout, r.stderr)

    # Inspeção e add com caminho explícito continuam permitidos
    r_st = _repo(tmp_path, bancada, "git", "demo", "status", "--short")
    assert r_st.returncode == 0, r_st.stderr
    assert "a.txt" in r_st.stdout

    r_add = _repo(tmp_path, bancada, "git", "demo", "add", "a.txt")
    assert r_add.returncode == 0, r_add.stderr


# ------------------------------------------------------------------ DT 1359


def test_dt1359_pre_push_nao_grava_marca_forjavel() -> None:
    linhas_hook = [
        ln for ln in HOOK_PREPUSH.read_text(encoding="utf-8").splitlines()
        if not ln.lstrip().startswith("#")
    ]
    codigo_hook = "\n".join(linhas_hook)
    assert "var/pre-push/vereditos" not in codigo_hook
    assert "portao-$REPO-" not in codigo_hook

    linhas_repo = [
        ln for ln in REPO_BIN.read_text(encoding="utf-8").splitlines()
        if not ln.lstrip().startswith("#")
    ]
    codigo_repo = "\n".join(linhas_repo)
    assert "var/pre-push/vereditos/portao-" not in codigo_repo
    assert "-f context=esteira/portao" not in codigo_repo


# ------------------------------------------------------------------ DT 1363


def test_dt1363_lint_card_aceita_casa_nova_e_recusa_fosseis() -> None:
    from _lint.card import Comentario, Contexto, _c7, _f2, _l3

    def _com(cid: int, texto: str) -> Comentario:
        c = Comentario(str(cid), "arquiteto", "2026-11-29")
        c.linhas = texto.splitlines()
        return c

    def _ctx(comentarios: list[Comentario]) -> Contexto:
        return Contexto(
            "card#4406",
            "#4406 · feature · em-lapidacao\n",
            comentarios,
            "em-lapidacao",
            fecha_existe=True,
        )

    # C7: aceita chaves da casa nova (4406.p4, Fora, verbo:tarefas, repo@) e recusa spec/arq:/sem medida
    b_ok_inv = _com(1, "buraco: quebra\nCaso: peça 4406.p4 sem limite.\nTamanho: restringe")
    b_ok_fora = _com(2, "buraco: escopo\nCaso: item no Fora da feature.\nTamanho: restringe")
    b_ok_chave = _com(3, "buraco: contrato\nCaso: verbo:tarefas diverge.\nTamanho: restringe")
    b_ok_repo = _com(4, "buraco: codigo\nCaso: platafirma-harness@bin/tarefas:10.\nTamanho: derruba")
    b_ok_4444 = _com(5, "buraco: sem linha caso mas com tamanho\nTamanho: derruba\nRemendo: corrigir")
    assert _c7(_ctx([b_ok_inv, b_ok_fora, b_ok_chave, b_ok_repo, b_ok_4444])) == []

    b_sem_medida = _com(6, "buraco: quebra\nCaso: acervo.stack tem 25 linhas.")
    b_spec = _com(7, "buraco: quebra\nCaso: spec comentario-tipado desatualizada.")
    b_arq = _com(8, "buraco: quebra\nCaso: arq:0127 divergente.")
    achados_c7 = _c7(_ctx([b_sem_medida, b_spec, b_arq]))
    assert len(achados_c7) == 3

    # F2: aceita chaves da casa nova (4406.p4, 4406.r18, Fora, componente:porta) e recusa spec/arq:/vago
    f_ok_inv = _com(10, "decisão (dono): ajuste\n\n**fecho:** Formalizada — peça 4406.p4 reescrita")
    f_ok_fora = _com(11, "decisão (dono): ajuste\n\n**fecho:** Formalizada — janela vai ao Fora")
    f_ok_chave = _com(12, "requisito: prazo\n\n**fecho:** Aceito — componente:porta atualizado")
    assert _f2(_ctx([f_ok_inv, f_ok_fora, f_ok_chave])) == []

    f_vago = _com(13, "decisão (dono): ajuste\n\n**fecho:** Formalizada — atualizado no card")
    f_spec = _com(14, "decisão (dono): ajuste\n\n**fecho:** Formalizada — entra na spec")
    f_arq = _com(15, "decisão (dono): ajuste\n\n**fecho:** Formalizada — gravado em arq:0127")
    achados_f2 = _f2(_ctx([f_vago, f_spec, f_arq]))
    assert len(achados_f2) == 3

    # L3: pega dois códigos no mesmo parênteses e ponteiro nu
    l3_par = _com(20, "decisão (dono): prazo\nTexto com dois códigos (#5465, #5466).")
    l3_nu = _com(21, "decisão (dono): prazo\n#5466")
    assert len(_l3(_ctx([l3_par, l3_nu]))) == 2


# ------------------------------------------------------------------ DT 1379


def test_dt1379_pesquisar_ler_timeout_estruturado_abaixo_da_porta(tmp_path: Path) -> None:
    from pesquisa import extrator, manifesto, prazo
    from pesquisa.envelope import FalhaFonte

    # Prazo total fica estritamente abaixo do corte de ~45 s da porta MCP
    assert prazo.PRAZO_TOTAL_S < 45.0

    # com_prazo devolve FalhaFonte("timeout") quando o prazo vence
    trava = threading.Event()
    try:
        with pytest.raises(FalhaFonte) as exc_prazo:
            prazo.com_prazo(lambda: trava.wait(2.0), prazo_s=0.05, onde="http")
        assert exc_prazo.value.causa == "timeout"
        assert exc_prazo.value.extra["onde"] == "http"

        trab = manifesto.Trabalho("dt1379", raiz=tmp_path)
        url_gnu = "https://www.gnu.org/prep/standards/html_node/Program-Behavior.html"

        # DNS lento em extrator.ler respeita prazo e devolve causa=timeout
        def _dns_lento(_host: str) -> list[str]:
            trava.wait(2.0)
            return ["93.184.216.34"]

        with pytest.raises(FalhaFonte) as exc_dns:
            extrator.ler(url_gnu, trab, guarda_resolvedor=_dns_lento, prazo_s=0.05)
        assert exc_dns.value.causa == "timeout"

        # Coletor HTTP lento em extrator.ler respeita prazo e devolve causa=timeout
        def _coletor_lento(_url: str, _v) -> extrator.Resposta:
            trava.wait(2.0)
            return extrator.Resposta(b"ok", 200, [], url_gnu, url_gnu, "2026-11-29T00:00:00Z")

        def _dns_ok(_host: str) -> list[str]:
            return ["93.184.216.34"]

        with pytest.raises(FalhaFonte) as exc_http:
            extrator.ler(
                url_gnu,
                trab,
                coletor=_coletor_lento,
                guarda_resolvedor=_dns_ok,
                prazo_s=0.05,
            )
        assert exc_http.value.causa == "timeout"

        # httpx timeout em _coletor_httpx vira FalhaFonte("timeout")
        def _transport_timeout(_req: httpx.Request) -> httpx.Response:
            raise httpx.TimeoutException("timed out")

        with pytest.raises(FalhaFonte) as exc_httpx:
            extrator._coletor_httpx(
                url_gnu,
                lambda _u: None,
                transport=httpx.MockTransport(_transport_timeout),
                prazo_s=1.0,
            )
        assert exc_httpx.value.causa == "timeout"
    finally:
        trava.set()
