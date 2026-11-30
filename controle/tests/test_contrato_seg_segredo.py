# componente: componente:verbo-seg
"""Contrato dos atos de segredo e keycloak em `seg` (#3053).

Cobre:
- `seg segredo ler`:
  - Recusa exit 4 sob stdout TTY (pty)
  - Recusa exit 4 com processo pai igual a PF_PORTA_PID (mesmo com arquivo da porta renomeado) e libera via verbo filho
  - Target <nome> sem stack: 0 achados -> 1, >1 -> 2 (candidatos), 1 -> 0
  - Target <stack>/<nome>: inexistente -> 1, existente -> 0
- `seg segredo listar`:
  - Lista nome, stack, bytes, mtime, modo; nunca valor
  - Exit 1 se algum arquivo != 600 ou dir != 700 (nomeando qual)
- `seg segredo gravar`:
  - Stdin vazio -> exit 2
  - Alvo sem stack -> exit 2
  - Escrita atomica: dir 700, arquivo 600
- `seg segredo gerar` (DT #593):
  - Sorteia valor aleatorio (default 32 bytes hex) e grava em 0600 sem imprimir
  - Suporta --bytes N e --hex; valor nunca aparece em stdout/stderr/log
  - Recusa alvo fora de <stack>/<nome>, --bytes invalido e flag desconhecida (exit 2)
- `seg segredo importar`:
  - .env parseado para dir 700 e arquivos 600
  - Imprime apenas os nomes
  - Nao apaga nem edita .env
- `seg segredo rotacionar`:
  - docker falso simula kcadm.sh
  - Arquivo 600 criado e valor ausente de stdout/stderr/log
- `seg keycloak entrar`:
  - Falha com variaveis ausentes (mostra nomes com <oculto>)
  - Sucesso com variaveis presentes
- `seg segredo exigidos` (card #3145 frente D, porta de `deploy <stack> segredos`):
  - exigido (acervo.stack.segredos, via `bin/acervo` real ao lado de `bin/seg`) x
    presente em $SEG_SECRETS_DIR, so nomes
  - todos presentes -> 0 · falta algum -> 1, nomeando so o nome (nunca o valor) ·
    stack inexistente -> 1 · acervo indisponivel (docker sem stub) -> 3
"""
import os
import pty
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_RAIZ = Path(__file__).resolve().parents[2]
BIN_SEG = REPO_RAIZ / "bin" / "seg"


@pytest.fixture
def fake_docker(tmp_path):
    d_dir = tmp_path / "bin"
    d_dir.mkdir(parents=True, exist_ok=True)
    docker_bin = d_dir / "docker"
    docker_bin.write_text(
        r"""#!/usr/bin/env bash
set -euo pipefail
if [ "$1" = "exec" ]; then
  shift
  # container name: platafirma-core-keycloak-1
  shift
  if [ "$1" = "sh" ] && [ "$2" = "-c" ]; then
    cmd="$3"
    if [[ "$cmd" == *"config credentials"* ]]; then
      exit 0
    fi
    if [[ "$cmd" == *"KC_BOOTSTRAP_ADMIN_USERNAME"* ]] && [[ "$cmd" == *"["* ]]; then
      if [ -n "${FAKE_FAIL_ENV:-}" ]; then
        exit 1
      fi
      exit 0
    fi
    if [[ "$cmd" == *"env | sed"* ]]; then
      echo "KC_BOOTSTRAP_ADMIN_USERNAME=<oculto>"
      echo "PATH=<oculto>"
      exit 0
    fi
  fi
  if [ "$1" = "/opt/keycloak/bin/kcadm.sh" ]; then
    shift
    if [ "$1" = "get" ] && [ "$2" = "clients" ]; then
      echo '[ { "id" : "test-client-id-uuid" } ]'
      exit 0
    fi
    if [ "$1" = "create" ] && [[ "$2" == clients/*/client-secret ]]; then
      exit 0
    fi
    if [ "$1" = "get" ] && [[ "$2" == clients/*/client-secret ]]; then
      echo '[ { "value" : "super-secret-rotated-value-xyz" } ]'
      exit 0
    fi
    if [ "$1" = "get" ] && [ "$2" = "realms/platafirma" ]; then
      echo '[ { "realm" : "platafirma" } ]'
      exit 0
    fi
  fi
fi
echo "docker-stub: comando desconhecido: $*" >&2
exit 1
""",
        encoding="utf-8",
    )
    docker_bin.chmod(0o755)
    return d_dir


