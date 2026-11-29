# componente: componente:busca
"""Regressões dos DTs 1466, 1471, 1488 e 1489."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_RAIZ / "lib"))

from busca import catalogo_db as casa_db  # noqa: E402
from busca import catalogo_db as resolvedor  # noqa: E402
from busca.nome import consultar_por_nome  # noqa: E402
from busca.pedido import receber_pedido  # noqa: E402
from cliente_io.recusa import Recusa, Recusas  # noqa: E402


class _SessaoFalsa:
    """Dublê de SessaoLeitura para testar a resolução por chave humana exata em consultar_por_nome."""

    def __init__(
        self,
        *,
        fichas_por_chave: dict[str, resolvedor.Ficha] | None = None,
        fichas_lidas: dict[str, dict[str, Any]] | None = None,
        negadas: set[str] | None = None,
        linhas_nomes: list[dict[str, Any]] | None = None,
    ) -> None:
        self._fichas = fichas_por_chave or {}
        self._lidas = fichas_lidas or {}
        self._negadas = negadas or set()
        self._linhas_nomes = linhas_nomes or []
        self.chamadas_resolver: list[list[str]] = []
        self.chamadas_ler: list[tuple[str, bool]] = []

    def ficha_da_chave(self, chave: str) -> resolvedor.Ficha | None:
        f = self._fichas.get(chave)
        if f is None:
            return None
        if f.classe in self._negadas:
            raise Recusa(
                4,
                "acesso-negado",
                onde="chave",
                recebido=chave,
                regra="verbo:busca §Autorizacao",
                cura=f"acesso negado para ler fichas da classe {f.classe}",
                proximo="busca consultar --classe shape",
            )
        return f

    def ler_ficha(self, chave: str, *, com_ligacoes: bool = True) -> dict[str, Any]:
        self.chamadas_ler.append((chave, com_ligacoes))
        return self._lidas.get(chave, {"chave": chave})

    def resolver_nomes(self, termos: list[str]) -> casa_db.ResultadoNome:
        self.chamadas_resolver.append(list(termos))
        return casa_db.ResultadoNome(list(self._linhas_nomes), frozenset())

    def classes_disponiveis(self) -> list[str]:
        return ["verbo", "heuristica"]


def test_dt1466_consultar_por_nome_casa_chave_humana_exata_antes_dos_quatro_passos() -> None:
    """DT 1466: busca consultar verbo:busca e heuristica:paciencia-esgotada casam pela chave humana exata."""
    ficha_verbo = resolvedor.Ficha(
        uuid="00000000-0000-0000-0000-000000000001",
        chave="verbo:busca",
        classe="verbo",
        classe_uuid="00000000-0000-0000-0000-000000000099",
    )
    sessao = _SessaoFalsa(
        fichas_por_chave={"verbo:busca": ficha_verbo},
        fichas_lidas={"verbo:busca": {"chave": "verbo:busca", "classe": "verbo", "dados": {}}},
    )
    ped = receber_pedido(["verbo:busca"])
    res = consultar_por_nome(sessao, ped)  # type: ignore[arg-type]

    assert res["tipo_resultado"] == "nome-casou"
    assert res["termo"] == "verbo:busca"
    assert len(res["fichas"]) == 1
    assert res["fichas"][0]["chave"] == "verbo:busca"
    assert res["fichas"][0]["classe"] == "verbo"
    assert res["fichas"][0]["passo"] == 1
    assert res["ficha"] == {"chave": "verbo:busca", "classe": "verbo", "dados": {}}
    assert sessao.chamadas_ler == [("verbo:busca", True)]
    assert sessao.chamadas_resolver == []


def test_dt1466_consultar_por_nome_chave_exata_origem_leitura_nao_le_ficha() -> None:
    """DT 1466: com origem=leitura, casa a chave humana exata sem ler a ficha inteira."""
    ficha = resolvedor.Ficha(
        uuid="00000000-0000-0000-0000-000000000002",
        chave="heuristica:paciencia-esgotada",
        classe="heuristica",
        classe_uuid="00000000-0000-0000-0000-000000000098",
    )
    sessao = _SessaoFalsa(fichas_por_chave={"heuristica:paciencia-esgotada": ficha})
    ped = receber_pedido(["heuristica:paciencia-esgotada"], origem_forca="leitura")
    res = consultar_por_nome(sessao, ped)  # type: ignore[arg-type]

    assert res["tipo_resultado"] == "nome-casou"
    assert res["fichas"][0]["chave"] == "heuristica:paciencia-esgotada"
    assert res["ficha"] is None
    assert sessao.chamadas_ler == []


def test_dt1466_consultar_por_nome_chave_exata_acesso_negado_propaga_recusas() -> None:
    """DT 1466: acesso negado na chave humana exata sai como Recusas com saída 4."""
    ficha = resolvedor.Ficha(
        uuid="00000000-0000-0000-0000-000000000003",
        chave="verbo:seg",
        classe="verbo",
        classe_uuid="00000000-0000-0000-0000-000000000099",
    )
    sessao = _SessaoFalsa(fichas_por_chave={"verbo:seg": ficha}, negadas={"verbo"})
    ped = receber_pedido(["verbo:seg"])
    with pytest.raises(Recusas) as exc_info:
        consultar_por_nome(sessao, ped)  # type: ignore[arg-type]
    assert exc_info.value.primeiro.saida == 4
    assert exc_info.value.primeiro.codigo == "acesso-negado"


def test_dt1466_consultar_por_nome_sem_chave_exata_segue_para_resolver_nomes() -> None:
    """Quando o termo não é chave humana exata, cai no fluxo dos quatro passos."""
    sessao = _SessaoFalsa(
        linhas_nomes=[
            {
                "ord": 1,
                "norm": "ops",
                "passo": 4,
                "chave": "verbo:ops",
                "classe": "verbo",
                "e_classe": False,
                "rotulo": "ops",
                "definicao": "verbo ops",
            }
        ],
        fichas_lidas={"verbo:ops": {"chave": "verbo:ops"}},
    )
    ped = receber_pedido(["ops"])
    res = consultar_por_nome(sessao, ped)  # type: ignore[arg-type]

    assert res["tipo_resultado"] == "nome-casou"
    assert res["fichas"][0]["chave"] == "verbo:ops"
    assert sessao.chamadas_resolver == [["ops"]]


def test_dts1471_1488_stack_garante_biblioteca_ui_ausente_antes_do_build(tmp_path: Path) -> None:
    """DTs 1471 e 1488: stack aciona biblioteca garantir quando COPY --from=platafirma/ui:<v> falta no Docker."""
    ui_cur = tmp_path / "release" / "platafirma-ui" / "current"
    (ui_cur / "src" / "base").mkdir(parents=True)
    (ui_cur / "src" / "base" / "package.json").write_text(json.dumps({"version": "0.24.0"}), encoding="utf-8")

    ctx = tmp_path / "controle"
    ctx.mkdir()
    (ctx / "Dockerfile").write_text(
        "FROM python:3.12-slim\nCOPY --from=platafirma/ui:0.24.0 /a /b\n",
        encoding="utf-8",
    )

    chamadas = tmp_path / "chamadas.log"
    ajud_dir = tmp_path / "bin" / "_release"
    ajud_dir.mkdir(parents=True)
    bib = ajud_dir / "biblioteca"
    bib.write_text(f'#!/usr/bin/env bash\necho "BIB:$*" >> "{chamadas}"\n', encoding="utf-8")
    bib.chmod(bib.stat().st_mode | stat.S_IXUSR)

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    fake_docker = fake_bin / "docker"
    fake_docker.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    fake_docker.chmod(fake_docker.stat().st_mode | stat.S_IXUSR)

    cfg = json.dumps({"services": {"tela": {"build": {"context": str(ctx), "dockerfile": "Dockerfile"}}}})
    stack_sh = _RAIZ / "bin" / "_release" / "stack"
    func = _extrair_funcao_bash(stack_sh, "garantir_biblioteca_ui")
    script = (
        f'set -euo pipefail\n'
        f'AQUI="{ajud_dir}"\n'
        f'PF_RELEASE_RAIZ="{tmp_path / "release"}"\n'
        f"config_json() {{ cat <<'EOF'\n{cfg}\nEOF\n}}\n"
        f"{func}\n"
        f"garantir_biblioteca_ui\n"
    )
    env = {**os.environ, "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"}
    cp = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False, timeout=30)
    assert cp.returncode == 0, cp.stderr
    assert f"BIB:garantir {ui_cur}" in chamadas.read_text(encoding="utf-8")


def test_dt1489_deps_efemeras_do_teste_filtra_bancos_persistentes() -> None:
    """DT 1489: deps_efemeras_do_teste inclui bancada-db (tmpfs) e exclui bancos com volume nomeado."""
    cfg = json.dumps(
        {
            "services": {
                "bancada-db": {"image": "postgres:16", "volumes": [{"type": "bind", "source": "./sql"}]},
                "prod-db": {"image": "postgres:16", "volumes": [{"type": "volume", "source": "pgdata"}]},
                "bancada-teste": {
                    "profiles": ["teste"],
                    "depends_on": {"bancada-db": {"condition": "service_healthy"}, "prod-db": {"condition": "service_healthy"}},
                },
            }
        }
    )
    stack_sh = _RAIZ / "bin" / "_release" / "stack"
    func = _extrair_funcao_bash(stack_sh, "deps_efemeras_do_teste")
    script = (
        f"set -euo pipefail\n"
        f"config_json() {{ cat <<'EOF'\n{cfg}\nEOF\n}}\n"
        f"{func}\n"
        f"deps_efemeras_do_teste bancada-teste\n"
    )
    cp = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False, timeout=30)
    assert cp.returncode == 0, cp.stderr
    assert cp.stdout.splitlines() == ["bancada-db"]


def _extrair_funcao_bash(arquivo: Path, nome: str) -> str:
    linhas = arquivo.read_text(encoding="utf-8").splitlines()
    inicio = next(i for i, ln in enumerate(linhas) if ln.startswith(f"{nome}() {{"))
    bloco: list[str] = []
    for ln in linhas[inicio:]:
        bloco.append(ln)
        if ln == "}":
            break
    return "\n".join(bloco)
