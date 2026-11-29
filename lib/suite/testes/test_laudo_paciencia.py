# componente: componente:suite
"""Laudo da suíte: paciência da guarda, tempo máximo, herança de catraca e reuso (#4502.t4)."""
from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

LIB_DIR = Path(__file__).resolve().parents[2]
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

from suite.__main__ import main_laudo  # noqa: E402
from suite.executor import OpcoesExecucaoTeste, VereditoTeste  # noqa: E402
from suite.motor import ErroLaudoSuite, julgar_laudo  # noqa: E402
from suite.padroes import resolver_paciencia  # noqa: E402
from verificador.tipos import MarcaCatraca  # noqa: E402


def _criar_arquivo(raiz: Path, rel: str, componente: str, funcoes: list[str]) -> Path:
    arq = raiz / rel
    arq.parent.mkdir(parents=True, exist_ok=True)
    linhas = [f"# componente: {componente}", ""]
    for fn in funcoes:
        linhas.extend([f"def {fn}():", "    assert True", ""])
    arq.write_text("\n".join(linhas), encoding="utf-8")
    return arq


def _veredito_stub(
    chave: str,
    resultado: str,
    *,
    duracoes: tuple[tuple[str, float], ...] = (),
    reutilizavel: bool = True,
    motivo_sem_reuso: str = "",
    paciencia_esgotada: bool = False,
) -> VereditoTeste:
    const = {"sim": "conforme", "nao": "divergente", "nao-sei": "inconclusivo"}[resultado]
    return VereditoTeste(
        alvo="componente:alvo",
        quesito=chave,
        resultado=resultado,
        constatacao=const,
        modo="enquadrou",
        apontamentos=(),
        motor="servico:harness:executor-de-testes",
        versao_servico="abc1234",
        casos_total=len(duracoes),
        chave=f"componente:alvo@head|servico:harness:executor-de-testes@abc1234|{chave}@1|casa/harness",
        metodo="deterministico",
        reutilizavel=reutilizavel,
        motivo_sem_reuso=motivo_sem_reuso,
        paciencia_esgotada=paciencia_esgotada,
        duracoes_casos=duracoes,
    )


def test_laudo_paciencia_esgotada_da_nao_com_cinco_mais_lentos_e_fora_do_reuso(tmp_path: Path) -> None:
    def jurado(chave: str, _raiz: Path, *, opcoes: OpcoesExecucaoTeste) -> VereditoTeste:
        time.sleep(0.06)
        return _veredito_stub(
            chave,
            "sim",
            duracoes=(
                (f"{chave}::t1", 0.10),
                (f"{chave}::t2", 0.90),
                (f"{chave}::t3", 0.35),
                (f"{chave}::t4", 0.70),
                (f"{chave}::t5", 0.50),
                (f"{chave}::t6", 0.80),
            ),
        )

    laudo = julgar_laudo(
        ["teste:f1", "teste:f2"],
        tmp_path,
        opcoes=OpcoesExecucaoTeste(alvo="componente:alvo", prazo_s=5.0),
        jurado_fn=jurado,
        paciencia_s=0.05,
    )

    assert laudo.resultado == "nao"
    assert laudo.constatacao == "divergente"
    assert laudo.paciencia_esgotada is True
    assert laudo.reutilizavel is False
    assert laudo.motivo_sem_reuso == "nao-por-paciencia"
    assert len(laudo.vereditos) == 1
    assert len(laudo.casos_mais_lentos) == 5
    tempos = [dur for _, dur in laudo.casos_mais_lentos]
    assert tempos == sorted(tempos, reverse=True)
    assert laudo.casos_mais_lentos[0] == ("teste:f1::t2", 0.90)
    assert len(laudo.apontamentos) == 5


def test_laudo_usa_paciencia_do_compromisso_no_lugar_da_casa(tmp_path: Path) -> None:
    paciencia_recebida: list[float | None] = []

    def jurado(chave: str, _raiz: Path, *, opcoes: OpcoesExecucaoTeste) -> VereditoTeste:
        paciencia_recebida.append(opcoes.paciencia_restante_s)
        return _veredito_stub(chave, "sim")

    compromisso = {"paciencia": {"sincronizacao": 1800.0}}
    paciencia = resolver_paciencia("sincronizacao", compromisso)
    assert paciencia == 1800.0

    laudo = julgar_laudo(
        ["teste:sat1", "teste:sat2"],
        tmp_path,
        opcoes=OpcoesExecucaoTeste(alvo="servico:sat", prazo_s=2400.0),
        jurado_fn=jurado,
        paciencia_s=paciencia,
    )

    assert laudo.resultado == "sim"
    assert laudo.reutilizavel is True
    assert paciencia_recebida[0] is not None
    assert 1700.0 <= paciencia_recebida[0] <= 1800.0


