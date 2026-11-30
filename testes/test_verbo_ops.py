# componente: componente:verificador
"""Contrato e comportamento do verbo `ops` (story #4500).

Cobre:
- fronteira da interface de `ops` (degrau 1, degrau 2, recusa de ato/flag, cabeçalho e porta.yaml);
- leituras de `arvore-da-release`, `fichario` e `execucao`;
- recusa da configuração de pipeline sem reação na saída 3 antes de gerar o artefato e `ops despachar`
  saindo 1 com `artefato-ausente`;
- execução via `ops despachar` com serviço de guarda mudo (saída 3, `guarda-indisponivel`, nenhum
  conforme), guarda que barra `nao` (saída 2, `guarda-recusou`, bloco `parada` completo) e
  pré-autorização negada (saída 4, `pre-autorizacao-negada`);
- `ops verificar` delegando a `lib/verificador` em modo leitura, sem cache e sem gravar veredito,
  devolvendo saída 0 com o veredito no corpo.
"""
from __future__ import annotations

import copy
import io
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

HARNESS_ROOT = Path(__file__).resolve().parents[1]
BIN_OPS = HARNESS_ROOT / "bin" / "ops"
ESQUEMA_PIPELINE = HARNESS_ROOT / "registro" / "esquemas" / "pipeline.schema.json"

for _pasta in (HARNESS_ROOT / "lib", HARNESS_ROOT / "bin"):
    if str(_pasta) not in sys.path:
        sys.path.insert(0, str(_pasta))

from _lint.servico import VereditoLint
from ajuda.degraus import (
    TETO_ATO_BYTES,
    TETO_VERBO_BYTES,
    carregar_especificacao_fontes,
    gravar_texto_atomico,
)
from ajuda.gerar import DadosFicharioAjuda, compilar_ajuda
from pipelines import gerar as pipelines_gerar
from verificador import (
    AlvoVerificado,
    AmbienteVerificacao,
    Apontamento,
    ReguaFicha,
    VistaVerificar,
)
from verificador import executar as executar_verificador
from verificador.tipos import SERVICO_LINT

SAIDA_OK = 0
SAIDA_INEXISTENTE = 1
SAIDA_USO = 2
SAIDA_DEPENDENCIA = 3
SAIDA_NEGADA = 4
CAMPOS_RECUSA = ("codigo", "onde", "recebido", "regra", "cura", "proximo")


if str(HARNESS_ROOT / "testes") not in sys.path:
    sys.path.insert(0, str(HARNESS_ROOT / "testes"))

from _ops_variante_apoio import env_variante as _env_variante
from _ops_variante_apoio import extrair_recusa as _ultima_recusa
from _ops_variante_apoio import rodar_bin as _rodar_bin
from cliente_io.recusa import FRASE_GATILHO
from cliente_io.recusa import Recusa as RecusaComum


def _rodar_ops(
    *args: str,
    env_extra: dict[str, str] | None = None,
    stdin_texto: str = "",
) -> subprocess.CompletedProcess[str]:
    return _rodar_bin(BIN_OPS, *args, com_porta=False, extras=env_extra, stdin_texto=stdin_texto)


def _despachar_pipeline_prova(
    arvore: Path,
    core_dir: Path,
    slug: str,
    *,
    modo: str = "",
    como_json: bool = False,
) -> subprocess.CompletedProcess[str]:
    args = [
        "despachar",
        "pipeline",
        slug,
        "--param",
        "repositorio=platafirma-harness",
        "--param",
        "card=4500",
    ]
    if como_json:
        args.append("--json")
    extras = {
        "PF_HARNESS_DIR": str(arvore),
        "PF_CORE_DIR": str(core_dir),
        "PF_PORTA_PYTHON": sys.executable,
    }
    if modo:
        extras["PF_MODO_DESPACHO_PROVA"] = modo
    return _rodar_ops(*args, env_extra=extras)


