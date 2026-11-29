# sobre: componente:verbo-lint
"""test_esteira_admissao — predicados AD1 a AD6 do gabarito da admissão (card #4503)."""
from __future__ import annotations

import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

HARNESS_ROOT = Path(__file__).resolve().parents[1]
if str(HARNESS_ROOT / "bin") not in sys.path:
    sys.path.insert(0, str(HARNESS_ROOT / "bin"))

from _lint.esteira import ContextoGuarda, FonteIndisponivel, julgar_esteira
from _lint.esteira_admissao import PREDICADOS_ADMISSAO
from _lint.lista import parse_lista

_GABARITO_ADMISSAO = """\
# Gabarito da admissão

Entidade: gabarito
Rev: 1

## Critérios

| # | alvo | o que confere | fonte | detector | severidade | cura |
|---|---|---|---|---|---|---|
| AD1 | card | card fora de execução | caminho | `predicado CARD_FORA_DE_EXECUCAO` | bloqueante | Mova para em-execucao. |
| AD2 | commits | commit sem card | SPC | `predicado COMMIT_SEM_CARD` | bloqueante | Cite #card. |
| AD3 | teste | arquivo sem ficha | teste | `predicado TESTE_SEM_FICHA` | bloqueante | Declare vínculo. |
| AD4 | teste | vínculo inválido | teste | `predicado TESTE_VINCULO_INVALIDO` | bloqueante | Corrija vínculo. |
| AD5 | ficha | ficha sem arquivo | teste | `predicado FICHA_SEM_ARQUIVO_COLETADO` | bloqueante | Restaure arquivo. |
| AD6 | teste | teste silenciado calado | WELC | `predicado TESTE_SILENCIADO_CALADO` | bloqueante | Remova supressão. |

## Cláusula da catraca

- **Escopo:** vale apenas no item `AD3` para arquivo de teste legado que já estava na `main` e não foi criado nem modificado pelo diff do ramo.
- **Marca no veredito e data de fim:** antes de `2026-12-31`, devolve `nao-sei` com marca da catraca.
"""


class GitLocalFixture:
    """Leitor git sobre repositório temporário em `tmp_path`."""

    def __init__(self, raiz: Path) -> None:
        self._raiz = raiz

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=self._raiz,
            capture_output=True,
            text=True,
            check=False,
        )

    def e_ancestral(self, sha: str, ref: str) -> bool:
        return self._git("merge-base", "--is-ancestor", sha, ref).returncode == 0

    def arquivos_alterados(self, base: str, alvo: str) -> Sequence[str]:
        proc = self._git("diff", "--name-only", f"{base}..{alvo}")
        if proc.returncode != 0:
            raise FonteIndisponivel(proc.stderr)
        return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]

    def mensagens(self, base: str, alvo: str) -> Sequence[tuple[str, str]]:
        proc = self._git("log", "--format=%H%x1f%B%x1e", f"{base}..{alvo}")
        if proc.returncode != 0:
            raise FonteIndisponivel(proc.stderr)
        saida: list[tuple[str, str]] = []
        for reg in proc.stdout.split("\x1e"):
            reg = reg.strip()
            if not reg or "\x1f" not in reg:
                continue
            sha_c, msg = reg.split("\x1f", 1)
            saida.append((sha_c.strip(), msg.strip()))
        return saida

    def conteudo(self, ref: str, caminho: str) -> str | None:
        proc = self._git("show", f"{ref}:{caminho}")
        return proc.stdout if proc.returncode == 0 else None


class DubleFichario:
    def __init__(
        self,
        fichas: dict[str, Mapping[str, Any]] | None = None,
        testes: Sequence[Mapping[str, Any]] = (),
        *,
        falhar: bool = False,
    ) -> None:
        self._fichas = dict(fichas or {})
        self._testes = list(testes)
        self._falhar = falhar

    def ficha(self, chave: str) -> Mapping[str, Any] | None:
        if self._falhar:
            raise FonteIndisponivel("fichário fora")
        return self._fichas.get(chave)

    def fichas_de_teste(self, _repositorio: str | None = None) -> Sequence[Mapping[str, Any]]:
        if self._falhar:
            raise FonteIndisponivel("fichário fora")
        return list(self._testes)

    def vereditos(self, _familia: str, _sha: str) -> Sequence[Mapping[str, Any]]:
        return ()

    def decisoes_do_dono(self, _familia: str, _sha: str) -> Sequence[Mapping[str, Any]]:
        return ()