def _run_seg(args, stdin=None, env_extra=None):
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [str(BIN_SEG)] + list(args),
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
    )


def test_gravar_stdin_vazio(tmp_path):
    secrets_dir = tmp_path / "secrets"
    res = _run_seg(["segredo", "gravar", "stack1/chave"], stdin="", env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})
    assert res.returncode == 2
    assert "stdin vazio" in res.stderr


def test_gravar_e_ler_sucesso(tmp_path):
    secrets_dir = tmp_path / "secrets"
    res_grav = _run_seg(
        ["segredo", "gravar", "stack1/chave"],
        stdin="segredo-123",
        env_extra={"SEG_SECRETS_DIR": str(secrets_dir)},
    )
    assert res_grav.returncode == 0
    assert "gravado: stack1/chave (11 bytes)" in res_grav.stdout

    target = secrets_dir / "stack1" / "chave"
    assert target.is_file()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700

    # Ler por stack/nome
    res_ler = _run_seg(["segredo", "ler", "stack1/chave"], env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})
    assert res_ler.returncode == 0
    assert res_ler.stdout == "segredo-123"

    # Ler por nome sem stack
    res_ler_sem_stack = _run_seg(["segredo", "ler", "chave"], env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})
    assert res_ler_sem_stack.returncode == 0
    assert res_ler_sem_stack.stdout == "segredo-123"


def test_ler_recusa_sob_pty(tmp_path):
    secrets_dir = tmp_path / "secrets"
    _run_seg(["segredo", "gravar", "stack1/chave"], stdin="segredo", env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})

    master, slave = pty.openpty()
    env = os.environ.copy()
    env["SEG_SECRETS_DIR"] = str(secrets_dir)
    proc = subprocess.run(
        [str(BIN_SEG), "segredo", "ler", "stack1/chave"],
        stdout=slave,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    os.close(slave)
    os.close(master)
    assert proc.returncode == 4
    assert "segredo não atravessa a porta" in proc.stderr


def test_ler_recusa_pai_porta_por_pid_mesmo_renomeada_e_libera_verbo_filho(tmp_path):
    secrets_dir = tmp_path / "secrets"
    _run_seg(["segredo", "gravar", "stack1/chave"], stdin="segredo", env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})

    # Porta com nome qualquer exporta PF_PORTA_PID = seu próprio PID
    fake_porta = tmp_path / "porta_qualquer_nome.py"
    fake_porta.write_text(
        f"""#!/usr/bin/env python3
import os, subprocess, sys
env = dict(os.environ)
env["PF_PORTA_PID"] = str(os.getpid())
res = subprocess.run(sys.argv[1:], capture_output=True, text=True, env=env)
sys.stdout.write(res.stdout)
sys.stderr.write(res.stderr)
sys.exit(res.returncode)
""",
        encoding="utf-8",
    )
    fake_porta.chmod(0o755)

    # 1) Chamada direta pela porta renomeada -> exit 4
    env = os.environ.copy()
    env["SEG_SECRETS_DIR"] = str(secrets_dir)
    res_direto = subprocess.run(
        [sys.executable, str(fake_porta), str(BIN_SEG), "segredo", "ler", "stack1/chave"],
        capture_output=True, text=True, env=env,
    )
    assert res_direto.returncode == 4
    assert "segredo não atravessa a porta" in res_direto.stderr

    # 2) Chamada via verbo intermediário filho da porta -> PPID != PF_PORTA_PID -> exit 0
    verbo_filho = tmp_path / "verbo_consumidor.sh"
    verbo_filho.write_text(f'#!/usr/bin/env bash\n"{BIN_SEG}" segredo ler stack1/chave\n', encoding="utf-8")
    verbo_filho.chmod(0o755)
    res_filho = subprocess.run(
        [sys.executable, str(fake_porta), str(verbo_filho)],
        capture_output=True, text=True, env=env,
    )
    assert res_filho.returncode == 0, res_filho.stderr
    assert res_filho.stdout.strip() == "segredo"


