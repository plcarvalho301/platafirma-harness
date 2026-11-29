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
