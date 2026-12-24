"""Esteira de testes: seleciona os casos do push, executa em ambiente isolado e aciona o coletor servido (#4297)."""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from analise import Falha as FalhaUnidade
from analise.unidade import executar as executar_unidade_isolada

from suite import consulta as _consulta
from suite.admissao import DubleOlaria, OlariaIndisponivelErro, admitir
from suite.alcance import (
    ARQUIVOS_RAIO_TOTAL as ARQUIVOS_RAIO_TOTAL,
    calcular_alcance_mapa,
)
from suite.alcance import (
    arquivo_sob_prefixo as _arquivo_sob_prefixo,
    extrair_caminhos_ficha as _caminhos_de_ficha_componente,
    extrair_ligacoes_saida as _extrair_ligacoes_saida,
)
from suite.coletor import (
    PRAZO_QUARENTENA_DIAS,
    CasoSelecionado,
    ClienteBalde,
    DubleBalde,
    LinhaBalde,
    ResultadoBrutoCaso,
    VereditoRodada,
    caminho_veredito_repositorio,
    colocar_em_quarentena,
    estado_quarentena_caso,
    gravar_veredito,
    ler_veredito,
    listar_vereditos,
)
from suite.consulta import ARQUIVOS_DUBLE_ARVORE, inferir_classe_entidade
from suite.selecao import PASTAS_TESTE, descobrir_arquivos_teste
from suite.vinculo import CasoTeste, VinculoArquivo, ler_vinculo

LIB_RAIZ = Path(__file__).resolve().parents[1]
MAX_REPETICOES_ERRATICO = 2
MAX_CASOS_REPETICAO_ERRATICO = 5
MAX_ARQUIVOS_POR_LOTE = 15
MAX_CASOS_POR_LOTE = 250
MAX_TRABALHADORES_ISOLADOS = 4
_MIN_LEN_HASH = 7
_MIN_COLUNAS_DOCKER = 2
_SAIDA_NAO_MEDIDO = 3

# ARQUIVOS_RAIO_TOTAL reexportado de suite.alcance

_SCRIPT_RUNNER_ISOLADO = """\
import json
import os
import subprocess
import sys
import time
from pathlib import Path

def _limpar_ambiente(saida_dir: Path, manter_home: bool = False):
    tmp_dir = saida_dir / "tmp"
    os.makedirs(tmp_dir, exist_ok=True)
    os.makedirs(saida_dir / "pytest_tmp", exist_ok=True)
    os.makedirs(saida_dir / "pytest_cache", exist_ok=True)
    for k in list(os.environ):
        if k.startswith(("PF_", "OLARIA_", "CASA_PG_", "POSTGRES_", "FILA_REDIS_")):
            os.environ.pop(k, None)
    if not manter_home:
        os.environ["TMPDIR"] = str(tmp_dir)
        os.environ["TEMP"] = str(tmp_dir)
        os.environ["TMP"] = str(tmp_dir)
        os.environ["HOME"] = str(tmp_dir)
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

def _montar_pythonpath(raiz: Path, casos_py: list[str]) -> str:
    caminhos = [str(raiz)]
    lib_dir = raiz / "lib"
    if lib_dir.is_dir():
        caminhos.append(str(lib_dir))
    for id_caso in casos_py:
        rel_arq = id_caso.split("::", 1)[0]
        pasta = (raiz / rel_arq).parent
        if pasta.is_dir():
            caminhos.append(str(pasta))
            if pasta.name in ("testes", "tests", "provas") and pasta.parent.is_dir():
                caminhos.append(str(pasta.parent))
    if os.environ.get("PYTHONPATH"):
        caminhos.append(os.environ["PYTHONPATH"])
    return os.pathsep.join(dict.fromkeys(caminhos))

def _ler_parcial_rel(rel_lote: Path) -> dict:
    if not rel_lote.is_file():
        return {}
    try:
        dados = json.loads(rel_lote.read_text(encoding="utf-8"))
        return dados if isinstance(dados, dict) else {}
    except Exception:
        return {}

def _rodar_casos_py_lote(
    raiz: Path,
    casos_py: list[str],
    py_path: str,
    saida_dir: Path,
    prazo_caso_s: float | None = None,
) -> dict:
    if not casos_py:
        return {}
    arq_lote = saida_dir / "casos_py.json"
    rel_lote = saida_dir / "res_py.json"
    arq_lote.write_text(json.dumps(casos_py, ensure_ascii=False), encoding="utf-8")
    rel_lote.unlink(missing_ok=True)
    worker = saida_dir / "_pytest_worker.py"
    env = dict(os.environ)
    env["PYTHONPATH"] = py_path
    env["ESTEIRA_LOTE_REL"] = str(rel_lote)
    env["ESTEIRA_BASETEMP"] = str(saida_dir / "pytest_tmp")
    if prazo_caso_s is not None and prazo_caso_s > 0:
        env["ESTEIRA_PRAZO_CASO_S"] = str(prazo_caso_s)
    prazo_sub = max(120, min(600, len(casos_py) * 4))
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            [sys.executable, str(worker), str(arq_lote)],
            cwd=str(raiz),
            env=env,
            capture_output=True,
            text=True,
            timeout=prazo_sub,
            check=False,
        )
    except subprocess.TimeoutExpired:
        dur = round(time.monotonic() - t0, 6)
        dados = _ler_parcial_rel(rel_lote)
        out = {}
        for c in casos_py:
            item = dados.get(c)
            if isinstance(item, dict) and item.get("parada"):
                parada = str(item["parada"])
                out[c] = {
                    "aprovado": parada == "concluiu",
                    "parada": parada,
                    "duracao_s": float(item.get("duracao_s") or 0.0),
                    "saida": str(item.get("saida") or "")[-2000:],
                }
            else:
                out[c] = {
                    "aprovado": False,
                    "parada": "estourou-prazo",
                    "duracao_s": dur,
                    "falha_lote": True,
                    "saida": f"lote python estourou o prazo ({prazo_sub}s)",
                }
        return out
    saida = ((proc.stdout or "") + "\\n" + (proc.stderr or "")).strip()
    dados = _ler_parcial_rel(rel_lote)
    if dados:
        out = {}
        for c in casos_py:
            item = dados.get(c)
            if isinstance(item, dict):
                parada = str(item.get("parada") or ("concluiu" if item.get("aprovado") else "falhou"))
                out[c] = {
                    "aprovado": parada == "concluiu",
                    "parada": parada,
                    "duracao_s": float(item.get("duracao_s") or 0.0),
                    "saida": str(item.get("saida") or saida)[-2000:],
                }
            else:
                out[c] = {
                    "aprovado": False,
                    "parada": "nao-coletado",
                    "duracao_s": 0.0,
                    "saida": saida[-2000:] or "caso nao coletado",
                }
        return out
    if proc.returncode in (2, 3, 4):
        return {
            c: {
                "aprovado": False,
                "parada": "nao-coletado",
                "duracao_s": 0.0,
                "saida": saida[-2000:] or f"pytest saiu {proc.returncode} antes de rodar",
            }
            for c in casos_py
        }
    return {
        c: {
            "aprovado": False,
            "parada": "falhou",
            "duracao_s": round(time.monotonic() - t0, 6),
            "falha_lote": True,
            "saida": saida[-2000:],
        }
        for c in casos_py
    }

def _rodar_caso_script(raiz: Path, runner: str, id_caso: str, prazo_caso_s: float | None = None) -> dict:
    rel_arq = id_caso.split("::", 1)[0]
    prazo = float(prazo_caso_s) if prazo_caso_s is not None and prazo_caso_s > 0 else 60.0
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            [runner, str(raiz / rel_arq)],
            cwd=str(raiz),
            capture_output=True,
            text=True,
            timeout=prazo,
            check=False,
        )
    except subprocess.TimeoutExpired:
        dur = round(time.monotonic() - t0, 6)
        return {
            "aprovado": False,
            "parada": "estourou-prazo",
            "duracao_s": dur,
            "saida": f"caso estourou o prazo ({prazo:.3f}s)",
        }
    dur = round(time.monotonic() - t0, 6)
    saida = ((proc.stdout or "") + "\\n" + (proc.stderr or "")).strip()
    parada = "concluiu" if proc.returncode == 0 else "falhou"
    return {
        "aprovado": parada == "concluiu",
        "parada": parada,
        "duracao_s": dur,
        "saida": saida[-2000:],
    }

def main() -> int:
    arq_pedido = Path(sys.argv[1])
    arq_saida = Path(sys.argv[2])
    saida_dir = arq_saida.parent
    pedido = json.loads(arq_pedido.read_text(encoding="utf-8"))
    casos = list(pedido.get("casos") or [])
    raiz = Path(pedido.get("raiz") or "/receita")
    prazo_caso_s = pedido.get("prazo_caso_s")
    if prazo_caso_s is not None:
        prazo_caso_s = float(prazo_caso_s)
    _limpar_ambiente(saida_dir, manter_home=bool(pedido.get("raiz")))

    casos_py = [c for c in casos if c.split("::", 1)[0].endswith(".py")]
    py_path = _montar_pythonpath(raiz, casos_py)

    resultados = _rodar_casos_py_lote(raiz, casos_py, py_path, saida_dir, prazo_caso_s=prazo_caso_s)
    for id_caso in casos:
        rel_arq = id_caso.split("::", 1)[0]
        if rel_arq.endswith(".py"):
            continue
        elif rel_arq.endswith(".sh"):
            resultados[id_caso] = _rodar_caso_script(raiz, "bash", id_caso, prazo_caso_s=prazo_caso_s)
        elif rel_arq.endswith((".mjs", ".js")):
            resultados[id_caso] = _rodar_caso_script(raiz, "node", id_caso, prazo_caso_s=prazo_caso_s)
        else:
            resultados[id_caso] = {
                "aprovado": False,
                "parada": "falhou",
                "duracao_s": 0.0,
                "saida": f"extensão não suportada: {rel_arq}",
            }

    arq_saida.write_text(json.dumps({"casos": resultados}, ensure_ascii=False), encoding="utf-8")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
"""