def test_ler_nome_sem_stack_multiplos_e_zero(tmp_path):
    secrets_dir = tmp_path / "secrets"
    _run_seg(["segredo", "gravar", "stack1/chave"], stdin="v1", env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})
    _run_seg(["segredo", "gravar", "stack2/chave"], stdin="v2", env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})

    # >1 achados -> exit 2 listando candidatos
    res_mult = _run_seg(["segredo", "ler", "chave"], env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})
    assert res_mult.returncode == 2
    assert "stack1/chave" in res_mult.stderr
    assert "stack2/chave" in res_mult.stderr

    # 0 achados -> exit 1
    res_zero = _run_seg(["segredo", "ler", "naoexiste"], env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})
    assert res_zero.returncode == 1


def test_listar_sucesso_e_modo_invalido(tmp_path):
    secrets_dir = tmp_path / "secrets"
    _run_seg(["segredo", "gravar", "stk/s1"], stdin="segredo-conteudo", env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})

    res_ok = _run_seg(["segredo", "listar"], env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})
    assert res_ok.returncode == 0
    assert "s1" in res_ok.stdout
    assert "stk" in res_ok.stdout
    assert "600" in res_ok.stdout
    # Nunca o valor
    assert "segredo-conteudo" not in res_ok.stdout

    # listar com arquivo 644 -> exit 1
    target = secrets_dir / "stk" / "s1"
    target.chmod(0o644)
    res_inval = _run_seg(["segredo", "listar"], env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})
    assert res_inval.returncode == 1
    assert "s1" in res_inval.stderr


def test_importar_env(tmp_path):
    secrets_dir = tmp_path / "secrets"
    env_file = tmp_path / "sample.env"
    env_content = """# Arquivo .env de teste
POSTGRES_USER=myuser
POSTGRES_PASS="p@ssword"
export DB_PORT=5432
"""
    env_file.write_text(env_content, encoding="utf-8")

    res = _run_seg(
        ["segredo", "importar", "core", "--de", str(env_file)],
        env_extra={"SEG_SECRETS_DIR": str(secrets_dir)},
    )
    assert res.returncode == 0
    output_names = res.stdout.strip().splitlines()
    assert set(output_names) == {"POSTGRES_USER", "POSTGRES_PASS", "DB_PORT"}

    # .env nao foi apagado nem editado
    assert env_file.read_text(encoding="utf-8") == env_content

    # Checar arquivos gravados
    user_f = secrets_dir / "core" / "POSTGRES_USER"
    assert user_f.read_text() == "myuser"
    assert stat.S_IMODE(user_f.stat().st_mode) == 0o600

    pass_f = secrets_dir / "core" / "POSTGRES_PASS"
    assert pass_f.read_text() == "p@ssword"


def test_rotacionar_com_docker_falso(tmp_path, fake_docker):
    secrets_dir = tmp_path / "secrets"
    env = {
        "SEG_SECRETS_DIR": str(secrets_dir),
        "PATH": f"{fake_docker}:{os.environ['PATH']}",
    }
    res = _run_seg(
        ["segredo", "rotacionar", "core/kc_secret", "--keycloak-client", "platafirma-web"],
        env_extra=env,
    )
    assert res.returncode == 0
    assert "rotacionado: core/kc_secret <- client platafirma-web (test-client-id-uuid)" in res.stdout

    # Arquivo 600 criado
    secret_file = secrets_dir / "core" / "kc_secret"
    assert secret_file.is_file()
    assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600
    assert secret_file.read_text() == "super-secret-rotated-value-xyz"

    # Valor NUNCA em stdout nem stderr
    assert "super-secret-rotated-value-xyz" not in res.stdout
    assert "super-secret-rotated-value-xyz" not in res.stderr


