# componente: componente:release
"""test_gerar_pipelines — compilação imutável de artefatos de pipeline na promoção (card #4472)."""
from __future__ import annotations

import contextlib
import copy
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

TESTS_DIR = Path(__file__).resolve().parent
HARNESS_ROOT = TESTS_DIR.parent
BIN_OPS = HARNESS_ROOT / "bin" / "ops"
ESQUEMA_SRC = HARNESS_ROOT / "registro" / "esquemas" / "pipeline.schema.json"
CHAVE_OLARIA_TESTE = "segredo-teste-4472"


def _escrever_atomico(destino: Path, conteudo: str, modo: int = 0o644) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    dados = conteudo.encode("utf-8")
    fd, tmp_nome = tempfile.mkstemp(dir=destino.parent, prefix=f".{destino.stem}.")
    try:
        os.write(fd, dados)
        os.fsync(fd)
        os.fchmod(fd, modo)
    finally:
        os.close(fd)
    os.replace(tmp_nome, destino)


def _carregar_gerar() -> Any:
    lib_dir = str(HARNESS_ROOT / "lib")
    if lib_dir not in sys.path:
        sys.path.insert(0, lib_dir)
    from pipelines import gerar

    return gerar


def _porta_yaml_padrao() -> str:
    return yaml.safe_dump(
        {
            "verbos": {
                "release": {"descricao": "opera release · atos: estado, conferir, despachar"},
                "casa": {"descricao": "casa · atos: ler, verificar"},
            }
        },
        allow_unicode=True,
    )


def _montar_arvore(tmp_path: Path, configs: dict[str, dict[str, Any]]) -> Path:
    arvore = tmp_path / "harness"
    (arvore / "registro" / "esquemas").mkdir(parents=True, exist_ok=True)
    (arvore / "registro" / "pipelines" / "fontes").mkdir(parents=True, exist_ok=True)
    shutil.copy2(ESQUEMA_SRC, arvore / "registro" / "esquemas" / "pipeline.schema.json")
    _escrever_atomico(arvore / "registro" / "porta.yaml", _porta_yaml_padrao())
    for slug, config_yaml in configs.items():
        _escrever_atomico(
            arvore / "registro" / "pipelines" / "fontes" / f"{slug}.yaml",
            yaml.safe_dump(config_yaml, allow_unicode=True, sort_keys=False),
        )
    return arvore


def _config_valida(slug: str = "conferir-ar") -> dict[str, Any]:
    return {
        "pipeline": slug,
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
                "guardas": [
                    {
                        "id": "conferir-regua",
                        "verbo": "casa",
                        "substrato": "repositorio:{familia}",
                        "servico": "servico:harness:lint",
                        "reguas": ["gabarito:antipadroes-de-codigo"],
                        "args": ["repositorio:{familia}"],
                        "paciencia": 15,
                        "em_veredito": {"sim": "segue", "nao": "para", "nao-sei": "para", "nao-sei-na-catraca": "para"},
                    }
                ],
            }
        ],
    }


def _fichario_valido(slug: str = "conferir-ar") -> Any:
    return lambda: (
        "01a222a0-0000-7000-8000-000000004472",
        {slug: {"chave": f"pipeline:{slug}"}},
        {slug: {"chave": f"configuracao:{slug}", "dados": {"caminho": f"registro/pipelines/fontes/{slug}.yaml"}}},
    )


