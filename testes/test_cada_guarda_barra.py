# sobre: motor:harness:suite-de-testes
"""Bateria «cada guarda barra»: prova que as cinco guardas barram e cumprem o comportamento esperado (#4502.t3)."""
from __future__ import annotations

import io
import sys
import time
from datetime import date
from pathlib import Path
from typing import Any

import pytest

HARNESS_ROOT = Path(__file__).resolve().parents[1]
LIB_DIR = HARNESS_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

from analise import Falha as FalhaUnidade  # noqa: E402
from cliente_io.recusa import Recusa  # noqa: E402
from suite.admissao import OlariaIndisponivelErro  # noqa: E402
from suite.coletor import LinhaBalde, estado_quarentena_caso  # noqa: E402
from suite.esteira import DubleExecutorIsolado  # noqa: E402
from suite.executor import (  # noqa: E402
    ErroExecutorTestes,
    OpcoesExecucaoTeste,
    VereditoTeste,
    julgar_ficha,
)
from suite.motor import ErroLaudoSuite, julgar_laudo  # noqa: E402
from suite.padroes import resolver_paciencia, resolver_prazo_caso  # noqa: E402
from verificador.agregador import agregar_vereditos  # noqa: E402
from verificador.executores.gabarito import executar_gabarito  # noqa: E402
from verificador.tipos import (  # noqa: E402
    SERVICO_LINT,
    VERSAO_CONTRATO,
    AlvoVerificado,
    AmbienteVerificacao,
    Apontamento,
    MarcaCatraca,
    ReguaCasada,
    ReguaFicha,
    VereditoItem,
)

GUARDAS: tuple[str, ...] = ("admissao", "sincronizacao", "subida", "release", "promocao")


class _GravadorMemoria:
    def __init__(self) -> None:
        self.registros: list[tuple[str, dict[str, Any], str, int]] = []

    def gravar(self, chave: str, valor: dict[str, Any], *, sujeito: str, expiracao_s: int = 14400) -> None:
        self.registros.append((chave, dict(valor), sujeito, expiracao_s))


def _criar_arvore_teste(raiz: Path, rel: str, componente: str, funcoes: list[str]) -> Path:
    arq = raiz / rel
    arq.parent.mkdir(parents=True, exist_ok=True)
    linhas = [f"# componente: {componente}", ""]
    for fn in funcoes:
        linhas.extend([f"def {fn}():", "    assert True", ""])
    arq.write_text("\n".join(linhas), encoding="utf-8")
    return arq


def _guarda_aprova_veredito(
    resultado: str,
    *,
    marca_catraca: MarcaCatraca | None = None,
    hoje: date = date(2026, 11, 29),
) -> bool:
    if resultado == "sim":
        return True
    if resultado == "nao-sei" and marca_catraca is not None:
        return date.fromisoformat(marca_catraca.data_fim) >= hoje
    return False


def _validar_contrato_json(payload: dict[str, Any]) -> None:
    versao = payload.get("versao_contrato")
    if versao != VERSAO_CONTRATO:
        raise Recusa(
            2,
            "contrato-desconhecido",
            onde="json",
            recebido=str(versao),
            regra="ato:verificar §contrato --json",
            cura=f"esperada versão de contrato {VERSAO_CONTRATO}",
        )