def test_keycloak_entrar(tmp_path, fake_docker):
    env_ok = {"PATH": f"{fake_docker}:{os.environ['PATH']}"}
    res_ok = _run_seg(["keycloak", "entrar"], env_extra=env_ok)
    assert res_ok.returncode == 0
    assert "sessao kcadm: ok" in res_ok.stdout

    env_fail = {
        "PATH": f"{fake_docker}:{os.environ['PATH']}",
        "FAKE_FAIL_ENV": "1",
    }
    res_fail = _run_seg(["keycloak", "entrar"], env_extra=env_fail)
    assert res_fail.returncode == 1
    assert "KC_BOOTSTRAP_ADMIN_USERNAME=<oculto>" in res_fail.stderr


# --- segredo exigidos (card #3145 frente D; política 0012 / #4517) ----------------
# `seg segredo exigidos` lê a projeção de stacks (`$PF_PROJECOES_DIR/current/stacks.json`),
# sem banco nem docker.

def _projecao_stacks(tmp_path, stacks_json):
    proj_dir = tmp_path / "projecoes"
    cur_dir = proj_dir / "current"
    cur_dir.mkdir(parents=True, exist_ok=True)
    (cur_dir / "stacks.json").write_text(
        f'{{"procedencia": {{"versao_formato": 1}}, "stacks": {stacks_json}}}\n',
        encoding="utf-8",
    )
    return proj_dir

def test_exigidos_todos_presentes(tmp_path):
    secrets_dir = tmp_path / "secrets"
    _run_seg(["segredo", "gravar", "web/API_KEY"], stdin="chave-1",
              env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})
    stacks = ('[{"slug":"web","segredos":["API_KEY"],"papel":null,"critico":false,'
              '"repo":null,"compose":null,"rotas":null,"reversao":null,"gate":null,'
              '"profiles":null,"nota":null,"instancias":null}]')
    proj_dir = _projecao_stacks(tmp_path, stacks)
    env = {"SEG_SECRETS_DIR": str(secrets_dir), "PF_PROJECOES_DIR": str(proj_dir)}

    res = _run_seg(["segredo", "exigidos", "web"], env_extra=env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "chave-1" not in res.stdout
    assert "todos os segredos exigidos" in res.stdout

def test_exigidos_falta_um_sem_vazar_valor(tmp_path):
    secrets_dir = tmp_path / "secrets"
    _run_seg(["segredo", "gravar", "web/API_KEY"], stdin="chave-secreta-xyz",
              env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})
    stacks = ('[{"slug":"web","segredos":["API_KEY","DB_PASS"],"papel":null,"critico":false,'
              '"repo":null,"compose":null,"rotas":null,"reversao":null,"gate":null,'
              '"profiles":null,"nota":null,"instancias":null}]')
    proj_dir = _projecao_stacks(tmp_path, stacks)
    env = {"SEG_SECRETS_DIR": str(secrets_dir), "PF_PROJECOES_DIR": str(proj_dir)}

    res = _run_seg(["segredo", "exigidos", "web"], env_extra=env)
    assert res.returncode == 1
    assert "AUSENTE : web/DB_PASS" in res.stdout
    assert "chave-secreta-xyz" not in res.stdout
    assert "chave-secreta-xyz" not in res.stderr

def test_exigidos_stack_inexistente(tmp_path):
    proj_dir = _projecao_stacks(tmp_path, "[]")
    env = {"SEG_SECRETS_DIR": str(tmp_path / "secrets"), "PF_PROJECOES_DIR": str(proj_dir)}

    res = _run_seg(["segredo", "exigidos", "naoexiste"], env_extra=env)
    assert res.returncode == 1
    assert "não está na projeção" in res.stderr

