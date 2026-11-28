# componente: componente:verbo-repo
"""Contrato da bancada do `repo`: abrir, achar, ficar em dia e fechar (card:3149;
spec_ambiente-de-desenvolvimento §2 §5; arq:0109 §2 §5).

Git real contra bare local, sem rede e sem gh. Prova: a pasta por cadeira E card; a
resolucao sem fallback ao cache e sem heuristica (ambiguo pede <repo>@<chave>); a migracao
da pasta plana legada; `sincronizar` nos cinco casos do card; o fecho idempotente de
`empurrar` e `commitar`; e o `sanear` que so remove o entregue ou o fora do eixo, salvando
antes em wip/ o que so existe na bancada. Alem disso (card #3096): a marca de sessao viva
na pasta -- duas sessoes da MESMA cadeira no MESMO card, a segunda recusada nomeando a
primeira, e --assumir tomando a pasta; e a linha "proximo:" no fim de abrir, commitar,
sincronizar e empurrar -- inclusive na variante `abrir --da-producao` (revisao do PR
#306), que tem a mesma guarda e o mesmo "proximo:" das tres formas (ramo novo, conforme
na reabertura, e destacado sem card). Nao prova: o forge de verdade (PR mesclado lido do
gh -- aqui so o ramo apagado do origin), nem `pr-*` de verdade (o "proximo:" de pr-abrir
e so leitura de codigo), nem o pre-push (os clones de teste nao tem hooksPath).
"""
import json
import os
import subprocess
from pathlib import Path

REPO_BIN = Path(__file__).resolve().parents[2] / "bin" / "repo"
IDENT = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
         "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def _git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env={**os.environ, **IDENT}).stdout.strip()


def _montar(tmp_path):
    origem = tmp_path / "origem.git"
    semente = tmp_path / "semente"
    bancada = tmp_path / "bancada"
    _git("init", "--bare", "-b", "main", str(origem))
    _git("init", "-b", "main", str(semente))
    (semente / "LEIA.md").write_text("x\n")
    _git("add", "LEIA.md", cwd=semente)
    _git("commit", "-m", "semente", cwd=semente)
    _git("remote", "add", "origin", str(origem), cwd=semente)
    _git("push", "origin", "main", cwd=semente)
    bancada.mkdir()
    _git("clone", str(origem), str(bancada / "demo"))
    return bancada


def _repo(tmp_path, bancada, sessao, *args, env_extra=None):
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "PLATAFIRMA_BANCADA": str(bancada),
        "PF_RELEASE_RAIZ": str(tmp_path / "release"),
        "PLATAFIRMA_INSTANCIA": str(tmp_path / "instancia"),
        "PF_CADEIRA": "claudinho-ti",
        "PF_SESSAO": sessao,
        "PF_TAREFAS_BIN": "/bin/true",
        **IDENT,
        **(env_extra or {}),
    }
    return subprocess.run([str(REPO_BIN), *args], env=env, capture_output=True, text=True, check=False)


def _main_novo(tmp_path, arquivo="NOVO.md", texto="novo\n"):
    """Outra mao mescla em main: commit na semente, empurrado ao origin."""
    semente = tmp_path / "semente"
    _git("pull", "-q", "origin", "main", cwd=semente)
    (semente / arquivo).write_text(texto)
    _git("add", arquivo, cwd=semente)
    _git("commit", "-m", f"main: {arquivo}", cwd=semente)
    _git("push", "-q", "origin", "main", cwd=semente)


def _abrir_42(tmp_path, bancada):
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "42", "--slug", "x")
    assert r.returncode == 0, r.stderr
    return bancada / "wt" / "demo" / "ti" / "42-x"


def _commit_em(wt, arquivo, texto):
    (wt / arquivo).write_text(texto)
    _git("add", arquivo, cwd=wt)
    _git("commit", "-m", f"card: {arquivo}", cwd=wt)


# --- abrir e achar ------------------------------------------------------------------------

def test_abrir_cria_worktree_por_cadeira_e_card_e_move_o_card(tmp_path):
    bancada = _montar(tmp_path)
    r = _repo(tmp_path, bancada, "sessao-1", "abrir", "demo", "42", "--slug", "x")
    assert r.returncode == 0, r.stderr
    assert (bancada / "wt" / "demo" / "ti" / "42-x" / ".git").exists()
    assert not (bancada / "wt" / "demo" / "ti" / ".git").exists()
    assert "atras de origin/main: 0" in r.stdout and "arvore limpa" in r.stdout
    assert "card #42: em-refinamento-tecnico" in r.stdout


def test_abrir_de_novo_move_o_card_e_diz_o_atraso(tmp_path):
    """Reabrir e idempotente para a MESMA sessao (a marca de sessao viva do #3096 nao muda
    isso); sessao diferente no mesmo card e outro teste, abaixo. Desde o #3526 (R20) a bancada
    ja aberta tambem move o card: a story de uma fita que volta nao fica onde estava."""
    bancada = _montar(tmp_path)
    _abrir_42(tmp_path, bancada)
    _main_novo(tmp_path)
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "42", "--slug", "x")
    assert r.returncode == 0, r.stderr
    assert "bancada já aberta" in r.stdout
    assert "atras de origin/main: 1" in r.stdout
    assert "card #42: em-refinamento-tecnico" in r.stdout


def test_abrir_sem_card_com_slug_abre_ramo_da_cadeira(tmp_path):
    bancada = _montar(tmp_path)
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "--slug", "faxina")
    assert r.returncode == 0, r.stderr
    wt = bancada / "wt" / "demo" / "ti" / "faxina"
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=wt) == "ti/faxina"


def test_outra_sessao_da_mesma_cadeira_acha_a_bancada_sem_fallback(tmp_path):
    bancada = _montar(tmp_path)
    _abrir_42(tmp_path, bancada)
    r = _repo(tmp_path, bancada, "sessao-2", "estado", "demo")
    assert r.returncode == 0, r.stderr
    assert "fallback" not in r.stderr
    assert "fabrica/42-x" in r.stdout


