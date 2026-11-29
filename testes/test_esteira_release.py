# sobre: componente:verbo-lint
# verifica: gabarito:release
"""test_esteira_release — predicados RL1 a RL6 do gabarito da release (card #4503)."""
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
from _lint.esteira_release import PREDICADOS_RELEASE, familias_da_esteira
from _lint.lista import parse_lista

_GABARITO_RELEASE = """\
# Gabarito da release

Entidade: gabarito
Rev: 1

## Famílias sujeitas aos três vereditos da esteira

- `platafirma-core`
- `platafirma-harness`

A família `platafirma-casa` fica fora desta lista.

## Critérios

| # | alvo | o que confere | fonte | detector | severidade | cura |
|---|---|---|---|---|---|---|
| RL1 | revisão | sha fora da main | ciclo | `predicado REVISAO_FORA_DA_MAIN` | bloqueante | Junte na main. |
| RL2 | árvore | árvore sem três sins | esteira | `predicado ARVORE_SEM_TRES_SINS` | bloqueante | Rode a esteira. |
| RL3 | árvore | parte sem digest/hash | NIST | `predicado PARTE_SEM_DIGEST_OU_HASH` | bloqueante | Pine digest. |
| RL4 | stack | sem volta ou escape | BSRS | `predicado STACK_SEM_VOLTA_OU_CONFINAMENTO` | bloqueante | Descreva volta. |
| RL5 | migração | migração sem sim ou incompatível | DBRE | `predicado MIGRACAO_SEM_SIM_DO_DONO` | bloqueante | Peça sim do dono. |
| RL6 | stack | stack sem teste composicao | teste | `predicado STACK_SEM_TESTE_COMPOSICAO` | bloqueante | Crie teste composicao. |

## Cláusula da catraca

- **Escopo:** vale apenas no item `RL6` para stack legada que ainda não recebeu a primeira ficha de teste de composição. Os itens `RL1` a `RL5` nunca entram na catraca.
- **Marca no veredito e data de fim:** antes de `2026-12-31`, devolve `nao-sei` com marca da catraca.
"""

_DIGEST_OK = "sha256:" + "a" * 64


class GitLocalFixture:
    def __init__(self, raiz: Path) -> None:
        self._raiz = raiz

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], cwd=self._raiz, capture_output=True, text=True, check=False)

    def e_ancestral(self, sha: str, ref: str) -> bool:
        return self._git("merge-base", "--is-ancestor", sha, ref).returncode == 0

    def arquivos_alterados(self, base: str, alvo: str) -> Sequence[str]:
        proc = self._git("diff", "--name-only", f"{base}..{alvo}")
        if proc.returncode != 0:
            raise FonteIndisponivel(proc.stderr)
        return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]

    def mensagens(self, base: str, alvo: str) -> Sequence[tuple[str, str]]:
        return ()

    def conteudo(self, ref: str, caminho: str) -> str | None:
        proc = self._git("show", f"{ref}:{caminho}")
        return proc.stdout if proc.returncode == 0 else None


class DubleFichario:
    def __init__(
        self,
        *,
        fichas: dict[str, Mapping[str, Any]] | None = None,
        testes: Sequence[Mapping[str, Any]] = (),
        vereditos: Sequence[Mapping[str, Any]] = (),
        decisoes: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        self._fichas = dict(fichas or {})
        self._testes = list(testes)
        self._vereditos = list(vereditos)
        self._decisoes = list(decisoes)

    def ficha(self, chave: str) -> Mapping[str, Any] | None:
        return self._fichas.get(chave)

    def fichas_de_teste(self, _repositorio: str | None = None) -> Sequence[Mapping[str, Any]]:
        return list(self._testes)

    def vereditos(self, _familia: str, _sha: str) -> Sequence[Mapping[str, Any]]:
        return list(self._vereditos)

    def decisoes_do_dono(self, _familia: str, _sha: str) -> Sequence[Mapping[str, Any]]:
        return list(self._decisoes)


def _iniciar_repo(tmp_path: Path, arquivos: dict[str, str]) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "t@local"],
        ["git", "config", "user.name", "T"],
    ):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    for rel, conteudo in arquivos.items():
        arq = repo / rel
        arq.parent.mkdir(parents=True, exist_ok=True)
        arq.write_text(conteudo, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=repo, check=True, capture_output=True)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    return repo, sha


