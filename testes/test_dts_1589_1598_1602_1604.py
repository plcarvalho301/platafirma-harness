# componente: componente:verbo-acervo
"""Provas executáveis dos DTs 1589, 1598, 1602 e 1604 em platafirma-harness."""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

HARNESS = Path(__file__).resolve().parents[1]
LIB = HARNESS / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

import fichas_operacionais  # noqa: E402
from poda import poda as poda_mod  # noqa: E402


# ------------------------------------------------------------------ DT 1598
def test_dt1598_porta_yaml_acervo_casa_com_executavel_e_registro() -> None:
    """A descrição do acervo em registro/porta.yaml lista exatamente os 32 atos do executável."""
    porta = yaml.safe_load((HARNESS / "registro" / "porta.yaml").read_text(encoding="utf-8"))
    desc = str(porta["verbos"]["acervo"]["descricao"])
    m = re.search(r"atos:\s*(.+)$", desc, re.S)
    assert m is not None, "descrição de acervo sem lista `atos:`"
    atos_porta = [a.strip() for a in m.group(1).split(",") if a.strip()]

    reg_acervo = yaml.safe_load((HARNESS / "registro" / "verbos" / "acervo.yaml").read_text(encoding="utf-8"))
    atos_reg = [str(op["nome"]) for op in reg_acervo["operacoes"]]

    cab_bin = (HARNESS / "bin" / "acervo").read_text(encoding="utf-8").splitlines()[:25]
    linha_atos = next(ln for ln in cab_bin if ln.startswith("# atos:"))
    sem_par = re.sub(r"\([^)]*\)", "", linha_atos.split(":", 1)[1])
    atos_bin = [a.strip() for a in sem_par.split(",") if a.strip()]

    assert set(atos_porta) == set(atos_reg) == set(atos_bin)
    assert len(atos_porta) == len(atos_reg) == 32
    for fantasma in ("consultar", "medir", "gerar", "gerador", "psql"):
        assert fantasma not in atos_porta
    for faltava in ("pipeline", "criar", "trocar", "renomear", "admitir", "descartar", "ensaiar"):
        assert faltava in atos_porta


# ------------------------------------------------------------------ DT 1589
class _LeitorStubMotor:
    """Stub hermético do leitor único para `motor` e `ajuste`."""

    def __init__(self, motor_ficha: dict[str, Any], ajustes_fichas: list[dict[str, Any]]) -> None:
        self._motor = motor_ficha
        self._ajustes = ajustes_fichas

    def listar(self, _ctx: Any, classe: str, **_kw: Any) -> dict[str, Any]:
        if classe == "motor":
            return {"ok": True, "resultado": {"itens": [{"chave": self._motor["chave"]}], "parcial": False}}
        return {"ok": True, "resultado": {"itens": [], "parcial": False}}

    def ler(self, _ctx: Any, chaves: list[str], **_kw: Any) -> dict[str, Any]:
        if chaves == [self._motor["chave"]]:
            return {
                "ok": True,
                "resultado": {
                    "conteudo": json.dumps(self._motor, ensure_ascii=False),
                    "parcial": False,
                    "versao": "v1",
                },
            }
        return {"ok": False, "recusa": {"codigo": "chave-inexistente", "saida": 1}}

    def ler_fichas_da_classe(self, _ctx: Any, classe: str) -> dict[str, Any]:
        if classe == "ajuste":
            corpo = {"classe": "ajuste", "fichas": self._ajustes}
            return {
                "ok": True,
                "resultado": {
                    "classe": "ajuste",
                    "versao": "f1",
                    "yaml": yaml.safe_dump(corpo, allow_unicode=True, sort_keys=False),
                },
            }
        return {"ok": False, "recusa": {"codigo": "classe-inexistente"}}