def test_exigidos_sem_stack_confere_todas(tmp_path):
    secrets_dir = tmp_path / "secrets"
    _run_seg(["segredo", "gravar", "web/API_KEY"], stdin="v1",
              env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})
    stacks = ('[{"slug":"web","segredos":["API_KEY"],"papel":null,"critico":false,'
              '"repo":null,"compose":null,"rotas":null,"reversao":null,"gate":null,'
              '"profiles":null,"nota":null,"instancias":null},'
              '{"slug":"gateway","segredos":[],"papel":null,"critico":true,'
              '"repo":null,"compose":null,"rotas":null,"reversao":null,"gate":null,'
              '"profiles":null,"nota":null,"instancias":null}]')
    proj_dir = _projecao_stacks(tmp_path, stacks)
    env = {"SEG_SECRETS_DIR": str(secrets_dir), "PF_PROJECOES_DIR": str(proj_dir)}

    res = _run_seg(["segredo", "exigidos"], env_extra=env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "2 stack(s) conferida(s)" in res.stdout

def test_exigidos_dependencia_ausente_sem_docker(tmp_path):
    res = _run_seg(
        ["segredo", "exigidos"],
        env_extra={
            "SEG_SECRETS_DIR": str(tmp_path / "secrets"),
            "PF_PROJECOES_DIR": str(tmp_path / "projecoes-ausente"),
        },
    )
    assert res.returncode == 3
    assert "projeção de stacks indisponível" in res.stderr

@pytest.mark.skipif(os.geteuid() == 0, reason="root atravessa diretorio 0000")
def test_exigidos_pasta_isolada_sem_travessia_nao_acusa_ausente(tmp_path):
    secrets_dir = tmp_path / "secrets"
    _run_seg(["segredo", "gravar", "porta/TUNNEL_TOKEN"], stdin="tok-secreto",
              env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})
    pasta_porta = secrets_dir / "porta"
    pasta_porta.chmod(0o000)
    try:
        stacks = ('[{"slug":"porta","segredos":["TUNNEL_TOKEN"],"papel":null,"critico":true,'
                  '"repo":null,"compose":null,"rotas":null,"reversao":null,"gate":null,'
                  '"profiles":null,"nota":null,"instancias":null}]')
        proj_dir = _projecao_stacks(tmp_path, stacks)
        env = {"SEG_SECRETS_DIR": str(secrets_dir), "PF_PROJECOES_DIR": str(proj_dir)}

        res = _run_seg(["segredo", "exigidos", "porta"], env_extra=env)
        assert res.returncode == 0, res.stdout + res.stderr
        assert "ISOLADO : porta/TUNNEL_TOKEN" in res.stdout
        assert "AUSENTE" not in res.stdout
        assert "tok-secreto" not in res.stdout + res.stderr
    finally:
        pasta_porta.chmod(0o700)

def test_exigidos_ajuda():
    res = _run_seg(["segredo", "exigidos", "--ajuda"])
    assert res.returncode == 0
    assert "segredo exigidos" in res.stdout


# --- segredo apagar (card #3117): ensaio por default, --confirmar destroi -------
def _cofre_com(tmp_path, stack, nomes):
    d = tmp_path / "secrets" / stack
    d.mkdir(parents=True)
    for n in nomes:
        (d / n).write_text("valor-que-nao-pode-aparecer")
    return tmp_path / "secrets"


def test_apagar_sem_confirmar_e_ensaio(tmp_path):
    cofre = _cofre_com(tmp_path, "velha", ["A", "B"])
    res = _run_seg(["segredo", "apagar", "velha/"], env_extra={"SEG_SECRETS_DIR": str(cofre)})
    assert res.returncode == 0
    assert "apagaria: velha/A" in res.stdout and "nada apagado" in res.stdout
    assert (cofre / "velha" / "A").is_file()


def test_apagar_stack_inteira_confirmado(tmp_path):
    cofre = _cofre_com(tmp_path, "velha", ["A", "B"])
    res = _run_seg(["segredo", "apagar", "velha/", "--confirmar"], env_extra={"SEG_SECRETS_DIR": str(cofre)})
    assert res.returncode == 0, res.stderr
    assert not (cofre / "velha").exists()
    assert "valor-que-nao-pode-aparecer" not in res.stdout + res.stderr


