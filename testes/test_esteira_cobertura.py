# sobre: componente:verbo-lint
# verifica: gabarito:cobertura
"""test_esteira_cobertura — predicados CB1 a CB4 do gabarito da cobertura (card #4503)."""
from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

HARNESS_ROOT = Path(__file__).resolve().parents[1]
if str(HARNESS_ROOT / "bin") not in sys.path:
    sys.path.insert(0, str(HARNESS_ROOT / "bin"))

from _lint.esteira import ContextoGuarda, FonteIndisponivel, julgar_esteira
from _lint.esteira_cobertura import PREDICADOS_COBERTURA
from _lint.lista import parse_lista

_GABARITO_COBERTURA = """\
# Gabarito da cobertura

Entidade: gabarito
Rev: 1

## Critérios

| # | alvo | o que confere | fonte | detector | severidade | cura |
|---|---|---|---|---|---|---|
| CB1 | componente | componente sem teste de comportamento | WELC | `predicado COMPONENTE_SEM_TESTE_COMPORTAMENTO` | bloqueante | Fiche teste comportamento. |
| CB2 | verbo | verbo com substrato sem teste de fronteira | esteira | `predicado VERBO_SEM_TESTE_FRONTEIRA` | bloqueante | Fiche teste fronteira. |
| CB3 | serviço | serviço na promoção sem teste | CD | `predicado SERVICO_SEM_TESTE_PROMOCAO` | bloqueante | Fiche teste composicao/fronteira. |
| CB4 | stack | stack na promoção sem teste composicao | CD | `predicado STACK_SEM_COBERTURA_COMPOSICAO` | bloqueante | Fiche teste composicao. |

## Cláusula da catraca

- **Escopo:** aplica-se a `CB1`, `CB2`, `CB3` e `CB4` unicamente para componente, serviço ou stack legados que ainda não ganharam a primeira ficha de teste exigida pelo critério.
- **Marca no veredito, herança no laudo e data de fim:** antes de `2026-12-31`, devolve `nao-sei` com marca da catraca.
"""


class DubleGit:
    def __init__(self, alterados: Sequence[str] = ()) -> None:
        self._alterados = list(alterados)

    def e_ancestral(self, _sha: str, _ref: str) -> bool:
        return True

    def arquivos_alterados(self, _base: str, _alvo: str) -> Sequence[str]:
        return list(self._alterados)

    def mensagens(self, _base: str, _alvo: str) -> Sequence[tuple[str, str]]:
        return ()

    def conteudo(self, _ref: str, _caminho: str) -> str | None:
        return None


class DubleFichario:
    def __init__(
        self,
        *,
        fichas: dict[str, Mapping[str, Any]] | None = None,
        testes: Sequence[Mapping[str, Any]] = (),
        componentes: Sequence[Mapping[str, Any]] = (),
        falhar: bool = False,
    ) -> None:
        self._fichas = dict(fichas or {})
        self._testes = list(testes)
        self._componentes = list(componentes)
        self._falhar = falhar

    def ficha(self, chave: str) -> Mapping[str, Any] | None:
        if self._falhar:
            raise FonteIndisponivel("fichário fora")
        return self._fichas.get(chave)

    def fichas_de_teste(self, _repositorio: str | None = None) -> Sequence[Mapping[str, Any]]:
        if self._falhar:
            raise FonteIndisponivel("fichário fora")
        return list(self._testes)

    def fichas_da_classe(self, classe: str, _repositorio: str | None = None) -> Sequence[Mapping[str, Any]]:
        if self._falhar:
            raise FonteIndisponivel("fichário fora")
        return list(self._componentes) if classe == "componente" else ()

    def vereditos(self, _familia: str, _sha: str) -> Sequence[Mapping[str, Any]]:
        return ()

    def decisoes_do_dono(self, _familia: str, _sha: str) -> Sequence[Mapping[str, Any]]:
        return ()


def _julgar(
    *,
    alvo: str,
    fichario: DubleFichario,
    alterados: Sequence[str] = (),
    hoje: date = date(2026, 12, 30),
) -> Any:
    lista = parse_lista(_GABARITO_COBERTURA)
    ctx = ContextoGuarda(
        familia="platafirma-harness",
        hoje=hoje,
        sha="abc123",
        sha_main="000111",
        alvo=alvo,
        fichario=fichario,
        git=DubleGit(alterados),
    )
    return julgar_esteira(lista, ctx, PREDICADOS_COBERTURA)


def test_cb1_componente_coberto_passa_e_legado_entra_na_catraca() -> None:
    comp = {"chave": "componente:leitura", "dados": {"caminho": ["lib/leitura"]}}
    com_teste = DubleFichario(
        componentes=[comp],
        testes=[
            {
                "chave": "teste:leitura",
                "dados": {"tipo-de-teste": ["comportamento"]},
                "ligacoes": {"saida": {"trata-de": ["componente:leitura"]}},
            }
        ],
    )
    res_ok = _julgar(alvo="componente:leitura", fichario=com_teste, alterados=["lib/leitura/retrato.py"])
    assert res_ok.apontamentos == ()
    assert res_ok.inconclusivo is False

    # Legado sem nenhuma ficha → catraca vigente antes de 2026-12-31
    sem_teste = DubleFichario(componentes=[comp])
    res_cat = _julgar(alvo="componente:leitura", fichario=sem_teste, alterados=["lib/leitura/retrato.py"])
    assert res_cat.inconclusivo is True
    assert res_cat.marca_catraca is True
    assert res_cat.data_fim == "2026-12-31"

    # Ficha retirada → bloqueante fora da catraca
    retirada = DubleFichario(
        componentes=[comp],
        testes=[
            {
                "chave": "teste:leitura",
                "situacao": "retirada",
                "dados": {"tipo-de-teste": ["comportamento"]},
                "ligacoes": {"saida": {"trata-de": ["componente:leitura"]}},
            }
        ],
    )
    res_ret = _julgar(alvo="componente:leitura", fichario=retirada, alterados=["lib/leitura/retrato.py"])
    assert res_ret.marca_catraca is False
    assert any(a.id == "CB1" and a.severidade == "bloqueante" for a in res_ret.apontamentos)


