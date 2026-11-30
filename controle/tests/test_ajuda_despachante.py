# componente: componente:leitura
"""Testes unitários e de ponte para os degraus da ajuda, mapa de saída 1 e despachante comum."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[2]
LIB = RAIZ / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from ajuda.degraus import (
    TETO_ATO_BYTES,
    TETO_VERBO_BYTES,
    EntradaAto,
    EspecificacaoAjuda,
    ItemFlag,
    gravar_texto_atomico,
    montar_ajuda_ato,
    montar_ajuda_verbo,
)
from ajuda.mapa import (
    ContextoMapa,
    VinculoVerbo,
    cura_alcance_ausente,
    proxima_chamada_saida_1,
    resolver_saida_1,
)
from ajuda.servir import (
    DetalheRecusaUso,
    avaliar_pedido_ajuda,
    construir_recusa_ato,
    construir_recusa_flag,
    construir_recusa_uso,
)


def _arvore_ficticia(tmp_path: Path, *, compilado: bool = False) -> Path:
    atos_orig = (RAIZ / "registro" / "atos.yaml").read_text(encoding="utf-8")
    gravar_texto_atomico(tmp_path / "registro" / "atos.yaml", atos_orig)
    gravar_texto_atomico(
        tmp_path / "registro" / "porta.yaml",
        yaml.safe_dump(
            {"verbos": {"exemplo": {"descricao": "opera itens de demonstração · use para testes"}}},
            allow_unicode=True,
        ),
    )
    verbo_cfg = {
        "verbo": "exemplo",
        "operacoes": [
            {
                "nome": "listar",
                "ato_catalogo": "ler",
                "escrita": False,
                "resumo": "lista os itens gravados",
                "uso": ["exemplo listar [--json]"],
                "flags": [{"flag": "--json", "resumo": "emite listagem em JSON"}],
                "exemplo": "exemplo listar --json",
            },
            {
                "nome": "promover",
                "ato_catalogo": "escrever",
                "escrita": True,
                "resumo": "publica revisão verificada",
                "uso": [
                    "exemplo promover <alvo> [--motivo <txt>]",
                    "exemplo promover --reconstruir <alvo>",
                ],
                "flags": [
                    {"flag": "--motivo <txt>", "resumo": "registra a razão da promoção"},
                    {"flag": "--reconstruir", "resumo": "recompõe artefatos sem mudar revisão"},
                ],
                "exemplo": "exemplo promover app abc1234",
            },
        ],
        "exemplos": ["exemplo listar", "exemplo promover app abc1234"],
        "variantes": {"ver": "listar", "subir": "promover"},
        "variantes_flag": {"--formato-json": "--json"},
    }
    gravar_texto_atomico(
        tmp_path / "registro" / "verbos" / "exemplo.yaml",
        yaml.safe_dump(verbo_cfg, allow_unicode=True, sort_keys=False),
    )
    if compilado:
        resp_v = avaliar_pedido_ajuda("exemplo", ["--help"], arvore=tmp_path)
        resp_l = avaliar_pedido_ajuda("exemplo", ["listar", "--help"], arvore=tmp_path)
        resp_p = avaliar_pedido_ajuda("exemplo", ["promover", "--help"], arvore=tmp_path)
        gravar_texto_atomico(
            tmp_path / "registro" / "ajuda" / "exemplo.yaml",
            yaml.safe_dump(
                {
                    "verbo": "exemplo",
                    "frase": "opera itens de demonstração",
                    "tem_ficha": False,
                    "ajuda_verbo": resp_v.stdout,
                    "ajuda_atos": {"listar": resp_l.stdout, "promover": resp_p.stdout},
                },
                allow_unicode=True,
                sort_keys=False,
            ),
        )
    return tmp_path


def test_degrau_1_e_degrau_2_respeitam_tetos_isolam_ato_e_condicionam_ficha() -> None:
    atos = (
        EntradaAto(
            nome="listar",
            resumo="lista os itens gravados",
            uso=("exemplo listar [--json]",),
            flags=(ItemFlag(flag="--json", resumo="emite JSON"),),
            exemplo="exemplo listar",
        ),
        EntradaAto(
            nome="promover",
            resumo="publica revisão verificada",
            uso=("exemplo promover <alvo>", "exemplo promover --reconstruir <alvo>"),
            flags=(ItemFlag(flag="--reconstruir", resumo="recompõe artefatos"),),
            exemplo="exemplo promover app",
            escrita=True,
        ),
    )
    espec_com_ficha = EspecificacaoAjuda(
        verbo="exemplo",
        frase="opera itens de demonstração",
        atos=atos,
        exemplos=("exemplo listar", "exemplo promover app"),
        tem_ficha=True,
    )
    texto_v = montar_ajuda_verbo(espec_com_ficha)
    assert len(texto_v.encode("utf-8")) < TETO_VERBO_BYTES
    assert "exemplo — opera itens de demonstração" in texto_v
    assert "detalhe do ato: exemplo <ato> --help" in texto_v
    assert "ficha: busca ler verbo:exemplo" in texto_v
    assert "--reconstruir" not in texto_v

    texto_p = montar_ajuda_ato(espec_com_ficha, "promover")
    assert texto_p is not None
    assert len(texto_p.encode("utf-8")) < TETO_ATO_BYTES
    assert "uso: exemplo promover <alvo>\n     exemplo promover --reconstruir <alvo>" in texto_p
    assert "--reconstruir" in texto_p
    assert "ficha: busca ler verbo:exemplo" in texto_p
    assert "exemplo listar" not in texto_p
    assert montar_ajuda_ato(espec_com_ficha, "inexistente") is None

    espec_sem_ficha = EspecificacaoAjuda(
        verbo="exemplo",
        frase="opera itens de demonstração",
        atos=atos,
        exemplos=("exemplo listar",),
        tem_ficha=False,
    )
    assert "ficha:" not in montar_ajuda_verbo(espec_sem_ficha)
    assert "ficha:" not in (montar_ajuda_ato(espec_sem_ficha, "promover") or "")


def test_servir_sem_artefato_monta_offline_com_aviso_e_com_artefato_cala_aviso(tmp_path: Path) -> None:
    arvore = _arvore_ficticia(tmp_path / "bruta", compilado=False)
    sem_comp = avaliar_pedido_ajuda("exemplo", ["--help"], arvore=arvore)
    assert sem_comp.atendido and sem_comp.saida == 0
    assert "exemplo — opera itens de demonstração" in sem_comp.stdout
    assert "ficha:" not in sem_comp.stdout
    assert "ausente; servindo das fontes locais" in sem_comp.stderr
    assert sem_comp.stderr.count("\n") == 1

    arvore_comp = _arvore_ficticia(tmp_path / "comp", compilado=True)
    com_comp = avaliar_pedido_ajuda("exemplo", ["--ajuda"], arvore=arvore_comp)
    assert com_comp.atendido and com_comp.saida == 0
    assert com_comp.stderr == ""
    assert com_comp.stdout == sem_comp.stdout

    ato_comp = avaliar_pedido_ajuda("exemplo", ["promover", "--help"], arvore=arvore_comp)
    assert ato_comp.atendido and ato_comp.saida == 0
    assert "exemplo promover <alvo>" in ato_comp.stdout
    assert "exemplo listar" not in ato_comp.stdout


def test_recusas_de_uso_deixam_proximo_vazio_sem_sugestao_e_apontam_ato_quando_proximo(tmp_path: Path) -> None:
    arvore = _arvore_ficticia(tmp_path, compilado=True)

    resp_inex = avaliar_pedido_ajuda("exemplo", ["banana", "--help"], arvore=arvore)
    assert resp_inex.atendido and resp_inex.saida == 2
    assert resp_inex.stdout == ""
    assert resp_inex.recusa is not None
    assert resp_inex.recusa.codigo == "ato-desconhecido"
    assert resp_inex.recusa.proximo == ""
    assert "listar, promover" in resp_inex.recusa.cura

    rec_perto = construir_recusa_ato("exemplo", "lista", arvore=arvore)
    assert rec_perto.codigo == "ato-desconhecido"
    assert rec_perto.proximo == "exemplo listar --help"
    assert "você quis dizer 'listar'?" in rec_perto.cura

    rec_var = construir_recusa_ato("exemplo", "subir", arvore=arvore)
    assert rec_var.codigo == "variante-em-escrita"
    assert rec_var.proximo == "exemplo promover --help"

    rec_flag = construir_recusa_flag("exemplo", "listar", "--formato-json", arvore=arvore)
    assert rec_flag.codigo == "flag-desconhecida"
    assert "--json" in rec_flag.cura
    assert rec_flag.proximo == "exemplo listar --help"

    rec_uso = construir_recusa_uso(
        "exemplo",
        "listar",
        DetalheRecusaUso(proximo="exemplo --help"),
        arvore=arvore,
    )
    assert rec_uso.proximo == "exemplo listar --help"


def test_mapa_proxima_chamada_saida_1_cobre_quatro_regras() -> None:
    vinculos = {
        "tarefas": VinculoVerbo("tarefas", frozenset({"ler", "escrever"}), frozenset({"card"})),
        "casa": VinculoVerbo("casa", frozenset({"ler", "escrever"}), frozenset({"verbo", "classe"})),
        "acervo": VinculoVerbo("acervo", frozenset({"ler", "escrever"}), frozenset({"obra"})),
    }

    ctx_outro = ContextoMapa(vinculos=vinculos, verbo_atual="casa")
    assert proxima_chamada_saida_1("ler", "card", "card:4485", contexto=ctx_outro) == "tarefas ler card:4485"

    ctx_inex = ContextoMapa(vinculos=vinculos, objeto_inexistente=True)
    assert proxima_chamada_saida_1("ler", "verbo", "verbo:fantasma", contexto=ctx_inex) == "busca consultar fantasma"
    assert proxima_chamada_saida_1("ler", "obra", "obra:posix", contexto=ctx_inex) == "busca buscar posix"
    assert "busca buscar" not in proxima_chamada_saida_1("ler", "card", "4485", contexto=ctx_inex)

    res_sem = resolver_saida_1("ler", "classe-orfa", "classe-orfa:1", contexto=ctx_outro)
    assert res_sem.proximo == ""
    assert res_sem.cura_alcance == cura_alcance_ausente("classe-orfa")
    assert "fichário" in res_sem.cura_alcance


def test_ponte_servir_sh_atende_ajuda_recusa_e_falha_3_sem_python(tmp_path: Path) -> None:
    arvore = _arvore_ficticia(tmp_path, compilado=True)
    servir_sh = RAIZ / "lib" / "ajuda" / "servir.sh"
    script = tmp_path / "verbo_sh"
    gravar_texto_atomico(
        script,
        f"""#!/usr/bin/env bash