def test_estado_diz_o_atraso_contra_origin_main_depois_de_buscar(tmp_path):
    bancada = _montar(tmp_path)
    _abrir_42(tmp_path, bancada)
    _main_novo(tmp_path)
    r = _repo(tmp_path, bancada, "s1", "estado", "demo")
    assert r.returncode == 0, r.stderr
    assert "origin/main  ·  atras 1" in r.stdout


def test_worktree_legado_por_sessao_segue_legivel_ate_a_cadeira_ter_o_seu(tmp_path):
    bancada = _montar(tmp_path)
    _git("worktree", "add", "-b", "fabrica/7-legado",
         str(bancada / "wt" / "demo" / "sessao-velha"), "origin/main", cwd=bancada / "demo")
    r = _repo(tmp_path, bancada, "sessao-velha", "estado", "demo")
    assert r.returncode == 0, r.stderr
    assert "fabrica/7-legado" in r.stdout


def test_dois_cards_da_mesma_cadeira_nao_colidem_e_ambiguo_pede_a_chave(tmp_path):
    """O defeito medido em 26/09: dois cards da mesma cadeira na MESMA pasta. E o de antes
    desta revisao: sem chave, o desempate por mtime do .git escolhia pela hora do add."""
    bancada = _montar(tmp_path)
    _abrir_42(tmp_path, bancada)
    assert _repo(tmp_path, bancada, "s2", "abrir", "demo", "43", "--slug", "y").returncode == 0
    assert (bancada / "wt" / "demo" / "ti" / "42-x" / ".git").exists()
    assert (bancada / "wt" / "demo" / "ti" / "43-y" / ".git").exists()

    r = _repo(tmp_path, bancada, "s2", "estado", "demo")
    assert r.returncode == 2, r.stdout
    assert "demo@42-x" in r.stderr and "demo@43-y" in r.stderr

    r = _repo(tmp_path, bancada, "s2", "estado", "demo@42-x")
    assert r.returncode == 0, r.stderr
    assert "fabrica/42-x" in r.stdout


def test_ler_sem_bancada_le_origin_main_e_escrita_da_vizinho(tmp_path):
    """#2856 linha 81: leitura sem bancada le origin/main do forge; escrita segue exigindo bancada."""
    bancada = _montar(tmp_path)
    r = _repo(tmp_path, bancada, "sessao-1", "ler", "demo", "LEIA.md")
    assert r.returncode == 0, r.stderr
    assert "sem bancada: lendo origin/main@" in r.stderr
    assert "desconhecido" not in r.stderr

    r = _repo(tmp_path, bancada, "sessao-1", "commitar", "demo", "-m", "x", "LEIA.md")
    assert r.returncode == 1, r.stderr
    assert "vizinho: repo abrir" in r.stderr
    assert "desconhecido" not in r.stderr


def test_abrir_migra_a_pasta_plana_legada_antes_de_aninhar(tmp_path):
    """wt/<repo>/<cadeira> que e ela propria worktree: a aninhada nasceria dentro dela."""
    bancada = _montar(tmp_path)
    plana = bancada / "wt" / "demo" / "ti"
    _git("worktree", "add", "-b", "fabrica/7-legado", str(plana), "origin/main", cwd=bancada / "demo")
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "42", "--slug", "x")
    assert r.returncode == 0, r.stderr
    assert "migrada" in r.stdout
    assert not (plana / ".git").exists()
    assert (plana / "7-legado" / ".git").exists()
    assert (plana / "42-x" / ".git").exists()


def test_abrir_recusa_aninhar_em_plana_suja(tmp_path):
    bancada = _montar(tmp_path)
    plana = bancada / "wt" / "demo" / "ti"
    _git("worktree", "add", "-b", "fabrica/7-legado", str(plana), "origin/main", cwd=bancada / "demo")
    (plana / "meio.txt").write_text("trabalho\n")
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "42", "--slug", "x")
    assert r.returncode == 4, r.stdout
    assert (plana / "meio.txt").exists()
    assert not (plana / "42-x").exists()


def test_dt1492_pf_bancada_e_raizes_py_recusam_caminho_proibido(tmp_path, monkeypatch):
    """DT 1492: pf_bancada e raizes.bancada() recusam (saida 4) /opt, /srv, release e instancia."""
    import sys

    lib_dir = str(REPO_BIN.parents[1] / "lib")
    if lib_dir not in sys.path:
        sys.path.insert(0, lib_dir)
    import raizes

    rel_raiz = tmp_path / "release"
    inst_raiz = tmp_path / "instancia"
    proibidos = [
        "/opt/platafirma/wt",
        "/srv/platafirma/wt",
        str(rel_raiz / "sub"),
        str(inst_raiz / "sub"),
    ]
    for alvo in proibidos:
        r = _repo(tmp_path, Path(alvo), "s1", "estado", "demo")
        assert r.returncode == 4, f"env {alvo}: rc={r.returncode} stderr={r.stderr}"
        assert "recusa: bancada" in r.stderr

    arq = tmp_path / "bancada_cfg"
    arq.write_text(f"{rel_raiz}/via-arquivo\n", encoding="utf-8")
    r_arq = _repo(
        tmp_path,
        tmp_path / "nao-usado",
        "s1",
        "estado",
        "demo",
        env_extra={"PLATAFIRMA_BANCADA": "", "PLATAFIRMA_ARQUIVO_BANCADA": str(arq)},
    )
    assert r_arq.returncode == 4, f"arquivo: rc={r_arq.returncode} stderr={r_arq.stderr}"
    assert "recusa: bancada" in r_arq.stderr

    monkeypatch.setenv("PF_RELEASE_RAIZ", str(rel_raiz))
    monkeypatch.setenv("PLATAFIRMA_INSTANCIA", str(inst_raiz))
    monkeypatch.setenv("PLATAFIRMA_ARQUIVO_BANCADA", str(arq))
    for alvo in proibidos:
        monkeypatch.setenv("PLATAFIRMA_BANCADA", alvo)
        try:
            raizes.bancada()
            raise AssertionError(f"esperava BancadaProibida para {alvo}")
        except raizes.BancadaProibida as exc:
            assert exc.saida == 4

    monkeypatch.delenv("PLATAFIRMA_BANCADA", raising=False)
    try:
        raizes.bancada()
        raise AssertionError("esperava BancadaProibida via arquivo")
    except raizes.BancadaProibida as exc:
        assert exc.saida == 4