class DubleRastreador:
    def __init__(
        self,
        estados: dict[str, str] | None = None,
        textos: dict[str, str] | None = None,
        *,
        falhar: bool = False,
    ) -> None:
        self._estados = dict(estados or {})
        self._textos = dict(textos or {})
        self._falhar = falhar

    def estado(self, card: str) -> str | None:
        if self._falhar:
            raise FonteIndisponivel("rastreador fora")
        return self._estados.get(card)

    def texto_do_card(self, card: str) -> str | None:
        if self._falhar:
            raise FonteIndisponivel("rastreador fora")
        return self._textos.get(card, "")


def _iniciar_repo(tmp_path: Path, arquivos_main: dict[str, str]) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "t@local"],
        ["git", "config", "user.name", "T"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    for rel, conteudo in arquivos_main.items():
        arq = repo / rel
        arq.parent.mkdir(parents=True, exist_ok=True)
        arq.write_text(conteudo, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=repo, check=True, capture_output=True)
    sha_main = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    return repo, sha_main


def _commitar(repo: Path, arquivos: dict[str, str], msg: str) -> str:
    for rel, conteudo in arquivos.items():
        arq = repo / rel
        arq.parent.mkdir(parents=True, exist_ok=True)
        arq.write_text(conteudo, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=repo, check=True, capture_output=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()


def _julgar(
    repo: Path,
    sha_main: str,
    sha: str,
    *,
    fichario: DubleFichario,
    rastreador: DubleRastreador,
    hoje: date = date(2026, 12, 30),
    card: str = "4503",
) -> Any:
    lista = parse_lista(_GABARITO_ADMISSAO)
    ctx = ContextoGuarda(
        familia="platafirma-harness",
        hoje=hoje,
        card=card,
        sha=sha,
        sha_main=sha_main,
        raiz=repo,
        fichario=fichario,
        rastreador=rastreador,
        git=GitLocalFixture(repo),
    )
    return julgar_esteira(lista, ctx, PREDICADOS_ADMISSAO)


def test_admissao_conforme_sem_achados(tmp_path: Path) -> None:
    repo, sha_main = _iniciar_repo(
        tmp_path,
        {"testes/test_ok.py": "# sobre: componente:alfa\ndef test_ok():\n    assert 1 == 1\n"},
    )
    sha = _commitar(
        repo,
        {"testes/test_ok.py": "# sobre: componente:alfa\ndef test_ok():\n    assert 1 + 1 == 2\n"},
        "#4503: atualiza teste",
    )
    fichario = DubleFichario(
        fichas={"componente:alfa": {"chave": "componente:alfa"}},
        testes=[{"chave": "teste:alfa", "arquivo": "testes/test_ok.py"}],
    )
    res = _julgar(repo, sha_main, sha, fichario=fichario, rastreador=DubleRastreador({"4503": "em-execucao"}))
    assert res.apontamentos == ()
    assert res.nao_julgados == ()
    assert res.inconclusivo is False


def test_ad1_card_fora_de_execucao_barra(tmp_path: Path) -> None:
    repo, sha_main = _iniciar_repo(tmp_path, {"README.md": "ok\n"})
    sha = _commitar(repo, {"README.md": "novo\n"}, "#4503: muda doc")
    res = _julgar(repo, sha_main, sha, fichario=DubleFichario(), rastreador=DubleRastreador({"4503": "priorizada"}))
    assert any(a.id == "AD1" and a.severidade == "bloqueante" for a in res.apontamentos)


def test_ad2_commit_sem_card_barra(tmp_path: Path) -> None:
    repo, sha_main = _iniciar_repo(tmp_path, {"README.md": "ok\n"})
    sha = _commitar(repo, {"README.md": "novo\n"}, "muda sem citar card")
    res = _julgar(repo, sha_main, sha, fichario=DubleFichario(), rastreador=DubleRastreador({"4503": "em-execucao"}))
    assert any(a.id == "AD2" and a.severidade == "bloqueante" for a in res.apontamentos)


def test_ad3_arquivo_novo_sem_cabecalho_barra_fora_da_catraca(tmp_path: Path) -> None:
    repo, sha_main = _iniciar_repo(tmp_path, {"README.md": "ok\n"})
    sha = _commitar(repo, {"testes/test_novo.py": "def test_x():\n    assert True\n"}, "#4503: adiciona teste")
    res = _julgar(repo, sha_main, sha, fichario=DubleFichario(), rastreador=DubleRastreador({"4503": "em-execucao"}))
    assert any(a.id == "AD3" and a.severidade == "bloqueante" for a in res.apontamentos)
    assert res.marca_catraca is False


def test_ad3_arquivo_legado_nao_tocado_entra_na_catraca(tmp_path: Path) -> None:
    repo, sha_main = _iniciar_repo(tmp_path, {"testes/test_legado.py": "def test_old():\n    assert True\n"})
    sha = _commitar(repo, {"README.md": "toca fora\n"}, "#4503: toca outro arquivo")
    res_antes = _julgar(
        repo,
        sha_main,
        sha,
        fichario=DubleFichario(),
        rastreador=DubleRastreador({"4503": "em-execucao"}),
        hoje=date(2026, 12, 30),
    )
    assert res_antes.inconclusivo is True
    assert res_antes.marca_catraca is True
    assert res_antes.data_fim == "2026-12-31"
    assert not any(a.severidade == "bloqueante" for a in res_antes.apontamentos)

    res_depois = _julgar(
        repo,
        sha_main,
        sha,
        fichario=DubleFichario(),
        rastreador=DubleRastreador({"4503": "em-execucao"}),
        hoje=date(2027, 1, 1),
    )
    assert res_depois.inconclusivo is True
    assert res_depois.marca_catraca is False


def test_ad4_vinculo_duplicado_ou_inexistente_barra(tmp_path: Path) -> None:
    repo, sha_main = _iniciar_repo(tmp_path, {"README.md": "ok\n"})
    conteudo = "# sobre: componente:alfa\n# sobre: componente:beta\n# verifica: regra:fantasma\ndef test_v():\n    assert True\n"
    sha = _commitar(repo, {"testes/test_v.py": conteudo}, "#4503: teste invalido")
    fichario = DubleFichario(fichas={"componente:alfa": {}, "componente:beta": {}})
    res = _julgar(repo, sha_main, sha, fichario=fichario, rastreador=DubleRastreador({"4503": "em-execucao"}))
    ad4 = [a for a in res.apontamentos if a.id == "AD4" and a.severidade == "bloqueante"]
    assert len(ad4) >= 2


def test_ad5_ficha_sem_arquivo_coletado_barra(tmp_path: Path) -> None:
    repo, sha_main = _iniciar_repo(tmp_path, {"README.md": "ok\n"})
    sha = _commitar(repo, {"README.md": "ok2\n"}, "#4503: sem arquivo")
    fichario = DubleFichario(testes=[{"chave": "teste:sumido", "arquivo": "testes/test_sumido.py"}])
    res = _julgar(repo, sha_main, sha, fichario=fichario, rastreador=DubleRastreador({"4503": "em-execucao"}))
    assert any(a.id == "AD5" and a.severidade == "bloqueante" for a in res.apontamentos)


def _ficha_teste_par(chave: str, sobre: str, verifica: str | None = None) -> dict[str, Any]:
    saida: dict[str, Any] = {"trata-de": [sobre]}
    if verifica:
        saida["verifica"] = [verifica]
    return {"chave": chave, "ligacoes": {"saida": saida, "chegada": {}}}


def _ad5(res: Any) -> list[Any]:
    return [a for a in res.apontamentos if a.id == "AD5" and a.severidade == "bloqueante"]


def test_ad5_ficha_legada_sem_cabecalho_na_main_nao_barra_durante_a_transicao(tmp_path: Path) -> None:
    repo, sha_main = _iniciar_repo(
        tmp_path,
        {"testes/test_legado.py": "def test_old():\n    assert True\n"},
    )
    sha = _commitar(repo, {"README.md": "toca fora\n"}, "#4503: toca outro arquivo")
    fichario = DubleFichario(
        testes=[_ficha_teste_par("teste:leitura--versao", "componente:leitura", "configuracao:versao-da-classe")]
    )
    res = _julgar(repo, sha_main, sha, fichario=fichario, rastreador=DubleRastreador({"4503": "em-execucao"}))
    assert _ad5(res) == []


def test_ad5_par_que_a_main_declarava_e_a_mudanca_tirou_barra(tmp_path: Path) -> None:
    repo, sha_main = _iniciar_repo(
        tmp_path,
        {
            "testes/test_legado.py": "def test_old():\n    assert True\n",
            "testes/test_alfa.py": "# sobre: componente:alfa\ndef test_a():\n    assert True\n",
        },
    )
    (repo / "testes/test_alfa.py").unlink()
    sha = _commitar(repo, {}, "#4503: apaga teste com ficha")
    fichario = DubleFichario(testes=[_ficha_teste_par("teste:alfa", "componente:alfa")])
    res = _julgar(repo, sha_main, sha, fichario=fichario, rastreador=DubleRastreador({"4503": "em-execucao"}))
    assert len(_ad5(res)) == 1


def test_ad5_main_migrada_barra_ficha_sem_arquivo(tmp_path: Path) -> None:
    repo, sha_main = _iniciar_repo(
        tmp_path,
        {"testes/test_ok.py": "# sobre: componente:alfa\ndef test_ok():\n    assert True\n"},
    )
    sha = _commitar(repo, {"README.md": "toca fora\n"}, "#4503: toca outro arquivo")
    fichario = DubleFichario(
        fichas={"componente:alfa": {}},
        testes=[
            _ficha_teste_par("teste:alfa", "componente:alfa"),
            _ficha_teste_par("teste:beta", "componente:beta"),
        ],
    )
    res = _julgar(repo, sha_main, sha, fichario=fichario, rastreador=DubleRastreador({"4503": "em-execucao"}))
    ad5 = _ad5(res)
    assert len(ad5) == 1
    assert "teste:beta" in ad5[0].arquivo or "teste:beta" in ad5[0].detalhe


def test_teste_da_familia_recorta_pela_construcao_versionada() -> None:
    from _lint.esteira import teste_da_familia

    construcoes = {
        "componente:verbo-lint": {"ligacoes": {"saida": {"versiona-se-em": ["repositorio:platafirma-harness"]}}},
        "componente:busca-api": {"ligacoes": {"saida": {"versiona-se-em": ["repositorio:platafirma-busca"]}}},
    }
    do_harness = _ficha_teste_par("teste:verbo-lint", "componente:verbo-lint")
    de_fora = _ficha_teste_par("teste:busca-api", "componente:busca-api")
    sem_construcao = _ficha_teste_par("teste:orfao", "componente:inexistente")
    ler = construcoes.get
    assert teste_da_familia(do_harness, ler, "platafirma-harness") is True
    assert teste_da_familia(do_harness, ler, "repositorio:platafirma-harness") is True
    assert teste_da_familia(de_fora, ler, "platafirma-harness") is False
    assert teste_da_familia(sem_construcao, ler, "platafirma-harness") is False


def test_ad6_silenciamento_barra_e_quarentena_aberta_ou_card_libera(tmp_path: Path) -> None:
    repo, sha_main = _iniciar_repo(
        tmp_path,
        {
            "testes/test_sil.py": "# sobre: componente:alfa\ndef test_a():\n    assert 1 == 1\n",
            "testes/VERDES": "test_sil.py | quarentena #1490\n",
        },
    )
    sha = _commitar(
        repo,
        {
            "testes/test_sil.py": (
                "# sobre: componente:alfa\nimport pytest\n\n"
                "@pytest.mark.skip(reason='pula')\ndef test_a():\n    pass\n"
            )
        },
        "#4503: pula teste",
    )
    fichario = DubleFichario(
        fichas={"componente:alfa": {}},
        testes=[{"chave": "teste:alfa", "arquivo": "testes/test_sil.py"}],
    )
    # Sem débito aberto e sem declaração no card → barra em AD6
    res_barra = _julgar(
        repo,
        sha_main,
        sha,
        fichario=fichario,
        rastreador=DubleRastreador({"4503": "em-execucao", "1490": "entregue"}),
    )
    assert any(a.id == "AD6" and a.severidade == "bloqueante" for a in res_barra.apontamentos)

    # Com débito aberto na quarentena de VERDES → liberado em AD6
    res_quar = _julgar(
        repo,
        sha_main,
        sha,
        fichario=fichario,
        rastreador=DubleRastreador({"4503": "em-execucao", "1490": "aberta"}),
    )
    assert not any(a.id == "AD6" for a in res_quar.apontamentos)

    # Com declaração no texto do card → liberado em AD6
    res_card = _julgar(
        repo,
        sha_main,
        sha,
        fichario=fichario,
        rastreador=DubleRastreador({"4503": "em-execucao", "1490": "entregue"}, {"4503": "retira testes/test_sil.py"}),
    )
    assert not any(a.id == "AD6" for a in res_card.apontamentos)


def test_fontes_fora_do_ar_geram_inconclusivo(tmp_path: Path) -> None:
    repo, sha_main = _iniciar_repo(
        tmp_path,
        {"testes/test_x.py": "# sobre: componente:alfa\ndef test_x():\n    assert True\n"},
    )
    sha = _commitar(repo, {"README.md": "ok2\n"}, "#4503: fonte fora")
    res = _julgar(
        repo,
        sha_main,
        sha,
        fichario=DubleFichario(falhar=True),
        rastreador=DubleRastreador(falhar=True),
    )
    assert res.inconclusivo is True
    assert {"AD1", "AD3", "AD4", "AD5"} <= set(res.nao_julgados)