def _montar_arvore_pipeline(tmp_path: Path, slug: str, config_yaml: dict[str, Any]) -> Path:
    arvore = tmp_path / "harness"
    (arvore / "registro" / "esquemas").mkdir(parents=True)
    (arvore / "registro" / "pipelines" / "fontes").mkdir(parents=True)
    shutil.copy2(ESQUEMA_PIPELINE, arvore / "registro" / "esquemas" / "pipeline.schema.json")
    gravar_texto_atomico(
        arvore / "registro" / "porta.yaml",
        yaml.safe_dump(
            {
                "verbos": {
                    "ops": {
                        "descricao": (
                            "opera release · atos: ler (leitura, operacao), listar (leitura, operacao), "
                            "verificar (leitura, operacao), despachar (escrita, operacao), "
                            "promover (escrita, operacao)"
                        )
                    }
                }
            },
            allow_unicode=True,
        ),
    )
    gravar_texto_atomico(
        arvore / "registro" / "pipelines" / "fontes" / f"{slug}.yaml",
        yaml.safe_dump(config_yaml, allow_unicode=True, sort_keys=False),
    )
    return arvore


def _config_esteira_ops(slug: str = "esteira-prova") -> dict[str, Any]:
    return {
        "pipeline": slug,
        "entra_por": "ops",
        "parametros": [
            {"nome": "repositorio", "tipo": "texto", "obrigatorio": True},
            {"nome": "card", "tipo": "texto", "obrigatorio": True},
        ],
        "tempo_maximo": 120,
        "cache_vereditos": "nenhum",
        "instrucoes": [
            {
                "id": "preparar-arvore",
                "verbo": "ops",
                "ato": "ler",
                "substrato": "repositorio:{repositorio}",
                "args": ["arvore-da-release", "{repositorio}"],
                "tempo_maximo": 30,
                "em_saida": {"0": "segue", "1": "para", "2": "para", "3": "para", "4": "para", "5": "para"},
                "volta": "nenhuma",
                "guardas": [
                    {
                        "id": "guarda-sincronizacao",
                        "verbo": "ops",
                        "substrato": "repositorio:{repositorio}",
                        "servico": "servico:harness:executor-de-testes",
                        "reguas": ["gabarito:cobertura"],
                        "args": ["repositorio:{repositorio}"],
                        "paciencia": 15,
                        "em_veredito": {
                            "sim": "segue",
                            "nao": "para",
                            "nao-sei": "para",
                            "nao-sei-na-catraca": "para",
                        },
                    }
                ],
            },
            {
                "id": "promover-final",
                "verbo": "ops",
                "ato": "promover",
                "substrato": "release:{repositorio}",
                "args": ["{repositorio}"],
                "tempo_maximo": 30,
                "em_saida": {"0": "segue", "1": "para", "2": "para", "3": "para", "4": "para", "5": "para"},
                "volta": "nenhuma",
            },
        ],
    }


_CODIGO_ENTRADA_CORE_PROVA = """\
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import yaml


def _recusar(saida: int, erro: dict) -> int:
    envelope = {"ok": False, "exit_code": saida, "erro": erro, "erros": [erro]}
    linha = json.dumps(envelope, ensure_ascii=False)
    sys.stderr.write(linha + "\\n")
    sys.stderr.flush()
    return saida


def main() -> int:
    pedido = json.loads(sys.stdin.read() or "{}")
    harness_dir = Path(os.environ["PF_HARNESS_DIR"])
    slug = str(pedido.get("alvo_chave") or "")
    artefato_arq = harness_dir / "registro" / "pipelines" / f"{slug}.yaml"
    if not artefato_arq.is_file():
        return _recusar(
            1,
            {
                "codigo": "artefato-ausente",
                "onde": "ops despachar",
                "recebido": slug,
                "regra": "artefato compilado ausente em registro/pipelines",
                "cura": "corrija a configuracao e recompile os pipelines",
                "proximo": "ops listar fichario pipeline",
            },
        )
    artefato = yaml.safe_load(artefato_arq.read_text(encoding="utf-8"))
    passo0 = artefato["instrucoes"][0]
    guarda0 = passo0["guardas"][0]
    modo = os.environ.get("PF_MODO_DESPACHO_PROVA", "ok")
    if modo == "guarda-muda":
        return _recusar(
            3,
            {
                "codigo": "guarda-indisponivel",
                "onde": f"ops despachar:{slug}",
                "recebido": guarda0["id"],
                "regra": "4420.r20: servico de guarda mudo interrompe em saida 3; nada conta como conforme",
                "cura": "restabeleca o servico de guarda e redespache o pipeline",
                "proximo": f"ops ler instancia saude",
                "parada": {
                    "fase": "guarda",
                    "passo": {"id": passo0["id"]},
                    "guarda": {"id": guarda0["id"]},
                    "conforme": [],
                },
            },
        )
    if modo == "guarda-recusa":
        return _recusar(
            2,
            {
                "codigo": "guarda-recusou",
                "onde": f"ops despachar:{slug}",
                "recebido": guarda0["id"],
                "regra": "4420.r19: guarda bloqueante devolveu nao e barrou a sequencia",
                "cura": "corrija os apontamentos da guarda antes de redespachar",
                "proximo": "ops verificar repositorio:platafirma-harness --regua gabarito:cobertura",
                "parada": {
                    "fase": "guarda",
                    "passo": {"id": passo0["id"]},
                    "guarda": {"id": guarda0["id"]},
                    "apontamentos": [
                        {
                            "alvo": "repositorio:platafirma-harness",
                            "lugar": "bin/ops",
                            "exigencia": "gabarito:cobertura",
                            "severidade": "bloqueante",
                            "cura": "adicione teste cobrindo o ato",
                        }
                    ],
                    "proximo": "ops verificar repositorio:platafirma-harness --regua gabarito:cobertura",
                },
            },
        )
    if modo == "pre-autorizacao-negada":
        return _recusar(
            4,
            {
                "codigo": "pre-autorizacao-negada",
                "onde": f"ops despachar:{slug}",
                "recebido": "ops promover",
                "regra": "4420.r19: pre-autorizacao negou passo antes do passo zero",
                "cura": "solicite concessao de acesso para todos os passos do pipeline",
                "proximo": "acesso decidir ops promover",
            },
        )
    sys.stdout.write(json.dumps({"ok": True, "execucao_id": f"exec-{slug}", "verbo": pedido.get("verbo_entrada")}) + "\\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
"""