# --- marca de sessao viva: pasta de uma sessao so (card #3096) ------------------------

def test_abrir_recusa_segunda_sessao_no_mesmo_card_nomeando_a_primeira(tmp_path):
    bancada = _montar(tmp_path)
    _abrir_42(tmp_path, bancada)
    r = _repo(tmp_path, bancada, "sessao-2", "abrir", "demo", "42", "--slug", "x")
    assert r.returncode == 4, r.stdout
    assert "s1" in r.stderr
    assert "desde" in r.stderr


def test_abrir_mesma_sessao_reabre_sem_recusa(tmp_path):
    bancada = _montar(tmp_path)
    _abrir_42(tmp_path, bancada)
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "42", "--slug", "x")
    assert r.returncode == 0, r.stderr


def test_abrir_assumir_toma_a_pasta_e_registra_a_troca(tmp_path):
    bancada = _montar(tmp_path)
    _abrir_42(tmp_path, bancada)
    r = _repo(tmp_path, bancada, "sessao-2", "abrir", "demo", "42", "--slug", "x", "--assumir")
    assert r.returncode == 0, r.stderr
    assert "s1" in r.stderr

    r2 = _repo(tmp_path, bancada, "s1", "abrir", "demo", "42", "--slug", "x")
    assert r2.returncode == 4, r2.stdout
    assert "sessao-2" in r2.stderr


def test_abrir_cartoes_diferentes_da_mesma_sessao_nao_colidem(tmp_path):
    """A marca de sessao e sobre a PASTA (card), nunca sobre a cadeira inteira: a mesma
    sessao abrindo outro card nao encontra pasta de ninguem."""
    bancada = _montar(tmp_path)
    _abrir_42(tmp_path, bancada)
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "43", "--slug", "y")
    assert r.returncode == 0, r.stderr


# --- proximo: o passo seguinte do guia desenvolvimento (card #3096) --------------------

def test_abrir_termina_com_proximo(tmp_path):
    bancada = _montar(tmp_path)
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "42", "--slug", "x")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().splitlines()[-1] == "próximo: teste rodar demo <alvo>"


# --- abrir move o card e grava o executor, com a bancada nova e com a ja aberta (card #3526, R20) ---

def _tarefas_falsa(tmp_path, nivel="story", estado="priorizada", editar_rc=0, mover_rc=0):
    """Um `tarefas` de mentira: `api GET /itens/N` devolve nivel e estado como o rastreador, `editar`
    e `mover` saem com o codigo pedido, e cada chamada fica em `tarefas-falsa.log`."""
    falso = tmp_path / "tarefas-falsa"
    log = tmp_path / "tarefas-falsa.log"
    item = json.dumps({"id": 42, "nivel_nome": nivel, "estado": estado})
    falso.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >> "{log}"\n'
        'case "$1" in\n'
        f"  api) echo '{item}' ;;\n"
        f'  editar) echo "erro de mentira" >&2; [ {editar_rc} -eq 0 ] && echo "item 42 editado"; exit {editar_rc} ;;\n'
        f'  mover) [ {mover_rc} -eq 0 ] && echo "item 42 -> Em refinamento técnico: t" || echo "recusado"; exit {mover_rc} ;;\n'
        "esac\n")
    falso.chmod(0o755)
    return falso, log


def _chamadas_de_tarefas(log):
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def test_abrir_bancada_nova_de_story_grava_o_executor_e_move(tmp_path):
    bancada = _montar(tmp_path)
    falso, log = _tarefas_falsa(tmp_path)
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "42", "--slug", "x", env_extra={"PF_TAREFAS_BIN": str(falso)})
    assert r.returncode == 0, r.stderr
    assert "card #42: executor claudinho-ti" in r.stdout
    assert "card #42: em-refinamento-tecnico" in r.stdout
    assert _chamadas_de_tarefas(log) == ["api GET /itens/42", "editar 42 --executor claudinho-ti",
                                         "mover 42 em-refinamento-tecnico"]
    assert r.stdout.strip().splitlines()[-1] == "próximo: teste rodar demo <alvo>"


def test_abrir_com_a_bancada_ja_aberta_move_a_story_e_grava_o_executor(tmp_path):
    """O caminho que o card nomeia: antes, so a bancada nova movia o card."""
    bancada = _montar(tmp_path)
    _abrir_42(tmp_path, bancada)
    falso, log = _tarefas_falsa(tmp_path)
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "42", "--slug", "x", env_extra={"PF_TAREFAS_BIN": str(falso)})
    assert r.returncode == 0, r.stderr
    assert "bancada já aberta" in r.stdout
    assert _chamadas_de_tarefas(log) == ["api GET /itens/42", "editar 42 --executor claudinho-ti",
                                         "mover 42 em-refinamento-tecnico"]
    assert r.stdout.strip().splitlines()[-1] == "próximo: teste rodar demo <alvo>"


def test_abrir_com_a_plana_migrada_do_mesmo_card_tambem_move_e_grava(tmp_path):
    bancada = _montar(tmp_path)
    plana = bancada / "wt" / "demo" / "ti"
    _git("worktree", "add", "-b", "fabrica/42-x", str(plana), "origin/main", cwd=bancada / "demo")
    falso, log = _tarefas_falsa(tmp_path)
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "42", "--slug", "x", env_extra={"PF_TAREFAS_BIN": str(falso)})
    assert r.returncode == 0, r.stderr
    assert "migrada da pasta plana" in r.stdout
    assert _chamadas_de_tarefas(log) == ["api GET /itens/42", "editar 42 --executor claudinho-ti",
                                         "mover 42 em-refinamento-tecnico"]