_SCRIPT_PYTEST_WORKER = """\
import json
import os
import signal
import sys
from pathlib import Path
import pytest


class _PrazoCasoEsgotado(Exception):
    pass


class _PluginLote:
    def __init__(self, pedidos: list[str], prazo_caso_s: float | None = None) -> None:
        self.pedidos = set(pedidos)
        self.prazo_caso_s = prazo_caso_s
        self._estourou_atual = False
        self._alvos_atuais: list[str] = []
        self.por_arquivo = {p.split("::", 1)[0]: p for p in pedidos if p.endswith("::<arquivo>")}
        self.estado: dict[str, dict] = {
            p: {
                "chamado": False,
                "pulado": False,
                "falhou": False,
                "estourou": False,
                "duracao_s": 0.0,
                "mensagens": [],
            }
            for p in pedidos
        }

    def pytest_configure(self, config):
        config.addinivalue_line(
            "markers",
            "exige(chave): caso que exige uma entidade de ambiente.",
        )
        config.addinivalue_line(
            "markers",
            "incidente(numero): caso que reproduz um incidente fechado.",
        )

    def _alvos_do_nodeid(self, nodeid: str) -> list[str]:
        alvos = []
        base = nodeid.split("[", 1)[0]
        if nodeid in self.pedidos:
            alvos.append(nodeid)
        elif base in self.pedidos:
            alvos.append(base)
        else:
            suf = "/" + base
            for p in self.pedidos:
                if p.endswith(suf):
                    alvos.append(p)
        arq = nodeid.split("::", 1)[0]
        if arq in self.por_arquivo:
            alvos.append(self.por_arquivo[arq])
        else:
            suf_arq = "/" + arq
            for a, p in self.por_arquivo.items():
                if a.endswith(suf_arq):
                    alvos.append(p)
        return alvos

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_call(self, item):
        prazo = self.prazo_caso_s
        usar_alarme = prazo is not None and prazo > 0 and hasattr(signal, "SIGALRM")
        self._estourou_atual = False
        self._alvos_atuais = self._alvos_do_nodeid(item.nodeid)
        old_handler = None
        if usar_alarme:
            def _alarme(signum, frame):
                self._estourou_atual = True
                for chave in self._alvos_atuais:
                    self.estado[chave]["estourou"] = True
                raise _PrazoCasoEsgotado(f"caso estourou o prazo de {prazo:.3f}s")

            old_handler = signal.signal(signal.SIGALRM, _alarme)
            signal.setitimer(signal.ITIMER_REAL, prazo)
        try:
            yield
        finally:
            if usar_alarme:
                signal.setitimer(signal.ITIMER_REAL, 0.0)
                signal.signal(signal.SIGALRM, old_handler)
            self._alvos_atuais = []

    def pytest_runtest_logreport(self, report):
        for chave in self._alvos_do_nodeid(report.nodeid):
            st = self.estado[chave]
            st["duracao_s"] += float(getattr(report, "duration", 0.0) or 0.0)
            if report.skipped and not getattr(report, "wasxfail", None):
                st["pulado"] = True
                st["mensagens"].append("pulado: " + str(report.longrepr))
                continue
            if report.when == "call":
                st["chamado"] = True
                if self._estourou_atual or "_PrazoCasoEsgotado" in str(report.longrepr):
                    st["estourou"] = True
                    st["falhou"] = True
                    st["mensagens"].append(str(report.longrepr))
                elif report.failed:
                    st["falhou"] = True
                    st["mensagens"].append(str(report.longrepr))
            elif report.when in ("setup", "teardown") and report.failed:
                st["chamado"] = True
                st["falhou"] = True
                st["mensagens"].append(str(report.longrepr))

def main() -> int:
    arq_lote = Path(sys.argv[1])
    pedidos = json.loads(arq_lote.read_text(encoding="utf-8"))
    alvos_pytest = []
    for p in pedidos:
        if "::" in p and p.split("::", 1)[1] == "<arquivo>":
            a = p.split("::", 1)[0]
        else:
            a = p
        if a not in alvos_pytest:
            alvos_pytest.append(a)
    prazo_bruto = os.environ.get("ESTEIRA_PRAZO_CASO_S", "").strip()
    prazo_caso_s = None
    if prazo_bruto:
        try:
            cand = float(prazo_bruto)
            if cand > 0:
                prazo_caso_s = cand
        except ValueError:
            prazo_caso_s = None
    plugin = _PluginLote(pedidos, prazo_caso_s=prazo_caso_s)
    basetemp = os.environ.get("ESTEIRA_BASETEMP", "/saida/pytest_tmp")
    args_pytest = [
        "-p",
        "no:cacheprovider",
        f"--rootdir={Path.cwd().resolve()}",
        f"--basetemp={basetemp}",
        "-q",
    ]
    arquivos_unicos = {a.split("::", 1)[0] for a in alvos_pytest}
    def _ini_mais_proximo(rel: str) -> str:
        cwd = Path.cwd().resolve()
        pasta = (cwd / rel).resolve().parent
        while True:
            if any((pasta / m).is_file() for m in ("pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg")):
                return str(pasta)
            if pasta == cwd or cwd not in pasta.parents:
                return ""
            pasta = pasta.parent
    if len({_ini_mais_proximo(a) for a in arquivos_unicos}) > 1:
        args_pytest.insert(0, f"--rootdir={Path.cwd().resolve()}")
    if prazo_caso_s is None and len(arquivos_unicos) >= 2:
        try:
            import xdist  # noqa: F401
        except ImportError:
            xdist = None
        if xdist is not None:
            env_trab = os.environ.get("PF_TESTE_PARALELO", "").strip()
            trab = int(env_trab) if env_trab.isdigit() else max(1, (os.cpu_count() or 2) // 2)
            if not env_trab.isdigit():
                trab = min(trab, 4)
            trab = min(trab, len(arquivos_unicos))
            if trab > 1:
                args_pytest.extend(["-n", str(trab), "--dist", "loadfile"])
    args_pytest.extend(alvos_pytest)
    rc = int(pytest.main(args_pytest, plugins=[plugin]))
    nenhum_rodou = not any(
        st["chamado"] or st["pulado"] or st["estourou"] for st in plugin.estado.values()
    )
    saida = {}
    for p, st in plugin.estado.items():
        if rc in (2, 3, 4) and nenhum_rodou:
            parada = "nao-coletado"
        elif st["estourou"]:
            parada = "estourou-prazo"
        elif st["falhou"]:
            parada = "falhou"
        elif st["pulado"]:
            parada = "pulou"
        elif st["chamado"]:
            parada = "concluiu"
        else:
            parada = "nao-coletado"
        ok = parada == "concluiu"
        saida[p] = {
            "aprovado": ok,
            "parada": parada,
            "duracao_s": round(float(st["duracao_s"]), 6),
            "saida": "\\n".join(st["mensagens"]),
        }
    rel = os.environ.get("ESTEIRA_LOTE_REL")
    if rel:
        Path(rel).write_text(json.dumps(saida, ensure_ascii=False), encoding="utf-8")
    return 0 if all(v["aprovado"] for v in saida.values()) else 1

if __name__ == "__main__":
    raise SystemExit(main())
"""


@dataclass(frozen=True)
class PlanoSelecaoRodada:
    repositorio: str
    arvore: Path
    arvore_mudanca: str
    arvore_main: str
    arquivos_mudados: tuple[str, ...]
    alcanca_todos: bool
    componentes_alcancados: tuple[str, ...]
    entidades_mudadas: tuple[str, ...]
    casos: tuple[CasoSelecionado, ...]
    sem_testes_declarados: bool
    componentes_sem_verificacao: tuple[str, ...]
    servicos_alcancados: tuple[str, ...] = ()
    stacks_alcancadas: tuple[str, ...] = ()
    bibliotecas_alcancadas: tuple[str, ...] = ()
    motivos_alcanca_todos: tuple[str, ...] = ()


def carregar_coletor_servido() -> Any:
    """Carrega sempre o módulo `coletor` da release servida, nunca o da árvore testada."""
    env_coletor = os.environ.get("PF_ESTEIRA_COLETOR_SERVIDO")
    candidatos: list[Path] = []
    if env_coletor:
        candidatos.append(Path(env_coletor))
    release_raiz = Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))
    candidatos.append(release_raiz / "harness" / "lib" / "suite" / "coletor.py")

    for cand in candidatos:
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("_suite_coletor_servido", str(cand.resolve()))
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = mod
                spec.loader.exec_module(mod)
                return mod

    import suite.coletor as coletor_padrao

    return coletor_padrao


def _carregar_duble_olaria_de_caminho(cand: Path) -> DubleOlaria | None:
    try:
        texto = cand.read_text(encoding="utf-8")
    except OSError:
        raise FileNotFoundError(cand) from None
    dados = yaml.safe_load(texto) if cand.suffix.lower() in (".yaml", ".yml") else json.loads(texto)
    if not isinstance(dados, dict):
        return DubleOlaria()
    if dados.get("fora_do_ar"):
        return DubleOlaria(fora_do_ar=True)
    mapa_fichas: dict[str, str] = {}
    for item in dados.get("fichas") or []:
        if isinstance(item, dict) and item.get("chave"):
            ch = str(item["chave"])
            cls = str(item.get("classe") or inferir_classe_entidade(ch))
            mapa_fichas[ch] = cls
        elif isinstance(item, str):
            mapa_fichas[item] = inferir_classe_entidade(item)
    return DubleOlaria(fichas=mapa_fichas)


def _resolver_ensaiador_admissao(raiz: Path, ensaiador: Any = None) -> Any:
    if ensaiador is not None:
        return ensaiador
    arq_env = os.environ.get("PF_SUITE_OLARIA_ARQUIVO")
    caminhos = [Path(arq_env)] if arq_env else [raiz / n for n in ARQUIVOS_DUBLE_ARVORE]
    for cand in caminhos:
        try:
            return _carregar_duble_olaria_de_caminho(cand)
        except (FileNotFoundError, ValueError):
            continue
    return None


def _hash_arvore_diretorio(raiz: Path) -> str:
    h = hashlib.sha1()
    for dirpath, dirnames, filenames in os.walk(raiz):
        dirnames[:] = sorted(d for d in dirnames if d not in (".git", "__pycache__", ".pytest_cache"))
        pasta = Path(dirpath)
        for fn in sorted(filenames):
            if fn.endswith((".pyc", ".pyo")):
                continue
            arq = pasta / fn
            try:
                rel = arq.relative_to(raiz).as_posix()
                conteudo = arq.read_bytes()
            except OSError:
                continue
            h.update(rel.encode("utf-8") + b"\0" + conteudo + b"\0")
    return h.hexdigest()