def _criar_core_despacho_falso(tmp_path: Path) -> Path:
    core_dir = tmp_path / "core_falso"
    pkg = core_dir / "porta" / "despachar"
    pkg.mkdir(parents=True, exist_ok=True)
    gravar_texto_atomico(core_dir / "porta" / "__init__.py", "")
    gravar_texto_atomico(pkg / "__init__.py", "")
    gravar_texto_atomico(pkg / "entrada.py", _CODIGO_ENTRADA_CORE_PROVA)
    return core_dir


def _compilar_esteira_isolada(tmp_path: Path, slug: str) -> tuple[Path, Path]:
    cfg = _config_esteira_ops(slug)
    arvore = _montar_arvore_pipeline(tmp_path, slug, cfg)
    pipelines_gerar.compilar_pipelines(
        arvore=arvore,
        sha="87debb60",
        consultar_fichario=lambda: (
            "fornada-4500",
            {slug: {"chave": f"pipeline:{slug}"}},
            {
                slug: {
                    "chave": f"configuracao:{slug}",
                    "dados": {"caminho": f"registro/pipelines/fontes/{slug}.yaml"},
                }
            },
        ),
    )
    artefato = arvore / "registro" / "pipelines" / f"{slug}.yaml"
    assert artefato.is_file()
    return arvore, _criar_core_despacho_falso(tmp_path)


def _preparar_release_isolada(tmp_path: Path) -> dict[str, str]:
    rel_raiz = tmp_path / "opt"
    inst_dir = tmp_path / "srv"
    sha_dir = rel_raiz / "platafirma-harness" / "87debb6020cd3a35ad76304d0916468ee29ccd10"
    sha_dir.mkdir(parents=True)
    gravar_texto_atomico(sha_dir / "README.md", "linha 1\nlinha 2\n")
    (rel_raiz / "platafirma-harness" / "current").symlink_to(sha_dir)
    gravar_texto_atomico(
        inst_dir / "var" / "release" / "platafirma-harness",
        "no_ar_desde=2026-11-28T23:36:11Z\n",
    )
    familias_json = tmp_path / "familias.json"
    gravar_texto_atomico(
        familias_json,
        json.dumps({"platafirma-harness": "https://example.invalid/h.git"}),
    )
    return {
        "PF_RELEASE_RAIZ": str(rel_raiz),
        "PLATAFIRMA_INSTANCIA": str(inst_dir),
        "PLATAFIRMA_FAMILIAS": str(familias_json),
    }


