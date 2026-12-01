# sobre: componente:verbo-lint
"""test_gabaritos_esteira — aceite dos gabaritos admissao, release e cobertura na fachada julgar (card #4503)."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import pytest

HARNESS_ROOT = Path(__file__).resolve().parents[1]
for _pasta in (HARNESS_ROOT / "bin", HARNESS_ROOT / "lib"):
    if str(_pasta) not in sys.path:
        sys.path.insert(0, str(_pasta))

from _lint.servico import AlvoLint, ErroServicoLint, VereditoLint, _LeitorGitReal, julgar
from verificador.executores.gabarito import executar_gabarito
from verificador.tipos import (
    SERVICO_LINT,
    AlvoVerificado,
    AmbienteVerificacao,
    MarcaCatraca,
    ReguaCasada,
    ReguaFicha,
)


class _GravadorMemoria:
    def __init__(self) -> None:
        self.gravados: list[tuple[str, Any]] = []

    def gravar(self, chave: str, registro: Any, **_kwargs: Any) -> None:
        self.gravados.append((chave, registro))

_GABARITO_ADMISSAO = """\
# Gabarito da admissão

Entidade: gabarito
Rev: 1

## Critérios

| # | alvo | o que confere | fonte | detector | severidade | cura |
|---|---|---|---|---|---|---|
| AD1 | card | o card vinculado ao ramo não está no estágio `em-execucao` | caminho da mudança | `predicado CARD_FORA_DE_EXECUCAO` | bloqueante | Mova o card para `em-execucao`. |
| AD2 | commits do ramo | commit exclusivo do ramo não cita o número do card na mensagem | Standard for Public Code | `predicado COMMIT_SEM_CARD` | bloqueante | Inclua `#<card>` na mensagem. |
| AD3 | arquivo de teste | arquivo coletado pelo runner não traz cabeçalho de vínculo resolvido | classe teste | `predicado TESTE_SEM_FICHA` | bloqueante | Declare vínculo no cabeçalho. |
| AD4 | arquivo de teste | arquivo declara mais de um par `(sobre, verifica)` ou chave inexistente | classe teste | `predicado TESTE_VINCULO_INVALIDO` | bloqueante | Deixe um par válido. |
| AD5 | ficha de teste | ficha de teste não tem arquivo presente e coletado pelo runner | classe teste | `predicado FICHA_SEM_ARQUIVO_COLETADO` | bloqueante | Restaure o arquivo. |
| AD6 | arquivo de teste | diff silencia teste sem declaração no card nem quarentena vigente | WELC | `predicado TESTE_SILENCIADO_CALADO` | bloqueante | Remova a supressão. |

## Cláusula da catraca

- **Escopo:** vale apenas no item `AD3` para arquivo de teste legado que já estava na `main` e não foi criado nem modificado pelo diff do ramo. Arquivo de teste novo ou alterado cumpre `AD3` integralmente desde o primeiro commit.
- **Marca no veredito e data de fim:** quando apenas arquivos legados não tocados caem em `AD3` antes da data de fim da transição da casa (`2026-12-31`), o `servico:harness:lint` devolve `nao-sei` gravando a marca da catraca e a data de fim no próprio veredito (`nao-sei-na-catraca`).
"""

_GABARITO_RELEASE = """\
# Gabarito da release

Entidade: gabarito
Rev: 1

## Famílias sujeitas aos três vereditos da esteira

- `platafirma-conhecimento`
- `platafirma-core`
- `platafirma-harness`
- `platafirma-motor`
- `platafirma-posto`
- `platafirma-rastreador`
- `platafirma-ui`

A família `platafirma-casa` fica fora desta lista.

## Critérios

