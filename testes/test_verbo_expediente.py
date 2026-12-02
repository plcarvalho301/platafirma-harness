# sobre: componente:verbo-expediente
# verifica: interface-de-verbo:expediente
"""Teste de fronteira e comportamento do verbo `expediente` (#4622).

Cobre o ciclo completo da sessão (`abrir`/`chegar`, `ler`, `trocar-chapeu`, `descansar`),
a preservação da seção `trabalho` e de rascunhos de card, a remoção dos atos legados
(`montar`, `cadeirinha`, `rotear`, `catalogo`), a validação do registro tipado plano contra
`verbo.schema.json` e `lib/ajuda/gerar.py`, e o manifesto em `registro/porta.yaml`.
"""
from __future__ import annotations

import json
import os
import stat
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

from ajuda.gerar import DadosFicharioAjuda, compilar_ajuda  # noqa: E402
from descanso.memoria import PRAZO_SESSAO_S, Fixtura  # noqa: E402

BIN_EXPEDIENTE = RAIZ_HARNESS / "bin" / "expediente"

_PERSONA_FIXTURE = """# Gabriel Chimpanzé

## Gerências

- **back-end** — código de servidor.
- **interfaces** — contratos de interface.

## Nomes

- cadeira **engenharia**: desenvolvimento
- chapéu **back-end**: backend
- chapéu **interfaces**: interface
"""