def _preparar_oplog_execucao(tmp_path: Path) -> Path:
    oplog_dir = tmp_path / "oplog"
    oplog_dir.mkdir()
    gravar_texto_atomico(
        oplog_dir / "ops-2026-11-28.jsonl",
        json.dumps(
            {
                "evento": "execucao",
                "execucao_id": "exec-ops-4500",
                "verbo_entrada": "ops",
                "pipeline": "esteira",
                "sujeito": "sujeito-dono",
                "estado": "concluido",
                "exit_code": 0,
                "fases": [],
            }
        )
        + "\n",
    )
    return oplog_dir


def test_fronteira_ajuda_e_declaracao_ops(tmp_path: Path) -> None:
    """Confere cabeçalho, registro em porta.yaml, ops.yaml, degrau 1, degrau 2 e recusas de uso."""
    assert BIN_OPS.is_file()
    cab = BIN_OPS.read_text(encoding="utf-8")
    assert "# capacidade: operacao" in cab
    assert "# dono: ti" in cab
    assert "# atos:" in cab

    porta = yaml.safe_load((HARNESS_ROOT / "registro" / "porta.yaml").read_text(encoding="utf-8"))
    ops_desc = porta["verbos"]["ops"]["descricao"]
    assert "despachar (escrita, operacao)" in ops_desc
    assert "verificar (leitura, operacao)" in ops_desc
    assert "verificar (escrita" not in ops_desc

    ops_yaml = yaml.safe_load((HARNESS_ROOT / "registro" / "verbos" / "ops.yaml").read_text(encoding="utf-8"))
    op_verificar = next(op for op in ops_yaml["operacoes"] if op["nome"] == "verificar")
    assert op_verificar["escrita"] is False
    assert op_verificar["ato_catalogo"] == "verificar"

    res_comp = compilar_ajuda(
        arvore=HARNESS_ROOT,
        sha="ensaio-ops-4500",
        saida_dir=tmp_path / "ajuda",
        ensaio=True,
        consultar_fichario=lambda: DadosFicharioAjuda(fornada="f-ops", verbos={}, atos={}, gatilhos={}),
    )
    assert "ops" in res_comp.verbos_compilados

    r_h1 = _rodar_ops("--help")
    assert r_h1.returncode == SAIDA_OK
    assert "erro" not in r_h1.stderr.lower()
    assert len(r_h1.stdout.encode("utf-8")) < TETO_VERBO_BYTES
    assert "ops —" in r_h1.stdout

    espec, _, _ = carregar_especificacao_fontes("ops", HARNESS_ROOT)
    for ato in espec.atos:
        r_ato = _rodar_ops(ato.nome, "--help")
        assert r_ato.returncode == SAIDA_OK, f"ops {ato.nome} --help falhou: {r_ato.stderr}"
        assert len(r_ato.stdout.encode("utf-8")) < TETO_ATO_BYTES
        assert f"uso: ops {ato.nome}" in r_ato.stdout

    r_desconhecido = _rodar_ops("ato-inexistente-4500")
    assert r_desconhecido.returncode == SAIDA_USO
    assert r_desconhecido.stdout == ""
    assert _ultima_recusa(r_desconhecido.stderr)["codigo"] == "ato-desconhecido"

    r_flag = _rodar_ops("ler", "--flag-inexistente-4500")
    assert r_flag.returncode == SAIDA_USO
    assert r_flag.stdout == ""
    erro_flag = _ultima_recusa(r_flag.stderr)
    assert erro_flag["codigo"] == "flag-desconhecida"
    assert erro_flag["proximo"] == "ops ler --help"