@contextlib.contextmanager
def _servidor_leitor_unix(
    respostas_por_classe: dict[str, dict[str, Any]],
    chave_esperada: str = CHAVE_OLARIA_TESTE,
) -> Iterator[str]:
    """Servidor AF_UNIX mínimo do leitor único (`ler_fichas_da_classe`, protocolo v1)."""
    del chave_esperada
    import socket
    import tempfile

    if str(HARNESS_ROOT / "lib") not in sys.path:
        sys.path.insert(0, str(HARNESS_ROOT / "lib"))
    from cliente_io.quadro import enviar_quadro_json, receber_quadro_json

    tmp_dir = tempfile.mkdtemp(prefix="pf-leitor-test-")
    sock_path = os.path.join(tmp_dir, "leitor.sock")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sock_path)
    srv.listen(8)
    srv.settimeout(0.1)
    parar = threading.Event()

    def _loop() -> None:
        while not parar.is_set():
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            try:
                pedido = receber_quadro_json(conn)
                classe = str(pedido.get("classe") or "")
                dados_yaml = respostas_por_classe.get(classe, {"fichas": []})
                fornada = str(dados_yaml.get("fornada") or "")
                enviar_quadro_json(
                    conn,
                    {
                        "ok": True,
                        "forma": "ler_fichas_da_classe",
                        "classe": classe,
                        "versao": fornada,
                        "yaml": yaml.safe_dump(dados_yaml, allow_unicode=True),
                    },
                )
            except Exception:
                pass
            finally:
                conn.close()

    fio = threading.Thread(target=_loop, daemon=True)
    fio.start()
    try:
        yield sock_path
    finally:
        parar.set()
        srv.close()
        fio.join(timeout=2)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _executar_cmd(*cmd: str) -> str:
    res = subprocess.run(list(cmd), check=True, capture_output=True, text=True, timeout=15)
    return res.stdout.strip()


def _git(cwd: Path, *args: str) -> str:
    return _executar_cmd("git", "-C", str(cwd), *args)


@dataclass(frozen=True, slots=True)
class _FixturePromocao:
    prod_raiz: Path
    repo_dir: Path
    tmp_ensaio: Path
    sha1: str
    sha2: str
    env_base: dict[str, str]


def _popular_arvore_candidata_harness(trab: Path, config_yaml: dict[str, Any]) -> None:
    (trab / "lib" / "pipelines").mkdir(parents=True, exist_ok=True)
    (trab / "registro" / "esquemas").mkdir(parents=True, exist_ok=True)
    (trab / "registro" / "pipelines" / "fontes").mkdir(parents=True, exist_ok=True)
    shutil.copy2(HARNESS_ROOT / "lib" / "pipelines" / "__init__.py", trab / "lib" / "pipelines" / "__init__.py")
    shutil.copy2(HARNESS_ROOT / "lib" / "pipelines" / "gerar.py", trab / "lib" / "pipelines" / "gerar.py")
    shutil.copy2(HARNESS_ROOT / "lib" / "terceiros_olaria.py", trab / "lib" / "terceiros_olaria.py")
    shutil.copytree(HARNESS_ROOT / "lib" / "projecoes", trab / "lib" / "projecoes", dirs_exist_ok=True)
    shutil.copytree(HARNESS_ROOT / "lib" / "cliente_io", trab / "lib" / "cliente_io", dirs_exist_ok=True)
    shutil.copy2(ESQUEMA_SRC, trab / "registro" / "esquemas" / "pipeline.schema.json")
    _escrever_atomico(trab / "registro" / "porta.yaml", _porta_yaml_padrao())
    _escrever_atomico(
        trab / "registro" / "pipelines" / "fontes" / "conferir-ar.yaml",
        yaml.safe_dump(config_yaml, allow_unicode=True, sort_keys=False),
    )


