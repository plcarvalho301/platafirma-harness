# componente: componente:verbo-acervo
"""Provas de remoção do acesso direto à casa em bin/acervo e bin/_acervo/ (4268.r5, política 0012)."""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]
BIN_ACERVO = RAIZ / "bin" / "acervo"
BIN_STACK = RAIZ / "bin" / "_acervo" / "stack"

_PROIBIDO_CASA = re.compile(r"acervo\.casa|acervo\.ferramental|acervo\.entidade|platafirma-casa")


def _criar_busca_stub(tmp_path: Path, corpo: str) -> Path:
    stub = tmp_path / "busca-stub"
    stub.write_text(f"#!{sys.executable}\n{corpo}", encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    return stub


def test_zero_acesso_direto_a_casa_em_bin_acervo() -> None:
    """Zero referências a acervo.casa, acervo.ferramental*, acervo.entidade* ou platafirma-casa em bin/acervo*."""
    alvos = [BIN_ACERVO, *(p for p in (RAIZ / "bin" / "_acervo").rglob("*") if p.is_file() and "__pycache__" not in p.parts)]
    achados: list[str] = []
    for arq in alvos:
        for num, linha in enumerate(arq.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if _PROIBIDO_CASA.search(linha):
                achados.append(f"{arq.relative_to(RAIZ)}:{num}: {linha.strip()}")
    assert achados == [], f"acesso direto residual à casa encontrado:\n" + "\n".join(achados)


def test_acervo_ler_e_listar_casa_delegam_ao_leitor_unico(tmp_path: Path) -> None:
    """`acervo ler casa` e `acervo listar casa` delegam ao leitor único (`busca`) e propagam saída 3/5."""
    stub = _criar_busca_stub(
        tmp_path,
        "import json, sys\n"
        "args = sys.argv[1:]\n"
        "if args == ['ler', 'politica:0012', '--json']:\n"
        "    print(json.dumps({'delegado': args}))\n"
        "    sys.exit(0)\n"
        "if args == ['listar', 'politica']:\n"
        "    print('politica:0012')\n"
        "    sys.exit(0)\n"
        "if args == ['listar', 'shape']:\n"
        "    print('shape:politica')\n"
        "    sys.exit(0)\n"
        "sys.stderr.write('leitor fora do ar\\n')\n"
        "sys.exit(3)\n",
    )
    env = {**os.environ, "PF_BUSCA_BIN": str(stub)}

    r_ler = subprocess.run([str(BIN_ACERVO), "ler", "casa", "politica", "0012", "--json"], capture_output=True, text=True, env=env, check=False)
    assert r_ler.returncode == 0, r_ler.stderr
    assert json.loads(r_ler.stdout) == {"delegado": ["ler", "politica:0012", "--json"]}

    r_listar = subprocess.run([str(BIN_ACERVO), "listar", "casa", "politica"], capture_output=True, text=True, env=env, check=False)
    assert r_listar.returncode == 0, r_listar.stderr
    assert "politica:0012" in r_listar.stdout

    r_catalogo = subprocess.run([str(BIN_ACERVO), "listar", "casa"], capture_output=True, text=True, env=env, check=False)
    assert r_catalogo.returncode == 0, r_catalogo.stderr
    assert "shape:politica" in r_catalogo.stdout

    r_fora = subprocess.run([str(BIN_ACERVO), "ler", "casa", "regra", "inexistente"], capture_output=True, text=True, env=env, check=False)
    assert r_fora.returncode == 3


def test_acervo_stack_servicos_e_resolver_usam_projecao_e_leitor_unico(tmp_path: Path) -> None:
    """`bin/_acervo/stack` atende `ver`, `servicos` e `resolver` sem SQL nem `acervo.entidade*`."""
    proj_dir = tmp_path / "projecoes" / "current"
    proj_dir.mkdir(parents=True)
    (proj_dir / "stacks.json").write_text(
        json.dumps({"procedencia": {"versao_formato": 1}, "stacks": [{"slug": "leitor-escritor", "critico": True}]}),
        encoding="utf-8",
    )
    fichas_yaml = yaml.safe_dump(
        {
            "classe": "servico",
            "fichas": [
                {
                    "chave": "servico:leitor-escritor:leitor",
                    "dados": {"unidade": ["leitor.service"]},
                    "ligacoes": {"saida": {"faz-parte-de": ["stack:leitor-escritor"]}},
                },
                {
                    "chave": "servico:leitor-escritor:leitor-extrator",
                    "dados": {"unidade": ["leitor-extrator@.service"]},
                    "ligacoes": {"saida": {"faz-parte-de": ["stack:leitor-escritor"]}},
                },
            ],
        },
        allow_unicode=True,
    )
    stub = _criar_busca_stub(
        tmp_path,
        f"import json, sys\nprint(json.dumps({{'conteudo': {fichas_yaml!r}}}))\n",
    )
    env = {**os.environ, "PF_PROJECOES_DIR": str(tmp_path / "projecoes"), "PF_BUSCA_BIN": str(stub)}

    r_sv = subprocess.run([sys.executable, str(BIN_STACK), "servicos", "leitor-escritor", "--json"], capture_output=True, text=True, env=env, check=False)
    assert r_sv.returncode == 0, r_sv.stderr
    payload = json.loads(r_sv.stdout)
    assert {s["servico"] for s in payload} == {"leitor-escritor/leitor", "leitor-escritor/leitor-extrator"}

    r_res = subprocess.run([sys.executable, str(BIN_STACK), "resolver", "leitor.service"], capture_output=True, text=True, env=env, check=False)
    assert r_res.returncode == 0, r_res.stderr
    assert r_res.stdout.strip() == "leitor-escritor/leitor"

    r_tpl = subprocess.run([sys.executable, str(BIN_STACK), "resolver", "leitor-extrator@2.service"], capture_output=True, text=True, env=env, check=False)
    assert r_tpl.returncode == 0, r_tpl.stderr
    assert r_tpl.stdout.strip() == "leitor-escritor/leitor-extrator"

    r_sem = subprocess.run([sys.executable, str(BIN_STACK), "resolver", "desconhecida.service"], capture_output=True, text=True, env=env, check=False)
    assert r_sem.returncode == 1
    assert "unit_sem_stack: desconhecida.service" in r_sem.stderr

    # Projeção ausente -> saída 3 (nunca lista vazia)
    env_sem_proj = {**env, "PF_PROJECOES_DIR": str(tmp_path / "nao-existe")}
    r_aus = subprocess.run([sys.executable, str(BIN_STACK), "ver", "--json"], capture_output=True, text=True, env=env_sem_proj, check=False)
    assert r_aus.returncode == 3