def _commitar(repo: Path, arquivos: dict[str, str], msg: str) -> str:
    for rel, conteudo in arquivos.items():
        arq = repo / rel
        arq.parent.mkdir(parents=True, exist_ok=True)
        arq.write_text(conteudo, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=repo, check=True, capture_output=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()


def _tres_sins() -> list[dict[str, Any]]:
    return [
        {"guarda": "admissao", "resultado": "sim"},
        {"guarda": "sincronizacao", "resultado": "sim"},
        {"guarda": "subida", "resultado": "sim"},
    ]


def _fichario_conforme() -> DubleFichario:
    return DubleFichario(
        fichas={"stack:harness": {"chave": "stack:harness", "dados": {"volta": "revert na main"}}},
        testes=[
            {
                "chave": "teste:harness-composicao",
                "dados": {"tipo-de-teste": ["composicao"]},
                "ligacoes": {"saida": {"trata-de": ["stack:harness"]}},
            }
        ],
        vereditos=_tres_sins(),
    )


def _julgar(
    repo: Path,
    sha: str,
    *,
    familia: str = "platafirma-harness",
    sha_main: str = "main",
    sha_anterior: str = "",
    fichario: DubleFichario | None = None,
    hoje: date = date(2026, 12, 30),
) -> Any:
    lista = parse_lista(_GABARITO_RELEASE)
    ctx = ContextoGuarda(
        familia=familia,
        hoje=hoje,
        sha=sha,
        sha_main=sha_main,
        sha_anterior=sha_anterior,
        raiz=repo,
        alvo=f"release:harness:{sha}",
        fichario=fichario or _fichario_conforme(),
        git=GitLocalFixture(repo),
    )
    return julgar_esteira(lista, ctx, PREDICADOS_RELEASE)


def test_familias_lidas_do_corpo_do_gabarito() -> None:
    assert familias_da_esteira(_GABARITO_RELEASE) == frozenset({"platafirma-core", "platafirma-harness"})


def test_release_conforme_sem_achados(tmp_path: Path) -> None:
    repo, sha = _iniciar_repo(
        tmp_path,
        {
            "compose.yml": f"services:\n  app:\n    image: ghcr.io/pf/app@{_DIGEST_OK}\n",
            "registro/pipelines/esteira.yaml": f"procedencia:\n  digest: {_DIGEST_OK}\n",
            "registro/verbos/ops.yaml": "verbo: ops\natos: [verificar]\n",
        },
    )
    res = _julgar(repo, sha)
    assert res.apontamentos == ()
    assert res.inconclusivo is False


def test_rl1_revisao_fora_da_main_barra(tmp_path: Path) -> None:
    repo, sha_main = _iniciar_repo(tmp_path, {"README.md": "base\n"})
    subprocess.run(["git", "checkout", "-b", "ramo-solto"], cwd=repo, check=True, capture_output=True)
    sha_ramo = _commitar(repo, {"README.md": "ramo\n"}, "#4503: commit fora da main")
    res = _julgar(repo, sha_ramo, sha_main=sha_main)
    assert any(a.id == "RL1" and a.severidade == "bloqueante" for a in res.apontamentos)


def test_rl2_familia_da_lista_sem_sincronizacao_barra_e_casa_passa(tmp_path: Path) -> None:
    repo, sha = _iniciar_repo(tmp_path, {"README.md": "base\n"})
    sem_sync = DubleFichario(
        fichas={"stack:harness": {"dados": {"volta": "revert na main"}}},
        testes=[
            {
                "chave": "teste:harness-composicao",
                "dados": {"tipo-de-teste": ["composicao"]},
                "ligacoes": {"saida": {"trata-de": ["stack:harness"]}},
            }
        ],
        vereditos=[{"guarda": "admissao", "resultado": "sim"}, {"guarda": "subida", "resultado": "sim"}],
    )
    res_harness = _julgar(repo, sha, familia="platafirma-harness", fichario=sem_sync)
    assert any(a.id == "RL2" and a.severidade == "bloqueante" for a in res_harness.apontamentos)

    # Família fora da lista (platafirma-casa) não cobra RL2 nem RL6
    sem_nada = DubleFichario(fichas={"stack:harness": {"dados": {"volta": "revert na main"}}})
    res_casa = _julgar(repo, sha, familia="platafirma-casa", fichario=sem_nada)
    assert not any(a.id == "RL2" for a in res_casa.apontamentos)


def test_rl3_imagem_sem_digest_e_pipeline_sem_digest_barram(tmp_path: Path) -> None:
    repo, sha = _iniciar_repo(
        tmp_path,
        {
            "compose.yml": "services:\n  app:\n    image: python:3.12\n",
            "registro/pipelines/esteira.yaml": "procedencia:\n  digest: invalido\n",
            "registro/verbos/quebrado.yaml": "verbo: [invalido\n",
        },
    )
    res = _julgar(repo, sha)
    rl3 = [a for a in res.apontamentos if a.id == "RL3" and a.severidade == "bloqueante"]
    assert len(rl3) == 3


def test_rl4_stack_sem_volta_e_symlink_escapando_barram(tmp_path: Path) -> None:
    fora = tmp_path / "fora.txt"
    fora.write_text("segredo\n", encoding="utf-8")
    repo, sha = _iniciar_repo(tmp_path, {"README.md": "base\n"})
    (repo / "link_fuga").symlink_to(fora)

    sem_volta = DubleFichario(
        fichas={"stack:harness": {"chave": "stack:harness", "dados": {}}},
        testes=[
            {
                "chave": "teste:harness-composicao",
                "dados": {"tipo-de-teste": ["composicao"]},
                "ligacoes": {"saida": {"trata-de": ["stack:harness"]}},
            }
        ],
        vereditos=_tres_sins(),
    )
    res = _julgar(repo, sha, fichario=sem_volta)
    rl4 = [a for a in res.apontamentos if a.id == "RL4" and a.severidade == "bloqueante"]
    assert len(rl4) == 2


def test_rl5_migracao_remove_coluna_citada_barra_e_aditiva_com_sim_passa(tmp_path: Path) -> None:
    repo, sha_ant = _iniciar_repo(
        tmp_path,
        {"app/repo.py": 'def ler():\n    return "SELECT email_antigo FROM usuarios"\n'},
    )
    sha_drop = _commitar(
        repo,
        {"migrations/002_drop.sql": "ALTER TABLE usuarios DROP COLUMN email_antigo;\n"},
        "#4503: remove coluna",
    )
    com_sim = DubleFichario(
        fichas={"stack:harness": {"dados": {"volta": "revert na main"}}},
        testes=[
            {
                "chave": "teste:harness-composicao",
                "dados": {"tipo-de-teste": ["composicao"]},
                "ligacoes": {"saida": {"trata-de": ["stack:harness"]}},
            }
        ],
        vereditos=_tres_sins(),
        decisoes=[{"tipo": "migracao", "resultado": "sim"}],
    )
    res_drop = _julgar(repo, sha_drop, sha_main=sha_drop, sha_anterior=sha_ant, fichario=com_sim)
    assert any(a.id == "RL5" and a.severidade == "bloqueante" for a in res_drop.apontamentos)

    # Migração puramente aditiva com sim do dono → passa sem RL5
    repo2, sha_ant2 = _iniciar_repo(tmp_path / "aditiva", {"app/repo.py": "def ler(): return 1\n"})
    sha_add = _commitar(
        repo2,
        {"migrations/003_add.sql": "ALTER TABLE usuarios ADD COLUMN apelido TEXT;\nCREATE INDEX idx_ap ON usuarios(apelido);\n"},
        "#4503: coluna anulavel",
    )
    res_add = _julgar(repo2, sha_add, sha_main=sha_add, sha_anterior=sha_ant2, fichario=com_sim)
    assert not any(a.id == "RL5" for a in res_add.apontamentos)
    assert res_add.inconclusivo is False

    # Migração não aditiva (ALTER COLUMN TYPE) com sim do dono → Indeterminado (nao-sei fora da catraca)
    sha_alt = _commitar(
        repo2,
        {"migrations/004_type.sql": "ALTER TABLE usuarios ALTER COLUMN apelido TYPE BIGINT;\n"},
        "#4503: muda tipo",
    )
    res_alt = _julgar(repo2, sha_alt, sha_main=sha_alt, sha_anterior=sha_add, fichario=com_sim)
    assert "RL5" in res_alt.nao_julgados
    assert res_alt.inconclusivo is True
    assert res_alt.marca_catraca is False


def test_rl6_stack_legada_na_catraca_e_retirada_fora_da_catraca(tmp_path: Path) -> None:
    repo, sha = _iniciar_repo(tmp_path, {"README.md": "base\n"})
    sem_comp = DubleFichario(
        fichas={"stack:harness": {"dados": {"volta": "revert na main"}}},
        vereditos=_tres_sins(),
    )
    res_cat = _julgar(repo, sha, fichario=sem_comp, hoje=date(2026, 12, 30))
    assert res_cat.inconclusivo is True
    assert res_cat.marca_catraca is True
    assert res_cat.data_fim == "2026-12-31"

    retirada = DubleFichario(
        fichas={"stack:harness": {"dados": {"volta": "revert na main"}}},
        testes=[
            {
                "chave": "teste:harness-composicao",
                "situacao": "retirada",
                "dados": {"tipo-de-teste": ["composicao"]},
                "ligacoes": {"saida": {"trata-de": ["stack:harness"]}},
            }
        ],
        vereditos=_tres_sins(),
    )
    res_ret = _julgar(repo, sha, fichario=retirada, hoje=date(2026, 12, 30))
    assert res_ret.marca_catraca is False
    assert any(a.id == "RL6" and a.severidade == "bloqueante" for a in res_ret.apontamentos)
