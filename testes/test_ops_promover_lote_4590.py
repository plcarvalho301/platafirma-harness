# componente: componente:verbo-ops
"""Provas de aceite, ondas, paralelismo, locks e reservas do `ops promover` multi-alvo (#4590)."""
from __future__ import annotations

import errno
import fcntl
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

HARNESS_ROOT = Path(__file__).resolve().parents[1]
BIN_OPS = HARNESS_ROOT / "bin" / "ops"
BIN_EXPURGO = HARNESS_ROOT / "bin" / "_release" / "expurgo"
BIN_IMAGENS = HARNESS_ROOT / "bin" / "_infra" / "imagens"
RELEASE_LIB = HARNESS_ROOT / "bin" / "_ops" / "_release_lib.sh"

if str(HARNESS_ROOT / "lib") not in sys.path:
    sys.path.insert(0, str(HARNESS_ROOT / "lib"))

import ops_dev_implantacao as dev_impl
import ops_promocao_reservas as reservas
import ops_promover_lote as lote

FAMILIAS_BASE: dict[str, str] = {
    "platafirma-harness": "file:///harness.git",
    "platafirma-ui": "file:///ui.git",
    "platafirma-casa": "file:///casa.git",
    "platafirma-posto": "file:///posto.git",
    "platafirma-rastreador": "file:///rastreador.git",
    "platafirma-leitor-escritor": "file:///le.git",
    "platafirma-porta": "file:///porta.git",
}


def _carregar_script(nome: str, caminho: Path) -> Any:
    loader = importlib.machinery.SourceFileLoader(nome, str(caminho))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[nome] = mod
    loader.exec_module(mod)
    return mod