def test_apagar_um_segredo_mantem_o_resto(tmp_path):
    cofre = _cofre_com(tmp_path, "velha", ["A", "B"])
    res = _run_seg(["segredo", "apagar", "velha/A", "--confirmar"], env_extra={"SEG_SECRETS_DIR": str(cofre)})
    assert res.returncode == 0
    assert not (cofre / "velha" / "A").exists()
    assert (cofre / "velha" / "B").is_file()


@pytest.mark.parametrize("alvo", ["../x", "velha/../A", "velha/a/b", "semstack"])
def test_apagar_recusa_alvo_fora_do_cofre(tmp_path, alvo):
    cofre = _cofre_com(tmp_path, "velha", ["A"])
    res = _run_seg(["segredo", "apagar", alvo, "--confirmar"], env_extra={"SEG_SECRETS_DIR": str(cofre)})
    assert res.returncode == 2
    assert (cofre / "velha" / "A").is_file()


def test_apagar_inexistente_sai_1(tmp_path):
    cofre = _cofre_com(tmp_path, "velha", ["A"])
    res = _run_seg(["segredo", "apagar", "outra/", "--confirmar"], env_extra={"SEG_SECRETS_DIR": str(cofre)})
    assert res.returncode == 1


# --- segredo gerar (DT #593): sorteia e grava em 0600 sem imprimir ----------------
def test_gerar_default_32_bytes_hex_sem_vazar(tmp_path):
    import re
    secrets_dir = tmp_path / "secrets"
    log_dir = tmp_path / "logs"
    res = _run_seg(
        ["segredo", "gerar", "olaria/OLARIA_CHAVE"],
        env_extra={"SEG_SECRETS_DIR": str(secrets_dir), "SEG_LOG_DIR": str(log_dir)},
    )
    assert res.returncode == 0, res.stderr
    assert "gerado: olaria/OLARIA_CHAVE (64 bytes)" in res.stdout

    target = secrets_dir / "olaria" / "OLARIA_CHAVE"
    assert target.is_file()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700

    valor = target.read_text(encoding="utf-8")
    assert re.fullmatch(r"[0-9a-f]{64}", valor), f"formato inesperado: {len(valor)} chars"
    assert valor not in res.stdout
    assert valor not in res.stderr
    for log_file in log_dir.glob("*.jsonl"):
        assert valor not in log_file.read_text(encoding="utf-8")


def test_gerar_com_bytes_e_hex(tmp_path):
    import re
    secrets_dir = tmp_path / "secrets"
    res = _run_seg(
        ["segredo", "gerar", "stack1/TOKEN", "--bytes", "16", "--hex"],
        env_extra={"SEG_SECRETS_DIR": str(secrets_dir)},
    )
    assert res.returncode == 0, res.stderr
    assert "gerado: stack1/TOKEN (32 bytes)" in res.stdout

    target = secrets_dir / "stack1" / "TOKEN"
    valor = target.read_text(encoding="utf-8")
    assert re.fullmatch(r"[0-9a-f]{32}", valor)
    assert valor not in res.stdout
    assert valor not in res.stderr


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["semstack"],
        ["../x"],
        ["a/../b"],
        ["a/b/c"],
        ["olaria/CHAVE", "--bytes", "0"],
        ["olaria/CHAVE", "--bytes", "-5"],
        ["olaria/CHAVE", "--bytes", "abc"],
        ["olaria/CHAVE", "--bytes"],
        ["olaria/CHAVE", "--formato"],
        ["olaria/CHAVE", "--formato", "invalido"],
        ["olaria/CHAVE", "--entregar"],
        ["olaria/CHAVE", "--formato", "hex", "--entregar", "/dev/shm/x"],
        ["olaria/CHAVE", "--formato", "token-ntfy", "--entregar", "/dev/shm/x"],
        ["olaria/CHAVE", "--desconhecida"],
    ],
)
def test_gerar_entradas_invalidas(tmp_path, args):
    secrets_dir = tmp_path / "secrets"
    res = _run_seg(["segredo", "gerar", *args], env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})
    assert res.returncode == 2


