# componente: componente:verbo-repo
"""Teste de fronteira e comportamento do verbo `dev` e da variante `repo` (#4499).

Cobre a interface declarada (`interface-de-verbo:dev`), os adaptadores reais (`AdaptadorPasses`
sobre Valkey + `escapes-do-dono.jsonl` e `AdaptadorMudancas` sobre `TransporteLeitor`/
`TransporteEscritor`), o caminho completo até a `main` (`ler`, `sincronizar`, `base`, `mesclar`),
a proteção `destino-proibido`, a projeção `familias.json` (Política 0012) e a recusa
`variante-em-escrita` em `bin/repo`.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

_DIR_TESTES = Path(__file__).resolve().parent
if str(_DIR_TESTES) not in sys.path:
    sys.path.insert(0, str(_DIR_TESTES))

import _apoio_dev
from cliente_io.escritor_tipos import (
    ErroEscrita,
    PedidoEscrita,
    RecusaEscrita,
    ResultadoEscrita,
)
from cliente_io.leitor import ContextoChamada, ErroClienteLeitor
from cliente_io.recusa import Recusa
from dev.adaptadores import (
    AdaptadorMudancas,
    AdaptadorPasses,
    ConfigAdaptadorMudancas,
    ConfigAdaptadorPasses,
)
from dev.forge import ConfigForge, Forge
from dev.portas import BuscaIndisponivel, ErroDev, MoradaSemResposta

ENV_GIT_TESTE, RAIZ = _apoio_dev.ENV_GIT_TESTE, _apoio_dev.RAIZ
SAIDA_DEP, SAIDA_INDETERMINAVEL, SAIDA_USO, TAM_SHA = (
    _apoio_dev.SAIDA_DEP,
    _apoio_dev.SAIDA_INDETERMINAVEL,
    _apoio_dev.SAIDA_USO,
    _apoio_dev.TAM_SHA,
)
DubleMudancas, DublePasses = _apoio_dev.DubleMudancas, _apoio_dev.DublePasses
criar_ambiente = _apoio_dev.criar_ambiente
criar_forge_local = _apoio_dev.criar_forge_local
erro_json, git_teste = _apoio_dev.erro_json, _apoio_dev.git_teste

DEV_BIN = RAIZ / "bin" / "dev"
REPO_BIN = RAIZ / "bin" / "repo"
_TIMEOUT_BIN_S = 30


def _rodar_bin(
    binario: Path,
    args: Sequence[str],
    *,
    env_extra: dict[str, str] | None = None,
    stdin_texto: str = "",
) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, **ENV_GIT_TESTE}
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [str(binario), *args],
        input=stdin_texto,
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=_TIMEOUT_BIN_S,
    )


class _FakeValkey:
    def __init__(self, *, falhar: bool = False) -> None:
        self.dados: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.falhar = falhar

    def gravar(self, chave: str, payload: dict[str, Any], *, ttl: int = 14400) -> None:
        self.dados[chave] = json.dumps(payload, ensure_ascii=False)
        self.ttls[chave] = ttl

    def scan_iter(self, *, match: str) -> Iterator[str]:
        if self.falhar:
            raise ConnectionError("valkey fora do ar")
        import fnmatch

        for k in list(self.dados):
            if fnmatch.fnmatchcase(k, match):
                yield k

    def ttl(self, chave: str) -> int:
        return self.ttls.get(chave, -2)

    def get(self, chave: str) -> str | None:
        if self.falhar:
            raise ConnectionError("valkey fora do ar")
        return self.dados.get(chave)


class _FakeLeitor:
    def __init__(self, *, falhar_dep: bool = False) -> None:
        self.fichas: dict[str, tuple[str, dict[str, Any]]] = {}
        self.falhar_dep = falhar_dep

    def ler(
        self,
        contexto: ContextoChamada,
        chaves: Sequence[str],
        *,
        classe: str | None = None,
        seletor: Any = None,
        pesada: bool = False,
    ) -> dict[str, Any]:
        del contexto, classe, seletor, pesada
        if self.falhar_dep:
            raise ErroClienteLeitor(Recusa(3, "morada-sem-resposta", cura="leitor indisponível"))
        chave = chaves[0]
        if chave not in self.fichas:
            raise ErroClienteLeitor(Recusa(1, "ficha-inexistente", recebido=chave))
        versao, ficha = self.fichas[chave]
        return {"versao": versao, "ficha": ficha}

    def listar(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        del args, kwargs
        return {"chaves": []}


class _FakeEscritor:
    def __init__(self, leitor: _FakeLeitor, *, falhar_dep: bool = False) -> None:
        self.leitor = leitor
        self.falhar_dep = falhar_dep
        self.chamadas: list[tuple[list[str], str]] = []

    def consultar_saude(self, timeout_s: float = 2.0) -> dict[str, Any]:
        del timeout_s
        return {"ok": True}

    def enviar_escrita(
        self,
        pedido: PedidoEscrita,
        argv: Sequence[str],
        stdin_bytes: bytes | None,
    ) -> ResultadoEscrita:
        if self.falhar_dep:
            raise RecusaEscrita(
                ErroEscrita(saida=3, codigo="escritor-indisponivel", onde="soquete", recebido="simulado")
            )
        texto = (stdin_bytes or b"").decode("utf-8")
        self.chamadas.append((list(argv), texto))
        doc = yaml.safe_load(texto)
        ficha = doc["fichas"][0]
        versao_nova = f"v{len(self.chamadas)}"
        self.leitor.fichas[ficha["chave"]] = (versao_nova, ficha)
        return ResultadoEscrita(
            chave=pedido.chave,
            classe="mudanca",
            forma=pedido.forma,
            morada="banco",
            release="teste",
            pedido=pedido.pedido,
            alterou=True,
            ja_gravado=False,
            substituiu=pedido.forma == "trocar",
            bytes=len(stdin_bytes or b""),
            versao=versao_nova,
        )


def test_fronteira_manifestos_porta_vista_e_proibicao_verificar_despachar() -> None:
    porta = yaml.safe_load((RAIZ / "registro" / "porta.yaml").read_text(encoding="utf-8"))
    assert "dev" in porta["verbos"]
    assert porta["verbos"]["dev"].get("modelo", True) is True
    assert "variante" in porta["verbos"]["repo"]["descricao"]

    vista = yaml.safe_load((RAIZ / "registro" / "vista-alcance.yaml").read_text(encoding="utf-8"))
    dev_cfg = vista["outros_verbos"]["dev"]
    assert "repo" in dev_cfg["variantes"]
    moradas = {(m["morada"], m["regime"]): set(m["classes"]) for m in dev_cfg["moradas"]}
    assert "componente" in moradas[("git", "comum")]
    assert "mudanca" in moradas[("banco", "guardada")]

    ajuda = _rodar_bin(DEV_BIN, ["--help"])
    assert ajuda.returncode == 0
    assert "dev" in ajuda.stdout

    for proibido in ("verificar", "despachar"):
        res = _rodar_bin(DEV_BIN, [proibido, "repositorio:platafirma-demo"])
        assert res.returncode == SAIDA_USO
        assert erro_json(res.stderr)["codigo"] in ("ato-nao-aceito", "ato-desconhecido")


def test_forge_le_projecao_familias_e_recusa_versao_desconhecida(tmp_path: Path) -> None:
    fam_ok = tmp_path / "familias-v1.json"
    fam_ok.write_text(
        json.dumps(
            {
                "procedencia": {"versao_formato": 1},
                "familias": {"platafirma-demo": {"url": "https://example.invalid/demo.git"}},
            }
        ),
        encoding="utf-8",
    )
    forge = Forge(ConfigForge(familias_path=fam_ok))
    assert forge.url_repositorio("platafirma-demo") == "https://example.invalid/demo.git"

    fam_v9 = tmp_path / "familias-v9.json"
    fam_v9.write_text(
        json.dumps({"procedencia": {"versao_formato": 9}, "familias": {}}),
        encoding="utf-8",
    )
    with pytest.raises(ErroDev) as exc_v:
        Forge(ConfigForge(familias_path=fam_v9))
    assert exc_v.value.saida == SAIDA_INDETERMINAVEL


def test_adaptador_passes_valkey_catraca_escape_e_fail_closed(tmp_path: Path) -> None:
    sha = "a" * TAM_SHA
    valkey = _FakeValkey()
    env = {"PF_SUJEITO": "engenharia"}
    escape_arq = tmp_path / "escapes-do-dono.jsonl"
    adp = AdaptadorPasses(ConfigAdaptadorPasses(env=env, cliente_valkey=valkey, caminho_escape=escape_arq))

    assert adp.passe("admissao", "platafirma-demo", sha).resultado == "ausente"

    valkey.gravar(
        f"engenharia:veredito:repositorio:platafirma-demo@{sha}|servico:lint@1|gabarito:admissao@1|casa",
        {"resultado": "sim", "constatacao": "conforme"},
    )
    assert adp.passe("admissao", "platafirma-demo", sha).aprovado() is True

    valkey.gravar(
        f"engenharia:veredito:repositorio:platafirma-demo@{sha}|servico:executor@1|teste:demo@1|casa",
        {"resultado": "nao-sei", "marca_catraca": {"itens": ["t1"], "data_fim": "2099-12-31"}},
    )
    passe_sinc = adp.passe("sincronizacao", "platafirma-demo", sha)
    assert passe_sinc.resultado == "nao-sei-na-catraca"
    assert passe_sinc.aprovado() is True

    # Chave expirada (TTL -2) volta ausente
    chave_sub = f"engenharia:veredito:repositorio:platafirma-demo@{sha}|servico:suite@1|gabarito:subida@1|casa"
    valkey.gravar(chave_sub, {"resultado": "sim"}, ttl=-2)
    assert adp.passe("subida", "platafirma-demo", sha).resultado == "ausente"

    # Escape do dono libera a guarda sem converter em sim
    escape_arq.write_text(
        json.dumps(
            {
                "evento": "escape-do-dono",
                "guarda": "subida",
                "quadrupla": f"repositorio:platafirma-demo@{sha}|servico:suite@1|gabarito:subida@1|casa",
                "motivo": "urgencia do dono",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    passe_esc = adp.passe("subida", "platafirma-demo", sha)
    assert passe_esc.resultado == "escape"
    assert passe_esc.aprovado() is True

    # Valkey fora do ar falha fechado (exit 3 -> BuscaIndisponivel)
    adp_fora = AdaptadorPasses(
        ConfigAdaptadorPasses(
            env=env,
            cliente_valkey=_FakeValkey(falhar=True),
            caminho_escape=tmp_path / "sem-escape.jsonl",
        )
    )
    with pytest.raises(BuscaIndisponivel):
        adp_fora.passe("admissao", "platafirma-demo", sha)


def test_adaptador_mudancas_criar_trocar_idempotente_e_fail_closed() -> None:
    leitor = _FakeLeitor()
    escritor = _FakeEscritor(leitor)
    adp = AdaptadorMudancas(
        ConfigAdaptadorMudancas(
            env={"PF_CADEIRA": "engenharia", "PF_SUJEITO": "engenharia"},
            leitor=leitor,
            escritor=escritor,
        )
    )
    assert adp.estado("platafirma-demo", "4499") is None
    assert adp.transitar("platafirma-demo", "4499", None, "escrita") == "escrita"
    assert escritor.chamadas[0][0][0] == "criar"

    # Repetição no mesmo estado é idempotente sem chamada extra
    assert adp.transitar("platafirma-demo", "4499", "escrita", "escrita") == "escrita"
    assert len(escritor.chamadas) == 1

    assert adp.transitar("platafirma-demo", "4499", "escrita", "julgada") == "julgada"
    assert escritor.chamadas[1][0][0] == "trocar"
    assert adp.estado("platafirma-demo", "4499") == "julgada"

    adp_fora = AdaptadorMudancas(
        ConfigAdaptadorMudancas(leitor=_FakeLeitor(falhar_dep=True), escritor=escritor)
    )
    with pytest.raises(MoradaSemResposta):
        adp_fora.estado("platafirma-demo", "4499")


def _preparar_bancada_com_commit(
    tmp_path: Path,
) -> tuple[Path, Path, Path, DubleMudancas, DublePasses, Any, str]:
    bare, semente, _ = criar_forge_local(tmp_path)
    mud = DubleMudancas()
    passes = DublePasses()
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)}, mudancas=mud, passes=passes)
    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "engenharia" / "4499"
    (wt / "feat.py").write_text("x = 1\n", encoding="utf-8")
    rc, out_c, err = amb.rodar(["commitar", "bancada", "platafirma-demo", "4499", "feat.py"], stdin_texto="feat: x")
    assert rc == 0, err
    return bare, semente, wt, mud, passes, amb, out_c.splitlines()[0]


def test_caminho_ler_sincronizar_e_base(tmp_path: Path) -> None:
    _, semente, _, mud, passes, amb, sha_ramo = _preparar_bancada_com_commit(tmp_path)

    # ler bancada devolve sha na 1ª linha sem mutação
    hist_antes = list(mud.historico)
    rc, out_ler, err = amb.rodar(["ler", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    assert out_ler.splitlines()[0] == sha_ramo
    assert mud.historico == hist_antes

    # sincronizar sem passe da admissão sai 2 com veredito-ausente
    rc, _, err = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4499"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "veredito-ausente"

    # sincronizar sobre julgada volta a escrita e refaz commits sobre a main
    mud.estados[("platafirma-demo", "4499")] = "julgada"
    passes.definir("admissao", sha_ramo, "sim")
    rc, out_s, err = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    sha_cand = out_s.splitlines()[0]
    assert mud.estado("platafirma-demo", "4499") == "escrita"

    # base com main avançada sai 2 main-andou sem gravar transição
    (semente / "OUTRO.md").write_text("main andou\n", encoding="utf-8")
    git_teste(semente, "add", "OUTRO.md")
    git_teste(semente, "commit", "-m", "main: outro")
    git_teste(semente, "push", "origin", "main")
    passes.definir("sincronizacao", sha_cand, "sim")
    rc, _, err = amb.rodar(["base", "bancada", "platafirma-demo", "4499"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "main-andou"
    assert mud.estado("platafirma-demo", "4499") == "escrita"

    # resincroniza sobre a nova main e confirma base -> julgada
    passes.definir("admissao", sha_cand, "sim")
    rc, out_s2, err = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    sha_cand2 = out_s2.splitlines()[0]
    passes.definir("sincronizacao", sha_cand2, "sim")
    rc, out_b, err = amb.rodar(["base", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    assert out_b.splitlines()[0] == sha_cand2
    assert mud.estado("platafirma-demo", "4499") == "julgada"


def test_caminho_mesclar_e_destino_proibido(tmp_path: Path) -> None:
    bare, _, wt, mud, passes, amb, sha_ramo = _preparar_bancada_com_commit(tmp_path)

    passes.definir("admissao", sha_ramo, "sim")
    rc, out_s, err = amb.rodar(["sincronizar", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    sha_cand = out_s.splitlines()[0]
    passes.definir("sincronizacao", sha_cand, "sim")
    assert amb.rodar(["base", "bancada", "platafirma-demo", "4499"])[0] == 0

    # mesclar à mão sem sim da subida sai 2 e NÃO empurra para a main
    main_antes = git_teste(bare, "rev-parse", "refs/heads/main")
    rc, _, err = amb.rodar(["mesclar", "bancada", "platafirma-demo", "4499"])
    assert rc == SAIDA_USO
    assert erro_json(err)["codigo"] == "veredito-ausente"
    assert git_teste(bare, "rev-parse", "refs/heads/main") == main_antes

    # push/rebase com destino na main saem 2 destino-proibido
    for args_proib in (
        ["empurrar", "bancada", "platafirma-demo", "4499", "main"],
        ["git", "bancada", "platafirma-demo", "4499", "push", "origin", "HEAD:refs/heads/main"],
        ["git", "bancada", "platafirma-demo", "4499", "rebase", "engenharia/4499", "main"],
    ):
        rc, _, err = amb.rodar(args_proib)
        assert rc == SAIDA_USO, args_proib
        assert erro_json(err)["codigo"] == "destino-proibido", args_proib

    # mesclar com os dois passes empurra em avanço direto, grava juntada e remove bancada
    passes.definir("subida", sha_cand, "sim")
    rc, out_m, err = amb.rodar(["mesclar", "bancada", "platafirma-demo", "4499"])
    assert rc == 0, err
    assert out_m.splitlines()[0] == sha_cand
    assert git_teste(bare, "rev-parse", "refs/heads/main") == sha_cand
    assert mud.estado("platafirma-demo", "4499") == "juntada"
    assert not wt.exists()


def test_repo_variante_recusa_escrita_com_proximo_e_executa_leitura_com_aviso(tmp_path: Path) -> None:
    bare, _, _ = criar_forge_local(tmp_path)
    amb = criar_ambiente(tmp_path, {"platafirma-demo": str(bare)})
    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "4499"])[0] == 0

    env_repo = {
        "PLATAFIRMA_BANCADA": str(amb.bancada_dir),
        "PF_CADEIRA": "engenharia",
        "HOME": str(tmp_path),
    }

    casos_escrita = [
        (["abrir", "platafirma-demo", "4499"], "dev abrir bancada platafirma-demo 4499"),
        (["abrir", "platafirma-casa"], "dev abrir bancada platafirma-casa"),
        (["commitar", "platafirma-demo@4499", "-m", "x"], "dev commitar bancada platafirma-demo 4499"),
        (
            ["sincronizar", "platafirma-demo@4499"],
            "ops despachar pipeline esteira --param repositorio=platafirma-demo --param card=4499",
        ),
        (["sincronizar", "platafirma-casa"], "dev empurrar bancada platafirma-casa"),
        (["empurrar", "platafirma-casa"], "dev empurrar bancada platafirma-casa"),
        (["empurrar", "platafirma-demo@4499"], "dev empurrar bancada platafirma-demo 4499"),
        (["pr-merge", "platafirma-demo@4499", "7"], "dev mesclar bancada platafirma-demo 4499"),
        (["pr-fechar", "platafirma-demo@4499", "7"], "dev descartar bancada platafirma-demo 4499"),
        (["gravar", "componente", "platafirma-demo@4499:README.md"], "dev gravar bancada"),
        (["git", "platafirma-demo@4499", "status"], "dev git bancada platafirma-demo 4499 status"),
    ]
    for argv, proximo_esperado in casos_escrita:
        res = _rodar_bin(REPO_BIN, argv, env_extra=env_repo)
        assert res.returncode == SAIDA_USO, (argv, res.stderr)
        erro = erro_json(res.stderr)
        assert erro["codigo"] == "variante-em-escrita", argv
        assert proximo_esperado in erro["proximo"], (argv, erro["proximo"])

    # Leitura executa normalmente e emite aviso do sucessor em stderr
    res_est = _rodar_bin(REPO_BIN, ["estado", "platafirma-demo@4499"], env_extra=env_repo)
    assert res_est.returncode == 0, res_est.stderr
    assert "engenharia/4499" in res_est.stdout
    assert "variante de dev" in res_est.stderr

    res_ler = _rodar_bin(REPO_BIN, ["ler", "platafirma-demo@4499", "README.md", "--linhas", "1-1"], env_extra=env_repo)
    assert res_ler.returncode == 0, res_ler.stderr
    assert "# platafirma-demo" in res_ler.stdout
    assert "variante de dev" in res_ler.stderr

    # Sem bancada declarada, falha de dependência (exit 3) na leitura
    res_sem = _rodar_bin(
        REPO_BIN,
        ["estado"],
        env_extra={"PLATAFIRMA_BANCADA": "", "PLATAFIRMA_ARQUIVO_BANCADA": str(tmp_path / "ausente")},
    )
    assert res_sem.returncode == SAIDA_DEP


def test_dt1543_dev_gravar_na_bancada_grava_local_sem_chamar_escritor(tmp_path: Path, monkeypatch) -> None:
    """Política 0007 (DT #1543): escrita na bancada git fica dentro do sandbox claudinho."""
    from dev import bancada as mod_bancada

    from dataclasses import replace

    bare, _, _ = criar_forge_local(tmp_path)
    amb = replace(criar_ambiente(tmp_path, {"platafirma-demo": str(bare)}), usar_escritor=True)
    assert amb.rodar(["abrir", "bancada", "platafirma-demo", "1543"])[0] == 0

    def _proibido(*_a, **_k):
        raise AssertionError("dev gravar em bancada git não deve chamar o daemon escritor")

    monkeypatch.setattr(mod_bancada, "executar_ato_escrever", _proibido)
    rc, out, err = amb.rodar(
        ["gravar", "bancada", "platafirma-demo", "1543", "novo.txt"],
        stdin_texto="dentro do sandbox\n",
    )
    assert rc == 0, err
    assert out.strip()
    wt = amb.bancada_dir / "wt" / "platafirma-demo" / "engenharia" / "1543"
    assert (wt / "novo.txt").read_text(encoding="utf-8") == "dentro do sandbox\n"