def test_dt1589_instancia_do_motor_le_fichas_ajuste_sem_lista_duplicada(tmp_path: Path) -> None:
    """`registro_instancias` deriva `ajustes` das fichas `ajuste` ligadas por `ajusta` a `motor:rag`."""
    md_dir = tmp_path / "casa" / "instancias" / "ajuste" / "motor-rag"
    md_dir.mkdir(parents=True)
    (md_dir / "aviso-de-cobertura-fraca.md").write_text(
        "# Aviso\n\n## Para mais\n\nMarca mais fraca.\n\n## Custo\n\nDesconfia de resposta boa.\n",
        encoding="utf-8",
    )
    (md_dir / "minimo-de-secao.md").write_text(
        "# Minimo\n\n## Para mais\n\nDescarta capa.\n\n## Custo\n\nPerde secao curta.\n",
        encoding="utf-8",
    )
    (md_dir / "revisor.md").write_text(
        "# Revisor\n\n## Para mais\n\nReordena funil.\n\n## Custo\n\nMais latencia.\n",
        encoding="utf-8",
    )

    motor_sem_lista = {
        "chave": "motor:rag",
        "classe": "motor",
        "dados": {
            "enderecos": [{"endpoint": "http://127.0.0.1:8101/search", "stack": "busca"}],
            "nao-e-ajuste": [{"RAG_API_TOKEN": "credencial"}],
        },
        "ligacoes": {
            "saida": {},
            "chegada": {
                "ajusta": [
                    "ajuste:motor-rag:aviso-de-cobertura-fraca",
                    "ajuste:motor-rag:minimo-de-secao",
                    "ajuste:motor-rag:revisor",
                ]
            },
        },
    }
    ajustes = [
        {
            "chave": "ajuste:motor-rag:aviso-de-cobertura-fraca",
            "dados": {
                "onde": "compose · MIN_SIM",
                "valor": "0.342",
                "faixa": "0 a 1",
                "fase": "9 montagem",
                "como-se-mede": "erro total",
            },
            "ligacoes": {"ajusta": "motor:rag"},
        },
        {
            "chave": "ajuste:motor-rag:minimo-de-secao",
            "dados": {
                "onde": "env · CHUNK_MIN_SECTION_CHARS",
                "valor": "80",
                "faixa": "0 a 400",
                "fase": "3 corte",
                "como-se-mede": "front-matter no top-k",
            },
            "ligacoes": {"ajusta": "motor:rag"},
        },
        {
            "chave": "ajuste:motor-rag:revisor",
            "dados": {
                "onde": "compose · RERANK_MODEL",
                "valor": "(vazio — desligado)",
                "faixa": "nome do modelo; vazio desliga",
                "fase": "8 revisao",
                "como-se-mede": "hit@1 x tempo",
            },
            "ligacoes": {"ajusta": "motor:rag"},
        },
        {
            "chave": "ajuste:verbo-busca:tamanho-da-pagina",
            "dados": {"onde": "lib/busca/retorno.py", "valor": "50"},
            "ligacoes": {"ajusta": "verbo:busca"},
        },
    ]

    reg = fichas_operacionais.registro_instancias(_LeitorStubMotor(motor_sem_lista, ajustes), release=tmp_path)
    rag = reg["rag"]
    por_slug = {a["slug"]: a for a in rag["ajustes"]}
    assert set(por_slug) == {"aviso-de-cobertura-fraca", "minimo-de-secao", "revisor"}
    assert por_slug["aviso-de-cobertura-fraca"]["var"] == "MIN_SIM"
    assert por_slug["aviso-de-cobertura-fraca"]["onde"] == "compose"
    assert por_slug["aviso-de-cobertura-fraca"]["geracao"] == "aviso_de_cobertura_fraca"
    assert por_slug["aviso-de-cobertura-fraca"]["sobe"] == "Marca mais fraca."
    assert por_slug["aviso-de-cobertura-fraca"]["custa"] == "Desconfia de resposta boa."
    assert por_slug["minimo-de-secao"]["onde"] == "env"
    assert por_slug["minimo-de-secao"]["var"] == "CHUNK_MIN_SECTION_CHARS"
    assert por_slug["revisor"]["codigo"] == ""