def _montar_fixture_promover(tmp_path: Path, config_yaml: dict[str, Any]) -> _FixturePromocao:
    origem = tmp_path / "origem.git"
    _executar_cmd("git", "init", "--bare", "-b", "main", str(origem))
    trab = tmp_path / "trab"
    _executar_cmd("git", "clone", str(origem), str(trab))
    _git(trab, "config", "user.email", "teste@platafirma.local")
    _git(trab, "config", "user.name", "Teste")
    _escrever_atomico(trab / "README.md", "v1\n")
    _git(trab, "add", "README.md")
    _git(trab, "commit", "-m", "v1")
    sha1 = _git(trab, "rev-parse", "HEAD")

    _popular_arvore_candidata_harness(trab, config_yaml)
    _git(trab, "add", "-A")
    _git(trab, "commit", "-m", "v2")
    sha2 = _git(trab, "rev-parse", "HEAD")
    _git(trab, "push", "origin", "main")

    prod_raiz = tmp_path / "prod"
    instancia = tmp_path / "instancia"
    tmp_ensaio = tmp_path / "tmp_ensaio"
    tmp_ensaio.mkdir(parents=True)
    repo_dir = prod_raiz / "platafirma-harness"
    repo_dir.mkdir(parents=True)
    espelho = repo_dir / ".repo.git"
    _executar_cmd("git", "clone", "--bare", str(origem), str(espelho))
    _git(espelho, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
    _git(espelho, "fetch", "origin")
    _executar_cmd("git", f"--git-dir={espelho}", "worktree", "add", "--detach", str(repo_dir / sha1), sha1)
    _executar_cmd("chmod", "-R", "a-w", str(repo_dir / sha1))
    os.symlink(repo_dir / sha1, repo_dir / "current")

    venv_bin = prod_raiz / "current" / "venv" / "harness" / "bin"
    venv_bin.mkdir(parents=True)
    os.symlink(Path(sys.executable), venv_bin / "python")

    stubs_bin = prod_raiz / "current" / "harness" / "bin"
    stubs_bin.mkdir(parents=True)
    _escrever_atomico(stubs_bin / "acervo", "#!/usr/bin/env bash\nprintf '[]\\n'\n", modo=0o755)

    familias = tmp_path / "familias.json"
    _escrever_atomico(familias, json.dumps({"platafirma-harness": str(origem)}))
    venvs = tmp_path / "venvs.json"
    _escrever_atomico(venvs, "{}")

    env_base = {
        **os.environ,
        "PATH": f"{stubs_bin}:/usr/local/bin:/usr/bin:/bin",
        "OLARIA_CHAVE": CHAVE_OLARIA_TESTE,
        "PF_RELEASE_PORTA": "0",
        "PF_RELEASE_RAIZ": str(prod_raiz),
        "PLATAFIRMA_FAMILIAS": str(familias),
        "PLATAFIRMA_INSTANCIA": str(instancia),
        "PLATAFIRMA_RELEASE": str(prod_raiz / "current"),
        "PLATAFIRMA_VENVS": str(venvs),
        "TMPDIR": str(tmp_ensaio),
    }
    return _FixturePromocao(
        prod_raiz=prod_raiz,
        repo_dir=repo_dir,
        tmp_ensaio=tmp_ensaio,
        sha1=sha1,
        sha2=sha2,
        env_base=env_base,
    )


def _rodar_promover_ops(fx: _FixturePromocao, leitor_sock: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(BIN_OPS), "promover", "platafirma-harness", fx.sha2],
        env={
            **fx.env_base,
            "PF_LEITOR_SOCKET": leitor_sock,
            "PF_VISTA_ALCANCE_DESLIGADA": "1",
        },
        check=False,
        capture_output=True,
        text=True,
        timeout=20,
    )


def _rodar_gerar_ensaio(arvore: Path, sha: str, fx: _FixturePromocao, leitor_sock: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pipelines.gerar", "--arvore", str(arvore), "--sha", sha, "--ensaio"],
        env={
            **fx.env_base,
            "PF_LEITOR_SOCKET": leitor_sock,
            "PYTHONPATH": str(arvore / "lib"),
        },
        check=False,
        capture_output=True,
        text=True,
        timeout=20,
    )


def _afirmar_current_intacto_sem_artefato(fx: _FixturePromocao) -> None:
    assert (fx.repo_dir / "current").resolve() == (fx.repo_dir / fx.sha1).resolve()
    assert list(fx.prod_raiz.rglob("*/registro/pipelines/*.yaml")) == []


def test_compila_artefato_completo_com_procedencia_e_digest(tmp_path: Path) -> None:
    gerar = _carregar_gerar()
    arvore = _montar_arvore(tmp_path, {"conferir-ar": _config_valida()})

    itens = gerar.compilar_pipelines(
        arvore=arvore,
        sha="506d5e579327",
        consultar_fichario=_fichario_valido(),
    )
    assert len(itens) == 1
    assert itens[0].slug == "conferir-ar"
    assert itens[0].digest.startswith("sha256:")
    compilado = yaml.safe_load((arvore / "registro" / "pipelines" / "conferir-ar.yaml").read_text(encoding="utf-8"))
    assert compilado["versao_esquema"] == 2
    assert compilado["procedencia"]["ficha"] == "pipeline:conferir-ar"
    assert compilado["procedencia"]["configuracao"] == "configuracao:conferir-ar"
    assert compilado["procedencia"]["sha"] == "506d5e579327"
    assert compilado["procedencia"]["digest"] == itens[0].digest


def _mut_grafia_antiga_nao_sei(cfg: dict[str, Any]) -> None:
    em_ver = cfg["instrucoes"][0]["guardas"][0]["em_veredito"]
    em_ver.pop("nao-sei")
    em_ver["nao_sei"] = "para"


