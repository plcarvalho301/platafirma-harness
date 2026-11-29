# sobre: stack:harness
"""Teste de composição da stack harness: lint, executor e suíte embarcados no mesmo processo (#4502.t3)."""
from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

HARNESS_ROOT = Path(__file__).resolve().parents[1]
LIB_DIR = HARNESS_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

from suite.esteira import DubleExecutorIsolado  # noqa: E402
from suite.executor import OpcoesExecucaoTeste  # noqa: E402
from suite.motor import julgar_laudo  # noqa: E402
from verificador.agregador import agregar_vereditos  # noqa: E402
from verificador.executores.gabarito import _importar_servico_lint, executar_gabarito  # noqa: E402
from verificador.executores.teste import _traduzir_veredito_teste, executar_teste  # noqa: E402
from verificador.tipos import (  # noqa: E402
    MOTOR_SUITE_TESTES,
    SERVICO_EXECUTOR_TESTES,
    SERVICO_LINT,
    VERSAO_CONTRATO,
    AlvoVerificado,
    AmbienteVerificacao,
    ReguaCasada,
    ReguaFicha,
    VereditoEmitido,
)


class _GravadorMemoria:
    def __init__(self) -> None:
        self.registros: list[tuple[str, dict[str, Any], str, int]] = []

    def gravar(
        self,
        chave: str,
        valor: dict[str, Any],
        *,
        sujeito: str,
        expiracao_s: int = 14400,
    ) -> None:
        self.registros.append((chave, dict(valor), sujeito, expiracao_s))


class _DelegadorSuiteEmProcesso:
    """Delega várias fichas à suíte de testes no mesmo processo, compartilhando o gravador."""

    def __init__(self, ambiente: AmbienteVerificacao) -> None:
        self._ambiente = ambiente

    def despachar_suite(
        self,
        chaves_fichas: Sequence[str],
        arvore: Path,
        *,
        alvo: str,
        prazo_s: float,
    ) -> VereditoEmitido:
        laudo = julgar_laudo(
            chaves_fichas,
            arvore,
            opcoes=OpcoesExecucaoTeste(
                alvo=alvo,
                executor_isolado=self._ambiente.executor_isolado,
                prazo_s=prazo_s,
                ficha_confirmada=True,
                versao_alvo="arvore-comp",
                versao_ficha="1",
                gravador_contexto=self._ambiente.gravador_contexto,
                sujeito=self._ambiente.sujeito,
                sessao=self._ambiente.sessao,
                ambiente=self._ambiente.ambiente_chave,
            ),
        )
        itens = tuple(_traduzir_veredito_teste(v, versao_regua="1") for v in laudo.vereditos)
        return VereditoEmitido(
            versao_contrato=VERSAO_CONTRATO,
            resultado=laudo.resultado,
            constatacao=laudo.constatacao,
            modo="enquadrou",
            quesito=tuple(chaves_fichas),
            chave=itens[0].chave if itens else "",
            motor=MOTOR_SUITE_TESTES,
            itens=itens,
            apontamentos=tuple(a for it in itens for a in it.apontamentos),
            marca_catraca=laudo.marca_catraca,
        )


