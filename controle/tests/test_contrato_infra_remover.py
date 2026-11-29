# componente: componente:verbo-infra
"""`infra remover` e `infra limpeza jobs`: o resíduo fora do declarado ganha verbo (balde #2856 linha 17).

Antes, nenhum verbo derrubava contêiner avulso nem tirava unit, e o resíduo virava ato do dono no
host: o nginx kind_gould, subido à mão em 15/10/2026, e 15 jobs avulsos falhados acumulados em
`infra estado` entre 12 e 19/10. `infra remover` tira contêiner avulso (guardando a inspeção antes),
unit transitória parada (reset-failed) e unit da conta não declarada (arquivo para a quarentena);
recusa o declarado. `infra limpeza jobs` virou a limpeza de fóssil só de job (#3920; suite em
test_infra_limpeza_fossil.py). Estes casos rodam o bin/infra de verdade com docker e systemctl de mentira no PATH: nada toca
a produção.
"""
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

INFRA = Path(__file__).resolve().parents[2] / "bin" / "infra"
OPS = Path(__file__).resolve().parents[2] / "bin" / "ops"
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(BASH is None or shutil.which("python3") is None,
                                reason="sem bash ou python3 no PATH")

# docker de mentira: os contêineres vivos moram num arquivo; inspect lê a inspeção do arquivo
# do contêiner; rm tira da lista e deixa rastro.
DOCKER = r"""#!/usr/bin/env bash
vivos="$STUB_DIR/conteineres"
case "$1" in
  ps) cat "$vivos" 2>/dev/null ;;
  inspect)
    c="${@: -1}"
    grep -qx "$c" "$vivos" 2>/dev/null || exit 1
    cat "$STUB_DIR/inspect-$c.json" ;;
  rm)
    c="${@: -1}"
    echo "rm $c" >> "$STUB_DIR/rastro"
    grep -vx "$c" "$vivos" > "$vivos.novo" || true; mv "$vivos.novo" "$vivos" ;;
  network)
    sub="$2"; redes="$STUB_DIR/redes"
    case "$sub" in
      ls) cat "$redes" 2>/dev/null ;;
      inspect)
        r="${@: -1}"
        grep -qx "$r" "$redes" 2>/dev/null || exit 1
        cat "$STUB_DIR/inspect-rede-$r.json" ;;
      rm)
        r="${@: -1}"
        echo "network rm $r" >> "$STUB_DIR/rastro"
        grep -vx "$r" "$redes" > "$redes.novo" || true; mv "$redes.novo" "$redes" ;;
      *) echo "docker-stub network: nao coberto: $*" >&2; exit 1 ;;
    esac ;;
  *) echo "docker-stub: nao coberto: $*" >&2; exit 1 ;;
esac
"""

# systemctl de mentira: o estado de cada unit vem de variáveis; todo ato vai para o rastro.
SYSTEMCTL = r"""#!/usr/bin/env bash
[ "$1" = "--user" ] && shift
u="${@: -1}"
case "$1" in
  cat) case " ${STUB_UNITS:-} " in *" $u "*) exit 0 ;; *) exit 1 ;; esac ;;
  show-environment) exit 0 ;;
  show)
    case "$*" in
      *Transient*) echo "${STUB_TRANSIENT:-no}" ;;
      *ActiveState*) echo "${STUB_ATIVO:-inactive}" ;;
      *FragmentPath*) echo "${STUB_FRAG:-}" ;;
    esac ;;
  list-units) cat "$STUB_DIR/falhadas" 2>/dev/null ;;
  reset-failed|stop|disable|daemon-reload) echo "$1 ${u}" >> "$STUB_DIR/rastro" ;;
  *) echo "systemctl-stub: nao coberto: $*" >&2; exit 1 ;;
esac
"""


def inspecao(nome, projeto=None):
    labels = {"com.docker.compose.project": projeto} if projeto else {}
    return [{
        "Name": "/" + nome, "Created": "2026-10-15T13:22:13Z",
        "State": {"Status": "running"},
        "Config": {"Image": "nginx:alpine", "Labels": labels,
                   "Entrypoint": ["/docker-entrypoint.sh"], "Cmd": ["nginx", "-g", "daemon off;"]},
        "Mounts": [{"Source": "/home/claudinho/AI/medida/nginx.conf",
                    "Destination": "/etc/nginx/conf.d/default.conf", "RW": False}],
        "NetworkSettings": {"Ports": {"80/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8099"}]}},
    }]


