# componente: componente:verificador
# verifica: ato:verificar
"""test_contrato_verificar — contrato do ato verificar na camada comum (card #4454).

Cobre em memória (sem depender de banco, serviço ou host):
- conforme, divergente e inconclusivo na saída 0
- componente conforme contra gabarito:antipadroes-de-codigo em nome do ops com --json
- fixture com teste fora da lista de portão (T11) divergente com apontamento estruturado
- ficha de teste verde conforme no executor de testes
- múltiplos alvos sob um único retrato de leitura
- concatenação de gabaritos compatíveis
- item de aviso sem mudar o veredito
- modo JSON com versao_contrato, veredito, itens e apontamentos
- saídas 1, 2, 3 e 5 com recusa de seis campos em stderr
- chamada com dois testes delegada à suíte de testes devolvendo o laudo
- recusa de formas ou serviços distintos na saída 2
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Self

import pytest

HARNESS_ROOT = Path(__file__).resolve().parents[2]
for _pasta in (HARNESS_ROOT / "lib", HARNESS_ROOT / "bin"):
    if str(_pasta) not in sys.path:
        sys.path.insert(0, str(_pasta))

import verificador
from _lint.resultado import Apontamento as ApontamentoBruto
from _lint.servico import AlvoLint, ErroServicoLint, VereditoLint
from _lint.servico import julgar as julgar_lint
from cliente_io.recusa import CAMPOS as CAMPOS_RECUSA
from suite import OpcoesExecucaoTeste, julgar_laudo
from suite.esteira import DubleExecutorIsolado
from verificador import (
    VERSAO_CONTRATO,
    AlvoVerificado,
    AmbienteVerificacao,
    Apontamento,
    ReguaFicha,
    VereditoEmitido,
    VereditoItem,
    VistaVerificar,
    executar,
)
from verificador.tipos import MOTOR_SUITE_TESTES, SERVICO_EXECUTOR_TESTES, SERVICO_LINT


class DubleFichario:
    """Fichário em memória para provar o contrato sem abrir banco casa."""

    def __init__(
        self,
        *,
        reguas: dict[str, ReguaFicha] | None = None,
        alvos: dict[str, AlvoVerificado] | None = None,
        padroes: dict[str, str] | None = None,
    ) -> None:
        self._reguas = dict(reguas or {})
        self._alvos = dict(alvos or {})
        self._padroes = dict(padroes or {})
        self.leituras_regua: list[str] = []
        self.leituras_alvo: list[str] = []
        self.leituras_padrao: list[str] = []

    def ler_regua(self, chave: str) -> ReguaFicha | None:
        self.leituras_regua.append(chave)
        return self._reguas.get(chave)

    def regua_padrao(self, classe: str) -> str | None:
        self.leituras_padrao.append(classe)
        return self._padroes.get(classe)

    def ler_alvo(self, chave: str) -> AlvoVerificado | None:
        self.leituras_alvo.append(chave)
        return self._alvos.get(chave)

    def linhagem_compativel(self, classe_alvo: str, sobre: Sequence[str]) -> bool:
        norm = classe_alvo.removeprefix("shape:")
        return any(s.removeprefix("shape:") == norm for s in sobre)


class DubleDelegadorSuite:
    """Dublê da interface de delegação à suíte (que a #4455 liga ao ato despachar)."""

    def __init__(self, executor_isolado: Any) -> None:
        self._executor = executor_isolado
        self.chamadas: list[tuple[tuple[str, ...], Path, str]] = []

    def despachar_suite(
        self,
        chaves_fichas: Sequence[str],
        arvore: Path,
        *,
        alvo: str,
        prazo_s: float,
    ) -> VereditoEmitido:
        self.chamadas.append((tuple(chaves_fichas), arvore, alvo))
        laudo = julgar_laudo(
            chaves_fichas,
            arvore,
            opcoes=OpcoesExecucaoTeste(
                alvo=alvo,
                executor_isolado=self._executor,
                prazo_s=prazo_s,
                ficha_confirmada=True,
            ),
        )
        itens = tuple(
            VereditoItem(
                alvo=f"{v.alvo}::{v.quesito}",
                resultado=v.resultado,
                constatacao=v.constatacao,
                apontamentos=tuple(
                    Apontamento(
                        item=a.item,
                        alvo=a.alvo,
                        lugar=a.lugar,
                        exigencia=a.exigencia,
                        severidade=a.severidade,
                        cura=a.cura,
                    )
                    for a in v.apontamentos
                ),
                modo=v.modo,
                quesito=v.quesito,
                motor=v.motor,
            )
            for v in laudo.vereditos
        )
        apontamentos = tuple(a for item in itens for a in item.apontamentos)
        return VereditoEmitido(
            versao_contrato=VERSAO_CONTRATO,
            resultado=laudo.resultado,
            constatacao=laudo.constatacao,
            modo="enquadrou",
            quesito=tuple(chaves_fichas),
            chave=f"{alvo}|{MOTOR_SUITE_TESTES}@{laudo.versao_motor}|{'+'.join(chaves_fichas)}|casa:harness",
            motor=laudo.motor,
            itens=itens,
            apontamentos=apontamentos,
        )


def _vista_padrao() -> VistaVerificar:
    return VistaVerificar(
        verbos_aceitam=frozenset({"casa", "ops"}),
        alcance_por_verbo={
            "casa": frozenset({"politica", "gabarito", "figura", "verificacao"}),
            "ops": frozenset({"componente", "repositorio"}),
        },
    )


def _reguas_padrao() -> dict[str, ReguaFicha]:
    return {
        "gabarito:antipadroes-de-codigo": ReguaFicha(
            chave="gabarito:antipadroes-de-codigo",
            forma="gabarito",
            sobre=("shape:componente", "shape:repositorio"),
            contra_o_que="construcao",
            garantido_por=SERVICO_LINT,
            versao="1",
        ),
        "gabarito:marcas-pt-br": ReguaFicha(
            chave="gabarito:marcas-pt-br",
            forma="gabarito",
            sobre=("shape:politica", "shape:gabarito"),
            contra_o_que="construcao",
            garantido_por=SERVICO_LINT,
            versao="2",
        ),
        "gabarito:antipadroes-de-organizacao-documental": ReguaFicha(
            chave="gabarito:antipadroes-de-organizacao-documental",
            forma="gabarito",
            sobre=("shape:politica", "shape:gabarito"),
            contra_o_que="construcao",
            garantido_por=SERVICO_LINT,
            versao="1",
        ),
        "gabarito:figura-de-diagrama": ReguaFicha(
            chave="gabarito:figura-de-diagrama",
            forma="gabarito",
            sobre=("shape:figura",),
            contra_o_que="construcao",
            garantido_por=None,
            versao="1",
        ),
        "gabarito:outro-servico": ReguaFicha(
            chave="gabarito:outro-servico",
            forma="gabarito",
            sobre=("shape:politica",),
            contra_o_que="construcao",
            garantido_por="servico:harness:outro",
            versao="1",
        ),
        "teste:alfa": ReguaFicha(
            chave="teste:alfa",
            forma="teste",
            sobre=("shape:componente",),
            contra_o_que="construcao",
            garantido_por=SERVICO_EXECUTOR_TESTES,
            versao="1",
        ),
        "teste:alfa--politica-0011": ReguaFicha(
            chave="teste:alfa--politica-0011",
            forma="teste",
            sobre=("shape:componente",),
            contra_o_que="construcao",
            garantido_por=SERVICO_EXECUTOR_TESTES,
            versao="1",
        ),
    }


def _rodar(verbo: str, argv: list[str], ambiente: AmbienteVerificacao) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    rc = executar(verbo, argv, ambiente=ambiente, stdout=out, stderr=err)
    return rc, out.getvalue(), err.getvalue()


def _ler_recusa_stderr(stderr: str) -> dict[str, str]:
    linhas = [ln for ln in stderr.splitlines() if ln.strip()]
    assert linhas, "stderr vazio na recusa"
    obj = json.loads(linhas[-1])
    for campo in CAMPOS_RECUSA:
        assert campo in obj, f"campo {campo} ausente na recusa: {obj}"
    return obj


def _criar_teste_em_arvore(raiz: Path, rel: str, componente: str, verifica: str | None, funcoes: list[str]) -> None:
    arq = raiz / rel
    arq.parent.mkdir(parents=True, exist_ok=True)
    linhas = [f"# componente: {componente}"]
    if verifica:
        linhas.append(f"# verifica: {verifica}")
    linhas.append("")
    for fn in funcoes:
        linhas.append(f"def {fn}():\n    assert True\n")
    arq.write_text("\n".join(linhas), encoding="utf-8")


def _fichario_componente(
    raiz: Path,
    *,
    chave: str = "componente:alfa",
    slug: str = "alfa",
    versao: str = "head",
    caminho: str | None = None,
) -> DubleFichario:
    return DubleFichario(
        reguas=_reguas_padrao(),
        alvos={
            chave: AlvoVerificado(
                chave=chave,
                classe="componente",
                slug=slug,
                versao=versao,
                raiz=raiz,
                caminho=caminho,
            )
        },
    )


def _rodar_codigo_real(repo: Path, *, versao: str = "head") -> dict[str, Any]:
    fichario = _fichario_componente(repo, chave="componente:verificador", slug="verificador", versao=versao)
    amb = AmbienteVerificacao(vista=_vista_padrao(), fichario=fichario)
    rc, stdout, stderr = _rodar(
        "ops",
        ["componente:verificador", "--regua", "gabarito:antipadroes-de-codigo", "--json"],
        amb,
    )
    assert rc == 0
    assert stderr == ""
    return json.loads(stdout)


_LISTA_CODIGO_T11 = (
    "força não declarada · vigente — lista-de-verificacao antipadroes-de-codigo · Código\n"
    "# Antipadrões de código\n\nEspécie: lista-de-verificacao\nRev: 3\n\n"
    "| # | antipadrão | detector | classe | cura |\n"
    "|---|---|---|---|---|\n"
    "| T11 | teste fora da lista de portão | predicado TESTE_FORA_DE_PORTAO | bloqueante | incluir em VERDES |\n"
)


def _ativar_lista_codigo_t11(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    acervo_bin = _criar_acervo_fixture(tmp_path, {"antipadroes-de-codigo": _LISTA_CODIGO_T11})
    monkeypatch.setenv("PF_LINT_ACERVO", str(acervo_bin))


def test_ops_componente_conforme_gabarito_codigo_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _ativar_lista_codigo_t11(tmp_path, monkeypatch)

    repo = tmp_path / "repo_limpo"
    (repo / "lib" / "verificador").mkdir(parents=True)
    (repo / "lib" / "verificador" / "ok.py").write_text("def soma(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    (repo / "controle" / "tests").mkdir(parents=True)
    (repo / "controle" / "tests" / "VERDES").write_text("tests/test_ok.py\n", encoding="utf-8")
    (repo / "controle" / "tests" / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")

    dados = _rodar_codigo_real(repo, versao="abc123")
    assert dados["versao_contrato"] == VERSAO_CONTRATO
    assert dados["veredito"]["resultado"] == "sim"
    assert dados["veredito"]["constatacao"] == "conforme"
    assert dados["veredito"]["modo"] == "enquadrou"
    assert dados["veredito"]["motor"] == SERVICO_LINT
    assert dados["apontamentos"] == []


def test_item_de_aviso_nao_altera_veredito_conforme(tmp_path: Path):
    fichario = DubleFichario(
        reguas=_reguas_padrao(),
        alvos={
            "componente:verificador": AlvoVerificado(
                chave="componente:verificador",
                classe="componente",
                slug="verificador",
                raiz=tmp_path,
            )
        },
    )

    def detector_aviso(_cls: str, _slug: str, _alvo: AlvoLint):
        return (
            [
                ApontamentoBruto(
                    arquivo="lib/verificador/borda.py",
                    linha=10,
                    o_que_fere="D15 número mágico",
                    cura="dar nome à constante",
                    severidade="aviso",
                    id="D15",
                )
            ],
            "rev1",
        )

    amb = AmbienteVerificacao(
        vista=_vista_padrao(),
        fichario=fichario,
        executor_lint=lambda r, a, prazo_s=60.0: julgar_lint(r, a, prazo_s=prazo_s, executor_detector=detector_aviso),
    )
    rc, stdout, _ = _rodar(
        "ops",
        ["componente:verificador", "--regua", "gabarito:antipadroes-de-codigo", "--json"],
        amb,
    )

    assert rc == 0
    dados = json.loads(stdout)
    assert dados["veredito"]["resultado"] == "sim"
    assert dados["veredito"]["constatacao"] == "conforme"
    assert len(dados["apontamentos"]) == 1
    assert dados["apontamentos"][0]["severidade"] == "aviso"


def test_inconclusivo_sai_0_e_multiplos_alvos_sob_retrato_unico(monkeypatch: pytest.MonkeyPatch):
    fichario = DubleFichario(
        reguas=_reguas_padrao(),
        alvos={
            "politica:0011": AlvoVerificado(chave="politica:0011", classe="politica", slug="0011", texto="ok"),
            "politica:0012": AlvoVerificado(chave="politica:0012", classe="politica", slug="0012", texto="inc"),
        },
    )
    retratos_abertos = 0
    retratos_fechados = 0
    retratos_recebidos: list[object] = []

    class RetratoContado:
        def __init__(self, *, prazo: float = 60.0) -> None:
            self.prazo = prazo

        def __enter__(self) -> Self:
            nonlocal retratos_abertos
            retratos_abertos += 1
            return self

        def __exit__(self, *_exc: object) -> None:
            nonlocal retratos_fechados
            retratos_fechados += 1

    def fichario_sobre_retrato(retrato: object) -> DubleFichario:
        retratos_recebidos.append(retrato)
        return fichario

    monkeypatch.setattr(verificador, "Retrato", RetratoContado)
    monkeypatch.setattr(verificador, "FicharioBanco", fichario_sobre_retrato)

    def lint_misto(_reguas: Sequence[str], alvos: Sequence[AlvoLint], *, prazo_s: float = 60.0):
        return [
            VereditoLint(
                alvo=a.chave,
                resultado="sim" if a.chave == "politica:0011" else "nao-sei",
                constatacao="conforme" if a.chave == "politica:0011" else "inconclusivo",
                modo="enquadrou",
                apontamentos=(),
                nao_julgados=(),
                motor=SERVICO_LINT,
                versao_servico="sha1",
            )
            for a in alvos
        ]

    amb = AmbienteVerificacao(vista=_vista_padrao(), fichario=None, executor_lint=lint_misto)
    rc, stdout, _ = _rodar(
        "casa",
        ["politica:0011", "politica:0012", "--regua", "gabarito:marcas-pt-br", "--json"],
        amb,
    )

    assert rc == 0
    dados = json.loads(stdout)
    assert dados["veredito"]["resultado"] == "nao-sei"
    assert dados["veredito"]["constatacao"] == "inconclusivo"
    assert len(dados["itens"]) == 2
    assert retratos_abertos == 1
    assert retratos_fechados == 1
    assert len(retratos_recebidos) == 1
    assert fichario.leituras_alvo == ["politica:0011", "politica:0012"]


def test_concatenacao_de_gabaritos_compativeis():
    fichario = DubleFichario(
        reguas=_reguas_padrao(),
        alvos={"politica:0011": AlvoVerificado(chave="politica:0011", classe="politica", slug="0011", texto="ok")},
    )
    reguas_recebidas: list[tuple[str, ...]] = []

    def lint_captura(reguas: Sequence[str], alvos: Sequence[AlvoLint], *, prazo_s: float = 60.0):
        reguas_recebidas.append(tuple(reguas))
        return julgar_lint(reguas, alvos, prazo_s=prazo_s, executor_detector=lambda _c, _s, _a: ([], "rev1"))

    amb = AmbienteVerificacao(vista=_vista_padrao(), fichario=fichario, executor_lint=lint_captura)
    rc, stdout, _ = _rodar(
        "casa",
        [
            "politica:0011",
            "--regua",
            "gabarito:marcas-pt-br",
            "--regua",
            "gabarito:antipadroes-de-organizacao-documental",
            "--json",
        ],
        amb,
    )

    assert rc == 0
    assert reguas_recebidas == [("gabarito:marcas-pt-br", "gabarito:antipadroes-de-organizacao-documental")]
    dados = json.loads(stdout)
    assert dados["veredito"]["quesito"] == [
        "gabarito:marcas-pt-br",
        "gabarito:antipadroes-de-organizacao-documental",
    ]


def test_ops_ficha_de_teste_verde_conforme_no_executor_de_testes(tmp_path: Path):
    _criar_teste_em_arvore(tmp_path, "tests/test_alfa.py", "componente:alfa", None, ["test_ok"])
    fichario = _fichario_componente(tmp_path)
    duble_exec = DubleExecutorIsolado({"tests/test_alfa.py::test_ok": True})
    amb = AmbienteVerificacao(vista=_vista_padrao(), fichario=fichario, executor_isolado=duble_exec)

    rc, stdout, stderr = _rodar(
        "ops",
        ["componente:alfa", "--regua", "teste:alfa", "--json"],
        amb,
    )

    assert rc == 0
    assert stderr == ""
    dados = json.loads(stdout)
    assert dados["veredito"]["resultado"] == "sim"
    assert dados["veredito"]["constatacao"] == "conforme"
    assert dados["veredito"]["motor"] == SERVICO_EXECUTOR_TESTES


def test_ops_dois_testes_delegados_a_suite_devolvem_laudo(tmp_path: Path):
    _criar_teste_em_arvore(tmp_path, "tests/test_a1.py", "componente:alfa", None, ["test_um"])
    _criar_teste_em_arvore(tmp_path, "tests/test_a2.py", "componente:alfa", "politica:0011", ["test_dois"])
    fichario = _fichario_componente(tmp_path)
    duble_exec = DubleExecutorIsolado(
        {
            "tests/test_a1.py::test_um": True,
            "tests/test_a2.py::test_dois": True,
        }
    )
    delegador = DubleDelegadorSuite(duble_exec)
    amb = AmbienteVerificacao(vista=_vista_padrao(), fichario=fichario, delegador_suite=delegador)

    rc, stdout, stderr = _rodar(
        "ops",
        ["componente:alfa", "--regua", "teste:alfa", "--regua", "teste:alfa--politica-0011", "--json"],
        amb,
    )

    assert rc == 0
    assert stderr == ""
    assert len(delegador.chamadas) == 1
    dados = json.loads(stdout)
    assert dados["veredito"]["motor"] == MOTOR_SUITE_TESTES
    assert dados["veredito"]["resultado"] == "sim"
    assert len(dados["itens"]) == 2


@pytest.mark.parametrize(
    ("verbo", "argv", "saida_esperada", "codigo_esperado"),
    [
        ("casa", ["politica:0011", "--regua", "gabarito:inexistente"], 1, "regua-inexistente"),
        ("casa", ["politica:fantasma", "--regua", "gabarito:marcas-pt-br"], 1, "alvo-inexistente"),
        ("casa", ["componente:verificador", "--regua", "gabarito:antipadroes-de-codigo"], 1, "classe-fora-do-verbo"),
        ("repo", ["componente:verificador", "--regua", "gabarito:antipadroes-de-codigo"], 2, "ato-nao-aceito"),
        ("casa", ["/etc/passwd", "--regua", "gabarito:marcas-pt-br"], 2, "chave-invalida"),
        ("casa", ["politica:0011", "--desconhecida"], 2, "flag-invalida"),
        ("casa", ["figura:diag-1", "--regua", "gabarito:marcas-pt-br"], 2, "regua-incompativel"),
        (
            "ops",
            ["componente:alfa", "--regua", "gabarito:antipadroes-de-codigo", "--regua", "teste:alfa"],
            2,
            "regua-incompativel",
        ),
        (
            "casa",
            ["politica:0011", "--regua", "gabarito:marcas-pt-br", "--regua", "gabarito:outro-servico"],
            2,
            "regua-incompativel",
        ),
        (
            "ops",
            ["componente:alfa", "--regua", "teste:alfa", "--regua", "teste:alfa--politica-0011"],
            3,
            "dependencia-sem-resposta",
        ),
        ("casa", ["figura:diag-1", "--regua", "gabarito:figura-de-diagrama"], 5, "sem-motor-deterministico"),
    ],
)
def test_tabela_de_recusas_saidas_1_2_3_5(
    tmp_path: Path,
    verbo: str,
    argv: list[str],
    saida_esperada: int,
    codigo_esperado: str,
):
    fichario = DubleFichario(
        reguas=_reguas_padrao(),
        alvos={
            "politica:0011": AlvoVerificado(chave="politica:0011", classe="politica", slug="0011"),
            "figura:diag-1": AlvoVerificado(chave="figura:diag-1", classe="figura", slug="diag-1"),
            "componente:alfa": AlvoVerificado(chave="componente:alfa", classe="componente", slug="alfa", raiz=tmp_path),
        },
    )
    amb = AmbienteVerificacao(vista=_vista_padrao(), fichario=fichario)
    rc, stdout, stderr = _rodar(verbo, argv, amb)

    assert rc == saida_esperada
    assert stdout == ""
    recusa = _ler_recusa_stderr(stderr)
    assert recusa["codigo"] == codigo_esperado


def test_servico_lint_sem_resposta_sai_3():
    fichario = DubleFichario(
        reguas=_reguas_padrao(),
        alvos={"politica:0011": AlvoVerificado(chave="politica:0011", classe="politica", slug="0011")},
    )

    def lint_caiu(_reguas: Sequence[str], _alvos: Sequence[AlvoLint], *, prazo_s: float = 60.0):
        raise ErroServicoLint(3, "dependencia-sem-resposta", "ruff ausente no host")

    amb = AmbienteVerificacao(vista=_vista_padrao(), fichario=fichario, executor_lint=lint_caiu)
    rc, stdout, stderr = _rodar("casa", ["politica:0011", "--regua", "gabarito:marcas-pt-br"], amb)

    assert rc == 3
    assert stdout == ""
    assert _ler_recusa_stderr(stderr)["codigo"] == "dependencia-sem-resposta"


def _criar_acervo_fixture(tmp_path: Path, textos: dict[str, str]) -> Path:
    """Cria executável PF_LINT_ACERVO que serve as listas de fixture em texto."""
    pasta = tmp_path / "acervo_fixture"
    pasta.mkdir(parents=True, exist_ok=True)
    for chave, conteudo in textos.items():
        (pasta / f"{chave}.md").write_text(conteudo, encoding="utf-8")
    script = pasta / "acervo-fixture"
    script.write_text(
        "#!/bin/sh\n"
        f'f="{pasta}/$4.md"\n'
        '[ "$1 $2" = "ler casa" ] && [ -f "$f" ] && exec cat "$f"\n'
        "exit 1\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def test_adaptador_real_codigo_t11_teste_fora_do_verdes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _ativar_lista_codigo_t11(tmp_path, monkeypatch)

    repo = tmp_path / "repo_t11"
    (repo / "controle" / "tests").mkdir(parents=True)
    (repo / "controle" / "tests" / "VERDES").write_text("tests/test_ok.py\n", encoding="utf-8")
    (repo / "controle" / "tests" / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (repo / "controle" / "tests" / "test_solto.py").write_text("def test_solto():\n    assert True\n", encoding="utf-8")

    dados = _rodar_codigo_real(repo)
    assert dados["veredito"]["resultado"] == "nao"
    assert dados["veredito"]["constatacao"] == "divergente"
    assert dados["veredito"]["motor"] == SERVICO_LINT
    assert len(dados["apontamentos"]) == 1
    ap = dados["apontamentos"][0]
    assert ap["item"] == "T11"
    assert ap["lugar"] == "controle/tests/test_solto.py:1"
    assert ap["severidade"] == "bloqueante"
    assert "VERDES" in ap["cura"]


def test_adaptador_real_codigo_bloqueante_nao_medido_fecha_nao_sei(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    lista_codigo = (
        "força não declarada · vigente — lista-de-verificacao antipadroes-de-codigo · Código\n"
        "# Antipadrões de código\n\nEspécie: lista-de-verificacao\nRev: 3\n\n"
        "| # | antipadrão | detector | classe | cura |\n"
        "|---|---|---|---|---|\n"
        "| X99 | regra sem detector | predicado PREDICADO_INEXISTENTE | bloqueante | implementar predicado |\n"
    )
    acervo_bin = _criar_acervo_fixture(tmp_path, {"antipadroes-de-codigo": lista_codigo})
    monkeypatch.setenv("PF_LINT_ACERVO", str(acervo_bin))

    repo = tmp_path / "repo_nao_medido"
    (repo / "lib").mkdir(parents=True)
    (repo / "lib" / "ok.py").write_text("x = 1\n", encoding="utf-8")

    dados = _rodar_codigo_real(repo)
    assert dados["veredito"]["resultado"] == "nao-sei"
    assert dados["veredito"]["constatacao"] == "inconclusivo"
    assert "X99" in dados["nao_julgados"]


_LISTA_FORMA_DE_CARD = (
    "força não declarada · vigente — lista-de-verificacao forma-de-card · Forma de card\n"
    "# Forma de card\n\nEspécie: lista-de-verificacao\nRev: 1\n"
)
_TEXTO_STORY_CURTA = "# Story curta\n#4454 · story · Em execução\n\nNegócio: só negócio.\n"


def _reguas_com_forma_de_card() -> dict[str, ReguaFicha]:
    reguas = dict(_reguas_padrao())
    reguas["gabarito:forma-de-card"] = ReguaFicha(
        chave="gabarito:forma-de-card",
        forma="gabarito",
        sobre=("shape:politica",),
        contra_o_que="construcao",
        garantido_por=SERVICO_LINT,
        versao="1",
    )
    return reguas


def _ambiente_prosa_real(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AmbienteVerificacao:
    """Serviço de lint real sobre a política 0011, com a régua de prosa e a de forma de card servidas."""
    lista_prosa = (
        "força não declarada · vigente — gabarito marcas-pt-br · Marcas de máquina\n"
        "# Marcas de máquina\n\nEntidade: gabarito\nRev: 2\n\nTexto de marcas de máquina.\n"
    )
    listas = {"marcas-pt-br": lista_prosa, "forma-de-card": _LISTA_FORMA_DE_CARD}
    monkeypatch.setenv("PF_LINT_ACERVO", str(_criar_acervo_fixture(tmp_path, listas)))
    alvo = AlvoVerificado(chave="politica:0011", classe="politica", slug="0011", texto=_TEXTO_STORY_CURTA)
    fichario = DubleFichario(reguas=_reguas_com_forma_de_card(), alvos={"politica:0011": alvo})
    return AmbienteVerificacao(vista=_vista_padrao(), fichario=fichario)


def test_adaptador_real_prosa_sem_detector_mecanico_sai_5_sem_veredito(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    amb = _ambiente_prosa_real(tmp_path, monkeypatch)
    rc, stdout, stderr = _rodar(
        "casa",
        ["politica:0011", "--regua", "gabarito:marcas-pt-br", "--json"],
        amb,
    )

    assert rc == 5
    assert stdout == ""
    recusa = _ler_recusa_stderr(stderr)
    assert recusa["codigo"] == "sem-motor-deterministico"
    assert recusa["onde"] == "servico-lint"


def test_adaptador_real_prosa_na_uniao_com_regua_mecanica_volta_nao_julgada(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    amb = _ambiente_prosa_real(tmp_path, monkeypatch)
    rc, stdout, stderr = _rodar(
        "casa",
        ["politica:0011", "--regua", "gabarito:marcas-pt-br", "--regua", "gabarito:forma-de-card", "--json"],
        amb,
    )

    assert rc == 0
    assert stderr == ""
    dados = json.loads(stdout)
    assert dados["versao_contrato"] == VERSAO_CONTRATO
    assert dados["veredito"]["motor"] == SERVICO_LINT
    assert "marcas-pt-br" in dados["nao_julgados"]


def test_adaptador_real_card_forma_de_card_e_discovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    acervo_bin = _criar_acervo_fixture(tmp_path, {"forma-de-card": _LISTA_FORMA_DE_CARD})
    monkeypatch.setenv("PF_LINT_ACERVO", str(acervo_bin))

    fichario = DubleFichario(
        reguas=_reguas_com_forma_de_card(),
        alvos={
            "politica:card-story": AlvoVerificado(
                chave="politica:card-story",
                classe="politica",
                slug="card-story",
                texto=_TEXTO_STORY_CURTA,
            )
        },
    )
    amb = AmbienteVerificacao(vista=_vista_padrao(), fichario=fichario)
    rc, stdout, stderr = _rodar(
        "casa",
        ["politica:card-story", "--regua", "gabarito:forma-de-card", "--json"],
        amb,
    )

    assert rc == 0
    assert stderr == ""
    dados = json.loads(stdout)
    assert dados["veredito"]["motor"] == SERVICO_LINT
    assert any("Aceite" in ap["exigencia"] for ap in dados["apontamentos"])


def test_adaptador_real_organizacao_retorna_bloqueante_ap1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    lista_org = (
        "força não declarada · vigente — gabarito antipadroes-de-organizacao-documental · Org\n"
        "# Organização documental\n\nEntidade: gabarito\nRev: 2\n\n"
        "| # | antipadrão | detector | severidade | cura |\n"
        "|---|---|---|---|---|\n"
        "| AP1 | data no nome em docs/ | data no nome em docs/ | bloqueante | remover data do nome |\n"
    )
    acervo_bin = _criar_acervo_fixture(
        tmp_path,
        {"antipadroes-de-organizacao-documental": lista_org},
    )
    monkeypatch.setenv("PF_LINT_ACERVO", str(acervo_bin))

    repo = tmp_path / "repo_org"
    (repo / "docs").mkdir(parents=True)
    (repo / "README.md").write_text("# Repo\n", encoding="utf-8")
    (repo / "docs" / "2026-11-27-nota.md").write_text("# Nota\n", encoding="utf-8")
    ident = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "fixture"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=ident, timeout=30)

    fichario = DubleFichario(
        reguas=_reguas_padrao(),
        alvos={
            "politica:0011": AlvoVerificado(
                chave="politica:0011",
                classe="politica",
                slug="0011",
                raiz=repo,
            )
        },
    )
    amb = AmbienteVerificacao(vista=_vista_padrao(), fichario=fichario)
    rc, stdout, stderr = _rodar(
        "casa",
        ["politica:0011", "--regua", "gabarito:antipadroes-de-organizacao-documental", "--json"],
        amb,
    )

    assert rc == 0
    assert stderr == ""
    dados = json.loads(stdout)
    assert dados["veredito"]["resultado"] == "nao"
    assert dados["veredito"]["constatacao"] == "divergente"
    assert any(ap["item"] == "AP1" and ap["severidade"] == "bloqueante" for ap in dados["apontamentos"])


def test_adaptador_real_acervo_sem_vazar_stdout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    lista_acervo = (
        "força não declarada · vigente — lista-de-verificacao antipadroes-do-acervo · Acervo\n"
        "# Antipadrões do acervo\n\nEspécie: lista-de-verificacao\nRev: 4\n\n"
        "| # | antipadrão | detector | classe | cura |\n"
        "|---|---|---|---|---|\n"
        "| T1 | obra sem espécie | `especie_id` nulo | bloqueante | catalogar a obra |\n"
    )
    acervo_bin = _criar_acervo_fixture(tmp_path, {"antipadroes-do-acervo": lista_acervo})
    psql_bin = tmp_path / "psql-fixture"
    psql_bin.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "sql = sys.stdin.read()\n"
        "if 'information_schema' in sql:\n"
        "    print(json.dumps({'incidencia': False, 'derivacao': False, 'motivo_retirada': False}))\n"
        "elif 'from acervo.obra' in sql:\n"
        "    print(json.dumps([{'id': 7, 'titulo': 'Obra teste', 'anotacao': '', 'especie': None, "
        "'familia': None, 'tem_especie': False, 'emitido_por': None, 'publicacao': None, "
        "'id_canonico': None, 'incide_emitido_por': None, 'incide_publicacao': None, "
        "'incide_id_canonico': None, 'tem_dominio': True, 'tem_subdominio': True, "
        "'n_conceitos': 2, 'deriva': None}]))\n"
        "else:\n"
        "    print('[]')\n",
        encoding="utf-8",
    )
    psql_bin.chmod(0o755)
    monkeypatch.setenv("PF_LINT_ACERVO", str(acervo_bin))
    monkeypatch.setenv("PF_LINT_ACERVO_PSQL", str(psql_bin))

    reguas = dict(_reguas_padrao())
    reguas["gabarito:antipadroes-do-acervo"] = ReguaFicha(
        chave="gabarito:antipadroes-do-acervo",
        forma="gabarito",
        sobre=("shape:politica",),
        contra_o_que="construcao",
        garantido_por=SERVICO_LINT,
        versao="4",
    )
    fichario = DubleFichario(
        reguas=reguas,
        alvos={"politica:acervo": AlvoVerificado(chave="politica:acervo", classe="politica", slug="acervo")},
    )
    amb = AmbienteVerificacao(vista=_vista_padrao(), fichario=fichario)
    rc, stdout, stderr = _rodar(
        "casa",
        ["politica:acervo", "--regua", "gabarito:antipadroes-do-acervo", "--json"],
        amb,
    )

    assert rc == 0
    assert stderr == ""
    assert capsys.readouterr().out == ""
    dados = json.loads(stdout)
    assert dados["veredito"]["resultado"] == "nao"
    assert dados["veredito"]["constatacao"] == "divergente"
    assert any(ap["item"] == "T1" and ap["severidade"] == "bloqueante" for ap in dados["apontamentos"])


def test_teste_julga_multiplos_alvos_e_recusa_dois_alvos_na_suite(tmp_path: Path):
    arvore_a = tmp_path / "a"
    arvore_b = tmp_path / "b"
    _criar_teste_em_arvore(arvore_a, "tests/test_alfa.py", "componente:alfa", None, ["test_ok"])
    _criar_teste_em_arvore(arvore_b, "tests/test_alfa.py", "componente:alfa", None, ["test_falha"])
    fichario = DubleFichario(
        reguas=_reguas_padrao(),
        alvos={
            "componente:a": AlvoVerificado(chave="componente:a", classe="componente", slug="a", raiz=arvore_a),
            "componente:b": AlvoVerificado(chave="componente:b", classe="componente", slug="b", raiz=arvore_b),
        },
    )
    duble_exec = DubleExecutorIsolado({"tests/test_alfa.py::test_ok": True, "tests/test_alfa.py::test_falha": False})
    amb = AmbienteVerificacao(vista=_vista_padrao(), fichario=fichario, executor_isolado=duble_exec)

    rc, stdout, stderr = _rodar(
        "ops",
        ["componente:a", "componente:b", "--regua", "teste:alfa", "--json"],
        amb,
    )
    assert rc == 0
    assert stderr == ""
    dados = json.loads(stdout)
    assert dados["veredito"]["resultado"] == "nao"
    assert [item["alvo"] for item in dados["itens"]] == ["componente:a", "componente:b"]
    assert dados["itens"][0]["resultado"] == "sim"
    assert dados["itens"][1]["resultado"] == "nao"

    rc2, stdout2, stderr2 = _rodar(
        "ops",
        ["componente:a", "componente:b", "--regua", "teste:alfa", "--regua", "teste:alfa--politica-0011"],
        amb,
    )
    assert rc2 == 2
    assert stdout2 == ""
    assert _ler_recusa_stderr(stderr2)["codigo"] == "regua-incompativel"


def _vista_com_shape() -> VistaVerificar:
    return VistaVerificar(
        verbos_aceitam=frozenset({"casa", "ops"}),
        alcance_por_verbo={
            "casa": frozenset({"politica", "gabarito", "figura", "verificacao", "shape"}),
            "ops": frozenset({"componente", "repositorio"}),
        },
    )


def _fichario_ontologia(*, com_shape: bool = True) -> DubleFichario:
    reguas = {
        "gabarito:framework-da-ontologia": ReguaFicha(
            chave="gabarito:framework-da-ontologia",
            forma="gabarito",
            sobre=(),
            contra_o_que="construcao",
            garantido_por="olaria:olaria",
            versao="1",
        ),
        "gabarito:perguntas-de-competencia-da-ontologia": ReguaFicha(
            chave="gabarito:perguntas-de-competencia-da-ontologia",
            forma="gabarito",
            sobre=(),
            contra_o_que="construcao",
            garantido_por=None,
            versao="1",
        ),
    }
    alvos = (
        {"shape:pessoa": AlvoVerificado(chave="shape:pessoa", classe="shape", slug="pessoa", versao="v1")}
        if com_shape
        else {}
    )
    return DubleFichario(reguas=reguas, alvos=alvos)


def test_ontologia_conforme_devolve_saida_0_sem_apontamentos() -> None:
    chamadas: list[tuple[str, float]] = []

    def _olaria_ok(alvo: str, *, prazo_s: float) -> tuple[int, dict[str, Any]]:
        chamadas.append((alvo, prazo_s))
        return 200, {
            "estado": "conforme",
            "pronto": True,
            "versao": "019a0000-0000-7000-8000-000000000001",
            "alvo": alvo,
            "classes": ["pessoa"],
            "total": 0,
            "erros": [],
        }

    amb = AmbienteVerificacao(
        vista=_vista_com_shape(),
        fichario=_fichario_ontologia(),
        executor_olaria=_olaria_ok,
        prazo_s=15.0,
    )
    rc, stdout, stderr = _rodar(
        "casa",
        ["shape:pessoa", "--regua", "gabarito:framework-da-ontologia", "--json"],
        amb,
    )
    assert rc == 0
    assert stderr == ""
    assert chamadas == [("shape:pessoa", 15.0)]
    dados = json.loads(stdout)
    assert dados["versao_contrato"] == VERSAO_CONTRATO
    assert dados["veredito"]["resultado"] == "sim"
    assert dados["veredito"]["constatacao"] == "conforme"
    assert dados["veredito"]["motor"] == "olaria:olaria"
    assert dados["apontamentos"] == []


def test_ontologia_divergente_cita_apenas_ancora_sem_texto_da_regra() -> None:
    ancora = "referencias/classes/shape.md#rd-uma-categoria"
    texto_regra = "Toda shape de entidade compõe a forma da ficha e exatamente uma das categorias declaradas."

    def _olaria_divergente(alvo: str, *, prazo_s: float) -> tuple[int, dict[str, Any]]:
        return 422, {
            "estado": "divergente",
            "pronto": True,
            "versao": "019a0000-0000-7000-8000-000000000001",
            "alvo": alvo,
            "classes": ["pessoa"],
            "total": 1,
            "erros": [
                {
                    "codigo": "shape-sem-categoria-valida",
                    "onde": "/classes/pessoa/categoria",
                    "recebido": "invalida",
                    "regra": f"{texto_regra} ({ancora})",
                    "ancora": ancora,
                    "cura": "Declare uma categoria só.",
                    "proximo": "busca ler shape:pessoa",
                    "classe": "pessoa",
                }
            ],
        }

    amb = AmbienteVerificacao(
        vista=_vista_com_shape(),
        fichario=_fichario_ontologia(),
        executor_olaria=_olaria_divergente,
    )
    rc, stdout, stderr = _rodar(
        "casa",
        ["shape:pessoa", "--regua", "gabarito:framework-da-ontologia", "--json"],
        amb,
    )
    assert rc == 0
    assert stderr == ""
    dados = json.loads(stdout)
    assert dados["veredito"]["resultado"] == "nao"
    assert dados["veredito"]["constatacao"] == "divergente"
    assert dados["veredito"]["motor"] == "olaria:olaria"
    assert len(dados["apontamentos"]) == 1
    ap = dados["apontamentos"][0]
    assert ap["item"] == "shape-sem-categoria-valida"
    assert ap["exigencia"] == ancora
    assert texto_regra not in ap["exigencia"]


def test_ontologia_fora_do_ar_ou_503_e_url_inalcancavel_devolvem_saida_3(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _olaria_503(alvo: str, *, prazo_s: float) -> tuple[int, dict[str, Any]]:
        return 503, {"estado": "fora-do-ar", "motivos": ["banco fora"], "alvo": alvo}

    amb_503 = AmbienteVerificacao(
        vista=_vista_com_shape(),
        fichario=_fichario_ontologia(),
        executor_olaria=_olaria_503,
    )
    rc, stdout, stderr = _rodar(
        "casa",
        ["shape:pessoa", "--regua", "gabarito:framework-da-ontologia", "--json"],
        amb_503,
    )
    assert rc == 3
    assert stdout == ""
    recusa = _ler_recusa_stderr(stderr)
    assert recusa["codigo"] == "dependencia-sem-resposta"

    monkeypatch.setenv("OLARIA_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("OLARIA_CHAVE", "chave-teste")
    amb_real = AmbienteVerificacao(
        vista=_vista_com_shape(),
        fichario=_fichario_ontologia(),
        prazo_s=2.0,
    )
    rc2, stdout2, stderr2 = _rodar(
        "casa",
        ["shape:pessoa", "--regua", "gabarito:framework-da-ontologia", "--json"],
        amb_real,
    )
    assert rc2 == 3
    assert stdout2 == ""
    recusa2 = _ler_recusa_stderr(stderr2)
    assert recusa2["codigo"] == "dependencia-sem-resposta"


def test_ontologia_alvo_inexistente_devolve_saida_1_sem_veredito() -> None:
    amb = AmbienteVerificacao(
        vista=_vista_com_shape(),
        fichario=_fichario_ontologia(com_shape=False),
        executor_olaria=lambda _alvo, *, prazo_s: (200, {"estado": "conforme", "erros": []}),
    )
    rc, stdout, stderr = _rodar(
        "casa",
        ["shape:nao-existe", "--regua", "gabarito:framework-da-ontologia", "--json"],
        amb,
    )
    assert rc == 1
    assert stdout == ""
    assert _ler_recusa_stderr(stderr)["codigo"] == "alvo-inexistente"


def test_ontologia_perguntas_de_competencia_devolve_saida_5() -> None:
    amb = AmbienteVerificacao(
        vista=_vista_com_shape(),
        fichario=_fichario_ontologia(),
        executor_olaria=lambda _alvo, *, prazo_s: (200, {"estado": "conforme", "erros": []}),
    )
    rc, stdout, stderr = _rodar(
        "casa",
        ["shape:pessoa", "--regua", "gabarito:perguntas-de-competencia-da-ontologia", "--json"],
        amb,
    )
    assert rc == 5
    assert stdout == ""
    assert _ler_recusa_stderr(stderr)["codigo"] == "sem-motor-deterministico"


def test_saida_5_por_prazo_preserva_vereditos_ja_julgados_em_stdout():
    fichario = DubleFichario(
        reguas=_reguas_padrao(),
        alvos={
            "politica:0011": AlvoVerificado(chave="politica:0011", classe="politica", slug="0011", texto="a"),
            "politica:0012": AlvoVerificado(chave="politica:0012", classe="politica", slug="0012", texto="b"),
        },
    )

    def lint_estoura(_reguas: Sequence[str], _alvos: Sequence[AlvoLint], *, prazo_s: float = 60.0):
        parcial = VereditoLint(
            alvo="politica:0011",
            resultado="sim",
            constatacao="conforme",
            modo="enquadrou",
            apontamentos=(),
            nao_julgados=(),
            motor=SERVICO_LINT,
            versao_servico="sha1",
        )
        raise ErroServicoLint(
            5,
            "tempo-esgotado",
            "prazo esgotado antes do segundo alvo",
            vereditos_parciais=(parcial,),
        )

    amb = AmbienteVerificacao(vista=_vista_padrao(), fichario=fichario, executor_lint=lint_estoura)
    rc, stdout, stderr = _rodar(
        "casa",
        ["politica:0011", "politica:0012", "--regua", "gabarito:marcas-pt-br", "--json"],
        amb,
    )

    assert rc == 5
    recusa = _ler_recusa_stderr(stderr)
    assert recusa["codigo"] == "tempo-esgotado"
    dados = json.loads(stdout)
    assert dados["versao_contrato"] == VERSAO_CONTRATO
    assert "veredito" not in dados
    assert len(dados["itens"]) == 1
    assert dados["itens"][0]["alvo"] == "politica:0011"
    assert dados["itens"][0]["resultado"] == "sim"


def _criar_arvore_release_com_bare(tmp_path: Path, familia: str) -> tuple[Path, Path, str, str]:
    ident = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    origem = tmp_path / "origem"
    origem.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=origem, check=True, env=ident, timeout=15)
    (origem / "app.py").write_text("VERSAO = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=origem, check=True, env=ident, timeout=15)
    subprocess.run(["git", "commit", "-q", "-m", "base: v1"], cwd=origem, check=True, env=ident, timeout=15)
    sha_ant = subprocess.check_output(["git", "-C", str(origem), "rev-parse", "HEAD"], text=True).strip()

    (origem / "app.py").write_text("VERSAO = 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=origem, check=True, env=ident, timeout=15)
    subprocess.run(["git", "commit", "-q", "-m", "feat: v2 (#4511)"], cwd=origem, check=True, env=ident, timeout=15)
    sha_novo = subprocess.check_output(["git", "-C", str(origem), "rev-parse", "HEAD"], text=True).strip()

    rel_raiz = tmp_path / "release_raiz"
    dir_fam = rel_raiz / familia
    dir_fam.mkdir(parents=True)
    subprocess.run(
        ["git", "clone", "--bare", "--quiet", str(origem), str(dir_fam / ".repo.git")],
        check=True,
        timeout=15,
    )
    arv_ant = dir_fam / sha_ant
    arv_ant.mkdir()
    (arv_ant / "app.py").write_text("VERSAO = 1\n", encoding="utf-8")
    (dir_fam / "current").symlink_to(arv_ant)

    arv_nova = dir_fam / sha_novo
    arv_nova.mkdir()
    (arv_nova / "app.py").write_text("VERSAO = 2\n", encoding="utf-8")
    return rel_raiz, arv_nova, sha_ant, sha_novo


def test_resolver_alvo_release_e_repasse_ao_lint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    rel_raiz, arv_nova, sha_ant, sha_novo = _criar_arvore_release_com_bare(tmp_path, "platafirma-harness")
    proj = rel_raiz / "projecoes" / "current"
    proj.mkdir(parents=True)
    (proj / "familias.json").write_text(
        json.dumps({"familias": {"platafirma-harness": "git://local"}}),
        encoding="utf-8",
    )
    (proj / "stacks.json").write_text(
        json.dumps(
            {
                "procedencia": {"versao_formato": 1},
                "stacks": [{"slug": "verbos", "repo": "platafirma-harness"}],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PF_RELEASE_RAIZ", str(rel_raiz))
    monkeypatch.delenv("PF_PROJECOES_DIR", raising=False)
    monkeypatch.delenv("PLATAFIRMA_FAMILIAS", raising=False)
    monkeypatch.delenv("PLATAFIRMA_TOPOLOGIA", raising=False)

    recebidos: list[AlvoLint] = []

    def lint_captura(_reguas: Sequence[str], alvos: Sequence[AlvoLint], *, prazo_s: float = 60.0):
        recebidos.extend(alvos)
        return tuple(
            VereditoLint(
                alvo=a.chave,
                resultado="sim",
                constatacao="conforme",
                modo="enquadrou",
                apontamentos=(),
                nao_julgados=(),
                motor=SERVICO_LINT,
                versao_servico="sha-teste",
            )
            for a in alvos
        )

    vista = VistaVerificar(
        verbos_aceitam=frozenset({"ops"}),
        alcance_por_verbo={"ops": frozenset({"release", "repositorio", "componente", "stack", "servico"})},
    )
    reguas = {
        "gabarito:release": ReguaFicha(
            chave="gabarito:release",
            forma="gabarito",
            sobre=("release", "servico", "stack"),
            contra_o_que="construcao",
            garantido_por=SERVICO_LINT,
            versao="1",
        )
    }
    amb = AmbienteVerificacao(
        vista=vista,
        fichario=DubleFichario(reguas=reguas),
        executor_lint=lint_captura,
        leitor_arvore=verificador._leitor_arvore_padrao,
    )
    chave = f"release:verbos:{sha_novo[:7]}"
    rc, stdout, stderr = _rodar(
        "ops",
        ["arvore-da-release", chave, "--regua", "gabarito:release", "--json"],
        amb,
    )
    assert rc == 0, stderr
    assert stderr == ""
    assert json.loads(stdout)["veredito"]["resultado"] == "sim"
    assert len(recebidos) == 1
    alvo_l = recebidos[0]
    assert alvo_l.chave == chave
    assert alvo_l.familia == "platafirma-harness"
    assert alvo_l.raiz == arv_nova.resolve()
    assert alvo_l.sha == sha_novo
    assert alvo_l.sha_main == sha_novo
    assert alvo_l.sha_anterior == sha_ant

    rc_inex, _out2, stderr2 = _rodar(
        "ops",
        ["arvore-da-release", "release:verbos:deadbee", "--regua", "gabarito:release", "--json"],
        amb,
    )
    assert rc_inex == 1
    assert _ler_recusa_stderr(stderr2)["codigo"] == "alvo-inexistente"


def test_leitor_git_real_suporta_espelho_bare_em_arvore_imutavel(tmp_path: Path):
    from _lint.servico import _LeitorGitReal

    _rel_raiz, arv_nova, sha_ant, sha_novo = _criar_arvore_release_com_bare(tmp_path, "platafirma-harness")
    assert not (arv_nova / ".git").exists()

    leitor = _LeitorGitReal(arv_nova)
    assert leitor.e_ancestral(sha_ant, sha_novo) is True
    assert leitor.e_ancestral(sha_novo, "main") is True
    assert list(leitor.arquivos_alterados(sha_ant, sha_novo)) == ["app.py"]
    msgs = list(leitor.mensagens(sha_ant, sha_novo))
    assert len(msgs) == 1 and "#4511" in msgs[0][1]
    assert leitor.conteudo(sha_ant, "app.py") == "VERSAO = 1\n"


def test_leitor_fichario_real_normaliza_valkey_escapes_e_falha_fechado(tmp_path: Path):
    from _lint.esteira import FonteIndisponivel
    from _lint.servico import _LeitorFicharioReal

    sha_alvo = "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2"

    class _ValkeyMemoria:
        def __init__(self, dados: dict[str, str]) -> None:
            self._dados = dados

        def scan_iter(self, match: str = "*"):
            assert "veredito" in match
            return iter(self._dados.keys())

        def get(self, chave: str) -> str | None:
            return self._dados.get(chave)

    class _ValkeyQuebrado:
        def scan_iter(self, match: str = "*"):
            raise ConnectionError("valkey fora")

    vk = _ValkeyMemoria(
        {
            f"ti:veredito:repositorio:platafirma-harness@{sha_alvo[:7]}|servico:harness:lint@abc|gabarito:admissao@rev1|casa/harness": json.dumps(
                {
                    "chave": f"repositorio:platafirma-harness@{sha_alvo[:7]}|servico:harness:lint@abc|gabarito:admissao@rev1|casa/harness",
                    "alvo": "repositorio:platafirma-harness",
                    "resultado": "nao-sei",
                    "marca_catraca": {"itens": ["AD3"], "data_fim": "2026-12-31"},
                }
            ),
            "ti:veredito:repositorio:platafirma-harness@9999999|servico:harness:lint@abc|gabarito:subida@rev1|casa/harness": json.dumps(
                {
                    "chave": "repositorio:platafirma-harness@9999999|servico:harness:lint@abc|gabarito:subida@rev1|casa/harness",
                    "alvo": "repositorio:platafirma-harness",
                    "resultado": "sim",
                }
            ),
        }
    )
    arq_esc = tmp_path / "escapes-do-dono.jsonl"
    arq_esc.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "evento": "escape-do-dono",
                        "guarda": "guarda-subida",
                        "quadrupla": f"repositorio:platafirma-harness@{sha_alvo[:7]}|servico:harness:lint@abc|gabarito:subida@rev1|casa/harness",
                        "motivo": "contorno autorizado na conta do agente",
                    }
                ),
                json.dumps(
                    {
                        "evento": "escape-do-dono",
                        "guarda": "guarda-admissao",
                        "familia": "platafirma-harness",
                        "sha": sha_alvo,
                        "motivo": "",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    leitor = _LeitorFicharioReal(valkey=vk, arquivo_escapes=arq_esc)
    vereditos = leitor.vereditos("platafirma-harness", sha_alvo)
    assert len(vereditos) == 1
    assert vereditos[0]["data_fim"] == "2026-12-31"
    assert "admissao" in vereditos[0]["regua"]

    decisoes = leitor.decisoes_do_dono("platafirma-harness", sha_alvo)
    assert len(decisoes) == 1
    assert decisoes[0]["tipo"] == "escape-do-dono"
    assert decisoes[0]["guarda"] == "guarda-subida"

    with pytest.raises(FonteIndisponivel):
        _LeitorFicharioReal(valkey=_ValkeyQuebrado()).vereditos("platafirma-harness", sha_alvo)

    arq_corrompido = tmp_path / "escapes-corrompido.jsonl"
    arq_corrompido.write_text("{nao-e-json\n", encoding="utf-8")
    with pytest.raises(FonteIndisponivel):
        _LeitorFicharioReal(arquivo_escapes=arq_corrompido).decisoes_do_dono("platafirma-harness", sha_alvo)


def test_dt1626_gabarito_ontologia_com_usa_recusa_alvo_fora_de_shape(monkeypatch: pytest.MonkeyPatch):
    """DT #1626: gabarito:framework-da-ontologia liga shape via usa; alvo fora de shape sai 2 sem ir à Olaria."""
    from types import SimpleNamespace

    from verificador.conteudos import FicharioBanco
    from verificador.tipos import CHAVE_GABARITO_ONTOLOGIA, SERVICO_OLARIA

    fichas_banco = {
        CHAVE_GABARITO_ONTOLOGIA: {
            "chave": CHAVE_GABARITO_ONTOLOGIA,
            "classe": "gabarito",
            "fornada": "019a0000-0000-7000-8000-000000000001",
            "dados": {},
            "ligacoes": {
                "saida": {
                    "apoia-se-em": [SERVICO_OLARIA],
                    "confere": ["capacidade:ontologia"],
                    "usa": ["shape"],
                }
            },
        },
        "gabarito:admissao": {
            "chave": "gabarito:admissao",
            "classe": "gabarito",
            "fornada": "019a0000-0000-7000-8000-000000000002",
            "dados": {"contra-o-que": ["construcao"]},
            "ligacoes": {
                "saida": {
                    "apoia-se-em": [SERVICO_LINT],
                    "trata-de": ["card", "componente"],
                    "usa": ["teste"],
                }
            },
        },
    }

    class _RetratoFalso:
        def consultar(self, _sql: str, uid: str) -> list[dict[str, Any]]:
            return [{"ficha": fichas_banco[uid]}]

    monkeypatch.setattr(
        "verificador.conteudos.ficha_da_chave",
        lambda _retrato, chave: SimpleNamespace(uuid=chave, chave=chave, chave_lida=chave, classe="gabarito")
        if chave in fichas_banco
        else None,
    )

    fb = FicharioBanco(_RetratoFalso())  # type: ignore[arg-type]
    regua_ont = fb.ler_regua(CHAVE_GABARITO_ONTOLOGIA)
    assert regua_ont is not None
    assert regua_ont.sobre == ("shape",)

    regua_adm = fb.ler_regua("gabarito:admissao")
    assert regua_adm is not None
    assert regua_adm.sobre == ("card", "componente")

    chamadas_olaria: list[str] = []

    def olaria_nao_deve_rodar(alvo: str, *, prazo_s: float = 60.0):
        chamadas_olaria.append(alvo)
        return (200, {"estado": "conforme", "erros": [], "versao": "v1"})

    vista = VistaVerificar(
        verbos_aceitam=frozenset({"casa"}),
        alcance_por_verbo={"casa": frozenset({"politica", "shape"})},
    )
    fichario = DubleFichario(
        reguas={CHAVE_GABARITO_ONTOLOGIA: regua_ont},
        alvos={
            "politica:0011": AlvoVerificado(chave="politica:0011", classe="politica", slug="0011"),
            "shape:politica": AlvoVerificado(chave="shape:politica", classe="shape", slug="politica"),
        },
    )
    amb = AmbienteVerificacao(vista=vista, fichario=fichario, executor_olaria=olaria_nao_deve_rodar)

    rc, stdout, stderr = _rodar(
        "casa",
        ["politica:0011", "--regua", CHAVE_GABARITO_ONTOLOGIA, "--json"],
        amb,
    )
    assert rc == 2
    assert stdout == ""
    assert _ler_recusa_stderr(stderr)["codigo"] == "regua-incompativel"
    assert chamadas_olaria == []

    rc_ok, stdout_ok, stderr_ok = _rodar(
        "casa",
        ["shape:politica", "--regua", CHAVE_GABARITO_ONTOLOGIA, "--json"],
        amb,
    )
    assert rc_ok == 0
    assert stderr_ok == ""
    assert json.loads(stdout_ok)["veredito"]["resultado"] == "sim"
    assert chamadas_olaria == ["shape:politica"]


def test_dt1628_suite_subida_e_teste_respeitam_orcamento_da_guarda_no_ambiente_padrao():
    """DT #1628: no ambiente padrão (prazo_s=60s), suite:subida usa o teto da guarda (1080s) e não 60s."""
    from verificador.executores.teste import _prazo_efetivo_suite
    from verificador.tipos import PRAZO_PADRAO_TESTE_S

    amb_padrao = AmbienteVerificacao()
    assert _prazo_efetivo_suite("suite:subida", amb_padrao) == 1080.0
    assert _prazo_efetivo_suite("suite:sincronizacao", amb_padrao) == 360.0
    assert _prazo_efetivo_suite("suite:regressivo", amb_padrao) == 1080.0
    assert _prazo_efetivo_suite("teste:verbo-lint", amb_padrao) == PRAZO_PADRAO_TESTE_S

    # Prazo explícito menor ou maior continua sendo obedecido à risca
    amb_curto = AmbienteVerificacao(prazo_s=12.5)
    assert _prazo_efetivo_suite("suite:subida", amb_curto) == 12.5
    assert _prazo_efetivo_suite("teste:verbo-lint", amb_curto) == 12.5