| # | alvo | o que confere | fonte | detector | severidade | cura |
|---|---|---|---|---|---|---|
| RL1 | revisão da release | o `sha` não pertence à linhagem da `main` | ciclo da release | `predicado REVISAO_FORA_DA_MAIN` | bloqueante | Junte na main. |
| RL2 | árvore da revisão | em família listada acima, falta veredito `sim` (ou catraca/escape) nas três guardas | Esteira da casa | `predicado ARVORE_SEM_TRES_SINS` | bloqueante | Despache a esteira. |
| RL3 | árvore da release | imagem, trava ou artefato compilado sem digest/hash, ou verbo inválido | NIST SP 800-204D | `predicado PARTE_SEM_DIGEST_OU_HASH` | bloqueante | Pine digest/hash. |
| RL4 | stack | stack sem volta por `revert` ou link simbólico fora da raiz | BSRS | `predicado STACK_SEM_VOLTA_OU_CONFINAMENTO` | bloqueante | Descreva a volta. |
| RL5 | migração de schema | migração sem `sim` prévio do dono ou incompatível com código anterior | DBRE | `predicado MIGRACAO_SEM_SIM_DO_DONO` | bloqueante | Peça sim do dono. |
| RL6 | cobertura da stack | stack de família listada sem ficha de teste do tipo `composicao` | classe teste | `predicado STACK_SEM_TESTE_COMPOSICAO` | bloqueante | Cadastre teste composicao. |

## Cláusula da catraca

- **Escopo:** vale apenas no item `RL6` para stack legada que ainda não recebeu a primeira ficha de teste de composição no catálogo. Os itens `RL1` a `RL5` nunca entram na catraca.
- **Marca no veredito e data de fim:** antes da data de fim da transição (`2026-12-31`), a ausência do primeiro teste de composição em `RL6` sai como `nao-sei` com marca da catraca e data de fim gravadas no veredito.
"""

_GABARITO_COBERTURA = """\
# Gabarito da cobertura

Entidade: gabarito
Rev: 1

## Critérios

| # | alvo | o que confere | fonte | detector | severidade | cura |
|---|---|---|---|---|---|---|
| CB1 | componente alterado | componente alterado sem ficha de teste do tipo `comportamento` | WELC | `predicado COMPONENTE_SEM_TESTE_COMPORTAMENTO` | bloqueante | Escreva teste comportamento. |
| CB2 | componente de verbo | verbo com substrato sem ficha de teste do tipo `fronteira` | Esteira da casa | `predicado VERBO_SEM_TESTE_FRONTEIRA` | bloqueante | Escreva teste fronteira. |
| CB3 | serviço na promoção | serviço na stack sem ficha de `composicao` nem `fronteira` fornecedora | CD | `predicado SERVICO_SEM_TESTE_PROMOCAO` | bloqueante | Escreva teste promoção. |
| CB4 | stack na promoção | stack em promoção sem ficha de teste do tipo `composicao` | CD | `predicado STACK_SEM_COBERTURA_COMPOSICAO` | bloqueante | Escreva teste composicao. |

## Cláusula da catraca