# ------------------------------------------------------------------ DT 1602
def test_dt1602_consumidores_sem_acervo_ler_ou_listar_casa() -> None:
    """`bin/_minuta/ler`, `conferir.py` e `bin/expediente` não invocam `acervo ler/listar casa`."""
    alvos = [
        HARNESS / "bin" / "_minuta" / "ler",
        HARNESS / "bin" / "_release" / "conferir" / "conferir.py",
        HARNESS / "bin" / "expediente",
    ]
    for arq in alvos:
        texto = arq.read_text(encoding="utf-8")
        assert "acervo ler casa" not in texto, f"{arq} ainda referencia `acervo ler casa`"
        assert "acervo listar casa" not in texto, f"{arq} ainda referencia `acervo listar casa`"
        assert '["acervo", "ler", "casa"' not in texto, f"{arq} ainda chama acervo ler casa"
        assert '["acervo", "listar", "casa"' not in texto, f"{arq} ainda chama acervo listar casa"


def test_dt1602_minuta_ler_usa_ops_arvore_da_release(tmp_path: Path) -> None:
    """`bin/_minuta/ler` lista e lê minutas via `ops listar/ler arvore-da-release`."""
    ops_stub = tmp_path / "ops-stub"
    ops_stub.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "args = sys.argv[1:]\n"
        "if args == ['listar', 'arvore-da-release', 'platafirma-casa', 'minuta']:\n"
        "    print('minuta/0042-teste.md')\n"
        "elif args == ['ler', 'arvore-da-release', 'platafirma-casa', 'minuta/0042-teste.md']:\n"
        "    print('# 0042 — Teste\\n\\nAberta por: ti · 2026-11-30\\nConvocadas: produto\\n\\n## Posição — ti\\n\\nFeito.\\n')\n"
        "else:\n"
        "    sys.stderr.write(f'chamada inesperada: {args}\\n')\n"
        "    sys.exit(2)\n",
        encoding="utf-8",
    )
    ops_stub.chmod(ops_stub.stat().st_mode | stat.S_IXUSR)

    env = dict(os.environ)
    env["PF_OPS_BIN"] = str(ops_stub)
    env["PF_CADEIRA"] = "ti"
    env.pop("MINUTA_REPO", None)

    r_lista = subprocess.run(
        [sys.executable, str(HARNESS / "bin" / "_minuta" / "ler")],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert r_lista.returncode == 0, r_lista.stderr
    assert "0042  Teste  aberta por ti" in r_lista.stdout

    r_ler = subprocess.run(
        [sys.executable, str(HARNESS / "bin" / "_minuta" / "ler"), "42"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert r_ler.returncode == 0, r_ler.stderr
    assert "# 0042 — Teste" in r_ler.stdout


# ------------------------------------------------------------------ DT 1604
def test_dt1604_poda_aviso_corte_emite_busca_ler_retorno() -> None:
    """`lib/poda/poda.py` emite `busca ler retorno:<sid>:<n>` nos avisos de corte, sem `ler_arquivo`."""
    dados = poda_mod.DadosAvisoCorte(
        alca="retorno:sessao-1:7",
        bytes_total=60_000,
        faltam_bytes=12_000,
        forma="listagem",
        constitutiva=True,
        linhas_fora=80,
        offset_proximo=48_000,
    )
    aviso = poda_mod.formatar_aviso_corte(dados)
    assert "ler_arquivo" not in aviso
    assert "busca ler retorno:sessao-1:7 --offset 48000" in aviso
    assert "busca ler retorno:sessao-1:7 --linhas 1-100" in aviso
    assert 'busca ler retorno:sessao-1:7 --termo "…"' in aviso


def test_dt1604_ops_ler_telemetria_serve_logs_publicados(tmp_path: Path) -> None:
    """`ops ler telemetria log:<porta|teste|release-gate>/<arq>` lê, filtra e confina symlinks."""
    inst = tmp_path / "instancia"
    (inst / "var" / "log" / "teste").mkdir(parents=True)
    (inst / "var" / "log" / "release-gate").mkdir(parents=True)
    (inst / "var" / "log" / "porta").mkdir(parents=True)

    (inst / "var" / "log" / "teste" / "run1.txt").write_text(
        "linha 1 ok\nlinha 2 FALHA no caso X\nlinha 3 fim\n", encoding="utf-8"
    )
    (inst / "var" / "log" / "release-gate" / "abc123.txt").write_text(
        "gate: inicio\ngate: vermelho\n", encoding="utf-8"
    )
    (inst / "var" / "log" / "porta" / "r1.json").write_text(
        '{"exit_code": 0, "stdout": {"texto": "pronto"}}\n', encoding="utf-8"
    )
    fora = tmp_path / "segredo.txt"
    fora.write_text("nao-vazar\n", encoding="utf-8")
    (inst / "var" / "log" / "teste" / "escape.txt").symlink_to(fora)

    env = dict(os.environ)
    env["PLATAFIRMA_INSTANCIA"] = str(inst)
    env.pop("PF_PORTA_RESULTADOS_DIR", None)
    ops_bin = str(HARNESS / "bin" / "ops")

    r_termo = subprocess.run(
        [ops_bin, "ler", "telemetria", "log:teste/run1.txt", "--termo", "falha"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert r_termo.returncode == 0, r_termo.stderr
    assert r_termo.stdout == "2: linha 2 FALHA no caso X\n"

    r_gate = subprocess.run(
        [ops_bin, "ler", "telemetria", "log:release-gate/abc123.txt", "--json"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert r_gate.returncode == 0, r_gate.stderr
    payload = json.loads(r_gate.stdout)
    assert payload["chave"] == "log:release-gate/abc123.txt"
    assert "vermelho" in payload["conteudo"]

    r_porta = subprocess.run(
        [ops_bin, "ler", "telemetria", "log:porta/r1.json"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert r_porta.returncode == 0, r_porta.stderr
    assert '"pronto"' in r_porta.stdout

    r_esc = subprocess.run(
        [ops_bin, "ler", "telemetria", "log:teste/escape.txt"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert r_esc.returncode == 4
    err_esc = json.loads(r_esc.stderr.strip().splitlines()[-1])
    assert err_esc["erro"]["codigo"] == "fora-de-morada"

    r_inval = subprocess.run(
        [ops_bin, "ler", "telemetria", "log:porta/sem-json.txt"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert r_inval.returncode == 2
    err_inval = json.loads(r_inval.stderr.strip().splitlines()[-1])
    assert err_inval["erro"]["codigo"] == "chave-mal-formada"


# ------------------------------------------------------------------ DT 1664
class _LeitorMotorComDocumento:
    """Stub hermético do leitor único: fichas com documento em git devolvem markdown no `ler`."""

    def __init__(self, motores: list[dict[str, Any]], servicos: list[dict[str, Any]] | None = None) -> None:
        self._motores = motores
        self._servicos = servicos or []

    def listar(self, _ctx: Any, classe: str, **_kw: Any) -> dict[str, Any]:
        if classe == "motor":
            return {
                "ok": True,
                "resultado": {"itens": [{"chave": m["chave"]} for m in self._motores], "parcial": False},
            }
        return {"ok": True, "resultado": {"itens": [], "parcial": False}}

    def ler(self, _ctx: Any, chaves: list[str], **_kw: Any) -> dict[str, Any]:
        chave = chaves[0]
        if chave == "motor:harness:suite-de-testes":
            return {
                "ok": True,
                "resultado": {
                    "chave": chave,
                    "morada": "git",
                    "referencia": "referencias/instancias/motor/harness/suite-de-testes.md",
                    "conteudo": "# Suíte de testes\n\nEntidade: motor\n",
                    "parcial": False,
                    "versao": "6dc9dd17752e97c570895936656bb83cc5b2de5d",
                },
            }
        if chave == "servico:marcacao:marcacao-api":
            return {
                "ok": True,
                "resultado": {
                    "chave": chave,
                    "morada": "git",
                    "referencia": "referencias/instancias/servico/marcacao/marcacao-api.md",
                    "conteudo": "# Marcação API\n\nEntidade: servico\n",
                    "parcial": False,
                    "versao": "abc123",
                },
            }
        return {"ok": False, "recusa": {"codigo": "chave-inexistente", "saida": 1}}

    def ler_fichas_da_classe(self, _ctx: Any, classe: str) -> dict[str, Any]:
        if classe == "motor":
            corpo = {"classe": "motor", "fichas": self._motores}
        elif classe == "servico":
            corpo = {"classe": "servico", "fichas": self._servicos}
        elif classe == "ajuste":
            corpo = {"classe": "ajuste", "fichas": []}
        else:
            return {"ok": False, "recusa": {"codigo": "classe-inexistente"}}
        return {
            "ok": True,
            "resultado": {
                "classe": classe,
                "versao": "01a231a6-92dd-7174-b32e-264723dc22e1",
                "yaml": yaml.safe_dump(corpo, allow_unicode=True, sort_keys=False),
            },
        }


def test_dt1664_registro_instancias_le_motor_com_referencia_markdown(tmp_path: Path) -> None:
    """`registro_instancias` lê `motor` via lote sem falhar quando uma ficha tem referência markdown."""
    motores = [
        {
            "chave": "motor:harness:suite-de-testes",
            "dados": {"metodo": "deterministico"},
            "ligacoes": {"faz-parte-de": "stack:verbos"},
        },
        {
            "chave": "motor:motor:raciocinador",
            "dados": {"metodo": "deterministico"},
        },
        {
            "chave": "motor:rag",
            "dados": {
                "enderecos": {"estado": "ativa", "endpoint": "http://127.0.0.1:8101/search", "stack": "busca"},
                "metodo": "probabilistico",
            },
            "ligacoes": {"faz-parte-de": "stack:busca"},
        },
    ]
    servicos = [
        {
            "chave": "servico:marcacao:marcacao-api",
            "dados": {
                "conteiner": "marcacao-api",
                "endereco-http": "http://127.0.0.1:8788",
                "token-em": str(tmp_path / "TOKEN"),
            },
            "ligacoes": {"faz-parte-de": "stack:marcacao"},
        },
    ]

    reg = fichas_operacionais.registro_instancias(
        _LeitorMotorComDocumento(motores, servicos), release=tmp_path
    )

    assert set(reg) == {"harness:suite-de-testes", "marcacao", "motor:raciocinador", "rag"}
    assert reg["rag"]["estado"] == "ativa"
    assert reg["rag"]["endpoint"] == "http://127.0.0.1:8101/search"
    assert reg["harness:suite-de-testes"] == {"ajustes": []}
    assert reg["marcacao"]["endpoint"] == "http://127.0.0.1:8788"


def test_dt1664_ler_ficha_com_documento_git_resolve_pelo_lote() -> None:
    """`ler_ficha` resolve os dados estruturados pelo lote quando `ler` devolve documento em git."""
    motores = [
        {
            "chave": "motor:harness:suite-de-testes",
            "dados": {"metodo": "deterministico"},
            "ligacoes": {"faz-parte-de": "stack:verbos"},
        },
    ]
    ficha = fichas_operacionais.ler_ficha("motor:harness:suite-de-testes", _LeitorMotorComDocumento(motores))

    assert ficha is not None
    assert ficha["chave"] == "motor:harness:suite-de-testes"
    assert ficha["dados"]["metodo"] == "deterministico"
    assert ficha["ligacoes"]["saida"]["faz-parte-de"] == "stack:verbos"


def test_dt1664_json_corrompido_no_banco_continua_saindo_3() -> None:
    """Conteúdo não-JSON vindo da morada banco continua falhando fechado como `LeitorIndisponivel`."""

    class _LeitorCorrompido:
        def ler(self, _ctx: Any, chaves: list[str], **_kw: Any) -> dict[str, Any]:
            return {
                "ok": True,
                "resultado": {
                    "chave": chaves[0],
                    "morada": "banco",
                    "conteudo": "{json-invalido",
                    "parcial": False,
                },
            }

    try:
        fichas_operacionais.ler_ficha("motor:rag", _LeitorCorrompido())
    except fichas_operacionais.LeitorIndisponivel as exc:
        assert "ficha motor:rag ilegível" in str(exc)
    else:
        raise AssertionError("deveria falhar fechado em JSON inválido da morada banco")
