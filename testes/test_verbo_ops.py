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

import asyncio
import copy
import io
import json
import os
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


def _rodar_ops(
    *args: str,
    env_extra: dict[str, str] | None = None,
    stdin_texto: str = "",
) -> subprocess.CompletedProcess[str]:
    bin_py_dir = str(Path(sys.executable).parent)
    path_atual = os.environ.get("PATH", "")
    env = {
        **os.environ,
        "PATH": f"{bin_py_dir}:{path_atual}" if path_atual else bin_py_dir,
        "PF_HARNESS_DIR": str(HARNESS_ROOT),
        "PF_AJUDA_PYTHON": sys.executable,
        "PF_OPS_PYTHON": sys.executable,
    }
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [str(BIN_OPS), *args],
        input=stdin_texto,
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
        check=False,
    )


def _ultima_recusa(stderr: str) -> dict[str, Any]:
    linhas = [ln for ln in stderr.splitlines() if ln.strip()]
    assert linhas, f"stderr vazio numa recusa: {stderr!r}"
    envelope = json.loads(linhas[-1])
    assert isinstance(envelope, dict)
    erro = envelope["erro"] if isinstance(envelope.get("erro"), dict) else envelope
    for campo in CAMPOS_RECUSA:
        assert campo in erro, f"campo {campo!r} ausente em {erro!r}"
    return erro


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


def _importar_motor_core() -> Any:
    import raizes

    core_dir = raizes.release() / "core"
    if not (core_dir / "porta" / "despachar").is_dir():
        pytest.skip("platafirma-core release indisponível neste ambiente")
    if str(core_dir) not in sys.path:
        sys.path.insert(0, str(core_dir))
    from porta import despachar as mod_despachar

    return mod_despachar


def _compilar_e_preautorizar_esteira(tmp_path: Path, slug: str, decisao_acesso: Any = None) -> tuple[Any, Any, Any]:
    mod = _importar_motor_core()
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
    opcoes = mod.OpcoesLeituraArtefato(
        harness_dir=arvore,
        pipelines_dir=arvore / "registro" / "pipelines",
        esquema_path=arvore / "registro" / "esquemas" / "pipeline.schema.json",
        execucao_id=f"exec-{slug}",
    )
    artefato = mod.carregar_artefato_pipeline(slug, verbo_entrada="ops", opcoes=opcoes)
    registro = mod.carregar_registro_verbos(arvore / "registro" / "porta.yaml")
    ident = {
        "sujeito": "11111111-1111-1111-1111-111111111111",
        "cadeira": "engenharia",
        "sessao_id": "sessao-4500",
        "ordem_id": "o20261128T210000-4500",
        "exp": 2099999999,
    }
    ctx = mod.ContextoPreautorizacao(
        registro=registro,
        decisao_acesso=decisao_acesso or (lambda **_kw: None),
        ident=ident,
        execucao_id=f"exec-{slug}",
        opcoes_artefato=opcoes,
    )
    return mod, artefato, ctx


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

    r_outro = _rodar_ops(
        "ler",
        "execucao",
        "exec-ops-4500",
        "--json",
        env_extra={"PF_OPLOG_DIR": str(oplog_dir), "PF_SUJEITO": "outro-sujeito"},
    )
    assert r_outro.returncode == SAIDA_NEGADA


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

    r = _rodar_ops(
        "despachar",
        "pipeline",
        "sem-reacao-3",
        "--param",
        "repositorio=platafirma-harness",
        "--param",
        "card=4500",
        env_extra={"PF_HARNESS_DIR": str(arvore)},
    )
    assert r.returncode == SAIDA_INEXISTENTE
    assert _ultima_recusa(r.stderr)["codigo"] == "artefato-ausente"


def test_ops_despachar_guarda_muda_sai_3_com_guarda_indisponivel(tmp_path: Path) -> None:
    """4420.r20: serviço de guarda mudo para com saída 3, `guarda-indisponivel` e nada conta como conforme."""
    mod, artefato, ctx = _compilar_e_preautorizar_esteira(tmp_path, "esteira-muda")
    plano = mod.preautorizar_plano(
        artefato,
        ctx,
        parametros={"repositorio": "platafirma-harness", "card": "4500"},
    )
    passos_executados: list[str] = []

    async def _despachar_guarda_muda(pedido: Any) -> dict[str, Any]:
        passos_executados.append(f"{pedido.verbo}:{pedido.ato}")
        saidas = {
            "verificar": {"exit_code": 3, "stdout": "", "stderr": "servico de guarda sem resposta\n"},
        }
        return saidas.get(pedido.ato, {"exit_code": 0, "stdout": "ok\n", "stderr": ""})

    res = asyncio.run(
        mod.executar_plano_pipeline(
            plano,
            mod.OpcoesExecucaoPlano(
                pedido="ped-guarda-muda",
                execucao_id="exec-muda",
                instancia_dir=tmp_path / "inst-muda",
                despacho=_despachar_guarda_muda,
            ),
        )
    )
    assert res.exit_code == SAIDA_DEPENDENCIA
    assert res.envelope_erro is not None
    assert res.envelope_erro["erro"]["codigo"] == "guarda-indisponivel"
    assert "ops:promover" not in passos_executados


