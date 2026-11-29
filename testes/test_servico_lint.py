# componente: servico:harness:lint
# verifica: ato:verificar
"""test_servico_lint — provas executáveis da alocação do serviço lint no harness (card #4501).

Cobre em memória, sem depender de Valkey, banco ou acervo no ar:
- um veredito por alvo, sem laudo, gravado no contexto efêmero antes do alvo seguinte
- recusa de --guarda na saída 2 com flag-invalida sem rodar detector
- recusa de seletor implícito na borda (--regua gabarito:, --regua guarda:admissao),
  na fachada (shape:gabarito) e no adaptador, todos na saída 2 sem rodar detector
- cláusula da catraca vigente antes da data de fim: nao-sei com marca e data no veredito e no contexto
- cláusula da catraca vencida na data de fim e após: nao, sem marca
- bloqueante fora da cláusula ao lado de item na catraca: nao, sem marca
- cláusula da catraca sem item ou sem data: não abre catraca, fecha nao e emite aviso
- reuso é da esteira: duas chamadas iguais rodam o detector duas vezes sem ler o contexto
- Valkey indisponível: mesmo veredito na saída 0, contexto nao-gravado e motivo no stderr
- GravadorValkey com cliente falso: chave sob sujeito, payload JSON e expiração declarada
"""
from __future__ import annotations

import io
import json
import sys
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import pytest

HARNESS_ROOT = Path(__file__).resolve().parents[1]
for _pasta in (HARNESS_ROOT / "lib", HARNESS_ROOT / "bin"):
    if str(_pasta) not in sys.path:
        sys.path.insert(0, str(_pasta))

from _lint.lista import parse_lista
from _lint.resultado import Apontamento as ApontamentoBruto
from _lint.servico import SERVICO_CHAVE, AlvoLint, ErroServicoLint, julgar
from cliente_io.recusa import Recusa
from verificador import (
    AlvoVerificado,
    AmbienteVerificacao,
    ReguaCasada,
    ReguaFicha,
    VistaVerificar,
    executar,
)
from verificador.borda import converter_chamada
from verificador.contexto import (
    CONTEXTO_GRAVADO,
    CONTEXTO_NAO_GRAVADO,
    EXPIRACAO_CONTEXTO_S,
    ErroContextoVeredito,
    GravadorValkey,
)
from verificador.executores.gabarito import executar_gabarito
from verificador.tipos import SERVICO_LINT, MarcaCatraca

_GABARITO_ADMISSAO_MD = """# Gabarito da admissão

Entidade: gabarito
Rev: 1

## Critérios

| # | alvo | o que confere | fonte | detector | severidade | cura |
|---|---|---|---|---|---|---|
| AD2 | commits do ramo | commit sem número de card | Standard for Public Code | `predicado COMMIT_SEM_CARD` | bloqueante | Inclua `#<card>` no commit. |
| AD3 | arquivo de teste | arquivo sem cabeçalho de vínculo | classe teste | `predicado TESTE_SEM_FICHA` | bloqueante | Declare o vínculo no cabeçalho. |

## Cláusula da catraca

- **Escopo:** vale apenas no item `AD3` para arquivo de teste legado não tocado.
- **Marca no veredito e data de fim:** antes de `2026-12-31`, devolve `nao-sei` com marca da catraca.
"""

_GABARITO_CATRACA_SEM_DATA_MD = """# Gabarito com catraca sem data

Rev: 1

## Critérios

| # | alvo | o que confere | detector | severidade | cura |
|---|---|---|---|---|---|
| AD3 | arquivo de teste | sem vínculo | `predicado TESTE_SEM_FICHA` | bloqueante | Declare o vínculo. |

## Cláusula da catraca

- Vale para `AD3`, mas sem data de fim declarada.
"""

