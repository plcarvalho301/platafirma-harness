# componente: componente:verbo-infra
"""Contrato de transição de `infra` como variante de `ops` (story #4500, t3).

Cobre:
- `infra` nos atos movidos (`up`, `down`, `restart`, `limpeza`, `remover`) sai 2 com
  `variante-em-escrita` e o ato correspondente do `ops` em `proximo`, com e sem ambiente de porta;
- `infra testar` é removido (saída 2 `ato-desconhecido`) e ausente de `infra.yaml` e `porta.yaml`;
- `registro/pecas.json` não declara mais `suite` nem `esteira`;
- `infra` em atos de leitura executa com saída 0, stdout limpo e aviso do sucessor em stderr;
- `infra` em atos sem par em `ops` (ex.: `agenda`, `sobreposicao`, `backup`) segue executando
  com aviso de sucessor pendente em stderr;
- `ops subir`, `ops derrubar`, `ops reiniciar`, `ops limpar`, `ops ler/listar instancia` e
  `ops ler/listar telemetria` atendem diretamente pelo verbo `ops`.
"""
from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest
import yaml

HARNESS_ROOT = Path(__file__).resolve().parents[1]

for _pasta in (HARNESS_ROOT / "lib", HARNESS_ROOT / "testes"):
    if str(_pasta) not in sys.path:
        sys.path.insert(0, str(_pasta))

from _ops_variante_apoio import (
    BIN_INFRA,
    BIN_OPS,
    SAIDA_DEPENDENCIA,
    SAIDA_OK,
    SAIDA_USO,
)
from _ops_variante_apoio import (
    extrair_recusa as _extrair_recusa,
)
from _ops_variante_apoio import (
    rodar_bin as _rodar,
)
from ajuda.degraus import gravar_texto_atomico


@pytest.mark.parametrize("modo_porta", ["sem-porta", "com-porta"])
@pytest.mark.parametrize(
    ("args_infra", "prefixo_proximo"),
    [
        (("up", "core"), "ops subir"),
        (("down", "core"), "ops derrubar"),
        (("restart", "porta"), "ops reiniciar"),
        (("limpeza", "fossil", "--ver"), "ops limpar"),
        (("remover", "conteiner-teste", "--ver"), "ops limpar instancia"),
    ],
)
def test_infra_escritas_movidas_recusam_em_saida_2(
    modo_porta: str,
    args_infra: tuple[str, ...],
    prefixo_proximo: str,
) -> None:
    res = _rodar(BIN_INFRA, *args_infra, com_porta=(modo_porta == "com-porta"))
    assert res.returncode == SAIDA_USO, (res.stdout, res.stderr)
    erro = _extrair_recusa(res.stderr)
    assert erro["codigo"] == "variante-em-escrita"
    assert erro["proximo"].startswith(prefixo_proximo), erro


def test_infra_testar_removido_do_bin_yaml_e_porta() -> None:
    res = _rodar(BIN_INFRA, "testar", "core")
    assert res.returncode == SAIDA_USO
    erro = _extrair_recusa(res.stderr)
    assert erro["codigo"] == "ato-desconhecido"

    infra_yaml = yaml.safe_load((HARNESS_ROOT / "registro" / "verbos" / "infra.yaml").read_text(encoding="utf-8"))
    nomes = {op["nome"] for op in infra_yaml["operacoes"]}
    assert "testar" not in nomes

    porta_yaml = yaml.safe_load((HARNESS_ROOT / "registro" / "porta.yaml").read_text(encoding="utf-8"))
    desc_infra = porta_yaml["verbos"]["infra"]["descricao"]
    assert "testar" not in desc_infra


def test_pecas_json_sem_suite_nem_esteira() -> None:
    pecas = json.loads((HARNESS_ROOT / "registro" / "pecas.json").read_text(encoding="utf-8"))
    assert "suite" not in pecas
    assert "esteira" not in pecas
    assert "casa" in pecas


