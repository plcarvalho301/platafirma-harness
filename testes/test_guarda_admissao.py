# componente: componente:verbo-ops
"""test_guarda_admissao — prova ponta a ponta da guarda da admissão em pipeline de teste (card #4507).

Cobre em ambiente hermético (sem importar o core nem tocar banco Olaria, rastreador ou Kroki vivos):
- compilação real de testes/pipelines/guarda-admissao.yaml por lib/pipelines/gerar.py contra
  registro/porta.yaml e registro/esquemas/pipeline.schema.json (versão 2);
- despacho por processo via bin/ops despachar usando o artefato compilado, o passo ler-ramo
  emitindo {ler-ramo.sha}, a chamada única a ops verificar (gabarito:admissao,
  gabarito:antipadroes-de-codigo, gabarito:conferir-diagramas) e o passo sincronizar;
- commit com #<card> conforme segue para sincronizar (saída 0) sem chamar Kroki quando não há figura;
- commit sem #<card> para em saída 2 (guarda-recusou) antes do sincronizar;
- arquivo de teste legado não tocado em AD3 devolve nao-sei com marca_catraca antes de 2026-12-31
  e segue para sincronizar, e barra em saída 2 (guarda-recusou) após 2026-12-31;
- lint mudo para em saída 3 (guarda-indisponivel), sem nada conforme e sem rodar sincronizar;
- diff com figura aciona gabarito:conferir-diagramas na mesma chamada única (Kroki 200 segue,
  Kroki 400 barra em 2, Kroki fora do ar falha fechada em 3, raster proibido barra em 2);
- extração limpa pelo sha no ExitStack não vaza arquivo sujo da bancada e limpa o temporário.
"""
from __future__ import annotations

import http.server
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

HARNESS_ROOT = Path(__file__).resolve().parents[1]
BIN_OPS = HARNESS_ROOT / "bin" / "ops"
PIPELINE_SRC = HARNESS_ROOT / "testes" / "pipelines" / "guarda-admissao.yaml"
ESQUEMA_PIPELINE = HARNESS_ROOT / "registro" / "esquemas" / "pipeline.schema.json"
PORTA_YAML_REAL = HARNESS_ROOT / "registro" / "porta.yaml"
VISTA_ALCANCE_REAL = HARNESS_ROOT / "registro" / "vista-alcance.yaml"

for _pasta in (HARNESS_ROOT / "lib", HARNESS_ROOT / "bin"):
    if str(_pasta) not in sys.path:
        sys.path.insert(0, str(_pasta))

from _lint.lista import parse_lista
from pipelines import gerar as pipelines_gerar
from verificador import (
    AlvoVerificado,
    AmbienteVerificacao,
    ReguaFicha,
    executar as executar_verificador,
)
from verificador.borda import converter_chamada
from verificador.portoes import carregar_vista_verificar
from verificador.tipos import SERVICO_LINT

SAIDA_OK = 0
SAIDA_USO = 2
SAIDA_DEPENDENCIA = 3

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

_GABARITO_CODIGO = """\
# Antipadrões de código

Entidade: gabarito
Rev: 1

## Critérios

| # | alvo | o que confere | fonte | detector | severidade | cura |
|---|---|---|---|---|---|---|
| C1 | código | lê variável de ambiente na importação | casa | `predicado AMBIENTE_NA_IMPORTACAO` | aviso | Leia o ambiente dentro de função. |
"""

_GABARITO_DIAGRAMAS = """\
# Conferência de diagramas

Entidade: gabarito
Rev: 1

| Item | Falha se | Corrija |
|---|---|---|
| Raster | há PNG ou JPG em wiki ou landing page | publique o SVG |
"""


class _DubleFicharioVerificador:
    """Fichário em memória para a camada comum do verificador."""

    def __init__(self) -> None:
        self._reguas = {
            "gabarito:admissao": ReguaFicha(
                chave="gabarito:admissao",
                forma="gabarito",
                sobre=("card", "repositorio"),
                contra_o_que="construcao",
                garantido_por=SERVICO_LINT,
                versao="1",
            ),
            "gabarito:antipadroes-de-codigo": ReguaFicha(
                chave="gabarito:antipadroes-de-codigo",
                forma="gabarito",
                sobre=("componente",),
                contra_o_que="construcao",
                garantido_por=SERVICO_LINT,
                versao="1",
            ),
            "gabarito:conferir-diagramas": ReguaFicha(
                chave="gabarito:conferir-diagramas",
                forma="gabarito",
                sobre=("figura",),
                contra_o_que="construcao",
                garantido_por=SERVICO_LINT,
                versao="1",
            ),
        }

    def ler_regua(self, chave: str) -> ReguaFicha | None:
        return self._reguas.get(chave)

    def regua_padrao(self, _classe: str) -> str | None:
        return None

    def ler_alvo(self, _chave: str) -> AlvoVerificado | None:
        return None

    def linhagem_compativel(self, classe_alvo: str, sobre: Sequence[str]) -> bool:
        norm = classe_alvo.removeprefix("shape:")
        return any(s.removeprefix("shape:") == norm for s in sobre)


