"""Regressões dos DTs #1385, #1387 e #1389 na platafirma-harness."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
BIN_DIR = RAIZ / "bin"
LIB_DIR = RAIZ / "lib"

if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))


def _carregar_modulo(nome: str, caminho: Path):
    spec = importlib.util.spec_from_file_location(nome, caminho)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[nome] = mod
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------ DT #1385

_TABELA_FORMA_DE_CARD = """\
# Gabarito forma-de-card
rev: 3

| id | severidade | o_que_fere | cura |
|---|---|---|---|
| FC1 | bloqueante | secao obrigatoria ausente | Inclua a seção faltante |
| FC2 | bloqueante | metadado invalido | Preencha o metadado |
| FC3 | aviso | inventario duplicado | Retire do corpo |
| FC4 | bloqueante | primeira linha fora da forma | Encurte e abra com tipo |
| FC5 | bloqueante | linha obrigatoria ausente | Acrescente a linha obrigatória |
"""


def test_dt1385_lint_card_reconhece_nivel_ideia_sem_cobrar_secoes_de_story() -> None:
    from _lint.card import (
        CHAVE_FORMA_DE_CARD,
        detectar_nivel,
        verificar_card_regua,
        verificar_forma_de_card,
    )
    from _lint.lista import parse_lista

    card_ideia = (
        "# Balde de ideias de observabilidade\n"
        "#4438 · ideia · Captada · cadeira: produto · originação: negocio\n\n"
        "Notas livres sem molde de seções.\n"
    )
    assert detectar_nivel(card_ideia) == "ideia"

    lista_fc = parse_lista(_TABELA_FORMA_DE_CARD)
    lista_fc["id"] = CHAVE_FORMA_DE_CARD
    comentario_ok = (
        "--- #10 · produto · 2026-11-28 ---\n"
        "insumo (produto): nova ideia sobre rastreio\n"
        "Traz: proposta de painel simples.\n"
    )
    aps_ok, chave, _rev, _avisos = verificar_forma_de_card(
        alvo="#4438", texto=card_ideia, comentarios=comentario_ok, lista=lista_fc,
    )
    assert chave == CHAVE_FORMA_DE_CARD
    assert aps_ok == []

    comentario_ruim = (
        "--- #11 · produto · 2026-11-28 ---\n"
        "texto solto sem tipo declarado\n"
    )
    aps_com, _, _, _ = verificar_forma_de_card(
        alvo="#4438", texto=card_ideia, comentarios=comentario_ruim, lista=lista_fc,
    )
    assert [a.id for a in aps_com] == ["FC4"]

    lista_disc = {
        "id": "antipadroes-de-discovery",
        "rev": 1,
        "itens": [
            {"id": "T1", "detector": "literal", "o_que_fere": "two-pager incompleto", "cura": "preencher"},
            {"id": "C1", "detector": "literal", "o_que_fere": "comentario sem tipo", "cura": "abrir com tipo"},
        ],
    }
    aps_regua_ok, _, _, _ = verificar_card_regua(
        alvo="#4438", texto=card_ideia, comentarios=comentario_ok, lista=lista_disc, fecha_existe=False,
    )
    assert aps_regua_ok == []

    aps_regua_ruim, _, _, _ = verificar_card_regua(
        alvo="#4438", texto=card_ideia, comentarios=comentario_ruim, lista=lista_disc, fecha_existe=False,
    )
    assert [a.id for a in aps_regua_ruim] == ["C1"]


# ------------------------------------------------------------------ DT #1387


def test_dt1387_ensaiar_recusa_versao_curta_e_ausente_como_trocar(tmp_path: Path) -> None:
    from _olaria import __main__ as olaria_main

    arq = tmp_path / "mudanca.yaml"
    arq.write_text("fichas:\n  - classe: verbo\n    chave: verbo:busca\n", encoding="utf-8")

    env = {"OLARIA_URL": "http://127.0.0.1:9", "OLARIA_CHAVE": "segredo-teste", "PF_CADEIRA": "engenharia"}

    # Versão curta (ex.: prefixo devolvido em resumo) deve ser recusada com saída 2 e versao-invalida
    s_curta = olaria_main.executar(["ensaiar", "trocar", "verbo", "verbo:busca", "01a20f99", str(arq)], env=env)
    assert s_curta.codigo == 2
    msg_curta = s_curta.stdout + s_curta.stderr
    assert "versao-invalida" in msg_curta or "uuid v7" in msg_curta

    # Sem versão posicional no formato <classe> <chave> deve recusar com versao-ausente
    s_sem = olaria_main.executar(["ensaiar", "trocar", "verbo", "verbo:busca", str(arq)], env=env)
    assert s_sem.codigo == 2
    msg_sem = s_sem.stdout + s_sem.stderr
    assert "versao-ausente" in msg_sem or "exige" in msg_sem

    # Versão curta no caminho do escritor também deve recusar com versao-invalida
    with pytest.raises(olaria_main.Uso) as exc_info:
        olaria_main._preparar_ensaiar_escritor(
            ["trocar", "verbo", "verbo:busca", "01a20f99", str(arq)],
            ["trocar", "verbo", "verbo:busca", "01a20f99"],
            [str(arq)],
            verbo="casa",
        )
    assert exc_info.value.codigo == "versao-invalida"

    # Conteúdo marcado como parte deve ser recusado no ensaiar como no criar/trocar
    arq_parte = tmp_path / "parte.yaml"
    arq_parte.write_text("# parte\nfichas:\n  - classe: verbo\n    chave: verbo:x\n", encoding="utf-8")
    s_parte = olaria_main.executar(["ensaiar", "criar", str(arq_parte)], env=env)
    assert s_parte.codigo == 2
    assert "parte" in (s_parte.stdout + s_parte.stderr)


# ------------------------------------------------------------------ DT #1389


def test_dt1389_arvore_segura_filtra_vedados_antes_de_listar_ou_abrir(tmp_path: Path) -> None:
    mod = _carregar_modulo("arvore_segura", BIN_DIR / "_ops" / "arvore_segura.py")

    (tmp_path / "acesso").mkdir()
    (tmp_path / "acesso" / "politica.yaml").write_text("segredo_marcado_1389: sim\n", encoding="utf-8")
    (tmp_path / "acesso" / "sujeitos.yaml").write_text("segredo_marcado_1389: suj\n", encoding="utf-8")
    (tmp_path / "acesso" / "pep.py").write_text("# segredo_marcado_1389 publico\n", encoding="utf-8")
    (tmp_path / "segredos").mkdir()
    (tmp_path / "segredos" / "token.txt").write_text("segredo_marcado_1389: tok\n", encoding="utf-8")
    (tmp_path / "atalho.txt").symlink_to(tmp_path / "acesso" / "politica.yaml")

    arqs = mod.listar_arquivos_permitidos(tmp_path)
    assert arqs == ["acesso/pep.py"]

    # Envolve git para garantir que nenhum caminho vedado chega aos argumentos do git grep
    log_argv = tmp_path / "git_argv.log"
    fake_git = tmp_path / "fake-git.sh"
    fake_git.write_text(
        f"#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" >> {str(log_argv)!r}\nexec /usr/bin/git \"$@\"\n",
        encoding="utf-8",
    )
    fake_git.chmod(0o755)

    linhas = mod.procurar_em_arvore(
        tmp_path,
        mod.OpcoesBusca(termos=("segredo_marcado_1389",), git_bin=str(fake_git)),
    )
    assert len(linhas) == 1
    assert linhas[0].startswith("acesso/pep.py:")

    passados = log_argv.read_text(encoding="utf-8").splitlines()
    assert not any("politica.yaml" in a or "sujeitos.yaml" in a or "token.txt" in a or "atalho.txt" in a for a in passados)


def test_dt1389_ops_ler_e_listar_arvore_da_release_barram_vedados(tmp_path: Path) -> None:
    rel_raiz = tmp_path / "opt"
    rev = rel_raiz / "platafirma-core" / "abc1234"
    (rev / "acesso").mkdir(parents=True)
    (rev / "acesso" / "politica.yaml").write_text("regra: secreta\n", encoding="utf-8")
    (rev / "acesso" / "pep.py").write_text("# publico\n", encoding="utf-8")
    (rev / "atalho_pol.txt").symlink_to(rev / "acesso" / "politica.yaml")
    (rel_raiz / "platafirma-core" / "current").symlink_to("abc1234")

    env = {
        **os.environ,
        "PF_RELEASE_RAIZ": str(rel_raiz),
        "PLATAFIRMA_RELEASE": str(rel_raiz / "current"),
        "PLATAFIRMA_INSTANCIA": str(tmp_path / "inst"),
        "PF_OPS_PYTHON": sys.executable,
    }

    # ops listar omite politica.yaml e o symlink para ela
    r_lis = subprocess.run(
        [str(BIN_DIR / "ops"), "listar", "arvore-da-release", "platafirma-core"],
        capture_output=True, text=True, env=env, timeout=30, check=False,
    )
    assert r_lis.returncode == 0, r_lis.stderr
    assert "acesso/pep.py" in r_lis.stdout
    assert "politica.yaml" not in r_lis.stdout
    assert "atalho_pol.txt" not in r_lis.stdout

    # ops ler recusa politica.yaml com 4 segredo-fora-do-leitor
    r_ler = subprocess.run(
        [str(BIN_DIR / "ops"), "ler", "arvore-da-release", "platafirma-core", "acesso/politica.yaml"],
        capture_output=True, text=True, env=env, timeout=30, check=False,
    )
    assert r_ler.returncode == 4
    assert "segredo-fora-do-leitor" in r_ler.stderr

    # ops ler recusa caminho vedado inexistente com 4 (sem vazar existência)
    r_inex = subprocess.run(
        [str(BIN_DIR / "ops"), "ler", "arvore-da-release", "platafirma-core", "acesso/sujeitos.yaml"],
        capture_output=True, text=True, env=env, timeout=30, check=False,
    )
    assert r_inex.returncode == 4
    assert "segredo-fora-do-leitor" in r_inex.stderr

    # ops ler recusa symlink interno que resolve para arquivo vedado
    r_sym = subprocess.run(
        [str(BIN_DIR / "ops"), "ler", "arvore-da-release", "platafirma-core", "atalho_pol.txt"],
        capture_output=True, text=True, env=env, timeout=30, check=False,
    )
    assert r_sym.returncode == 4
    err_obj = json.loads(r_sym.stderr.strip().splitlines()[-1])
    assert err_obj["codigo"] == "segredo-fora-do-leitor"
