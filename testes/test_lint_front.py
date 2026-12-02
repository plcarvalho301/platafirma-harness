# sobre: componente:verbo-lint
# verifica: gabarito:front
"""test_lint_front — suíte funcional hermética da guarda de versão única da Taipa.

Cobre em memória e árvores temporárias (sem ler /opt/platafirma, sem rede e sem banco casa):
- conformidade dos nove consumidores declarados (incluindo pinos @sha256: e estágio FROM ... AS);
- divergência de versão (e múltiplas versões) com apontamento bloqueante FR1 e saída 0 em ops verificar;
- consumidor ilegível ou ausente saindo como não consegui olhar (FR2, nunca conforme);
- consumidor fora da lista declarada saindo como não medido (FR3) e exclusão de testes/fixtures;
- sobrescrita apenas da raiz de alvo.familia e agregação quando combinada com outro gabarito;
- validação da lista malformada e ausência da régua;
- compatibilidade de release conferir front (_conferencias_do_pacote) e bin/_release/biblioteca.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

HARNESS_ROOT = Path(__file__).resolve().parents[1]
for _pasta in (HARNESS_ROOT / "bin", HARNESS_ROOT / "lib"):
    if str(_pasta) not in sys.path:
        sys.path.insert(0, str(_pasta))

from _lint import front as lint_front  # noqa: E402
from _lint.lista import parse_lista  # noqa: E402
from _lint.servico import AlvoLint, ErroServicoLint, julgar  # noqa: E402
from verificador import (  # noqa: E402
    AlvoVerificado,
    AmbienteVerificacao,
    ReguaFicha,
    VistaVerificar,
    executar,
)
from verificador.tipos import SERVICO_LINT  # noqa: E402

_SHA_EXEMPLO = "a" * 64
_VERSAO_BASE = "0.24.1"

_GABARITO_FRONT_MD = """# Gabarito de front

Entidade: gabarito
Rev: 1

## Critérios

| # | alvo | o que confere | fonte | detector | severidade | cura |
|---|---|---|---|---|---|---|
| FR1 | consumidor declarado | versão diferente | design-system:da-casa | `predicado VERSAO_TAIPA_DIVERGENTE` | bloqueante | Alinhe a versão da Taipa ao package.json. |
| FR2 | consumidor declarado | consumidor ilegível | design-system:da-casa | `predicado CONSUMIDOR_TAIPA_ILEGIVEL` | bloqueante | Restaure a cópia legível da Taipa. |
| FR3 | Dockerfile fora da lista | cópia não declarada | design-system:da-casa | `predicado CONSUMIDOR_TAIPA_NAO_MEDIDO` | aviso | Declare o consumidor na lista. |
"""

_GABARITO_FRONT = {**parse_lista(_GABARITO_FRONT_MD), "id": "front"}

_GABARITO_OUTRO_MD = """# Gabarito auxiliar

Entidade: gabarito
Rev: 1

## Critérios