def _mut_tempo_instrucao_abaixo_paciencia(cfg: dict[str, Any]) -> None:
    cfg["instrucoes"][0]["tempo_maximo"] = 10
    cfg["instrucoes"][0]["guardas"][0]["paciencia"] = 15


@pytest.mark.parametrize(
    ("mutador", "trecho_esperado"),
    [
        (lambda c: c.pop("tempo_maximo"), "tempo_maximo"),
        (lambda c: c["instrucoes"][0].pop("tempo_maximo"), "tempo_maximo"),
        (_mut_tempo_instrucao_abaixo_paciencia, "tempo-maximo-acima-da-paciencia-da-guarda"),
        (lambda c: c["instrucoes"][0]["em_saida"].pop("5"), "em_saida"),
        (lambda c: c["instrucoes"][0].pop("volta"), "regra=required:volta"),
        (lambda c: c["instrucoes"][0]["guardas"][0]["em_veredito"].pop("nao-sei"), "nao-sei"),
        (_mut_grafia_antiga_nao_sei, "troque por 'nao-sei'"),
        (lambda c: c["instrucoes"][0].update({"verbo": "verbo-inexistente"}), "verbo-registrado"),
        (lambda c: c["instrucoes"][0].update({"ato": "ato-inexistente"}), "ato-declarado-no-verbo"),
    ],
)
def test_recusa_configuracao_invalida_sem_gravar_artefato(
    tmp_path: Path, mutador: Any, trecho_esperado: str
) -> None:
    gerar = _carregar_gerar()
    cfg = copy.deepcopy(_config_valida())
    mutador(cfg)
    arvore = _montar_arvore(tmp_path, {"conferir-ar": cfg})

    with pytest.raises(gerar.ErroCompilacaoPipeline) as exc:
        gerar.compilar_pipelines(
            arvore=arvore,
            sha="506d5e579327",
            consultar_fichario=_fichario_valido(),
        )
    assert any(trecho_esperado in e.formatar() for e in exc.value.erros)
    assert not (arvore / "registro" / "pipelines" / "conferir-ar.yaml").exists()


def test_recusa_arquivo_configuracao_sem_ficha_pipeline(tmp_path: Path) -> None:
    gerar = _carregar_gerar()
    arvore = _montar_arvore(tmp_path, {"conferir-ar": _config_valida()})

    with pytest.raises(gerar.ErroCompilacaoPipeline) as exc:
        gerar.compilar_pipelines(
            arvore=arvore,
            sha="506d5e579327",
            consultar_fichario=lambda: ("fornada-teste", {}, {}),
        )
    assert any("regra=ficha-pipeline-existente" in e.formatar() for e in exc.value.erros)
    assert not (arvore / "registro" / "pipelines" / "conferir-ar.yaml").exists()


def test_olaria_indisponivel_levanta_erro_saida_3(tmp_path: Path) -> None:
    gerar = _carregar_gerar()
    arvore = _montar_arvore(tmp_path, {"conferir-ar": _config_valida()})

    def _fora_do_ar() -> Any:
        raise gerar.OlariaIndisponivel("conexao recusada")

    with pytest.raises(gerar.OlariaIndisponivel):
        gerar.compilar_pipelines(arvore=arvore, sha="506d5e579327", consultar_fichario=_fora_do_ar)