def test_leitura_arvore_da_release_e_fichario_e_execucao(tmp_path: Path) -> None:
    """Confere `ops listar/ler arvore-da-release`, `ops ler fichario` e `ops ler execucao`."""
    env = _preparar_release_isolada(tmp_path)

    r_list = _rodar_ops("listar", "arvore-da-release", "release", "--json", env_extra=env)
    assert r_list.returncode == SAIDA_OK, r_list.stderr
    dados_list = json.loads(r_list.stdout)
    assert dados_list["total"] == 1
    assert dados_list["releases"][0]["familia"] == "platafirma-harness"
    assert dados_list["releases"][0]["no_ar_desde"] == "2026-11-28T23:36:11Z"

    r_ler_rel = _rodar_ops("ler", "arvore-da-release", "release:harness", "--json", env_extra=env)
    assert r_ler_rel.returncode == SAIDA_OK, r_ler_rel.stderr
    assert json.loads(r_ler_rel.stdout)["sha"].startswith("87debb6")

    r_ler_arq = _rodar_ops("ler", "arvore-da-release", "platafirma-harness", "README.md", "--linhas", "1-1", env_extra=env)
    assert r_ler_arq.returncode == SAIDA_OK, r_ler_arq.stderr
    assert "linha 1" in r_ler_arq.stdout
    assert "linha 2" not in r_ler_arq.stdout

    r_escape = _rodar_ops("ler", "arvore-da-release", "platafirma-harness", "../segredo", env_extra=env)
    assert r_escape.returncode == SAIDA_NEGADA
    assert _ultima_recusa(r_escape.stderr)["codigo"] == "caminho-fora-da-raiz"

    r_ausente = _rodar_ops("ler", "fichario", "pipeline", "nao-existe-4500")
    assert r_ausente.returncode == SAIDA_INEXISTENTE
    assert _ultima_recusa(r_ausente.stderr)["codigo"] == "artefato-ausente"

    oplog_dir = _preparar_oplog_execucao(tmp_path)
    r_exec = _rodar_ops(
        "ler",
        "execucao",
        "exec-ops-4500",
        "--json",
        env_extra={"PF_OPLOG_DIR": str(oplog_dir), "PF_SUJEITO": "sujeito-dono"},
    )
    assert r_exec.returncode == SAIDA_OK, r_exec.stderr
    assert json.loads(r_exec.stdout)["execucao_id"] == "exec-ops-4500"

    # Política 0007 (#4560 t6): execução operacional é legível por outro sujeito da casa.
    r_outro = _rodar_ops(
        "ler",
        "execucao",
        "exec-ops-4500",
        "--json",
        env_extra={"PF_OPLOG_DIR": str(oplog_dir), "PF_SUJEITO": "outro-sujeito"},
    )
    assert r_outro.returncode == SAIDA_OK, r_outro.stderr


def test_configuracao_sem_reacao_saida_3_recusada_antes_do_artefato_e_despachar_sai_1(tmp_path: Path) -> None:
    """4420.r7: saída 3 sem reação impede geração do artefato e `ops despachar` sai 1 (`artefato-ausente`)."""
    cfg = copy.deepcopy(_config_esteira_ops("sem-reacao-3"))
    cfg["instrucoes"][0]["em_saida"].pop("3")
    arvore = _montar_arvore_pipeline(tmp_path, "sem-reacao-3", cfg)

    with pytest.raises(pipelines_gerar.ErroCompilacaoPipeline) as exc:
        pipelines_gerar.compilar_pipelines(
            arvore=arvore,
            sha="87debb60",
            consultar_fichario=lambda: (
                "fornada-4500",
                {"sem-reacao-3": {"chave": "pipeline:sem-reacao-3"}},
                {
                    "sem-reacao-3": {
                        "chave": "configuracao:sem-reacao-3",
                        "dados": {"caminho": "registro/pipelines/fontes/sem-reacao-3.yaml"},
                    }
                },
            ),
        )
    assert any("em_saida" in e.formatar() for e in exc.value.erros)
    assert not (arvore / "registro" / "pipelines" / "sem-reacao-3.yaml").exists()

    core_dir = _criar_core_despacho_falso(tmp_path)
    r = _despachar_pipeline_prova(arvore, core_dir, "sem-reacao-3")
    assert r.returncode == SAIDA_INEXISTENTE
    assert _ultima_recusa(r.stderr)["codigo"] == "artefato-ausente"


def test_ops_despachar_guarda_muda_sai_3_com_guarda_indisponivel(tmp_path: Path) -> None:
    """4420.r20: serviço de guarda mudo para com saída 3, `guarda-indisponivel` e nada conta como conforme."""
    arvore, core_dir = _compilar_esteira_isolada(tmp_path, "esteira-muda")
    r = _despachar_pipeline_prova(arvore, core_dir, "esteira-muda", modo="guarda-muda", como_json=True)
    assert r.returncode == SAIDA_DEPENDENCIA, (r.stdout, r.stderr)
    erro = _ultima_recusa(r.stderr)
    assert erro["codigo"] == "guarda-indisponivel"
    assert erro["parada"]["conforme"] == []


