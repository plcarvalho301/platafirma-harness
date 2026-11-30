# componente: componente:verbo-repo
"""Testes da borda, forge e bancada do verbo `dev` (#4499.t1)."""
from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

_DIR_TESTES = Path(__file__).resolve().parent
if str(_DIR_TESTES) not in sys.path:
    sys.path.insert(0, str(_DIR_TESTES))

from _apoio_dev import (
    RAIZ,
    SAIDA_ACESSO,
    SAIDA_DEP,
    SAIDA_NEGATIVA,
    SAIDA_USO,
    TAM_SHA,
    DubleMudancas,
    criar_ambiente,
    criar_forge_local,
    erro_json,
    git_teste,
)
from dev.borda import ContextoChamadaDev, executar_chamada
from dev.portas import MoradaSemResposta


def test_abrir_nova_ja_aberta_sem_card_e_casa(tmp_path: Path) -> None:
    bare_cod, _, sha_cod = criar_forge_local(tmp_path, "platafirma-demo")
    bare_casa, _, sha_casa = criar_forge_local(tmp_path, "platafirma-casa")
    mud = DubleMudancas()
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare_cod), "platafirma-casa": str(bare_casa)}, mudancas=mud)

    rc, _, err = amb.rodar(["abrir", "bancada", "platafirma-demo"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "card-ausente"

    rc, _, err = amb.rodar(["abrir", "bancada", "repo-inexistente", "4499"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "repositorio-sem-ficha"

    rc, out, err = amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    assert out.splitlines()[0] == sha_cod
    assert mud.estado("platafirma-demo", "4499") == "escrita"

    rc, out, err = amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    assert "já aberta" in out.splitlines()[0]
    assert sha_cod in out.splitlines()[0]

    rc, _, err = amb.rodar(["abrir", "bancada", "platafirma-casa", "4499"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "operacao-fora-do-regime"

    rc, out, err = amb.rodar(["abrir", "bancada", "platafirma-casa"])
    assert rc == 0, err
    assert out.splitlines()[0] == sha_casa


def test_ler_bancada_e_arquivo_via_leitura_comum_sem_mutacao(tmp_path: Path) -> None:
    bare, _, sha = criar_forge_local(tmp_path)
    mud = DubleMudancas()
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)}, mudancas=mud)

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    antes = list(mud.historico)

    rc, out, err = amb.rodar(["ler", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    assert out.splitlines()[0] == sha
    assert "ramo: engenharia/4499" in out
    assert "arvore: limpa" in out
    assert mud.historico == antes

    rc, out_arq, err = amb.rodar(["ler", "bancada", "platafirma-demo", "4499", "README.md", "--linhas", "2-2"])
    assert rc == 0, err
    assert len(out_arq.splitlines()[0]) == TAM_SHA
    assert out_arq.splitlines()[1:] == ["linha 2"]

    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "engenharia" / "4499"
    (wt / ".env").write_text("SEGREDO=1\n", encoding="utf-8")
    rc, _, err = amb.rodar(["ler", "bancada", "platafirma-demo", "4499", ".env"])
    assert rc == SAIDA_ACESSO
    assert erro_json(err)["codigo"] == "acesso-negado"


def test_gravar_com_trecho_versao_divergente_e_superficie_vedada(tmp_path: Path) -> None:
    bare, _, _ = criar_forge_local(tmp_path)
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)})

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    rc, out, err = amb.rodar(
        ["gravar", "bancada", "platafirma-demo", "4499", "README.md", "--formato", "trecho"],
        stdin_texto=json.dumps({"antes": "linha 2", "depois": "linha dois"}),
    )
    assert rc == 0, err
    assert len(out.splitlines()[0]) == TAM_SHA
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "engenharia" / "4499"
    assert "linha dois" in (wt / "README.md").read_text(encoding="utf-8")

    rc, _, err = amb.rodar(
        ["gravar", "bancada", "platafirma-demo", "4499", "README.md", "deadbeef0000"],
        stdin_texto="novo\n",
    )
    assert rc == SAIDA_NEGATIVA
    assert erro_json(err)["codigo"] == "versao-divergente"

    rc, _, err = amb.rodar(
        ["gravar", "bancada", "platafirma-demo", "4499", ".env"],
        stdin_texto="TOKEN=abc\n",
    )
    assert rc == SAIDA_ACESSO
    assert erro_json(err)["codigo"] == "acesso-negado"


def test_bancada_com_sufixo_e_ambiguidade(tmp_path: Path) -> None:
    bare, _, _ = criar_forge_local(tmp_path)
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)})

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499-verbo-dev"])[0] == 0
    rc, out, err = amb.rodar(["ler", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    assert len(out.splitlines()[0]) == TAM_SHA

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499-outro"])[0] == 0
    rc, _, err = amb.rodar(["ler", "bancada", "platafirma-demo", "4499"])
    assert rc == SAIDA_USO
    erro = erro_json(err)
    assert erro["codigo"] == "bancada-ambigua"
    assert "4499-verbo-dev" in erro["recebido"]
    assert "4499-outro" in erro["recebido"]


def test_commitar_escopo_estrito_via_oplog_real_e_recusa_mensagem_arg(tmp_path: Path) -> None:
    bare, _, _ = criar_forge_local(tmp_path)
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)})

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "engenharia" / "4499"

    rc, _, err = amb.rodar(["commitar", "bancada", "platafirma-demo", "4499", "-m", "msg"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "forma-invalida"

    (wt / "meu.txt").write_text("da sessao\n", encoding="utf-8")
    (wt / "alheio.txt").write_text("de outra sessao\n", encoding="utf-8")
    dia_fixo = "2026-11-28"
    log_dir = tmp_path / "ops-log"
    log_dir.mkdir()
    evento = {"sessao_id": "sess-4499", "tool": "write_file", "path": str(wt / "meu.txt")}
    arq_tmp = log_dir / ".ops-tmp.jsonl"
    arq_tmp.write_text(json.dumps(evento) + "\n", encoding="utf-8")
    arq_tmp.replace(log_dir / f"ops-{dia_fixo}.jsonl")

    rc, out, err = amb.rodar(
        ["commitar", "bancada", "platafirma-demo", "4499"],
        stdin_texto="feat: arquivo da sessao",
        env_extra={
            "PF_SESSAO": "sess-4499",
            "PF_SESSAO_ABERTA_EM": f"{dia_fixo}T00:00:00+00:00",
            "PF_HOJE": dia_fixo,
            "OPS_LOG_DIR": str(log_dir),
            "PF_ESCRITA_REGISTRO": str(tmp_path / "sem-reg.jsonl"),
        },
    )
    assert rc == 0, err
    commit_sha = out.splitlines()[0]
    assert len(commit_sha) == TAM_SHA
    assert git_teste(wt, "show", "--pretty=", "--name-only", commit_sha).splitlines() == ["meu.txt"]
    assert "?? alheio.txt" in git_teste(wt, "status", "--porcelain")


def test_empurrar_ramo_do_card_e_descartar_com_resgate(tmp_path: Path) -> None:
    bare, _, _ = criar_forge_local(tmp_path)
    mud = DubleMudancas()
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)}, mudancas=mud)

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "engenharia" / "4499"
    (wt / "a.txt").write_text("v1\n", encoding="utf-8")
    rc, out, err = amb.rodar(["commitar", "bancada", "platafirma-demo", "4499", "a.txt"], stdin_texto="feat: v1")
    assert rc == 0, err
    sha_v1 = out.splitlines()[0]

    rc, out, err = amb.rodar(["empurrar", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    assert out.splitlines()[0] == sha_v1
    assert git_teste(bare, "rev-parse", "refs/heads/engenharia/4499") == sha_v1

    (wt / "sobra.txt").write_text("nao perder\n", encoding="utf-8")
    rc, out, err = amb.rodar(["descartar", "bancada", "platafirma-demo", "4499", "--json"])
    assert rc == 0, err
    dados = json.loads(out)
    assert dados["descartada"] is True
    assert dados["ramo_resgate"].startswith("wip/engenharia/4499-")
    assert git_teste(bare, "rev-parse", f"refs/heads/{dados['ramo_resgate']}") == dados["sha"]
    assert "sobra.txt" in git_teste(bare, "ls-tree", "-r", "--name-only", dados["sha"])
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
    bare, _, sha_main = criar_forge_local(tmp_path)
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)})

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    rc, _, err = amb.rodar(["git", "bancada", "platafirma-demo", "4499", *args_git])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "destino-proibido"
    assert git_teste(bare, "rev-parse", "refs/heads/main") == sha_main