def test_composicao_harness_lint_executor_e_suite_no_mesmo_processo(tmp_path: Path) -> None:
    # Árvore de fixtura com código limpo + duas fichas de teste
    (tmp_path / "app.py").write_text(
        '"""Módulo limpo de fixtura."""\n'
        "from __future__ import annotations\n\n"
        "def somar(a: int, b: int) -> int:\n"
        "    return a + b\n",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text(
        "# componente: componente:comp-a\n"
        "def test_a_ok():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "test_b.py").write_text(
        "# componente: componente:comp-b\n"
        "def test_b_ok():\n"
        "    assert True\n",
        encoding="utf-8",
    )

    grav = _GravadorMemoria()
    duble = DubleExecutorIsolado(
        {
            "tests/test_a.py::test_a_ok": True,
            "tests/test_b.py::test_b_ok": True,
        }
    )

    amb_base = AmbienteVerificacao(
        executor_isolado=duble,
        gravador_contexto=grav,
        sujeito="engenharia",
        sessao="sessao-comp",
        host="casa",
        stack="harness",
    )
    servico_lint = _importar_servico_lint()

    def _lint_embarcado(chaves, alvos_lint, *, prazo_s: float = 60.0):
        return servico_lint.julgar(
            chaves,
            alvos_lint,
            prazo_s=prazo_s,
            ambiente="casa/harness",
            listas_reguas={"antipadroes-de-codigo": {"titulo": "Antipadrões", "revisao": "rev1", "criterios": []}},
            executor_detector=lambda _c, _s, _a: ([], "rev1"),
            gravador_contexto=grav,
            sujeito="engenharia",
            sessao="sessao-comp",
        )

    amb = AmbienteVerificacao(
        executor_lint=_lint_embarcado,
        executor_isolado=duble,
        delegador_suite=_DelegadorSuiteEmProcesso(amb_base),
        gravador_contexto=grav,
        sujeito="engenharia",
        sessao="sessao-comp",
        host="casa",
        stack="harness",
    )

    alvo_arvore = AlvoVerificado(
        chave="componente:fixtura",
        classe="componente",
        slug="fixtura",
        versao="arvore-comp",
        raiz=tmp_path,
        caminho="app.py",
    )

    # 1. Duas fichas de teste executadas via suíte + executor embarcados
    regua_testes = ReguaCasada(
        forma="teste",
        servico=SERVICO_EXECUTOR_TESTES,
        reguas=(
            ReguaFicha(chave="teste:comp-a", forma="teste", garantido_por=SERVICO_EXECUTOR_TESTES, versao="1"),
            ReguaFicha(chave="teste:comp-b", forma="teste", garantido_por=SERVICO_EXECUTOR_TESTES, versao="1"),
        ),
    )
    laudo_testes = executar_teste(regua_testes, (alvo_arvore,), amb)
    assert isinstance(laudo_testes, VereditoEmitido)
    assert laudo_testes.motor == MOTOR_SUITE_TESTES
    assert laudo_testes.resultado == "sim"
    assert len(laudo_testes.itens) == 2

    # 2. Gabarito executado via serviço de lint embarcado (pela chave SERVICO_LINT, sem caminho de executável)
    regua_lint = ReguaCasada(
        forma="gabarito",
        servico=SERVICO_LINT,
        reguas=(
            ReguaFicha(
                chave="gabarito:antipadroes-de-codigo",
                forma="gabarito",
                garantido_por=SERVICO_LINT,
                versao="rev1",
            ),
        ),
    )
    itens_lint = executar_gabarito(regua_lint, (alvo_arvore,), amb)
    emitido_lint = agregar_vereditos(regua_lint, (alvo_arvore,), itens_lint, amb)
    assert emitido_lint.resultado == "sim"
    assert len(emitido_lint.itens) == 1

    # 3. Consolidação dos três vereditos: chave e método em cada um + 1 registro por veredito no gravador
    todos_itens = (*laudo_testes.itens, *emitido_lint.itens)
    assert len(todos_itens) == 3
    for item in todos_itens:
        assert item.chave, f"veredito sem chave: {item}"
        assert item.contexto == "gravado"
        if item.motor == SERVICO_EXECUTOR_TESTES:
            assert item.metodo == "deterministico"

    assert len(grav.registros) == 3
    chaves_gravadas = {chave for chave, _val, _suj, _exp in grav.registros}
    for item in todos_itens:
        assert f"veredito:{item.chave}" in chaves_gravadas
    for _chave, val, sujeito, _exp in grav.registros:
        assert sujeito == "engenharia"
        assert val["metodo"] == "deterministico"