def _git_out(raiz: Path, *args: str) -> str | None:
    proc = subprocess.run(
        ["git", "-C", str(raiz), *args],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        return None
    return (proc.stdout or "").strip()


def _todos_arquivos_arvore(raiz: Path) -> list[str]:
    if (raiz / ".git").exists():
        saida = _git_out(raiz, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
        if saida is not None:
            return sorted({p.strip().lstrip("./") for p in saida.split("\0") if p.strip()})
    achados: list[str] = []
    for dirpath, dirnames, filenames in os.walk(raiz):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d != "__pycache__")
        pasta = Path(dirpath)
        for fn in sorted(filenames):
            if fn.startswith(".") or fn.endswith((".pyc", ".pyo")):
                continue
            arq = pasta / fn
            achados.append(arq.relative_to(raiz).as_posix())
    return sorted(achados)


def _inferir_rev_base_git(raiz: Path, rev_mud: str, base: str | None) -> str | None:
    if base is not None:
        return base
    head_sha = _git_out(raiz, "rev-parse", rev_mud)
    for cand in ("origin/main", "main"):
        cand_sha = _git_out(raiz, "rev-parse", "--verify", "-q", cand)
        if cand_sha and cand_sha != head_sha:
            return cand
    n_commits = _git_out(raiz, "rev-list", "--count", rev_mud)
    if n_commits and n_commits.isdigit() and int(n_commits) > 1:
        return f"{rev_mud}~1"
    return None


def _resolver_arvore_main(raiz: Path, *, eh_git: bool, base: str | None, rev_base: str | None, arvore_mud: str) -> str:
    if eh_git:
        alvo_main = base or rev_base or "origin/main"
        achada = (
            _git_out(raiz, "rev-parse", "--verify", "-q", f"{alvo_main}^{{tree}}")
            or _git_out(raiz, "rev-parse", "--verify", "-q", "origin/main^{tree}")
            or _git_out(raiz, "rev-parse", "--verify", "-q", "main^{tree}")
        )
        if achada:
            return achada
    if base and len(base) >= _MIN_LEN_HASH:
        return base
    return arvore_mud


def _resolver_revisoes_e_diff(
    raiz: Path,
    *,
    mudanca: str | None = None,
    base: str | None = None,
    arquivos_mudados: Iterable[str] | None = None,
) -> tuple[str, str, list[str]]:
    eh_git = (raiz / ".git").exists()
    rev_mud = mudanca or "HEAD"
    arvore_mud = (_git_out(raiz, "rev-parse", f"{rev_mud}^{{tree}}") if eh_git else None) or (
        mudanca if mudanca and len(mudanca) >= _MIN_LEN_HASH else _hash_arvore_diretorio(raiz)
    )
    rev_base = _inferir_rev_base_git(raiz, rev_mud, base) if eh_git else base
    arvore_main = _resolver_arvore_main(raiz, eh_git=eh_git, base=base, rev_base=rev_base, arvore_mud=arvore_mud)

    if arquivos_mudados is not None:
        lista_mud = sorted({str(p).strip().lstrip("./") for p in arquivos_mudados if str(p).strip()})
        return arvore_mud, arvore_main, lista_mud

    arq_diff_json = raiz / ".diff.json"
    try:
        dados_diff = json.loads(arq_diff_json.read_text(encoding="utf-8"))
    except OSError:
        dados_diff = None
    if isinstance(dados_diff, dict) and isinstance(dados_diff.get("arquivos_mudados"), list):
        lista_json = sorted({str(p).strip().lstrip("./") for p in dados_diff["arquivos_mudados"] if str(p).strip()})
        return arvore_mud, arvore_main, lista_json

    if eh_git:
        if rev_base:
            diff_z = _git_out(raiz, "diff", "-z", "--name-only", rev_base, rev_mud)
            if diff_z is not None:
                outros_z = _git_out(raiz, "ls-files", "-z", "--others", "--exclude-standard") or ""
                brutos = diff_z.split("\0") + outros_z.split("\0")
                lista = sorted({p.strip().lstrip("./") for p in brutos if p.strip()})
                return arvore_mud, arvore_main, lista
        # Ordem do dono (25/11/2026): em repositório git, diff vazio ou base sem resolução nunca
        # cai em _todos_arquivos_arvore (que contém lock/pyproject e dispara ARQUIVOS_RAIO_TOTAL).
        return arvore_mud, arvore_main, []

    return arvore_mud, arvore_main, _todos_arquivos_arvore(raiz)


_como_lista_str = _consulta._como_lista_str
_resolver_leitor_ontologia = _consulta._resolver_leitor


def _stack_de_ficha_componente(
    ficha: Mapping[str, Any] | None,
    stacks_por_servico: Mapping[str, Iterable[str]] | None = None,
) -> str:
    if not isinstance(ficha, Mapping):
        return "harness"
    if stacks_por_servico:
        for srv in _extrair_ligacoes_saida(ficha, ("compoe",)):
            stacks = sorted(stacks_por_servico.get(srv, ()))
            if stacks:
                return stacks[0].removeprefix("stack:")
    return "harness"


def _servicos_de_ficha_componente(ficha: Mapping[str, Any] | None, _servicos_conhecidos: Iterable[str] = ()) -> list[str]:
    if not isinstance(ficha, Mapping):
        return []
    return _extrair_ligacoes_saida(ficha, ("compoe",))


def _inferir_prefixo_de_vinculo(raiz: Path, v: VinculoArquivo) -> str:
    if not v.caminho.is_relative_to(raiz):
        return ""
    rel_parent = v.caminho.relative_to(raiz).parent
    if rel_parent.name in PASTAS_TESTE:
        rel_parent = rel_parent.parent
    pos = rel_parent.as_posix()
    return "" if pos in ("", ".") else pos


def _ler_fichas_seguro(leitor: Any, classe: str) -> list[dict[str, Any]]:
    acumuladas: list[dict[str, Any]] = []
    try:
        acumuladas.extend(leitor.ler_fichas(classe))
    except OlariaIndisponivelErro:
        pass
    return acumuladas


def _indexar_componentes(
    raiz: Path,
    fichas_comp: Sequence[Mapping[str, Any]],
    vinculos_validos: Sequence[tuple[str, VinculoArquivo]],
) -> tuple[dict[str, list[str]], dict[str, Mapping[str, Any]], dict[str, str]]:
    prefixos_por_comp: dict[str, list[str]] = {}
    ficha_por_comp: dict[str, Mapping[str, Any]] = {}
    stack_por_comp: dict[str, str] = {}

    for f in fichas_comp:
        ch = str(f.get("chave") or "")
        if not ch:
            continue
        ficha_por_comp[ch] = f
        stack_por_comp[ch] = _stack_de_ficha_componente(f)
        prefs = _caminhos_de_ficha_componente(f)
        if prefs:
            prefixos_por_comp[ch] = prefs

    for _, v in vinculos_validos:
        comp = v.componente
        if not comp:
            continue
        stack_por_comp.setdefault(comp, "harness")
        if not prefixos_por_comp.get(comp):
            pref_inf = _inferir_prefixo_de_vinculo(raiz, v)
            if pref_inf:
                prefixos_por_comp.setdefault(comp, []).append(pref_inf)

    return prefixos_por_comp, ficha_por_comp, stack_por_comp


def _mapear_alcance_diff(
    raiz: Path,
    arquivos_mudados: Sequence[str],
    vinculos_validos: Sequence[tuple[str, VinculoArquivo]],
    leitor: Any,
    *,
    repositorio: str = "",
) -> tuple[bool, set[str], set[str], dict[str, str], tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    fichas_comp = _ler_fichas_seguro(leitor, "componente")
    fichas_srv = _ler_fichas_seguro(leitor, "servico")
    fichas_stack = _ler_fichas_seguro(leitor, "stack")
    fichas_bib = _ler_fichas_seguro(leitor, "biblioteca")

    servicos_conhecidos = {str(f.get("chave")) for f in fichas_srv if isinstance(f, Mapping) and f.get("chave")}
    for _, v in vinculos_validos:
        servicos_conhecidos.update(ex for ex in v.exige if inferir_classe_entidade(ex, papel="exige") == "servico")

    _, ficha_por_comp, stack_por_comp = _indexar_componentes(
        raiz,
        fichas_comp,
        vinculos_validos,
    )
    vinculo_por_arquivo = {rel: v for rel, v in vinculos_validos}
    alcance = calcular_alcance_mapa(
        arquivos_mudados,
        fichas_comp,
        fichas_stack,
        fichas_bib,
        repositorio=repositorio,
        vinculo_por_arquivo=vinculo_por_arquivo,
    )
    stack_por_comp.update(alcance.stack_por_componente)
    alcanca_todos = alcance.raio_total
    componentes_alcancados = set(alcance.componentes)

    entidades_mudadas: set[str] = set()
    if alcanca_todos:
        for _, v in vinculos_validos:
            entidades_mudadas.update(v.exige)
            if v.verifica:
                entidades_mudadas.add(v.verifica)
        entidades_mudadas.update(servicos_conhecidos)
    else:
        entidades_mudadas.update(alcance.servicos)
        entidades_mudadas.update(alcance.stacks)
        entidades_mudadas.update(alcance.bibliotecas)
        entidades_mudadas.update(
            _entidades_verifica_mudadas(
                arquivos_mudados,
                vinculos_validos,
                leitor,
                componentes_alcancados,
                ficha_por_comp,
            )
        )

    return (
        alcanca_todos,
        componentes_alcancados,
        entidades_mudadas,
        stack_por_comp,
        alcance.servicos,
        alcance.stacks,
        alcance.bibliotecas,
        alcance.motivos_raio_total,
    )


_PASTAS_ALVO_VERIFICA = ("registro/", "contratos/", "politica-acesso/", "instancias/", "referencias/")


def _entidades_verifica_mudadas(
    arquivos_mudados: Sequence[str],
    vinculos_validos: Sequence[tuple[str, VinculoArquivo]],
    leitor: Any,
    componentes_alcancados: set[str],
    ficha_por_comp: Mapping[str, Mapping[str, Any]],
) -> set[str]:
    alvos = {v.verifica for _, v in vinculos_validos if v.verifica}
    if not alvos:
        return set()

    mudados: set[str] = set()
    classes_alvo = {
        cl for alvo in alvos if (cl := inferir_classe_entidade(alvo, papel="verifica")) is not None
    }
    ficha_por_alvo: dict[str, Mapping[str, Any]] = {}
    for cl in classes_alvo:
        for f in _ler_fichas_seguro(leitor, cl):
            ch = str(f.get("chave") or "")
            if ch in alvos:
                ficha_por_alvo[ch] = f

    for alvo in alvos:
        ficha = ficha_por_alvo.get(alvo)
        caminhos = _caminhos_de_ficha_componente(ficha) if ficha is not None else []
        if caminhos and any(_arquivo_sob_prefixo(arq, p) for arq in arquivos_mudados for p in caminhos):
            mudados.add(alvo)
            continue
        slug = alvo.split(":", 1)[-1].strip()
        if not caminhos and slug:
            if any(
                arq.startswith(_PASTAS_ALVO_VERIFICA) and (Path(arq).stem == slug or slug in Path(arq).stem)
                for arq in arquivos_mudados
            ):
                mudados.add(alvo)
                continue

    for comp in componentes_alcancados:
        ficha_c = ficha_por_comp.get(comp)
        if not isinstance(ficha_c, Mapping):
            continue
        ligs = ficha_c.get("ligacoes")
        if not isinstance(ligs, Mapping):
            continue
        for val in ligs.values():
            for ref in _como_lista_str(val):
                if ref in alvos:
                    mudados.add(ref)

    return mudados


def _deve_rodar_caso_na_esteira(
    v: VinculoArquivo,
    caso: CasoTeste,
    *,
    no_alcance: bool,
    entidades_mudadas: set[str],
    modo: str = "push",
    lado_fronteira: str | None = None,
) -> bool:
    if modo == "completo":
        return True
    if modo == "promocao":
        return v.papel == "teste-de-fronteira" and lado_fronteira != "consome"
    if caso.incidentes:
        return True
    if caso.exige:
        return no_alcance or any(ex in entidades_mudadas for ex in caso.exige)
    if v.papel in ("teste-de-fronteira", "teste-de-regra"):
        return no_alcance or (v.verifica is not None and v.verifica in entidades_mudadas)
    return no_alcance


def selecionar_casos_rodada(arvore: str | Path, **opcoes: Any) -> PlanoSelecaoRodada:
    raiz = Path(arvore).resolve()
    repositorio = str(opcoes.get("repositorio") or "platafirma-casa")
    modo = str(opcoes.get("modo") or "push")
    leitor_res = _resolver_leitor_ontologia(raiz, opcoes.get("leitor"))
    arvore_mud, arvore_main, lista_mud = _resolver_revisoes_e_diff(
        raiz,
        mudanca=opcoes.get("mudanca"),
        base=opcoes.get("base"),
        arquivos_mudados=opcoes.get("arquivos_mudados"),
    )
    set_mud = set(lista_mud)

    arquivos_teste = descobrir_arquivos_teste(raiz)
    vinculos_validos: list[tuple[str, VinculoArquivo]] = []
    for arq in arquivos_teste:
        rel = arq.relative_to(raiz).as_posix() if arq.is_relative_to(raiz) else arq.name
        v = ler_vinculo(arq)
        if v.componente is not None:
            vinculos_validos.append((rel, v))

    sem_testes = len(vinculos_validos) == 0
    (
        alcanca_todos,
        comps_alcancados,
        ents_mudadas,
        stack_por_comp,
        srvs_alcancados,
        stacks_alcancadas,
        bibs_alcancadas,
        motivos_todos,
    ) = _mapear_alcance_diff(
        raiz,
        lista_mud,
        vinculos_validos,
        leitor_res,
        repositorio=repositorio,
    )
    if modo == "completo":
        alcanca_todos = True

    for rel, v in vinculos_validos:
        if rel in set_mud and v.componente:
            comps_alcancados.add(v.componente)

    comps_com_verificacao = {v.componente for _, v in vinculos_validos if v.componente and v.casos}
    comps_sem_verif = sorted(c for c in comps_alcancados if c not in comps_com_verificacao)

    casos_selecionados: list[CasoSelecionado] = []
    for rel, v in vinculos_validos:
        comp = v.componente or ""
        classe = v.papel or "teste-de-comportamento"
        no_alcance = alcanca_todos or (comp in comps_alcancados) or (rel in set_mud)
        lado_front = (
            _consulta._determinar_lado_fronteira(leitor_res, comp, v.verifica)
            if modo == "promocao" and classe == "teste-de-fronteira"
            else None
        )
        stack = stack_por_comp.get(comp, "harness")
        casos_arq = v.casos or (
            CasoTeste(nome="<arquivo>", linha=1, exige=v.exige, incidentes=v.incidentes),
        )
        for c in casos_arq:
            if not _deve_rodar_caso_na_esteira(
                v,
                c,
                no_alcance=no_alcance,
                entidades_mudadas=ents_mudadas,
                modo=modo,
                lado_fronteira=lado_front,
            ):
                continue
            casos_selecionados.append(
                CasoSelecionado(
                    id_caso=f"{rel}::{c.nome}",
                    arquivo=rel,
                    nome_caso=c.nome,
                    componente=comp,
                    classe=classe,
                    exige=c.exige,
                    incidentes=c.incidentes,
                    no_alcance=no_alcance,
                    stack=stack,
                )
            )

    return PlanoSelecaoRodada(
        repositorio=repositorio,
        arvore=raiz,
        arvore_mudanca=arvore_mud,
        arvore_main=arvore_main,
        arquivos_mudados=tuple(lista_mud),
        alcanca_todos=alcanca_todos,
        componentes_alcancados=tuple(sorted(comps_alcancados)),
        entidades_mudadas=tuple(sorted(ents_mudadas)),
        casos=tuple(casos_selecionados),
        sem_testes_declarados=sem_testes,
        componentes_sem_verificacao=tuple(comps_sem_verif),
        servicos_alcancados=srvs_alcancados,
        stacks_alcancadas=stacks_alcancadas,
        bibliotecas_alcancadas=bibs_alcancadas,
        motivos_alcanca_todos=motivos_todos,
    )


def _container_docker_ativo(slug: str, chave_hifen: str) -> bool:
    proc_docker = subprocess.run(
        ["docker", "ps", "--format", "{{.Names}}\t{{.State}}\t{{.Status}}"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if proc_docker.returncode != 0:
        return False
    for linha in (proc_docker.stdout or "").splitlines():
        partes = linha.split("\t")
        if len(partes) < _MIN_COLUNAS_DOCKER:
            continue
        nome, estado = partes[0].strip(), partes[1].strip().lower()
        status = partes[_MIN_COLUNAS_DOCKER].strip().lower() if len(partes) > _MIN_COLUNAS_DOCKER else ""
        if estado != "running" or "unhealthy" in status:
            continue
        if nome in (slug, chave_hifen) or nome.startswith((f"{slug}-", f"{chave_hifen}-")):
            return True
    return False


def _unit_systemd_ativa(slug: str) -> bool:
    proc_unit = subprocess.run(
        ["systemctl", "--user", "is-active", "--quiet", f"{slug}.service"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    return proc_unit.returncode == 0


def _servico_ativo_no_host(chave: str) -> bool:
    slug = chave.split(":", 1)[-1].strip()
    chave_hifen = chave.replace(":", "-").strip()
    return _container_docker_ativo(slug, chave_hifen) or _unit_systemd_ativa(slug)


def _modelo_disponivel_no_host(chave: str) -> bool:
    slug = chave.split(":", 1)[-1].strip().lower()
    if not slug:
        return False
    instancia = Path(os.environ.get("PLATAFIRMA_INSTANCIA", "/srv/platafirma/casa"))
    pastas_cache = [
        instancia / "cache" / "huggingface" / "hub",
        Path.home() / ".cache" / "huggingface" / "hub",
    ]
    for pasta in pastas_cache:
        if not pasta.is_dir():
            continue
        try:
            for item in pasta.iterdir():
                if slug in item.name.lower():
                    return True
        except OSError:
            continue
    return False


def isolamento_disponivel_no_host() -> bool:
    if os.environ.get("PF_ESTEIRA_SEM_ISOLAMENTO") == "1":
        return False
    return bool(shutil.which("bwrap") and shutil.which("systemd-run"))


def entidade_disponivel_no_host(chave: str) -> bool:
    fora_env = {x.strip() for x in (os.environ.get("PF_ESTEIRA_ENTIDADES_FORA") or "").split(",") if x.strip()}
    if "*" in fora_env or chave in fora_env:
        return False
    ativas_env = {x.strip() for x in (os.environ.get("PF_ESTEIRA_ENTIDADES_ATIVAS") or "").split(",") if x.strip()}
    if "*" in ativas_env or chave in ativas_env:
        return True

    classe = inferir_classe_entidade(chave, papel="exige")
    if classe == "host":
        return chave == "host:casa" and isolamento_disponivel_no_host()
    if classe in ("modelo", "llm", "embedder", "reranker", "extrator"):
        return _modelo_disponivel_no_host(chave)
    return _servico_ativo_no_host(chave)


def conferir_entidades_exigidas(
    casos: Sequence[CasoSelecionado],
    *,
    sonda_entidade: Callable[[str], bool] | None = None,
) -> list[str]:
    verificar = sonda_entidade or entidade_disponivel_no_host
    exigidas: list[str] = []
    for c in casos:
        for ex in c.exige:
            if ex not in exigidas:
                exigidas.append(ex)
    return [ex for ex in exigidas if not verificar(ex)]


def _resolver_nome_venv_stack(dados: Mapping[str, Any], stack: str) -> str:
    vistos: set[str] = set()
    atual = stack.strip()
    while atual and atual not in vistos:
        vistos.add(atual)
        decl = dados.get(atual)
        if not isinstance(decl, Mapping):
            return atual
        alias = str(decl.get("venv") or "").strip()
        if not alias:
            return atual
        atual = alias
    return atual


def _venv_pelo_registro_venvs(
    raiz_r: Path,
    rel_arq: str,
    *,
    repositorio: str | None = None,
    caminho_venvs: Path | None = None,
    release_raiz: Path | None = None,
    venv_pool: Path | None = None,
) -> Path | None:
    """Resolve o venv já promovido da stack declarada em `registro/venvs.json` (DT #1622)."""
    from suite.portao import _ler_venvs

    dados = _ler_venvs(caminho_venvs=caminho_venvs)
    if not isinstance(dados, Mapping):
        return None
    repo = _inferir_repo_no_registro(raiz_r, dados, repositorio)
    if not repo:
        return None
    rel_raiz = release_raiz or Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))
    pool = venv_pool or (Path(os.environ.get("PF_RELEASE_RAIZ", "/opt/platafirma")) / "venv")
    for nome_stack in _stacks_candidatas_registro(dados, repo, rel_arq):
        nome_venv = _resolver_nome_venv_stack(dados, nome_stack)
        if not nome_venv:
            continue
        cand = rel_raiz / "venv" / nome_venv
        if (cand / "bin" / "pytest").exists():
            return cand.resolve()
        if pool.is_dir():
            for p in sorted(pool.glob(f"{nome_venv}-*"), reverse=True):
                if (p / "bin" / "pytest").exists():
                    return p.resolve()
    return None


def _resolver_venv_pytest(
    raiz: Path | None = None,
    rel_arq: str | None = None,
    *,
    repositorio: str | None = None,
    caminho_venvs: Path | None = None,
) -> Path:
    env_venv = os.environ.get("PF_ESTEIRA_VENV_PYTEST")
    if env_venv and (Path(env_venv) / "bin" / "python").exists():
        return Path(env_venv).resolve()
    if raiz is not None or repositorio:
        pelo_reg = _venv_pelo_registro_venvs(
            raiz.resolve() if raiz is not None else Path.cwd().resolve(),
            rel_arq or "",
            repositorio=repositorio,
            caminho_venvs=caminho_venvs,
        )
        if pelo_reg is not None:
            return pelo_reg
    release_raiz = Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))
    for nome in ("analise", "suite", "harness", "posto-gerador", "porta"):
        cand = release_raiz / "venv" / nome
        if (cand / "bin" / "pytest").exists():
            return cand.resolve()
    if importlib.util.find_spec("pytest") is not None:
        return Path(sys.prefix).resolve()
    venv_pool = Path(os.environ.get("PF_RELEASE_RAIZ", "/opt/platafirma")) / "venv"
    if venv_pool.is_dir():
        for padrao in ("analise-*", "suite-*", "harness-*", "posto-*", "*-*"):
            for p in sorted(venv_pool.glob(padrao), reverse=True):
                if (p / "bin" / "pytest").exists():
                    return p.resolve()
    return Path(sys.prefix).resolve()


class DubleExecutorIsolado:
    """Dublê em processo do executor isolado para testes de comportamento rápidos na fita."""

    def __init__(
        self,
        roteiro: Mapping[str, bool | Sequence[bool]] | Callable[[Path, list[str]], Mapping[str, Any]] | None = None,
    ) -> None:
        self.roteiro = roteiro
        self.chamadas: list[tuple[Path, list[str]]] = []
        self._contagem_por_caso: dict[str, int] = {}

    def __call__(self, arvore: Path, ids_casos: list[str]) -> dict[str, dict[str, Any]]:
        self.chamadas.append((arvore, list(ids_casos)))
        if callable(self.roteiro):
            bruto = self.roteiro(arvore, ids_casos)
            saida: dict[str, dict[str, Any]] = {}
            for k, v in bruto.items():
                if isinstance(v, bool):
                    saida[k] = {
                        "aprovado": v,
                        "parada": "concluiu" if v else "falhou",
                        "duracao_s": 0.0,
                        "saida": "",
                    }
                elif isinstance(v, dict):
                    parada = str(v.get("parada") or ("concluiu" if v.get("aprovado", False) else "falhou"))
                    saida[k] = {
                        "aprovado": parada == "concluiu",
                        "parada": parada,
                        "duracao_s": float(v.get("duracao_s") or 0.0),
                        "saida": str(v.get("saida", "")),
                    }
            return saida

        resultados: dict[str, dict[str, Any]] = {}
        mapa = self.roteiro or {}
        for id_caso in ids_casos:
            idx = self._contagem_por_caso.get(id_caso, 0)
            self._contagem_por_caso[id_caso] = idx + 1
            regra = mapa.get(id_caso, True)
            if isinstance(regra, bool):
                ok = regra
            elif isinstance(regra, Sequence):
                ok = bool(regra[min(idx, len(regra) - 1)]) if regra else True
            else:
                ok = bool(regra)
            resultados[id_caso] = {
                "aprovado": ok,
                "parada": "concluiu" if ok else "falhou",
                "duracao_s": 0.0,
                "saida": "" if ok else f"falha simulada em {id_caso} (tentativa {idx + 1})",
            }
        return resultados


def _escrever_arquivo_atomico(destino: Path, conteudo: str) -> None:
    tmp = destino.with_suffix(destino.suffix + ".tmp")
    tmp.write_text(conteudo, encoding="utf-8")
    tmp.replace(destino)


def _eh_projeto_uv(cand: Path) -> bool:
    return (cand / "pyproject.toml").is_file() and (cand / "uv.lock").is_file()


def _resolver_lock_stack(dados: Mapping[str, Any], stack: str) -> str:
    vistos: set[str] = set()
    atual = stack.strip()
    while atual and atual not in vistos:
        vistos.add(atual)
        decl = dados.get(atual)
        if not isinstance(decl, Mapping):
            return ""
        lock = str(decl.get("lock") or "").strip()
        if lock:
            return lock
        atual = str(decl.get("venv") or "").strip()
    return ""


def _inferir_repo_no_registro(
    raiz_r: Path,
    dados: Mapping[str, Any],
    repositorio: str | None,
) -> str | None:
    repos_raw = dados.get("repositorios")
    conhecidos = set(repos_raw.keys()) if isinstance(repos_raw, Mapping) else set()
    for chave, val in dados.items():
        if not chave.startswith("_") and chave != "repositorios" and isinstance(val, Mapping):
            fam = str(val.get("familia") or "").strip()
            if fam:
                conhecidos.add(fam)

    candidatos: list[str] = []
    if repositorio:
        limpo = repositorio.strip().removeprefix("repositorio:").strip()
        if limpo:
            candidatos.append(limpo)
    candidatos.extend([_deduzir_repositorio_de_caminho(raiz_r), raiz_r.name, raiz_r.parent.name])
    for cand in candidatos:
        if cand in conhecidos:
            return cand
    return None


def _casa_stack_com_caminho(decl: Mapping[str, Any], rel_arq: str) -> int:
    sub = str(decl.get("teste") or "").strip().strip("/")
    if not sub or not _arquivo_sob_prefixo(rel_arq, sub):
        return 0
    globs = decl.get("testes")
    if isinstance(globs, list) and globs:
        rel_sub = rel_arq.strip("/").removeprefix(f"{sub}/")
        if not any(fnmatch.fnmatch(rel_sub, str(g)) for g in globs if isinstance(g, str) and g):
            return 0
    return len(sub)


def _stacks_candidatas_registro(
    dados: Mapping[str, Any],
    repo: str,
    rel_arq: str,
) -> list[str]:
    stacks_fam: list[tuple[str, Mapping[str, Any]]] = [
        (nome, decl)
        for nome, decl in dados.items()
        if not nome.startswith("_")
        and nome != "repositorios"
        and isinstance(decl, Mapping)
        and str(decl.get("familia") or "").strip() == repo
    ]
    por_prefixo = [
        (tam, nome)
        for nome, decl in stacks_fam
        if (tam := _casa_stack_com_caminho(decl, rel_arq)) > 0
    ]
    por_prefixo.sort(key=lambda item: (-item[0], item[1]))

    ordem: list[str] = [nome for _, nome in por_prefixo]
    repos_raw = dados.get("repositorios")
    if isinstance(repos_raw, Mapping) and isinstance(repos_raw.get(repo), Mapping):
        padrao = str(repos_raw[repo].get("stack") or "").strip()
        if padrao:
            ordem.append(padrao)
    ordem.extend(nome for nome, _ in sorted(stacks_fam, key=lambda item: item[0]))
    return list(dict.fromkeys(ordem))


def _projeto_pelo_registro_venvs(
    raiz_r: Path,
    rel_arq: str,
    *,
    repositorio: str | None = None,
    caminho_venvs: Path | None = None,
) -> Path | None:
    """Resolve o manifesto uv do caso pelo registro autoritativo `registro/venvs.json`."""
    from suite.portao import _ler_venvs

    dados = _ler_venvs(caminho_venvs=caminho_venvs)
    if not isinstance(dados, Mapping):
        return None
    repo = _inferir_repo_no_registro(raiz_r, dados, repositorio)
    if not repo:
        return None
    for nome_stack in _stacks_candidatas_registro(dados, repo, rel_arq):
        lock = _resolver_lock_stack(dados, nome_stack)
        if not lock or Path(lock).name != "uv.lock":
            continue
        cand = (raiz_r / lock).parent.resolve()
        if (cand == raiz_r or raiz_r in cand.parents) and _eh_projeto_uv(cand):
            return cand
    return None


def projeto_do_caso(
    raiz: Path,
    id_caso: str,
    *,
    repositorio: str | None = None,
    caminho_venvs: Path | None = None,
) -> Path | None:
    """O manifesto (pyproject.toml com uv.lock) do repositório onde mora o caso.

    Sobe primeiro da pasta do arquivo de teste até a raiz da árvore; se o teste mora fora
    da pasta do manifesto (como `ontologia/tests/` em `platafirma-conhecimento`), consulta
    `registro/venvs.json` antes de recorrer a `venvs/` na raiz da árvore.
    """
    raiz_r = raiz.resolve()
    rel_arq = id_caso.split("::", 1)[0]
    pasta = (raiz_r / rel_arq).parent
    while True:
        if _eh_projeto_uv(pasta):
            return pasta
        if pasta == raiz_r or raiz_r not in pasta.parents:
            break
        pasta = pasta.parent

    pelo_registro = _projeto_pelo_registro_venvs(
        raiz_r,
        rel_arq,
        repositorio=repositorio,
        caminho_venvs=caminho_venvs,
    )
    if pelo_registro is not None:
        return pelo_registro

    cands = [
        raiz_r / "venvs" / raiz_r.name,
        raiz_r / "venvs" / raiz_r.name.removeprefix("platafirma-"),
        raiz_r / "venvs" / "harness",
    ]
    if (raiz_r / "venvs").is_dir():
        cands.extend(sorted(p for p in (raiz_r / "venvs").iterdir() if p.is_dir()))
    for cand in cands:
        if _eh_projeto_uv(cand):
            return cand
    return None


def _projeto_declara_grupo_dev(projeto: Path) -> bool:
    """Indica se o pyproject.toml do projeto declara `[dependency-groups].dev`."""
    try:
        dados = tomllib.loads((projeto / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return False
    grupos = dados.get("dependency-groups")
    return isinstance(grupos, Mapping) and "dev" in grupos


def venv_de_teste(projeto: Path) -> Path:
    """O venv de teste do projeto: dependências mais o grupo dev (se declarado), do lock, sem rede no teste.

    Monta-se fora do isolamento, uma vez por lock, com o python do sistema (que o isolamento
    monta em /usr) e arquivos copiados para dentro do venv, que é a única pasta extra montada.
    Sem venv montado o caso não é medido: nunca cai para outro ambiente.
    """
    lock = projeto / "uv.lock"
    marca = hashlib.sha256(lock.read_bytes() + (projeto / "pyproject.toml").read_bytes()).hexdigest()[:16]
    base = Path(os.environ.get("PF_ESTEIRA_VENVS") or (Path.home() / ".cache" / "platafirma" / "esteira-venvs"))
    destino = base / f"{projeto.name}-{marca}"
    if (destino / "bin" / "pytest").exists():
        return destino
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / f".{destino.name}.{uuid.uuid4().hex[:8]}"
    env = dict(os.environ)
    env.update(
        {
            "UV_PROJECT_ENVIRONMENT": str(tmp),
            "UV_PYTHON_PREFERENCE": "only-system",
            "UV_PYTHON_DOWNLOADS": "never",
            "UV_LINK_MODE": "copy",
        }
    )
    env.pop("VIRTUAL_ENV", None)
    uv_bin = shutil.which("uv") or "/usr/local/bin/uv"
    cmd = [uv_bin, "sync", "--frozen"]
    if _projeto_declara_grupo_dev(projeto):
        cmd.extend(["--group", "dev"])
    cmd.extend(["--no-install-project", "--project", str(projeto)])
    proc = subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    if proc.returncode != 0 or not (tmp / "bin" / "pytest").exists():
        shutil.rmtree(tmp, ignore_errors=True)
        causa = ((proc.stderr or proc.stdout or "").strip().splitlines() or ["sem pytest no venv do projeto"])[-1]
        raise FalhaUnidade(_SAIDA_NAO_MEDIDO, f"ambiente-nao-construiu: venv-de-teste:{projeto.name}: {causa[:300]}")
    try:
        os.replace(tmp, destino)
    except OSError:
        shutil.rmtree(tmp, ignore_errors=True)
    return destino


RELEASE_PADRAO = Path("/opt/platafirma/current")
FONTES_RELEASE_RO = ("casa", "harness", "porta", "leitor-escritor", "politica-acesso", "ui")


def _montagens_release_ro() -> list[tuple[Path, str]]:
    """Monta em leitura as fontes servidas da casa e do harness no caminho canônico da release."""
    raiz_host = Path((os.environ.get("PLATAFIRMA_RELEASE") or "").strip() or str(RELEASE_PADRAO))
    montagens: list[tuple[Path, str]] = []
    for nome in FONTES_RELEASE_RO:
        cand = raiz_host / nome
        if cand.is_dir():
            montagens.append((cand.resolve(), str(RELEASE_PADRAO / nome)))
    return montagens


def _fatiar_casos_por_arquivo(
    ids_casos: Sequence[str],
    *,
    max_arquivos: int = MAX_ARQUIVOS_POR_LOTE,
    max_casos: int = MAX_CASOS_POR_LOTE,
) -> list[list[str]]:
    """Agrupa casos por arquivo e fatia lotes grandes sem partir um mesmo arquivo (#4418)."""
    por_arquivo: dict[str, list[str]] = {}
    for id_caso in ids_casos:
        por_arquivo.setdefault(id_caso.split("::", 1)[0], []).append(id_caso)

    lotes: list[list[str]] = []
    lote_atual: list[str] = []
    arqs_no_lote = 0
    for casos_arq in por_arquivo.values():
        estoura_arq = arqs_no_lote >= max_arquivos
        estoura_casos = lote_atual and (len(lote_atual) + len(casos_arq) > max_casos)
        if lote_atual and (estoura_arq or estoura_casos):
            lotes.append(lote_atual)
            lote_atual = []
            arqs_no_lote = 0
        lote_atual.extend(casos_arq)
        arqs_no_lote += 1
    if lote_atual:
        lotes.append(lote_atual)
    return lotes


def _ler_parcial_lote_dir(saida_dir: Path, nome_res: str) -> dict[str, Any]:
    for cand in (saida_dir / nome_res, saida_dir / "res_py.json"):
        if not cand.is_file():
            continue
        try:
            dados = json.loads(cand.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(dados, dict):
            if isinstance(dados.get("casos"), dict):
                return dados["casos"]
            return dados
    return {}


def _normalizar_item_lote(item: Mapping[str, Any]) -> dict[str, Any]:
    parada = str(item.get("parada") or ("concluiu" if item.get("aprovado", False) else "falhou"))
    return {
        "aprovado": parada == "concluiu",
        "parada": parada,
        "duracao_s": float(item.get("duracao_s") or 0.0),
        "falha_lote": bool(item.get("falha_lote", False)),
        "saida": str(item.get("saida") or ""),
    }


def _fechar_lote_por_prazo(
    ids_casos: Sequence[str],
    parciais: Mapping[str, Any],
    prazo: float,
    motivo: str,
) -> dict[str, dict[str, Any]]:
    saida: dict[str, dict[str, Any]] = {}
    for c in ids_casos:
        item = parciais.get(c)
        if isinstance(item, Mapping) and item.get("parada"):
            saida[c] = _normalizar_item_lote(item)
        else:
            saida[c] = {
                "aprovado": False,
                "parada": "estourou-prazo",
                "duracao_s": float(prazo),
                "falha_lote": True,
                "saida": motivo,
            }
    return saida


_DEGRAUS_PORTAO_SCRIPT = frozenset({"imagem", "rodada"})
_EXTENSOES_SCRIPT = (".mjs", ".js", ".sh")
_IGNORAR_COPIA_PORTAO = shutil.ignore_patterns(".git", "node_modules", "dist", "__pycache__", ".pytest_cache")


def _degraus_verdes_arvore(arvore: Path) -> dict[str, str]:
    """Mapeia caminhos relativos sob `provas/` para degraus `imagem`/`rodada` em `provas/VERDES`."""
    verdes = arvore / "provas" / "VERDES"
    if not verdes.is_file():
        return {}
    mapa: dict[str, str] = {}
    try:
        linhas = verdes.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    for bruta in linhas:
        linha = bruta.strip()
        if not linha or linha.startswith("#"):
            continue
        partes = [p.strip() for p in linha.split("|")]
        arq = partes[0]
        if not arq:
            continue
        for campo in partes[1:]:
            if campo.lower().startswith("degrau:"):
                degrau = campo.split(":", 1)[1].strip().lower()
                if degrau in _DEGRAUS_PORTAO_SCRIPT:
                    mapa[f"provas/{arq}"] = degrau
                break
    return mapa


def _tornar_arvore_gravavel(raiz: Path) -> None:
    for dirpath, _dirnames, filenames in os.walk(raiz):
        pdir = Path(dirpath)
        try:
            os.chmod(pdir, pdir.stat().st_mode | 0o200)
        except OSError:
            pass
        for fn in filenames:
            arq = pdir / fn
            if arq.is_symlink():
                continue
            try:
                os.chmod(arq, arq.stat().st_mode | 0o200)
            except OSError:
                pass


def _ambiente_portao_script() -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k == "PF_RELEASE_RAIZ" or not k.startswith(("PF_", "OLARIA_", "CASA_PG_", "POSTGRES_"))
    }
    env.setdefault("DOCKER_HOST", f"unix:///run/user/{os.getuid()}/docker.sock")
    return env


class ExecutorIsoladoUnidade:
    """Executor isolado real: roda os casos em `systemd-run` com rede privada e `bwrap`."""

    def __init__(
        self,
        prazo_s: float | None = None,
        venv_pytest: Path | None = None,
        casos_com_exige: Iterable[str] = (),
        prazo_caso_s: float | None = None,
        repositorio: str | None = None,
        caminho_venvs: Path | None = None,
    ) -> None:
        self.prazo_s = prazo_s
        self.venv_pytest = venv_pytest
        self.casos_com_exige = set(casos_com_exige)
        self.prazo_caso_s = prazo_caso_s
        self.repositorio = repositorio
        self.caminho_venvs = caminho_venvs

    def _prazo_lote(self, qtd_casos: int) -> float:
        if self.prazo_s is not None:
            return self.prazo_s
        return max(180.0, min(600.0, qtd_casos * 4.0 + 30.0))

    def _executar_em_lotes(
        self, arvore: Path, ids: list[str], venv: Path, *, usar_host: bool
    ) -> dict[str, dict[str, Any]]:
        saida: dict[str, dict[str, Any]] = {}
        for fatia in _fatiar_casos_por_arquivo(ids):
            saida.update(
                self._rodar_lote_host(arvore, fatia, venv)
                if usar_host
                else self._rodar_lote(arvore, fatia, venv)
            )
        return saida

    def _resolver_repo_portao(self, arvore: Path) -> str:
        if self.repositorio:
            limpo = self.repositorio.strip().removeprefix("repositorio:").strip()
            if limpo:
                return limpo
        nome = arvore.name
        if len(nome) == 40 and all(c in "0123456789abcdefABCDEF" for c in nome):
            return arvore.parent.name
        return nome

    def _rodar_degrau_portao_script(
        self,
        arvore: Path,
        degrau: str,
        ids_casos: list[str],
    ) -> dict[str, dict[str, Any]]:
        script = LIB_RAIZ.parent / "bin" / "_ops" / "_teste_portao.sh"
        if not script.is_file():
            return {
                c: {
                    "aprovado": False,
                    "parada": "falhou",
                    "duracao_s": 0.0,
                    "saida": f"ajudante de portão ausente: {script}",
                }
                for c in ids_casos
            }
        repo = self._resolver_repo_portao(arvore)
        prazo = self._prazo_lote(len(ids_casos))
        instancia = Path(os.environ.get("PLATAFIRMA_INSTANCIA", "/srv/platafirma/casa"))
        base_pre_push = instancia / "var" / "pre-push"
        base_pre_push.mkdir(parents=True, exist_ok=True)
        t0 = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="suite-portao-", dir=str(base_pre_push)) as tmp_dir:
            copia = Path(tmp_dir) / repo
            shutil.copytree(arvore, copia, symlinks=True, ignore=_IGNORAR_COPIA_PORTAO)
            _tornar_arvore_gravavel(copia)
            try:
                proc = subprocess.run(
                    ["bash", str(script), "rodar", repo, "--portao", "--degrau", degrau, "--arvore", str(copia)],
                    cwd=str(copia),
                    env=_ambiente_portao_script(),
                    capture_output=True,
                    text=True,
                    timeout=prazo,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                dur = round(time.monotonic() - t0, 6)
                return {
                    c: {
                        "aprovado": False,
                        "parada": "estourou-prazo",
                        "duracao_s": dur,
                        "saida": f"portão degrau {degrau} de {repo} estourou o prazo ({prazo:.1f}s)",
                    }
                    for c in ids_casos
                }
        dur = round(time.monotonic() - t0, 6)
        saida = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-2000:]
        ok = proc.returncode == 0
        parada = "concluiu" if ok else "falhou"
        return {
            c: {
                "aprovado": ok,
                "parada": parada,
                "duracao_s": dur,
                "saida": saida,
            }
            for c in ids_casos
        }

    def __call__(self, arvore: Path, ids_casos: list[str]) -> dict[str, dict[str, Any]]:
        if not ids_casos:
            return {}
        degraus = _degraus_verdes_arvore(arvore)
        por_degrau: dict[str, list[str]] = {}
        restantes: list[str] = []
        for id_caso in ids_casos:
            rel_arq = id_caso.split("::", 1)[0]
            degrau = degraus.get(rel_arq) if rel_arq.endswith(_EXTENSOES_SCRIPT) else None
            if degrau:
                por_degrau.setdefault(degrau, []).append(id_caso)
            else:
                restantes.append(id_caso)
        sem_exige = [c for c in restantes if c not in self.casos_com_exige]
        com_exige = [c for c in restantes if c in self.casos_com_exige]
        resultados: dict[str, dict[str, Any]] = {}
        for degrau, grupo_deg in por_degrau.items():
            resultados.update(self._rodar_degrau_portao_script(arvore, degrau, grupo_deg))
        for grupo, usar_host in ((sem_exige, False), (com_exige, True)):
            if not grupo:
                continue
            if self.venv_pytest is not None:
                resultados.update(self._executar_em_lotes(arvore, grupo, self.venv_pytest, usar_host=usar_host))
                continue
            por_venv: dict[Path, list[str]] = {}
            venvs_projetos: dict[Path, Path] = {}
            for id_caso in grupo:
                proj = projeto_do_caso(
                    arvore,
                    id_caso,
                    repositorio=self.repositorio,
                    caminho_venvs=self.caminho_venvs,
                )
                if proj is not None:
                    venv = venvs_projetos.get(proj)
                    if venv is None:
                        venv = venv_de_teste(proj)
                        venvs_projetos[proj] = venv
                else:
                    rel_arq = id_caso.split("::", 1)[0]
                    venv = _resolver_venv_pytest(
                        arvore,
                        rel_arq,
                        repositorio=self.repositorio,
                        caminho_venvs=self.caminho_venvs,
                    )
                por_venv.setdefault(venv, []).append(id_caso)
            for venv, ids in por_venv.items():
                resultados.update(self._executar_em_lotes(arvore, ids, venv, usar_host=usar_host))
        return resultados

    def _rodar_lote_host(self, arvore: Path, ids_casos: list[str], venv_base: Path) -> dict[str, dict[str, Any]]:
        """Executa casos com `@pytest.mark.exige(...)` no venv do projeto sem segredos da casa no ambiente."""
        venv = Path(venv_base).resolve()
        py_bin = venv / "bin" / "python"
        if not py_bin.exists():
            py_bin = Path(sys.executable).resolve()
        prazo = self._prazo_lote(len(ids_casos))
        with tempfile.TemporaryDirectory(prefix="esteira-exige-", ignore_cleanup_errors=True) as tmp_dir:
            saida_dir = Path(tmp_dir)
            (saida_dir / "tmp").mkdir(exist_ok=True)
            (saida_dir / "pytest_tmp").mkdir(exist_ok=True)
            (saida_dir / "pytest_cache").mkdir(exist_ok=True)
            token = uuid.uuid4().hex
            _escrever_arquivo_atomico(saida_dir / "_runner.py", _SCRIPT_RUNNER_ISOLADO)
            _escrever_arquivo_atomico(saida_dir / "_pytest_worker.py", _SCRIPT_PYTEST_WORKER)
            pedido_payload: dict[str, Any] = {"casos": list(ids_casos), "raiz": str(arvore.resolve())}
            if self.prazo_caso_s is not None:
                pedido_payload["prazo_caso_s"] = self.prazo_caso_s
            _escrever_arquivo_atomico(
                saida_dir / "pedido.json",
                json.dumps(pedido_payload, ensure_ascii=False),
            )
            nome_res = f"res-{token}.json"
            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("PF_", "OLARIA_", "CASA_PG_", "POSTGRES_"))
            }
            env.setdefault("DOCKER_HOST", f"unix:///run/user/{os.getuid()}/docker.sock")
            try:
                proc = subprocess.run(
                    [str(py_bin), str(saida_dir / "_runner.py"), str(saida_dir / "pedido.json"), str(saida_dir / nome_res)],
                    cwd=str(arvore.resolve()),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=prazo,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                parciais = _ler_parcial_lote_dir(saida_dir, nome_res)
                return _fechar_lote_por_prazo(
                    ids_casos,
                    parciais,
                    prazo,
                    f"execução com exige estourou o prazo ({prazo:.1f}s)",
                )
            arq_res = saida_dir / nome_res
            if proc.returncode != 0 or not arq_res.is_file():
                det = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-500:]
                return {
                    c: {
                        "aprovado": False,
                        "parada": "falhou",
                        "duracao_s": 0.0,
                        "falha_lote": True,
                        "saida": f"execução com exige terminou com status {proc.returncode}: {det}",
                    }
                    for c in ids_casos
                }
            dados = json.loads(arq_res.read_text(encoding="utf-8"))
            mapa_casos = dados.get("casos") if isinstance(dados, dict) else {}
            return {
                c: (
                    _normalizar_item_lote(mapa_casos[c])
                    if isinstance(mapa_casos.get(c), dict)
                    else {
                        "aprovado": False,
                        "parada": "nao-coletado",
                        "duracao_s": 0.0,
                        "falha_lote": True,
                        "saida": "caso sem saída no lote com exige",
                    }
                )
                for c in ids_casos
            }

    def _rodar_lote(self, arvore: Path, ids_casos: list[str], venv_base: Path) -> dict[str, dict[str, Any]]:
        venv = Path(venv_base).resolve()
        py_bin = venv / "bin" / "python"
        if not py_bin.exists():
            py_bin = Path(sys.executable).resolve()
        prazo = self._prazo_lote(len(ids_casos))

        with tempfile.TemporaryDirectory(prefix="esteira-isolada-") as tmp_dir:
            saida_dir = Path(tmp_dir)
            token = uuid.uuid4().hex
            _escrever_arquivo_atomico(saida_dir / "_runner.py", _SCRIPT_RUNNER_ISOLADO)
            _escrever_arquivo_atomico(saida_dir / "_pytest_worker.py", _SCRIPT_PYTEST_WORKER)
            pedido_payload: dict[str, Any] = {"casos": list(ids_casos)}
            if self.prazo_caso_s is not None:
                pedido_payload["prazo_caso_s"] = self.prazo_caso_s
            _escrever_arquivo_atomico(
                saida_dir / "pedido.json",
                json.dumps(pedido_payload, ensure_ascii=False),
            )
            nome_res = f"res-{token}.json"
            comando = [
                str(py_bin),
                "/saida/_runner.py",
                "/saida/pedido.json",
                f"/saida/{nome_res}",
            ]
            try:
                status, _ = executar_unidade_isolada(
                    comando,
                    pasta=arvore.resolve(),
                    entrada=None,
                    saida=saida_dir,
                    ambiente=venv,
                    montagens_ro=_montagens_release_ro(),
                    rede=False,
                    prazo=prazo,
                    _tasks_max=256,
                )
            except FalhaUnidade as exc:
                codigo = int(getattr(exc, "exit", getattr(exc, "saida", _SAIDA_NAO_MEDIDO)))
                texto_exc = str(exc).lower()
                if codigo == 5 or "tempo" in texto_exc or "prazo" in texto_exc or "timeout" in texto_exc:
                    parciais = _ler_parcial_lote_dir(saida_dir, nome_res)
                    return _fechar_lote_por_prazo(
                        ids_casos,
                        parciais,
                        prazo,
                        f"execução isolada estourou o prazo ({prazo:.1f}s)",
                    )
                raise FalhaUnidade(_SAIDA_NAO_MEDIDO, f"ambiente-nao-construiu: {exc}") from exc
            arq_res = saida_dir / nome_res
            if status != 0 or not arq_res.is_file():
                raise FalhaUnidade(
                    _SAIDA_NAO_MEDIDO,
                    f"ambiente-nao-construiu: execução isolada terminou com status {status}",
                )
            try:
                dados = json.loads(arq_res.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {
                    c: {
                        "aprovado": False,
                        "parada": "falhou",
                        "duracao_s": 0.0,
                        "falha_lote": True,
                        "saida": "resultado isolado ilegível",
                    }
                    for c in ids_casos
                }

            mapa_casos = dados.get("casos") if isinstance(dados, dict) else {}
            if not isinstance(mapa_casos, dict):
                mapa_casos = {}

            saida_final: dict[str, dict[str, Any]] = {}
            for c in ids_casos:
                item = mapa_casos.get(c)
                if isinstance(item, dict):
                    saida_final[c] = _normalizar_item_lote(item)
                else:
                    saida_final[c] = {
                        "aprovado": False,
                        "parada": "nao-coletado",
                        "duracao_s": 0.0,
                        "falha_lote": True,
                        "saida": "caso sem saída no lote isolado",
                    }
            return saida_final


def _extrair_resultado_item(item: Any) -> tuple[bool, str, bool, str, float]:
    if isinstance(item, dict):
        parada = str(item.get("parada") or ("concluiu" if item.get("aprovado", False) else "falhou"))
        return (
            parada == "concluiu",
            str(item.get("saida") or ""),
            bool(item.get("falha_lote", False)),
            parada,
            float(item.get("duracao_s") or 0.0),
        )
    ok = bool(item)
    return ok, "", False, ("concluiu" if ok else "falhou"), 0.0


def _executar_com_repeticao_erratico(
    arvore: Path,
    casos: Sequence[CasoSelecionado],
    executor: Callable[[Path, list[str]], Mapping[str, Any]],
    abertas_balde: Sequence[LinhaBalde],
    **opcoes: Any,
) -> dict[str, ResultadoBrutoCaso]:
    max_repeticoes = int(opcoes.get("max_repeticoes", MAX_REPETICOES_ERRATICO))
    max_casos_repeticao = int(opcoes.get("max_casos_repeticao", MAX_CASOS_REPETICAO_ERRATICO))
    prazo_quarentena_dias = int(opcoes.get("prazo_quarentena_dias", PRAZO_QUARENTENA_DIAS))
    ids = [c.id_caso for c in casos]
    if not ids:
        return {}

    primeira_rodada = executor(arvore, ids)
    resultados: dict[str, ResultadoBrutoCaso] = {}
    candidatos: list[tuple[CasoSelecionado, str, str, float]] = []

    for caso in casos:
        aprovado, saida, falha_lote, parada, duracao_s = _extrair_resultado_item(
            primeira_rodada.get(caso.id_caso)
        )
        if aprovado:
            resultados[caso.id_caso] = ResultadoBrutoCaso(
                id_caso=caso.id_caso,
                aprovado=True,
                tentativas=1,
                passou_em_repeticao=False,
                saida=saida,
                parada="concluiu",
                duracao_s=duracao_s,
            )
            continue

        est_q = estado_quarentena_caso(caso.id_caso, abertas_balde, prazo_dias=prazo_quarentena_dias)
        if (
            parada != "falhou"
            or falha_lote
            or caso.fora_do_alcance_incidente
            or est_q in ("ativa", "vencida")
            or max_repeticoes <= 0
        ):
            resultados[caso.id_caso] = ResultadoBrutoCaso(
                id_caso=caso.id_caso,
                aprovado=False,
                tentativas=1,
                passou_em_repeticao=False,
                saida=saida,
                parada=parada,
                duracao_s=duracao_s,
            )
            continue

        candidatos.append((caso, saida, parada, duracao_s))

    if len(candidatos) > max_casos_repeticao:
        for caso, saida, parada, duracao_s in candidatos:
            resultados[caso.id_caso] = ResultadoBrutoCaso(
                id_caso=caso.id_caso,
                aprovado=False,
                tentativas=1,
                passou_em_repeticao=False,
                saida=saida,
                parada=parada,
                duracao_s=duracao_s,
            )
        return resultados

    for caso, saida, parada, duracao_s in candidatos:
        tentativas = 1
        passou_rep = False
        for _ in range(max_repeticoes):
            tentativas += 1
            rep = executor(arvore, [caso.id_caso])
            ok_rep, _, _, parada_rep, _ = _extrair_resultado_item(rep.get(caso.id_caso))
            if ok_rep and parada_rep == "concluiu":
                passou_rep = True
                break

        resultados[caso.id_caso] = ResultadoBrutoCaso(
            id_caso=caso.id_caso,
            aprovado=False,
            tentativas=tentativas,
            passou_em_repeticao=passou_rep,
            saida=saida,
            parada=parada,
            duracao_s=duracao_s,
        )

    return resultados


def _ler_raiz_bancada() -> Path | None:
    val = os.environ.get("PLATAFIRMA_BANCADA", "").strip()
    if val:
        return Path(val)
    arq = Path(os.environ.get("PLATAFIRMA_ARQUIVO_BANCADA", str(Path.home() / ".config" / "platafirma" / "bancada")))
    linhas: list[str] = []
    try:
        linhas.extend(arq.read_text(encoding="utf-8").splitlines())
    except OSError:
        pass
    if linhas and linhas[0].strip():
        return Path(linhas[0].strip())
    return None


def _deduzir_repositorio_de_caminho(arvore: Path) -> str:
    bancada = _ler_raiz_bancada()
    if bancada:
        for base_dir in (bancada / "wt", bancada):
            if arvore.is_relative_to(base_dir):
                partes = arvore.relative_to(base_dir).parts
                if partes:
                    return partes[0]
    return arvore.name


def _resolver_worktree_na_bancada(bancada: Path, repo_nome: str, chave: str) -> Path | None:
    cadeira = os.environ.get("PF_CADEIRA", "").removeprefix("claudinho-").removeprefix("claudinha-")
    if cadeira:
        if chave and (bancada / "wt" / repo_nome / cadeira / chave).is_dir():
            return (bancada / "wt" / repo_nome / cadeira / chave).resolve()
        wt_main = bancada / "wt" / repo_nome / cadeira / "main"
        if wt_main.is_dir():
            return wt_main.resolve()
        pasta_cad = bancada / "wt" / repo_nome / cadeira
        if pasta_cad.is_dir():
            subpastas = sorted(p for p in pasta_cad.iterdir() if p.is_dir() and (p / ".git").exists())
            if len(subpastas) == 1:
                return subpastas[0].resolve()
    clone_base = bancada / repo_nome
    if clone_base.is_dir():
        return clone_base.resolve()
    return None


def resolver_alvo_arvore(alvo: str | Path | None, arvore_arg: str | Path | None = None) -> tuple[str, Path]:
    if arvore_arg:
        arvore_res = Path(arvore_arg).resolve()
        repo = (
            str(alvo).split("@", 1)[0]
            if alvo and not Path(str(alvo)).exists()
            else _deduzir_repositorio_de_caminho(arvore_res)
        )
        return repo, arvore_res

    if alvo is None:
        arvore_res = Path.cwd().resolve()
        return _deduzir_repositorio_de_caminho(arvore_res), arvore_res

    alvo_str = str(alvo).strip()
    cand_direto = Path(alvo_str)
    if cand_direto.exists():
        arvore_res = cand_direto.resolve()
        return _deduzir_repositorio_de_caminho(arvore_res), arvore_res

    pwd_env = os.environ.get("PWD")
    if pwd_env and not cand_direto.is_absolute() and (Path(pwd_env) / cand_direto).exists():
        arvore_res = (Path(pwd_env) / cand_direto).resolve()
        return _deduzir_repositorio_de_caminho(arvore_res), arvore_res

    repo_nome, _, chave = alvo_str.partition("@")
    bancada = _ler_raiz_bancada()
    if bancada is not None:
        achada = _resolver_worktree_na_bancada(bancada, repo_nome, chave)
        if achada is not None:
            return repo_nome, achada

    return repo_nome, cand_direto.resolve()


def rodar(alvo: str | Path | None = None, **opcoes: Any) -> VereditoRodada:
    """Executa a rodada completa da esteira e grava o veredito pelo coletor servido."""
    repositorio, raiz = resolver_alvo_arvore(alvo, opcoes.get("arvore"))
    coletor_mod = carregar_coletor_servido()

    plano = selecionar_casos_rodada(
        raiz,
        repositorio=repositorio,
        mudanca=opcoes.get("mudanca"),
        base=opcoes.get("base"),
        arquivos_mudados=opcoes.get("arquivos_mudados"),
        leitor=opcoes.get("leitor"),
        modo=opcoes.get("modo") or "push",
    )

    if plano.sem_testes_declarados:
        from datetime import datetime, timezone
        from suite.portao import repositorio_sem_suite

        eh_sem_suite, motivo_sem_suite = repositorio_sem_suite(
            repositorio, caminho_venvs=opcoes.get("caminho_venvs")
        )
        if eh_sem_suite:
            veredito_sem_suite = VereditoRodada(
                repositorio=repositorio,
                arvore_mudanca=plano.arvore_mudanca,
                arvore_main=plano.arvore_main,
                estado="verde",
                casos_reprovados=(),
                fichas_ensaiadas=(),
                hora=opcoes.get("hora") or datetime.now(timezone.utc).isoformat(timespec="seconds"),
                codigo_saida=0,
                motivo=motivo_sem_suite,
            )
            coletor_mod.gravar_veredito(veredito_sem_suite, pasta=opcoes.get("pasta_vereditos"))
            return veredito_sem_suite

    ensaiador_res = _resolver_ensaiador_admissao(raiz, opcoes.get("ensaiador"))
    res_admissao = admitir(
        raiz,
        ensaiador=ensaiador_res,
        arquivos_mudados=plano.arquivos_mudados,
    )

    executor_isolado = opcoes.get("executor_isolado")
    entidades_fora = conferir_entidades_exigidas(plano.casos, sonda_entidade=opcoes.get("sonda_entidade"))
    if (
        executor_isolado is None
        and not isolamento_disponivel_no_host()
        and "host:isolamento" not in entidades_fora
    ):
        entidades_fora.append("host:isolamento")

    nao_pode_rodar = (
        plano.sem_testes_declarados
        or bool(plano.componentes_sem_verificacao)
        or bool(entidades_fora)
        or res_admissao.codigo_saida in (1, _SAIDA_NAO_MEDIDO)
    )

    balde = opcoes.get("balde")
    prazo_quarentena_dias = int(opcoes.get("prazo_quarentena_dias", PRAZO_QUARENTENA_DIAS))
    max_repeticoes_erratico = int(opcoes.get("max_repeticoes_erratico", MAX_REPETICOES_ERRATICO))

    resultados_brutos: dict[str, ResultadoBrutoCaso] = {}
    if not nao_pode_rodar and plano.casos:
        cliente_balde = coletor_mod.resolver_balde(balde)
        abertas = cliente_balde.listar_abertas()
        exec_fn = executor_isolado or ExecutorIsoladoUnidade(
            casos_com_exige={c.id_caso for c in plano.casos if c.exige},
            repositorio=repositorio,
            caminho_venvs=opcoes.get("caminho_venvs"),
        )
        try:
            resultados_brutos = _executar_com_repeticao_erratico(
                raiz,
                plano.casos,
                exec_fn,
                abertas,
                max_repeticoes=max_repeticoes_erratico,
                prazo_quarentena_dias=prazo_quarentena_dias,
            )
        except FalhaUnidade as exc:
            # Qualquer falha da unidade isolada (isolamento ausente, teto de prazo/memória/tasks
            # ou sinal) significa que o lote não foi medido — nunca que todos os casos quebraram (#4418).
            codigo = int(getattr(exc, "exit", getattr(exc, "saida", 5)))
            detalhe = str(exc) if codigo == _SAIDA_NAO_MEDIDO else f"unidade-isolada:{exc}"
            entidades_fora.append(detalhe)

    diagnostico = opcoes.get("diagnostico")
    if isinstance(diagnostico, dict):
        diagnostico.update({k: r.saida for k, r in resultados_brutos.items() if not r.aprovado})

    return coletor_mod.julgar_e_gravar(
        repositorio=repositorio,
        arvore_mudanca=plano.arvore_mudanca,
        arvore_main=plano.arvore_main,
        admissao=res_admissao,
        casos_selecionados=plano.casos,
        resultados_brutos=resultados_brutos,
        sem_testes_declarados=plano.sem_testes_declarados,
        componentes_sem_verificacao=plano.componentes_sem_verificacao,
        entidades_indisponiveis=entidades_fora,
        balde=balde,
        pasta_vereditos=opcoes.get("pasta_vereditos"),
        prazo_quarentena_dias=prazo_quarentena_dias,
        hora=opcoes.get("hora"),
        data_medida=opcoes.get("data_medida"),
    )


def _parser_rodar() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m suite rodar")
    p.add_argument("alvo", nargs="?", default=None, help="repositório ou caminho da árvore")
    p.add_argument("--arvore", default=None, help="caminho da árvore do repositório")
    p.add_argument("--mudanca", default=None, help="revisão ou árvore da mudança")
    p.add_argument("--base", default=None, help="revisão ou árvore da ponta da main")
    grupo_modo = p.add_mutually_exclusive_group()
    grupo_modo.add_argument("--completo", action="store_true", help="roda todas as especializações (agenda noturna)")
    grupo_modo.add_argument("--promocao", action="store_true", help="roda só fronteira de quem fornece (promoção)")
    p.add_argument("--json", action="store_true", dest="como_json", help="emite o veredito em JSON")
    return p


def _parser_veredito() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m suite veredito")
    p.add_argument("alvo", nargs="?", default=None, help="repositório ou caminho da árvore")
    p.add_argument("--arvore", default=None, help="caminho da árvore do repositório")
    p.add_argument("--mudanca", default=None, help="revisão ou hash da árvore da mudança")
    p.add_argument("--base", default=None, help="revisão ou hash da árvore da ponta da main")
    p.add_argument("--json", action="store_true", dest="como_json", help="emite o veredito em JSON")
    return p


def main_rodar(argv: list[str] | None = None) -> int:
    try:
        args = _parser_rodar().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    diagnostico: dict[str, str] = {}
    modo = "completo" if args.completo else ("promocao" if args.promocao else "push")
    veredito = rodar(
        args.alvo,
        arvore=args.arvore,
        mudanca=args.mudanca,
        base=args.base,
        modo=modo,
        diagnostico=diagnostico,
    )
    if args.como_json:
        sys.stdout.write(json.dumps(veredito.como_dict(), ensure_ascii=False, indent=2) + "\n")
    else:
        texto = veredito.resumo_texto() + "\n"
        sys.stdout.write(texto)
        if veredito.codigo_saida != 0:
            sys.stderr.write(texto)
    sys.stderr.write(texto_do_diagnostico(diagnostico))
    return veredito.codigo_saida


def texto_do_diagnostico(diagnostico: Mapping[str, str], *, por_caso: int = 800, teto: int = 20) -> str:
    """A saída de cada caso reprovado, para quem lê a rodada saber por que ele caiu."""
    if not diagnostico:
        return ""
    ids = sorted(diagnostico)
    linhas = [f"saída dos reprovados ({len(ids)}):"]
    for id_caso in ids[:teto]:
        saida = (diagnostico[id_caso] or "(sem saída)").strip()
        linhas.append(f"--- {id_caso}")
        linhas.append(saida[-por_caso:])
    if len(ids) > teto:
        linhas.append(f"(+{len(ids) - teto} reprovados sem a saída aqui)")
    return "\n".join(linhas) + "\n"


def main_veredito(argv: list[str] | None = None) -> int:
    try:
        args = _parser_veredito().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    repositorio, raiz = resolver_alvo_arvore(args.alvo, args.arvore)
    eh_git = (raiz / ".git").exists()
    arv_mud: str | None = None
    arv_main: str | None = None
    if args.mudanca:
        arv_mud = (_git_out(raiz, "rev-parse", f"{args.mudanca}^{{tree}}") if eh_git else None) or args.mudanca
    if args.base:
        arv_main = (_git_out(raiz, "rev-parse", f"{args.base}^{{tree}}") if eh_git else None) or args.base

    coletor_mod = carregar_coletor_servido()
    reg = coletor_mod.ler_veredito(repositorio, arvore_mudanca=arv_mud, arvore_main=arv_main)
    if reg is None:
        msg = f"veredito {repositorio}: sem rodada gravada\n"
        if args.como_json:
            sys.stdout.write(json.dumps({"repositorio": repositorio, "estado": "sem-rodada"}, ensure_ascii=False) + "\n")
        else:
            sys.stdout.write(msg)
            sys.stderr.write(msg)
        return 1

    estado = str(reg.get("estado") or "nao-medido")
    if args.como_json:
        sys.stdout.write(json.dumps(reg, ensure_ascii=False, indent=2) + "\n")
    else:
        mud_c = str(reg.get("arvore_mudanca") or "?")[:12]
        main_c = str(reg.get("arvore_main") or "?")[:12]
        sys.stdout.write(f"veredito {repositorio} (mudanca={mud_c} base={main_c}): {estado}\n")
    if estado == "verde":
        return 0
    if estado == "nao-medido":
        return _SAIDA_NAO_MEDIDO
    return 1


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help", "ajuda"):
        sys.stdout.write(
            "uso:\n"
            "  esteira rodar [<alvo>] [--arvore <caminho>] [--mudanca <rev>] [--base <rev>] [--json]\n"
            "  esteira veredito [<alvo>] [--arvore <caminho>] [--mudanca <rev>] [--base <rev>] [--json]\n"
        )
        return 0
    ato = argv[0]
    resto = argv[1:]
    if ato == "rodar":
        return main_rodar(resto)
    if ato == "veredito":
        return main_veredito(resto)
    return main_rodar(argv)


__all__ = [
    "MAX_REPETICOES_ERRATICO",
    "PRAZO_QUARENTENA_DIAS",
    "CasoSelecionado",
    "ClienteBalde",
    "DubleBalde",
    "DubleExecutorIsolado",
    "ExecutorIsoladoUnidade",
    "LinhaBalde",
    "PlanoSelecaoRodada",
    "ResultadoBrutoCaso",
    "VereditoRodada",
    "caminho_veredito_repositorio",
    "carregar_coletor_servido",
    "colocar_em_quarentena",
    "conferir_entidades_exigidas",
    "entidade_disponivel_no_host",
    "estado_quarentena_caso",
    "gravar_veredito",
    "isolamento_disponivel_no_host",
    "ler_veredito",
    "listar_vereditos",
    "main",
    "main_rodar",
    "main_veredito",
    "rodar",
    "selecionar_casos_rodada",
]


if __name__ == "__main__":
    raise SystemExit(main())