def test_git_push_upstream_na_main_e_merge_na_main_recusados(tmp_path: Path) -> None:
    bare, _, sha_main = criar_forge_local(tmp_path)
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)})

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "engenharia" / "4499"

    rc, _, err = amb.rodar(["empurrar", "bancada", "platafirma-demo", "4499", "main"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "destino-proibido"

    git_teste(wt, "branch", "--set-upstream-to=origin/main")
    rc, _, err = amb.rodar(["git", "bancada", "platafirma-demo", "4499", "push"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "destino-proibido"

    git_teste(wt, "checkout", "-B", "main")
    rc, _, err = amb.rodar(["git", "bancada", "platafirma-demo", "4499", "merge", "engenharia/4499"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "destino-proibido"
    assert git_teste(bare, "rev-parse", "refs/heads/main") == sha_main


def test_borda_proibe_verificar_despachar_sem_bancada_e_symlink(tmp_path: Path) -> None:
    bare, _, _ = criar_forge_local(tmp_path)
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)})

    for proibido in ("verificar", "despachar"):
        rc, _, err = amb.rodar([proibido])
        assert rc == SAIDA_USO
        assert erro_json(err)["codigo"] == "ato-desconhecido"

    ausente = tmp_path / "nao-criar"
    out, err = io.StringIO(), io.StringIO()
    rc = executar_chamada(
        ["listar"],
        ContextoChamadaDev(
            stdout=out,
            stderr=err,
            env={"PATH": os.environ.get("PATH", ""), "PLATAFIRMA_ARQUIVO_BANCADA": str(tmp_path / "sem-arq")},
            forge=amb.forge,
            arvore=RAIZ,
        ),
    )
    assert rc == SAIDA_DEP
    assert erro_json(err.getvalue())["codigo"] == "dependencia-indisponivel"
    assert not ausente.exists()

    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "engenharia" / "4499"
    fora = tmp_path / "fora.txt"
    fora.write_text("segredo\n", encoding="utf-8")
    (wt / "link.txt").symlink_to(fora)

    rc, _, err = amb.rodar(["ler", "bancada", "platafirma-demo", "4499", "link.txt"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "caminho-fora-da-raiz"


def _wt(amb: Any, card: str = "4499") -> Path:
    return amb.bancada_dir / "wt" / "platafirma-demo" / "engenharia" / card


def test_retirar_e_restaurar_recusam_superficie_vedada(tmp_path: Path) -> None:
    bare, _, _ = criar_forge_local(tmp_path)
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)})
    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    (_wt(amb) / ".env").write_text("SEGREDO=1\n", encoding="utf-8")

    for ato in ("retirar", "restaurar"):
        rc, _, err = amb.rodar([ato, "bancada", "platafirma-demo", "4499", ".env"])
        assert rc == SAIDA_ACESSO, (ato, err)
        assert erro_json(err)["codigo"] == "acesso-negado"
    assert (_wt(amb) / ".env").read_text(encoding="utf-8") == "SEGREDO=1\n"


class _MudancasMudas(DubleMudancas):
    """Mudanças cujo fichário não responde ao gravar `escrita` enquanto `mudo` vale."""

    def __init__(self) -> None:
        super().__init__()
        self.mudo = True

    def transitar(self, repositorio: str, card: str, de: Any, para: Any, pedido: str | None = None) -> Any:
        if self.mudo and para == "escrita":
            raise MoradaSemResposta("fichário mudo")
        return super().transitar(repositorio, card, de, para, pedido)


def test_abrir_que_cai_ao_gravar_escrita_desfaz_e_repeticao_converge(tmp_path: Path) -> None:
    bare, _, _ = criar_forge_local(tmp_path)
    mud = _MudancasMudas()
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)}, mudancas=mud)

    rc, _, err = amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])
    assert rc == SAIDA_DEP, err
    assert not _wt(amb).exists()
    assert mud.estado("platafirma-demo", "4499") is None

    mud.mudo = False
    rc, out, err = amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    assert "já aberta" not in out
    assert mud.estado("platafirma-demo", "4499") == "escrita"

    mud.estados.clear()
    rc, out, err = amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    assert "já aberta" in out.splitlines()[0]
    assert mud.estado("platafirma-demo", "4499") == "escrita"