set -euo pipefail
source "{servir_sh}"
ajuda_atender_se_pedida exemplo "$@"
cmd="$1"
shift || true
case "$cmd" in
  listar) printf 'ok-listar\\n' ;;
  *) ajuda_recusar_ato exemplo "$cmd" ;;
esac
""",
        modo=0o755,
    )

    env_ok = {**os.environ, "PF_HARNESS_DIR": str(arvore), "PF_AJUDA_PYTHON": sys.executable}

    r_help = subprocess.run([str(script), "--help"], capture_output=True, text=True, env=env_ok, timeout=10, check=False)
    assert r_help.returncode == 0
    assert "exemplo — opera itens de demonstração" in r_help.stdout

    r_ok = subprocess.run([str(script), "listar"], capture_output=True, text=True, env=env_ok, timeout=10, check=False)
    assert r_ok.returncode == 0 and r_ok.stdout.strip() == "ok-listar"

    r_err = subprocess.run([str(script), "desconhecido"], capture_output=True, text=True, env=env_ok, timeout=10, check=False)
    assert r_err.returncode == 2
    linhas_err = [ln for ln in r_err.stderr.splitlines() if ln.strip()]
    assert len(linhas_err) == 1
    ultima = json.loads(linhas_err[-1])
    erro = ultima["erro"]
    assert isinstance(erro, dict)
    for campo in ("codigo", "onde", "recebido", "regra", "cura", "proximo"):
        assert campo in erro
    assert erro["proximo"] == ""

    env_sem_py = {**env_ok, "PF_AJUDA_PYTHON": str(tmp_path / "python-inexistente")}
    r_dep = subprocess.run([str(script), "--help"], capture_output=True, text=True, env=env_sem_py, timeout=10, check=False)
    assert r_dep.returncode == 3
    assert "dependência ausente" in r_dep.stderr


def test_tarefas_ajuda_de_subcomando_e_recusa_estruturada_dt1566_dt1567(tmp_path: Path) -> None:
    """DT #1566 e DT #1567: ajuda de subcomando em insumo/dt e recusa de 6 campos em modelo."""
    tarefas_bin = RAIZ / "bin" / "tarefas"
    env = {
        **os.environ,
        "PF_HARNESS_DIR": str(RAIZ),
        "PF_PROJECOES_DIR": str(tmp_path / "projecoes-vazias"),
        "PF_AJUDA_PYTHON": sys.executable,
    }

    # DT #1566: `tarefas insumo criar --help` e `tarefas insumo criar 3952 --help`
    for args in (["insumo", "criar", "--help"], ["insumo", "criar", "3952", "--help"]):
        r = subprocess.run([str(tarefas_bin), *args], capture_output=True, text=True, env=env, timeout=15, check=False)
        assert r.returncode == 0, r.stderr
        assert "--vira" in r.stdout
        assert "--titulo" in r.stdout
        assert "--desc-stdin" in r.stdout
        assert "apagar" not in r.stdout
        assert len(r.stdout.encode("utf-8")) <= TETO_ATO_BYTES

    # DT #1566: `tarefas insumo --help` lista integrar e descartar, não apagar
    r_ins = subprocess.run([str(tarefas_bin), "insumo", "--help"], capture_output=True, text=True, env=env, timeout=15, check=False)
    assert r_ins.returncode == 0, r_ins.stderr
    assert "integrar" in r_ins.stdout
    assert "descartar" in r_ins.stdout
    assert "apagar" not in r_ins.stdout
    assert len(r_ins.stdout.encode("utf-8")) <= TETO_ATO_BYTES

    # DT #1566: `tarefas dt admitir --help` traz sinopse e flags do admitir
    r_dt = subprocess.run([str(tarefas_bin), "dt", "admitir", "--help"], capture_output=True, text=True, env=env, timeout=15, check=False)
    assert r_dt.returncode == 0, r_dt.stderr
    assert "--medido-em" in r_dt.stdout
    assert "--evidencia" in r_dt.stdout
    assert "--raio" in r_dt.stdout
    assert "--esperado" in r_dt.stdout
    assert "--stack" in r_dt.stdout
    assert len(r_dt.stdout.encode("utf-8")) <= TETO_ATO_BYTES

    # DT #1567: `tarefas modelo insumo` e `tarefas modelo comentario insumo` saem 2 com 6 campos
    for args in (["modelo", "insumo"], ["modelo", "comentario", "insumo"]):
        r_mod = subprocess.run([str(tarefas_bin), *args], capture_output=True, text=True, env=env, timeout=15, check=False)
        assert r_mod.returncode == 2
        linhas_err = [ln for ln in r_mod.stderr.splitlines() if ln.strip()]
        erro = json.loads(linhas_err[-1])["erro"]
        for campo in ("codigo", "onde", "recebido", "regra", "cura", "proximo"):
            assert campo in erro and erro[campo], f"campo {campo} vazio em {erro}"
        assert "tarefas insumo criar" in erro["proximo"]
        assert "--vira" in erro["proximo"]
        assert "corrija e tente novamente" in erro["cura"]