def test_ops_despachar_guarda_recusa_sai_2_com_bloco_parada_completo(tmp_path: Path) -> None:
    """4420.r19: guarda `nao` devolve saída 2, `guarda-recusou`, bloco `parada` e `proximo`."""
    arvore, core_dir = _compilar_esteira_isolada(tmp_path, "esteira-recusa")
    r = _despachar_pipeline_prova(arvore, core_dir, "esteira-recusa", modo="guarda-recusa", como_json=True)
    assert r.returncode == SAIDA_USO, (r.stdout, r.stderr)
    erro = _ultima_recusa(r.stderr)
    assert erro["codigo"] == "guarda-recusou"
    assert erro["proximo"]
    parada = erro["parada"]
    assert parada["fase"] == "guarda"
    assert parada["passo"]["id"] == "preparar-arvore"
    assert parada["guarda"]["id"] == "guarda-sincronizacao"
    assert parada["apontamentos"]
    assert parada["proximo"]


def test_ops_despachar_preautorizacao_negada_sai_4_antes_do_passo_zero(tmp_path: Path) -> None:
    """Pré-autorização negada para qualquer passo barra antes do passo zero com saída 4."""
    arvore, core_dir = _compilar_esteira_isolada(tmp_path, "esteira-negada")
    r = _despachar_pipeline_prova(arvore, core_dir, "esteira-negada", modo="pre-autorizacao-negada")
    assert r.returncode == SAIDA_NEGADA, (r.stdout, r.stderr)
    assert _ultima_recusa(r.stderr)["codigo"] == "pre-autorizacao-negada"


def _criar_ambiente_verificador_memoria(chamadas: list[int]) -> AmbienteVerificacao:
    class _FicharioMemoria:
        def ler_regua(self, chave: str) -> ReguaFicha | None:
            if chave == "gabarito:antipadroes-de-codigo":
                return ReguaFicha(
                    chave=chave,
                    forma="gabarito",
                    sobre=("repositorio",),
                    garantido_por=SERVICO_LINT,
                )
            return None

        def regua_padrao(self, _classe: str) -> str | None:
            return None

        def ler_alvo(self, chave: str) -> AlvoVerificado | None:
            if chave == "repositorio:platafirma-harness":
                return AlvoVerificado(
                    chave=chave,
                    classe="repositorio",
                    slug="platafirma-harness",
                    raiz=HARNESS_ROOT,
                )
            return None

        def linhagem_compativel(self, classe_alvo: str, sobre: Any) -> bool:
            return classe_alvo in sobre

    def _exec_lint(_reguas: Any, alvos_lint: Any, **_kw: Any) -> list[VereditoLint]:
        chamadas.append(1)
        alvo = alvos_lint[0]
        if len(chamadas) == 1:
            return [
                VereditoLint(
                    alvo=alvo.chave,
                    resultado="sim",
                    constatacao="conforme",
                    modo="enquadrou",
                    apontamentos=(),
                    nao_julgados=(),
                    motor=SERVICO_LINT,
                    versao_servico="1",
                )
            ]
        return [
            VereditoLint(
                alvo=alvo.chave,
                resultado="nao",
                constatacao="divergente",
                modo="enquadrou",
                apontamentos=(
                    Apontamento(
                        item="ANT-1",
                        alvo=alvo.chave,
                        lugar="bin/ops:1",
                        exigencia="gabarito:antipadroes-de-codigo",
                        severidade="bloqueante",
                        cura="ajuste o ponto apontado",
                    ),
                ),
                nao_julgados=(),
                motor=SERVICO_LINT,
                versao_servico="1",
            )
        ]

    vista = VistaVerificar(
        verbos_aceitam=frozenset({"ops"}),
        alcance_por_verbo={"ops": frozenset({"repositorio", "componente"})},
    )
    return AmbienteVerificacao(
        vista=vista,
        fichario=_FicharioMemoria(),
        executor_lint=_exec_lint,
    )


