# verifica: politica:0012
"""Provas executáveis da Política 0012 — a produção lê pelo leitor, do banco ou da projeção.

Cobre na fita 2 (tasks t3 e t4 do card #4517):
- compilador único de projeções (`lib/projecoes`) com procedência (`versao_formato`,
  `ficha`, `fornada`, `revisao`, `digest`, `compilado_em`) e recusa de versão desconhecida;
- compilação real dos artefatos compostos (`vista-alcance`, `pipelines`, `ajuda`) com
  `incluir_compostos=True`, fidelidade do `--ensaio` e invalidação por mudança de fontes do harness;
- espelhamento 1:1 com os campos reais das fichas vivas na Olaria (`endereco-clone`, `volta`, etc.);
- herança de `projecoes/current` com aviso explícito quando leitor/banco (soquete ou biblioteca)
  estão fora do ar;
- reaproveitamento por fornada e troca atômica de `current` / `anterior` + reversão independente;
- resolução de stacks, famílias, bancos, telas e terceiros pelas projeções sem banco no ar;
- zero chamadas HTTP à Olaria nos quatro geradores e zero uso de `acervo.stack` nem das
  cópias manuais (`familias.json`, `bancos.json`, `telas.json`) no código de produção.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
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
from projecoes import (  # noqa: E402
    VERSAO_FORMATO,
    ErroLeitorIndisponivel,
    ErroVersaoProjecao,
    ativar_projecao,
    compilar_projecoes,
    ler_manifesto,
    ler_projecao_json,
    reverter_projecao,
)


class _LeitorFalso:
    """Stub de leitor único que serve lotes YAML por classe para testes determinísticos."""

    def __init__(self, fornada: str, fichas_por_classe: dict[str, list[dict[str, Any]]]) -> None:
        self.fornada = fornada
        self.fichas_por_classe = fichas_por_classe
        self.chamadas: list[str] = []

    def ler_fichas_da_classe(self, _ctx: Any, classe: str) -> dict[str, Any]:
        self.chamadas.append(classe)
        itens = self.fichas_por_classe.get(classe, [])
        return {
            "ok": True,
            "forma": "ler_fichas_da_classe",
            "classe": classe,
            "versao": self.fornada,
            "yaml": yaml.safe_dump(itens, allow_unicode=True, sort_keys=False),
        }


class _ErroBancoBiblioteca(Exception):
    """Simula exceção específica de banco/leitor lançada no modo biblioteca."""


class _LeitorIndisponivel:
    """Stub que simula leitor único / banco fora do ar (incluindo exceção de modo biblioteca)."""

    def ler_fichas_da_classe(self, _ctx: Any, classe: str) -> dict[str, Any]:
        raise _ErroBancoBiblioteca(f"banco indisponível para {classe}")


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
    }


def _criar_arvore_harness_minima(base: Path) -> Path:
    """Cria uma árvore mínima de harness com base de vista-alcance para testar compostos."""
    arvore = base / "arvore-harness"
    (arvore / "registro").mkdir(parents=True, exist_ok=True)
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
    }
    (arvore / "registro" / "vista-alcance.yaml").write_text(
        yaml.safe_dump(vista_base, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return arvore


def test_procedencia_projecoes(tmp_path: Path) -> None:
    """Toda projeção grava versão, ficha, fornada, revisão e digest; os 4 geradores não usam HTTP à Olaria."""
    raiz = tmp_path / "projecoes"
    arvore = _criar_arvore_harness_minima(tmp_path)
    leitor = _LeitorFalso("fornada-001", _fichas_exemplo())

    # Ensaio valida compostos e devolve o mesmo digest da compilação real sem gravar nada em raiz
    res_ensaio = compilar_projecoes(
        raiz=raiz,
        arvore_harness=arvore,
        revisao="abc1234",
        leitor=leitor,
        ensaio=True,
        incluir_compostos=True,
        compilado_em="2026-11-29T12:00:00Z",
    )
    assert not (raiz / "current").exists()
    assert "vista_alcance" in res_ensaio.projecoes

    res = compilar_projecoes(
        raiz=raiz,
        arvore_harness=arvore,
        revisao="abc1234",
        leitor=_LeitorFalso("fornada-001", _fichas_exemplo()),
        ativar=True,
        incluir_compostos=True,
        compilado_em="2026-11-29T12:00:00Z",
    )
    assert res.compilada is True
    assert res.ativada is True
    assert res.digest == res_ensaio.digest
    assert (raiz / "current" / "vista-alcance.yaml").is_file()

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


def test_projecao_herdada_sem_banco(tmp_path: Path) -> None:
    """Com leitor e banco inacessíveis (inclusive modo biblioteca), herda current com aviso de fornada e data."""
    raiz = tmp_path / "projecoes"
    with pytest.raises(ErroLeitorIndisponivel):
        compilar_projecoes(raiz=raiz, leitor=_LeitorIndisponivel(), incluir_compostos=False)

    res1 = compilar_projecoes(
        raiz=raiz,
        revisao="sha-1",
        leitor=_LeitorFalso("fornada-viva-1", _fichas_exemplo()),
        ativar=True,
        incluir_compostos=False,
        compilado_em="2026-11-29T10:00:00Z",
    )
    res_herdada = compilar_projecoes(
        raiz=raiz,
        revisao="sha-2",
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
    """Fornada e fontes iguais reaproveitam; fornada ou fonte nova recompila, troca current e permite reversão."""
    raiz = tmp_path / "projecoes"
    arvore = _criar_arvore_harness_minima(tmp_path)
    res1 = compilar_projecoes(
        raiz=raiz,
        arvore_harness=arvore,
        revisao="sha-1",
        leitor=_LeitorFalso("fornada-A", _fichas_exemplo()),
        ativar=True,
        incluir_compostos=True,
    )
    assert res1.compilada is True

    # Mesma fornada e mesmas fontes -> reaproveita sem recompilar
    res_reap = compilar_projecoes(
        raiz=raiz,
        arvore_harness=arvore,
        revisao="sha-2",
        leitor=_LeitorFalso("fornada-A", _fichas_exemplo()),
        ativar=True,
        incluir_compostos=True,
    )
    assert res_reap.reaproveitada is True
    assert res_reap.compilada is False
    assert res_reap.digest == res1.digest

    # Mesma fornada mas fonte do harness alterada -> recompila
    vista_arq = arvore / "registro" / "vista-alcance.yaml"
    vista_arq.write_text(vista_arq.read_text(encoding="utf-8") + "# mudanca\n", encoding="utf-8")
    res_fonte = compilar_projecoes(
        raiz=raiz,
        arvore_harness=arvore,
        revisao="sha-2b",
        leitor=_LeitorFalso("fornada-A", _fichas_exemplo()),
        ativar=True,
        incluir_compostos=True,
    )
    assert res_fonte.compilada is True
    assert res_fonte.digest != res1.digest

    # Fornada nova -> novo digest, ativa só depois do portão, e preserva anterior
    res2 = compilar_projecoes(
        raiz=raiz,
        arvore_harness=arvore,
        revisao="sha-3",
        leitor=_LeitorFalso("fornada-B", _fichas_exemplo()),
        ativar=False,
        incluir_compostos=True,
    )
    assert res2.compilada is True
    assert res2.digest != res_fonte.digest
    assert os.readlink(raiz / "current") == res_fonte.digest

    ativar_projecao(res2.digest, raiz=raiz)
    assert os.readlink(raiz / "current") == res2.digest
    assert os.readlink(raiz / "anterior") == res_fonte.digest

    # Volta independente da release
    antes, depois = reverter_projecao(raiz=raiz)
    assert antes == res2.digest
    assert depois == res_fonte.digest
    assert os.readlink(raiz / "current") == res_fonte.digest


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

    # Bancos (via analise/receita.py)
    from analise.receita import bancos_registrados

    bancos = bancos_registrados()
    assert bancos["casa"]["conteiner"] == "casa-db"
    assert "mdm_rh" not in bancos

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