_GABARITO_CATRACA_SEM_ITEM_MD = """# Gabarito com catraca sem item

Rev: 1

## Critérios

| # | alvo | o que confere | detector | severidade | cura |
|---|---|---|---|---|---|
| AD3 | arquivo de teste | sem vínculo | `predicado TESTE_SEM_FICHA` | bloqueante | Declare o vínculo. |

## Cláusula da catraca

- Sem item da tabela, apenas data `2026-12-31`.
"""


class DubleGravadorContexto:
    """Gravador em memória que registra escrita e proíbe leitura pelo lint."""

    def __init__(self, *, falhar_com: Exception | None = None) -> None:
        self._falhar_com = falhar_com
        self.gravacoes: list[dict[str, Any]] = []
        self.eventos: list[str] = []

    def gravar(
        self,
        chave: str,
        valor: Mapping[str, Any],
        *,
        sujeito: str,
        expiracao_s: int = EXPIRACAO_CONTEXTO_S,
    ) -> None:
        self.eventos.append(f"gravar:{valor.get('alvo', '')}")
        if self._falhar_com is not None:
            raise self._falhar_com
        self.gravacoes.append(
            {
                "chave": chave,
                "valor": dict(valor),
                "sujeito": sujeito,
                "expiracao_s": expiracao_s,
            }
        )

    def ler(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("o serviço de lint nunca pode ler o contexto efêmero")


class DubleFichario:
    """Fichário em memória para provar o fluxo pelo ato verificar."""

    def __init__(
        self,
        *,
        reguas: dict[str, ReguaFicha],
        alvos: dict[str, AlvoVerificado],
    ) -> None:
        self._reguas = dict(reguas)
        self._alvos = dict(alvos)
        self.leituras_regua: list[str] = []

    def ler_regua(self, chave: str) -> ReguaFicha | None:
        self.leituras_regua.append(chave)
        return self._reguas.get(chave)

    def regua_padrao(self, _classe: str) -> str | None:
        return None

    def ler_alvo(self, chave: str) -> AlvoVerificado | None:
        self.leituras_regua.append(f"alvo:{chave}")
        return self._alvos.get(chave)

    def linhagem_compativel(self, classe_alvo: str, sobre: Sequence[str]) -> bool:
        norm = classe_alvo.removeprefix("shape:")
        return any(s.removeprefix("shape:") == norm for s in sobre)


def _vista_ops() -> VistaVerificar:
    return VistaVerificar(
        verbos_aceitam=frozenset({"ops"}),
        alcance_por_verbo={"ops": frozenset({"componente", "repositorio"})},
    )


def _lista_admissao() -> dict[str, Any]:
    return parse_lista(_GABARITO_ADMISSAO_MD)


def _apontamento_ad3(*, na_catraca: bool = True) -> ApontamentoBruto:
    return ApontamentoBruto(
        arquivo="testes/test_legado.py",
        linha=1,
        o_que_fere="AD3 arquivo legado sem cabeçalho",
        cura="Declare o vínculo no cabeçalho.",
        severidade="bloqueante",
        id="AD3",
        na_catraca=na_catraca,
    )


def _julgar_admissao(
    achados: Sequence[ApontamentoBruto],
    *,
    hoje: date,
    lista: Mapping[str, Any] | None = None,
    gravador: DubleGravadorContexto | None = None,
    sessao: str = "sessao-catraca",
) -> tuple[Any, DubleGravadorContexto]:
    grav = gravador if gravador is not None else DubleGravadorContexto()
    vereditos = julgar(
        ["gabarito:admissao"],
        [AlvoLint(chave="repositorio:platafirma-harness", versao="deadbeef")],
        executor_detector=lambda _c, _s, _a: (list(achados), "rev1"),
        listas_reguas={"admissao": lista if lista is not None else _lista_admissao()},
        relogio=lambda: hoje,
        gravador_contexto=grav,
        sujeito="cadeira:engenharia",
        sessao=sessao,
    )
    assert len(vereditos) == 1
    return vereditos[0], grav


def test_um_veredito_por_alvo_sem_laudo_gravado_no_contexto_antes_do_proximo() -> None:
    gravador = DubleGravadorContexto()

    def detector(_classe: str, _slug: str, alvo: AlvoLint) -> tuple[list[ApontamentoBruto], str]:
        gravador.eventos.append(f"detector:{alvo.chave}")
        return [], "rev1"

    alvos = [
        AlvoLint(chave="componente:verificador", versao="aaa1111"),
        AlvoLint(chave="componente:lint", versao="bbb2222"),
    ]
    vereditos = julgar(
        ["gabarito:antipadroes-de-codigo"],
        alvos,
        executor_detector=detector,
        ambiente="casa/harness",
        gravador_contexto=gravador,
        sujeito="cadeira:engenharia",
        sessao="sessao-4501",
    )

    assert len(vereditos) == 2
    assert all(v.resultado == "sim" and v.constatacao == "conforme" for v in vereditos)
    assert all(v.contexto == CONTEXTO_GRAVADO for v in vereditos)
    assert not hasattr(vereditos[0], "laudo")

    # Cada veredito é gravado imediatamente ao fechar, antes de o alvo seguinte rodar.
    assert gravador.eventos == [
        "detector:componente:verificador",
        "gravar:componente:verificador",
        "detector:componente:lint",
        "gravar:componente:lint",
    ]

    assert len(gravador.gravacoes) == 2
    for veredito, grav, alvo in zip(vereditos, gravador.gravacoes, alvos, strict=True):
        assert grav["sujeito"] == "cadeira:engenharia"
        assert grav["expiracao_s"] == EXPIRACAO_CONTEXTO_S
        assert grav["chave"].startswith("veredito:")
        chave_julg = grav["chave"].removeprefix("veredito:")
        assert chave_julg == veredito.chave
        assert f"{alvo.chave}@{alvo.versao}" in chave_julg
        assert f"{SERVICO_CHAVE}@{veredito.versao_servico}" in chave_julg
        assert "gabarito:antipadroes-de-codigo@rev1" in chave_julg
        assert chave_julg.endswith("|casa/harness")
        val = grav["valor"]
        assert val["resultado"] == "sim"
        assert val["constatacao"] == "conforme"
        assert val["modo"] == "enquadrou"
        assert val["metodo"] == "deterministico"
        assert val["sessao"] == "sessao-4501"
        assert "marca_catraca" not in val


def test_flag_guarda_sai_2_com_flag_invalida_e_nao_roda_detector() -> None:
    rodou = False

    def detector(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal rodou
        rodou = True
        return [], "rev1"

    with pytest.raises(Recusa) as exc_info:
        converter_chamada("ops", ["componente:verificador", "--guarda", "admissao"])
    assert exc_info.value.saida == 2
    assert exc_info.value.codigo == "flag-invalida"

    fichario = DubleFichario(reguas={}, alvos={})
    amb = AmbienteVerificacao(
        vista=_vista_ops(),
        fichario=fichario,
        executor_lint=lambda r, a, prazo_s=60.0: julgar(r, a, prazo_s=prazo_s, executor_detector=detector),
    )
    out, err = io.StringIO(), io.StringIO()
    rc = executar("ops", ["componente:verificador", "--guarda", "admissao"], ambiente=amb, stdout=out, stderr=err)
    assert rc == 2
    assert json.loads(err.getvalue().strip())["codigo"] == "flag-invalida"
    assert not rodou
    assert fichario.leituras_regua == []


@pytest.mark.parametrize("regua_invalida", ["gabarito:", "guarda:admissao", "shape:gabarito"])
def test_seletor_implicito_recusado_na_borda_saida_2_sem_abrir_fichario(regua_invalida: str) -> None:
    rodou = False

    def detector(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal rodou
        rodou = True
        return [], "rev1"

    with pytest.raises(Recusa) as exc_info:
        converter_chamada("ops", ["componente:verificador", "--regua", regua_invalida])
    assert exc_info.value.saida == 2
    assert exc_info.value.codigo == "regua-incompativel"

    fichario = DubleFichario(reguas={}, alvos={})
    amb = AmbienteVerificacao(
        vista=_vista_ops(),
        fichario=fichario,
        executor_lint=lambda r, a, prazo_s=60.0: julgar(r, a, prazo_s=prazo_s, executor_detector=detector),
    )
    out, err = io.StringIO(), io.StringIO()
    rc = executar("ops", ["componente:verificador", "--regua", regua_invalida], ambiente=amb, stdout=out, stderr=err)
    assert rc == 2
    assert json.loads(err.getvalue().strip())["codigo"] == "regua-incompativel"
    assert not rodou
    assert fichario.leituras_regua == []


def test_seletor_implicito_recusado_na_fachada_e_no_adaptador_saida_2() -> None:
    rodou = False

    def detector(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal rodou
        rodou = True
        return [], "rev1"

    with pytest.raises(ErroServicoLint) as exc_info:
        julgar(
            ["shape:gabarito"],
            [AlvoLint(chave="componente:verificador", versao="abc123")],
            executor_detector=detector,
            gravador_contexto=DubleGravadorContexto(),
        )
    assert exc_info.value.saida == 2
    assert exc_info.value.codigo == "regua-incompativel"
    assert not rodou

    regua_impl = ReguaCasada(
        forma="gabarito",
        servico=SERVICO_LINT,
        reguas=(ReguaFicha(chave="gabarito:", forma="gabarito", garantido_por=SERVICO_LINT),),
    )
    with pytest.raises(Recusa) as exc_adap:
        executar_gabarito(
            regua_impl,
            [AlvoVerificado(chave="componente:verificador", classe="componente", slug="verificador")],
            AmbienteVerificacao(gravador_contexto=DubleGravadorContexto()),
        )
    assert exc_adap.value.saida == 2
    assert exc_adap.value.codigo == "regua-incompativel"


def test_alvo_na_catraca_antes_da_data_devolve_nao_sei_com_marca_no_veredito_e_contexto() -> None:
    lista = _lista_admissao()
    assert lista["catraca"] == {
        "presente": True,
        "itens": ["AD3"],
        "data_fim": "2026-12-31",
        "valida": True,
    }
    v, gravador = _julgar_admissao([_apontamento_ad3()], hoje=date(2026, 12, 30), lista=lista)

    assert v.resultado == "nao-sei"
    assert v.constatacao == "inconclusivo"
    assert v.marca_catraca == MarcaCatraca(itens=("AD3",), data_fim="2026-12-31")
    assert v.contexto == CONTEXTO_GRAVADO

    assert len(gravador.gravacoes) == 1
    grav = gravador.gravacoes[0]["valor"]
    assert grav["resultado"] == "nao-sei"
    assert grav["constatacao"] == "inconclusivo"
    assert grav["marca_catraca"] == {"itens": ["AD3"], "data_fim": "2026-12-31"}


def test_catraca_vencida_na_data_de_fim_fecha_nao_sem_marca() -> None:
    v, gravador = _julgar_admissao([_apontamento_ad3()], hoje=date(2026, 12, 31))

    assert v.resultado == "nao"
    assert v.constatacao == "divergente"
    assert v.marca_catraca is None
    assert "marca_catraca" not in gravador.gravacoes[0]["valor"]


def test_bloqueante_fora_da_clausula_ao_lado_de_ad3_fecha_nao_sem_marca() -> None:
    ad2 = ApontamentoBruto(
        arquivo="git:commit",
        linha=1,
        o_que_fere="AD2 commit sem número de card",
        cura="Inclua #<card> no commit.",
        severidade="bloqueante",
        id="AD2",
        na_catraca=False,
    )
    v, _gravador = _julgar_admissao([ad2, _apontamento_ad3()], hoje=date(2026, 12, 30))

    assert v.resultado == "nao"
    assert v.constatacao == "divergente"
    assert v.marca_catraca is None


@pytest.mark.parametrize("texto_md", [_GABARITO_CATRACA_SEM_DATA_MD, _GABARITO_CATRACA_SEM_ITEM_MD])
def test_clausula_catraca_incompleta_nao_abre_catraca_e_emite_aviso(texto_md: str) -> None:
    lista = parse_lista(texto_md)
    assert lista["catraca"]["presente"] is True
    assert lista["catraca"]["valida"] is False

    v, _gravador = _julgar_admissao([_apontamento_ad3()], hoje=date(2026, 12, 30), lista=lista)

    assert v.resultado == "nao"
    assert v.constatacao == "divergente"
    assert v.marca_catraca is None
    avisos = [a for a in v.apontamentos if a.severidade == "aviso"]
    assert any(a.item == "catraca" for a in avisos)


def test_reuso_e_da_esteira_duas_chamadas_iguais_rodam_detector_duas_vezes() -> None:
    chamadas = 0
    gravador = DubleGravadorContexto()

    def detector(_classe: str, _slug: str, _alvo: AlvoLint) -> tuple[list[ApontamentoBruto], str]:
        nonlocal chamadas
        chamadas += 1
        return [], "rev1"

    alvo = [AlvoLint(chave="componente:verificador", versao="sha-igual")]
    v1 = julgar(
        ["gabarito:antipadroes-de-codigo"],
        alvo,
        executor_detector=detector,
        ambiente="casa/harness",
        gravador_contexto=gravador,
        sujeito="cadeira:engenharia",
    )
    v2 = julgar(
        ["gabarito:antipadroes-de-codigo"],
        alvo,
        executor_detector=detector,
        ambiente="casa/harness",
        gravador_contexto=gravador,
        sujeito="cadeira:engenharia",
    )

    assert chamadas == 2
    assert v1[0].chave == v2[0].chave
    assert len(gravador.gravacoes) == 2


def test_valkey_fora_devolve_mesmo_veredito_com_contexto_nao_gravado_na_saida_0() -> None:
    gravador_falho = DubleGravadorContexto(falhar_com=ErroContextoVeredito("Valkey indisponível"))
    stderr_buf = io.StringIO()

    def _exec_lint(reguas: Sequence[str], alvos: Sequence[AlvoLint], *, prazo_s: float = 60.0) -> list[Any]:
        return julgar(
            reguas,
            alvos,
            prazo_s=prazo_s,
            executor_detector=lambda _c, _s, _a: ([], "rev1"),
            ambiente="casa/harness",
            gravador_contexto=gravador_falho,
            sujeito="cadeira:engenharia",
            stderr=stderr_buf,
        )

    fichario = DubleFichario(
        reguas={
            "gabarito:antipadroes-de-codigo": ReguaFicha(
                chave="gabarito:antipadroes-de-codigo",
                forma="gabarito",
                sobre=("shape:componente",),
                contra_o_que="construcao",
                garantido_por=SERVICO_LINT,
                versao="1",
            )
        },
        alvos={
            "componente:verificador": AlvoVerificado(
                chave="componente:verificador",
                classe="componente",
                slug="verificador",
                versao="abc9999",
            )
        },
    )
    amb = AmbienteVerificacao(
        vista=_vista_ops(),
        fichario=fichario,
        executor_lint=_exec_lint,
    )
    out, err = io.StringIO(), io.StringIO()
    rc = executar(
        "ops",
        ["componente:verificador", "--regua", "gabarito:antipadroes-de-codigo", "--json"],
        ambiente=amb,
        stdout=out,
        stderr=err,
    )

    assert rc == 0
    payload = json.loads(out.getvalue())
    assert payload["veredito"]["resultado"] == "sim"
    assert payload["veredito"]["constatacao"] == "conforme"
    item = payload["itens"][0]
    assert item["contexto"] == CONTEXTO_NAO_GRAVADO
    assert "componente:verificador@abc9999" in item["chave"]
    assert "nao-gravado" in stderr_buf.getvalue()
    assert "Valkey indisponível" in stderr_buf.getvalue()


def test_json_do_verificar_devolve_marca_catraca_chave_e_contexto() -> None:
    lista = _lista_admissao()
    gravador = DubleGravadorContexto()

    def _exec_lint(reguas: Sequence[str], alvos: Sequence[AlvoLint], *, prazo_s: float = 60.0) -> list[Any]:
        return julgar(
            reguas,
            alvos,
            prazo_s=prazo_s,
            executor_detector=lambda _c, _s, _a: (
                [
                    ApontamentoBruto(
                        arquivo="testes/test_legado.py",
                        linha=1,
                        o_que_fere="AD3 legado",
                        cura="Declare vínculo.",
                        severidade="bloqueante",
                        id="AD3",
                        na_catraca=True,
                    )
                ],
                "rev1",
            ),
            listas_reguas={"admissao": lista},
            relogio=lambda: date(2026, 12, 30),
            ambiente="casa/harness",
            gravador_contexto=gravador,
            sujeito="cadeira:engenharia",
        )

    fichario = DubleFichario(
        reguas={
            "gabarito:admissao": ReguaFicha(
                chave="gabarito:admissao",
                forma="gabarito",
                sobre=("shape:repositorio",),
                contra_o_que="construcao",
                garantido_por=SERVICO_LINT,
                versao="1",
            )
        },
        alvos={
            "repositorio:platafirma-harness": AlvoVerificado(
                chave="repositorio:platafirma-harness",
                classe="repositorio",
                slug="platafirma-harness",
                versao="cafe1234",
            )
        },
    )
    amb = AmbienteVerificacao(
        vista=_vista_ops(),
        fichario=fichario,
        executor_lint=_exec_lint,
    )
    out, err = io.StringIO(), io.StringIO()
    rc = executar(
        "ops",
        ["repositorio:platafirma-harness", "--regua", "gabarito:admissao", "--json"],
        ambiente=amb,
        stdout=out,
        stderr=err,
    )

    assert rc == 0
    payload = json.loads(out.getvalue())
    assert payload["veredito"]["resultado"] == "nao-sei"
    assert payload["veredito"]["marca_catraca"] == {"itens": ["AD3"], "data_fim": "2026-12-31"}
    item = payload["itens"][0]
    assert item["marca_catraca"] == {"itens": ["AD3"], "data_fim": "2026-12-31"}
    assert item["contexto"] == CONTEXTO_GRAVADO
    assert "repositorio:platafirma-harness@cafe1234" in item["chave"]


def test_gravador_valkey_grava_sob_sujeito_com_expiracao_e_traduz_erro() -> None:
    salvos: list[tuple[str, str, int | None]] = []

    class ClienteFalso:
        def set(self, name: str, value: str, *, ex: int | None = None) -> None:
            salvos.append((name, value, ex))

    grav = GravadorValkey(cliente=ClienteFalso())
    grav.gravar("veredito:alvo@sha|srv@v|reg@v|casa/harness", {"resultado": "sim"}, sujeito="cadeira:engenharia")

    assert len(salvos) == 1
    nome, bruto, ttl = salvos[0]
    assert nome == "cadeira:engenharia:veredito:alvo@sha|srv@v|reg@v|casa/harness"
    assert json.loads(bruto) == {"resultado": "sim"}
    assert ttl == EXPIRACAO_CONTEXTO_S

    class ClienteQuebrado:
        def set(self, _name: str, _value: str, *, ex: int | None = None) -> None:
            raise ConnectionError("sem conexão")

    grav_quebrado = GravadorValkey(cliente=ClienteQuebrado())
    with pytest.raises(ErroContextoVeredito):
        grav_quebrado.gravar("veredito:k", {"resultado": "sim"}, sujeito="cadeira:engenharia")