def test_ops_verificar_saida_0_com_veredito_no_corpo_sem_cache() -> None:
    """4420.r20: `ops verificar` devolve saída 0 com veredito no corpo, sem cache e em modo leitura."""
    chamadas: list[int] = []
    amb = _criar_ambiente_verificador_memoria(chamadas)

    out1, err1 = io.StringIO(), io.StringIO()
    rc1 = executar_verificador(
        "ops",
        ["repositorio:platafirma-harness", "--regua", "gabarito:antipadroes-de-codigo", "--json"],
        ambiente=amb,
        stdout=out1,
        stderr=err1,
    )
    assert rc1 == SAIDA_OK, err1.getvalue()
    assert err1.getvalue() == ""
    assert json.loads(out1.getvalue())["veredito"]["resultado"] == "sim"

    out2, err2 = io.StringIO(), io.StringIO()
    rc2 = executar_verificador(
        "ops",
        ["repositorio:platafirma-harness", "--regua", "gabarito:antipadroes-de-codigo", "--json"],
        ambiente=amb,
        stdout=out2,
        stderr=err2,
    )
    assert rc2 == SAIDA_OK, err2.getvalue()
    assert err2.getvalue() == ""
    assert json.loads(out2.getvalue())["veredito"]["resultado"] == "nao"
    assert len(chamadas) == 2, "ops verificar não pode usar cache interno"

    r_cli_err = _rodar_ops("verificar", "--flag-inexistente-4500")
    assert r_cli_err.returncode == SAIDA_USO
    assert _ultima_recusa(r_cli_err.stderr)["codigo"] == "flag-invalida"


@pytest.mark.parametrize(
    ("bin_nome", "args", "proximo_prefixo"),
    [
        ("release", ("promover", "platafirma-harness"), "ops promover"),
        ("infra", ("up", "core"), "ops subir"),
    ],
)
def test_variantes_release_promover_e_infra_up_saem_2_apontando_ops(
    bin_nome: str,
    args: tuple[str, ...],
    proximo_prefixo: str,
) -> None:
    """Variantes `release promover` e `infra up` saem 2 apontando `ops promover` e `ops subir`."""
    res = _rodar_bin(HARNESS_ROOT / "bin" / bin_nome, *args)
    assert res.returncode == SAIDA_USO, (res.stdout, res.stderr)
    erro = _ultima_recusa(res.stderr)
    assert erro["codigo"] == "variante-em-escrita"
    assert erro["proximo"].startswith(proximo_prefixo), erro
    assert erro["cura"].endswith(FRASE_GATILHO), erro


def test_recusa_1_e_2_fecha_a_cura_com_a_frase_de_gatilho() -> None:
    """O envelope comum fecha a cura da recusa 1 e 2 com a frase, sem repeti-la, e deixa a 0, a 3, a 4 e a 5 como vieram."""
    for saida in (1, 2):
        rec = RecusaComum(saida, "codigo-teste", cura="use a forma certa.")
        assert rec.cura == f"use a forma certa — {FRASE_GATILHO}"
        assert rec.campos()["cura"] == rec.cura
        assert RecusaComum(saida, "codigo-teste").cura == FRASE_GATILHO
        ja_fechada = f"faça y; {FRASE_GATILHO}"
        assert RecusaComum(saida, "codigo-teste", cura=ja_fechada).cura == ja_fechada
    for saida in (0, 3, 4, 5):
        assert RecusaComum(saida, "codigo-teste", cura="restabeleça o serviço.").cura == "restabeleça o serviço."


@pytest.mark.parametrize("saida", [1, 2, 3, 4, 5])
def test_ops_recusar_fecha_com_a_frase_so_a_saida_1_e_2(saida: int) -> None:
    """`ops_recusar` fecha a cura da saída 1 e 2 com a frase e deixa a 3, a 4 e a 5 como vieram."""
    comum = HARNESS_ROOT / "bin" / "_ops" / "_comum.sh"
    res = subprocess.run(
        ["bash", "-c", f'. "{comum}"; ops_recusar {saida} codigo-teste onde recebido regra "faça isto." "ops ler --help"'],
        capture_output=True,
        text=True,
        env=_env_variante(com_porta=False),
        timeout=20,
        check=False,
    )
    assert res.returncode == saida, res.stderr
    erro = _ultima_recusa(res.stderr)
    esperada = f"faça isto — {FRASE_GATILHO}" if saida in (1, 2) else "faça isto."
    assert erro["cura"] == esperada, erro
    assert erro["proximo"] == "ops ler --help"


def test_ops_ato_desconhecido_sai_2_com_a_frase_de_gatilho() -> None:
    """O ato que não existe no ops sai 2, e a cura termina na frase."""
    res = _rodar_bin(BIN_OPS, "promovr")
    assert res.returncode == SAIDA_USO, (res.stdout, res.stderr)
    erro = _ultima_recusa(res.stderr)
    assert erro["codigo"] == "ato-desconhecido"
    assert erro["cura"].endswith(FRASE_GATILHO), erro