def test_abrir_task_tambem_grava_o_executor(tmp_path):
    bancada = _montar(tmp_path)
    falso, log = _tarefas_falsa(tmp_path, nivel="task")
    assert _repo(tmp_path, bancada, "s1", "abrir", "demo", "42", "--slug", "x",
                 env_extra={"PF_TAREFAS_BIN": str(falso)}).returncode == 0
    assert "editar 42 --executor claudinho-ti" in _chamadas_de_tarefas(log)


def test_abrir_feature_move_mas_nao_grava_executor(tmp_path):
    """Feature e epico nao executam: o executor e de story e task."""
    bancada = _montar(tmp_path)
    falso, log = _tarefas_falsa(tmp_path, nivel="feature")
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "42", "--slug", "x", env_extra={"PF_TAREFAS_BIN": str(falso)})
    assert r.returncode == 0, r.stderr
    assert _chamadas_de_tarefas(log) == ["api GET /itens/42", "mover 42 em-refinamento-tecnico"]
    assert "executor" not in r.stdout


def test_abrir_falha_em_gravar_o_executor_so_avisa_e_o_card_ainda_move(tmp_path):
    """A trava do card: a falha em gravar o executor nao derruba a abertura da bancada."""
    bancada = _montar(tmp_path)
    falso, log = _tarefas_falsa(tmp_path, editar_rc=1)
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "42", "--slug", "x", env_extra={"PF_TAREFAS_BIN": str(falso)})
    assert r.returncode == 0, r.stderr
    assert "executor NAO gravado (exit 1)" in r.stdout
    assert "mover 42 em-refinamento-tecnico" in _chamadas_de_tarefas(log)
    assert (bancada / "wt" / "demo" / "ti" / "42-x" / ".git").exists()


def test_abrir_story_parada_avisa_e_diz_o_que_o_rastreador_respondeu(tmp_path):
    bancada = _montar(tmp_path)
    falso, _ = _tarefas_falsa(tmp_path, estado="despriorizada", mover_rc=1)
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "42", "--slug", "x", env_extra={"PF_TAREFAS_BIN": str(falso)})
    assert r.returncode == 0, r.stderr
    assert "PARADA (despriorizada)" in r.stdout and "tarefas mover 42 priorizada" in r.stdout
    assert "rastreador recusou mover (exit 1)" in r.stdout
    assert "executor claudinho-ti" in r.stdout, "a abertura registra quem pegou, mesmo parada"


def test_abrir_sem_o_item_legivel_nao_grava_executor_e_nao_derruba(tmp_path):
    """Rastreador fora (ou verbo que nao le): sem nivel conhecido o executor nao se grava, e o mover segue."""
    bancada = _montar(tmp_path)
    falso = tmp_path / "tarefas-sem-item"
    falso.write_text('#!/usr/bin/env bash\n[ "$1" = api ] && exit 1\necho movido\n')
    falso.chmod(0o755)
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "42", "--slug", "x", env_extra={"PF_TAREFAS_BIN": str(falso)})
    assert r.returncode == 0, r.stderr
    assert "executor" not in r.stdout and "card #42: em-refinamento-tecnico" in r.stdout


def test_commitar_recusa_story_de_codigo_fora_de_em_execucao(tmp_path):
    """arq:0096, Consequências (card #3599): commitar numa bancada de card de código
    cuja story não está em em-execucao sai 4 e avisa para escrever o Plano."""
    bancada = _montar(tmp_path)
    falso, _ = _tarefas_falsa(tmp_path, nivel="story", estado="em-refinamento-tecnico")
    _repo(tmp_path, bancada, "s1", "abrir", "demo", "42", "--slug", "x", env_extra={"PF_TAREFAS_BIN": str(falso)})
    wt = bancada / "wt" / "demo" / "ti" / "42-x"
    (wt / "novo.py").write_text("x = 1\n")
    r = _repo(tmp_path, bancada, "s1", "commitar", "demo@42-x", "-m", "teste (#42)", "novo.py",
              env_extra={"PF_TAREFAS_BIN": str(falso)})
    assert r.returncode == 4, r.stderr
    assert "story #42 em em-refinamento-tecnico: a dona escreve o Plano (tarefas modelo story refinada), e a executora o revisa e move para em-execucao" in r.stderr

    # Depois de mover a story para em-execucao, commitar sai 0
    falso_exec, _ = _tarefas_falsa(tmp_path, nivel="story", estado="em-execucao")
    r2 = _repo(tmp_path, bancada, "s1", "commitar", "demo@42-x", "-m", "teste (#42)", "novo.py",
               env_extra={"PF_TAREFAS_BIN": str(falso_exec)})
    assert r2.returncode == 0, r2.stderr
    assert "commit em demo@42-x" in r2.stdout


def test_commitar_em_bancada_sem_card_nao_recusa(tmp_path):
    bancada = _montar(tmp_path)
    falso, _ = _tarefas_falsa(tmp_path, nivel="story", estado="em-refinamento-tecnico")
    _repo(tmp_path, bancada, "s1", "abrir", "demo", "--slug", "faxina", env_extra={"PF_TAREFAS_BIN": str(falso)})
    wt = bancada / "wt" / "demo" / "ti" / "faxina"
    (wt / "novo.py").write_text("x = 1\n")
    r = _repo(tmp_path, bancada, "s1", "commitar", "demo@faxina", "-m", "faxina", "novo.py",
              env_extra={"PF_TAREFAS_BIN": str(falso)})
    assert r.returncode == 0, r.stderr


# --- abrir --da-producao (revisao do PR #306, card #3096): a mesma trava (a) e o
# mesmo "proximo:" (d) valem para a variante que abre do sha de producao, nao so para
# a que nasce de origin/main -- nenhum teste do PR original exercitava este caminho.

def _publicar_producao(tmp_path, bancada, nome="demo"):
    """Aponta PF_RELEASE_RAIZ/<nome>/current para o HEAD do clone, como release faria."""
    sha = _git("rev-parse", "HEAD", cwd=bancada / nome)
    fam = tmp_path / "release" / nome
    (fam / sha).mkdir(parents=True)
    (fam / "current").symlink_to(fam / sha)
    return sha