def test_cb1_componente_sem_caminho_gera_aviso_sem_barrar() -> None:
    sem_caminho = {"chave": "componente:sem-cam", "dados": {}}
    res = _julgar(alvo="componente:sem-cam", fichario=DubleFichario(componentes=[sem_caminho]), alterados=["a.py"])
    assert any(a.id == "CB1" and a.severidade == "aviso" for a in res.apontamentos)
    assert not any(a.severidade == "bloqueante" for a in res.apontamentos)


def test_cb2_verbo_com_substrato_sem_fronteira_barra_apos_retirada_e_passa_com_fronteira() -> None:
    verbo = {
        "chave": "componente:verbo-acervo",
        "dados": {"caminho": ["bin/acervo"]},
        "ligacoes": {"chegada": {"apoia-se-em": ["verbo:acervo"]}, "saida": {"le": ["substrato:rag"]}},
    }
    retirada = DubleFichario(
        componentes=[verbo],
        testes=[
            {
                "chave": "teste:verbo-acervo",
                "dados": {"tipo-de-teste": ["comportamento"]},
                "ligacoes": {"saida": {"trata-de": ["componente:verbo-acervo"]}},
            },
            {
                "chave": "teste:verbo-acervo--fronteira",
                "situacao": "retirada",
                "dados": {"tipo-de-teste": ["fronteira"]},
                "ligacoes": {"saida": {"trata-de": ["componente:verbo-acervo"]}},
            },
        ],
    )
    res_barra = _julgar(alvo="componente:verbo-acervo", fichario=retirada, alterados=["bin/acervo"])
    assert any(a.id == "CB2" and a.severidade == "bloqueante" for a in res_barra.apontamentos)

    coberto = DubleFichario(
        componentes=[verbo],
        testes=[
            {
                "chave": "teste:verbo-acervo",
                "dados": {"tipo-de-teste": ["comportamento"]},
                "ligacoes": {"saida": {"trata-de": ["componente:verbo-acervo"]}},
            },
            {
                "chave": "teste:verbo-acervo--fronteira",
                "dados": {"tipo-de-teste": ["fronteira"]},
                "ligacoes": {"saida": {"trata-de": ["componente:verbo-acervo"]}},
            },
        ],
    )
    res_ok = _julgar(alvo="componente:verbo-acervo", fichario=coberto, alterados=["bin/acervo"])
    assert not any(a.id == "CB2" for a in res_ok.apontamentos)


def test_cb3_e_cb4_promocao_da_stack_e_servicos() -> None:
    stack = {
        "chave": "stack:harness",
        "ligacoes": {"chegada": {"faz-parte-de": ["servico:harness:lint", "componente:leitura"]}},
    }
    # Sem testes vigentes mas com retiradas → bloqueantes em CB3 e CB4
    retiradas = DubleFichario(
        fichas={"stack:harness": stack},
        testes=[
            {
                "chave": "teste:lint-comp",
                "situacao": "retirada",
                "dados": {"tipo-de-teste": ["composicao"]},
                "ligacoes": {"saida": {"trata-de": ["servico:harness:lint"]}},
            },
            {
                "chave": "teste:harness-comp",
                "situacao": "retirada",
                "dados": {"tipo-de-teste": ["composicao"]},
                "ligacoes": {"saida": {"trata-de": ["stack:harness"]}},
            },
        ],
    )
    res_barra = _julgar(alvo="stack:harness", fichario=retiradas)
    ids_bloq = {a.id for a in res_barra.apontamentos if a.severidade == "bloqueante"}
    assert {"CB3", "CB4"} <= ids_bloq

    # Com teste de fronteira fornecedor no serviço e composição na stack → passa
    cobertos = DubleFichario(
        fichas={"stack:harness": stack},
        testes=[
            {
                "chave": "teste:lint-fronteira",
                "dados": {"tipo-de-teste": ["fronteira"]},
                "ligacoes": {"saida": {"trata-de": ["servico:harness:lint"]}},
            },
            {
                "chave": "teste:harness-comp",
                "dados": {"tipo-de-teste": ["composicao"]},
                "ligacoes": {"saida": {"trata-de": ["stack:harness"]}},
            },
        ],
    )
    res_ok = _julgar(alvo="stack:harness", fichario=cobertos)
    assert res_ok.apontamentos == ()
    assert res_ok.inconclusivo is False


def test_fichario_fora_do_ar_gera_inconclusivo_nos_quatro() -> None:
    res = _julgar(alvo="stack:harness", fichario=DubleFichario(falhar=True))
    assert res.inconclusivo is True
    assert res.marca_catraca is False
    assert {"CB3", "CB4"} <= set(res.nao_julgados)