| # | alvo | o que confere | fonte | detector | severidade | cura |
|---|---|---|---|---|---|---|
| P1 | codigo | teste | dev | `leitura` | aviso | ajuste |
"""

_GABARITO_OUTRO = {**parse_lista(_GABARITO_OUTRO_MD), "id": "marcas-pt-br"}


class _GravadorMemoria:
    def __init__(self) -> None:
        self.registros: list[tuple[str, Mapping[str, Any]]] = []

    def gravar(self, chave: str, valor: Mapping[str, Any], **_kwargs: Any) -> None:
        self.registros.append((chave, dict(valor)))


class _DubleFichario:
    def __init__(self, alvos: Mapping[str, AlvoVerificado]) -> None:
        self._reguas = {
            "gabarito:front": ReguaFicha(
                chave="gabarito:front",
                forma="gabarito",
                contra_o_que="construcao",
                sobre=("componente", "tela"),
                garantido_por=SERVICO_LINT,
                versao="rev1",
            )
        }
        self._alvos = dict(alvos)

    def ler_regua(self, chave: str) -> ReguaFicha | None:
        return self._reguas.get(chave)

    def regua_padrao(self, _classe: str) -> str | None:
        return None

    def ler_alvo(self, chave: str) -> AlvoVerificado | None:
        return self._alvos.get(chave)

    def linhagem_compativel(self, classe_alvo: str, sobre: Sequence[str]) -> bool:
        norm = classe_alvo.removeprefix("shape:")
        return any(s.removeprefix("shape:") == norm for s in sobre)


def _montar_arvore_release(
    tmp_path: Path,
    *,
    versao_ui: str | None = _VERSAO_BASE,
    sobrescritas: Mapping[tuple[str, str], str | None] | None = None,
    extras: Mapping[tuple[str, str], str] | None = None,
) -> Path:
    """Monta PF_RELEASE_RAIZ hermético com os nove consumidores declarados conformes."""
    release_raiz = tmp_path / "releases"
    consumidores = lint_front.carregar_consumidores()
    subst = dict(sobrescritas or {})

    ui_cur = release_raiz / "platafirma-ui" / "current"
    (ui_cur / "src" / "base").mkdir(parents=True, exist_ok=True)
    if versao_ui is not None:
        (ui_cur / "src" / "base" / "package.json").write_text(
            json.dumps({"name": "@platafirma/ui", "version": versao_ui}),
            encoding="utf-8",
        )

    for idx, cons in enumerate(consumidores):
        par = (cons.repositorio, cons.dockerfile)
        df_path = release_raiz / cons.repositorio / "current" / cons.dockerfile
        df_path.parent.mkdir(parents=True, exist_ok=True)

        if par in subst:
            conteudo = subst[par]
            if conteudo is None:
                continue
            df_path.write_text(conteudo, encoding="utf-8")
            continue

        v = versao_ui or _VERSAO_BASE
        if cons.dockerfile == "keycloak/Dockerfile":
            conteudo = (
                f"FROM --platform=linux/amd64 platafirma/ui:{v}@sha256:{_SHA_EXEMPLO} AS taipa\n"
                "FROM quay.io/keycloak/keycloak:26.0\n"
                "COPY --chown=1000:0 --from=taipa /usr/share/nginx/html /opt/keycloak/themes/pf\n"
            )
        elif idx % 2 == 1:
            conteudo = (
                "FROM nginx:alpine\n"
                f"COPY --chown=nginx:nginx --from=platafirma/ui:{v}@sha256:{_SHA_EXEMPLO} /dist /srv\n"
            )
        else:
            conteudo = f"FROM nginx:alpine\nCOPY --from=platafirma/ui:{v} /dist /srv\n"
        df_path.write_text(conteudo, encoding="utf-8")

    for (repo, rel), texto in (extras or {}).items():
        extra_path = release_raiz / repo / "current" / rel
        extra_path.parent.mkdir(parents=True, exist_ok=True)
        extra_path.write_text(texto, encoding="utf-8")

    return release_raiz


def _rodar_ops_verificar(
    release_raiz: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    familia: str = "platafirma-ui",
    raiz_alvo: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    monkeypatch.setenv("PF_RELEASE_RAIZ", str(release_raiz))
    raiz_efetiva = raiz_alvo if raiz_alvo is not None else release_raiz / familia / "current"
    chave_alvo = f"repositorio:{familia}"
    fichario = _DubleFichario(
        {
            chave_alvo: AlvoVerificado(
                chave=chave_alvo,
                classe="repositorio",
                slug=familia,
                raiz=raiz_efetiva,
                versao="a" * 12,
                familia=familia,
                sha="a" * 40,
            )
        }
    )
    vista = VistaVerificar(
        verbos_aceitam=frozenset({"ops"}),
        alcance_por_verbo={"ops": frozenset({"repositorio", "componente"})},
    )
    out = io.StringIO()
    err = io.StringIO()
    amb = AmbienteVerificacao(
        fichario=fichario,
        vista=vista,
        gravador_contexto=_GravadorMemoria(),
        listas_reguas={"gabarito:front": _GABARITO_FRONT},
    )
    rc = executar(
        "ops",
        [chave_alvo, "--regua", "gabarito:front", "--json"],
        ambiente=amb,
        stdout=out,
        stderr=err,
    )
    assert err.getvalue() == "", f"stderr inesperado: {err.getvalue()}"
    return rc, json.loads(out.getvalue())


def _carregar_modulo(nome: str, caminho: Path) -> Any:
    loader = importlib.machinery.SourceFileLoader(nome, str(caminho))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    modulo = importlib.util.module_from_spec(spec)
    loader.exec_module(modulo)
    return modulo


def test_ops_verificar_front_conforme_nove_consumidores_com_digest_e_estagio(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release_raiz = _montar_arvore_release(tmp_path)
    rc, dado = _rodar_ops_verificar(release_raiz, monkeypatch)

    assert rc == 0
    assert dado["veredito"]["resultado"] == "sim"
    assert dado["veredito"]["constatacao"] == "conforme"
    itens = dado["itens"]
    assert len(itens) == 9
    alvos = [it["alvo"] for it in itens]
    assert "platafirma-core/keycloak/Dockerfile" in alvos
    assert all(it["resultado"] == "sim" and it["constatacao"] == "conforme" for it in itens)


@pytest.mark.parametrize(
    ("conteudo_divergente", "esperado_lido"),
    [
        ("FROM nginx:alpine\nCOPY --from=platafirma/ui:0.20.0 /dist /srv\n", "0.20.0"),
        (
            "FROM platafirma/ui:0.21.0@sha256:" + _SHA_EXEMPLO + " AS taipa\n"
            "FROM nginx:alpine\n"
            "COPY --from=taipa /dist /srv\n"
            "COPY --from=platafirma/ui:0.24.1 /dist /srv2\n",
            "0.21.0",
        ),
    ],
    ids=["versao-antiga", "multiplas-versoes"],
)
def test_ops_verificar_front_divergente_com_versao_lida_e_esperada(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    conteudo_divergente: str,
    esperado_lido: str,
) -> None:
    release_raiz = _montar_arvore_release(
        tmp_path,
        sobrescritas={("platafirma-conhecimento", "casa-site/Dockerfile"): conteudo_divergente},
    )
    rc, dado = _rodar_ops_verificar(release_raiz, monkeypatch)

    assert rc == 0
    assert dado["veredito"]["resultado"] == "nao"
    assert dado["veredito"]["constatacao"] == "divergente"
    itens = {it["alvo"]: it for it in dado["itens"]}
    assert len(itens) == 9
    site = itens["platafirma-conhecimento/casa-site/Dockerfile"]
    assert site["resultado"] == "nao"
    assert site["constatacao"] == "divergente"
    assert len(site["apontamentos"]) == 1
    apt = site["apontamentos"][0]
    assert apt["item"] == "FR1"
    assert apt["severidade"] == "bloqueante"
    assert esperado_lido in apt["exigencia"]
    assert _VERSAO_BASE in apt["exigencia"]


@pytest.mark.parametrize(
    ("versao_ui", "sobrescritas", "alvo_esperado", "espera_todos"),
    [
        (_VERSAO_BASE, {("platafirma-core", "keycloak/Dockerfile"): None}, "platafirma-core/keycloak/Dockerfile", False),
        (
            _VERSAO_BASE,
            {("platafirma-core", "landing/Dockerfile"): "FROM nginx:alpine\nCOPY index.html /srv\n"},
            "platafirma-core/landing/Dockerfile",
            False,
        ),
        (
            _VERSAO_BASE,
            {
                ("platafirma-core", "landing/Dockerfile"): (
                    f"FROM nginx:alpine\nCOPY --from=platafirma/ui@sha256:{_SHA_EXEMPLO} /dist /srv\n"
                )
            },
            "platafirma-core/landing/Dockerfile",
            False,
        ),
        (None, {}, "platafirma-ui/app/rastreador/Dockerfile", True),
    ],
    ids=["dockerfile-ausente", "sem-copy-taipa", "digest-sem-tag", "package-json-ausente"],
)
def test_ops_verificar_front_nao_consegui_olhar_nunca_conforme(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    versao_ui: str | None,
    sobrescritas: Mapping[tuple[str, str], str | None],
    alvo_esperado: str,
    espera_todos: bool,
) -> None:
    release_raiz = _montar_arvore_release(tmp_path, versao_ui=versao_ui, sobrescritas=sobrescritas)
    rc, dado = _rodar_ops_verificar(release_raiz, monkeypatch)

    assert rc == 0
    assert dado["veredito"]["resultado"] == "nao-sei"
    assert dado["veredito"]["constatacao"] == "inconclusivo"
    assert "FR2" in dado.get("nao_julgados", [])
    itens = {it["alvo"]: it for it in dado["itens"]}
    assert len(itens) == 9
    item = itens[alvo_esperado]
    assert item["resultado"] == "nao-sei"
    assert item["constatacao"] == "inconclusivo"
    assert item["apontamentos"][0]["item"] == "FR2"
    if espera_todos:
        assert all(it["resultado"] == "nao-sei" for it in itens.values())


def test_ops_verificar_front_detecta_nao_medido_e_ignora_fixtures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release_raiz = _montar_arvore_release(
        tmp_path,
        extras={
            ("platafirma-core", "portal-novo/Dockerfile"): (
                f"FROM nginx:alpine\nCOPY --from=platafirma/ui:{_VERSAO_BASE} /dist /srv\n"
            ),
            ("platafirma-harness", "testes/fixtures/ui-fake/Dockerfile"): (
                f"FROM nginx:alpine\nCOPY --from=platafirma/ui:{_VERSAO_BASE} /dist /srv\n"
            ),
            ("platafirma-ui", "node_modules/pkg/Dockerfile"): (
                f"FROM nginx:alpine\nCOPY --from=platafirma/ui:{_VERSAO_BASE} /dist /srv\n"
            ),
        },
    )
    rc, dado = _rodar_ops_verificar(release_raiz, monkeypatch)

    assert rc == 0
    assert dado["veredito"]["resultado"] == "nao-sei"
    assert "FR3" in dado.get("nao_julgados", [])
    itens = {it["alvo"]: it for it in dado["itens"]}
    assert len(itens) == 10
    nm = itens["platafirma-core/portal-novo/Dockerfile"]
    assert nm["resultado"] == "nao-sei"
    assert nm["constatacao"] == "inconclusivo"
    assert nm["apontamentos"][0]["item"] == "FR3"
    assert "platafirma-harness/testes/fixtures/ui-fake/Dockerfile" not in itens
    assert "platafirma-ui/node_modules/pkg/Dockerfile" not in itens


def test_ops_verificar_front_sobrescreve_familia_alvo_e_agrega_quando_combinada(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release_raiz = _montar_arvore_release(tmp_path)
    candidata_harness = tmp_path / "candidata-harness"
    (candidata_harness / "controle").mkdir(parents=True)
    (candidata_harness / "controle" / "Dockerfile").write_text(
        "FROM nginx:alpine\nCOPY --from=platafirma/ui:0.19.0 /dist /srv\n",
        encoding="utf-8",
    )

    rc, dado = _rodar_ops_verificar(
        release_raiz,
        monkeypatch,
        familia="platafirma-harness",
        raiz_alvo=candidata_harness,
    )
    assert rc == 0
    assert dado["veredito"]["resultado"] == "nao"
    itens = {it["alvo"]: it for it in dado["itens"]}
    assert itens["platafirma-harness/controle/Dockerfile"]["constatacao"] == "divergente"

    alvo_lint = AlvoLint(
        chave="repositorio:platafirma-harness",
        raiz=candidata_harness,
        versao="b" * 12,
        familia="platafirma-harness",
        sha="b" * 40,
    )
    vereditos_comb = julgar(
        ["gabarito:front", "gabarito:marcas-pt-br"],
        [alvo_lint],
        listas_reguas={
            "gabarito:front": _GABARITO_FRONT,
            "gabarito:marcas-pt-br": _GABARITO_OUTRO,
        },
        gravador_contexto=_GravadorMemoria(),
    )
    assert len(vereditos_comb) == 1
    assert vereditos_comb[0].resultado == "nao"
    assert any(a.item == "FR1" for a in vereditos_comb[0].apontamentos)


@pytest.mark.parametrize(
    "conteudo_invalido",
    [
        "{invalido",
        json.dumps({"esquema": "consumidores-taipa/99", "consumidores": []}),
        json.dumps({"esquema": "consumidores-taipa/1", "consumidores": []}),
        json.dumps(
            {
                "esquema": "consumidores-taipa/1",
                "consumidores": [
                    {"id": "a", "repositorio": "platafirma-core", "dockerfile": "landing/Dockerfile"},
                    {"id": "b", "repositorio": "platafirma-core", "dockerfile": "landing/Dockerfile"},
                ],
            }
        ),
        json.dumps(
            {
                "esquema": "consumidores-taipa/1",
                "consumidores": [
                    {"id": "a", "repositorio": "platafirma-core", "dockerfile": "../segredo/Dockerfile"},
                ],
            }
        ),
    ],
    ids=["json-invalido", "esquema-errado", "lista-vazia", "duplicidade", "caminho-pai"],
)
def test_lista_malformada_levanta_erro_e_servico_sai_3(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    conteudo_invalido: str,
) -> None:
    harness_fake = tmp_path / "harness-fake"
    (harness_fake / "registro").mkdir(parents=True)
    lista_path = harness_fake / "registro" / "consumidores-taipa.json"
    lista_path.write_text(conteudo_invalido, encoding="utf-8")

    with pytest.raises(lint_front.ErroListaConsumidores):
        lint_front.carregar_consumidores(lista_path)

    monkeypatch.setenv("PF_HARNESS_DIR", str(harness_fake))
    alvo = AlvoLint(chave="repositorio:platafirma-ui", raiz=tmp_path, familia="platafirma-ui")
    with pytest.raises(ErroServicoLint) as exc_info:
        julgar(
            ["gabarito:front"],
            [alvo],
            listas_reguas={"gabarito:front": _GABARITO_FRONT},
            gravador_contexto=_GravadorMemoria(),
        )
    assert exc_info.value.saida == 3
    assert exc_info.value.codigo == "dependencia-sem-resposta"


def test_compatibilidade_release_conferir_front_e_biblioteca(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    release_raiz = _montar_arvore_release(
        tmp_path,
        sobrescritas={
            ("platafirma-core", "landing/Dockerfile"): (
                "FROM nginx:alpine\nCOPY --from=platafirma/ui:0.22.0 /dist /srv\n"
            ),
            ("platafirma-core", "keycloak/Dockerfile"): None,
        },
        extras={
            ("platafirma-core", "extra/Dockerfile"): (
                f"FROM nginx:alpine\nCOPY --from=platafirma/ui:{_VERSAO_BASE} /dist /srv\n"
            )
        },
    )
    monkeypatch.setenv("PF_RELEASE_RAIZ", str(release_raiz))
    ui_dir = release_raiz / "platafirma-ui" / "current"
    (ui_dir / "src" / "pf").mkdir(parents=True, exist_ok=True)
    (ui_dir / "src" / "retrato").mkdir(parents=True, exist_ok=True)
    (ui_dir / "exemplo").mkdir(parents=True, exist_ok=True)

    conferir = _carregar_modulo(
        "conferir_front_compat",
        HARNESS_ROOT / "bin" / "_release" / "conferir" / "conferir.py",
    )
    itens = dict(conferir._conferencias_do_pacote(base=str(ui_dir)))
    assert itens["versao platafirma-core/landing/Dockerfile"].estado == "divergente"
    assert itens["versao platafirma-core/keycloak/Dockerfile"].estado == "indeterminavel"
    assert itens["versao platafirma-core/extra/Dockerfile"].estado == "indeterminavel"
    assert itens["versao platafirma-core/extra/Dockerfile"].motivo.startswith("nao medido:")

    monkeypatch.setattr(conferir, "_telas_de_front", lambda: [])
    monkeypatch.setattr(conferir, "_base_do_pacote_da_release", lambda: str(ui_dir))
    monkeypatch.setattr(conferir, "_sha_release", lambda: "abc1234")
    rc_front = conferir.conferir_front(como_json=True)
    assert rc_front == 1
    capsys.readouterr()

    biblioteca = _carregar_modulo(
        "biblioteca_front_compat",
        HARNESS_ROOT / "bin" / "_release" / "biblioteca",
    )
    defasados = biblioteca.avisar_consumidores_defasados(_VERSAO_BASE)
    saida_bib = capsys.readouterr().out
    assert ("platafirma-core/landing/Dockerfile", ["0.22.0"]) in defasados
    assert "ops verificar repositorio:platafirma-ui --regua gabarito:front" in saida_bib