@pytest.mark.parametrize("guarda", GUARDAS)
def test_cada_guarda_barra_no_divergente(guarda: str, tmp_path: Path) -> None:
    grav = _GravadorMemoria()
    paciencia = resolver_paciencia(guarda)
    prazo_caso = resolver_prazo_caso(guarda)

    if guarda in ("admissao", "release"):
        alvo_arq = tmp_path / "mod.py"
        alvo_arq.write_text("x = 1\n", encoding="utf-8")
        regua = ReguaCasada(
            forma="gabarito",
            servico=SERVICO_LINT,
            reguas=(ReguaFicha(chave=f"gabarito:{guarda}", forma="gabarito", garantido_por=SERVICO_LINT),),
        )
        alvo = AlvoVerificado(chave="componente:alvo", classe="componente", slug="alvo", raiz=tmp_path, caminho="mod.py")

        def _lint_divergente(*_args, **_kwargs):
            return (
                VereditoItem(
                    alvo="componente:alvo",
                    resultado="nao",
                    constatacao="divergente",
                    apontamentos=(
                        Apontamento(
                            item="regra-guarda",
                            alvo="componente:alvo",
                            lugar="mod.py",
                            exigencia=f"falha simulada na guarda {guarda}",
                            severidade="bloqueante",
                            cura="corrigir desvio",
                        ),
                    ),
                    quesito=f"gabarito:{guarda}",
                    motor=SERVICO_LINT,
                    metodo="deterministico",
                    reutilizavel=True,
                ),
            )

        amb = AmbienteVerificacao(executor_lint=_lint_divergente, gravador_contexto=grav)
        itens = executar_gabarito(regua, (alvo,), amb)
        emitido = agregar_vereditos(regua, (alvo,), itens, amb)
        assert emitido.resultado == "nao"
        assert emitido.constatacao == "divergente"
        assert _guarda_aprova_veredito(emitido.resultado, marca_catraca=emitido.marca_catraca) is False
        return

    _criar_arvore_teste(tmp_path, "tests/test_g.py", "componente:g", ["test_falha"])
    duble = DubleExecutorIsolado({"tests/test_g.py::test_falha": False})
    opcoes = OpcoesExecucaoTeste(
        alvo="componente:g",
        executor_isolado=duble,
        prazo_s=max(60.0, (paciencia or 60.0) + 60.0),
        prazo_caso_s=prazo_caso,
        gravador_contexto=grav,
    )
    laudo = julgar_laudo(["teste:g"], tmp_path, opcoes=opcoes, paciencia_s=paciencia)
    assert laudo.resultado == "nao"
    assert laudo.constatacao == "divergente"
    assert _guarda_aprova_veredito(laudo.resultado, marca_catraca=laudo.marca_catraca) is False


@pytest.mark.parametrize("guarda", GUARDAS)
def test_cada_guarda_barra_no_inconclusivo_fora_da_catraca(guarda: str, tmp_path: Path) -> None:
    hoje = date(2026, 11, 29)
    _criar_arvore_teste(tmp_path, "tests/test_vazio.py", "componente:vazio", [])
    veredito = julgar_ficha(
        "teste:vazio",
        tmp_path,
        opcoes=OpcoesExecucaoTeste(
            alvo=f"componente:{guarda}",
            executor_isolado=DubleExecutorIsolado(),
            gravador_contexto=_GravadorMemoria(),
        ),
    )
    assert veredito.resultado == "nao-sei"
    assert _guarda_aprova_veredito(veredito.resultado, marca_catraca=None, hoje=hoje) is False

    catraca_vencida = MarcaCatraca(itens=("sem-ficha",), data_fim="2026-11-01")
    assert _guarda_aprova_veredito("nao-sei", marca_catraca=catraca_vencida, hoje=hoje) is False

    catraca_vigente = MarcaCatraca(itens=("sem-ficha",), data_fim="2026-12-31")
    assert _guarda_aprova_veredito("nao-sei", marca_catraca=catraca_vigente, hoje=hoje) is True


@pytest.mark.parametrize("guarda", GUARDAS)
@pytest.mark.parametrize("saida_esperada", [1, 2, 3, 4, 5])
def test_cada_guarda_barra_nas_saidas_1_a_5(guarda: str, saida_esperada: int, tmp_path: Path) -> None:
    _criar_arvore_teste(tmp_path, "tests/test_s.py", "componente:s", ["test_ok"])

    if saida_esperada == 1:
        with pytest.raises(ErroLaudoSuite) as exc:
            julgar_laudo(
                ["teste:inexistente"],
                tmp_path,
                opcoes=OpcoesExecucaoTeste(alvo=guarda, executor_isolado=DubleExecutorIsolado()),
            )
        assert exc.value.saida == 1
    elif saida_esperada == 2:
        with pytest.raises(ErroLaudoSuite) as exc:
            julgar_laudo(
                ["teste:s"],
                tmp_path,
                opcoes=OpcoesExecucaoTeste(alvo=guarda, prazo_s=10.0, executor_isolado=DubleExecutorIsolado()),
                paciencia_s=10.0,
            )
        assert exc.value.saida == 2
    elif saida_esperada == 3:
        def _falha_amb(_a: Path, _ids: list[str]):
            raise FalhaUnidade(3, "ambiente-nao-construiu")

        with pytest.raises(ErroLaudoSuite) as exc:
            julgar_laudo(
                ["teste:s"],
                tmp_path,
                opcoes=OpcoesExecucaoTeste(alvo=guarda, executor_isolado=_falha_amb),
            )
        assert exc.value.saida == 3
    elif saida_esperada == 4:
        regua = ReguaCasada(
            forma="gabarito",
            servico=SERVICO_LINT,
            reguas=(ReguaFicha(chave="gabarito:admissao", forma="gabarito", garantido_por=SERVICO_LINT),),
        )
        alvo = AlvoVerificado(chave=f"componente:{guarda}", classe="componente", slug=guarda, raiz=tmp_path)

        def _recusa_permissao(*_args, **_kwargs):
            raise Recusa(4, "sem-permissao", onde=guarda, recebido=guarda, regra="acesso", cura="conceder")

        with pytest.raises(Recusa) as exc_rec:
            executar_gabarito(regua, (alvo,), AmbienteVerificacao(executor_lint=_recusa_permissao))
        assert exc_rec.value.saida == 4
    elif saida_esperada == 5:
        duble_sem_coleta = DubleExecutorIsolado(
            lambda _a, _ids: {
                "tests/test_s.py::test_ok": {
                    "aprovado": False,
                    "parada": "nao-coletado",
                    "duracao_s": 0.0,
                    "saida": "coleta falhou",
                }
            }
        )
        with pytest.raises(ErroLaudoSuite) as exc:
            julgar_laudo(
                ["teste:s"],
                tmp_path,
                opcoes=OpcoesExecucaoTeste(alvo=guarda, executor_isolado=duble_sem_coleta),
            )
        assert exc.value.saida == 5