class _DubleFicharioEsteira:
    """Fichário hermético em memória para os predicados AD3–AD5."""

    def __init__(self) -> None:
        self._fichas: dict[str, dict[str, Any]] = {
            "componente:verificador": {
                "chave": "componente:verificador",
                "classe": "componente",
                "ligacoes": {"saida": {"versiona-se-em": ["repositorio:platafirma-harness"]}},
            },
        }

    def ficha(self, chave: str) -> Mapping[str, Any] | None:
        return self._fichas.get(chave)

    def fichas_de_teste(self, _repositorio: str | None = None) -> Sequence[Mapping[str, Any]]:
        return ()

    def vereditos(self, _familia: str, _sha: str) -> Sequence[Mapping[str, Any]]:
        return ()

    def decisoes_do_dono(self, _familia: str, _sha: str) -> Sequence[Mapping[str, Any]]:
        return ()


class _GravadorMemoria:
    def gravar(self, _chave: str, _registro: Any, **_kwargs: Any) -> None:
        return None


class _ServidorLocal:
    """Servidor HTTP hermético em 127.0.0.1:0 para rastreador e Kroki."""

    def __init__(self, handler_cls: type[http.server.BaseHTTPRequestHandler]) -> None:
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> _ServidorLocal:
        self._thread.start()
        return self

    def __exit__(self, *_args: Any) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self._thread.join(timeout=5)


