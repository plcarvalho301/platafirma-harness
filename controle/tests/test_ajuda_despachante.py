# componente: componente:leitura
"""Testes unitários e de ponte para os degraus da ajuda, mapa de saída 1 e despachante comum."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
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


def _gravar_atomico(destino: Path, conteudo: str, *, modo: int | None = None) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(dir=str(destino.parent), prefix=f".{destino.name}.")
    tmp = Path(tmp_str)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as arq:
            arq.write(conteudo)
            arq.flush()
            os.fsync(arq.fileno())
        if modo is not None:
            tmp.chmod(modo)
        os.replace(tmp, destino)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _arvore_ficticia(tmp_path: Path, *, compilado: bool = False) -> Path:
    atos_orig = (RAIZ / "registro" / "atos.yaml").read_text(encoding="utf-8")
    _gravar_atomico(tmp_path / "registro" / "atos.yaml", atos_orig)
    _gravar_atomico(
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
    _gravar_atomico(
        tmp_path / "registro" / "verbos" / "exemplo.yaml",
        yaml.safe_dump(verbo_cfg, allow_unicode=True, sort_keys=False),
    )
    if compilado:
        resp_v = avaliar_pedido_ajuda("exemplo", ["--help"], arvore=tmp_path)
        resp_l = avaliar_pedido_ajuda("exemplo", ["listar", "--help"], arvore=tmp_path)
        resp_p = avaliar_pedido_ajuda("exemplo", ["promover", "--help"], arvore=tmp_path)
        _gravar_atomico(
            tmp_path / "registro" / "ajuda" / "exemplo.yaml",
            yaml.safe_dump(
                {
                    "verbo": "exemplo",
                    "frase": "opera itens de demonstração",
                    "ajuda_verbo": resp_v.stdout,
                    "ajuda_atos": {"listar": resp_l.stdout, "promover": resp_p.stdout},
                },
                allow_unicode=True,
                sort_keys=False,
            ),
        )
    return tmp_path


def test_degrau_1_e_degrau_2_respeitam_tetos_e_isolam_ato() -> None:
    espec = EspecificacaoAjuda(
        verbo="exemplo",
        frase="opera itens de demonstração",
        atos=(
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
        ),
        exemplos=("exemplo listar", "exemplo promover app"),
    )
    texto_v = montar_ajuda_verbo(espec)
    assert len(texto_v.encode("utf-8")) < TETO_VERBO_BYTES
    assert "exemplo — opera itens de demonstração" in texto_v
    assert "detalhe do ato: exemplo <ato> --help" in texto_v
    assert "ficha: busca ler verbo:exemplo" in texto_v
    assert "--reconstruir" not in texto_v

    texto_p = montar_ajuda_ato(espec, "promover")
    assert texto_p is not None
    assert len(texto_p.encode("utf-8")) < TETO_ATO_BYTES
    assert "uso: exemplo promover <alvo>\n     exemplo promover --reconstruir <alvo>" in texto_p
    assert "--reconstruir" in texto_p
    assert "exemplo listar" not in texto_p
    assert montar_ajuda_ato(espec, "inexistente") is None


def test_servir_sem_artefato_monta_offline_com_aviso_e_com_artefato_cala_aviso(tmp_path: Path) -> None:
    arvore = _arvore_ficticia(tmp_path / "bruta", compilado=False)
    sem_comp = avaliar_pedido_ajuda("exemplo", ["--help"], arvore=arvore)
    assert sem_comp.atendido and sem_comp.saida == 0
    assert "exemplo — opera itens de demonstração" in sem_comp.stdout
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


def test_recusas_de_uso_saem_2_em_seis_campos_e_apontam_ajuda_do_ato(tmp_path: Path) -> None:
    arvore = _arvore_ficticia(tmp_path, compilado=True)

    resp_inex = avaliar_pedido_ajuda("exemplo", ["banana", "--help"], arvore=arvore)
    assert resp_inex.atendido and resp_inex.saida == 2
    assert resp_inex.stdout == ""
    assert resp_inex.recusa is not None
    assert resp_inex.recusa.codigo == "ato-desconhecido"
    assert resp_inex.recusa.proximo != "exemplo --help"
    assert resp_inex.recusa.proximo.endswith(" --help")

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
    _gravar_atomico(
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
    ultima = json.loads(r_err.stderr.strip().splitlines()[-1])
    erro = ultima["erro"]
    assert isinstance(erro, dict)
    for campo in ("codigo", "onde", "recebido", "regra", "cura", "proximo"):
        assert campo in erro
    assert erro["proximo"] != "exemplo --help"

    env_sem_py = {**env_ok, "PF_AJUDA_PYTHON": str(tmp_path / "python-inexistente")}
    r_dep = subprocess.run([str(script), "--help"], capture_output=True, text=True, env=env_sem_py, timeout=10, check=False)
    assert r_dep.returncode == 3
    assert "dependência ausente" in r_dep.stderr
