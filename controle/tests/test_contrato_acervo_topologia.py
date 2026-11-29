# componente: componente:verbo-acervo
# Contrato de `acervo listar topologia --rotas|--acessos` (card #3145 frente D) — a
# porta de `deploy <stack> rotas|acessos` (bin/deploy, apagado nesta fita). Testa a
# resolucao de caminho e a leitura do compose/ingress a partir da projeção de stacks
# (`projecoes/current/stacks.json`, política 0012) gravada num diretório temporário e
# apontada por PF_PROJECOES_DIR, e de um `docker` de fixture só para o `compose config`
# (delator sem stub, arq:0110/conftest); nunca toca psql/docker reais.
import json
import os
import subprocess

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BIN_ACERVO = os.path.join(REPO, "bin", "acervo")


def _acervo(*args, env=None):
    return subprocess.run([BIN_ACERVO, *args], capture_output=True, text=True,
                          env={**os.environ, **(env or {})})


def _projecao_stacks(tmp_path, stacks_json):
    """Grava `projecoes/current/stacks.json` (com procedência) e devolve o diretório raiz
    das projeções, o que PF_PROJECOES_DIR aponta. `stacks_json` é o array JSON (texto)."""
    raiz = tmp_path / "projecoes"
    atual = raiz / "current"
    atual.mkdir(parents=True)
    dados = {"procedencia": {"versao_formato": 1, "ficha": ["classe:stack"],
                             "fornada": "fornada-teste", "revisao": "abc1234",
                             "digest": "0" * 64},
             "stacks": json.loads(stacks_json)}
    (atual / "stacks.json").write_text(json.dumps(dados), encoding="utf-8")
    return raiz


def _docker_compose(tmp_path, compose_yaml):
    """`docker` de fixture: responde `compose ... config` com o YAML dado (o
    `docker compose config` que `--acessos` roda para resolver o compose do gate) e
    recusa o resto."""
    d = tmp_path / "bin-docker"
    d.mkdir()
    p = d / "docker"
    p.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "compose" ]; then\n'
        f"  cat <<'YAML'\n{compose_yaml}\nYAML\n"
        "  exit 0\n"
        "fi\n"
        'echo "docker-stub: comando desconhecido: $*" >&2\n'
        "exit 1\n"
    )
    p.chmod(0o755)
    return d


# --- rotas -----------------------------------------------------------------------