def test_gerar_formato_token_ntfy(tmp_path):
    import re
    secrets_dir = tmp_path / "secrets"
    log_dir = tmp_path / "logs"
    res = _run_seg(
        ["segredo", "gerar", "ntfy/NTFY_FILA_TOKEN", "--formato", "token-ntfy"],
        env_extra={"SEG_SECRETS_DIR": str(secrets_dir), "SEG_LOG_DIR": str(log_dir)},
    )
    assert res.returncode == 0, res.stderr
    assert "gerado: ntfy/NTFY_FILA_TOKEN (32 bytes)" in res.stdout
    assert "600" in res.stdout

    target = secrets_dir / "ntfy" / "NTFY_FILA_TOKEN"
    assert target.is_file()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    valor = target.read_text(encoding="utf-8")
    assert len(valor) == 32
    assert re.fullmatch(r"tk_[a-z0-9]{29}", valor), f"token invalido: {valor!r}"
    assert valor not in res.stdout
    assert valor not in res.stderr
    for log_file in log_dir.glob("*.jsonl"):
        assert valor not in log_file.read_text(encoding="utf-8")


def _fake_docker_bcrypt(tmp_path, *, hash_out, rc=0):
    d_dir = tmp_path / "bin_bcrypt"
    d_dir.mkdir(parents=True, exist_ok=True)
    log_args = tmp_path / "docker_bcrypt_args.txt"
    log_stdin = tmp_path / "docker_bcrypt_stdin.txt"
    docker_bin = d_dir / "docker"
    docker_bin.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$@" > "{log_args}"
cat > "{log_stdin}"
printf 'password: \\r                         \\rconfirm: \\r                         \\r' >&2
if [ "{rc}" -ne 0 ]; then
  exit {rc}