def test_abrir_da_producao_ramo_novo_guarda_sessao_e_termina_com_proximo(tmp_path):
    bancada = _montar(tmp_path)
    _publicar_producao(tmp_path, bancada)
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "--da-producao", "42", "--slug", "x")
    assert r.returncode == 0, r.stderr
    wt = bancada / "wt" / "demo" / "ti" / "42-x"
    assert (wt / ".git").exists()
    assert r.stdout.strip().splitlines()[-1] == "próximo: teste rodar demo <alvo>"
    # a marca de sessao viva ficou escrita (guarda_sessao_viva rodou): outra sessao no
    # mesmo card e recusada, exatamente como no caminho sem --da-producao.
    r2 = _repo(tmp_path, bancada, "sessao-2", "abrir", "demo", "--da-producao", "42", "--slug", "x")
    assert r2.returncode == 4, r2.stdout
    assert "s1" in r2.stderr and "desde" in r2.stderr


def test_abrir_da_producao_conforme_tambem_guarda_sessao_e_termina_com_proximo(tmp_path):
    bancada = _montar(tmp_path)
    _publicar_producao(tmp_path, bancada)
    assert _repo(tmp_path, bancada, "s1", "abrir", "demo", "--da-producao", "42", "--slug", "x").returncode == 0
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "--da-producao", "42", "--slug", "x")
    assert r.returncode == 0, r.stderr
    assert "conforme:" in r.stdout
    assert r.stdout.strip().splitlines()[-1] == "próximo: teste rodar demo <alvo>"
    r2 = _repo(tmp_path, bancada, "sessao-2", "abrir", "demo", "--da-producao", "42", "--slug", "x")
    assert r2.returncode == 4, r2.stdout
    assert "s1" in r2.stderr


def test_abrir_da_producao_assumir_toma_a_pasta(tmp_path):
    bancada = _montar(tmp_path)
    _publicar_producao(tmp_path, bancada)
    assert _repo(tmp_path, bancada, "s1", "abrir", "demo", "--da-producao", "42", "--slug", "x").returncode == 0
    r = _repo(tmp_path, bancada, "sessao-2", "abrir", "demo", "--da-producao", "42", "--slug", "x", "--assumir")
    assert r.returncode == 0, r.stderr
    assert "s1" in r.stderr
    r2 = _repo(tmp_path, bancada, "s1", "abrir", "demo", "--da-producao", "42", "--slug", "x")
    assert r2.returncode == 4, r2.stdout
    assert "sessao-2" in r2.stderr


def test_abrir_da_producao_sem_card_fica_destacado_e_tambem_termina_com_proximo(tmp_path):
    bancada = _montar(tmp_path)
    _publicar_producao(tmp_path, bancada)
    r = _repo(tmp_path, bancada, "s1", "abrir", "demo", "--da-producao")
    assert r.returncode == 0, r.stderr
    assert "HEAD destacado" in r.stdout
    assert r.stdout.strip().splitlines()[-1] == "próximo: teste rodar demo <alvo>"


# --- sincronizar: os cinco casos do card ------------------------------------------------

def test_sincronizar_em_dia_sai_0_ja_em_dia(tmp_path):
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    _commit_em(wt, "card.md", "c\n")
    r = _repo(tmp_path, bancada, "s1", "sincronizar", "demo")
    assert r.returncode == 0, r.stderr
    assert "sincronizado" in r.stdout
    r = _repo(tmp_path, bancada, "s1", "sincronizar", "demo")
    assert r.returncode == 0, r.stderr
    assert "já em dia" in r.stdout


def test_sincronizar_main_novo_mescla_e_empurra(tmp_path):
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    _commit_em(wt, "card.md", "c\n")
    _main_novo(tmp_path)
    r = _repo(tmp_path, bancada, "s1", "sincronizar", "demo")
    assert r.returncode == 0, r.stderr
    assert "mesclou origin/main" in r.stdout
    assert (wt / "NOVO.md").exists()
    remoto = _git("ls-remote", "origin", "refs/heads/main", cwd=wt).split()[0]
    assert remoto == _git("rev-parse", "HEAD", cwd=wt)


def test_sincronizar_conflito_sai_4_lista_e_deixa_a_bancada_aberta(tmp_path):
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    _commit_em(wt, "LEIA.md", "do card\n")
    antes = _git("rev-parse", "HEAD", cwd=wt)
    _main_novo(tmp_path, "LEIA.md", "de main\n")
    r = _repo(tmp_path, bancada, "s1", "sincronizar", "demo")
    assert r.returncode == 4, r.stdout
    assert "conflito: LEIA.md" in r.stderr
    assert "mescla aberta" in r.stderr
    assert "repo git demo merge --abort" in r.stderr
    assert _git("rev-parse", "HEAD", cwd=wt) == antes
    assert "UU LEIA.md" in _git("status", "--porcelain", cwd=wt)


def test_sincronizar_arvore_suja_sai_4_antes_de_mesclar(tmp_path):
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    (wt / "meio.txt").write_text("x\n")
    _main_novo(tmp_path)
    r = _repo(tmp_path, bancada, "s1", "sincronizar", "demo")
    assert r.returncode == 4, r.stdout
    assert "vizinho: repo commitar" in r.stderr
    # #2856 linha 241: so ha nao rastreado (artefato, cache), e o que serve e o clean, nao o commitar
    assert "repo git demo clean -n -d" in r.stderr
    assert not (wt / "NOVO.md").exists()


def test_sincronizar_arvore_suja_rastreada_nao_nomeia_o_clean(tmp_path):
    """Com arquivo rastreado alterado o clean seria o conselho errado: apagaria trabalho. Fica
    so o commitar."""
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    _commit_em(wt, "card.md", "c\n")
    (wt / "card.md").write_text("mudou\n")
    _main_novo(tmp_path)
    r = _repo(tmp_path, bancada, "s1", "sincronizar", "demo")
    assert r.returncode == 4, r.stdout
    assert "vizinho: repo commitar" in r.stderr
    assert "clean -n -d" not in r.stderr