def _criar_servidor_rastreador(estado: str = "em-execucao") -> _ServidorLocal:
    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            corpo = json.dumps({"estado": estado, "descricao": "story #4507"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def log_message(self, _fmt: str, *_args: Any) -> None:
            return None

    return _ServidorLocal(_Handler)


def _criar_servidor_kroki(status: int = 200, corpo_erro: str = "Parse error on line 2") -> tuple[_ServidorLocal, list[str]]:
    chamadas: list[str] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            nbytes = int(self.headers.get("Content-Length") or "0")
            _ = self.rfile.read(nbytes)
            chamadas.append(self.path)
            if status == 200:
                corpo = b"<svg></svg>"
                self.send_response(200)
                self.send_header("Content-Type", "image/svg+xml")
            else:
                corpo = corpo_erro.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def log_message(self, _fmt: str, *_args: Any) -> None:
            return None

    return _ServidorLocal(_Handler), chamadas


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    return proc.stdout.strip()


def _criar_repo_efemero(
    tmp_path: Path,
    *,
    arquivos_main: Mapping[str, str],
    arquivos_ramo: Mapping[str, str],
    mensagem_ramo: str,
) -> tuple[Path, Path, str, str]:
    bancada = tmp_path / "bancada"
    repo = bancada / "wt" / "platafirma-harness" / "4507"
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "teste@casa.local")
    _git(repo, "config", "user.name", "Teste Casa")
    for rel, conteudo in arquivos_main.items():
        arq = repo / rel
        arq.parent.mkdir(parents=True, exist_ok=True)
        arq.write_text(conteudo, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "base: commit inicial na main")
    sha_main = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "-b", "fabrica/4507-prova")
    for rel, conteudo in arquivos_ramo.items():
        arq = repo / rel
        arq.parent.mkdir(parents=True, exist_ok=True)
        arq.write_text(conteudo, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", mensagem_ramo)
    sha_ramo = _git(repo, "rev-parse", "HEAD")
    return bancada, repo, sha_main, sha_ramo


def _compilar_pipeline_teste(tmp_path: Path) -> Path:
    arvore = tmp_path / "harness"
    (arvore / "registro" / "esquemas").mkdir(parents=True)
    (arvore / "registro" / "pipelines" / "fontes").mkdir(parents=True)
    shutil.copy2(ESQUEMA_PIPELINE, arvore / "registro" / "esquemas" / "pipeline.schema.json")
    shutil.copy2(PORTA_YAML_REAL, arvore / "registro" / "porta.yaml")
    shutil.copy2(PIPELINE_SRC, arvore / "registro" / "pipelines" / "fontes" / "guarda-admissao.yaml")

    def _leitor_fichario() -> tuple[str, dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        return (
            "fornada-teste-4507",
            {"guarda-admissao": {"chave": "pipeline:guarda-admissao", "entra_por": "ops"}},
            {
                "guarda-admissao": {
                    "chave": "configuracao:guarda-admissao",
                    "caminho": "registro/pipelines/fontes/guarda-admissao.yaml",
                }
            },
        )

    artefatos = pipelines_gerar.compilar_pipelines(
        arvore=arvore,
        sha="0123456",
        consultar_fichario=_leitor_fichario,
    )
    assert len(artefatos) == 1
    assert artefatos[0].slug == "guarda-admissao"
    return arvore


_MOTOR_LOTE_PROVA = '''\
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

import yaml

HARNESS_REAL = Path(os.environ["PF_HARNESS_REAL"])
for _p in (HARNESS_REAL / "lib", HARNESS_REAL / "bin"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from _lint.lista import parse_lista
from _lint.servico import ErroServicoLint
from verificador import AlvoVerificado, AmbienteVerificacao, ReguaFicha, executar as executar_verificador
from verificador.portoes import carregar_vista_verificar
from verificador.tipos import SERVICO_LINT


class _FicharioVerif:
    def __init__(self) -> None:
        self._reguas = {
            "gabarito:admissao": ReguaFicha("gabarito:admissao", "gabarito", ("card", "repositorio"), "construcao", SERVICO_LINT, "1"),
            "gabarito:antipadroes-de-codigo": ReguaFicha("gabarito:antipadroes-de-codigo", "gabarito", ("componente",), "construcao", SERVICO_LINT, "1"),
            "gabarito:conferir-diagramas": ReguaFicha("gabarito:conferir-diagramas", "gabarito", ("figura",), "construcao", SERVICO_LINT, "1"),
        }

    def ler_regua(self, chave: str) -> ReguaFicha | None:
        return self._reguas.get(chave)

    def regua_padrao(self, _classe: str) -> str | None:
        return None

    def ler_alvo(self, _chave: str) -> AlvoVerificado | None:
        return None

    def linhagem_compativel(self, classe_alvo: str, sobre: list[str] | tuple[str, ...]) -> bool:
        norm = classe_alvo.removeprefix("shape:")
        return any(s.removeprefix("shape:") == norm for s in sobre)


class _FicharioEsteira:
    def ficha(self, chave: str) -> dict[str, Any] | None:
        if chave == "componente:verificador":
            return {"chave": chave, "classe": "componente", "ligacoes": {"saida": {"versiona-se-em": ["repositorio:platafirma-harness"]}}}
        return None

    def fichas_de_teste(self, _repositorio: str | None = None) -> tuple[dict[str, Any], ...]:
        return ()

    def vereditos(self, _familia: str, _sha: str) -> tuple[dict[str, Any], ...]:
        return ()

    def decisoes_do_dono(self, _familia: str, _sha: str) -> tuple[dict[str, Any], ...]:
        return ()


class _GravadorMem:
    def gravar(self, _chave: str, _registro: Any, **_kwargs: Any) -> None:
        return None


def _interpolar(tokens: list[str], mapa: dict[str, str]) -> list[str]:
    out: list[str] = []
    for tok in tokens:
        val = tok
        for k, v in mapa.items():
            val = val.replace("{" + k + "}", v)
        out.append(val)
    return out


def _recusar(saida: int, erro: dict[str, Any]) -> int:
    env = {"ok": False, "exit_code": saida, "erro": erro, "erros": [erro]}
    sys.stderr.write(json.dumps(env, ensure_ascii=False) + "\\n")
    sys.stderr.flush()
    return saida


def _rodar_guarda(guarda: dict[str, Any], mapa: dict[str, str], hoje: date) -> tuple[int, dict[str, Any], str]:
    argv = _interpolar(list(guarda["args"]), mapa)
    for regua in guarda["reguas"]:
        argv.extend(["--regua", regua])
    argv.append("--json")

    listas_raw = json.loads(Path(os.environ["PF_LISTAS_JSON"]).read_text(encoding="utf-8"))
    listas = {k: parse_lista(v) for k, v in listas_raw.items()}

    def _lint_mudo(*_args: Any, **_kwargs: Any) -> Any:
        raise ErroServicoLint(3, "dependencia-sem-resposta", "servico:harness:lint indisponivel")

    amb = AmbienteVerificacao(
        vista=carregar_vista_verificar(HARNESS_REAL / "registro" / "vista-alcance.yaml"),
        fichario=_FicharioVerif(),
        fichario_lint=_FicharioEsteira(),
        gravador_contexto=_GravadorMem(),
        relogio=lambda: hoje,
        listas_reguas=listas,
        executor_lint=_lint_mudo if os.environ.get("PF_LINT_MUDO") == "1" else None,
        leitor_arvore=__import__("verificador")._leitor_arvore_padrao,
    )
    out = io.StringIO()
    err = io.StringIO()
    rc = executar_verificador(guarda["verbo"], argv, ambiente=amb, stdout=out, stderr=err)
    dados = json.loads(out.getvalue()) if rc == 0 and out.getvalue().strip() else {}
    return rc, dados, err.getvalue().strip()


def _resolver_resultado(veredito: dict[str, Any], hoje: date) -> str:
    res = str(veredito.get("resultado") or "")
    if res == "nao-sei":
        marca = veredito.get("marca_catraca")
        if isinstance(marca, dict) and marca.get("itens") and marca.get("data_fim"):
            if hoje < date.fromisoformat(str(marca["data_fim"])):
                return "nao-sei-na-catraca"
    return res


def main() -> int:
    pedido = json.loads(sys.stdin.read() or "{}")
    harness_dir = Path(os.environ["PF_HARNESS_DIR"])
    slug = str(pedido.get("alvo_chave") or "")
    artefato = yaml.safe_load((harness_dir / "registro" / "pipelines" / f"{slug}.yaml").read_text(encoding="utf-8"))
    mapa = {k: str(v) for k, v in (pedido.get("parametros") or {}).items()}
    hoje = date.fromisoformat(os.environ.get("PF_HOJE_ISO", "2026-11-30"))
    passos_res: list[dict[str, Any]] = []
    vereditos_guardas: list[dict[str, Any]] = []

    for idx, inst in enumerate(artefato["instrucoes"]):
        args = _interpolar(list(inst["args"]), mapa)
        bin_verbo = harness_dir / "bin" / inst["verbo"]
        proc = subprocess.run([str(bin_verbo), inst["ato"], *args], capture_output=True, text=True, check=False)
        passos_res.append({"id": inst["id"], "indice": idx, "exit": proc.returncode, "linha": proc.stdout.strip()})
        if inst["em_saida"][str(proc.returncode)] == "para":
            return _recusar(proc.returncode, {"codigo": "passo-quebrou", "onde": inst["id"], "recebido": proc.stderr.strip(), "regra": "em_saida", "cura": "verifique o passo", "proximo": ""})
        if inst.get("saidas"):
            obj = json.loads(proc.stdout)
            for s in inst["saidas"]:
                mapa[f"{inst['id']}.{s}"] = str(obj[s])
        for guarda in inst.get("guardas") or ():
            rc_g, dados_g, err_g = _rodar_guarda(guarda, mapa, hoje)
            if rc_g != 0:
                cod = "guarda-indisponivel" if rc_g == 3 else "guarda-indeterminavel"
                return _recusar(rc_g, {"codigo": cod, "onde": f"pipeline:{slug}/instrucao:{inst['id']}/guarda:{guarda['id']}", "recebido": err_g, "regra": f"verificar:{guarda['servico']}", "cura": "restabeleca o servico da guarda", "proximo": "", "parada": {"fase": "guarda", "passo": {"id": inst["id"]}, "guarda": {"id": guarda["id"]}, "conforme": []}})
            veredito = dados_g["veredito"]
            res_norm = _resolver_resultado(veredito, hoje)
            vereditos_guardas.append({"id": guarda["id"], "resultado_bruto": veredito["resultado"], "resultado": res_norm, "marca_catraca": veredito.get("marca_catraca")})
            if guarda["em_veredito"][res_norm] == "para":
                cod = "guarda-recusou" if res_norm == "nao" else "guarda-inconclusiva"
                saida_g = 2 if res_norm == "nao" else 3
                return _recusar(saida_g, {"codigo": cod, "onde": f"pipeline:{slug}/instrucao:{inst['id']}/guarda:{guarda['id']}", "recebido": res_norm, "regra": f"em_veredito.{res_norm}==para", "cura": "corrija os apontamentos bloqueantes", "proximo": "", "parada": {"fase": "guarda", "passo": {"id": inst["id"]}, "guarda": {"id": guarda["id"], "resultado": res_norm}, "apontamentos": [a for a in dados_g.get("apontamentos", []) if a.get("severidade") != "aviso"]}})

    saida = {"execucao_id": "exec-prova-4507", "pipeline": slug, "estado": "concluida", "exit_code": 0, "passos": passos_res, "guardas": vereditos_guardas, "conteudo": ""}
    sys.stdout.write(json.dumps(saida, ensure_ascii=False) + "\\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _preparar_ambiente_despacho(
    tmp_path: Path,
    *,
    repo: Path,
    bancada: Path,
    rastreador_url: str,
    kroki_url: str,
    hoje_iso: str = "2026-11-30",
    lint_mudo: bool = False,
) -> tuple[Path, Path, dict[str, str]]:
    arvore = _compilar_pipeline_teste(tmp_path)
    (arvore / "bin").mkdir(parents=True, exist_ok=True)
    marcador_sinc = tmp_path / "sincronizar.chamado"

    dev_bin = arvore / "bin" / "dev"
    dev_bin.write_text(
        f"#!{sys.executable}\n"
        "import json, subprocess, sys\n"
        "from pathlib import Path\n"
        "ato = sys.argv[1] if len(sys.argv) > 1 else ''\n"
        f"repo = Path({str(repo)!r})\n"
        f"marc = Path({str(marcador_sinc)!r})\n"
        "if ato == 'ler':\n"
        "    sha = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()\n"
        "    print(json.dumps({'sha': sha}))\n"
        "    raise SystemExit(0)\n"
        "if ato == 'sincronizar':\n"
        "    marc.write_text('ok', encoding='utf-8')\n"
        "    sha = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()\n"
        "    print(json.dumps({'sha': sha, 'sincronizado': True}))\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(2)\n",
        encoding="utf-8",
    )
    dev_bin.chmod(dev_bin.stat().st_mode | stat.S_IXUSR)

    core_dir = tmp_path / "core"
    entrada = core_dir / "porta" / "despachar" / "entrada.py"
    entrada.parent.mkdir(parents=True)
    entrada.write_text(_MOTOR_LOTE_PROVA, encoding="utf-8")

    listas_json = tmp_path / "listas.json"
    listas_json.write_text(
        json.dumps(
            {
                "admissao": _GABARITO_ADMISSAO,
                "antipadroes-de-codigo": _GABARITO_CODIGO,
                "conferir-diagramas": _GABARITO_DIAGRAMAS,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    env = {
        **os.environ,
        "PF_HARNESS_DIR": str(arvore),
        "PF_HARNESS_REAL": str(HARNESS_ROOT),
        "PF_CORE_DIR": str(core_dir),
        "PF_PORTA_PYTHON": sys.executable,
        "PF_OPS_PYTHON": sys.executable,
        "PLATAFIRMA_BANCADA": str(bancada),
        "PF_RELEASE_RAIZ": str(tmp_path / "release-vazia"),
        "PF_RASTREADOR_BASE": rastreador_url,
        "KROKI_URL": kroki_url,
        "PF_LISTAS_JSON": str(listas_json),
        "PF_HOJE_ISO": hoje_iso,
        "PF_LINT_MUDO": "1" if lint_mudo else "0",
    }
    return arvore, marcador_sinc, env


def _despachar(env: Mapping[str, str], card: str = "4507") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            str(BIN_OPS),
            "despachar",
            "pipeline",
            "guarda-admissao",
            "--param",
            "repositorio=platafirma-harness",
            "--param",
            f"card={card}",
            "--json",
        ],
        capture_output=True,
        text=True,
        env=dict(env),
        timeout=30,
        check=False,
    )


def _extrair_json_linha(texto: str) -> dict[str, Any]:
    linhas = [ln.strip() for ln in texto.splitlines() if ln.strip()]
    assert linhas, "saída vazia"
    return json.loads(linhas[-1])


def test_compilacao_pipeline_guarda_admissao_contra_porta_yaml(tmp_path: Path) -> None:
    """Pipeline de teste compila no esquema v2 com uma chamada única e três réguas explícitas."""
    arvore = _compilar_pipeline_teste(tmp_path)
    artefato = yaml.safe_load(
        (arvore / "registro" / "pipelines" / "guarda-admissao.yaml").read_text(encoding="utf-8")
    )
    assert artefato["versao_esquema"] == 2
    assert artefato["pipeline"] == "guarda-admissao"
    assert [inst["id"] for inst in artefato["instrucoes"]] == ["ler-ramo", "sincronizar"]
    guardas = artefato["instrucoes"][0]["guardas"]
    assert len(guardas) == 1
    guarda = guardas[0]
    assert guarda["id"] == "guarda-admissao"
    assert guarda["servico"] == SERVICO_LINT
    assert guarda["reguas"] == [
        "gabarito:admissao",
        "gabarito:antipadroes-de-codigo",
        "gabarito:conferir-diagramas",
    ]
    assert "{ler-ramo.sha}" in guarda["args"]
    assert guarda["paciencia"] < artefato["instrucoes"][0]["tempo_maximo"]


def test_commit_com_card_conforme_segue_para_sincronizar(tmp_path: Path) -> None:
    """Commit com #4507 e itens conformes dá sim, segue para sincronizar e não chama Kroki."""
    bancada, repo, _, _ = _criar_repo_efemero(
        tmp_path,
        arquivos_main={"lib/ok.py": "VALOR = 1\n"},
        arquivos_ramo={
            "lib/ok.py": "VALOR = 2\n",
            "testes/test_ok.py": "# sobre: componente:verificador\ndef test_ok():\n    assert True\n",
        },
        mensagem_ramo="verificador: ajusta valor conforme (#4507)",
    )
    kroki, chamadas_kroki = _criar_servidor_kroki(status=200)
    with _criar_servidor_rastreador("em-execucao") as rastr, kroki:
        _, marc, env = _preparar_ambiente_despacho(
            tmp_path, repo=repo, bancada=bancada, rastreador_url=rastr.url, kroki_url=kroki.url
        )
        proc = _despachar(env)
    assert proc.returncode == SAIDA_OK, proc.stderr
    dados = _extrair_json_linha(proc.stdout)
    assert dados["estado"] == "concluida"
    assert dados["guardas"][0]["resultado"] == "sim"
    assert marc.is_file()
    assert chamadas_kroki == []


def test_commit_sem_card_para_com_guarda_recusou_antes_de_sincronizar(tmp_path: Path) -> None:
    """Commit sem #4507 para em saída 2 (guarda-recusou) e não roda sincronizar."""
    bancada, repo, _, _ = _criar_repo_efemero(
        tmp_path,
        arquivos_main={"lib/ok.py": "VALOR = 1\n"},
        arquivos_ramo={"lib/ok.py": "VALOR = 2\n"},
        mensagem_ramo="verificador: ajuste sem citar card",
    )
    kroki, _ = _criar_servidor_kroki(status=200)
    with _criar_servidor_rastreador("em-execucao") as rastr, kroki:
        _, marc, env = _preparar_ambiente_despacho(
            tmp_path, repo=repo, bancada=bancada, rastreador_url=rastr.url, kroki_url=kroki.url
        )
        proc = _despachar(env)
    assert proc.returncode == SAIDA_USO
    err = _extrair_json_linha(proc.stderr)
    assert err["erro"]["codigo"] == "guarda-recusou"
    assert err["erro"]["parada"]["guarda"]["id"] == "guarda-admissao"
    assert any("#4507" in a["exigencia"] for a in err["erro"]["parada"]["apontamentos"])
    assert not marc.exists()


def test_arquivo_legado_na_catraca_segue_antes_e_barra_apos_data_fim(tmp_path: Path) -> None:
    """Teste legado não tocado em AD3 dá nao-sei com marca_catraca antes de 2026-12-31 e barra após."""
    bancada, repo, _, _ = _criar_repo_efemero(
        tmp_path,
        arquivos_main={
            "lib/ok.py": "VALOR = 1\n",
            "testes/test_legado.py": "def test_antigo():\n    assert True\n",
        },
        arquivos_ramo={"lib/ok.py": "VALOR = 2\n"},
        mensagem_ramo="verificador: toca apenas codigo sem mexer no legado (#4507)",
    )
    kroki, _ = _criar_servidor_kroki(status=200)
    with _criar_servidor_rastreador("em-execucao") as rastr, kroki:
        _, marc_antes, env_antes = _preparar_ambiente_despacho(
            tmp_path / "antes",
            repo=repo,
            bancada=bancada,
            rastreador_url=rastr.url,
            kroki_url=kroki.url,
            hoje_iso="2026-11-30",
        )
        proc_antes = _despachar(env_antes)
        assert proc_antes.returncode == SAIDA_OK, proc_antes.stderr
        dados_antes = _extrair_json_linha(proc_antes.stdout)
        guarda_antes = dados_antes["guardas"][0]
        assert guarda_antes["resultado_bruto"] == "nao-sei"
        assert guarda_antes["resultado"] == "nao-sei-na-catraca"
        assert guarda_antes["marca_catraca"] == {"itens": ["AD3"], "data_fim": "2026-12-31"}
        assert marc_antes.is_file()

        _, marc_depois, env_depois = _preparar_ambiente_despacho(
            tmp_path / "depois",
            repo=repo,
            bancada=bancada,
            rastreador_url=rastr.url,
            kroki_url=kroki.url,
            hoje_iso="2027-01-01",
        )
        proc_depois = _despachar(env_depois)
        assert proc_depois.returncode == SAIDA_DEPENDENCIA
        err_depois = _extrair_json_linha(proc_depois.stderr)
        assert err_depois["erro"]["codigo"] == "guarda-inconclusiva"
        assert not marc_depois.exists()


def test_lint_mudo_para_com_saida_3_guarda_indisponivel(tmp_path: Path) -> None:
    """Quando o lint não responde, a esteira para em saída 3 (guarda-indisponivel) sem nada conforme."""
    bancada, repo, _, _ = _criar_repo_efemero(
        tmp_path,
        arquivos_main={"lib/ok.py": "VALOR = 1\n"},
        arquivos_ramo={"lib/ok.py": "VALOR = 2\n"},
        mensagem_ramo="verificador: ajuste valido (#4507)",
    )
    kroki, _ = _criar_servidor_kroki(status=200)
    with _criar_servidor_rastreador("em-execucao") as rastr, kroki:
        _, marc, env = _preparar_ambiente_despacho(
            tmp_path,
            repo=repo,
            bancada=bancada,
            rastreador_url=rastr.url,
            kroki_url=kroki.url,
            lint_mudo=True,
        )
        proc = _despachar(env)
    assert proc.returncode == SAIDA_DEPENDENCIA
    err = _extrair_json_linha(proc.stderr)
    assert err["erro"]["codigo"] == "guarda-indisponivel"
    assert err["erro"]["parada"]["conforme"] == []
    assert not marc.exists()


def test_diff_com_figura_aciona_conferir_diagramas_na_mesma_chamada(tmp_path: Path) -> None:
    """Diff com diagrama .mmd aciona Kroki (200 segue, 400 barra em 2, fora do ar falha fechada em 3)."""
    bancada, repo, _, _ = _criar_repo_efemero(
        tmp_path,
        arquivos_main={"lib/ok.py": "VALOR = 1\n"},
        arquivos_ramo={"docs/fluxo.mmd": "flowchart LR\n  A --> B\n"},
        mensagem_ramo="docs: adiciona diagrama do fluxo (#4507)",
    )
    kroki_ok, chamadas_ok = _criar_servidor_kroki(status=200)
    kroki_err, chamadas_err = _criar_servidor_kroki(status=400, corpo_erro="Parse error on line 2")
    with _criar_servidor_rastreador("em-execucao") as rastr, kroki_ok, kroki_err:
        _, marc_ok, env_ok = _preparar_ambiente_despacho(
            tmp_path / "ok", repo=repo, bancada=bancada, rastreador_url=rastr.url, kroki_url=kroki_ok.url
        )
        proc_ok = _despachar(env_ok)
        assert proc_ok.returncode == SAIDA_OK, proc_ok.stderr
        assert chamadas_ok == ["/mermaid/svg"]
        assert marc_ok.is_file()

        _, marc_err, env_err = _preparar_ambiente_despacho(
            tmp_path / "err", repo=repo, bancada=bancada, rastreador_url=rastr.url, kroki_url=kroki_err.url
        )
        proc_err = _despachar(env_err)
        assert proc_err.returncode == SAIDA_USO
        assert chamadas_err == ["/mermaid/svg"]
        assert _extrair_json_linha(proc_err.stderr)["erro"]["codigo"] == "guarda-recusou"
        assert not marc_err.exists()

        _, marc_fora, env_fora = _preparar_ambiente_despacho(
            tmp_path / "fora", repo=repo, bancada=bancada, rastreador_url=rastr.url, kroki_url="http://127.0.0.1:1"
        )
        proc_fora = _despachar(env_fora)
        assert proc_fora.returncode == SAIDA_DEPENDENCIA
        assert _extrair_json_linha(proc_fora.stderr)["erro"]["codigo"] == "guarda-indisponivel"
        assert not marc_fora.exists()


def test_diff_com_raster_proibido_barra_com_guarda_recusou(tmp_path: Path) -> None:
    """Diff com arquivo .png em wiki/docs barra na regra Raster de gabarito:conferir-diagramas."""
    bancada, repo, _, _ = _criar_repo_efemero(
        tmp_path,
        arquivos_main={"lib/ok.py": "VALOR = 1\n"},
        arquivos_ramo={"docs/figura.png": "PNG-FICTICIO"},
        mensagem_ramo="docs: adiciona figura raster (#4507)",
    )
    kroki, chamadas = _criar_servidor_kroki(status=200)
    with _criar_servidor_rastreador("em-execucao") as rastr, kroki:
        _, marc, env = _preparar_ambiente_despacho(
            tmp_path, repo=repo, bancada=bancada, rastreador_url=rastr.url, kroki_url=kroki.url
        )
        proc = _despachar(env)
    assert proc.returncode == SAIDA_USO
    err = _extrair_json_linha(proc.stderr)
    assert err["erro"]["codigo"] == "guarda-recusou"
    assert any("Raster" in a["exigencia"] for a in err["erro"]["parada"]["apontamentos"])
    assert chamadas == []
    assert not marc.exists()


def test_borda_e_extracao_limpa_nao_vazam_arquivo_sujo_da_bancada(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """converter_chamada aceita --card/--sha-main e extração limpa ignora arquivo não commitado."""
    bancada, repo, sha_main, sha_ramo = _criar_repo_efemero(
        tmp_path,
        arquivos_main={"lib/ok.py": "VALOR = 1\n"},
        arquivos_ramo={"lib/ok.py": "VALOR = 2\n"},
        mensagem_ramo="verificador: ajuste limpo (#4507)",
    )
    # Arquivo sujo na bancada (não commitado em sha_ramo): não pode entrar na árvore julgada
    (repo / "testes").mkdir(parents=True, exist_ok=True)
    (repo / "testes" / "test_sujo_nao_commitado.py").write_text("def test_sujo():\n    assert True\n", encoding="utf-8")

    pedido = converter_chamada(
        "ops",
        [
            "repositorio:platafirma-harness",
            sha_ramo,
            "--card",
            "4507",
            "--sha-main",
            sha_main,
            "--regua",
            "gabarito:admissao",
            "--json",
        ],
    )
    assert pedido.sha == sha_ramo
    assert pedido.card == "4507"
    assert pedido.sha_main == sha_main

    monkeypatch.setenv("PLATAFIRMA_BANCADA", str(bancada))
    monkeypatch.setenv("PF_RELEASE_RAIZ", str(tmp_path / "release-vazia"))
    with _criar_servidor_rastreador("em-execucao") as rastr:
        monkeypatch.setenv("PF_RASTREADOR_BASE", rastr.url)
        amb = AmbienteVerificacao(
            vista=carregar_vista_verificar(VISTA_ALCANCE_REAL),
            fichario=_DubleFicharioVerificador(),
            fichario_lint=_DubleFicharioEsteira(),
            gravador_contexto=_GravadorMemoria(),
            relogio=lambda: date(2026, 11, 30),
            listas_reguas={"admissao": parse_lista(_GABARITO_ADMISSAO)},
            leitor_arvore=__import__("verificador")._leitor_arvore_padrao,
        )
        import io

        out, err = io.StringIO(), io.StringIO()
        rc = executar_verificador(
            "ops",
            ["repositorio:platafirma-harness", sha_ramo, "--card", "4507", "--regua", "gabarito:admissao", "--json"],
            ambiente=amb,
            stdout=out,
            stderr=err,
        )
    assert rc == SAIDA_OK, err.getvalue()
    veredito = json.loads(out.getvalue())["veredito"]
    assert veredito["resultado"] == "sim"


def _criar_servidor_balde(linhas: Mapping[str, Mapping[str, Any]]) -> _ServidorLocal:
    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            partes = self.path.strip("/").split("/")
            if len(partes) >= 2 and partes[-2] == "balde" and partes[-1] in linhas:
                corpo = json.dumps(dict(linhas[partes[-1]])).encode("utf-8")
                self.send_response(200)
            else:
                corpo = json.dumps({"erro": "nao-encontrado"}).encode("utf-8")
                self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def log_message(self, _fmt: str, *_args: Any) -> None:
            return None

    return _ServidorLocal(_Handler)


def test_dt_1654_borda_aceita_chave_entrega_pequena_e_recusa_invalida() -> None:
    """DT 1654: --card aceita chaves dt-<n> (simples, encadeada ou com slug) e recusa forma inválida."""
    from cliente_io.recusa import Recusa

    for entrada, esperado in (
        ("dt-1654", "dt-1654"),
        ("dt-1640-1642", "dt-1640-1642"),
        ("DT-1527-stack-compose", "dt-1527-stack-compose"),
    ):
        ped = converter_chamada(
            "ops",
            ["repositorio:platafirma-harness", "abcdef1", "--card", entrada, "--regua", "gabarito:admissao"],
        )
        assert ped.card == esperado

    for invalida in ("dt-", "dt-sem-numero", "dt-1654-", "../dt-1654"):
        with pytest.raises(Recusa) as exc:
            converter_chamada(
                "ops",
                ["repositorio:platafirma-harness", "abcdef1", "--card", invalida, "--regua", "gabarito:admissao"],
            )
        assert exc.value.saida == SAIDA_USO
        assert exc.value.codigo == "flag-invalida"


def test_dt_1654_guarda_admissao_julga_entrega_pequena_encadeada(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DT 1654: gabarito:admissao consulta /api/balde/<n> para dt-<n1>-<n2>, aprova aberto e barra fechado ou sem citação."""
    import io

    class _GitMemoria:
        def __init__(self, msg: str) -> None:
            self._msg = msg

        def base_comum(self, a: str, _b: str) -> str:
            return a

        def arquivos_alterados(self, _a: str, _b: str) -> list[str]:
            return ["lib/ok.py"]

        def mensagens(self, _a: str, _b: str) -> list[tuple[str, str]]:
            return [("1111111", self._msg)]

        def conteudo(self, _ref: str, _caminho: str) -> str | None:
            return "VALOR = 1\n"

    arvore = tmp_path / "arvore"
    (arvore / "lib").mkdir(parents=True)
    (arvore / "lib" / "ok.py").write_text("VALOR = 2\n", encoding="utf-8")
    balde: dict[str, dict[str, Any]] = {
        "1640": {"numero": 1640, "texto": "dt 1640", "saida_jeito": None},
        "1642": {"numero": 1642, "texto": "dt 1642", "saida_jeito": None},
    }
    monkeypatch.setenv("PF_RELEASE_RAIZ", str(tmp_path / "release-vazia"))

    def _rodar(msg: str) -> dict[str, Any]:
        amb = AmbienteVerificacao(
            vista=carregar_vista_verificar(VISTA_ALCANCE_REAL),
            fichario=_DubleFicharioVerificador(),
            fichario_lint=_DubleFicharioEsteira(),
            git=_GitMemoria(msg),
            gravador_contexto=_GravadorMemoria(),
            relogio=lambda: date(2026, 11, 30),
            listas_reguas={"admissao": parse_lista(_GABARITO_ADMISSAO)},
            leitor_arvore=lambda ch, _sub: AlvoVerificado(
                chave=ch, classe="repositorio", slug="platafirma-harness",
                versao="1111111", raiz=arvore, familia="platafirma-harness",
                sha="1111111", sha_main="0000000",
            ),
        )
        out, err = io.StringIO(), io.StringIO()
        rc = executar_verificador(
            "ops",
            ["repositorio:platafirma-harness", "1111111", "--card", "dt-1640-1642", "--regua", "gabarito:admissao", "--json"],
            ambiente=amb,
            stdout=out,
            stderr=err,
        )
        assert rc == SAIDA_OK, err.getvalue()
        return json.loads(out.getvalue())

    with _criar_servidor_balde(balde) as srv:
        monkeypatch.setenv("PF_RASTREADOR_BASE", srv.url)
        assert _rodar("rastreador: corrige dt-1640-1642")["veredito"]["resultado"] == "sim"

        res_sem_cit = _rodar("rastreador: ajuste sem referencia")
        assert res_sem_cit["veredito"]["resultado"] == "nao"
        assert any(a["item"] == "AD2" for a in res_sem_cit["apontamentos"])

        balde["1640"] = {"numero": 1640, "texto": "dt 1640", "saida_jeito": "resolvida"}
        res_fechado = _rodar("rastreador: corrige dt-1640-1642")
        assert res_fechado["veredito"]["resultado"] == "nao"
        assert any(a["item"] == "AD1" for a in res_fechado["apontamentos"])
