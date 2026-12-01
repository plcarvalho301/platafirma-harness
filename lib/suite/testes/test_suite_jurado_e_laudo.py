# componente: componente:suite
# verifica: ato:verificar
"""Contrato do executor de testes (jurado) e da suíte de testes (motor) — card #4454."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

LIB_DIR = Path(__file__).resolve().parents[2]
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

from suite import (  # noqa: E402
    ErroExecutorTestes,
    ErroLaudoSuite,
    OpcoesExecucaoTeste,
    julgar_ficha,
    julgar_laudo,
)
from suite.coletor import LinhaBalde  # noqa: E402
from suite.esteira import DubleExecutorIsolado  # noqa: E402


def _criar_arquivo_teste(raiz: Path, rel: str, componente: str, verifica: str | None, funcoes: list[str]) -> Path:
    arq = raiz / rel
    arq.parent.mkdir(parents=True, exist_ok=True)
    linhas = [f"# componente: {componente}"]
    if verifica:
        linhas.append(f"# verifica: {verifica}")
    linhas.append("")
    for fn in funcoes:
        linhas.append(f"def {fn}():")
        linhas.append("    assert True")
        linhas.append("")
    arq.write_text("\n".join(linhas), encoding="utf-8")
    return arq


def test_ficha_verde_retorna_sim_conforme(tmp_path: Path):
    _criar_arquivo_teste(tmp_path, "tests/test_alfa.py", "componente:alfa", None, ["test_ok_1", "test_ok_2"])
    duble = DubleExecutorIsolado(
        {
            "tests/test_alfa.py::test_ok_1": True,
            "tests/test_alfa.py::test_ok_2": True,
        }
    )

    veredito = julgar_ficha(
        "teste:alfa",
        tmp_path,
        opcoes=OpcoesExecucaoTeste(alvo="componente:alfa", executor_isolado=duble),
    )

    assert veredito.resultado == "sim"
    assert veredito.constatacao == "conforme"
    assert veredito.modo == "enquadrou"
    assert veredito.motor == "servico:harness:executor-de-testes"
    assert veredito.apontamentos == ()
    assert veredito.casos_total == 2
    assert len(duble.chamadas) == 1


def test_ficha_vermelha_retorna_nao_divergente_com_apontamento(tmp_path: Path):
    _criar_arquivo_teste(tmp_path, "tests/test_beta.py", "componente:beta", None, ["test_bom", "test_quebrado"])

    def exec_fn(_arvore: Path, ids: list[str]):
        return {
            cid: (
                {"aprovado": True, "saida": ""}
                if cid.endswith("test_bom")
                else {"aprovado": False, "saida": "AssertionError: valor esperado 1, obtido 2"}
            )
            for cid in ids
        }

    veredito = julgar_ficha(
        "teste:beta",
        tmp_path,
        opcoes=OpcoesExecucaoTeste(alvo="componente:beta", executor_isolado=exec_fn),
    )

    assert veredito.resultado == "nao"
    assert veredito.constatacao == "divergente"
    assert len(veredito.apontamentos) == 1
    ap = veredito.apontamentos[0]
    assert ap.item == "test_quebrado"
    assert ap.lugar == "tests/test_beta.py"
    assert ap.severidade == "bloqueante"
    assert "AssertionError" in ap.cura


def test_ficha_sem_caso_retorna_nao_sei_inconclusivo(tmp_path: Path):
    _criar_arquivo_teste(tmp_path, "tests/test_vazio.py", "componente:vazio", None, [])

    veredito = julgar_ficha(
        "teste:vazio",
        tmp_path,
        opcoes=OpcoesExecucaoTeste(alvo="componente:vazio", executor_isolado=DubleExecutorIsolado()),
    )

    assert veredito.resultado == "nao-sei"
    assert veredito.constatacao == "inconclusivo"
    assert veredito.casos_total == 0


def test_ficha_ausente_sem_confirmacao_levanta_saida_1(tmp_path: Path):
    with pytest.raises(ErroExecutorTestes) as exc_info:
        julgar_ficha(
            "teste:fantasma",
            tmp_path,
            opcoes=OpcoesExecucaoTeste(executor_isolado=DubleExecutorIsolado()),
        )

    assert exc_info.value.saida == 1
    assert exc_info.value.codigo == "regua-inexistente"


def test_caso_em_quarentena_ativa_nao_conta_para_divergente(tmp_path: Path):
    _criar_arquivo_teste(
        tmp_path,
        "tests/test_gama.py",
        "componente:gama",
        None,
        ["test_verde", "test_erratico"],
    )
    duble = DubleExecutorIsolado(
        {
            "tests/test_gama.py::test_verde": True,
            "tests/test_gama.py::test_erratico": False,
        }
    )
    quarentena = [
        LinhaBalde(
            numero=1,
            idade_dias=5,
            stack="harness",
            texto="errático: tests/test_gama.py::test_erratico",
        )
    ]

    veredito = julgar_ficha(
        "teste:gama",
        tmp_path,
        opcoes=OpcoesExecucaoTeste(
            alvo="componente:gama",
            executor_isolado=duble,
            abertas_quarentena=quarentena,
        ),
    )

    assert veredito.resultado == "sim"
    assert veredito.constatacao == "conforme"
    assert veredito.casos_quarentena == 1
    assert veredito.apontamentos == ()


def test_laudo_de_duas_fichas_combina_vereditos_e_preserva_individuais(tmp_path: Path):
    _criar_arquivo_teste(tmp_path, "tests/test_f1.py", "componente:delta", None, ["test_a"])
    _criar_arquivo_teste(tmp_path, "tests/test_f2.py", "componente:delta", "politica:0011", ["test_b"])
    duble = DubleExecutorIsolado(
        {
            "tests/test_f1.py::test_a": True,
            "tests/test_f2.py::test_b": False,
        }
    )

    laudo = julgar_laudo(
        ["teste:delta", "teste:delta--politica-0011"],
        tmp_path,
        opcoes=OpcoesExecucaoTeste(alvo="componente:delta", executor_isolado=duble),
    )

    assert laudo.motor == "motor:harness:suite-de-testes"
    assert laudo.resultado == "nao"
    assert laudo.constatacao == "divergente"
    assert len(laudo.vereditos) == 2
    assert laudo.vereditos[0].resultado == "sim"
    assert laudo.vereditos[1].resultado == "nao"


def test_laudo_falha_na_segunda_ficha_preserva_primeira_parcial(tmp_path: Path):
    _criar_arquivo_teste(tmp_path, "tests/test_ok.py", "componente:eps", None, ["test_ok"])
    duble = DubleExecutorIsolado({"tests/test_ok.py::test_ok": True})

    with pytest.raises(ErroLaudoSuite) as exc_info:
        julgar_laudo(
            ["teste:eps", "teste:inexistente"],
            tmp_path,
            opcoes=OpcoesExecucaoTeste(alvo="componente:eps", executor_isolado=duble),
        )

    assert exc_info.value.saida == 1
    assert exc_info.value.codigo == "regua-inexistente"
    assert len(exc_info.value.vereditos_parciais) == 1
    assert exc_info.value.vereditos_parciais[0].resultado == "sim"


class _GravadorMemoria:
    def __init__(self, *, falhar: bool = False) -> None:
        self.falhar = falhar
        self.registros: list[tuple[str, dict, str, int]] = []

    def gravar(self, chave: str, valor: dict, *, sujeito: str, expiracao_s: int = 14400) -> None:
        if self.falhar:
            raise RuntimeError("valkey fora do ar")
        self.registros.append((chave, dict(valor), sujeito, expiracao_s))


def test_executor_recusa_esperada_conclui_e_da_sim(tmp_path: Path):
    _criar_arquivo_teste(tmp_path, "tests/test_recusa.py", "componente:rec", None, ["test_recusa_caminho"])
    duble = DubleExecutorIsolado(
        lambda _a, _ids: {
            "tests/test_recusa.py::test_recusa_caminho": {
                "aprovado": True,
                "parada": "concluiu",
                "duracao_s": 0.02,
                "saida": "",
            }
        }
    )
    grav = _GravadorMemoria()
    veredito = julgar_ficha(
        "teste:rec",
        tmp_path,
        opcoes=OpcoesExecucaoTeste(
            alvo="componente:rec",
            executor_isolado=duble,
            gravador_contexto=grav,
            sujeito="engenharia",
            sessao="s1",
        ),
    )
    assert veredito.resultado == "sim"
    assert veredito.constatacao == "conforme"
    assert veredito.metodo == "deterministico"
    assert veredito.reutilizavel is True
    assert veredito.contexto == "gravado"
    assert len(grav.registros) == 1
    assert grav.registros[0][0] == f"veredito:{veredito.chave}"
    assert grav.registros[0][1]["metodo"] == "deterministico"


def test_executor_prazo_caso_estourado_da_nao_com_tempo(tmp_path: Path):
    _criar_arquivo_teste(tmp_path, "tests/test_lento.py", "componente:lento", None, ["test_devagar"])
    duble = DubleExecutorIsolado(
        lambda _a, _ids: {
            "tests/test_lento.py::test_devagar": {
                "aprovado": False,
                "parada": "estourou-prazo",
                "duracao_s": 1.25,
                "saida": "caso estourou o prazo",
            }
        }
    )
    veredito = julgar_ficha(
        "teste:lento",
        tmp_path,
        opcoes=OpcoesExecucaoTeste(
            alvo="componente:lento",
            executor_isolado=duble,
            gravador_contexto=_GravadorMemoria(),
        ),
    )
    assert veredito.resultado == "nao"
    assert veredito.constatacao == "divergente"
    assert len(veredito.apontamentos) == 1
    assert "1.250s" in veredito.apontamentos[0].exigencia
    assert veredito.apontamentos[0].duracao_s == pytest.approx(1.25)


def test_executor_pulou_e_erratico_dao_nao(tmp_path: Path):
    _criar_arquivo_teste(tmp_path, "tests/test_mix.py", "componente:mix", None, ["test_pulo", "test_flaky"])
    cont = {"n": 0}

    def exec_fn(_a: Path, ids: list[str]):
        out = {}
        for cid in ids:
            if cid.endswith("test_pulo"):
                out[cid] = {"aprovado": False, "parada": "pulou", "duracao_s": 0.01, "saida": "skip"}
            else:
                cont["n"] += 1
                ok = cont["n"] > 1
                out[cid] = {
                    "aprovado": ok,
                    "parada": "concluiu" if ok else "falhou",
                    "duracao_s": 0.02,
                    "saida": "" if ok else "falhou na 1a",
                }
        return out

    veredito = julgar_ficha(
        "teste:mix",
        tmp_path,
        opcoes=OpcoesExecucaoTeste(
            alvo="componente:mix",
            executor_isolado=exec_fn,
            gravador_contexto=_GravadorMemoria(),
        ),
    )
    assert veredito.resultado == "nao"
    exigs = {ap.item: ap.exigencia for ap in veredito.apontamentos}
    assert "pulou" in exigs["test_pulo"]
    assert "errático medido" in exigs["test_flaky"]


def test_executor_quatro_causas_fechadas_sem_veredito(tmp_path: Path):
    from analise import Falha as FalhaUnidade
    from suite.admissao import OlariaIndisponivelErro

    _criar_arquivo_teste(tmp_path, "tests/test_c.py", "componente:causa", None, ["test_um"])

    # 1. ambiente-nao-construiu (3)
    def falha_env(_a: Path, _ids: list[str]):
        raise FalhaUnidade(3, "ambiente-nao-construiu: venv falhou")

    with pytest.raises(ErroExecutorTestes) as exc_env:
        julgar_ficha("teste:causa", tmp_path, opcoes=OpcoesExecucaoTeste(executor_isolado=falha_env))
    assert exc_env.value.saida == 3
    assert exc_env.value.codigo == "ambiente-nao-construiu"

    # 2. catalogo-fora (3)
    def falha_cat(_a: Path, _ids: list[str]):
        raise OlariaIndisponivelErro("olaria fora")

    with pytest.raises(ErroExecutorTestes) as exc_cat:
        julgar_ficha("teste:causa", tmp_path, opcoes=OpcoesExecucaoTeste(executor_isolado=falha_cat))
    assert exc_cat.value.saida == 3
    assert exc_cat.value.codigo == "catalogo-fora"

    # 3. coleta-falhou (5)
    duble_coleta = DubleExecutorIsolado(
        lambda _a, _ids: {
            "tests/test_c.py::test_um": {
                "aprovado": False,
                "parada": "nao-coletado",
                "duracao_s": 0.0,
                "saida": "erro de sintaxe",
            }
        }
    )
    with pytest.raises(ErroExecutorTestes) as exc_col:
        julgar_ficha("teste:causa", tmp_path, opcoes=OpcoesExecucaoTeste(executor_isolado=duble_coleta))
    assert exc_col.value.saida == 5
    assert exc_col.value.codigo == "coleta-falhou"

    # 4. exige-faltou (5)
    arq_ex = tmp_path / "tests" / "test_ex.py"
    arq_ex.write_text(
        "# componente: componente:exigido\n"
        "import pytest\n"
        "@pytest.mark.exige('servico:banco')\n"
        "def test_com_exige():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    with pytest.raises(ErroExecutorTestes) as exc_ex:
        julgar_ficha(
            "teste:exigido",
            tmp_path,
            opcoes=OpcoesExecucaoTeste(
                executor_isolado=DubleExecutorIsolado(),
                sonda_entidade=lambda _chave: False,
            ),
        )
    assert exc_ex.value.saida == 5
    assert exc_ex.value.codigo == "exige-faltou"


def test_executor_erro_fora_das_quatro_causas_da_nao(tmp_path: Path):
    _criar_arquivo_teste(tmp_path, "tests/test_err.py", "componente:err", None, ["test_boom"])

    def falha_generica(_a: Path, _ids: list[str]):
        raise RuntimeError("erro inesperado no caso")

    veredito = julgar_ficha(
        "teste:err",
        tmp_path,
        opcoes=OpcoesExecucaoTeste(
            alvo="componente:err",
            executor_isolado=falha_generica,
            gravador_contexto=_GravadorMemoria(),
        ),
    )
    assert veredito.resultado == "nao"
    assert veredito.constatacao == "divergente"
    assert "RuntimeError: erro inesperado no caso" in veredito.apontamentos[0].cura


def test_executor_gravador_que_falha_nao_muda_veredito(tmp_path: Path):
    import io

    _criar_arquivo_teste(tmp_path, "tests/test_ctx.py", "componente:ctx", None, ["test_ok"])
    buf = io.StringIO()
    veredito = julgar_ficha(
        "teste:ctx",
        tmp_path,
        opcoes=OpcoesExecucaoTeste(
            alvo="componente:ctx",
            executor_isolado=DubleExecutorIsolado({"tests/test_ctx.py::test_ok": True}),
            gravador_contexto=_GravadorMemoria(falhar=True),
            stderr=buf,
        ),
    )
    assert veredito.resultado == "sim"
    assert veredito.constatacao == "conforme"
    assert veredito.contexto == "nao-gravado"
    assert "contexto nao-gravado" in buf.getvalue()


def test_dt1596_projeto_do_caso_consulta_registro_venvs_para_teste_fora_da_pasta_do_lock(tmp_path: Path):
    """Caso fora do subdiretório do lock (ex.: ontologia/tests em conhecimento) resolve o projeto pelo registro."""
    import json

    from suite.esteira import projeto_do_caso

    arvore = tmp_path / "pf-verif-a3c789a8-tmp"
    (arvore / "ontologia" / "tests").mkdir(parents=True)
    (arvore / "ontologia" / "tests" / "test_olaria_leitura.py").write_text("def test_ok(): pass\n", encoding="utf-8")
    (arvore / "rag").mkdir(parents=True)
    (arvore / "rag" / "pyproject.toml").write_text("[project]\nname = 'rag'\n", encoding="utf-8")
    (arvore / "rag" / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (arvore / "conversor").mkdir(parents=True)
    (arvore / "conversor" / "pyproject.toml").write_text("[project]\nname = 'conv'\n", encoding="utf-8")
    (arvore / "conversor" / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (arvore / "conversor" / "tests").mkdir(parents=True)
    (arvore / "conversor" / "tests" / "test_c.py").write_text("def test_c(): pass\n", encoding="utf-8")

    venvs = tmp_path / "venvs.json"
    venvs.write_text(
        json.dumps(
            {
                "repositorios": {
                    "platafirma-conhecimento": {"esteira": "codigo", "stack": "rag"},
                    "platafirma-harness": {"esteira": "codigo", "stack": "verbos"},
                },
                "rag": {"familia": "platafirma-conhecimento", "lock": "rag/uv.lock", "teste": "rag"},
                "conversor": {"familia": "platafirma-conhecimento", "lock": "conversor/uv.lock", "teste": "conversor"},
                "harness": {"familia": "platafirma-harness", "lock": "venvs/harness/uv.lock", "teste": "controle"},
                "verbos": {"familia": "platafirma-harness", "venv": "harness"},
                "acervo": {
                    "familia": "platafirma-harness",
                    "lock": "venvs/acervo/uv.lock",
                    "teste": "testes",
                    "testes": ["test_acervo_*.py"],
                },
            }
        ),
        encoding="utf-8",
    )

    # 1. Caso fora da pasta do lock resolve para rag/ via stack padrão do repositório no registro.
    assert (
        projeto_do_caso(
            arvore,
            "ontologia/tests/test_olaria_leitura.py::test_ok",
            repositorio="platafirma-conhecimento",
            caminho_venvs=venvs,
        )
        == (arvore / "rag").resolve()
    )
    # 2. Subprojeto local mais próximo continua vencendo (conversor/tests -> conversor/).
    assert (
        projeto_do_caso(
            arvore,
            "conversor/tests/test_c.py::test_c",
            repositorio="platafirma-conhecimento",
            caminho_venvs=venvs,
        )
        == (arvore / "conversor").resolve()
    )

    # 3. Globs em `testes` filtram a stack: test_acervo_* vai para venvs/acervo, outros caem na stack padrão.
    arv_h = tmp_path / "pf-verif-harness-tmp"
    for sub in ("testes", "venvs/harness", "venvs/acervo"):
        (arv_h / sub).mkdir(parents=True)
    for nome in ("harness", "acervo"):
        (arv_h / "venvs" / nome / "pyproject.toml").write_text(f"[project]\nname = '{nome}'\n", encoding="utf-8")
        (arv_h / "venvs" / nome / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    assert (
        projeto_do_caso(
            arv_h,
            "testes/test_acervo_x.py::test_1",
            repositorio="platafirma-harness",
            caminho_venvs=venvs,
        )
        == (arv_h / "venvs" / "acervo").resolve()
    )
    assert (
        projeto_do_caso(
            arv_h,
            "testes/test_verbo_ops.py::test_1",
            repositorio="platafirma-harness",
            caminho_venvs=venvs,
        )
        == (arv_h / "venvs" / "harness").resolve()
    )


def test_dt1596_verificador_e_executor_propagam_repositorio_ao_executor_isolado(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """executar_teste propaga repositorio do alvo ao OpcoesExecucaoTeste e ao ExecutorIsoladoUnidade."""
    from suite.executor import _resolver_executor_isolado
    from verificador.executores.teste import _repositorio_do_alvo, executar_teste
    from verificador.tipos import (
        SERVICO_EXECUTOR_TESTES,
        AlvoVerificado,
        AmbienteVerificacao,
        ReguaCasada,
        ReguaFicha,
    )

    alvo_repo = AlvoVerificado(
        chave="repositorio:platafirma-conhecimento",
        classe="repositorio",
        slug="platafirma-conhecimento",
        versao="a3c789a8",
        raiz=tmp_path,
        familia="platafirma-conhecimento",
    )
    alvo_rel = AlvoVerificado(
        chave="release:rag:a3c789a8",
        classe="release",
        slug="rag:a3c789a8",
        versao="a3c789a8",
        raiz=tmp_path,
        familia="platafirma-conhecimento",
    )
    assert _repositorio_do_alvo(alvo_repo) == "platafirma-conhecimento"
    assert _repositorio_do_alvo(alvo_rel) == "platafirma-conhecimento"

    capturado: dict[str, object] = {}

    def _fake_julgar(chave_ficha: str, arvore: Path, *, opcoes: OpcoesExecucaoTeste):
        capturado["repositorio"] = opcoes.repositorio
        capturado["alvo"] = opcoes.alvo
        monkeypatch.setattr("suite.executor.isolamento_disponivel_no_host", lambda: True)
        exec_real = _resolver_executor_isolado(opcoes, ())
        capturado["exec_repositorio"] = getattr(exec_real, "repositorio", None)
        from suite.executor import VereditoTeste

        return VereditoTeste(
            alvo=opcoes.alvo,
            quesito=chave_ficha,
            resultado="sim",
            constatacao="conforme",
            modo="enquadrou",
            apontamentos=(),
            motor=SERVICO_EXECUTOR_TESTES,
            versao_servico="teste",
        )

    monkeypatch.setattr("verificador.executores.teste.julgar_ficha", _fake_julgar)
    regua = ReguaCasada(
        forma="teste",
        servico=SERVICO_EXECUTOR_TESTES,
        reguas=(ReguaFicha(chave="teste:olaria", forma="teste", sobre=("repositorio",), versao="1"),),
    )
    itens = executar_teste(regua, (alvo_repo,), AmbienteVerificacao())
    assert len(itens) == 1 and itens[0].resultado == "sim"
    assert capturado["repositorio"] == "platafirma-conhecimento"
    assert capturado["exec_repositorio"] == "platafirma-conhecimento"


def test_dt1596_pytest_worker_fixa_rootdir_quando_lote_mistura_subprojetos(tmp_path: Path):
    """Lote com arquivos fora e dentro de subprojeto com pyproject.toml preserva nodeids relativos à raiz."""
    import json
    import os
    import subprocess

    from suite.esteira import _SCRIPT_PYTEST_WORKER

    arvore = tmp_path / "repo"
    (arvore / "ontologia" / "tests").mkdir(parents=True)
    (arvore / "ontologia" / "tests" / "test_fora.py").write_text(
        "def test_fora_ok():\n    assert True\n",
        encoding="utf-8",
    )
    (arvore / "rag" / "tests").mkdir(parents=True)
    (arvore / "rag" / "pyproject.toml").write_text("[project]\nname = 'rag'\n", encoding="utf-8")
    (arvore / "rag" / "tests" / "test_dentro.py").write_text(
        "def test_dentro_ok():\n    assert True\n",
        encoding="utf-8",
    )

    saida_dir = tmp_path / "saida"
    saida_dir.mkdir()
    worker = saida_dir / "_pytest_worker.py"
    worker.write_text(_SCRIPT_PYTEST_WORKER, encoding="utf-8")
    pedidos = [
        "ontologia/tests/test_fora.py::test_fora_ok",
        "rag/tests/test_dentro.py::test_dentro_ok",
    ]
    arq_lote = saida_dir / "casos.json"
    arq_lote.write_text(json.dumps(pedidos), encoding="utf-8")
    rel_lote = saida_dir / "res.json"

    env = dict(os.environ)
    env["ESTEIRA_LOTE_REL"] = str(rel_lote)
    env["ESTEIRA_BASETEMP"] = str(saida_dir / "pytest_tmp")
    proc = subprocess.run(
        [sys.executable, str(worker), str(arq_lote)],
        cwd=str(arvore),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    res = json.loads(rel_lote.read_text(encoding="utf-8"))
    for cid in pedidos:
        assert res[cid]["parada"] == "concluiu", f"{cid}: {res[cid]}"
        assert res[cid]["aprovado"] is True


def test_dt1622_resolver_venv_pytest_usa_stack_declarada_no_registro_para_requirements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Repositórios com requirements-teste.txt (ex.: rastreador) usam o venv da própria stack, não registros-*."""
    import json

    from suite.esteira import ExecutorIsoladoUnidade, _resolver_venv_pytest

    arvore = tmp_path / "pf-verif-rastreador-tmp"
    (arvore / "api" / "tests").mkdir(parents=True)
    (arvore / "api" / "requirements-teste.txt").write_text("pytest\npsycopg\n", encoding="utf-8")
    (arvore / "api" / "tests" / "test_rastreador_api.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )

    rel_raiz = tmp_path / "opt" / "current"
    pool = tmp_path / "opt" / "venv"
    for nome, hash_id in (("registros", "zzzz9999"), ("rastreador", "aaaa1111"), ("eventos", "bbbb2222")):
        vdir = pool / f"{nome}-{hash_id}"
        (vdir / "bin").mkdir(parents=True)
        (vdir / "bin" / "pytest").write_text("#!/bin/sh\n", encoding="utf-8")
        (vdir / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")
        (rel_raiz / "venv").mkdir(parents=True, exist_ok=True)
        (rel_raiz / "venv" / nome).symlink_to(vdir)

    venvs = tmp_path / "venvs.json"
    venvs.write_text(
        json.dumps(
            {
                "repositorios": {
                    "platafirma-rastreador": {"esteira": "codigo", "stack": "rastreador"},
                    "platafirma-core": {"esteira": "codigo"},
                },
                "rastreador": {
                    "familia": "platafirma-rastreador",
                    "lock": "api/requirements-teste.txt",
                    "teste": "api",
                },
                "registros": {
                    "familia": "platafirma-core",
                    "lock": "registros/requirements-teste.txt",
                    "teste": "registros",
                },
                "eventos": {
                    "familia": "platafirma-core",
                    "lock": "deploy/eventos/servico/requirements-teste.txt",
                    "teste": "deploy/eventos/servico",
                },
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.delenv("PF_ESTEIRA_VENV_PYTEST", raising=False)
    monkeypatch.setenv("PLATAFIRMA_RELEASE", str(rel_raiz))
    monkeypatch.setenv("PF_RELEASE_RAIZ", str(tmp_path / "opt"))

    escolhido = _resolver_venv_pytest(
        arvore,
        "api/tests/test_rastreador_api.py",
        repositorio="platafirma-rastreador",
        caminho_venvs=venvs,
    )
    assert escolhido == (pool / "rastreador-aaaa1111").resolve()

    # Multi-stack sem uv.lock: deploy/eventos/servico resolve eventos, não registros.
    assert (
        _resolver_venv_pytest(
            tmp_path / "core",
            "deploy/eventos/servico/tests/test_ev.py",
            repositorio="platafirma-core",
            caminho_venvs=venvs,
        )
        == (pool / "eventos-bbbb2222").resolve()
    )

    # ExecutorIsoladoUnidade propaga repositorio/caminho_venvs ao resolver venv sem uv.lock.
    chamados: list[tuple[Path, list[str]]] = []
    exec_iso = ExecutorIsoladoUnidade(repositorio="platafirma-rastreador", caminho_venvs=venvs)
    monkeypatch.setattr(
        exec_iso,
        "_executar_em_lotes",
        lambda _arv, ids, venv, *, usar_host: (
            chamados.append((venv, list(ids))) or {c: {"aprovado": True, "parada": "concluiu"} for c in ids}
        ),
    )
    res = exec_iso(arvore, ["api/tests/test_rastreador_api.py::test_ok"])
    assert res["api/tests/test_rastreador_api.py::test_ok"]["aprovado"] is True
    assert chamados == [((pool / "rastreador-aaaa1111").resolve(), ["api/tests/test_rastreador_api.py::test_ok"])]