def test_fornada_por_pipeline_com_dois_pipelines_via_leitor_unix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gerar = _carregar_gerar()
    arvore = _montar_arvore(
        tmp_path,
        {
            "conferir-ar": _config_valida("conferir-ar"),
            "promocao": _config_valida("promocao"),
        },
    )
    respostas_sem_fornada = {
        "pipeline": {
            "fichas": [
                {"chave": "pipeline:conferir-ar", "versao": "01a2-versao-conferir"},
                {"chave": "pipeline:promocao", "versao": "01a2-versao-promocao"},
            ]
        },
        "configuracao": {
            "fichas": [
                {
                    "chave": "configuracao:conferir-ar",
                    "dados": {"caminho": ["registro/pipelines/fontes/conferir-ar.yaml"]},
                },
                {
                    "chave": "configuracao:promocao",
                    "dados": {"caminho": "registro/pipelines/fontes/promocao.yaml"},
                },
            ]
        },
    }
    with _servidor_leitor_unix(respostas_sem_fornada) as sock_path:
        monkeypatch.setenv("PF_LEITOR_SOCKET", sock_path)
        itens = gerar.compilar_pipelines(arvore=arvore, sha="506d5e579327")

    por_slug = {item.slug: item for item in itens}
    assert por_slug["conferir-ar"].fornada == "01a2-versao-conferir"
    assert por_slug["promocao"].fornada == "01a2-versao-promocao"
    doc_conferir = yaml.safe_load((arvore / "registro" / "pipelines" / "conferir-ar.yaml").read_text(encoding="utf-8"))
    doc_promocao = yaml.safe_load((arvore / "registro" / "pipelines" / "promocao.yaml").read_text(encoding="utf-8"))
    assert doc_conferir["procedencia"]["fornada"] == "01a2-versao-conferir"
    assert doc_promocao["procedencia"]["fornada"] == "01a2-versao-promocao"

    respostas_com_fornada = copy.deepcopy(respostas_sem_fornada)
    respostas_com_fornada["pipeline"]["fornada"] = "01a2-fornada-da-olaria"
    with _servidor_leitor_unix(respostas_com_fornada) as sock_path:
        monkeypatch.setenv("PF_LEITOR_SOCKET", sock_path)
        itens_fornada = gerar.compilar_pipelines(arvore=arvore, sha="506d5e579327", ensaio=True)
    assert {item.fornada for item in itens_fornada} == {"01a2-fornada-da-olaria"}


def test_compila_com_saidas_de_passo_e_escape_na_guarda(tmp_path: Path) -> None:
    gerar = _carregar_gerar()
    cfg = copy.deepcopy(_config_valida())
    cfg["instrucoes"][0]["saidas"] = ["sha"]
    cfg["instrucoes"][0]["guardas"][0]["substrato"] = "repositorio:{familia}/{ler-estado.sha}"
    cfg["instrucoes"][0]["guardas"][0]["args"] = ["repositorio:{familia}", "--sha", "{ler-estado.sha}"]
    cfg["instrucoes"][0]["guardas"][0]["em_veredito"]["escape"] = "segue"
    cfg["instrucoes"].append(
        {
            "id": "promover-final",
            "verbo": "release",
            "ato": "estado",
            "substrato": "repositorio:{familia}/{ler-estado.sha}",
            "args": ["{ler-estado.sha}"],
            "tempo_maximo": 30,
            "em_saida": {"0": "segue", "1": "para", "2": "para", "3": "para", "4": "para", "5": "para"},
            "volta": "nenhuma",
        }
    )
    arvore = _montar_arvore(tmp_path, {"conferir-ar": cfg})
    itens = gerar.compilar_pipelines(arvore=arvore, sha="506d5e579327", consultar_fichario=_fichario_valido())
    assert len(itens) == 1
    compilado = yaml.safe_load((arvore / "registro" / "pipelines" / "conferir-ar.yaml").read_text(encoding="utf-8"))
    assert compilado["instrucoes"][0]["saidas"] == ["sha"]
    assert compilado["instrucoes"][0]["guardas"][0]["em_veredito"]["escape"] == "segue"


@pytest.mark.parametrize(
    ("mutador", "regra_esperada"),
    [
        (
            lambda c: c["instrucoes"][0]["guardas"][0]["args"].append("{ler-estado.sha}"),
            "saida-declarada",
        ),
        (
            lambda c: c["instrucoes"][0]["args"].append("{passo-futuro.sha}"),
            "saida-passo-anterior",
        ),
        (
            lambda c: c["instrucoes"][0]["guardas"][0]["em_veredito"].update({"escape": "talvez"}),
            "enum",
        ),
    ],
)
def test_recusa_saida_nao_declarada_ou_posterior_ou_escape_invalido(
    tmp_path: Path, mutador: Any, regra_esperada: str
) -> None:
    gerar = _carregar_gerar()
    cfg = copy.deepcopy(_config_valida())
    cfg["instrucoes"].append(
        {
            "id": "passo-futuro",
            "verbo": "release",
            "ato": "estado",
            "substrato": "repositorio:{familia}",
            "args": ["{familia}"],
            "saidas": ["sha"],
            "tempo_maximo": 30,
            "em_saida": {"0": "segue", "1": "para", "2": "para", "3": "para", "4": "para", "5": "para"},
            "volta": "nenhuma",
        }
    )
    mutador(cfg)
    arvore = _montar_arvore(tmp_path, {"conferir-ar": cfg})
    with pytest.raises(gerar.ErroCompilacaoPipeline) as exc:
        gerar.compilar_pipelines(arvore=arvore, sha="506d5e579327", consultar_fichario=_fichario_valido())
    assert any(regra_esperada in e.formatar() for e in exc.value.erros)