fi
printf '%s\\n' '{hash_out}'
""",
        encoding="utf-8",
    )
    docker_bin.chmod(0o755)
    return d_dir, log_args, log_stdin


def test_gerar_formato_bcrypt_sem_entregar_e_com_entregar_em_tmpfs(tmp_path):
    import tempfile
    hash_valido = "$2a$10$YLiO8U21sX1uhZamTLJXHuxgVC0Z/GKISibrKCLohPgtG7yIxSk4C"
    d_dir, log_args, log_stdin = _fake_docker_bcrypt(tmp_path, hash_out=hash_valido)
    secrets_dir = tmp_path / "secrets"
    log_dir = tmp_path / "logs"
    env = {
        "SEG_SECRETS_DIR": str(secrets_dir),
        "SEG_LOG_DIR": str(log_dir),
        "PATH": f"{d_dir}:{os.environ['PATH']}",
    }

    res = _run_seg(["segredo", "gerar", "ntfy/NTFY_FILA_HASH", "--formato", "bcrypt"], env_extra=env)
    assert res.returncode == 0, res.stderr
    assert "gerado: ntfy/NTFY_FILA_HASH (60 bytes)" in res.stdout
    assert "600" in res.stdout

    target = secrets_dir / "ntfy" / "NTFY_FILA_HASH"
    assert target.read_text(encoding="utf-8") == hash_valido
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert hash_valido not in res.stdout
    assert hash_valido not in res.stderr

    args_chamados = log_args.read_text(encoding="utf-8").splitlines()
    assert "--network" in args_chamados and "none" in args_chamados
    assert "--rm" in args_chamados and "-i" in args_chamados
    assert args_chamados[-2:] == ["user", "hash"]
    linhas_stdin = log_stdin.read_text(encoding="utf-8").splitlines()
    assert len(linhas_stdin) == 2 and linhas_stdin[0] == linhas_stdin[1]
    senha_sorteada = linhas_stdin[0]
    assert len(senha_sorteada) == 43
    assert senha_sorteada not in res.stdout and senha_sorteada not in res.stderr
    for log_file in log_dir.glob("*.jsonl"):
        txt = log_file.read_text(encoding="utf-8")
        assert hash_valido not in txt
        assert senha_sorteada not in txt

    # Com --entregar em tmpfs (/dev/shm)
    fs_shm = subprocess.check_output(["stat", "-f", "-c", "%T", "/dev/shm"], text=True).strip()
    if fs_shm == "tmpfs":
        with tempfile.TemporaryDirectory(dir="/dev/shm", prefix="pf-test-bcrypt-") as shm_dir:
            dest = Path(shm_dir) / "sub" / "senha-dono"
            res2 = _run_seg(
                ["segredo", "gerar", "ntfy/NTFY_DONO_HASH", "--formato", "bcrypt", "--entregar", str(dest)],
                env_extra=env,
            )
            assert res2.returncode == 0, res2.stderr
            assert dest.is_file()
            assert stat.S_IMODE(dest.stat().st_mode) == 0o600
            senha_entregue = dest.read_text(encoding="utf-8")
            linhas2 = log_stdin.read_text(encoding="utf-8").splitlines()
            assert senha_entregue == linhas2[0]
            assert senha_entregue not in res2.stdout and senha_entregue not in res2.stderr
            assert hash_valido not in res2.stdout and hash_valido not in res2.stderr


@pytest.mark.parametrize(
    "hash_ruim",
    [
        "nao-e-bcrypt",
        "$1$10$YLiO8U21sX1uhZamTLJXHuxgVC0Z/GKISibrKCLohPgtG7yIxSk4C",
        "$2a$09$YLiO8U21sX1uhZamTLJXHuxgVC0Z/GKISibrKCLohPgtG7yIxSk4C",
        "$2b$04$YLiO8U21sX1uhZamTLJXHuxgVC0Z/GKISibrKCLohPgtG7yIxSk4C",
    ],
)
def test_gerar_bcrypt_recusa_hash_invalido_ou_custo_baixo_preservando_anterior(tmp_path, hash_ruim):
    d_dir, _, _ = _fake_docker_bcrypt(tmp_path, hash_out=hash_ruim)
    secrets_dir = tmp_path / "secrets"
    _run_seg(["segredo", "gravar", "ntfy/NTFY_FILA_HASH"], stdin="anterior-intacto",
             env_extra={"SEG_SECRETS_DIR": str(secrets_dir)})
    env = {
        "SEG_SECRETS_DIR": str(secrets_dir),
        "PATH": f"{d_dir}:{os.environ['PATH']}",
    }
    res = _run_seg(["segredo", "gerar", "ntfy/NTFY_FILA_HASH", "--formato", "bcrypt"], env_extra=env)
    assert res.returncode == 3
    assert (secrets_dir / "ntfy" / "NTFY_FILA_HASH").read_text(encoding="utf-8") == "anterior-intacto"
    assert hash_ruim not in res.stdout and hash_ruim not in res.stderr


def test_gerar_bcrypt_recusa_entregar_fora_de_tmpfs(tmp_path):
    # Escolhe um diretorio garantidamente fora de tmpfs (/var/tmp ou raiz do repo)
    alvo_nao_tmpfs = None
    for cand in (tmp_path, Path("/var/tmp"), REPO_RAIZ):
        if cand.exists():
            fs = subprocess.check_output(["stat", "-f", "-c", "%T", str(cand)], text=True).strip()
            if fs != "tmpfs":
                alvo_nao_tmpfs = cand / "nao-deve-nascer-senha-bcrypt"
                break
    if alvo_nao_tmpfs is None:
        pytest.skip("nenhum filesystem fora de tmpfs disponivel")

    secrets_dir = tmp_path / "secrets"
    res = _run_seg(
        ["segredo", "gerar", "ntfy/NTFY_DONO_HASH", "--formato", "bcrypt", "--entregar", str(alvo_nao_tmpfs)],
        env_extra={"SEG_SECRETS_DIR": str(secrets_dir)},
    )
    assert res.returncode == 2
    assert "tmpfs" in res.stderr
    assert not alvo_nao_tmpfs.exists()
    assert not (secrets_dir / "ntfy" / "NTFY_DONO_HASH").exists()