def test_sincronizar_ramo_divergido_mescla_origin_ramo(tmp_path):
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    _commit_em(wt, "card.md", "c\n")
    assert _repo(tmp_path, bancada, "s1", "empurrar", "demo").returncode == 0
    outra = tmp_path / "outra-mao"
    _git("clone", "-q", "-b", "fabrica/42-x", str(tmp_path / "origem.git"), str(outra))
    _commit_em(outra, "da-outra.md", "o\n")
    _git("push", "-q", "origin", "fabrica/42-x", cwd=outra)
    _commit_em(wt, "local.md", "l\n")
    r = _repo(tmp_path, bancada, "s1", "sincronizar", "demo")
    assert r.returncode == 0, r.stderr
    assert "mesclou origin/fabrica/42-x" in r.stdout
    assert (wt / "da-outra.md").exists() and (wt / "local.md").exists()


def test_sincronizar_entrega_na_main_e_termina_com_proximo_promover(tmp_path):
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    _commit_em(wt, "card.md", "c\n")
    r = _repo(tmp_path, bancada, "s1", "sincronizar", "demo")
    assert r.returncode == 0, r.stderr
    head = _git("rev-parse", "HEAD", cwd=wt)
    assert _git("ls-remote", "origin", "refs/heads/main", cwd=wt).split()[0] == head
    assert r.stdout.strip().splitlines()[-1] == f"próximo: release promover demo {head}"
    assert "pr-abrir" not in r.stdout + r.stderr


# --- fecho idempotente ------------------------------------------------------------------

def test_empurrar_repetido_devolve_ja_feito(tmp_path):
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    _commit_em(wt, "card.md", "c\n")
    r = _repo(tmp_path, bancada, "s1", "empurrar", "demo")
    assert r.returncode == 0, r.stderr
    assert "[lido do forge]" in r.stdout
    r = _repo(tmp_path, bancada, "s1", "empurrar", "demo")
    assert r.returncode == 0, r.stderr
    assert "já feito" in r.stdout


def test_commitar_sem_nada_novo_devolve_ja_feito_e_o_estado_do_forge(tmp_path):
    bancada = _montar(tmp_path)
    _abrir_42(tmp_path, bancada)
    r = _repo(tmp_path, bancada, "s1", "commitar", "demo", "-m", "nada", "LEIA.md")
    assert r.returncode == 0, r.stderr
    assert "já feito" in r.stdout
    assert "forge: origin/fabrica/42-x ausente" in r.stdout
    assert r.stdout.strip().splitlines()[-1] == "próximo: repo sincronizar demo"


def test_commitar_novo_tambem_termina_com_proximo_sincronizar(tmp_path):
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    (wt / "card.md").write_text("c\n")
    r = _repo(tmp_path, bancada, "s1", "commitar", "demo", "-m", "card", "card.md")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().splitlines()[-1] == "próximo: repo sincronizar demo"


def test_empurrar_guarda_o_ramo_e_termina_com_proximo_sincronizar(tmp_path):
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    main_antes = _git("ls-remote", "origin", "refs/heads/main", cwd=wt).split()[0]
    _commit_em(wt, "card.md", "c\n")
    r = _repo(tmp_path, bancada, "s1", "empurrar", "demo")
    assert r.returncode == 0, r.stderr
    assert _git("ls-remote", "origin", "refs/heads/main", cwd=wt).split()[0] == main_antes
    assert r.stdout.strip().splitlines()[-1] == "próximo: repo sincronizar demo"


# --- sanear: so o entregue ou o fora do eixo some, e nada sem salvar ---------------------

def test_sanear_remove_bancada_cujo_ramo_foi_apagado_do_origin(tmp_path):
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    _git("push", "-u", "origin", "fabrica/42-x", cwd=wt)
    _git("push", "origin", "--delete", "fabrica/42-x", cwd=wt)
    r = _repo(tmp_path, bancada, "s9", "sanear")
    assert r.returncode == 0, r.stderr + r.stdout
    assert not wt.exists()
    assert "entregue: ramo apagado do origin" in r.stdout


def test_sanear_nunca_remove_bancada_de_ramo_nunca_empurrado(tmp_path):
    """Ausente do origin porque nunca subiu nao e entregue: e bancada viva."""
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    _commit_em(wt, "card.md", "so aqui\n")
    r = _repo(tmp_path, bancada, "s9", "sanear")
    assert r.returncode == 0, r.stderr + r.stdout
    assert (wt / "card.md").exists()
    assert "removida" not in r.stdout
    assert "viva (fabrica/42-x, " in r.stdout and "nao toco" in r.stdout


def test_sanear_nao_toca_bancada_viva_suja(tmp_path):
    """O que o #950 mediu: sanear alheio levou a escrita nao commitada para um wip/."""
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    (wt / "meio.txt").write_text("escrevendo\n")
    r = _repo(tmp_path, bancada, "s9", "sanear")
    assert r.returncode == 0, r.stderr + r.stdout
    assert (wt / "meio.txt").exists()
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=wt) == "fabrica/42-x"


def test_sanear_remove_bancada_limpa_ancestral_de_origin_main(tmp_path):
    """DT-1409: bancada limpa cuja ponta ja foi entregue direto em main (sem PR)."""
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    _commit_em(wt, "direto.md", "entregue direto em main\n")
    _git("push", "origin", "HEAD:main", cwd=wt)
    r = _repo(tmp_path, bancada, "s9", "sanear")
    assert r.returncode == 0, r.stderr + r.stdout
    assert not wt.exists()
    assert "entregue: ancestral de origin/main" in r.stdout


def test_sanear_relatar_nao_apaga_e_nomeia(tmp_path):
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    _git("push", "-u", "origin", "fabrica/42-x", cwd=wt)
    _git("push", "origin", "--delete", "fabrica/42-x", cwd=wt)
    r = _repo(tmp_path, bancada, "s9", "sanear", "--relatar")
    assert r.returncode == 1, r.stdout
    assert wt.exists()
    assert "relataria remover (entregue" in r.stdout