def _respostas_olaria_conferir_ar() -> dict[str, dict[str, Any]]:
    return {
        "pipeline": {
            "fichas": [{"chave": "pipeline:conferir-ar", "versao": "01a2-conferir-ar"}],
        },
        "configuracao": {
            "fichas": [
                {
                    "chave": "configuracao:conferir-ar",
                    "dados": {"caminho": "registro/pipelines/fontes/conferir-ar.yaml"},
                }
            ],
        },
    }


def test_promover_ensaio_recusa_configuracao_sem_tempo_maximo(tmp_path: Path) -> None:
    cfg = copy.deepcopy(_config_valida())
    cfg.pop("tempo_maximo")
    fx = _montar_fixture_promover(tmp_path, cfg)

    with _servidor_leitor_unix(_respostas_olaria_conferir_ar()) as url:
        res = _rodar_promover_ops(fx, url)

    assert res.returncode == 4, f"rc={res.returncode} stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "pipeline:conferir-ar · tempo_maximo · regra=required:tempo_maximo" in res.stderr
    _afirmar_current_intacto_sem_artefato(fx)


def test_promover_ensaio_valida_sem_gravar(tmp_path: Path) -> None:
    fx = _montar_fixture_promover(tmp_path, _config_valida())
    espelho = fx.repo_dir / ".repo.git"
    arvore_sha2 = fx.tmp_ensaio / "arvore"
    _executar_cmd("git", f"--git-dir={espelho}", "worktree", "add", "--detach", str(arvore_sha2), fx.sha2)

    with _servidor_leitor_unix(_respostas_olaria_conferir_ar()) as url:
        res = _rodar_gerar_ensaio(arvore_sha2, fx.sha2, fx, url)

    assert res.returncode == 0, f"rc={res.returncode} stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "pipelines: ensaio conferir-ar" in res.stdout
    assert not (arvore_sha2 / "registro" / "pipelines" / "conferir-ar.yaml").exists()
    _afirmar_current_intacto_sem_artefato(fx)


def test_promover_ensaio_fichario_fora_sai_3(tmp_path: Path) -> None:
    fx = _montar_fixture_promover(tmp_path, _config_valida())
    espelho = fx.repo_dir / ".repo.git"
    arvore_sha2 = fx.tmp_ensaio / "arvore"
    _executar_cmd("git", f"--git-dir={espelho}", "worktree", "add", "--detach", str(arvore_sha2), fx.sha2)
    with _servidor_leitor_unix({}) as url_encerrada:
        pass

    res = _rodar_gerar_ensaio(arvore_sha2, fx.sha2, fx, url_encerrada)

    assert res.returncode == 3, f"rc={res.returncode} stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "fichário" in res.stderr
    _afirmar_current_intacto_sem_artefato(fx)


def test_promover_ensaio_usa_arvore_ja_materializada_sem_gravar(tmp_path: Path) -> None:
    fx = _montar_fixture_promover(tmp_path, _config_valida())
    espelho = fx.repo_dir / ".repo.git"
    arvore_sha2 = fx.repo_dir / fx.sha2
    _executar_cmd("git", f"--git-dir={espelho}", "worktree", "add", "--detach", str(arvore_sha2), fx.sha2)
    _executar_cmd("chmod", "-R", "a-w", str(arvore_sha2))

    with _servidor_leitor_unix(_respostas_olaria_conferir_ar()) as url:
        res = _rodar_gerar_ensaio(arvore_sha2, fx.sha2, fx, url)

    assert res.returncode == 0, f"rc={res.returncode} stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "pipelines: ensaio conferir-ar" in res.stdout
    assert (fx.repo_dir / "current").resolve() == (fx.repo_dir / fx.sha1).resolve()
    assert not (arvore_sha2 / "registro" / "pipelines" / "conferir-ar.yaml").exists()