def _preparar_ambiente(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    """Cria ambiente hermético com fixtura de Valkey, nomes, casa local e stub de coleta."""
    fixtura = tmp_path / "valkey.json"
    fixtura.write_text(
        json.dumps(
            {
                "chaves": [],
                "trabalhos": {
                    "engenharia": {
                        "card:4622": {
                            "chave": "card:4622",
                            "cadeira": "engenharia",
                            "situacao": "em_curso",
                            "estagio": "em-execucao",
                            "proxima_jogada": "Consolidar ciclo do expediente",
                            "corpo": "execução da story",
                        }
                    }
                },
                "rascunhos": {
                    "card:4622": {
                        "nota": {
                            "trabalho": "card:4622",
                            "nome": "nota",
                            "conteudo": "rascunho permanente do card",
                            "versao": "v1",
                        }
                    }
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    nomes = tmp_path / "nomes.md"
    nomes.write_text(_PERSONA_FIXTURE, encoding="utf-8")

    casa_dir = tmp_path / "casa"
    (casa_dir / "instancias" / "persona").mkdir(parents=True)
    (casa_dir / "instancias" / "chapeu").mkdir(parents=True)
    (casa_dir / "instancias" / "persona" / "engenharia.md").write_text(
        "# Gabriel Chimpanzé\nPersona de engenharia.\n", encoding="utf-8"
    )
    (casa_dir / "instancias" / "chapeu" / "interfaces.md").write_text(
        "# Interfaces\nEspaço de problema de interfaces.\n", encoding="utf-8"
    )
    (casa_dir / "instancias" / "chapeu" / "back-end.md").write_text(
        "# Back-end\nEspaço de problema de back-end.\n", encoding="utf-8"
    )

    bin_stub = tmp_path / "bin"
    bin_stub.mkdir()
    descansar_stub = bin_stub / "descansar"
    descansar_stub.write_text(
        f"#!{sys.executable}\n"
        "import pathlib, sys\n"
        "if len(sys.argv) >= 3 and sys.argv[1] == '_coletar':\n"
        "    pathlib.Path(sys.argv[2]).unlink(missing_ok=True)\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    descansar_stub.chmod(descansar_stub.stat().st_mode | stat.S_IXUSR)

    pidfile = tmp_path / "descanso.pid"
    env = dict(os.environ)
    env.pop("PF_SESSAO", None)
    env.pop("PF_ORDEM_ID", None)
    env["PF_VALKEY_FIXTURE"] = str(fixtura)
    env["PF_NOMES_FIXTURE"] = str(nomes)
    env["PF_CASA_DIR"] = str(casa_dir)
    env["PF_PORTA_DIR"] = str(tmp_path / "porta-ausente")
    env["PF_BIN"] = str(bin_stub)
    env["PF_DESCANSO_PIDFILE"] = str(pidfile)
    env["PF_HARNESS_DIR"] = str(RAIZ_HARNESS)
    return env, fixtura, pidfile


def _rodar_exp(
    args: list[str],
    env: dict[str, str],
    *,
    stdin: str = "",
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(BIN_EXPEDIENTE), *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        check=False,
    )


def _erro_stderr(proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    linhas = [ln for ln in proc.stderr.splitlines() if ln.strip()]
    assert linhas, f"stderr vazio (stdout={proc.stdout!r})"
    dado = json.loads(linhas[-1])
    assert isinstance(dado, dict) and "erro" in dado, f"recusa fora do contrato: {dado!r}"
    return dict(dado["erro"])


def test_abrir_e_chegar_criam_sessao_gravam_48h_e_preservam_trabalhos(tmp_path: Path) -> None:
    """`abrir` e alias `chegar` abrem sessão sem sessao_id, gravam roteiro/sessao (48h) e preservam trabalhos."""
    env, fixtura, _ = _preparar_ambiente(tmp_path)

    for ato in ("abrir", "chegar"):
        proc = _rodar_exp(
            [ato, "--cadeira", "engenharia", "--chapeu", "interfaces", "--pergunta", "Executar 4622", "--json"],
            env,
        )
        assert proc.returncode == 0, proc.stderr
        saida = json.loads(proc.stdout)
        chaves_ordem = list(saida.keys())
        assert chaves_ordem[-1] == "pauta", "pauta deve sair por último no pacote"
        assert saida["cadeira"] == "engenharia"
        assert saida["chapeu"] == "interfaces"
        assert saida["revisao_roteiro"] == 1
        assert saida["pauta"]["total_trabalhos"] == 1
        sid = saida["sessao_id"]

        estado = json.loads(fixtura.read_text(encoding="utf-8"))
        assert f"sessao:{sid}" in estado["chaves"]
        assert estado["roteiros"][sid]["prazo_s"] == PRAZO_SESSAO_S
        assert estado["sessao_sec"][sid]["prazo_s"] == PRAZO_SESSAO_S
        assert "card:4622" in estado["trabalhos"]["engenharia"]


def test_reabrir_com_sessao_ativa_recusa_sessao_ja_aberta_e_encerrada_permite(tmp_path: Path) -> None:
    """Reabertura com sessão ativa recusa saída 2 `sessao-ja-aberta`; PF_SESSAO vencido não trava abertura."""
    env, fixtura, _ = _preparar_ambiente(tmp_path)
    p1 = _rodar_exp(
        ["abrir", "--cadeira", "engenharia", "--pergunta", "Turno 1", "--json"],
        env,
    )
    assert p1.returncode == 0, p1.stderr
    sid = json.loads(p1.stdout)["sessao_id"]
    antes = fixtura.read_text(encoding="utf-8")

    p2 = _rodar_exp(
        ["chegar", "--cadeira", "engenharia", "--pergunta", "Turno 2", "--sessao-id", sid, "--json"],
        env,
    )
    assert p2.returncode == 2
    assert _erro_stderr(p2)["codigo"] == "sessao-ja-aberta"
    assert fixtura.read_text(encoding="utf-8") == antes

    env_antiga = dict(env)
    env_antiga["PF_SESSAO"] = "sessao-ja-encerrada-0000"
    p3 = _rodar_exp(
        ["abrir", "--cadeira", "engenharia", "--pergunta", "Nova conversa", "--json"],
        env_antiga,
    )
    assert p3.returncode == 0, p3.stderr
    assert json.loads(p3.stdout)["sessao_id"] != "sessao-ja-encerrada-0000"


def test_cadeira_desconhecida_recusa_e_chapeu_errado_abre_sem_chapeu(tmp_path: Path) -> None:
    """Cadeira desconhecida sai 2 `cadeira-desconhecida`; chapéu não casado abre sem chapéu com aviso (4596.r13)."""
    env, fixtura, _ = _preparar_ambiente(tmp_path)
    antes = fixtura.read_text(encoding="utf-8")

    p_cad = _rodar_exp(
        ["abrir", "--cadeira", "inexistente", "--pergunta", "Teste", "--json"],
        env,
    )
    assert p_cad.returncode == 2
    err = _erro_stderr(p_cad)
    assert err["codigo"] == "cadeira-desconhecida"
    assert "engenharia" in err["cura"]
    assert fixtura.read_text(encoding="utf-8") == antes

    p_ch = _rodar_exp(
        ["abrir", "--cadeira", "engenharia", "--chapeu", "comportamneto", "--pergunta", "Teste", "--json"],
        env,
    )
    assert p_ch.returncode == 0, p_ch.stderr
    saida = json.loads(p_ch.stdout)
    assert saida["chapeu"] is None
    assert any("comportamneto" in av for av in saida["avisos"])


def test_ler_remonta_sessao_sem_alterar_lousa_e_valida_sessao(tmp_path: Path) -> None:
    """`ler` remonta roteiro e pauta sem mutar a lousa; sem sessão sai 2 e inexistente sai 1."""
    env, fixtura, _ = _preparar_ambiente(tmp_path)

    p_sem = _rodar_exp(["ler", "--json"], env)
    assert p_sem.returncode == 2
    assert _erro_stderr(p_sem)["codigo"] == "sem-sessao"

    p_inex = _rodar_exp(["ler", "--sessao-id", "nao-existe", "--json"], env)
    assert p_inex.returncode == 1
    assert _erro_stderr(p_inex)["codigo"] == "chave-inexistente"

    p_ab = _rodar_exp(
        ["abrir", "--cadeira", "engenharia", "--chapeu", "interfaces", "--pergunta", "Abrir", "--json"],
        env,
    )
    sid = json.loads(p_ab.stdout)["sessao_id"]
    antes = fixtura.read_text(encoding="utf-8")

    p_ler = _rodar_exp(["ler", "--sessao-id", sid, "--json"], env)
    assert p_ler.returncode == 0, p_ler.stderr
    saida = json.loads(p_ler.stdout)
    assert saida["sessao_id"] == sid
    assert saida["cadeira"] == "engenharia"
    assert saida["chapeu"] == "interfaces"
    assert saida["revisao_roteiro"] == 1
    assert saida["pauta"]["total_trabalhos"] == 1
    assert fixtura.read_text(encoding="utf-8") == antes


def test_trocar_chapeu_atualiza_revisao_devolve_delta_e_valida_sessao(tmp_path: Path) -> None:
    """`trocar-chapeu` incrementa revisão e devolve delta; sem sessão sai 2 e inexistente sai 1."""
    env, _, _ = _preparar_ambiente(tmp_path)

    p_sem = _rodar_exp(["trocar-chapeu", "--chapeu", "back-end", "--json"], env)
    assert p_sem.returncode == 2
    assert _erro_stderr(p_sem)["codigo"] == "sem-sessao"

    p_inex = _rodar_exp(["trocar-chapeu", "--sessao-id", "nao-existe", "--chapeu", "back-end", "--json"], env)
    assert p_inex.returncode == 1
    assert _erro_stderr(p_inex)["codigo"] == "chave-inexistente"

    p_ab = _rodar_exp(
        ["abrir", "--cadeira", "engenharia", "--chapeu", "interfaces", "--pergunta", "Abrir", "--json"],
        env,
    )
    sid = json.loads(p_ab.stdout)["sessao_id"]

    p_tr = _rodar_exp(["trocar-chapeu", "--sessao-id", sid, "--chapeu", "back-end", "--json"], env)
    assert p_tr.returncode == 0, p_tr.stderr
    saida = json.loads(p_tr.stdout)
    assert saida["status"] == "ok"
    assert saida["chapeu_anterior"] == "interfaces"
    assert saida["chapeu_efetivo"] == "back-end"
    assert saida["revisao_roteiro"] == 2
    assert "Espaço de problema de back-end" in saida["delta"]


def test_descansar_encerra_preserva_trabalho_despacha_coleta_e_recusa_erros(tmp_path: Path) -> None:
    """`descansar` sem sessão sai 2, JSON inválido sai 2, e com sessão limpa fita preservando trabalho (4596.r52)."""
    env, fixtura, pidfile = _preparar_ambiente(tmp_path)
    antes_vazio = fixtura.read_text(encoding="utf-8")

    p_sem = _rodar_exp(["descansar", "--json"], env)
    assert p_sem.returncode == 2
    assert _erro_stderr(p_sem)["codigo"] == "sem-sessao"
    assert fixtura.read_text(encoding="utf-8") == antes_vazio

    p_ab = _rodar_exp(
        ["abrir", "--cadeira", "engenharia", "--chapeu", "interfaces", "--pergunta", "Abrir", "--json"],
        env,
    )
    ab_json = json.loads(p_ab.stdout)
    sid = ab_json["sessao_id"]
    oid = ab_json["ordem_id"]

    estado_pre = json.loads(fixtura.read_text(encoding="utf-8"))
    estado_pre["rascunhos"][f"sessao:{sid}"] = {"tmp": {"conteudo": "efêmero"}}
    estado_pre["rascunhos"][f"turno:{oid}"] = {"tmp": {"conteudo": "efêmero turno"}}
    fixtura.write_text(json.dumps(estado_pre, ensure_ascii=False), encoding="utf-8")
    snapshot_com_sessao = fixtura.read_text(encoding="utf-8")

    p_bad = _rodar_exp(["descansar", "--sessao-id", sid, "--json"], env, stdin="{invalido")
    assert p_bad.returncode == 2
    assert _erro_stderr(p_bad)["codigo"] == "observacoes-invalidas"
    assert fixtura.read_text(encoding="utf-8") == snapshot_com_sessao

    p_ok = _rodar_exp(
        ["descansar", "--sessao-id", sid, "--json"],
        env,
        stdin=json.dumps({"sinal": "preferencia", "texto": "lote pequeno"}),
    )
    assert p_ok.returncode == 0, p_ok.stderr
    saida = json.loads(p_ok.stdout)
    assert saida["encerrada"] is True
    assert saida["trabalho_preservado"] is True
    assert saida["coleta_despachada"] is True
    assert pidfile.is_file() and pidfile.read_text(encoding="utf-8").strip().isdigit()

    mem = Fixtura(fixtura)
    assert not mem.existe(sid)
    estado_pos = json.loads(fixtura.read_text(encoding="utf-8"))
    assert sid not in estado_pos.get("roteiros", {})
    assert sid not in estado_pos.get("sessao_sec", {})
    assert f"sessao:{sid}" not in estado_pos.get("rascunhos", {})
    assert f"turno:{oid}" not in estado_pos.get("rascunhos", {})
    assert "card:4622" in estado_pos["trabalhos"]["engenharia"]
    assert "card:4622" in estado_pos["rascunhos"]


@pytest.mark.parametrize(
    ("ato_legado", "codigo_esperado"),
    [
        ("montar", "ato-desconhecido"),
        ("rotear", "ato-desconhecido"),
        ("catalogo", "ato-desconhecido"),
        ("inexistente", "ato-desconhecido"),
        ("encerrar", "variante-em-escrita"),
    ],
)
def test_atos_legados_e_desconhecidos_recusam_sem_tocar_lousa(
    tmp_path: Path, ato_legado: str, codigo_esperado: str
) -> None:
    """Atos removidos (`montar`, `rotear`, `catalogo`) e desconhecidos saem 2 sem tocar a lousa."""
    env, fixtura, _ = _preparar_ambiente(tmp_path)
    antes = fixtura.read_text(encoding="utf-8")

    proc = _rodar_exp([ato_legado], env)
    assert proc.returncode == 2
    err = _erro_stderr(proc)
    assert err["codigo"] == codigo_esperado
    if ato_legado == "montar":
        assert err["proximo"] == "expediente ler --help"
        p_flag = _rodar_exp(["abrir", "--perfil", "cadeirinha"], env)
        assert p_flag.returncode == 2
        assert _erro_stderr(p_flag)["codigo"] == "flag-desconhecida"
    assert fixtura.read_text(encoding="utf-8") == antes


def test_registro_esquema_plano_e_ajuda_compilada_offline(tmp_path: Path) -> None:
    """`registro/verbos/expediente.yaml` valida no esquema, compila ajuda offline e serve `chegar --help`."""
    reg_path = RAIZ_HARNESS / "registro" / "verbos" / "expediente.yaml"
    reg = yaml.safe_load(reg_path.read_text(encoding="utf-8"))

    campos = reg["esquema_entrada"]["campos"]
    assert reg["esquema_entrada"]["plano"] is True
    assert set(campos.keys()) == {
        "ato",
        "sessao_id",
        "cadeira",
        "chapeu",
        "pergunta",
        "carimbo",
        "tem_project",
        "observacoes",
    }
    assert set(campos["ato"]["enum"]) == {"abrir", "chegar", "ler", "trocar-chapeu", "descansar"}
    for legado in ("montar", "rotear", "catalogo", "cadeirinha"):
        assert legado not in campos["ato"]["enum"]

    ops_por_nome = {op["nome"]: op for op in reg["operacoes"]}
    assert list(ops_por_nome.keys()) == ["abrir", "ler", "trocar-chapeu", "descansar"]
    assert ops_por_nome["abrir"]["aliases"] == ["chegar"]
    assert ops_por_nome["abrir"]["exige_sessao"] is False
    assert ops_por_nome["abrir"]["escrita"] is True
    assert ops_por_nome["ler"]["exige_sessao"] is True
    assert ops_por_nome["ler"]["escrita"] is False
    assert ops_por_nome["trocar-chapeu"]["exige_sessao"] is True
    assert ops_por_nome["descansar"]["exige_sessao"] is True

    for cod in reg["codigos"]:
        assert "corrija e tente novamente" not in cod["cura"].lower()

    res = compilar_ajuda(
        arvore=RAIZ_HARNESS,
        sha="0000000",
        saida_dir=tmp_path / "ajuda",
        ensaio=False,
        consultar_fichario=lambda: DadosFicharioAjuda(
            fornada="teste", verbos={}, atos={}, gatilhos={}
        ),
    )
    assert "expediente" in res.verbos_compilados
    comp = yaml.safe_load((tmp_path / "ajuda" / "expediente.yaml").read_text(encoding="utf-8"))
    assert "chegar" in comp["ajuda_atos"]
    assert comp["ajuda_atos"]["chegar"] == comp["ajuda_atos"]["abrir"]

    env, _, _ = _preparar_ambiente(tmp_path)
    p_help = _rodar_exp(["chegar", "--help"], env)
    assert p_help.returncode == 0, p_help.stderr
    assert "expediente abrir" in p_help.stdout


def test_manifesto_porta_carga_imediata_e_convivencia_transitoria() -> None:
    """`registro/porta.yaml` marca `busca` e `expediente` imediatos e preserva `monta_sessao`/`descansar`."""
    porta = yaml.safe_load((RAIZ_HARNESS / "registro" / "porta.yaml").read_text(encoding="utf-8"))
    verbos = porta["verbos"]
    transporte = porta["transporte"]
    retirados = porta.get("retirados") or {}

    assert verbos["busca"].get("sempre_carregada") is True
    assert verbos["expediente"].get("sempre_carregada") is True
    desc_exp = verbos["expediente"]["descricao"]
    for palavra in ("abrir", "chegar", "ler", "trocar-chapeu", "descansar"):
        assert palavra in desc_exp
    for legado in ("montar", "rotear", "catalogo"):
        assert legado not in desc_exp
    assert len(desc_exp) <= 1024

    assert "monta_sessao" in transporte
    assert transporte["monta_sessao"].get("modelo") is not False
    assert "descansar" in verbos
    assert verbos["descansar"].get("modelo") is not False
    assert "monta_sessao" not in retirados
    assert "descansar" not in retirados