def test_sanear_fora_do_eixo_salva_commit_so_local_e_remove(tmp_path):
    bancada = _montar(tmp_path)
    wt = bancada / "wt" / "demo" / "0a1b2c3d-1111-2222-3333-444455556666"
    _git("worktree", "add", "-b", "fabrica/9-velho", str(wt), "origin/main", cwd=bancada / "demo")
    _commit_em(wt, "velho.md", "v\n")
    ponta = _git("rev-parse", "HEAD", cwd=wt)
    r = _repo(tmp_path, bancada, "s9", "sanear")
    assert r.returncode == 0, r.stderr + r.stdout
    assert not wt.exists()
    assert "salvos em origin/wip/ti/fabrica/9-velho-" in r.stdout
    wips = _git("ls-remote", "origin", "refs/heads/wip/*", cwd=bancada / "demo")
    assert ponta in wips


def test_sanear_migra_plana_limpa_ao_eixo(tmp_path):
    bancada = _montar(tmp_path)
    plana = bancada / "wt" / "demo" / "ti"
    _git("worktree", "add", "-b", "fabrica/7-legado", str(plana), "origin/main", cwd=bancada / "demo")
    r = _repo(tmp_path, bancada, "s9", "sanear")
    assert r.returncode == 0, r.stderr + r.stdout
    assert (plana / "7-legado" / ".git").exists()


def test_sanear_cache_sujo_salva_em_wip_e_destaca_uma_vez_so(tmp_path):
    """Cache sujo: salva e destaca. Na passada seguinte, cache ja destacado e limpo nao gera
    wip de novo (a revisao do PR 206 achou o destacado virando wip/detached-* todo dia)."""
    bancada = _montar(tmp_path)
    (bancada / "demo" / "novo.txt").write_text("x\n")
    r = _repo(tmp_path, bancada, "s9", "sanear")
    assert r.returncode == 0, r.stderr + r.stdout
    assert "salvo em origin/wip/ti/" in r.stdout
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=bancada / "demo") == "HEAD"
    r = _repo(tmp_path, bancada, "s9", "sanear")
    assert r.returncode == 0, r.stderr + r.stdout
    assert "wip" not in r.stdout
    r = _repo(tmp_path, bancada, "s9", "sanear", "--relatar")
    assert r.returncode == 0, r.stdout
    assert "conforme:" in r.stdout


def test_procurar_aceita_o_termo_posicional_e_o_prefixo_depois(tmp_path):
    """#2856 linha 82: `repo procurar <repo> <termo>` recusava o termo posicional (exit 2)."""
    bancada = _montar(tmp_path)
    _abrir_42(tmp_path, bancada)
    posicional = _repo(tmp_path, bancada, "s1", "procurar", "demo", "x")
    com_flag = _repo(tmp_path, bancada, "s1", "procurar", "demo", "--termo", "x")
    assert posicional.returncode == 0, posicional.stderr
    assert "LEIA.md" in posicional.stdout and posicional.stdout == com_flag.stdout
    com_prefixo = _repo(tmp_path, bancada, "s1", "procurar", "demo", "x", "LEIA.md")
    assert com_prefixo.returncode == 0 and "LEIA.md" in com_prefixo.stdout
    # DT 8: múltiplos caminhos posicionais são aceitos (ex.: LEIA.md e outro)
    com_dois = _repo(tmp_path, bancada, "s1", "procurar", "demo", "x", "LEIA.md", "inexistente.md")
    assert com_dois.returncode == 0 and "LEIA.md" in com_dois.stdout
    sem_termo = _repo(tmp_path, bancada, "s1", "procurar", "demo")
    assert sem_termo.returncode == 2 and "termo obrigat" in sem_termo.stderr


def test_procurar_com_termo_repetido_casa_qualquer_um_e_cada_um_literal(tmp_path):
    """#2856 linha 443: uma chamada com vários termos, no lugar de uma busca por termo."""
    bancada = _montar(tmp_path)
    _abrir_42(tmp_path, bancada)
    um = _repo(tmp_path, bancada, "s1", "procurar", "demo", "--termo", "x")
    dois = _repo(tmp_path, bancada, "s1", "procurar", "demo", "--termo", "termo-que-nao-existe", "--termo", "x")
    assert dois.returncode == 0, dois.stderr
    assert "LEIA.md" in dois.stdout and dois.stdout == um.stdout
    nenhum = _repo(tmp_path, bancada, "s1", "procurar", "demo", "--termo", "zz-nada", "--termo", "yy-nada")
    assert nenhum.returncode == 0 and "zz-nada | yy-nada" in nenhum.stdout
    # DT #420: busca com regex (ERE) por padrão, como rg; --literal desliga
    alternancia = _repo(tmp_path, bancada, "s1", "procurar", "demo", "--termo", "x|zz-nada")
    assert alternancia.returncode == 0 and "LEIA.md" in alternancia.stdout
    literal = _repo(tmp_path, bancada, "s1", "procurar", "demo", "--literal", "--termo", "x|zz-nada")
    assert "não encontrado" in literal.stdout
    vazio = _repo(tmp_path, bancada, "s1", "procurar", "demo", "--termo", "")
    assert vazio.returncode == 2
    # spec repo §2: termo que parece flag chega ao git como dado (-e), nunca como opção
    # (`--help` fica de fora: o verbo o lê antes de qualquer ato e imprime o uso)
    for flag in ("-x", "--open-files-in-pager"):
        r = _repo(tmp_path, bancada, "s1", "procurar", "demo", "--termo", flag, "--termo", "x")
        assert r.returncode == 0 and "LEIA.md" in r.stdout, (flag, r.stderr)
    # vários termos com prefixo: o ramo do `-- <prefixo>`
    com_prefixo = _repo(tmp_path, bancada, "s1", "procurar", "demo", "--termo", "zz-nada", "--termo", "x",
                        "LEIA.md")
    assert com_prefixo.returncode == 0 and "LEIA.md" in com_prefixo.stdout


# --- commitar sem caminho: o bruto da abertura da sessao em diante (card #3354, arq:0123 regra 10) -----------

