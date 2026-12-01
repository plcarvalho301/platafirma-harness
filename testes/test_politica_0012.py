# sobre: componente:verbo-release
# verifica: politica:0012
"""Provas executáveis da Política 0012 — a produção lê pelo leitor, do banco ou da projeção.

Cobre na fita 2 (tasks t3 e t4 do card #4517):
- compilador único de projeções (`lib/projecoes`) com procedência (`versao_formato`,
  `ficha`, `fornada`, `revisao`, `digest`, `compilado_em`) e recusa de versão desconhecida;
- compilação real dos três artefatos compostos (`vista-alcance`, `pipelines`, `ajuda`) com
  `incluir_compostos=True`, digest determinístico e fidelidade `ensaio == real`;
- contexto `verbo="busca"`, recusa por alcance (`classe-fora-do-verbo`) falhando fechado em
  saída 4 sem herdar `current`, e invalidação por mudança em fontes ou código de gerador;
- expurgo fail-closed quando a projeção de famílias está ausente ou tem `versao_formato` desconhecida;
- espelhamento 1:1 com os campos reais das fichas vivas na Olaria (`endereco-clone`, `volta`, etc.);
- herança de `projecoes/current` com aviso explícito quando leitor/banco estão fora do ar;
- resolução de stacks, famílias, bancos, telas, terceiros e compostos pelas projeções sem banco;
- zero chamadas HTTP à Olaria nos quatro geradores e zero uso de `acervo.stack` nem das
  cópias manuais (`familias.json`, `bancos.json`, `telas.json`) no código de produção.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path
from typing import Any

import pytest
import yaml

RAIZ_HARNESS = Path(__file__).resolve().parents[1]
LIB_HARNESS = RAIZ_HARNESS / "lib"
if str(LIB_HARNESS) not in sys.path:
    sys.path.insert(0, str(LIB_HARNESS))

import terceiros_olaria  # noqa: E402
import topologia  # noqa: E402
from cliente_io.leitor import ErroClienteLeitor  # noqa: E402
from cliente_io.recusa import Recusa  # noqa: E402
from projecoes import (  # noqa: E402
    SAIDA_COMPILACAO,
    VERSAO_FORMATO,
    ErroCompilacaoProjecao,
    ErroLeitorIndisponivel,
    ErroVersaoProjecao,
    ativar_projecao,
    compilar_projecoes,
    ler_manifesto,
    ler_projecao_json,
    reverter_projecao,
)


class _LeitorFalso:
    """Stub de leitor único que serve lotes YAML por classe e confere o verbo do contexto.

    A resposta tem a forma do daemon vivo: o lote vem dentro de `resultado`, com as fichas em `fichas` e, no lote de
    `shape`, as classes em `classes`.
    """

    def __init__(self, fornada: str, fichas_por_classe: dict[str, list[dict[str, Any]]]) -> None:
        self.fornada = fornada
        self.fichas_por_classe = fichas_por_classe
        self.chamadas: list[tuple[str, str]] = []

    def ler_fichas_da_classe(self, ctx: Any, classe: str) -> dict[str, Any]:
        self.chamadas.append((str(getattr(ctx, "verbo", "")), classe))
        itens = self.fichas_por_classe.get(classe, [])
        corpo = {"classes": itens} if classe == "shape" else {"classe": classe, "fichas": itens}
        return {
            "ok": True,
            "exit_code": 0,
            "resultado": {
                "classe": classe,
                "versao": self.fornada,
                "yaml": yaml.safe_dump(corpo, allow_unicode=True, sort_keys=False),
            },
        }


class _LeitorRecusaAlcance:
    """Stub que simula a recusa real de `_validar_alcance_fichario` (classe-fora-do-verbo)."""

    def ler_fichas_da_classe(self, _ctx: Any, classe: str) -> dict[str, Any]:
        return {
            "ok": False,
            "recusa": {
                "codigo": "classe-fora-do-verbo",
                "onde": "classe",
                "recebido": classe,
                "regra": "alcance-verbo",
                "cura": f"verbo não alcança a classe {classe!r}",
                "proximo": "",
            },
        }


class _LeitorIndisponivel:
    """Stub que simula leitor único / banco fora do ar por erro de transporte."""

    def ler_fichas_da_classe(self, _ctx: Any, classe: str) -> dict[str, Any]:
        raise ErroClienteLeitor(
            Recusa(
                saida=3,
                codigo="morada-sem-resposta",
                onde="leitor",
                recebido=classe,
                regra="disponibilidade-do-leitor-unico",
                cura="soquete ausente",
                proximo="",
            )
        )


def _fichas_exemplo() -> dict[str, list[dict[str, Any]]]:
    """Fixture espelhando os nomes reais dos campos gravados na Olaria."""
    return {
        "shape": [
            {"slug": "stack", "capacidade": "operacao", "instanciavel": True},
            {"slug": "repositorio", "capacidade": "dev", "instanciavel": True},
            {"slug": "nota", "capacidade": "conhecimento", "instanciavel": True},
        ],
        "stack": [
            {
                "chave": "stack:harness-borda",
                "slug": "harness-borda",
                "dados": {
                    "forma": ["conteiner"],
                    "familia-de-release": ["platafirma-harness"],
                    "papel": ["borda HTTP"],
                    "critico": [True],
                    "compose": ["/opt/platafirma/current/harness/borda/compose.yaml"],
                    "segredos": ["BORDA_TOKEN"],
                    "via": ["promover"],
                    "volta": [
                        {"via": "promover", "janela_min": 1, "quem": "claudinho-TI"}
                    ],
                },
                "ligacoes": {
                    "depende-de": [
                        {
                            "alvo": "dependencia-externa:htmx",
                            "familia": "platafirma-ui",
                            "destino": "vendor/htmx.min.js",
                            "pino": "sha256:" + "a" * 64,
                            "url": "https://example.invalid/htmx.min.js",
                        }
                    ]
                },
            },
            {
                "chave": "stack:rastreador-tela",
                "slug": "rastreador-tela",
                "forma": "conteiner",
                "familia-de-release": "platafirma-ui",
                "papel": "tela do rastreador",
                "compose": "/opt/platafirma/current/ui/rastreador/compose.yaml",
                "volta": {"via": "promover"},
            },
        ],
        "repositorio": [
            {
                "chave": "repositorio:platafirma-harness",
                "dados": {
                    "endereco-clone": ["https://github.com/plcarvalho301/platafirma-harness.git"],
                    "familia-de-release": ["platafirma-harness"],
                },
            },
            {
                "slug": "platafirma-ui",
                "endereco-clone": "https://github.com/plcarvalho301/platafirma-ui.git",
            },
        ],
        "servico": [
            {
                "chave": "servico:core:identidade-db",
                "dados": {
                    "banco-slug": ["casa"],
                    "conteiner": ["casa-db"],
                    "base": ["casa"],
                    "dono-banco": ["casa"],
                    "porta": [5439],
                    "ddl": ["platafirma-conhecimento:ontologia/ddl/casa.sql"],
                },
            },
            {
                "slug": "mdm-rh-db",
                "banco-slug": "mdm_rh",
                "conteiner": "platafirma-core-mdm-rh-db-1",
                "base": "mdm_rh",
                "dono-banco": "mdm_rh",
            },
        ],
        "tela": [
            {
                "chave": "tela:rastreador",
                "dados": {
                    "rotulo": ["Rastreador"],
                    "origem": ["https://tarefas.platafirma.org"],
                    "href": ["https://tarefas.platafirma.org/"],
                    "posicao": [1],
                    "familia-de-release": ["platafirma-ui"],
                },
                "ligacoes": {"saida": {"faz-parte-de": ["stack:rastreador-tela"]}},
            }
        ],
        "pipeline": [
            {"chave": "pipeline:conferir-ar", "versao": "fornada-001"},
        ],
        "configuracao": [
            {
                "chave": "configuracao:conferir-ar",
                "dados": {"caminho": "registro/pipelines/fontes/conferir-ar.yaml"},
            }
        ],
        "verbo": [
            {
                "chave": "verbo:mesa",
                "dados": {"resumo": "lousa da cadeira"},
                "ligacoes": {
                    "aceita": ["ato:ler", "ato:escrever"],
                    "alcanca": ["lousa"],
                },
            }
        ],
        "ato": [
            {"chave": "ato:ler", "dados": {"resumo": "lê"}},
            {"chave": "ato:escrever", "dados": {"resumo": "escreve"}},
        ],
        "gatilho": [],
    }


def _criar_arvore_harness_completa(base: Path) -> Path:
    """Cria uma árvore de harness cobrindo os três compostos (vista-alcance, pipelines e ajuda)."""
    arvore = base / "arvore-harness"
    (arvore / "bin").mkdir(parents=True, exist_ok=True)
    (arvore / "registro" / "esquemas").mkdir(parents=True, exist_ok=True)
    (arvore / "registro" / "verbos").mkdir(parents=True, exist_ok=True)
    (arvore / "registro" / "pipelines" / "fontes").mkdir(parents=True, exist_ok=True)
    (arvore / "lib" / "projecoes").mkdir(parents=True, exist_ok=True)
    shutil.copy2(RAIZ_HARNESS / "bin" / "mesa", arvore / "bin" / "mesa")

    vista_base = {
        "versao": 1,
        "casa": {
            "verbo_dono": "casa",
            "variantes": ["ontologia"],
            "regime": "guardada",
            "morada": "banco",
            "formas_suportadas": ["criar", "trocar", "ensaiar"],
            "capacidades": {
                "operacao": [],
            },
            "classes_legadas_escrita": [],
        },
        "outros_verbos": {
            "tarefas": {"morada": "rastreador", "classes": ["story"]},
        },
        "verificar": {
            "mesa": {"aceita": True, "alcanca": ["lousa"]},
        },
    }
    (arvore / "registro" / "vista-alcance.yaml").write_text(
        yaml.safe_dump(vista_base, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    shutil.copy2(RAIZ_HARNESS / "registro" / "atos.yaml", arvore / "registro" / "atos.yaml")
    shutil.copy2(
        RAIZ_HARNESS / "registro" / "esquemas" / "verbo.schema.json",
        arvore / "registro" / "esquemas" / "verbo.schema.json",
    )
    shutil.copy2(
        RAIZ_HARNESS / "registro" / "esquemas" / "pipeline.schema.json",
        arvore / "registro" / "esquemas" / "pipeline.schema.json",
    )
    shutil.copy2(RAIZ_HARNESS / "registro" / "verbos" / "mesa.yaml", arvore / "registro" / "verbos" / "mesa.yaml")
    # copyfile, e não copy2: na árvore materializada da release o arquivo é só leitura, e a cena da fornada o edita
    shutil.copyfile(RAIZ_HARNESS / "lib" / "projecoes" / "compilador.py", arvore / "lib" / "projecoes" / "compilador.py")

    porta_min = {
        "verbos": {
            "mesa": {"descricao": "lousa · atos: ver, item, corpo, fez"},
            "release": {"descricao": "release · atos: conferir, estado, despachar"},
        }
    }
    (arvore / "registro" / "porta.yaml").write_text(
        yaml.safe_dump(porta_min, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    pipeline_min = {
        "pipeline": "conferir-ar",
        "entra_por": "release",
        "parametros": [{"nome": "familia", "tipo": "texto", "obrigatorio": True}],
        "tempo_maximo": 60,
        "cache_vereditos": "nenhum",
        "instrucoes": [
            {
                "id": "ler-estado",
                "verbo": "release",
                "ato": "estado",
                "substrato": "repositorio:{familia}",
                "args": ["{familia}"],
                "tempo_maximo": 30,
                "em_saida": {"0": "segue", "1": "para", "2": "para", "3": "para", "4": "para", "5": "para"},
                "volta": "nenhuma",
                "guardas": [],
            }
        ],
    }
    (arvore / "registro" / "pipelines" / "fontes" / "conferir-ar.yaml").write_text(
        yaml.safe_dump(pipeline_min, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return arvore


def _carregar_modulo_expurgo() -> Any:
    caminho = RAIZ_HARNESS / "bin" / "_release" / "expurgo"
    loader = importlib.machinery.SourceFileLoader("expurgo_bin_test", str(caminho))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = mod
    loader.exec_module(mod)
    return mod


def test_procedencia_projecoes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Toda projeção grava procedência; ensaio == real nos 3 compostos; 4 geradores sem HTTP à Olaria."""
    raiz = tmp_path / "projecoes"
    arvore = _criar_arvore_harness_completa(tmp_path)
    leitor_ensaio = _LeitorFalso("fornada-001", _fichas_exemplo())

    res_ensaio = compilar_projecoes(
        raiz=raiz,
        arvore_harness=arvore,
        revisao="abc1234",
        leitor=leitor_ensaio,
        ensaio=True,
        incluir_compostos=True,
        compilado_em="2026-11-29T12:00:00Z",
    )
    assert not (raiz / "current").exists()
    assert {"vista_alcance", "pipelines", "ajuda"} <= set(res_ensaio.projecoes)
    assert all(verbo == "busca" for verbo, _classe in leitor_ensaio.chamadas)

    res = compilar_projecoes(
        raiz=raiz,
        arvore_harness=arvore,
        revisao="abc1234",
        leitor=_LeitorFalso("fornada-001", _fichas_exemplo()),
        ativar=True,
        incluir_compostos=True,
        compilado_em="2026-11-29T12:05:00Z",
    )
    assert res.compilada is True
    assert res.ativada is True
    assert res.digest == res_ensaio.digest
    assert (raiz / "current" / "vista-alcance.yaml").is_file()
    assert (raiz / "current" / "pipelines" / "conferir-ar.yaml").is_file()
    assert (raiz / "current" / "ajuda" / "mapa.yaml").is_file()
    assert (raiz / "current" / "ajuda" / "mesa.yaml").is_file()

    # Leitores de compostos consomem de projecoes/current
    monkeypatch.setenv("PF_PROJECOES_DIR", str(raiz))
    from ajuda.mapa import carregar_mapa_vinculos
    from verificador.portoes import carregar_vista_verificar

    assert "mesa" in carregar_mapa_vinculos()
    assert "mesa" in carregar_vista_verificar().verbos_aceitam

    manifesto = ler_manifesto(raiz)
    assert manifesto["versao_formato"] == VERSAO_FORMATO
    assert manifesto["fornada"] == "fornada-001"
    assert manifesto["revisao"] == "abc1234"
    assert manifesto["digest"] == res.digest
    assert manifesto["digest_fontes_harness"]

    # Confere campos reais da Olaria (endereco-clone e volta)
    familias = ler_projecao_json("familias.json", raiz=raiz)["familias"]
    assert familias["platafirma-harness"] == "https://github.com/plcarvalho301/platafirma-harness.git"
    assert familias["platafirma-ui"] == "https://github.com/plcarvalho301/platafirma-ui.git"

    stacks = {s["slug"]: s for s in ler_projecao_json("stacks.json", raiz=raiz)["stacks"]}
    assert stacks["harness-borda"]["reversao"]["via"] == "promover"
    assert stacks["harness-borda"]["repo"] == "platafirma-harness"
    assert stacks["rastreador-tela"]["reversao"]["via"] == "promover"

    for nome in ("stacks.json", "familias.json", "bancos.json", "telas.json", "terceiros.json"):
        dados = ler_projecao_json(nome, raiz=raiz)
        proc = dados["procedencia"]
        assert proc["versao_formato"] == VERSAO_FORMATO
        assert proc["fornada"] == "fornada-001"
        assert proc["revisao"] == "abc1234"
        assert proc["ficha"]
        assert len(proc["digest"]) == 64

    # mdm_rh fica fora da projeção de bancos da casa
    bancos = ler_projecao_json("bancos.json", raiz=raiz)["bancos"]
    assert "casa" in bancos
    assert "mdm_rh" not in bancos

    # Leitor recusa versão de formato desconhecida
    arq_invalido = tmp_path / "invalido.json"
    arq_invalido.write_text(
        json.dumps({"procedencia": {"versao_formato": 99}, "stacks": []}),
        encoding="utf-8",
    )
    with pytest.raises(ErroVersaoProjecao):
        ler_projecao_json("invalido.json", caminho_explicito=arq_invalido)

    # Zero chamadas HTTP à Olaria nos quatro geradores
    for rel in (
        "lib/terceiros_olaria.py",
        "lib/vista_alcance/gerar.py",
        "lib/pipelines/gerar.py",
        "lib/ajuda/gerar.py",
    ):
        txt = (RAIZ_HARNESS / rel).read_text(encoding="utf-8")
        assert "urllib.request" not in txt, rel
        assert "OLARIA_CHAVE" not in txt, rel
        assert "127.0.0.1:8103" not in txt, rel


