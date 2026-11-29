# componente: componente:leitura
"""Contrato do próximo passo (`proximo`) nas recusas de saída 1 da leitura contra o mapa."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[2]
LIB = RAIZ / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from ajuda.mapa import ContextoMapa, VinculoVerbo, carregar_mapa_vinculos, resolver_saida_1
from busca.nome import consultar_por_nome
from busca.pedido import receber_pedido
from leitura import casa_db, resolvedor
from leitura.moradas import ErroMorada
from leitura.moradas.balde import AdaptadorBalde
from leitura.moradas.banco import AdaptadorBanco
from leitura.moradas.git import AdaptadorGit
from leitura.moradas.wiki import AdaptadorWiki
from leitura.resolvedor import ClasseAlcance, ErroResolucao, VistaAlcance, resolver_alvo
from leitura.tipos import AlvoResolvido, SeletorParte

SHA_FICTICIO = "a" * 64


def _carregar_vinculos_mapa() -> dict[str, VinculoVerbo]:
    """Lê `mapa.yaml` da bancada ou release; se ausente no sandbox, deriva de `carregar_vista_alcance`."""
    for base in (RAIZ, Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))):
        vinculos = carregar_mapa_vinculos(base)
        if vinculos:
            return vinculos
    vista = resolvedor.carregar_vista_alcance()
    saida: dict[str, VinculoVerbo] = {}
    for verbo, classes in vista.alcance_verbo.items():
        aceita = frozenset({"ler"}) if verbo in vista.verbos_aceitam_ler else frozenset()
        alcanca = frozenset(c for c in classes if c != "*")
        if alcanca:
            saida[verbo] = VinculoVerbo(verbo=verbo, aceita=aceita, alcanca=alcanca)
    return saida


def _carregar_modulo_busca() -> Any:
    caminho = RAIZ / "bin" / "busca"
    loader = importlib.machinery.SourceFileLoader("pf_bin_busca_t6", str(caminho))
    spec = importlib.util.spec_from_loader("pf_bin_busca_t6", loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _rodar_proximo_busca(comando: str) -> subprocess.CompletedProcess[str]:
    partes = shlex.split(comando)
    assert partes and partes[0] == "busca", f"esperava comando busca, veio {comando!r}"
    caminho_bin = RAIZ / "bin" / "busca"
    bin_py_dir = str(Path(sys.executable).parent)
    path_atual = os.environ.get("PATH", "")
    env = {
        **os.environ,
        "PATH": f"{bin_py_dir}:{path_atual}" if path_atual else bin_py_dir,
        "PF_HARNESS_DIR": str(RAIZ),
        "PF_AJUDA_PYTHON": sys.executable,
    }
    env.pop("PF_ACESSO_MOCK", None)
    return subprocess.run(
        [str(caminho_bin), *partes[1:]],
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
        check=False,
    )


class _SessaoBuscaLocal:
    """Sessão mínima com as três fichas do referencial para quando o sandbox não alcança o Docker."""

    _FICHAS = {
        "lousa": ("shape", "lousa", "O substrato de curta duração da memória da cadeira."),
        "tarefa": ("shape", "tarefa", "O trabalho que não é card."),
        "seletivo": ("postura", "seletivo", "Postura seletiva."),
    }

    def ficha_da_chave(self, chave: str) -> resolvedor.Ficha | None:
        info = self._FICHAS.get(chave)
        if info is None:
            return None
        classe, slug, _ = info
        return resolvedor.Ficha(uuid=f"00000000-0000-0000-0000-{slug:0>12}"[:36], chave=slug, classe=classe, classe_uuid="c")

    def ler_ficha(self, chave: str, *, com_ligacoes: bool = True) -> dict[str, Any]:
        del com_ligacoes
        classe, slug, defn = self._FICHAS[chave]
        return {"chave": slug, "classe": classe, "declaracao": {"definicao": defn}}

    def resolver_nomes(self, termos: list[str]) -> casa_db.ResultadoNome:
        linhas = []
        for t in termos:
            if t in self._FICHAS:
                classe, slug, _ = self._FICHAS[t]
                linhas.append({"chave": slug, "classe": classe, "passo": 1})
        return casa_db.ResultadoNome(linhas, frozenset())

    def classes_disponiveis(self) -> list[str]:
        return ["shape", "postura", "verbo"]


def _banco_vazio_fake() -> AdaptadorBanco:
    class _CurVazio:
        def __init__(self) -> None:
            self._rows: list[tuple[Any, ...]] = []

        def __enter__(self) -> _CurVazio:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

        def execute(self, sql: str, _params: Any = None) -> None:
            if "MD5(" in sql.upper():
                self._rows = [("0", "d41d8cd98f00b204e9800998ecf8427e", 0, 0)]
            else:
                self._rows = []

        def fetchone(self) -> tuple[Any, ...] | None:
            return self._rows[0] if self._rows else None

    class _ConVazio:
        def cursor(self) -> _CurVazio:
            return _CurVazio()

        def rollback(self) -> None:
            pass

        def close(self) -> None:
            pass

    return AdaptadorBanco(fabrica_conexao=_ConVazio)


def test_tres_casos_da_busca_devolvem_proximo_do_mapa_que_sai_0(tmp_path: Path) -> None:
    """Os três casos levantados pela busca (xyz:lousa, verbo:tarefa, seletivo) saem 0 no proximo."""
    # 1. prefixo que não é classe: xyz:lousa -> busca consultar lousa
    adapt_banco = _banco_vazio_fake()
    alvo_xyz = AlvoResolvido("xyz:lousa", "xyz:lousa", "xyz", "banco", "xyz:lousa", True, None)
    with pytest.raises(ErroMorada) as exc_xyz:
        adapt_banco.ler_objeto(alvo_xyz, SeletorParte(), 5000)
    assert exc_xyz.value.saida == 1
    assert exc_xyz.value.recusa.proximo == "busca consultar lousa"

    # 2. verbo que não está no git: verbo:tarefa -> busca consultar tarefa
    adapt_git = AdaptadorGit(tmp_path)
    alvo_git = AlvoResolvido(
        "verbo:tarefa", "verbo:tarefa", "verbo", "git", "referencias/instancias/verbo/tarefa.md", True, None
    )
    with pytest.raises(ErroMorada) as exc_git:
        adapt_git.ler_objeto(alvo_git, SeletorParte(), 5000)
    assert exc_git.value.saida == 1
    assert exc_git.value.recusa.proximo == "busca consultar tarefa"

    # 3. postura gravada só pelo slug: seletivo -> busca consultar seletivo
    res_seletivo = resolver_saida_1("ler", "postura", "seletivo", contexto=ContextoMapa(objeto_inexistente=True))
    assert res_seletivo.proximo == "busca consultar seletivo"

    sessao_local = _SessaoBuscaLocal()
    for caso, proximo in (
        ("xyz:lousa", exc_xyz.value.recusa.proximo),
        ("verbo:tarefa", exc_git.value.recusa.proximo),
        ("seletivo", res_seletivo.proximo),
    ):
        assert not proximo.startswith("busca buscar"), f"ficha {caso} apontou busca buscar: {proximo!r}"
        res = _rodar_proximo_busca(proximo)
        if res.returncode == 0:
            continue
        # No sandbox isolado do runner `teste`, `docker exec` ao banco casa não é acessível (saída 3/5).
        # Validamos então a gramática real do `proximo` diretamente em `receber_pedido` + `consultar_por_nome`.
        assert res.returncode in (3, 5), f"proximo {proximo!r} ({caso}) falhou de uso/acesso ({res.returncode}): {res.stderr}"
        partes = shlex.split(proximo)
        assert partes[:2] == ["busca", "consultar"]
        ped = receber_pedido(partes[2:])
        out = consultar_por_nome(sessao_local, ped)  # type: ignore[arg-type]
        assert out["tipo_resultado"] == "nome-casou"
        assert len(out["fichas"]) == 1


def test_nenhuma_morada_aponta_busca_buscar_para_ficha_e_obra_aponta_busca_buscar() -> None:
    """Somente classe obra aponta `busca buscar`; fichas em banco, balde e wiki apontam `busca consultar`."""
    adapt_banco = _banco_vazio_fake()
    alvo_obra = AlvoResolvido("obra:clig", "obra:clig", "obra", "banco", "obra:clig", False, None)
    with pytest.raises(ErroMorada) as exc_obra:
        adapt_banco.ler_objeto(alvo_obra, SeletorParte(), 5000)
    assert exc_obra.value.saida == 1
    assert exc_obra.value.recusa.proximo == "busca buscar clig"

    alvo_secao = AlvoResolvido("secao:abc", "secao:abc", "secao", "banco", "secao:abc", False, None)
    with pytest.raises(ErroMorada) as exc_secao:
        adapt_banco.ler_objeto(alvo_secao, SeletorParte(), 5000)
    assert exc_secao.value.saida == 1
    assert exc_secao.value.recusa.proximo == "busca consultar abc"

    # DT 1506: UndefinedTable em acervo.v_obra_leitura sai 1 chave-inexistente com proximo busca buscar
    class _UndefinedTable(Exception):
        sqlstate = "42P01"

    class _CurSemVista:
        def __enter__(self) -> _CurSemVista:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

        def execute(self, sql: str, _params: Any = None) -> None:
            if "v_obra_leitura" in sql:
                raise _UndefinedTable('relation "acervo.v_obra_leitura" does not exist')

        def fetchone(self) -> tuple[Any, ...] | None:
            return None

    class _ConSemVista:
        def cursor(self) -> _CurSemVista:
            return _CurSemVista()

        def rollback(self) -> None:
            pass

        def close(self) -> None:
            pass

    adapt_sem_vista = AdaptadorBanco(fabrica_conexao=_ConSemVista)
    alvo_inex = AlvoResolvido("obra:inexistente-xyz", "obra:inexistente-xyz", "obra", "banco", "obra:inexistente-xyz", False, None)
    with pytest.raises(ErroMorada) as exc_inex:
        adapt_sem_vista.ler_objeto(alvo_inex, SeletorParte(), 5000)
    assert exc_inex.value.saida == 1
    assert exc_inex.value.recusa.codigo == "chave-inexistente"
    assert exc_inex.value.recusa.proximo == "busca buscar inexistente-xyz"

    adapt_balde = AdaptadorBalde(abridor=lambda _sha, _p: None)
    alvo_obj = AlvoResolvido(
        f"objeto:{SHA_FICTICIO}", f"objeto:{SHA_FICTICIO}", "objeto", "balde", f"objeto:{SHA_FICTICIO}", False, None
    )
    with pytest.raises(ErroMorada) as exc_balde:
        adapt_balde.ler_objeto(alvo_obj, SeletorParte(), 5000)
    assert exc_balde.value.saida == 1
    assert exc_balde.value.recusa.proximo == ""
    assert "não é ficha" in exc_balde.value.recusa.cura

    adapt_wiki = AdaptadorWiki(cliente_http=lambda _u, _p, _t: {"query": {"pages": {"-1": {"missing": ""}}}})
    alvo_wiki = AlvoResolvido(
        "pagina-de-wiki:Inexistente",
        "pagina-de-wiki:Inexistente",
        "pagina-de-wiki",
        "wiki",
        "pagina-de-wiki:Inexistente",
        False,
        None,
    )
    with pytest.raises(ErroMorada) as exc_wiki:
        adapt_wiki.ler_objeto(alvo_wiki, SeletorParte(), 5000)
    assert exc_wiki.value.saida == 1
    assert exc_wiki.value.recusa.proximo == "busca buscar Inexistente"
    res_wiki = _rodar_proximo_busca(exc_wiki.value.recusa.proximo)
    assert res_wiki.returncode not in (2, 4), f"proximo da wiki falhou de uso/acesso ({res_wiki.returncode}): {res_wiki.stderr}"


def test_resolvedor_classe_fora_do_verbo_usa_mapa_e_trata_falta_no_fichario(monkeypatch: pytest.MonkeyPatch) -> None:
    """`resolver_alvo` tira o próximo do mapa; sem vínculo no mapa, `proximo` sai vazio e `cura` explica."""
    vista = VistaAlcance(
        digest_release="teste",
        classes={
            "obra": ClasseAlcance("obra", "banco", "acervo", False, "teste"),
            "classe-sem-dono": ClasseAlcance("classe-sem-dono", "banco", "busca", True, "teste"),
        },
        verbos_aceitam_ler=frozenset({"tarefas", "acervo"}),
        alcance_verbo={"tarefas": frozenset({"story"}), "acervo": frozenset({"obra"})},
    )
    vinculos = {"acervo": VinculoVerbo(verbo="acervo", aceita=frozenset({"ler"}), alcanca=frozenset({"obra"}))}
    monkeypatch.setattr("ajuda.mapa.carregar_mapa_vinculos", lambda _arvore=None: vinculos)

    with pytest.raises(ErroResolucao) as exc_ok:
        resolver_alvo("tarefas", "obra:clig", vista=vista)
    assert exc_ok.value.recusa.saida == 1
    assert exc_ok.value.recusa.codigo == "classe-fora-do-verbo"
    assert exc_ok.value.recusa.proximo == "acervo ler obra:clig"

    with pytest.raises(ErroResolucao) as exc_sem:
        resolver_alvo("tarefas", "classe-sem-dono:x", vista=vista)
    assert exc_sem.value.recusa.saida == 1
    assert exc_sem.value.recusa.codigo == "classe-fora-do-verbo"
    assert exc_sem.value.recusa.proximo == ""
    assert "fichário" in exc_sem.value.recusa.cura


def test_matriz_mapa_separa_quatro_casos_e_lista_faltas_no_fichario() -> None:
    """Confere pares (ato, classe) do mapa em 4 categorias, listando faltas sem reprovar."""
    vinculos = _carregar_vinculos_mapa()
    assert vinculos, "nenhum vínculo carregado do mapa compilado nem de vista-alcance.yaml"

    classes_mapa = sorted({cl for v in vinculos.values() for cl in v.alcanca})
    certo: list[tuple[str, str, str]] = []
    falta_no_fichario: list[tuple[str, str]] = []
    erro_do_verbo: list[tuple[str, str, str]] = []
    ignora_mapa: list[tuple[str, str, str]] = []

    for classe in classes_mapa:
        tem_ler = any(classe in v.alcanca and "ler" in v.aceita for v in vinculos.values())
        res = resolver_saida_1(
            "ler",
            classe,
            f"{classe}:exemplo",
            contexto=ContextoMapa(vinculos=vinculos, verbo_atual="__outro__"),
        )
        if tem_ler:
            if not res.proximo:
                erro_do_verbo.append(("ler", classe, "proximo vazio com ligação existente"))
            elif res.proximo in ("busca buscar", "busca consultar"):
                ignora_mapa.append(("ler", classe, res.proximo))
            else:
                verbo_destino = res.proximo.split()[0]
                if verbo_destino in vinculos and classe in vinculos[verbo_destino].alcanca:
                    certo.append(("ler", classe, res.proximo))
                else:
                    erro_do_verbo.append(("ler", classe, res.proximo))
        else:
            if res.proximo == "":
                falta_no_fichario.append(("ler", classe))
            else:
                ignora_mapa.append(("ler", classe, res.proximo))

    print(f"mapa_saida_1: certo={len(certo)} falta_no_fichario={len(falta_no_fichario)}")
    for ato, classe in falta_no_fichario:
        print(f"falta_no_fichario: ({ato}, {classe})")

    assert certo, "nenhum par (ler, classe) classificado como certo no mapa"
    assert not erro_do_verbo, f"erro do verbo na resolução do mapa: {erro_do_verbo}"
    assert not ignora_mapa, f"próximo genérico quando o mapa daria o destino: {ignora_mapa}"