def test_topologia_rotas_stack_fixture(tmp_path):
    inst = tmp_path / "instancia"
    ingress = inst / "deploy" / "web" / "ingress.yaml"
    ingress.parent.mkdir(parents=True)
    ingress.write_text(
        "ingress:\n"
        "  - hostname: web.example.com\n"
        "    path: /\n"
        "    service: web\n"
        "  - service: catchall\n"
    )
    stacks = ('[{"slug":"web","papel":"front","critico":false,"repo":"platafirma-web",'
              '"compose":"docker-compose.yml","rotas":"%s","segredos":[],'
              '"reversao":null,"gate":null,"profiles":[],"nota":null,"instancias":null}]'
              % ingress)
    proj = _projecao_stacks(tmp_path, stacks)
    env = {"PLATAFIRMA_INSTANCIA": str(inst), "PF_PROJECOES_DIR": str(proj)}

    r = _acervo("listar", "casa", "topologia", "web", "--rotas", env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "web.example.com" in r.stdout
    assert "web" in r.stdout
    assert "catchall" in r.stdout
    assert "(catch-all)" in r.stdout


def test_topologia_rotas_stack_sem_ingress_declarado(tmp_path):
    stacks = ('[{"slug":"sozinha","papel":null,"critico":false,"repo":"platafirma-sozinha",'
              '"compose":"docker-compose.yml","rotas":null,"segredos":null,'
              '"reversao":null,"gate":null,"profiles":null,"nota":null,"instancias":null}]')
    proj = _projecao_stacks(tmp_path, stacks)
    env = {"PLATAFIRMA_INSTANCIA": str(tmp_path / "instancia"), "PF_PROJECOES_DIR": str(proj)}

    r = _acervo("listar", "casa", "topologia", "sozinha", "--rotas", env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "nao declara ingress" in r.stdout


def test_topologia_rotas_stack_inexistente(tmp_path):
    proj = _projecao_stacks(tmp_path, "[]")
    env = {"PLATAFIRMA_INSTANCIA": str(tmp_path / "instancia"), "PF_PROJECOES_DIR": str(proj)}

    r = _acervo("listar", "casa", "topologia", "naoexiste", "--rotas", env=env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "nao esta na projeção de stacks" in r.stderr


def test_topologia_sem_projecao_sai_3(tmp_path):
    """Projeção ausente: a leitura recusa com exit 3 (dependência), sem cair em outra fonte."""
    env = {"PLATAFIRMA_INSTANCIA": str(tmp_path / "instancia"),
           "PF_PROJECOES_DIR": str(tmp_path / "projecoes-ausente")}

    r = _acervo("listar", "casa", "topologia", "web", "--rotas", env=env)
    assert r.returncode == 3, r.stdout + r.stderr
    assert "projeção de stacks indisponível" in r.stderr


def test_topologia_rotas_forma_do_aceite_sem_particao(tmp_path):
    """`acervo listar topologia <stack> --rotas` (sem `casa`, a forma do card #3145) tem
    de responder igual a forma conforme, nao so avisar e morrer no ramo deprecado."""
    inst = tmp_path / "instancia"
    ingress = inst / "deploy" / "web" / "ingress.yaml"
    ingress.parent.mkdir(parents=True)
    ingress.write_text("ingress:\n  - hostname: web.example.com\n    service: web\n")
    stacks = ('[{"slug":"web","papel":null,"critico":false,"repo":"platafirma-web",'
              '"compose":"docker-compose.yml","rotas":"%s","segredos":[],'
              '"reversao":null,"gate":null,"profiles":[],"nota":null,"instancias":null}]'
              % ingress)
    proj = _projecao_stacks(tmp_path, stacks)
    env = {"PLATAFIRMA_INSTANCIA": str(inst), "PF_PROJECOES_DIR": str(proj)}

    r_conforme = _acervo("listar", "casa", "topologia", "web", "--rotas", env=env)
    r_aceite = _acervo("listar", "topologia", "web", "--rotas", env=env)
    assert r_conforme.returncode == 0 == r_aceite.returncode
    assert r_conforme.stdout == r_aceite.stdout


# --- acessos ----------------------------------------------------------------------

def test_topologia_acessos_com_gate_declarado(tmp_path):
    inst = tmp_path / "instancia"
    gate = inst / "deploy" / "gateway" / "gate.yaml"
    gate.parent.mkdir(parents=True)
    gate.write_text("services: {}\n")  # conteudo real nao importa: docker e fixture
    allow = inst / "deploy" / "gateway" / "allow.txt"
    allow.write_text("alice@example.com\nbob@example.com\n")

    stacks = ('[{"slug":"gateway","papel":"gw","critico":true,"repo":"platafirma-gw",'
              '"compose":"docker-compose.yml","rotas":null,"segredos":[],'
              '"reversao":null,"gate":"%s","profiles":[],"nota":null,"instancias":null}]'
              % gate)
    compose_yaml = (
        "name: gw-project\n"
        "services:\n"
        "  oauth2-proxy-gateway:\n"
        "    command:\n"
        '      - "--authenticated-emails-file=/etc/allow.txt"\n'
        "    volumes:\n"
        "      - source: %s\n"
        "        target: /etc/allow.txt\n" % allow
    )
    proj = _projecao_stacks(tmp_path, stacks)
    docker_dir = _docker_compose(tmp_path, compose_yaml)
    env = {"PLATAFIRMA_INSTANCIA": str(inst), "PF_PROJECOES_DIR": str(proj),
           "PATH": f"{docker_dir}{os.pathsep}{os.environ['PATH']}"}

    r = _acervo("listar", "casa", "topologia", "gateway", "--acessos", env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "gate    :" in r.stdout
    assert "oauth2-proxy-gateway" in r.stdout
    assert "alice@example.com" in r.stdout
    assert "bob@example.com" in r.stdout


def test_topologia_acessos_stack_inexistente(tmp_path):
    proj = _projecao_stacks(tmp_path, "[]")
    env = {"PLATAFIRMA_INSTANCIA": str(tmp_path / "instancia"), "PF_PROJECOES_DIR": str(proj)}

    r = _acervo("listar", "casa", "topologia", "naoexiste", "--acessos", env=env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "nao esta na projeção de stacks" in r.stderr


# --- usage/--ajuda ------------------------------------------------------------------

def test_topologia_rotas_sem_stack_e_uso():
    r = _acervo("listar", "casa", "topologia", "--rotas")
    assert r.returncode == 2
    assert "exige <stack>" in r.stderr
    assert "uso" in r.stderr.lower()


def test_topologia_rotas_e_acessos_juntos_e_uso():
    r = _acervo("listar", "casa", "topologia", "web", "--rotas", "--acessos")
    assert r.returncode == 2
    assert "escolha --rotas OU --acessos" in r.stderr


def test_topologia_ajuda_universal():
    r = _acervo("listar", "casa", "topologia", "web", "--rotas", "--ajuda")
    assert r.returncode == 0
    assert "uso: acervo listar" in r.stdout.lower()


# --- --completo: compose serializado como array JSON na coluna text (#4493) --------

def test_topologia_completo_json_desdobra_compose_serializado(tmp_path):
    stacks = json.dumps([
        {
            "slug": "busca",
            "papel": "busca",
            "critico": False,
            "repo": "platafirma-motor",
            "compose": json.dumps([
                "/opt/platafirma/current/motor/rag/docker-compose.yml",
                "/opt/platafirma/current/motor/rag/docker-compose.gpu.yml",
            ]),
            "rotas": None,
            "segredos": [],
            "reversao": None,
            "gate": None,
            "profiles": None,
            "nota": None,
            "instancias": None,
        },
        {
            "slug": "core",
            "papel": "core",
            "critico": True,
            "repo": "platafirma-core",
            "compose": "/opt/platafirma/current/core/docker-compose.yml",
            "rotas": None,
            "segredos": [],
            "reversao": None,
            "gate": None,
            "profiles": None,
            "nota": None,
            "instancias": None,
        },
        {
            "slug": "porta",
            "papel": "porta",
            "critico": True,
            "repo": "platafirma-core",
            "compose": None,
            "rotas": None,
            "segredos": [],
            "reversao": None,
            "gate": None,
            "profiles": None,
            "nota": None,
            "instancias": None,
        },
    ])
    proj = _projecao_stacks(tmp_path, stacks)
    env = {"PLATAFIRMA_INSTANCIA": str(tmp_path / "instancia"), "PF_PROJECOES_DIR": str(proj)}

    r = _acervo("listar", "casa", "topologia", "--completo", "--json", env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    por_slug = {s["slug"]: s for s in json.loads(r.stdout)}
    assert por_slug["busca"]["compose"] == [
        "/opt/platafirma/current/motor/rag/docker-compose.yml",
        "/opt/platafirma/current/motor/rag/docker-compose.gpu.yml",
    ]
    assert por_slug["core"]["compose"] == "/opt/platafirma/current/core/docker-compose.yml"
    assert por_slug["porta"]["compose"] is None


def test_topologia_completo_texto_desdobra_compose_serializado(tmp_path):
    stacks = json.dumps([
        {
            "slug": "busca",
            "papel": "busca",
            "critico": False,
            "repo": "platafirma-motor",
            "compose": json.dumps([
                "/opt/platafirma/current/motor/rag/docker-compose.yml",
                "/opt/platafirma/current/motor/rag/docker-compose.gpu.yml",
            ]),
            "rotas": None,
            "segredos": [],
            "reversao": None,
            "gate": None,
            "profiles": None,
            "nota": None,
            "instancias": None,
        },
    ])
    proj = _projecao_stacks(tmp_path, stacks)
    env = {"PLATAFIRMA_INSTANCIA": str(tmp_path / "instancia"), "PF_PROJECOES_DIR": str(proj)}

    r = _acervo("listar", "casa", "topologia", "busca", "--completo", env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (
        "compose : /opt/platafirma/current/motor/rag/docker-compose.yml, "
        "/opt/platafirma/current/motor/rag/docker-compose.gpu.yml"
    ) in r.stdout