def test_laudo_tempo_maximo_sai_5_com_parciais_e_paciencia_maior_que_prazo_sai_2(tmp_path: Path) -> None:
    with pytest.raises(ErroLaudoSuite) as exc_cfg:
        julgar_laudo(
            ["teste:a", "teste:b"],
            tmp_path,
            opcoes=OpcoesExecucaoTeste(prazo_s=10.0),
            paciencia_s=10.0,
        )
    assert exc_cfg.value.saida == 2
    assert exc_cfg.value.codigo == "regua-incompativel"

    def jurado_lento(chave: str, _raiz: Path, *, opcoes: OpcoesExecucaoTeste) -> VereditoTeste:
        time.sleep(0.08)
        return _veredito_stub(chave, "sim")

    with pytest.raises(ErroLaudoSuite) as exc_timeout:
        julgar_laudo(
            ["teste:a", "teste:b"],
            tmp_path,
            opcoes=OpcoesExecucaoTeste(prazo_s=0.05),
            jurado_fn=jurado_lento,
        )
    assert exc_timeout.value.saida == 5
    assert exc_timeout.value.codigo == "tempo-esgotado"
    assert len(exc_timeout.value.vereditos_parciais) == 1
    assert exc_timeout.value.vereditos_parciais[0].quesito == "teste:a"


@dataclass(frozen=True)
class _VereditoComCatraca:
    alvo: str
    quesito: str
    resultado: str
    constatacao: str
    marca_catraca: MarcaCatraca | None
    reutilizavel: bool = True
    motivo_sem_reuso: str = ""
    paciencia_esgotada: bool = False
    duracoes_casos: tuple[tuple[str, float], ...] = ()
    apontamentos: tuple = ()


def test_laudo_herda_catraca_com_data_mais_proxima_so_quando_todos_nao_sei_a_carregam(tmp_path: Path) -> None:
    catraca_1 = MarcaCatraca(itens=("cobertura-inicial",), data_fim="2026-12-31")
    catraca_2 = MarcaCatraca(itens=("sem-ficha",), data_fim="2026-12-15")

    mapa_todos = {
        "g1": _VereditoComCatraca("alvo", "g1", "nao-sei", "inconclusivo", catraca_1),
        "g2": _VereditoComCatraca("alvo", "g2", "nao-sei", "inconclusivo", catraca_2),
    }
    laudo_com = julgar_laudo(
        ["g1", "g2"],
        tmp_path,
        opcoes=OpcoesExecucaoTeste(alvo="alvo", prazo_s=30.0),
        jurado_fn=lambda ch, _r, *, opcoes: mapa_todos[ch],
    )
    assert laudo_com.resultado == "nao-sei"
    assert laudo_com.marca_catraca is not None
    assert laudo_com.marca_catraca.data_fim == "2026-12-15"
    assert laudo_com.marca_catraca.itens == ("cobertura-inicial", "sem-ficha")

    mapa_parcial = {
        "g1": _VereditoComCatraca("alvo", "g1", "nao-sei", "inconclusivo", catraca_1),
        "g2": _VereditoComCatraca("alvo", "g2", "nao-sei", "inconclusivo", None),
    }
    laudo_sem = julgar_laudo(
        ["g1", "g2"],
        tmp_path,
        opcoes=OpcoesExecucaoTeste(alvo="alvo", prazo_s=30.0),
        jurado_fn=lambda ch, _r, *, opcoes: mapa_parcial[ch],
    )
    assert laudo_sem.resultado == "nao-sei"
    assert laudo_sem.marca_catraca is None


def test_laudo_cli_paciencia_invalida_sai_2_e_valida_publica_campos(tmp_path: Path, capsys, monkeypatch) -> None:
    _criar_arquivo(tmp_path, "tests/test_a.py", "componente:cli", ["test_ok"])
    duble_cfg = tmp_path / "duble.json"
    duble_cfg.write_text(json.dumps({"casos": {"tests/test_a.py::test_ok": True}}), encoding="utf-8")
    monkeypatch.setenv("PF_SUITE_DUBLE_JSON", str(duble_cfg))

    rc_bad = main_laudo(
        ["teste:cli", "--arvore", str(tmp_path), "--paciencia", "-5", "--json"]
    )
    assert rc_bad == 2
    assert "-5" in capsys.readouterr().err

    rc_nan = main_laudo(
        ["teste:cli", "--arvore", str(tmp_path), "--paciencia", "abc", "--json"]
    )
    assert rc_nan == 2
    assert "abc" in capsys.readouterr().err

    rc_ok = main_laudo(
        ["teste:cli", "--arvore", str(tmp_path), "--prazo", "60", "--paciencia", "30", "--json"]
    )
    assert rc_ok == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["resultado"] == "sim"
    assert payload["reutilizavel"] is True
    assert payload["paciencia_esgotada"] is False
    assert payload["vereditos"][0]["metodo"] == "deterministico"