def test_infra_leitura_executa_com_aviso_em_stderr_e_stdout_limpo() -> None:
    res = _rodar(BIN_INFRA, "pecas")
    assert res.returncode == SAIDA_OK, (res.stdout, res.stderr)
    assert "variante de ops" in res.stderr
    assert "ops listar instancia pecas" in res.stderr
    assert "variante de ops" not in res.stdout
    assert "casa" in res.stdout
    assert "suite" not in res.stdout
    assert "esteira" not in res.stdout


def test_infra_ato_sem_par_em_ops_segue_executando_com_aviso(tmp_path: Path) -> None:
    script = tmp_path / "instala-crontab.sh"
    gravar_texto_atomico(script, "#!/usr/bin/env bash\necho 'cron-ok'\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)

    res = _rodar(
        BIN_INFRA,
        "agenda",
        "conferir",
        extras={"INFRA_CRONTAB_SCRIPT": str(script)},
    )
    assert res.returncode == SAIDA_OK, (res.stdout, res.stderr)
    assert "cron-ok" in res.stdout
    assert "sucessor em ops pendente" in res.stderr
    assert "variante-em-escrita" not in res.stderr


def test_ops_limpar_arvore_da_release_e_instancia_erros(tmp_path: Path) -> None:
    rel_raiz = tmp_path / "rel"
    (rel_raiz / "releases").mkdir(parents=True)

    res = _rodar(
        BIN_OPS,
        "limpar",
        "arvore-da-release",
        "--ver",
        extras={"PF_RELEASE_RAIZ": str(rel_raiz)},
    )
    assert res.returncode == SAIDA_OK, (res.stdout, res.stderr)

    res_uso = _rodar(BIN_OPS, "limpar", "instancia")
    assert res_uso.returncode == SAIDA_USO
    erro = _extrair_recusa(res_uso.stderr)
    assert "ops limpar --help" in erro["proximo"]


def test_ops_subir_derrubar_reiniciar_validam_uso_e_sujeito() -> None:
    for ato in ("subir", "derrubar", "reiniciar"):
        res = _rodar(BIN_OPS, ato)
        assert res.returncode == SAIDA_USO, (ato, res.stdout, res.stderr)
        erro = _extrair_recusa(res.stderr)
        assert f"ops {ato} --help" in erro["proximo"], (ato, erro)

    res_sem_sujeito = _rodar(BIN_OPS, "subir", "instancia", "stack:core", com_porta=False)
    assert res_sem_sujeito.returncode == SAIDA_DEPENDENCIA
    assert "PF_SUJEITO" in res_sem_sujeito.stderr


def test_ops_ler_e_listar_instancia_e_telemetria(tmp_path: Path) -> None:
    res_pecas = _rodar(BIN_OPS, "listar", "instancia", "pecas")
    assert res_pecas.returncode == SAIDA_OK, (res_pecas.stdout, res_pecas.stderr)
    assert "casa" in res_pecas.stdout
    assert "suite" not in res_pecas.stdout
    assert "esteira" not in res_pecas.stdout

    res_eixos = _rodar(BIN_OPS, "listar", "telemetria", "--json")
    assert res_eixos.returncode == SAIDA_OK, (res_eixos.stdout, res_eixos.stderr)
    payload = json.loads(res_eixos.stdout)
    assert set(payload["eixos"]) >= {"rede", "ram", "vram", "cpu", "hardware", "gpu", "limites", "logs"}

    res_limites = _rodar(BIN_OPS, "ler", "telemetria", "limites")
    assert res_limites.returncode == SAIDA_OK, (res_limites.stdout, res_limites.stderr)
    assert "conta:" in res_limites.stdout

    leitor_fake = tmp_path / "leitor-logs-fake.sh"
    gravar_texto_atomico(leitor_fake, "#!/usr/bin/env bash\nprintf 'linha-leitor n=%s\\n' \"$1\"\n")
    leitor_fake.chmod(leitor_fake.stat().st_mode | stat.S_IXUSR)

    res_logs = _rodar(
        BIN_OPS,
        "ler",
        "telemetria",
        "leitor",
        "--linhas",
        "7",
        extras={"INFRA_LEITOR_LOGS_CMD": str(leitor_fake)},
    )
    assert res_logs.returncode == SAIDA_OK, (res_logs.stdout, res_logs.stderr)
    assert "linha-leitor n=7" in res_logs.stdout