- **Escopo:** aplica-se a `CB1`, `CB2`, `CB3` e `CB4` unicamente para componente, serviço ou stack legados que ainda não ganharam a primeira ficha de teste exigida pelo critério.
- **Marca no veredito, herança no laudo e data de fim:** antes de `2026-12-31`, devolve `nao-sei` com marca da catraca e data de fim.
"""

_DIGEST_OK = "sha256:" + "b" * 64


def _instalar_acervo_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extras: dict[str, str] | None = None) -> None:
    mapa = {
        "admissao": _GABARITO_ADMISSAO,
        "release": _GABARITO_RELEASE,
        "cobertura": _GABARITO_COBERTURA,
    }
    if extras:
        mapa.update(extras)
    dados_arq = tmp_path / "gabaritos_fixture.json"
    dados_arq.write_text(json.dumps(mapa, ensure_ascii=False), encoding="utf-8")
    script = tmp_path / "acervo_fixture.py"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"mapa = json.loads(open({str(dados_arq)!r}, encoding='utf-8').read())\n"
        "chave = sys.argv[-1] if sys.argv else ''\n"
        "if chave in mapa:\n"
        "    print(mapa[chave])\n"
        "    sys.exit(0)\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PF_LINT_ACERVO", str(script))


class DubleFichario:
    def __init__(
        self,
        *,
        fichas: dict[str, Mapping[str, Any]] | None = None,
        testes: Sequence[Mapping[str, Any]] = (),
        componentes: Sequence[Mapping[str, Any]] = (),
        vereditos: Sequence[Mapping[str, Any]] = (),
        decisoes: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        self._fichas = dict(fichas or {})
        self._testes = list(testes)
        self._componentes = list(componentes)
        self._vereditos = list(vereditos)
        self._decisoes = list(decisoes)

    def ficha(self, chave: str) -> Mapping[str, Any] | None:
        return self._fichas.get(chave)

    def fichas_de_teste(self, _repositorio: str | None = None) -> Sequence[Mapping[str, Any]]:
        return list(self._testes)

    def fichas_da_classe(self, classe: str, _repositorio: str | None = None) -> Sequence[Mapping[str, Any]]:
        return list(self._componentes) if classe == "componente" else ()

    def vereditos(self, _familia: str, _sha: str) -> Sequence[Mapping[str, Any]]:
        return list(self._vereditos)

    def decisoes_do_dono(self, _familia: str, _sha: str) -> Sequence[Mapping[str, Any]]:
        return list(self._decisoes)


class DubleRastreador:
    def __init__(self, estados: dict[str, str] | None = None, textos: dict[str, str] | None = None) -> None:
        self._estados = dict(estados or {})
        self._textos = dict(textos or {})

    def estado(self, card: str) -> str | None:
        return self._estados.get(card)

    def texto_do_card(self, card: str) -> str | None:
        return self._textos.get(card, "")


GitFixture = _LeitorGitReal


def _iniciar_repo(pasta: Path, arquivos: dict[str, str]) -> tuple[Path, str]:
    pasta.mkdir(parents=True, exist_ok=True)
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "t@local"],
        ["git", "config", "user.name", "T"],
    ):
        subprocess.run(cmd, cwd=pasta, check=True, capture_output=True)
    for rel, texto in arquivos.items():
        arq = pasta / rel
        arq.parent.mkdir(parents=True, exist_ok=True)
        arq.write_text(texto, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=pasta, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=pasta, check=True, capture_output=True)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=pasta, text=True).strip()
    return pasta, sha


def _commitar(pasta: Path, arquivos: dict[str, str], msg: str) -> str:
    for rel, texto in arquivos.items():
        arq = pasta / rel
        arq.parent.mkdir(parents=True, exist_ok=True)
        arq.write_text(texto, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=pasta, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=pasta, check=True, capture_output=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=pasta, text=True).strip()


def _tres_sins() -> list[dict[str, Any]]:
    return [
        {"guarda": "admissao", "resultado": "sim"},
        {"guarda": "sincronizacao", "resultado": "sim"},
        {"guarda": "subida", "resultado": "sim"},
    ]


# ------------------------------------------------------------------ Aceite: release (RL1 a RL6)


def test_release_sem_sim_da_sincronizacao_barra_e_casa_passa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _instalar_acervo_fixture(tmp_path, monkeypatch)
    repo, sha = _iniciar_repo(
        tmp_path / "repo",
        {"compose.yml": f"services:\n  app:\n    image: ghcr.io/pf/app@{_DIGEST_OK}\n"},
    )
    fichario_sem_sync = DubleFichario(
        fichas={"stack:harness": {"dados": {"volta": "revert na main"}}},
        testes=[
            {
                "chave": "teste:harness-comp",
                "dados": {"tipo-de-teste": ["composicao"]},
                "ligacoes": {"saida": {"trata-de": ["stack:harness"]}},
            }
        ],
        vereditos=[{"guarda": "admissao", "resultado": "sim"}, {"guarda": "subida", "resultado": "sim"}],
    )
    alvo_harness = AlvoLint(
        chave=f"release:harness:{sha}",
        raiz=repo,
        familia="platafirma-harness",
        sha=sha,
        sha_main="main",
    )
    vereditos_h = julgar(
        ["gabarito:release"],
        [alvo_harness],
        fichario=fichario_sem_sync,
        git=GitFixture(repo),
        hoje=date(2026, 12, 30),
    )
    assert vereditos_h[0].resultado == "nao"
    assert any(a.item == "RL2" and a.severidade == "bloqueante" for a in vereditos_h[0].apontamentos)

    # Caso (b): platafirma-casa sem os três sins → RL2 não aponta e release fecha sim
    alvo_casa = AlvoLint(
        chave=f"release:casa:{sha}",
        raiz=repo,
        familia="platafirma-casa",
        sha=sha,
        sha_main="main",
    )
    fichario_casa = DubleFichario(fichas={"stack:casa": {"dados": {"volta": "revert na main"}}})
    vereditos_c = julgar(
        ["gabarito:release"],
        [alvo_casa],
        fichario=fichario_casa,
        git=GitFixture(repo),
        hoje=date(2026, 12, 30),
    )
    assert vereditos_c[0].resultado == "sim"
    assert not any(a.item == "RL2" for a in vereditos_c[0].apontamentos)


def test_release_barra_rl1_rl3_rl4_rl5_rl6_e_passa_conforme(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _instalar_acervo_fixture(tmp_path, monkeypatch)
    repo, sha_ant = _iniciar_repo(
        tmp_path / "repo_rl",
        {
            "app/dao.py": 'SQL = "SELECT col_velha FROM tabela"\n',
            "compose.yml": f"services:\n  app:\n    image: ghcr.io/pf/app@{_DIGEST_OK}\n",
        },
    )
    # Conforme na main
    fichario_ok = DubleFichario(
        fichas={"stack:harness": {"dados": {"volta": "revert na main"}}},
        testes=[
            {
                "chave": "teste:harness-comp",
                "dados": {"tipo-de-teste": ["composicao"]},
                "ligacoes": {"saida": {"trata-de": ["stack:harness"]}},
            }
        ],
        vereditos=_tres_sins(),
    )
    v_ok = julgar(
        ["gabarito:release"],
        [AlvoLint(chave=f"release:harness:{sha_ant}", raiz=repo, familia="platafirma-harness", sha=sha_ant, sha_main="main")],
        fichario=fichario_ok,
        git=GitFixture(repo),
        hoje=date(2026, 12, 30),
    )
    assert v_ok[0].resultado == "sim"

    # (e) RL4: stack sem volta descrita → nao
    fichario_sem_volta = DubleFichario(
        fichas={"stack:harness": {"dados": {}}},
        testes=fichario_ok.fichas_de_teste(),
        vereditos=_tres_sins(),
    )
    v_rl4 = julgar(
        ["gabarito:release"],
        [AlvoLint(chave=f"release:harness:{sha_ant}", raiz=repo, familia="platafirma-harness", sha=sha_ant, sha_main="main")],
        fichario=fichario_sem_volta,
        git=GitFixture(repo),
        hoje=date(2026, 12, 30),
    )
    assert v_rl4[0].resultado == "nao"
    assert any(a.item == "RL4" for a in v_rl4[0].apontamentos)

    # (f) RL5: migração que remove coluna citada pelo código anterior → nao
    sha_drop = _commitar(
        repo,
        {"migrations/001_drop.sql": "ALTER TABLE tabela DROP COLUMN col_velha;\n"},
        "#4503: drop coluna",
    )
    fichario_sim_mig = DubleFichario(
        fichas={"stack:harness": {"dados": {"volta": "revert na main"}}},
        testes=fichario_ok.fichas_de_teste(),
        vereditos=_tres_sins(),
        decisoes=[{"tipo": "migracao", "resultado": "sim"}],
    )
    v_rl5 = julgar(
        ["gabarito:release"],
        [
            AlvoLint(
                chave=f"release:harness:{sha_drop}",
                raiz=repo,
                familia="platafirma-harness",
                sha=sha_drop,
                sha_main="main",
                sha_anterior=sha_ant,
            )
        ],
        fichario=fichario_sim_mig,
        git=GitFixture(repo),
        hoje=date(2026, 12, 30),
    )
    assert v_rl5[0].resultado == "nao"
    assert any(a.item == "RL5" for a in v_rl5[0].apontamentos)

    # RL1 (revisão fora da main) + RL3 (artefato compilado de pipeline sem digest) + RL6 (ficha retirada)
    subprocess.run(["git", "checkout", "-b", "fora-main"], cwd=repo, check=True, capture_output=True)
    sha_fora = _commitar(
        repo,
        {"registro/pipelines/quebrado.yaml": "pipeline: quebrado\n"},
        "#4503: pipeline sem digest",
    )
    fichario_retirada = DubleFichario(
        fichas={"stack:harness": {"dados": {"volta": "revert na main"}}},
        testes=[
            {
                "chave": "teste:harness-comp",
                "situacao": "retirada",
                "dados": {"tipo-de-teste": ["composicao"]},
                "ligacoes": {"saida": {"trata-de": ["stack:harness"]}},
            }
        ],
        vereditos=_tres_sins(),
    )
    v_multi = julgar(
        ["gabarito:release"],
        [AlvoLint(chave=f"release:harness:{sha_fora}", raiz=repo, familia="platafirma-harness", sha=sha_fora, sha_main=sha_drop)],
        fichario=fichario_retirada,
        git=GitFixture(repo),
        hoje=date(2026, 12, 30),
    )
    ids = {a.item for a in v_multi[0].apontamentos if a.severidade == "bloqueante"}
    assert {"RL1", "RL3", "RL6"} <= ids


# ------------------------------------------------------------------ Aceite: admissão (AD1 a AD6)


def test_admissao_novo_barra_legado_catraca_e_conforme_passa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _instalar_acervo_fixture(tmp_path, monkeypatch)

    # Conforme
    repo_ok, sha_m = _iniciar_repo(
        tmp_path / "adm_ok",
        {"testes/test_ok.py": "# sobre: componente:alfa\ndef test_ok():\n    assert True\n"},
    )
    sha_ok = _commitar(repo_ok, {"README.md": "ok\n"}, "#4503: doc")
    fich_ok = DubleFichario(
        fichas={"componente:alfa": {}},
        testes=[{"chave": "teste:alfa", "arquivo": "testes/test_ok.py"}],
    )
    v_ok = julgar(
        ["gabarito:admissao"],
        [AlvoLint(chave="repositorio:platafirma-harness", raiz=repo_ok, familia="platafirma-harness", card="4503", sha=sha_ok, sha_main=sha_m)],
        fichario=fich_ok,
        rastreador=DubleRastreador({"4503": "em-execucao"}),
        git=GitFixture(repo_ok),
        hoje=date(2026, 12, 30),
    )
    assert v_ok[0].resultado == "sim"

    # (c) Arquivo novo sem cabeçalho → AD3 nao
    sha_novo = _commitar(repo_ok, {"testes/test_sem_cab.py": "def test_x():\n    assert True\n"}, "#4503: teste sem cab")
    v_novo = julgar(
        ["gabarito:admissao"],
        [AlvoLint(chave="repositorio:platafirma-harness", raiz=repo_ok, familia="platafirma-harness", card="4503", sha=sha_novo, sha_main=sha_m)],
        fichario=fich_ok,
        rastreador=DubleRastreador({"4503": "em-execucao"}),
        git=GitFixture(repo_ok),
        hoje=date(2026, 12, 30),
    )
    assert v_novo[0].resultado == "nao"
    assert v_novo[0].marca_catraca is None
    assert any(a.item == "AD3" and a.severidade == "bloqueante" for a in v_novo[0].apontamentos)

    # (d) Arquivo legado não tocado: antes da data → nao-sei com marca; depois → nao-sei sem marca
    repo_leg, sha_ml = _iniciar_repo(tmp_path / "adm_leg", {"testes/test_legado.py": "def test_old():\n    assert True\n"})
    sha_l = _commitar(repo_leg, {"README.md": "outro\n"}, "#4503: toca doc")
    alvo_leg = AlvoLint(chave="repositorio:platafirma-harness", raiz=repo_leg, familia="platafirma-harness", card="4503", sha=sha_l, sha_main=sha_ml)

    v_antes = julgar(
        ["gabarito:admissao"],
        [alvo_leg],
        fichario=DubleFichario(),
        rastreador=DubleRastreador({"4503": "em-execucao"}),
        git=GitFixture(repo_leg),
        gravador_contexto=_GravadorMemoria(),
        hoje=date(2026, 12, 30),
    )
    assert v_antes[0].resultado == "nao-sei"
    assert v_antes[0].marca_catraca == MarcaCatraca(itens=("AD3",), data_fim="2026-12-31")

    v_depois = julgar(
        ["gabarito:admissao"],
        [alvo_leg],
        fichario=DubleFichario(),
        rastreador=DubleRastreador({"4503": "em-execucao"}),
        git=GitFixture(repo_leg),
        gravador_contexto=_GravadorMemoria(),
        hoje=date(2027, 1, 1),
    )
    assert v_depois[0].resultado == "nao-sei"
    assert v_depois[0].marca_catraca is None


def test_admissao_barra_ad1_ad2_ad4_ad5_ad6(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _instalar_acervo_fixture(tmp_path, monkeypatch)
    repo, sha_m = _iniciar_repo(
        tmp_path / "adm_erros",
        {"testes/test_sil.py": "# sobre: componente:alfa\ndef test_a():\n    assert 1 == 1\n"},
    )
    sha_e = _commitar(
        repo,
        {
            "testes/test_sil.py": "# sobre: componente:alfa\n# sobre: componente:beta\nimport pytest\n@pytest.mark.skip\ndef test_a():\n    pass\n"
        },
        "mensagem sem numero de card",
    )
    fich = DubleFichario(
        fichas={"componente:alfa": {}},
        testes=[{"chave": "teste:sumido", "arquivo": "testes/test_nao_existe.py"}],
    )
    v = julgar(
        ["gabarito:admissao"],
        [AlvoLint(chave="repositorio:platafirma-harness", raiz=repo, familia="platafirma-harness", card="4503", sha=sha_e, sha_main=sha_m)],
        fichario=fich,
        rastreador=DubleRastreador({"4503": "priorizada"}),
        git=GitFixture(repo),
        hoje=date(2026, 12, 30),
    )
    assert v[0].resultado == "nao"
    ids = {a.item for a in v[0].apontamentos if a.severidade == "bloqueante"}
    assert {"AD1", "AD2", "AD4", "AD5", "AD6"} <= ids


# ------------------------------------------------------------------ Aceite: cobertura e verificador


def test_cobertura_catraca_antes_e_depois_conforme_e_repasso_verificador(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _instalar_acervo_fixture(tmp_path, monkeypatch)
    repo, sha_m = _iniciar_repo(tmp_path / "cob", {"lib/leitura/a.py": "x = 1\n"})
    sha_c = _commitar(repo, {"lib/leitura/a.py": "x = 2\n"}, "#4503: altera leitura")
    comp = {"chave": "componente:leitura", "dados": {"caminho": ["lib/leitura"]}}
    alvo = AlvoLint(chave="componente:leitura", raiz=repo, familia="platafirma-harness", sha=sha_c, sha_main=sha_m)

    # Legado sem ficha antes da data → nao-sei com marca_catraca e data_fim
    v_cat = julgar(
        ["gabarito:cobertura"],
        [alvo],
        fichario=DubleFichario(componentes=[comp]),
        git=GitFixture(repo),
        gravador_contexto=_GravadorMemoria(),
        hoje=date(2026, 12, 30),
    )
    assert v_cat[0].resultado == "nao-sei"
    assert v_cat[0].marca_catraca == MarcaCatraca(itens=("CB1",), data_fim="2026-12-31")

    # Depois da data → nao-sei sem marca
    v_exp = julgar(
        ["gabarito:cobertura"],
        [alvo],
        fichario=DubleFichario(componentes=[comp]),
        git=GitFixture(repo),
        gravador_contexto=_GravadorMemoria(),
        hoje=date(2027, 1, 1),
    )
    assert v_exp[0].resultado == "nao-sei"
    assert v_exp[0].marca_catraca is None

    # Conforme → sim
    fich_ok = DubleFichario(
        componentes=[comp],
        testes=[
            {
                "chave": "teste:leitura",
                "dados": {"tipo-de-teste": ["comportamento"]},
                "ligacoes": {"saida": {"trata-de": ["componente:leitura"]}},
            }
        ],
    )
    v_ok = julgar(
        ["gabarito:cobertura"],
        [alvo],
        fichario=fich_ok,
        git=GitFixture(repo),
        gravador_contexto=_GravadorMemoria(),
        hoje=date(2026, 12, 30),
    )
    assert v_ok[0].resultado == "sim"

    # Repasse da marca e data_fim no adaptador do verificador (`VereditoItem`)
    regua_casada = ReguaCasada(
        forma="gabarito",
        servico=SERVICO_LINT,
        reguas=(ReguaFicha(chave="gabarito:cobertura", forma="gabarito", garantido_por=SERVICO_LINT),),
    )
    marca = MarcaCatraca(itens=("CB1",), data_fim="2026-12-31")
    amb = AmbienteVerificacao(
        executor_lint=lambda _reguas, _alvos, prazo_s=60.0: [
            VereditoLint(
                alvo="componente:leitura",
                resultado="nao-sei",
                constatacao="inconclusivo",
                modo="enquadrou",
                apontamentos=(),
                nao_julgados=(),
                motor=SERVICO_LINT,
                versao_servico="sha1",
                versao_regua="cobertura@rev1",
                marca_catraca=marca,
            )
        ]
    )
    itens = executar_gabarito(
        regua_casada,
        [AlvoVerificado(chave="componente:leitura", classe="componente", slug="leitura")],
        amb,
    )
    assert itens[0].marca_catraca == marca
    dicionario = itens[0].como_dict()
    assert dicionario["marca_catraca"] == {"itens": ["CB1"], "data_fim": "2026-12-31"}


def test_alvo_incompleto_e_catraca_mal_formada_saem_1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _instalar_acervo_fixture(
        tmp_path,
        monkeypatch,
        extras={
            "admissao": (
                "# Gabarito quebrado\n\nRev: 1\n\n"
                "| # | alvo | o que confere | detector | severidade | cura |\n"
                "|---|---|---|---|---|---|\n"
                "| AD1 | card | x | `predicado CARD_FORA_DE_EXECUCAO` | bloqueante | c |\n\n"
                "## Cláusula da catraca\n\n- **Escopo:** `AD1`.\n- **Marca no veredito:** sem data.\n"
            )
        },
    )
    with pytest.raises(ErroServicoLint) as exc_fam:
        julgar(["gabarito:admissao"], [AlvoLint(chave="x", sha="abc123")])
    assert exc_fam.value.saida == 1
    assert "familia" in exc_fam.value.detalhe

    with pytest.raises(ErroServicoLint) as exc_sha:
        julgar(["gabarito:admissao"], [AlvoLint(chave="x", familia="platafirma-harness")])
    assert exc_sha.value.saida == 1
    assert "sha" in exc_sha.value.detalhe

    with pytest.raises(ErroServicoLint) as exc_cat:
        julgar(
            ["gabarito:admissao"],
            [AlvoLint(chave="x", raiz=tmp_path, familia="platafirma-harness", sha="abc123")],
            hoje=date(2026, 12, 30),
        )
    assert exc_cat.value.saida == 1


def test_dt1613_ad6_usa_merge_base_quando_main_avanca(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _instalar_acervo_fixture(tmp_path, monkeypatch)
    repo, _sha_base = _iniciar_repo(
        tmp_path / "repo_ad6_mb",
        {
            "app.py": "VAL = 1\n",
            "testes/test_app.py": (
                "# sobre: componente:app\n"
                "def test_ok():\n"
                "    assert 1 == 1\n"
            ),
        },
    )
    # Ramo do card nasce na base e altera apenas app.py
    subprocess.run(["git", "checkout", "-b", "fabrica/4503"], cwd=repo, check=True, capture_output=True)
    sha_ramo = _commitar(repo, {"app.py": "VAL = 2\n"}, "#4503: ajusta app")

    # Enquanto isso, main avança acrescentando asserções em test_app.py e novo teste
    subprocess.run(["git", "checkout", "main"], cwd=repo, check=True, capture_output=True)
    sha_main_avancada = _commitar(
        repo,
        {
            "testes/test_app.py": (
                "# sobre: componente:app\n"
                "def test_ok():\n"
                "    assert 1 == 1\n"
                "    assert 2 == 2\n"
            ),
            "testes/test_outro.py": (
                "# sobre: componente:app\n"
                "def test_outro():\n"
                "    assert True\n"
            ),
        },
        "#4504: avanca main",
    )
    subprocess.run(["git", "checkout", "fabrica/4503"], cwd=repo, check=True, capture_output=True)

    fich = DubleFichario(fichas={"componente:app": {"chave": "componente:app"}})
    rast = DubleRastreador({"4503": "em-execucao"})
    alvo = AlvoLint(
        chave="repositorio:platafirma-harness",
        raiz=repo,
        familia="platafirma-harness",
        card="4503",
        sha=sha_ramo,
        sha_main=sha_main_avancada,
    )
    vereditos = julgar(
        ["gabarito:admissao"],
        [alvo],
        fichario=fich,
        rastreador=rast,
        git=GitFixture(repo),
        gravador_contexto=_GravadorMemoria(),
        hoje=date(2026, 12, 30),
    )
    assert vereditos[0].resultado == "sim", vereditos[0].apontamentos
    assert not any(a.item == "AD6" for a in vereditos[0].apontamentos)

    # Silenciamento real no ramo continua bloqueado por AD6
    sha_silencio = _commitar(
        repo,
        {
            "testes/test_app.py": (
                "# sobre: componente:app\n"
                "def test_ok():\n"
                "    pass\n"
            ),
        },
        "#4503: remove assert",
    )
    alvo_sil = AlvoLint(
        chave="repositorio:platafirma-harness",
        raiz=repo,
        familia="platafirma-harness",
        card="4503",
        sha=sha_silencio,
        sha_main=sha_main_avancada,
    )
    vereditos_sil = julgar(
        ["gabarito:admissao"],
        [alvo_sil],
        fichario=fich,
        rastreador=rast,
        git=GitFixture(repo),
        gravador_contexto=_GravadorMemoria(),
        hoje=date(2026, 12, 30),
    )
    assert vereditos_sil[0].resultado == "nao"
    assert any(a.item == "AD6" for a in vereditos_sil[0].apontamentos)


def test_dt1612_guarda_sincronizacao_declara_lint_e_rl2_reconhece() -> None:
    import yaml

    from _lint.servico import _normalizar_veredito_valkey
    from verificador.casamento import casar_regua
    from verificador.tipos import MOTOR_SUITE_TESTES, PedidoVerificacao

    esteira_doc = yaml.safe_load(
        (HARNESS_ROOT / "registro" / "pipelines" / "fontes" / "esteira.yaml").read_text(encoding="utf-8")
    )
    guarda_sinc = next(
        g
        for inst in esteira_doc["instrucoes"]
        for g in inst.get("guardas") or ()
        if g.get("id") == "guarda-sincronizacao"
    )
    assert guarda_sinc["reguas"] == ["suite:sincronizacao"]
    assert guarda_sinc["servico"] == MOTOR_SUITE_TESTES

    class _FicharioCasamento:
        def regua_padrao(self, _classe: str) -> str | None:
            return None

        def ler_regua(self, _chave: str) -> ReguaFicha | None:
            return None

        def linhagem_compativel(self, classe: str, sobre: Sequence[str]) -> bool:
            return classe in sobre

    casada = casar_regua(
        PedidoVerificacao(
            verbo="ops",
            substrato="repositorio",
            alvos=("repositorio:platafirma-harness",),
            reguas=("suite:sincronizacao",),
        ),
        "repositorio",
        _FicharioCasamento(),
    )
    assert casada.servico == guarda_sinc["servico"]

    norm_suite = _normalizar_veredito_valkey(
        {
            "chave": "repositorio:platafirma-harness@1234567|motor:harness:suite-de-testes@abc|suite:sincronizacao|casa:harness",
            "alvo": "repositorio:platafirma-harness",
            "resultado": "sim",
        }
    )
    assert norm_suite.get("guarda") == "sincronizacao"

    norm_legado = _normalizar_veredito_valkey(
        {
            "chave": "repositorio:platafirma-harness@1234567|servico:harness:lint@abc|gabarito:cobertura@rev1|casa/harness",
            "alvo": "repositorio:platafirma-harness",
            "resultado": "sim",
        }
    )
    assert norm_legado.get("guarda") == "sincronizacao"