class Cena:
    def __init__(self, tmp_path):
        self.dir = tmp_path / "stub"
        self.bin = tmp_path / "bin"
        self.inst = tmp_path / "instancia"
        self.units = tmp_path / "home" / ".config" / "systemd" / "user"
        self.decl = tmp_path / "release" / "core" / "deploy"
        for p in (self.dir, self.bin, self.inst, self.units, self.decl):
            p.mkdir(parents=True)
        for nome, corpo in (("docker", DOCKER), ("systemctl", SYSTEMCTL)):
            f = self.bin / nome
            f.write_text(corpo)
            f.chmod(f.stat().st_mode | stat.S_IEXEC)
        (self.dir / "rastro").write_text("")
        (self.dir / "conteineres").write_text("")
        (self.dir / "redes").write_text("")
        (self.decl / "units-da-instancia.json").write_text('{"units": ["ops-healthcheck", "sinal"]}\n')

    def conteiner(self, nome, projeto=None):
        with (self.dir / "conteineres").open("a") as f:
            f.write(nome + "\n")
        (self.dir / f"inspect-{nome}.json").write_text(json.dumps(inspecao(nome, projeto)))

    def rede(self, nome, projeto=None, endpoints=()):
        with (self.dir / "redes").open("a") as f:
            f.write(nome + "\n")
        labels = {"com.docker.compose.project": projeto} if projeto else {}
        conts = {f"cid-{i}": {"Name": ep} for i, ep in enumerate(endpoints)}
        doc = [{"Name": nome, "Driver": "bridge", "Scope": "local",
                "Created": "2026-10-15T13:22:13Z", "Labels": labels, "Containers": conts}]
        (self.dir / f"inspect-rede-{nome}.json").write_text(json.dumps(doc))

    def vivos(self):
        return (self.dir / "conteineres").read_text().split()

    def redes_vivas(self):
        return (self.dir / "redes").read_text().split()

    def rastro(self):
        return (self.dir / "rastro").read_text().splitlines()

    def roda(self, *args, sujeito="ti@teste", **env):
        e = {**os.environ, "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
             "STUB_DIR": str(self.dir), "PLATAFIRMA_INSTANCIA": str(self.inst),
             "INFRA_UNITS_DIR": str(self.units), "INFRA_DECLARADOS": str(self.decl),
             "INFRA_REMOVIDOS": str(self.inst / "removidos"),
             "INFRA_QUARENTENA": str(self.inst / "quarentena")}
        e.pop("PF_SUJEITO", None)
        if sujeito:
            e["PF_SUJEITO"] = sujeito
        e.update(env)
        if args and args[0] == "remover":
            cmd = [BASH, str(OPS), "limpar", "instancia", *args[1:]]
        elif args and args[0] == "limpeza":
            cmd = [BASH, str(OPS), "limpar", *args[1:]]
        else:
            cmd = [BASH, str(INFRA), *args]
        return subprocess.run(cmd, capture_output=True, text=True,
                              env=e, timeout=30, check=False)


@pytest.fixture
def cena(tmp_path):
    return Cena(tmp_path)


# --- contêiner avulso ------------------------------------------------------------------------

def test_ver_mostra_a_inspecao_e_nao_remove(cena):
    cena.conteiner("kind_gould")
    r = cena.roda("remover", "kind_gould", "--ver", sujeito=None)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "imagem:    nginx:alpine" in r.stdout
    assert "/home/claudinho/AI/medida/nginx.conf -> /etc/nginx/conf.d/default.conf (ro)" in r.stdout
    assert "80/tcp -> 127.0.0.1:8099" in r.stdout
    assert "nenhuma (avulso)" in r.stdout and "removível: sim" in r.stdout
    assert cena.vivos() == ["kind_gould"] and cena.rastro() == []


def test_remove_o_avulso_guardando_a_inspecao_antes(cena):
    cena.conteiner("kind_gould")
    r = cena.roda("remover", "kind_gould")
    assert r.returncode == 0, r.stdout + r.stderr
    assert cena.vivos() == [] and cena.rastro() == ["rm kind_gould"]
    guardadas = list((cena.inst / "removidos").glob("kind_gould-*.json"))
    assert len(guardadas) == 1
    assert json.loads(guardadas[0].read_text())[0]["Config"]["Image"] == "nginx:alpine"
    assert "removido: kind_gould" in r.stdout and "nginx:alpine segue no disco" in r.stdout