def _sessao_aberta_em(tmp_path, instante, texto=None):
    """Um `sessao` falso: `ver <id> --json` devolve o objeto como o verbo de verdade (`aberto_em` ou nulo); `texto`
    troca a resposta por qualquer outra coisa. Grava os argumentos que recebeu em `sessao-falsa.args`."""
    falso = tmp_path / "sessao-falsa"
    resposta = texto if texto is not None else json.dumps({"sessao_id": "s1", "cadeira": "ti", "aberto_em": instante})
    falso.write_text(f"#!/usr/bin/env bash\necho \"$*\" > \"$0.args\"\necho '{resposta}'\n")
    falso.chmod(0o755)
    return falso


def _bruto_do_dia(tmp_path, dia, eventos):
    pasta = tmp_path / "instancia" / "var" / "log" / "ops"
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / f"ops-{dia}.jsonl").write_text("".join(json.dumps(e) + "\n" for e in eventos), encoding="utf-8")


def _commitar_sem_caminho(tmp_path, bancada, sessao_bin, hoje="2026-11-10"):
    return _repo(tmp_path, bancada, "s1", "commitar", "demo", "-m", "sem caminho",
                 env_extra={"PF_SESSAO_BIN": str(sessao_bin), "PF_HOJE": hoje})


def test_commitar_sem_caminho_com_o_dia_da_abertura_ja_cortado_sai_3_com_o_nome_do_dia(tmp_path):
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    (wt / "DEPOIS.md").write_text("d\n")
    _bruto_do_dia(tmp_path, "2026-11-09", [{"tool": "write_file", "sessao_id": "s1", "path": str(wt / "DEPOIS.md")}])
    r = _commitar_sem_caminho(tmp_path, bancada, _sessao_aberta_em(tmp_path, "2026-10-02T15:00:00+00:00"))
    assert r.returncode == 3, r.stdout + r.stderr
    assert (tmp_path / "sessao-falsa.args").read_text(encoding="utf-8").strip() == "ver s1 --json"
    assert "2026-10-02" in r.stderr and "já foi cortado" in r.stderr and "nomeie os caminhos" in r.stderr
    assert _git("status", "--porcelain", cwd=wt) == "?? DEPOIS.md", "nada commitado: conjunto parcial é pior que nenhum"


def test_commitar_sem_caminho_le_da_abertura_em_diante_e_nao_antes(tmp_path):
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    for nome in ("ANTES.md", "DEPOIS.md"):
        (wt / nome).write_text("x\n")
    _bruto_do_dia(tmp_path, "2026-10-29", [{"tool": "write_file", "sessao_id": "s1", "path": str(wt / "ANTES.md")}])
    _bruto_do_dia(tmp_path, "2026-10-31", [{"tool": "write_file", "sessao_id": "s1", "path": str(wt / "DEPOIS.md")}])
    r = _commitar_sem_caminho(tmp_path, bancada, _sessao_aberta_em(tmp_path, "2026-10-30T15:00:00.123456+00:00"))
    assert r.returncode == 0, r.stdout + r.stderr
    assert _git("show", "--name-only", "--format=", "HEAD", cwd=wt) == "DEPOIS.md"
    assert _git("status", "--porcelain", cwd=wt) == "?? ANTES.md"


def test_commitar_sem_caminho_usa_o_dia_da_porta_e_nao_o_do_utc(tmp_path):
    """02:30 UTC de 31/10 é 23:30 de 30/10 em Sao_Paulo: o dia da abertura é 30/10, e o evento desse dia entra."""
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    (wt / "DO_DIA.md").write_text("x\n")
    _bruto_do_dia(tmp_path, "2026-10-30", [{"tool": "write_file", "sessao_id": "s1", "path": str(wt / "DO_DIA.md")}])
    r = _commitar_sem_caminho(tmp_path, bancada, _sessao_aberta_em(tmp_path, "2026-10-31T02:30:00+00:00"))
    assert r.returncode == 0, r.stdout + r.stderr
    assert _git("show", "--name-only", "--format=", "HEAD", cwd=wt) == "DO_DIA.md"


def test_commitar_sem_caminho_sem_a_data_da_abertura_sai_3(tmp_path):
    bancada = _montar(tmp_path)
    _abrir_42(tmp_path, bancada)
    r = _commitar_sem_caminho(tmp_path, bancada, _sessao_aberta_em(tmp_path, None))
    assert r.returncode == 3 and "data da abertura" in r.stderr and "nomeie os caminhos" in r.stderr
    r = _commitar_sem_caminho(tmp_path, bancada, tmp_path / "nao-existe")
    assert r.returncode == 3 and "data da abertura" in r.stderr
    r = _commitar_sem_caminho(tmp_path, bancada, _sessao_aberta_em(tmp_path, None, texto="sessao s1 nao existe ou expirou"))
    assert r.returncode == 3 and "data da abertura" in r.stderr, "o texto que não é JSON não vira data"
    r = _commitar_sem_caminho(tmp_path, bancada, _sessao_aberta_em(tmp_path, "ontem"))
    assert r.returncode == 3 and "ilegível" in r.stderr


def test_commitar_aceita_arquivo_removido_via_git_rm(tmp_path):
    """DT #208: repo commitar com arquivo removido por git rm aceita o caminho nomeado."""
    bancada = _montar(tmp_path)
    wt = _abrir_42(tmp_path, bancada)
    arq = wt / "remover.txt"
    arq.write_text("vai sumir\n")
    _git("add", "remover.txt", cwd=wt)
    _git("commit", "-m", "adiciona remover.txt", cwd=wt)
    _git("rm", "remover.txt", cwd=wt)
    assert not arq.exists()
    r = _repo(tmp_path, bancada, "s1", "commitar", "demo@42-x", "-m", "remove arquivo (#42)", "remover.txt")
    assert r.returncode == 0, r.stderr + r.stdout
    assert "caminho 'remover.txt' não existe na bancada" not in r.stderr
    assert "remover.txt" not in _git("ls-files", cwd=wt).splitlines()