def test_ops_despachar_guarda_recusa_sai_2_com_bloco_parada_completo(tmp_path: Path) -> None:
    """4420.r19: guarda `nao` devolve saída 2, `guarda-recusou`, bloco `parada` e `proximo`."""
    mod, artefato, ctx = _compilar_e_preautorizar_esteira(tmp_path, "esteira-recusa")
    plano = mod.preautorizar_plano(
        artefato,
        ctx,
        parametros={"repositorio": "platafirma-harness", "card": "4500"},
    )
    veredito_json = json.dumps(
        {
            "versao_contrato": 1,
            "veredito": {
                "resultado": "nao",
                "constatacao": "divergente",
                "metodo": "deterministico",
                "quesito": "gabarito:cobertura",
                "chave": "repositorio:platafirma-harness@sha1|servico:harness:executor-de-testes@1|gabarito:cobertura@1|casa",
                "motor": "servico:harness:executor-de-testes",
            },
            "itens": [
                {
                    "alvo": "repositorio:platafirma-harness",
                    "resultado": "nao",
                    "constatacao": "divergente",
                    "apontamentos": [
                        {
                            "alvo": "repositorio:platafirma-harness",
                            "lugar": "bin/ops",
                            "exigencia": "gabarito:cobertura",
                            "severidade": "bloqueante",
                            "cura": "adicione teste cobrindo o ato",
                        }
                    ],
                }
            ],
            "apontamentos": [
                {
                    "alvo": "repositorio:platafirma-harness",
                    "lugar": "bin/ops",
                    "exigencia": "gabarito:cobertura",
                    "severidade": "bloqueante",
                    "cura": "adicione teste cobrindo o ato",
                }
            ],
        },
        ensure_ascii=False,
    )

    async def _despachar_guarda_recusa(pedido: Any) -> dict[str, Any]:
        saidas = {
            "verificar": {"exit_code": 0, "stdout": veredito_json + "\n", "stderr": ""},
        }
        return saidas.get(pedido.ato, {"exit_code": 0, "stdout": "ok\n", "stderr": ""})

    res = asyncio.run(
        mod.executar_plano_pipeline(
            plano,
            mod.OpcoesExecucaoPlano(
                pedido="ped-guarda-recusa",
                execucao_id="exec-recusa",
                instancia_dir=tmp_path / "inst-recusa",
                despacho=_despachar_guarda_recusa,
            ),
        )
    )
    assert res.exit_code == SAIDA_USO
    assert res.envelope_erro is not None
    erro = res.envelope_erro["erro"]
    assert erro["codigo"] == "guarda-recusou"
    assert erro["proximo"]
    parada = erro["parada"]
    assert parada["fase"] == "guarda"
    assert parada["passo"]["id"] == "preparar-arvore"
    assert parada["guarda"]["id"] == "guarda-sincronizacao"
    assert parada["apontamentos"]


def test_ops_despachar_preautorizacao_negada_sai_4_antes_do_passo_zero(tmp_path: Path) -> None:
    """Pré-autorização negada para qualquer passo barra antes do passo zero com saída 4."""
    mod, artefato, ctx = _compilar_e_preautorizar_esteira(
        tmp_path,
        "esteira-negada",
        decisao_acesso=lambda verbo, ato, **_kw: {"negado": True, "motivo": "negado pela politica"} if ato == "promover" else None,
    )
    with pytest.raises(mod.ErroDespachar) as exc_neg:
        mod.preautorizar_plano(
            artefato,
            ctx,
            parametros={"repositorio": "platafirma-harness", "card": "4500"},
        )
    assert exc_neg.value.saida == SAIDA_NEGADA
    assert exc_neg.value.erros[0].codigo == "pre-autorizacao-negada"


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