def test_ops_subir_ajuda_e_recusas_na_borda_dt_1587() -> None:
    """`ops subir` documenta `--desenvolvimento` e recusa na saída 2 revisão ausente ou flag desconhecida."""
    ajuda = _rodar_ops("subir", "--help")
    assert ajuda.returncode == SAIDA_OK, ajuda.stderr
    assert "--desenvolvimento" in ajuda.stdout
    assert "--manter" in ajuda.stdout

    sem_rev = _rodar_ops("subir", "instancia", "stack:core", "--desenvolvimento")
    assert sem_rev.returncode == SAIDA_USO, (sem_rev.stdout, sem_rev.stderr)
    assert _ultima_recusa(sem_rev.stderr)["codigo"] == "forma-invalida"

    flag_antes = _rodar_ops("subir", "instancia", "--flag-desconhecida-1587", "stack:core")
    assert flag_antes.returncode == SAIDA_USO, (flag_antes.stdout, flag_antes.stderr)
    assert _ultima_recusa(flag_antes.stderr)["codigo"] == "flag-desconhecida"

    flag_dev = _rodar_ops("subir", "instancia", "stack:core", "--desenvolvimento", "abc1234", "--flag-desconhecida-1587")
    assert flag_dev.returncode == SAIDA_USO, (flag_dev.stdout, flag_dev.stderr)
    assert _ultima_recusa(flag_dev.stderr)["codigo"] == "flag-desconhecida"

    so_manter = _rodar_ops("subir", "instancia", "stack:core", "--manter")
    assert so_manter.returncode == SAIDA_USO, (so_manter.stdout, so_manter.stderr)
    assert _ultima_recusa(so_manter.stderr)["codigo"] == "forma-invalida"


@pytest.mark.parametrize("rc_esperado", [0, 4, 5])
def test_ops_subir_desenvolvimento_delega_subir_dev_e_propaga_saida_dt_1587(
    tmp_path: Path,
    rc_esperado: int,
) -> None:
    """`ops subir instancia stack:<slug> --desenvolvimento <rev>` chama `stack subir-dev` e propaga 0, 4 ou 5."""
    log_chamada = tmp_path / "chamada.txt"
    ajudante = tmp_path / "stack-fake"
    ajudante.write_text(
        f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" > \"{log_chamada}\"\nexit {rc_esperado}\n",
        encoding="utf-8",
    )
    ajudante.chmod(0o755)
    subir_sh = HARNESS_ROOT / "bin" / "_ops" / "subir.sh"
    script = (
        f'AQUI="{HARNESS_ROOT / "bin"}"; '
        f'PF_SUJEITO="engenharia"; '
        f'. "{HARNESS_ROOT / "bin" / "_ajuda.sh"}"; '
        f'. "{subir_sh}"; '
        f'STACK_AJUDANTE="{ajudante}"; '
        'ops_ato_subir instancia stack:core --desenvolvimento abc1234 --manter'
    )
    res = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=_env_variante(com_porta=False),
        timeout=20,
        check=False,
    )
    assert res.returncode == rc_esperado, (res.stdout, res.stderr)
    assert log_chamada.read_text(encoding="utf-8").strip() == "subir-dev core abc1234 --manter"


def test_ops_subir_duplo_hifen_repassa_extras_para_compose_dt_1587(tmp_path: Path) -> None:
    """No modo normal, `--` separa opções do verbo de argumentos explícitos do compose."""
    log_chamada = tmp_path / "chamada.txt"
    ajudante = tmp_path / "stack-fake"
    ajudante.write_text(
        f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" > \"{log_chamada}\"\nexit 0\n",
        encoding="utf-8",
    )
    ajudante.chmod(0o755)
    subir_sh = HARNESS_ROOT / "bin" / "_ops" / "subir.sh"
    script = (
        f'AQUI="{HARNESS_ROOT / "bin"}"; '
        f'PF_SUJEITO="engenharia"; '
        f'. "{HARNESS_ROOT / "bin" / "_ajuda.sh"}"; '
        f'. "{subir_sh}"; '
        f'STACK_AJUDANTE="{ajudante}"; '
        'ops_ato_subir instancia stack:core -- --no-recreate'
    )
    res = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=_env_variante(com_porta=False),
        timeout=20,
        check=False,
    )
    assert res.returncode == SAIDA_OK, (res.stdout, res.stderr)
    assert log_chamada.read_text(encoding="utf-8").strip() == "compose core up --no-recreate"
