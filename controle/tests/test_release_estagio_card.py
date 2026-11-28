# componente: componente:verbo-release
"""Contrato do estágio 4 de `release promover` (card #3150, trava "sem resposta do
arquiteto, implementar como cliente de tarefas"): depois de trocar current, resolve
o card pelo PR que mesclou o sha (nunca da mensagem de commit), comenta e move para
entregue (dono, 27/09), e confere o card — tudo via `tarefas`/`release conferir card`
diretos. Ramo fora do padrão `fabrica/<card>-...`, ou `gh`/registro indisponível,
pula o estágio sem barrar a promoção.

Só story e task andam a entregue (DT 39, #2856): em 28/09 um ramo `fabrica/3060-...`
levou a feature #3060 a entregue e o rastreador encerrou as cinco filhas em cascata.
Feature, épico ou nível ilegível só recebem o comentário.

Isola o mesmo Ambiente de test_release_construir_venv_registro.py, com um `gh` e um
`tarefas` de mentira em PATH (gravam o que foram chamados; git redireciona a URL
"github.com" declarada para o forge bare local via url.insteadOf — sem rede).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "bin" / "release"

LOCK_SEM_DEP = "# fixture: venv vazio, sem dependência\n"
URL_FAKE = "https://github.com/exemplo/fixture.git"


def _python_de_sistema() -> str:
    casa = str(Path.home())
    for candidato in ("/usr/bin/python3.12", "/usr/bin/python3", sys.executable):
        if candidato and os.path.isabs(candidato) and os.access(candidato, os.X_OK) \
                and not candidato.startswith(casa):
            return candidato
    pytest.skip("nenhum python de sistema fora do HOME para construir venv de fixture")


def _git(cwd: Path, *args: str, env=None) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True, env=env)


def _escreve(base: Path, rel: str, texto: str) -> None:
    caminho = base / rel
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(texto, encoding="utf-8", newline="\n")


def _commit(wt: Path, msg: str, env=None) -> str:
    _git(wt, "add", "-A", env=env)
    _git(wt, "commit", "-q", "-m", msg, env=env)
    r = subprocess.run(["git", "-C", str(wt), "rev-parse", "HEAD"],
                        capture_output=True, text=True, check=True, env=env)
    return r.stdout.strip()


class Ambiente:
    def __init__(self, tmp_path: Path, python_exe: str):
        self.tmp = tmp_path
        self.wt = tmp_path / "wt" / "fixture"
        self.forge = tmp_path / "forge" / "fixture.git"
        self.wt.mkdir(parents=True)
        self.forge.parent.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "--bare", str(self.forge)],
                        check=True, capture_output=True)

        # url.insteadOf: a URL "github.com" declarada no registro de familias e
        # exigida pelo regex de resolver_card_do_sha, mas o git de fato usa o
        # forge bare local — sem rede.
        gitconfig = tmp_path / "gitconfig"
        gitconfig.write_text(
            f'[url "{self.forge}"]\n    insteadOf = {URL_FAKE}\n', encoding="utf-8")

        stub_bin = tmp_path / "stub-bin"
        stub_bin.mkdir()
        self.tarefas_log = tmp_path / "tarefas.log"
        self.release_log = tmp_path / "release-chamadas.log"

        acervo_stub = stub_bin / "acervo"
        acervo_stub.write_text(
            "#!/usr/bin/env bash\n"
            "if [ \"$1\" = ler ] && [ \"$2\" = casa ] && [ \"$3\" = stack ]; then echo '[]'; exit 0; fi\n"
            "exit 1\n", encoding="utf-8")
        acervo_stub.chmod(0o755)

        gh_stub = stub_bin / "gh"
        gh_stub.write_text(
            "#!/usr/bin/env bash\n"
            "case \"$*\" in *.title*) printf '%s\\n' \"${GH_STUB_TEXTO:-}\"; exit 0 ;; esac\n"
            "if [ \"$1\" = api ]; then printf '%s\\n' \"${GH_STUB_REF:-}\"; exit 0; fi\n"
            "exit 1\n", encoding="utf-8")
        gh_stub.chmod(0o755)

        # `ler` imprime o cabeçalho do item como o rastreador (2ª linha: `#N · nível · estado`)
        # e sai 0 sempre: é leitura; TAREFAS_RC vale para comentar e mover.
        tarefas_stub = stub_bin / "tarefas"
        tarefas_stub.write_text(
            "#!/usr/bin/env bash\n"
            "{\n"
            "  printf 'ARGS: %s\\n' \"$*\"\n"
            "  if [ \"$1\" = comentar ]; then printf 'STDIN: '; cat; printf '\\n'; fi\n"
            "  printf -- '---\\n'\n"
            "} >> \"$TAREFAS_LOG\"\n"
            "if [ \"$1\" = ler ]; then\n"
            "  if [ -n \"${TAREFAS_NIVEL:-}\" ]; then\n"
            "    printf '# titulo de fixture\\n#%s · %s · %s · cadeira: engenharia\\n' \"$2\" \"$TAREFAS_NIVEL\" \"${TAREFAS_ESTADO:-priorizada}\"\n"
            "  fi\n"
            "  exit 0\n"
            "fi\n"
            "if [ -n \"${TAREFAS_ERRO:-}\" ]; then printf '%s\\n' \"$TAREFAS_ERRO\" >&2; fi\n"
            "exit \"${TAREFAS_RC:-0}\"\n", encoding="utf-8")
        tarefas_stub.chmod(0o755)

        release_stub = stub_bin / "release"
        release_stub.write_text(
            "#!/usr/bin/env bash\n"
            "printf 'ARGS: %s\\n' \"$*\" >> \"$RELEASE_LOG\"\n"
            "exit 0\n", encoding="utf-8")
        release_stub.chmod(0o755)

        _git(self.wt, "init", "-q", "-b", "main")
        _git(self.wt, "config", "user.name", "fixture")
        _git(self.wt, "config", "user.email", "fixture@test.local")
        _escreve(self.wt, "lock.txt", LOCK_SEM_DEP)
        self.sha1 = _commit(self.wt, "fixture inicial")
        _git(self.wt, "remote", "add", "origin", str(self.forge))
        _git(self.wt, "push", "-q", "-u", "origin", "main")

        self.env = dict(os.environ)
        self.env["PF_RELEASE_RAIZ"] = str(tmp_path / "opt")
        self.env["PLATAFIRMA_INSTANCIA"] = str(tmp_path / "srv")
        self.env["PLATAFIRMA_FAMILIAS"] = str(tmp_path / "familias.json")
        from _olaria_local import subir_olaria_local

        self._srv_olaria, env_olaria = subir_olaria_local()
        self.env.update(env_olaria)
        self.env["PLATAFIRMA_VENVS"] = str(tmp_path / "venvs.json")
        self.env["PLATAFIRMA_PYTHON"] = python_exe
        self.env["PF_RELEASE_PORTA"] = "0"
        self.env["GIT_CONFIG_GLOBAL"] = str(gitconfig)
        self.env["TAREFAS_LOG"] = str(self.tarefas_log)
        self.env["RELEASE_LOG"] = str(self.release_log)
        Path(self.env["PLATAFIRMA_FAMILIAS"]).write_text(
            json.dumps({"fixture": URL_FAKE}), encoding="utf-8")
        Path(self.env["PLATAFIRMA_VENVS"]).write_text(
            json.dumps({"fx": {"familia": "fixture", "lock": "lock.txt"}}), encoding="utf-8")
        self.env["PATH"] = f"{stub_bin}{os.pathsep}" + self.env.get("PATH", "")

    def run(self, *args: str, gh_ref: str = "", tarefas_rc: int = 0,
            nivel: str = "story", estado: str = "priorizada",
            gh_texto: str = "titulo do PR\nfecha #4242",
            tarefas_erro: str = "") -> subprocess.CompletedProcess:
        env = dict(self.env)
        env["GH_STUB_REF"] = gh_ref
        env["GH_STUB_TEXTO"] = gh_texto
        env["TAREFAS_RC"] = str(tarefas_rc)
        env["TAREFAS_NIVEL"] = nivel
        env["TAREFAS_ESTADO"] = estado
        env["TAREFAS_ERRO"] = tarefas_erro
        return subprocess.run([str(SCRIPT), *args], env=env,
                               capture_output=True, text=True, timeout=90)

    def commit(self, arquivos: dict) -> str:
        for rel, texto in arquivos.items():
            _escreve(self.wt, rel, texto)
        sha = _commit(self.wt, f"fixture: {', '.join(arquivos)}")
        _git(self.wt, "push", "-q", "origin", "main")
        return sha


@pytest.fixture()
def amb(tmp_path):
    return Ambiente(tmp_path, _python_de_sistema())


def test_estagio_card_resolve_e_comenta_e_move(amb):
    r = amb.run("promover", "fixture", gh_ref="fabrica/4242-teste-estagio")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "card:      4242 movido para entregue" in r.stdout

    log = amb.tarefas_log.read_text(encoding="utf-8")
    assert "ARGS: comentar 4242" in log
    assert "no ar" in log
    # particao decidida pelo dono em 27/09 (arq:0095 regra 3): story no ar vai a entregue
    assert "ARGS: mover 4242 entregue" in log

    release_log = amb.release_log.read_text(encoding="utf-8")
    assert "ARGS: conferir card 4242" in release_log


@pytest.mark.parametrize("texto", ["titulo do PR\nsem a linha", "fecha #42420", "refecha #4242"])
def test_pr_sem_fecha_deixa_em_execucao(amb, texto):
    # #3260: o PR do ato novo levou o card a entregue com a retirada ainda por fazer
    r = amb.run("promover", "fixture", gh_ref="fabrica/4242-teste-estagio", gh_texto=texto)
    assert r.returncode == 0, r.stdout + r.stderr
    log = amb.tarefas_log.read_text(encoding="utf-8")
    assert "ARGS: comentar 4242" in log
    assert "ARGS: mover" not in log
    assert "4242 segue em execução" in r.stdout
    assert "AVISO" not in r.stdout + r.stderr


def test_fecha_no_titulo_tambem_move(amb):
    r = amb.run("promover", "fixture", gh_ref="fabrica/4242-teste-estagio",
                gh_texto="Retira X (Fecha #4242)\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ARGS: mover 4242 entregue" in amb.tarefas_log.read_text(encoding="utf-8")


def test_task_tambem_vai_a_entregue(amb):
    r = amb.run("promover", "fixture", gh_ref="fabrica/4242-teste-estagio", nivel="task")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ARGS: mover 4242 entregue" in amb.tarefas_log.read_text(encoding="utf-8")


@pytest.mark.parametrize("nivel", ["feature", "épico"])
def test_feature_e_epico_so_recebem_comentario(amb, nivel):
    # DT 39: ramo fabrica/3060-... levou a feature #3060 a entregue e encerrou as filhas
    r = amb.run("promover", "fixture", gh_ref="fabrica/4242-teste-estagio", nivel=nivel)
    assert r.returncode == 0, r.stdout + r.stderr
    log = amb.tarefas_log.read_text(encoding="utf-8")
    assert "ARGS: comentar 4242" in log
    assert "ARGS: mover" not in log
    assert f"4242 é {nivel}" in r.stdout and "só comentou" in r.stdout
    assert "AVISO" not in r.stdout + r.stderr


def test_nivel_ilegivel_nao_move(amb):
    r = amb.run("promover", "fixture", gh_ref="fabrica/4242-teste-estagio", nivel="")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ARGS: mover" not in amb.tarefas_log.read_text(encoding="utf-8")
    assert "nível ilegível" in r.stdout


def test_card_que_recusa_nao_derruba_a_promocao(amb):
    # 27/09: sob set -e, a recusa do rastreador abortava o verbo com exit 1 depois do
    # current trocado e ANTES do restart da porta, que ficava servindo o codigo anterior.
    r = amb.run("promover", "fixture", gh_ref="fabrica/4242-teste-estagio", tarefas_rc=1)
    assert r.returncode == 0, r.stdout + r.stderr
    # o promover desvia stderr para o log da promocao e resume na tela: o aviso sai em um dos dois
    saida = r.stdout + r.stderr
    assert "AVISO" in saida and "4242" in saida, saida
    assert r.stdout.strip().splitlines()[-1] == amb.sha1


def test_story_com_task_aberta_leva_a_primeira_linha_da_recusa_ao_aviso(amb):
    # R39 da spec tarefas (#4223): o rastreador recusa a entrega da story com task aberta e
    # nomeia a task; o aviso do promover imprime a PRIMEIRA linha da recusa, e só ela.
    recusa = ("a story tem task aberta e não vai a `entregue`: #9001 «task de prova» está em "
              "`em-execucao` (R39 da spec tarefas).\nConclua a task com `tarefas mover 9001 entregue`")
    r = amb.run("promover", "fixture", gh_ref="fabrica/4242-teste-estagio", tarefas_rc=1,
                tarefas_erro=recusa)
    assert r.returncode == 0, r.stdout + r.stderr
    saida = r.stdout + r.stderr
    assert "4242 não moveu para entregue" in saida
    assert "recusa do rastreador: a story tem task aberta e não vai a `entregue`: #9001 «task de prova»" in saida
    assert "Conclua a task com" not in saida
    assert r.stdout.strip().splitlines()[-1] == amb.sha1


def test_entrega_sem_recusa_nao_imprime_linha_de_recusa(amb):
    r = amb.run("promover", "fixture", gh_ref="fabrica/4242-teste-estagio")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "recusa do rastreador" not in r.stdout + r.stderr


@pytest.mark.parametrize("nivel", ["story", "task", "feature"])
@pytest.mark.parametrize("estado", ["entregue", "Entregue (terminal)"])
def test_card_ja_entregue_nao_comenta_nem_move(amb, nivel, estado):
    # #3883 (R22): o rastreador recusa comentário em card entregue; o estágio lê o estado antes,
    # não comenta, não move e não derruba a promoção. O cabeçalho real traz `Entregue (terminal)`.
    r = amb.run("promover", "fixture", gh_ref="fabrica/4242-teste-estagio", nivel=nivel, estado=estado)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "card:      #4242 já entregue — sem comentário (R22)" in r.stdout
    log = amb.tarefas_log.read_text(encoding="utf-8")
    assert "ARGS: ler 4242" in log
    assert "ARGS: comentar" not in log and "ARGS: mover" not in log
    assert "AVISO" not in r.stdout + r.stderr
    assert r.stdout.strip().splitlines()[-1] == amb.sha1


@pytest.mark.parametrize("estado", ["Em execução (delivery)", "Em homologação (delivery)", "priorizada"])
def test_card_aberto_segue_comentando_e_movendo(amb, estado):
    # só `entregue` muda o estágio 4: os outros estados seguem o caminho de antes
    r = amb.run("promover", "fixture", gh_ref="fabrica/4242-teste-estagio", estado=estado)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "já entregue" not in r.stdout
    log = amb.tarefas_log.read_text(encoding="utf-8")
    assert "ARGS: comentar 4242" in log and "ARGS: mover 4242 entregue" in log


def test_estado_ilegivel_segue_o_caminho_de_antes(amb):
    # cabeçalho sem estado (ou `tarefas ler` mudo): não há o que ler, comenta como antes
    r = amb.run("promover", "fixture", gh_ref="fabrica/4242-teste-estagio", nivel="")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "já entregue" not in r.stdout
    assert "ARGS: comentar 4242" in amb.tarefas_log.read_text(encoding="utf-8")


def test_dt668_feature_comenta_com_insumo(amb):
    r = amb.run("promover", "fixture", gh_ref="fabrica/4269-feature", nivel="feature", estado="Captada (funil)")
    assert r.returncode == 0, r.stdout + r.stderr
    log = amb.tarefas_log.read_text(encoding="utf-8")
    assert "ARGS: comentar 4269" in log
    assert "STDIN: insumo: release promover fixture:" in log


def test_dt1452_story_comenta_com_conferencia(amb):
    r = amb.run("promover", "fixture", gh_ref="fabrica/4242-story", nivel="story", estado="Em execução (delivery)")
    assert r.returncode == 0, r.stdout + r.stderr
    log = amb.tarefas_log.read_text(encoding="utf-8")
    assert "ARGS: comentar 4242" in log
    assert "STDIN: conferência: release promover fixture:" in log


def test_dt668_falha_ao_comentar_traz_recusa_do_rastreador(amb):
    r_err = amb.run("promover", "fixture", gh_ref="fabrica/4269-feature", nivel="feature",
                    estado="Captada (funil)", tarefas_rc=4, tarefas_erro="tipo obrigatorio em feature")
    assert r_err.returncode == 0, r_err.stdout + r_err.stderr
    saida = r_err.stdout + r_err.stderr
    assert "AVISO — comentário em 4269 falhou (tarefas saiu 4)" in saida
    assert "recusa do rastreador: tipo obrigatorio em feature" in saida


def test_estagio_card_pula_sem_pr_fabrica(amb):
    r = amb.run("promover", "fixture", gh_ref="ti/algum-ramo-de-mesa")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "estagio 4 pulado" in r.stdout
    log = amb.tarefas_log.read_text(encoding="utf-8")
    assert "ARGS: ler " not in log and "ARGS: comentar " not in log and "ARGS: mover " not in log
    assert "ARGS: api-corpo POST /deploys" in log


def test_estagio_card_pula_sem_pr_nenhum(amb):
    r = amb.run("promover", "fixture", gh_ref="")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "estagio 4 pulado" in r.stdout
    log = amb.tarefas_log.read_text(encoding="utf-8")
    assert "ARGS: ler " not in log and "ARGS: comentar " not in log and "ARGS: mover " not in log
    assert "ARGS: api-corpo POST /deploys" in log


def test_promover_registra_deploy_no_rastreador(amb):
    # DT 129: release promover registra o deploy via tarefas api-corpo POST /deploys; falha nao trava
    r = amb.run("promover", "fixture", gh_ref="", tarefas_rc=1)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "deploy:    AVISO" in (r.stdout + r.stderr), f"STDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
    assert "ARGS: api-corpo POST /deploys" in amb.tarefas_log.read_text(encoding="utf-8")


def test_dt809_ramo_fabrica_sem_slug_resolve_e_move(amb):
    # DT 809: repo abrir <repo> <card> sem --slug abre fabrica/<card>; estagio 4 reconhece e move.
    r = amb.run("promover", "fixture", gh_ref="fabrica/4319", gh_texto="Entrega\nfecha #4319")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "card:      4319 movido para entregue" in r.stdout
    log = amb.tarefas_log.read_text(encoding="utf-8")
    assert "ARGS: comentar 4319" in log
    assert "ARGS: mover 4319 entregue" in log

    amb.commit({"b.txt": "2\n"})
    r_inv = amb.run("promover", "fixture", gh_ref="fabrica/4319abc", gh_texto="fecha #4319")
    assert r_inv.returncode == 0, r_inv.stdout + r_inv.stderr
    assert "estagio 4 pulado" in r_inv.stdout