def test_recusa_alcance_sai_4_sem_herdar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Recusa de contrato (`classe-fora-do-verbo`) falha fechado em saída 4 mesmo com current existente."""
    raiz = tmp_path / "projecoes"
    compilar_projecoes(
        raiz=raiz,
        revisao="sha-1",
        leitor=_LeitorFalso("fornada-viva", _fichas_exemplo()),
        ativar=True,
        incluir_compostos=False,
    )
    with pytest.raises(ErroCompilacaoProjecao, match="classe-fora-do-verbo"):
        compilar_projecoes(
            raiz=raiz,
            revisao="sha-2",
            leitor=_LeitorRecusaAlcance(),
            ativar=True,
            incluir_compostos=False,
        )

    from projecoes import compilador as mod_comp

    monkeypatch.setattr(mod_comp, "_abrir_cliente_leitor", lambda **_kw: _LeitorRecusaAlcance())
    rc = mod_comp.main(["compilar", "--raiz", str(raiz), "--sem-compostos"])
    assert rc == SAIDA_COMPILACAO


def test_expurgo_fail_closed_sem_familias_ou_versao_desconhecida(tmp_path: Path) -> None:
    """Expurgo não declara famílias/atalhos como fósseis quando familias.json falta ou tem versao_formato != 1."""
    expurgo = _carregar_modulo_expurgo()
    prod = tmp_path / "prod"
    inst = tmp_path / "inst"
    sha = "a" * 40
    (prod / "platafirma-harness" / sha).mkdir(parents=True)
    os.symlink(sha, prod / "platafirma-harness" / "current")
    (prod / "current").mkdir(parents=True)
    os.symlink(prod / "platafirma-harness" / "current", prod / "current" / "harness")

    # 1. Projeção ausente
    fosseis_aus, indet_aus = expurgo.diagnosticar_fosseis(
        prod_raiz=prod, instancia=inst, incluir_imagens=False, sem_docker=True
    )
    assert fosseis_aus == []
    assert any("projeção ausente" in msg for msg in indet_aus)

    # 2. Projeção com versao_formato=2
    (prod / "projecoes" / "current").mkdir(parents=True)
    (prod / "projecoes" / "current" / "familias.json").write_text(
        json.dumps({"procedencia": {"versao_formato": 2}, "familias": {"platafirma-harness": "https://x"}}),
        encoding="utf-8",
    )
    fosseis_v2, indet_v2 = expurgo.diagnosticar_fosseis(
        prod_raiz=prod, instancia=inst, incluir_imagens=False, sem_docker=True
    )
    assert fosseis_v2 == []
    assert any("versao_formato=2" in msg for msg in indet_v2)


def test_projecao_herdada_sem_banco(tmp_path: Path) -> None:
    """Com leitor e banco inacessíveis, herda current com aviso de fornada e data."""
    raiz = tmp_path / "projecoes"
    with pytest.raises(ErroLeitorIndisponivel):
        compilar_projecoes(raiz=raiz, leitor=_LeitorIndisponivel(), incluir_compostos=False)

    res1 = compilar_projecoes(
        raiz=raiz,
        revisao="aaa0001",
        leitor=_LeitorFalso("fornada-viva-1", _fichas_exemplo()),
        ativar=True,
        incluir_compostos=False,
        compilado_em="2026-11-29T10:00:00Z",
    )
    res_herdada = compilar_projecoes(
        raiz=raiz,
        revisao="aaa0002",
        leitor=_LeitorIndisponivel(),
        ativar=True,
        incluir_compostos=False,
    )
    assert res_herdada.herdada is True
    assert res_herdada.compilada is False
    assert res_herdada.digest == res1.digest
    assert "fornada-viva-1" in res_herdada.aviso
    assert "2026-11-29T10:00:00Z" in res_herdada.aviso
    assert os.readlink(raiz / "current") == res1.digest


def test_projecao_fresca_por_fornada(tmp_path: Path) -> None:
    """Fornada e fontes iguais reaproveitam; fornada, YAML ou código de gerador novo recompila e permite reversão."""
    raiz = tmp_path / "projecoes"
    arvore = _criar_arvore_harness_completa(tmp_path)
    res1 = compilar_projecoes(
        raiz=raiz,
        arvore_harness=arvore,
        revisao="aaa0001",
        leitor=_LeitorFalso("fornada-A", _fichas_exemplo()),
        ativar=True,
        incluir_compostos=True,
    )
    assert res1.compilada is True

    # Mesma fornada e mesmas fontes -> reaproveita sem recompilar
    res_reap = compilar_projecoes(
        raiz=raiz,
        arvore_harness=arvore,
        revisao="aaa0002",
        leitor=_LeitorFalso("fornada-A", _fichas_exemplo()),
        ativar=True,
        incluir_compostos=True,
    )
    assert res_reap.reaproveitada is True
    assert res_reap.compilada is False
    assert res_reap.digest == res1.digest

    # Mesma fornada mas código de um gerador alterado -> recompila
    gerador_py = arvore / "lib" / "projecoes" / "compilador.py"
    gerador_py.write_text(gerador_py.read_text(encoding="utf-8") + "\n# ajuste-gerador\n", encoding="utf-8")
    res_gen = compilar_projecoes(
        raiz=raiz,
        arvore_harness=arvore,
        revisao="aaa0003",
        leitor=_LeitorFalso("fornada-A", _fichas_exemplo()),
        ativar=True,
        incluir_compostos=True,
    )
    assert res_gen.compilada is True
    assert res_gen.digest != res1.digest

    # Fornada nova -> novo digest, ativa só depois do portão, e preserva anterior
    res2 = compilar_projecoes(
        raiz=raiz,
        arvore_harness=arvore,
        revisao="aaa0004",
        leitor=_LeitorFalso("fornada-B", _fichas_exemplo()),
        ativar=False,
        incluir_compostos=True,
    )
    assert res2.compilada is True
    assert res2.digest != res_gen.digest
    assert os.readlink(raiz / "current") == res_gen.digest

    ativar_projecao(res2.digest, raiz=raiz)
    assert os.readlink(raiz / "current") == res2.digest
    assert os.readlink(raiz / "anterior") == res_gen.digest

    # Volta independente da release
    antes, depois = reverter_projecao(raiz=raiz)
    assert antes == res2.digest
    assert depois == res_gen.digest
    assert os.readlink(raiz / "current") == res_gen.digest


def test_promocao_sem_banco(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sem banco nem leitor no ar, stacks, famílias, bancos, telas e terceiros resolvem pelas projeções."""
    raiz = tmp_path / "projecoes"
    compilar_projecoes(
        raiz=raiz,
        revisao="sha-rec",
        leitor=_LeitorFalso("fornada-rec", _fichas_exemplo()),
        ativar=True,
        incluir_compostos=False,
    )
    monkeypatch.setenv("PF_PROJECOES_DIR", str(raiz))
    monkeypatch.setenv("PF_LEITOR_SOCKET", str(tmp_path / "soquete-inexistente.sock"))

    # Topologia (stacks) + `bin/_acervo/stack ver <repo> --json`
    topo = topologia.carregar_topologia_projecao()
    assert topologia.stack_do_container(
        {"config_files": "/opt/platafirma/current/harness/borda/compose.yaml"},
        topo,
    ) == "harness-borda"
    proc_ver = subprocess.run(
        [sys.executable, str(RAIZ_HARNESS / "bin" / "_acervo" / "stack"), "ver", "platafirma-harness", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_ver.returncode == 0
    assert any(s["slug"] == "harness-borda" for s in json.loads(proc_ver.stdout))

    # Terceiros
    tercs = terceiros_olaria.ler_terceiros_da_olaria()
    assert len(tercs) == 1
    assert tercs[0]["familia"] == "platafirma-ui"

    # Bancos (via analise/receita.py e cliente_io/retrato.py)
    from analise.receita import bancos_registrados
    from cliente_io.retrato import registro_do_banco

    bancos = bancos_registrados()
    assert bancos["casa"]["conteiner"] == "casa-db"
    assert "mdm_rh" not in bancos
    assert registro_do_banco("casa")["conteiner"] == "casa-db"

    # Telas (via bin/_release/telas/telas.py)
    telas_dir = RAIZ_HARNESS / "bin" / "_release" / "telas"
    if str(telas_dir) not in sys.path:
        sys.path.insert(0, str(telas_dir))
    import telas as mod_telas

    decls = mod_telas.carregar_declaracao(str(raiz / "current" / "telas.json"))
    stacks_map = mod_telas.carregar_stacks(None)
    assert decls[0]["id"] == "rastreador"
    assert "rastreador-tela" in stacks_map

    # Borda CORS (via borda/borda.py)
    borda_dir = RAIZ_HARNESS / "borda"
    if str(borda_dir) not in sys.path:
        sys.path.insert(0, str(borda_dir))
    import borda as mod_borda

    origens = mod_borda.origens_das_telas(str(raiz / "current" / "telas.json"))()
    assert origens == ("https://tarefas.platafirma.org",)


def test_leitura_banco_sem_copia() -> None:
    """Motor, cadência, abertura de sessão e stacks leem pelo leitor: sem cópia manual e sem papel de banco próprio."""
    copias = ("motor-instancias", "cadencia-eixos")
    for nome in copias:
        assert not (RAIZ_HARNESS / "registro" / f"{nome}.json").exists(), nome
    papeis = ("casa_leitor_porta", "casa_leitor_motor", "CASA_LEITOR_PORTA")
    achados: list[str] = []
    for pasta in ("bin", "lib", "borda", "registro"):
        for arq in (RAIZ_HARNESS / pasta).rglob("*"):
            if not arq.is_file() or "__pycache__" in arq.parts:
                continue
            txt = arq.read_text(encoding="utf-8", errors="ignore")
            achados += [f"{arq.relative_to(RAIZ_HARNESS)}: {t}" for t in (*copias, *papeis) if t in txt]
    assert achados == [], f"cópia manual ou papel antigo ainda referenciados: {achados}"

    # a leitura passa pelo ClienteLeitor, e leitor fora sai 3 nomeando o leitor
    import fichas_operacionais

    assert fichas_operacionais.LeitorIndisponivel.saida == 3
    fonte = (RAIZ_HARNESS / "lib" / "fichas_operacionais.py").read_text(encoding="utf-8")
    assert "cliente_io.leitor import ClienteLeitor" in fonte
    peca = json.loads((RAIZ_HARNESS / "registro" / "pecas.json").read_text(encoding="utf-8"))
    assert "ambiente" not in peca["persona"]
    assert "ambiente" not in peca["casa-leitura"]
    assert peca["casa"]["ambiente"] == "banco-casa"


def test_acervo_stack_sem_uso() -> None:
    """Zero referência a acervo.stack no código de produção do harness e cópias manuais removidas."""
    for manual in ("registro/familias.json", "registro/bancos.json", "registro/telas.json"):
        assert not (RAIZ_HARNESS / manual).exists(), manual

    achados: list[str] = []
    for pasta in ("bin", "lib", "borda"):
        for arq in (RAIZ_HARNESS / pasta).rglob("*"):
            if not arq.is_file() or "__pycache__" in arq.parts:
                continue
            try:
                txt = arq.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if "acervo.stack" in txt:
                achados.append(str(arq.relative_to(RAIZ_HARNESS)))
    assert achados == [], f"acervo.stack ainda referenciado em: {achados}"

    # Todos os antigos atos de escrita em bin/_acervo/stack recusados com exit 2
    for ato in ("import", "definir", "escrever", "apagar", "rm"):
        proc = subprocess.run(
            [sys.executable, str(RAIZ_HARNESS / "bin" / "_acervo" / "stack"), ato],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 2, f"acervo stack {ato} deveria sair 2, saiu {proc.returncode}"


class _ErroModoBiblioteca(Exception):
    """O erro de transporte do cliente do leitor em modo biblioteca (`leitura.cliente.ErroClienteLeitor`)."""


def test_modo_biblioteca(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sem soquete, o compilador lê por um leitor em processo; a queda desse modo herda current com aviso."""
    monkeypatch.setenv("PF_LEITOR_SOCKET", str(tmp_path / "sem-soquete.sock"))
    import socket as mod_socket

    def _sem_soquete(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("o modo biblioteca não abre soquete")

    monkeypatch.setattr(mod_socket, "socket", _sem_soquete)

    raiz = tmp_path / "projecoes"
    res = compilar_projecoes(
        raiz=raiz,
        revisao="bib-1",
        leitor=_LeitorFalso("fornada-bib", _fichas_exemplo()),
        ativar=True,
        incluir_compostos=False,
        compilado_em="2026-11-29T15:00:00Z",
    )
    assert res.compilada is True
    assert res.ativada is True
    assert ler_manifesto(raiz)["fornada"] == "fornada-bib"

    # O cliente em modo biblioteca levanta o erro do pacote `leitura`: é transporte, e a promoção herda current.
    pacote = types.ModuleType("leitura")
    cliente = types.ModuleType("leitura.cliente")
    cliente.ErroClienteLeitor = _ErroModoBiblioteca  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "leitura", pacote)
    monkeypatch.setitem(sys.modules, "leitura.cliente", cliente)

    class _BibliotecaSemCredencial:
        def ler_fichas_da_classe(self, _ctx: Any, classe: str) -> dict[str, Any]:
            raise _ErroModoBiblioteca(f"credencial de banco indisponível no modo biblioteca ({classe})")

    herdada = compilar_projecoes(
        raiz=raiz,
        revisao="bib-2",
        leitor=_BibliotecaSemCredencial(),
        ativar=True,
        incluir_compostos=False,
    )
    assert herdada.herdada is True
    assert herdada.digest == res.digest
    assert "fornada-bib" in herdada.aviso
    assert os.readlink(raiz / "current") == res.digest


_PAPEIS_ANTIGOS = ("casa_leitor_porta", "casa_leitor_motor")


def _arvore_no_ar(familia: str, variavel: str, marco: str) -> Path:
    """A árvore da família no ar (ou a de `variavel`), conferida pelo caminho `marco` dentro dela."""
    for candidata in (os.environ.get(variavel), f"/opt/platafirma/current/{familia}"):
        if candidata and (Path(candidata) / marco).exists():
            return Path(candidata)
    pytest.fail(f"árvore de {familia} ausente: defina {variavel} ou promova a família")


def _sem_comentario_sql(texto: str) -> str:
    return "\n".join(linha.split("--", 1)[0] for linha in texto.splitlines())


def test_papeis_antigos_recusados() -> None:
    """Só pf_leitor_ro lê o fichário: os papéis antigos saem do banco, dos segredos e de quem os usava."""
    init = _arvore_no_ar("conhecimento", "PF_CONHECIMENTO_RAIZ", "casa-db/init") / "casa-db" / "init"
    leitores = _sem_comentario_sql((init / "002_leitores.sql").read_text(encoding="utf-8"))
    revoga = _sem_comentario_sql((init / "003_revoga_leitores_antigos.sql").read_text(encoding="utf-8"))
    assert "pf_leitor_ro" in leitores
    for papel in _PAPEIS_ANTIGOS:
        assert papel not in leitores, f"002 ainda cria ou confere {papel}"
        assert papel in revoga, f"003 não remove {papel}"
    # o 003 tira o login, a conexão, as sessões, os privilégios e os objetos antes de remover o papel
    for passo in ("NOLOGIN", "REVOKE CONNECT", "pg_terminate_backend", "REVOKE ALL PRIVILEGES", "DROP OWNED BY",
                  "DROP ROLE IF EXISTS"):
        assert passo in revoga, passo
    # o aceite falha se algum papel antigo sobrar em pg_roles
    assert "papel antigo ainda presente" in revoga

    # o armário de chaves não guarda mais as senhas deles, e `seg segredo listar` não as mostra
    armario = _arvore_no_ar("core", "PF_CORE_RAIZ", "deploy/armario-de-chaves.yaml") / "deploy" / "armario-de-chaves.yaml"
    texto_armario = armario.read_text(encoding="utf-8")
    for segredo in ("CASA_LEITOR_PORTA_PASSWORD", "CASA_LEITOR_MOTOR_PASSWORD"):
        assert segredo not in texto_armario, f"{segredo} ainda no armário de chaves"

    # e nenhum código do harness autentica com eles
    achados: list[str] = []
    for pasta in ("bin", "lib", "borda", "registro", "deploy"):
        base = RAIZ_HARNESS / pasta
        if not base.is_dir():
            continue
        for arq in base.rglob("*"):
            if not arq.is_file() or "__pycache__" in arq.parts:
                continue
            txt = arq.read_text(encoding="utf-8", errors="ignore")
            achados += [f"{arq.relative_to(RAIZ_HARNESS)}: {p}" for p in _PAPEIS_ANTIGOS if p in txt]
    assert achados == [], f"papel antigo ainda referenciado: {achados}"


def test_compilar_stacks_ordena_compose_base_antes_de_override() -> None:
    """DT #1527: casa.dado ordena valores alfabeticamente, pondo override antes do compose base."""
    from projecoes import compilar_stacks

    stacks = compilar_stacks(
        [
            {
                "chave": "stack:conhecimento",
                "dados": {
                    "familia-de-release": ["platafirma-conhecimento"],
                    "compose": [
                        "/opt/platafirma/current/conhecimento/docker-compose.override.yml",
                        "/opt/platafirma/current/conhecimento/docker-compose.yml",
                    ],
                },
            }
        ]
    )
    assert stacks[0]["compose"] == [
        "/opt/platafirma/current/conhecimento/docker-compose.yml",
        "/opt/platafirma/current/conhecimento/docker-compose.override.yml",
    ]


def test_porta_yaml_retira_write_file_e_alinha_mesa_e_acervo() -> None:
    """4268.r10 e DT #1598: write_file sai de transporte, vai a retirados e mesa/acervo ficam alinhados."""
    porta = yaml.safe_load((RAIZ_HARNESS / "registro" / "porta.yaml").read_text(encoding="utf-8"))
    transporte = porta["transporte"]
    assert "write_file" not in transporte
    assert {"malote", "ler_arquivo", "monta_sessao"} <= set(transporte)
    assert porta.get("retirados", {}).get("write_file") == "dev"
    assert "lint" in porta["verbos"] and "conferir" in porta["verbos"]

    desc_mesa = str(porta["verbos"]["mesa"]["descricao"])
    assert "rascunho" in desc_mesa

    desc_acervo = str(porta["verbos"]["acervo"]["descricao"])
    assert "documento da casa" not in desc_acervo
    atos_bloco = desc_acervo.split("atos:", 1)[1]
    atos_acervo = {a.strip() for a in atos_bloco.split(",") if a.strip()}
    for retirado in ("psql", "consultar", "medir", "gerar", "gerador"):
        assert retirado not in atos_acervo