def _criar_repo_git_minimo(caminho: Path, mensagem: str = "init") -> str:
    caminho.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "teste",
        "GIT_AUTHOR_EMAIL": "teste@local",
        "GIT_COMMITTER_NAME": "teste",
        "GIT_COMMITTER_EMAIL": "teste@local",
    }
    subprocess.run(["git", "init", "-q", "-b", "main", str(caminho)], check=True, env=env)
    (caminho / "README.md").write_text(f"{mensagem}\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(caminho), "add", "README.md"], check=True, env=env)
    subprocess.run(["git", "-C", str(caminho), "commit", "-q", "-m", mensagem], check=True, env=env)
    sha = subprocess.run(
        ["git", "-C", str(caminho), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    ).stdout.strip()
    return sha


def _preparar_ambiente_ops(tmp_path: Path, familias: Sequence[str]) -> tuple[dict[str, str], dict[str, str]]:
    """Monta PF_RELEASE_RAIZ, projeções e repositórios bare isolados em tmp_path."""
    prod_raiz = tmp_path / "opt"
    inst_dir = tmp_path / "srv"
    proj_dir = prod_raiz / "projecoes" / "current"
    proj_dir.mkdir(parents=True)
    (inst_dir / "var" / "release").mkdir(parents=True)
    (prod_raiz / "current").mkdir(parents=True)

    fams_map: dict[str, str] = {}
    shas: dict[str, str] = {}
    for fam in familias:
        origem = tmp_path / "origens" / fam
        shas[fam] = _criar_repo_git_minimo(origem, mensagem=f"base-{fam}")
        fams_map[fam] = str(origem)

    proc_meta = {
        "versao_formato": 1,
        "ficha": ["classe:stack"],
        "fornada": "fornada-teste-4590",
        "revisao": "abc1234",
        "digest": "0" * 64,
    }
    (proj_dir / "familias.json").write_text(
        json.dumps({"procedencia": proc_meta, "familias": fams_map}),
        encoding="utf-8",
    )
    (proj_dir / "stacks.json").write_text(
        json.dumps({"procedencia": proc_meta, "stacks": []}),
        encoding="utf-8",
    )
    (proj_dir / "terceiros.json").write_text(
        json.dumps({"procedencia": proc_meta, "terceiros": []}),
        encoding="utf-8",
    )
    (proj_dir / "bancos.json").write_text(
        json.dumps({"procedencia": proc_meta, "bancos": {}}),
        encoding="utf-8",
    )
    venvs_vazio = tmp_path / "venvs.json"
    venvs_vazio.write_text(json.dumps({"stacks": {}, "repositorios": {}}), encoding="utf-8")

    env = dict(os.environ)
    env.update(
        {
            "PF_HARNESS_DIR": str(HARNESS_ROOT),
            "PF_OPS_PYTHON": sys.executable,
            "PF_RELEASE_RAIZ": str(prod_raiz),
            "PLATAFIRMA_RELEASE": str(prod_raiz / "current"),
            "PLATAFIRMA_INSTANCIA": str(inst_dir),
            "PF_PROJECOES_DIR": str(prod_raiz / "projecoes"),
            "PLATAFIRMA_FAMILIAS": str(proj_dir / "familias.json"),
            "PLATAFIRMA_TOPOLOGIA": str(proj_dir / "stacks.json"),
            "PLATAFIRMA_VENVS": str(venvs_vazio),
            "PF_PROJECOES_DESLIGADO": "1",
            "PF_PORTA_DEV": "0",
            "PF_RELEASE_PORTA": "0",
            "PF_RELEASE_EXPURGO_DOCKER": "0",
            "PF_EXPURGO_SEM_DOCKER": "1",
            "PF_EXPURGO_SEM_PROC": "1",
            "PF_PIPELINE_PROMOCAO": "0",
            "PF_PROMOVER_VERBOSO": "1",
            "PF_CADEIRA": "engenharia",
        }
    )
    return env, shas


class _FechamentoRegistrado:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def expurgar(self) -> int:
        self.log.append("expurgar")
        return 0

    def reiniciar_porta(self, familia: str, sha: str) -> int:
        self.log.append(f"reiniciar_porta:{familia}:{sha}")
        return 0


def test_ordem_casa_porta(tmp_path: Path) -> None:
    """ops promover platafirma-casa platafirma-porta -> casa antes de porta, expurgo e porta por último, saída 0."""
    env, shas = _preparar_ambiente_ops(tmp_path, ("platafirma-casa", "platafirma-porta"))
    proc = subprocess.run(
        [str(BIN_OPS), "promover", "platafirma-casa", "platafirma-porta"],
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    pos_casa = proc.stdout.index("== ops promover platafirma-casa ==")
    pos_porta = proc.stdout.index("== ops promover platafirma-porta ==")
    assert pos_casa < pos_porta
    assert shas["platafirma-casa"][:7] in proc.stdout
    assert shas["platafirma-porta"][:7] in proc.stdout

    # Segunda chamada com ambas já servidas na main também sai 0 mantendo os dois blocos na ordem.
    proc_rep = subprocess.run(
        [str(BIN_OPS), "promover", "platafirma-casa", "platafirma-porta"],
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert proc_rep.returncode == 0, (proc_rep.stdout, proc_rep.stderr)
    assert proc_rep.stdout.index("== ops promover platafirma-casa ==") < proc_rep.stdout.index(
        "== ops promover platafirma-porta =="
    )
    assert "ja-no-ar" in proc_rep.stdout


def test_porta_por_ultimo(tmp_path: Path) -> None:
    """ops promover platafirma-porta platafirma-casa -> bloco de casa sai antes do de porta e respeita ondas."""
    env, _shas = _preparar_ambiente_ops(tmp_path, ("platafirma-casa", "platafirma-porta"))
    proc = subprocess.run(
        [str(BIN_OPS), "promover", "platafirma-porta", "platafirma-casa"],
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert proc.stdout.index("== ops promover platafirma-casa ==") < proc.stdout.index(
        "== ops promover platafirma-porta =="
    )

    # Verifica particionamento completo em ondas (harness + ui com consumidor -> independentes -> leitor-escritor -> porta)
    plano_base = lote.parsear_e_validar_alvos(
        [
            "platafirma-porta",
            "platafirma-leitor-escritor",
            "platafirma-rastreador",
            "platafirma-ui",
            "platafirma-casa",
            "platafirma-harness",
        ],
        familias_validas=FAMILIAS_BASE,
    )
    ondas = lote.ordenar_em_ondas(
        plano_base.alvos,
        consumidores_ui={"platafirma-rastreador"},
        dependencias_exige={"platafirma-rastreador": {"platafirma-casa"}},
    )
    assert [o.nome for o in ondas] == ["base", "independentes", "leitor-escritor", "porta"]
    assert [a.familia for a in ondas[0].alvos] == ["platafirma-harness", "platafirma-ui"]
    assert {a.familia for a in ondas[1].alvos} == {"platafirma-rastreador", "platafirma-casa"}
    assert ondas[1].dependencias_na_onda == {"platafirma-rastreador": ("platafirma-casa",)}
    assert [a.familia for a in ondas[2].alvos] == ["platafirma-leitor-escritor"]
    assert [a.familia for a in ondas[3].alvos] == ["platafirma-porta"]


def test_familia_repetida(tmp_path: Path) -> None:
    """Lista que repete família (igual ou com versões diferentes) recusa antes de promover e sai 2."""
    env, _shas = _preparar_ambiente_ops(tmp_path, ("platafirma-casa", "platafirma-porta"))
    for args in (
        ("platafirma-casa", "platafirma-casa"),
        ("platafirma-casa@aaaaaaa", "platafirma-casa@bbbbbbb"),
    ):
        proc = subprocess.run(
            [str(BIN_OPS), "promover", *args],
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert "== ops promover" not in proc.stdout
        assert "platafirma-casa" in proc.stderr
        assert "repetida" in proc.stderr


def test_familia_desconhecida(tmp_path: Path) -> None:
    """Alvo fora do registro recusa antes de promover qualquer família e sai 2."""
    env, _shas = _preparar_ambiente_ops(tmp_path, ("platafirma-casa", "platafirma-porta"))
    proc = subprocess.run(
        [str(BIN_OPS), "promover", "platafirma-casa", "nao-existe"],
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 2, (proc.stdout, proc.stderr)
    assert "== ops promover" not in proc.stdout
    assert "nao-existe" in proc.stderr


def test_lote_paralelo_locks_expurgo_troca_e_ipam(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prova preparação paralela sob locks distintos, preservação em .em-promocao/, serialização .troca.lock e .dev-ipam.lock."""
    pontos = tmp_path / "srv" / "var" / "release"
    pontos.mkdir(parents=True)
    prod_raiz = tmp_path / "opt"
    (prod_raiz / "projecoes" / "current").mkdir(parents=True)
    (prod_raiz / "projecoes" / "current" / "familias.json").write_text(
        json.dumps({"procedencia": {"versao_formato": 1}, "familias": FAMILIAS_BASE}),
        encoding="utf-8",
    )

    # 1) Preparação paralela em duas famílias distintas com LOCK_SH global + LOCK_EX por família
    #    e convergência serializada sob .troca.lock (sobreposição na fase 1, exclusão mútua na fase 2).
    barreira_prep = threading.Barrier(2, timeout=5.0)
    em_troca = 0
    max_em_troca = 0
    trava_cont = threading.Lock()
    fechamento_log: list[str] = []
    eventos: list[str] = []

    def _exec_paralelo(
        alvo: lote.AlvoPromocao,
        *,
        flags: Sequence[str],
        fase: str | None = None,
        pipeline: bool = False,
    ) -> lote.ResultadoAlvo:
        del flags, fase, pipeline
        fd_global = os.open(pontos / ".promocao.lock", os.O_CREAT | os.O_RDWR, 0o644)
        fam_dir = pontos / alvo.familia
        fam_dir.mkdir(parents=True, exist_ok=True)
        fd_fam = os.open(fam_dir / ".promocao.lock", os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd_global, fcntl.LOCK_SH)
            fcntl.flock(fd_fam, fcntl.LOCK_EX)
            # Ambas as famílias da Onda 1 precisam chegar aqui juntas (prova concorrência real da preparação).
            if alvo.familia in {"platafirma-casa", "platafirma-posto"}:
                barreira_prep.wait()
            # Enquanto LOCK_SH está ativo, LOCK_EX | LOCK_NB (limpeza-fossil) precisa ver ocupado.
            fd_probe = os.open(pontos / ".promocao.lock", os.O_RDWR)
            try:
                with pytest.raises(OSError) as exc_info:
                    fcntl.flock(fd_probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                assert exc_info.value.errno in {errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES}
            finally:
                os.close(fd_probe)

            # Fase 2 serializada em .troca.lock
            fd_troca = os.open(pontos / ".troca.lock", os.O_CREAT | os.O_RDWR, 0o644)
            try:
                fcntl.flock(fd_troca, fcntl.LOCK_EX)
                nonlocal em_troca, max_em_troca
                with trava_cont:
                    em_troca += 1
                    max_em_troca = max(max_em_troca, em_troca)
                    eventos.append(f"troca:{alvo.familia}")
                time.sleep(0.03)
                with trava_cont:
                    em_troca -= 1
            finally:
                fcntl.flock(fd_troca, fcntl.LOCK_UN)
                os.close(fd_troca)
        finally:
            fcntl.flock(fd_fam, fcntl.LOCK_UN)
            os.close(fd_fam)
            fcntl.flock(fd_global, fcntl.LOCK_UN)
            os.close(fd_global)
        return lote.ResultadoAlvo(
            alvo=alvo,
            versao_antes="1111111",
            versao_no_ar="2222222",
            exit_code=0,
            resultado="promovido",
        )

    plano = lote.parsear_e_validar_alvos(
        ["platafirma-casa", "platafirma-posto", "platafirma-porta"],
        familias_validas=FAMILIAS_BASE,
    )
    plano_ord = lote.PlanoLote(
        alvos=plano.alvos,
        ondas=tuple(lote.ordenar_em_ondas(plano.alvos)),
        paralelismo=2,
    )
    res_lote = lote.executar_lote(
        plano_ord,
        executor_alvo=_exec_paralelo,
        executor_fechamento=_FechamentoRegistrado(fechamento_log),
    )
    assert res_lote.exit_code == 0
    assert max_em_troca == 1
    assert fechamento_log == ["expurgar", "reiniciar_porta:platafirma-porta:2222222"]
    assert eventos[-1] == "troca:platafirma-porta"

    # 2) Reservas .em-promocao/ protegem árvore, venv e imagem em expurgo + imagens, e limpam órfãos.
    sha_cur = "a" * 40
    sha_voo = "b" * 40
    sha_velho = "c" * 40
    for s in (sha_cur, sha_voo, sha_velho):
        (prod_raiz / "platafirma-casa" / s).mkdir(parents=True, exist_ok=True)
    os.symlink(sha_cur, prod_raiz / "platafirma-casa" / "current")
    (prod_raiz / "venv" / "casa-emvoo").mkdir(parents=True)
    (prod_raiz / "venv" / "casa-lixo").mkdir(parents=True)

    # Arquivo órfão destravado deve ser ignorado e apagado.
    orfao = pontos / ".em-promocao" / "platafirma-posto.999999.json"
    orfao.parent.mkdir(parents=True, exist_ok=True)
    orfao.write_text(json.dumps({"familia": "platafirma-posto", "sha": sha_velho}), encoding="utf-8")

    # Reserva viva travada por subprocesso separado (outro open file description).
    pronto_arq = tmp_path / "reserva.pronto"
    helper = subprocess.Popen(
        [
            sys.executable,
            str(HARNESS_ROOT / "lib" / "ops_promocao_reservas.py"),
            "segurar",
            "--pontos",
            str(pontos),
            "--familia",
            "platafirma-casa",
            "--sha",
            sha_voo,
            "--venv",
            "casa-emvoo",
            "--imagem",
            "platafirma/ui:9.9.9",
            "--arquivo-pronto",
            str(pronto_arq),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        limite = time.monotonic() + 5.0
        while not pronto_arq.is_file() and time.monotonic() < limite:
            time.sleep(0.02)
        assert pronto_arq.is_file(), "reserva não abriu no prazo"

        expurgo_mod = _carregar_script("pf_expurgo_4590", BIN_EXPURGO)
        monkeypatch.setattr(expurgo_mod, "terceiros_declarados", lambda _r=None: (set(), None))
        monkeypatch.setenv("PF_EXPURGO_SEM_DOCKER", "1")
        monkeypatch.setenv("PF_EXPURGO_SEM_PROC", "1")
        fosseis, _errs = expurgo_mod.diagnosticar_fosseis(
            prod_raiz=prod_raiz,
            instancia=tmp_path / "srv",
            incluir_imagens=False,
            sem_docker=True,
        )
        por_caminho = {f.caminho: f for f in fosseis}
        assert not orfao.exists(), "reserva órfã destravada deveria ter sido removida"
        assert por_caminho[str(prod_raiz / "platafirma-casa" / sha_voo)].removivel is False
        assert "em promoção" in por_caminho[str(prod_raiz / "platafirma-casa" / sha_voo)].motivo
        assert por_caminho[str(prod_raiz / "platafirma-casa" / sha_velho)].removivel is True
        assert por_caminho[str(prod_raiz / "venv" / "casa-emvoo")].removivel is False
        assert por_caminho[str(prod_raiz / "venv" / "casa-lixo")].removivel is True

        # Imagens em bin/_infra/imagens protegem tag :<sha_voo> e referência explícita platafirma/ui:9.9.9.
        imagens_mod = _carregar_script("pf_imagens_4590", BIN_IMAGENS)
        monkeypatch.setenv("PF_RELEASE_RAIZ", str(prod_raiz))
        monkeypatch.setenv("PLATAFIRMA_INSTANCIA", str(tmp_path / "srv"))
        monkeypatch.setattr(imagens_mod, "_refs_conteineres", lambda: {})
        fake_imgs = "\n".join(
            json.dumps(row)
            for row in (
                {"Repository": "pf-casa", "Tag": sha_voo[:12], "ID": "sha256:111", "Size": "10MB"},
                {"Repository": "platafirma/ui", "Tag": "9.9.9", "ID": "sha256:222", "Size": "10MB"},
                {"Repository": "pf-casa", "Tag": sha_velho[:12], "ID": "sha256:333", "Size": "10MB"},
            )
        )
        monkeypatch.setattr(
            imagens_mod,
            "_roda",
            lambda *_a, **_kw: subprocess.CompletedProcess([], 0, stdout=fake_imgs, stderr=""),
        )
        em_uso_img, inativas_img = imagens_mod._coletar(instancia=tmp_path / "srv")
        refs_uso = {x["referencia"] for x in em_uso_img}
        refs_inat = {x["referencia"] for x in inativas_img}
        assert f"pf-casa:{sha_voo[:12]}" in refs_uso
        assert "platafirma/ui:9.9.9" in refs_uso
        assert f"pf-casa:{sha_velho[:12]}" in refs_inat
    finally:
        helper.terminate()
        helper.wait(timeout=5)

    # 2b) Reserva travada com JSON corrompido ativa modo seguro para a família sem apagar.
    corrupto = pontos / ".em-promocao" / "platafirma-rastreador.88888.json"
    fd_cor = os.open(corrupto, os.O_CREAT | os.O_RDWR | os.O_TRUNC, 0o644)
    try:
        fcntl.flock(fd_cor, fcntl.LOCK_EX)
        os.write(fd_cor, b"{invalido")
        prot = reservas.coletar_protegidos(pontos)
        assert "platafirma-rastreador" in prot.familias_seguras
    finally:
        fcntl.flock(fd_cor, fcntl.LOCK_UN)
        os.close(fd_cor)
        corrupto.unlink(missing_ok=True)

    # 3) .dev-ipam.lock em lib/ops_dev_implantacao.py falha com ErroImplantacaoDev("ipam-ocupado", ..., 5) se ocupado.
    ipam_lock = pontos / ".dev-ipam.lock"
    fd_ipam = os.open(ipam_lock, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd_ipam, fcntl.LOCK_EX)
        with pytest.raises(dev_impl.ErroImplantacaoDev) as exc_ipam:
            with dev_impl._travar_ipam_dev(pontos, prazo_s=0.05):
                pass
        assert exc_ipam.value.codigo == "ipam-ocupado"
        assert exc_ipam.value.saida == dev_impl.SAIDA_SEM_VEREDITO
    finally:
        fcntl.flock(fd_ipam, fcntl.LOCK_UN)
        os.close(fd_ipam)


def test_falha_parcial_sem_tudo_ou_nada() -> None:
    """Quando casa falha na guarda (saída 4), porta ainda troca, ambos devolvem bloco e saída é 4."""
    plano = lote.parsear_e_validar_alvos(
        ["platafirma-casa", "platafirma-porta"],
        familias_validas=FAMILIAS_BASE,
    )
    plano_ord = lote.PlanoLote(alvos=plano.alvos, ondas=tuple(lote.ordenar_em_ondas(plano.alvos)))
    fechamento_log: list[str] = []

    def _exec(
        alvo: lote.AlvoPromocao,
        *,
        flags: Sequence[str],
        fase: str | None = None,
        pipeline: bool = False,
    ) -> lote.ResultadoAlvo:
        del flags, fase, pipeline
        if alvo.familia == "platafirma-casa":
            return lote.ResultadoAlvo(
                alvo=alvo,
                versao_antes="aaaaaaa",
                versao_no_ar="aaaaaaa",
                exit_code=4,
                resultado="falhou",
                stderr="guarda recusou casa",
            )
        return lote.ResultadoAlvo(
            alvo=alvo,
            versao_antes="bbbbbbb",
            versao_no_ar="ccccccc",
            exit_code=0,
            resultado="promovido",
        )

    res = lote.executar_lote(
        plano_ord,
        executor_alvo=_exec,
        executor_fechamento=_FechamentoRegistrado(fechamento_log),
    )
    assert res.exit_code == 4
    assert [(r.alvo.familia, r.resultado, r.exit_code) for r in res.resultados] == [
        ("platafirma-casa", "falhou", 4),
        ("platafirma-porta", "promovido", 0),
    ]
    assert fechamento_log == ["expurgar", "reiniciar_porta:platafirma-porta:ccccccc"]


def test_compatibilidade_alvo_unico_e_pipeline_promocao(tmp_path: Path) -> None:
    """Alvo único `<familia> <sha>` mantém caminho legado; com pipeline:promocao ativo despacha por onda."""
    # Alvo único <familia> <sha> não é confundido com lote multi-alvo.
    assert lote.parece_revisao_alvo_unico("d3540379", familias_validas=FAMILIAS_BASE) is True
    assert lote.parece_revisao_alvo_unico("v0.1.0", familias_validas=FAMILIAS_BASE) is True
    assert lote.parece_revisao_alvo_unico("platafirma-porta", familias_validas=FAMILIAS_BASE) is False
    assert lote.parece_revisao_alvo_unico("nao-existe", familias_validas=FAMILIAS_BASE) is False

    env, shas = _preparar_ambiente_ops(tmp_path, ("platafirma-casa",))
    proc_unico = subprocess.run(
        [str(BIN_OPS), "promover", "platafirma-casa", shas["platafirma-casa"]],
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert proc_unico.returncode == 0, (proc_unico.stdout, proc_unico.stderr)
    assert "== release promover platafirma-casa" in proc_unico.stdout
    assert "== ops promover platafirma-casa ==" not in proc_unico.stdout

    # Modo pipeline:promocao despacha uma execução por alvo respeitando ondas (porta por último) sem fechamento manual.
    chamadas_pipeline: list[tuple[str, bool]] = []
    fechamento_log: list[str] = []

    def _exec_pipeline(
        alvo: lote.AlvoPromocao,
        *,
        flags: Sequence[str],
        fase: str | None = None,
        pipeline: bool = False,
    ) -> lote.ResultadoAlvo:
        del flags, fase
        chamadas_pipeline.append((alvo.familia, pipeline))
        return lote.ResultadoAlvo(
            alvo=alvo,
            versao_antes="1111111",
            versao_no_ar="2222222",
            exit_code=0,
            resultado="promovido",
            execucao_id=f"exec-{alvo.familia}",
        )

    plano = lote.parsear_e_validar_alvos(
        ["release:porta:2222222", "release:casa:2222222"],
        familias_validas=FAMILIAS_BASE,
    )
    plano_ord = lote.PlanoLote(alvos=plano.alvos, ondas=tuple(lote.ordenar_em_ondas(plano.alvos)))
    res_pip = lote.executar_lote(
        plano_ord,
        executor_alvo=_exec_pipeline,
        executor_fechamento=_FechamentoRegistrado(fechamento_log),
        pipeline=True,
    )
    assert res_pip.exit_code == 0
    assert chamadas_pipeline == [("platafirma-casa", True), ("platafirma-porta", True)]
    assert fechamento_log == []
    texto = lote.formatar_blocos_texto(res_pip)
    assert "execucao:  exec-platafirma-casa" in texto
    assert texto.index("exec-platafirma-casa") < texto.index("exec-platafirma-porta")