@pytest.mark.parametrize("guarda", GUARDAS)
@pytest.mark.parametrize("versao_invalida", [0, 2, 99, None, "1"])
def test_cada_guarda_barra_contrato_json_versao_desconhecida(guarda: str, versao_invalida: Any) -> None:
    payload = {"versao_contrato": versao_invalida, "guarda": guarda, "veredito": {"resultado": "sim"}}
    with pytest.raises(Recusa) as exc:
        _validar_contrato_json(payload)
    assert exc.value.saida == 2
    assert exc.value.codigo == "contrato-desconhecido"


def test_cena_recusa_declarada_pela_regra_da_sim(tmp_path: Path) -> None:
    _criar_arvore_teste(tmp_path, "tests/test_regra.py", "componente:regra", ["test_recusa_caminho_relativo"])
    duble = DubleExecutorIsolado(
        lambda _a, _ids: {
            "tests/test_regra.py::test_recusa_caminho_relativo": {
                "aprovado": True,
                "parada": "concluiu",
                "duracao_s": 0.01,
                "saida": "",
            }
        }
    )
    veredito = julgar_ficha(
        "teste:regra",
        tmp_path,
        opcoes=OpcoesExecucaoTeste(alvo="componente:regra", executor_isolado=duble, gravador_contexto=_GravadorMemoria()),
    )
    assert veredito.resultado == "sim"
    assert veredito.constatacao == "conforme"


def test_cena_prazo_do_caso_estourado_com_exigido_de_pe_da_nao_com_tempo(tmp_path: Path) -> None:
    _criar_arvore_teste(tmp_path, "tests/test_t.py", "componente:t", ["test_lento"])
    duble = DubleExecutorIsolado(
        lambda _a, _ids: {
            "tests/test_t.py::test_lento": {
                "aprovado": False,
                "parada": "estourou-prazo",
                "duracao_s": 1.42,
                "saida": "estourou prazo de 1.000s",
            }
        }
    )
    veredito = julgar_ficha(
        "teste:t",
        tmp_path,
        opcoes=OpcoesExecucaoTeste(
            alvo="componente:t",
            executor_isolado=duble,
            prazo_caso_s=1.0,
            sonda_entidade=lambda _: True,
            gravador_contexto=_GravadorMemoria(),
        ),
    )
    assert veredito.resultado == "nao"
    assert veredito.constatacao == "divergente"
    assert "1.420s" in veredito.apontamentos[0].exigencia