def test_estado_resume_bancadas_e_diff_acumula_desde_a_main(tmp_path: Path) -> None:
    bare, _, _ = criar_forge_local(tmp_path)
    mud = DubleMudancas()
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)}, mudancas=mud)
    for card in ("4499", "4500"):
        assert amb.rodar(["abrir", "bancada", "platafirma-demo", card])[0] == 0
    (_wt(amb) / "novo.txt").write_text("novo\n", encoding="utf-8")
    rc, _, err = amb.rodar(["commitar", "bancada", "platafirma-demo", "4499", "novo.txt"], stdin_texto="feat: novo")
    assert rc == 0, err

    rc, out, err = amb.rodar(["estado", "bancada"])
    assert rc == 0, err
    assert out.splitlines()[0] == "bancadas · engenharia · 2"

    rc, out, err = amb.rodar(["estado", "bancada", "platafirma-demo"])
    assert rc == 0, err
    assert out.splitlines()[0] == "bancadas · platafirma-demo · 2"

    rc, out, err = amb.rodar(["estado", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    assert "à frente 1" in out.splitlines()[0]
    assert "mudança: escrita" in out.splitlines()[0]

    rc, out, err = amb.rodar(["diff", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    assert "novo.txt" in out


def test_casa_le_repositorio_pela_main_e_lista_pasta_da_bancada(tmp_path: Path) -> None:
    bare_casa, _, _ = criar_forge_local(tmp_path, "platafirma-casa")
    amb = criar_ambiente(tmp_path, {"platafirma-casa": str(bare_casa)})
    assert amb.rodar(["abrir", "bancada", "platafirma-casa"])[0] == 0
    rc, _, err = amb.rodar(["gravar", "bancada", "platafirma-casa", "README.md"], stdin_texto="local\n")
    assert rc == 0, err

    rc, out, err = amb.rodar(["ler", "repositorio:platafirma-casa", "README.md"])
    assert rc == 0, err
    assert "linha 2" in out
    assert "local" not in out.splitlines()[1:]

    rc, out, err = amb.rodar(["ler", "bancada", "platafirma-casa", "README.md"])
    assert rc == 0, err
    assert out.splitlines()[1:] == ["local"]

    rc, _, err = amb.rodar(["listar", "bancada", "platafirma-casa", "docs"])
    assert rc == 0, err


def test_git_push_com_ensaio_que_falha_e_recusado_antes_do_push(tmp_path: Path) -> None:
    bare, _, _ = criar_forge_local(tmp_path)
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)})
    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0

    rc, _, err = amb.rodar(["git", "bancada", "platafirma-demo", "4499", "push", "remoto-inexistente", "qualquer"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "destino-proibido"


def test_abrir_aplica_grupo_escrita_e_setgid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import grp
    import stat
    from types import SimpleNamespace

    from dev.bancada import ServicoBancada

    bare, _, _ = criar_forge_local(tmp_path)
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)})
    chamadas_chown: list[tuple[Path, int, int]] = []
    gid_fake = os.getgid()
    monkeypatch.setattr(grp, "getgrnam", lambda nome: SimpleNamespace(gr_gid=gid_fake))
    monkeypatch.setattr(os, "chown", lambda p, u, g: chamadas_chown.append((Path(p), u, g)))

    rc, _, err = amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    wt = _wt(amb)
    assert (wt, -1, gid_fake) in chamadas_chown
    modo = stat.S_IMODE(wt.stat().st_mode)
    assert modo & stat.S_ISGID
    assert (modo & stat.S_IRWXG) == stat.S_IRWXG
    assert hasattr(ServicoBancada, "_aplicar_permissao_escritor")


class _MudancasRecusaComponente(DubleMudancas):
    def ligar_componentes(
        self, repositorio: str, card: str, componentes: frozenset[str], pedido: str | None = None
    ) -> frozenset[str]:
        from dev.portas import DetalheErro, ErroDev

        raise ErroDev(1, "chave-invalida", DetalheErro(onde="olaria", recebido=", ".join(sorted(componentes))))


def test_commitar_desfaz_commit_quando_olaria_recusa_componente(tmp_path: Path) -> None:
    bare, _, sha_main = criar_forge_local(tmp_path)
    mud = _MudancasRecusaComponente()
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)}, mudancas=mud)
    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0

    wt = _wt(amb)
    arq = wt / "peca.py"
    arq.write_text("# componente: componente:inexistente\nx = 1\n", encoding="utf-8")
    rc, _, err = amb.rodar(["commitar", "bancada", "platafirma-demo", "4499", "peca.py"], stdin_texto="feat: peca")
    assert rc == 1, err
    assert erro_json(err)["codigo"] == "chave-invalida"
    assert git_teste(wt, "rev-parse", "HEAD") == sha_main
    assert arq.read_text(encoding="utf-8") == "# componente: componente:inexistente\nx = 1\n"
