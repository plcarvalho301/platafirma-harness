# componente: componente:verbo-ops
"""Provas de contrato dos DTs 1559, 1571, 1572 e 1573 (esteira e variante infra)."""
from __future__ import annotations

import json
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]
RELEASE_LIB = RAIZ / "bin" / "_ops" / "_release_lib.sh"
INFRA_BIN = RAIZ / "bin" / "infra"
CONFERIR_PY = RAIZ / "bin" / "_release" / "conferir" / "conferir.py"
INFRA_YAML = RAIZ / "registro" / "verbos" / "infra.yaml"
PECAS_JSON = RAIZ / "registro" / "pecas.json"


def _escrever_exec(caminho: Path, corpo: str) -> Path:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(corpo, encoding="utf-8", newline="\n")
    caminho.chmod(caminho.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return caminho


def _rodar_bash(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )


def _preparar_arvore_release_lib(tmp_path: Path) -> tuple[Path, Path]:
    """Copia _release_lib.sh e dependências mínimas para uma árvore isolada."""
    arvore = tmp_path / "arvore-velha"
    (arvore / "bin" / "_ops").mkdir(parents=True)
    (arvore / "bin" / "_release").mkdir(parents=True)
    (arvore / "lib").mkdir(parents=True)
    shutil.copy2(RELEASE_LIB, arvore / "bin" / "_ops" / "_release_lib.sh")
    shutil.copy2(RAIZ / "bin" / "_ops" / "_comum.sh", arvore / "bin" / "_ops" / "_comum.sh")
    shutil.copy2(RAIZ / "lib" / "raizes.sh", arvore / "lib" / "raizes.sh")
    shutil.copy2(RAIZ / "lib" / "venv.sh", arvore / "lib" / "venv.sh")
    shutil.copy2(RAIZ / "lib" / "terceiros.sh", arvore / "lib" / "terceiros.sh")
    shutil.copytree(RAIZ / "lib" / "ajuda", arvore / "lib" / "ajuda")
    shutil.copy2(RAIZ / "bin" / "_release" / "registro.py", arvore / "bin" / "_release" / "registro.py")
    return arvore, arvore / "bin" / "_ops" / "_release_lib.sh"


def _montar_cenario_dt1559(tmp_path: Path) -> tuple[Path, Path, Path, str, Path]:
    arvore_velha, lib_copia = _preparar_arvore_release_lib(tmp_path)
    prod_raiz = tmp_path / "opt"
    sha_novo = "a" * 40
    arvore_nova = prod_raiz / "platafirma-harness" / sha_novo
    registro_chamadas = tmp_path / "chamadas.log"

    (arvore_velha / "lib" / "projecoes").mkdir(parents=True)
    (arvore_velha / "lib" / "projecoes" / "__init__.py").write_text("", encoding="utf-8")
    (arvore_velha / "lib" / "projecoes" / "compilador.py").write_text(
        "import sys\nsys.stderr.write('ERRO: compilador da arvore velha chamado\\n')\nraise SystemExit(42)\n",
        encoding="utf-8",
    )

    (arvore_nova / "lib" / "projecoes").mkdir(parents=True)
    (arvore_nova / "lib" / "projecoes" / "__init__.py").write_text("", encoding="utf-8")
    (arvore_nova / "lib" / "projecoes" / "compilador.py").write_text(
        f"""import json, sys
from pathlib import Path
Path({str(registro_chamadas)!r}).open("a", encoding="utf-8").write("nova:" + " ".join(sys.argv[1:]) + "\\n")
if sys.argv[1] == "compilar":
    print(json.dumps({{"compilada": True, "herdada": False, "digest": "dig-novo-1559"}}))
""",
        encoding="utf-8",
    )
    return arvore_velha, lib_copia, prod_raiz, sha_novo, registro_chamadas


def _montar_cenario_dt1572(tmp_path: Path) -> tuple[Path, Path, Path, Path, Path, str, str]:
    arvore, lib_copia = _preparar_arvore_release_lib(tmp_path)
    prod_raiz = tmp_path / "opt"
    inst_raiz = tmp_path / "srv"
    sha = "cc54ad7" + "0" * 33
    arvore_rev = prod_raiz / "platafirma-harness" / sha
    (arvore_rev / "registro").mkdir(parents=True)
    venvs = arvore_rev / "registro" / "venvs.json"
    venvs.write_text(
        json.dumps({"harness": {"familia": "platafirma-harness", "lock": "controle/uv.lock", "teste": "controle"}}),
        encoding="utf-8",
    )
    unit_nome = f"platafirma-job-gate-{sha[:7]}-20261130T095557"
    log_job = inst_raiz / "var" / "log" / "jobs" / f"{unit_nome}.log"
    marca_memo = tmp_path / "memo.estado"

    _escrever_exec(
        arvore / "bin" / "_ops" / "_teste_portao.sh",
        f"""#!/usr/bin/env bash
if [ "${{PF_TESTE_SO_MEMO:-0}}" = "1" ]; then
  if [ -f "{marca_memo}" ]; then
    echo "terceiros: ok"
    echo "suite VERMELHA: platafirma-harness — veredito reaproveitado" >&2
    exit 1
  fi
  echo "terceiros: ok"
  echo "suite AINDA NAO MEDIDA: platafirma-harness"
  exit 6
fi
exit 1
""",
    )
    _escrever_exec(
        arvore / "bin" / "sessao",
        f"""#!/usr/bin/env bash
case "${{1:-}}" in
  longjob)
    case "${{2:-}}" in
      list) exit 0 ;;
      run)
        mkdir -p "{log_job.parent}" "{inst_raiz}/var/log/release-gate"
        cat > "{inst_raiz}/var/log/release-gate/{sha}.txt" <<'EOF'
suite VERMELHA: platafirma-harness — exit 1, 1 failed, 10 passed
  reprovado: controle/tests/test_contrato_infra.py::test_estado_json_formato
  reprovado: controle/tests/test_contrato_infra.py::test_infra_sem_argumento_exit_2_uso
saida inteira: {inst_raiz}/var/log/teste/20261130T095557-harness-123.txt
EOF
        cat > "{log_job}" <<'EOF'
suite: vermelho controle/tests/test_contrato_infra.py::test_estado_json_formato
EOF
        : > "{marca_memo}"
        echo "unit: {unit_nome}"
        echo "log: {log_job}"
        exit 0
        ;;
    esac
    ;;
esac
exit 0
""",
    )
    pybin = tmp_path / "pybin"
    _escrever_exec(pybin / "python3", f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n')
    return arvore, lib_copia, prod_raiz, inst_raiz, venvs, sha, unit_nome


def test_dt1559_ativar_projecao_usa_arvore_que_compilou_e_precede_trocar_current(tmp_path: Path) -> None:
    """DT 1559: ativar_projecao_release usa a árvore nova que compilou e roda antes de trocar_current."""
    texto_lib = RELEASE_LIB.read_text(encoding="utf-8")
    pos_ativar = texto_lib.index('ativar_projecao_release || { rc=$?; exit "$rc"; }\n  gravar_pontos')
    pos_trocar = texto_lib.index('trocar_current "$repo" "$sha" "$atual"')
    assert pos_ativar < pos_trocar

    arvore_velha, lib_copia, prod_raiz, sha_novo, registro_chamadas = _montar_cenario_dt1559(tmp_path)
    arvore_nova = prod_raiz / "platafirma-harness" / sha_novo
    res = _rodar_bash(
        f"""
set -euo pipefail
AQUI="{arvore_velha}/bin"
export PF_RELEASE_RAIZ="{prod_raiz}"
export PLATAFIRMA_RELEASE="{prod_raiz}/current"
export PLATAFIRMA_INSTANCIA="{tmp_path}/srv"
export PF_PROJECOES_DIR="{prod_raiz}/projecoes"
. "{lib_copia}"
_python_compilador_projecoes() {{ printf '%s\\n' "{sys.executable}"; }}
compilar_projecoes_release platafirma-harness "{sha_novo}" 0
printf 'ARV=%s\\n' "$PROJECAO_PENDENTE_ARVORE"
printf 'DIG=%s\\n' "$PROJECAO_PENDENTE_DIGEST"
ativar_projecao_release
printf 'POS_ARV=%s\\n' "$PROJECAO_PENDENTE_ARVORE"
printf 'POS_DIG=%s\\n' "$PROJECAO_PENDENTE_DIGEST"
"""
    )
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert f"ARV={arvore_nova}" in res.stdout
    assert "DIG=dig-novo-1559" in res.stdout
    assert "POS_ARV=\n" in res.stdout
    assert "POS_DIG=\n" in res.stdout
    chamadas = registro_chamadas.read_text(encoding="utf-8").splitlines()
    assert any(c.startswith("nova:compilar ") for c in chamadas), chamadas
    assert any(c.startswith("nova:ativar dig-novo-1559 ") for c in chamadas), chamadas


def test_dt1572_gate_suite_verdes_longjob_e_memo_nomeiam_teste_e_expoem_log_legivel(tmp_path: Path) -> None:
    """DT 1572: recusa da suíte VERDES nomeia teste reprovado e publica log em log:release-gate/<...>."""
    arvore, lib_copia, prod_raiz, inst_raiz, venvs, sha, unit_nome = _montar_cenario_dt1572(tmp_path)
    res = _rodar_bash(
        f"""
set -euo pipefail
AQUI="{arvore}/bin"
export PF_RELEASE_RAIZ="{prod_raiz}"
export PLATAFIRMA_RELEASE="{prod_raiz}/current"
export PLATAFIRMA_INSTANCIA="{inst_raiz}"
export PLATAFIRMA_VENVS="{venvs}"
export PF_GATE_TETO_S=10
export PATH="{tmp_path}/pybin:$PATH"
. "{lib_copia}"
achar_verbo() {{ [ "$1" = "sessao" ] && printf '%s\\n' "{arvore}/bin/sessao"; }}
rc1=0
gate_suite_verdes platafirma-harness "{sha}" || rc1=$?
printf 'RC1=%s\\nDET1=%s\\nLOG1=%s\\n' "$rc1" "$GATE_SUITE_DETALHE" "$GATE_SUITE_LOG"
rc2=0
gate_suite_verdes platafirma-harness "{sha}" || rc2=$?
printf 'RC2=%s\\nDET2=%s\\nLOG2=%s\\n' "$rc2" "$GATE_SUITE_DETALHE" "$GATE_SUITE_LOG"
"""
    )
    assert res.returncode == 0, (res.stdout, res.stderr)
    linhas = dict(linha.split("=", 1) for linha in res.stdout.splitlines() if "=" in linha)

    assert linhas["RC1"] == "4"
    assert "controle/tests/test_contrato_infra.py::test_estado_json_formato" in linhas["DET1"]
    assert "controle/tests/test_contrato_infra.py::test_infra_sem_argumento_exit_2_uso" in linhas["DET1"]
    assert f"log:release-gate/{sha}.txt" in linhas["DET1"]
    assert f"log:release-gate/{unit_nome}.log" in linhas["DET1"]
    assert "log:teste/20261130T095557-harness-123.txt" in linhas["DET1"]
    assert "/var/log/jobs/" not in linhas["DET1"]
    assert linhas["LOG1"] == f"log:release-gate/{sha}.txt"
    assert (inst_raiz / "var" / "log" / "release-gate" / f"{unit_nome}.log").is_file()

    assert linhas["RC2"] == "4"
    assert "controle/tests/test_contrato_infra.py::test_estado_json_formato" in linhas["DET2"]
    assert f"log:release-gate/{sha}.txt" in linhas["DET2"]
    saida_texto = (inst_raiz / "var" / "log" / "release-gate" / f"{sha}.txt").read_text(encoding="utf-8")
    assert "reprovado: controle/tests/test_contrato_infra.py::test_estado_json_formato" in saida_texto


def test_dt1573_sem_literal_infra_rodar_ontologia() -> None:
    """DT 1573: conferir.py, bin/infra e infra.yaml não citam mais o comando removido de ontologia."""
    literal_proibido = " ".join(("infra", "rodar", "ontologia"))
    for arq in (CONFERIR_PY, INFRA_BIN, INFRA_YAML):
        assert literal_proibido not in arq.read_text(encoding="utf-8"), str(arq)

    assert "busca ler shape:{nome}" in CONFERIR_PY.read_text(encoding="utf-8")
    assert "a peça ontologia não tem sucessor no ops" in INFRA_BIN.read_text(encoding="utf-8")

    infra_yaml = yaml.safe_load(INFRA_YAML.read_text(encoding="utf-8"))
    pecas = json.loads(PECAS_JSON.read_text(encoding="utf-8"))
    ato_rodar = next(a for a in infra_yaml["operacoes"] if a["nome"] == "rodar")
    partes = ato_rodar["exemplo"].split()
    assert partes[:2] == ["infra", "rodar"], ato_rodar["exemplo"]
    assert partes[2] in pecas and not partes[2].startswith("_"), ato_rodar["exemplo"]