def test_conteiner_de_stack_recusa_com_4_e_aponta_o_down(cena):
    cena.conteiner("motor-pg", projeto="motor")
    for args in (("remover", "motor-pg"), ("remover", "motor-pg", "--ver")):
        r = cena.roda(*args)
        assert r.returncode == 4, r.stdout + r.stderr
        assert "stack compose 'motor'" in r.stderr and "infra down" in r.stderr
    assert cena.vivos() == ["motor-pg"] and cena.rastro() == []


def test_sem_identidade_nao_remove(cena):
    cena.conteiner("kind_gould")
    r = cena.roda("remover", "kind_gould", sujeito=None)
    assert r.returncode == 3, r.stdout + r.stderr
    assert "PF_SUJEITO" in r.stderr
    assert cena.vivos() == ["kind_gould"] and cena.rastro() == []


# --- rede docker avulsa ----------------------------------------------------------------------

def test_rede_vazia_ver_mostra_inspecao_e_nao_remove(cena):
    cena.rede("pf-conversor")
    r = cena.roda("remover", "pf-conversor", "--ver", sujeito=None)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "rede:      pf-conversor" in r.stdout
    assert "endpoints: nenhum (vazia)" in r.stdout
    assert "nenhuma (avulsa)" in r.stdout and "removível: sim" in r.stdout
    assert cena.redes_vivas() == ["pf-conversor"] and cena.rastro() == []


def test_remove_rede_vazia_guardando_inspecao_antes(cena):
    cena.rede("pf-conversor")
    r = cena.roda("remover", "pf-conversor")
    assert r.returncode == 0, r.stdout + r.stderr
    assert cena.redes_vivas() == [] and cena.rastro() == ["network rm pf-conversor"]
    guardadas = list((cena.inst / "removidos").glob("rede-pf-conversor-*.json"))
    assert len(guardadas) == 1
    assert json.loads(guardadas[0].read_text())[0]["Name"] == "pf-conversor"
    assert "removida: rede pf-conversor" in r.stdout


def test_rede_com_endpoints_recusa_com_4(cena):
    cena.rede("pf-conversor", endpoints=["conversor-api"])
    for args in (("remover", "pf-conversor"), ("remover", "pf-conversor", "--ver")):
        r = cena.roda(*args)
        assert r.returncode == 4, r.stdout + r.stderr
        assert "endpoints conectados" in r.stderr and "conversor-api" in r.stderr
    assert cena.redes_vivas() == ["pf-conversor"] and cena.rastro() == []


def test_rede_de_stack_recusa_com_4_e_aponta_o_down(cena):
    cena.rede("core_default", projeto="core")
    for args in (("remover", "core_default"), ("remover", "core_default", "--ver")):
        r = cena.roda(*args)
        assert r.returncode == 4, r.stdout + r.stderr
        assert "stack compose 'core'" in r.stderr and "infra down" in r.stderr
    assert cena.redes_vivas() == ["core_default"] and cena.rastro() == []


def test_rede_padrao_recusa_com_4(cena):
    cena.rede("bridge")
    r = cena.roda("remover", "bridge")
    assert r.returncode == 4, r.stdout + r.stderr
    assert "rede padrão do Docker" in r.stderr
    assert cena.redes_vivas() == ["bridge"] and cena.rastro() == []


def test_rede_sem_identidade_nao_remove(cena):
    cena.rede("pf-conversor")
    r = cena.roda("remover", "pf-conversor", sujeito=None)
    assert r.returncode == 3, r.stdout + r.stderr
    assert "PF_SUJEITO" in r.stderr
    assert cena.redes_vivas() == ["pf-conversor"] and cena.rastro() == []


# --- unit transitória ------------------------------------------------------------------------

JOB = "platafirma-job-gate-6b61e97-20261019T111355.service"


def test_transitoria_falhada_sai_da_lista(cena):
    r = cena.roda("remover", JOB, STUB_UNITS=JOB, STUB_TRANSIENT="yes", STUB_ATIVO="failed")
    assert r.returncode == 0, r.stdout + r.stderr
    assert cena.rastro() == [f"reset-failed {JOB}"]
    assert "infra logs" in r.stdout