def test_cena_quatro_causas_fechadas_sem_veredito_e_so_elas(tmp_path: Path) -> None:
    _criar_arvore_teste(tmp_path, "tests/test_q.py", "componente:q", ["test_a"])

    with pytest.raises(ErroExecutorTestes) as e1:
        julgar_ficha(
            "teste:q",
            tmp_path,
            opcoes=OpcoesExecucaoTeste(executor_isolado=lambda _a, _i: (_ for _ in ()).throw(FalhaUnidade(3, "venv"))),
        )
    assert (e1.value.saida, e1.value.codigo) == (3, "ambiente-nao-construiu")

    with pytest.raises(ErroExecutorTestes) as e2:
        julgar_ficha(
            "teste:q",
            tmp_path,
            opcoes=OpcoesExecucaoTeste(
                executor_isolado=lambda _a, _i: (_ for _ in ()).throw(OlariaIndisponivelErro("fora"))
            ),
        )
    assert (e2.value.saida, e2.value.codigo) == (3, "catalogo-fora")

    # Erro fora das quatro causas vira não com a saída no apontamento
    v_nao = julgar_ficha(
        "teste:q",
        tmp_path,
        opcoes=OpcoesExecucaoTeste(
            executor_isolado=lambda _a, _i: (_ for _ in ()).throw(OSError("disco cheio")),
            gravador_contexto=_GravadorMemoria(),
            stderr=io.StringIO(),
        ),
    )
    assert v_nao.resultado == "nao"
    assert "OSError: disco cheio" in v_nao.apontamentos[0].cura


def test_cena_paciencia_sincronizacao_esgotada_da_nao_com_mais_lentos_fora_do_cache(tmp_path: Path) -> None:
    def jurado(chave: str, _raiz: Path, *, opcoes: OpcoesExecucaoTeste) -> VereditoTeste:
        time.sleep(0.05)
        return VereditoTeste(
            alvo="componente:sync",
            quesito=chave,
            resultado="sim",
            constatacao="conforme",
            modo="enquadrou",
            apontamentos=(),
            motor="servico:harness:executor-de-testes",
            versao_servico="v1",
            duracoes_casos=((f"{chave}::test_pesado", 4.5), (f"{chave}::test_leve", 0.1)),
        )

    laudo = julgar_laudo(
        ["teste:a", "teste:b"],
        tmp_path,
        opcoes=OpcoesExecucaoTeste(alvo="componente:sync", prazo_s=5.0),
        jurado_fn=jurado,
        paciencia_s=0.04,
    )
    assert laudo.resultado == "nao"
    assert laudo.paciencia_esgotada is True
    assert laudo.reutilizavel is False
    assert laudo.motivo_sem_reuso == "nao-por-paciencia"
    assert laudo.casos_mais_lentos[0] == ("teste:a::test_pesado", 4.5)


def test_cena_chave_repetida_metodo_deterministico_marcada_para_reuso(tmp_path: Path) -> None:
    _criar_arvore_teste(tmp_path, "tests/test_det.py", "componente:det", ["test_ok"])
    duble = DubleExecutorIsolado({"tests/test_det.py::test_ok": True})
    opcoes = OpcoesExecucaoTeste(
        alvo="componente:det",
        versao_alvo="tree-abc123",
        versao_ficha="1",
        ambiente="casa/harness",
        executor_isolado=duble,
        gravador_contexto=_GravadorMemoria(),
    )
    v1 = julgar_ficha("teste:det", tmp_path, opcoes=opcoes)
    v2 = julgar_ficha("teste:det", tmp_path, opcoes=opcoes)

    assert v1.chave == v2.chave
    assert v1.metodo == "deterministico"
    assert v1.reutilizavel is True
    assert v2.reutilizavel is True


def test_cena_paciencia_do_compromisso_vence_padrao_da_casa() -> None:
    assert resolver_paciencia("sincronizacao") == 300.0
    assert resolver_paciencia("sincronizacao", {"paciencia": {"sincronizacao": 1800}}) == 1800.0


def test_cena_quarentena_expirada_volta_a_barrar(tmp_path: Path) -> None:
    _criar_arvore_teste(tmp_path, "tests/test_q2.py", "componente:q2", ["test_flaky"])
    abertas = [LinhaBalde(numero=1, idade_dias=31, stack="harness", texto="errático: tests/test_q2.py::test_flaky")]
    assert estado_quarentena_caso("tests/test_q2.py::test_flaky", abertas) == "vencida"

    veredito = julgar_ficha(
        "teste:q2",
        tmp_path,
        opcoes=OpcoesExecucaoTeste(
            alvo="componente:q2",
            executor_isolado=DubleExecutorIsolado({"tests/test_q2.py::test_flaky": False}),
            abertas_quarentena=abertas,
            gravador_contexto=_GravadorMemoria(),
        ),
    )
    assert veredito.resultado == "nao"
    assert veredito.casos_quarentena == 0