def test_transitoria_rodando_recusa(cena):
    r = cena.roda("remover", JOB, STUB_UNITS=JOB, STUB_TRANSIENT="yes", STUB_ATIVO="active")
    assert r.returncode == 4, r.stdout + r.stderr
    assert "sessao longjob stop" in r.stderr and cena.rastro() == []


# --- unit da conta ---------------------------------------------------------------------------

def test_unit_da_conta_nao_declarada_vai_para_a_quarentena(cena):
    arq = cena.units / "jaiminho-server.service"
    arq.write_text("[Service]\nExecStart=/bin/true\n")
    (cena.units / "jaiminho-server.service.d").mkdir()
    r = cena.roda("remover", "jaiminho-server", STUB_UNITS="jaiminho-server.service",
                  STUB_FRAG=str(arq), STUB_ATIVO="active")
    assert r.returncode == 0, r.stdout + r.stderr
    assert not arq.exists()
    levas = list((cena.inst / "quarentena").glob("*-infra-remover"))
    assert len(levas) == 1
    assert (levas[0] / "jaiminho-server.service").exists()
    assert (levas[0] / "jaiminho-server.service.d").is_dir()
    assert cena.rastro()[:2] == ["stop jaiminho-server.service", "disable jaiminho-server.service"]
    assert any(linha.startswith("daemon-reload") for linha in cena.rastro())


def test_unit_declarada_recusa_e_nomeia_onde(cena):
    arq = cena.units / "sinal.service"
    arq.write_text("[Service]\n")
    r = cena.roda("remover", "sinal", STUB_UNITS="sinal.service", STUB_FRAG=str(arq))
    assert r.returncode == 4, r.stdout + r.stderr
    assert "units-da-instancia.json" in r.stderr
    assert arq.exists() and cena.rastro() == []


def test_unit_fora_da_conta_recusa(cena):
    r = cena.roda("remover", "xdg-desktop-portal", STUB_UNITS="xdg-desktop-portal.service",
                  STUB_FRAG="/usr/lib/systemd/user/xdg-desktop-portal.service")
    assert r.returncode == 4, r.stdout + r.stderr
    assert "não da conta" in r.stderr and cena.rastro() == []


def test_a_porta_nao_sai(cena):
    arq = cena.units / "porta.service"
    arq.write_text("[Service]\n")
    r = cena.roda("remover", "porta", STUB_UNITS="porta.service", STUB_FRAG=str(arq))
    assert r.returncode == 4, r.stdout + r.stderr
    assert arq.exists() and cena.rastro() == []


def test_alvo_inexistente_sai_1(cena):
    r = cena.roda("remover", "nao-existe")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "nada removido" in r.stderr


def test_sem_alvo_e_dois_alvos_saem_2(cena):
    assert cena.roda("remover").returncode == 2
    assert cena.roda("remover", "a", "b").returncode == 2
    assert cena.rastro() == []


# --- limpeza jobs ----------------------------------------------------------------------------
# O job falhado sai pela limpeza de fóssil (#3920, absorveu o bin/_infra/limpeza-jobs): o evento de fim antes do
# reset-failed, a janela de idade, a recusa e a marca têm a suite própria em test_infra_limpeza_fossil.py. Fica aqui o
# que o `infra` promete a quem o chama pelo nome antigo (o cron do core): o uso errado continua saindo 2.

def test_limpeza_jobs_dias_invalido_sai_2(cena):
    r = cena.roda("limpeza", "jobs", "--dias", "sete")
    assert r.returncode == 2 and cena.rastro() == []


# --- cabeçalho e usage -----------------------------------------------------------------------

def test_o_ato_esta_no_cabecalho_com_o_par_de_restart_e_na_usage():
    cab = INFRA.read_text(encoding="utf-8").splitlines()[:30]
    atos = next(linha for linha in cab if linha.startswith("# atos:"))
    assert "remover (escrita, operacao)" in atos and "restart (escrita, operacao)" in atos
    assert any(linha.startswith("# escreve:") and "remover=" in linha for linha in cab)
    r = subprocess.run([BASH, str(INFRA), "remover", "--ajuda"], capture_output=True, text=True, timeout=30,
                       check=False)
    assert r.returncode == 0 and "infra remover <alvo> [--ver]" in r.stdout
    r_limp = subprocess.run([BASH, str(INFRA), "limpeza", "--ajuda"], capture_output=True, text=True, timeout=30,
                            check=False)
    assert r_limp.returncode == 0 and "logs|quarentena|jobs" in r_limp.stdout
