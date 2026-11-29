# componente: componente:verbo-busca
"""O `proximo` que o leitor único emite na saída 1 é uma chamada válida da busca.

Era a metade de verbo de controle/tests/test_contrato_proximo_saida_1.py. Com a extração do
leitor (#4515), as moradas, o resolvedor e o mapa que produzem esses `proximo` se provam em
platafirma-leitor-escritor@testes/test_contrato_proximo_saida_1.py; aqui, onde mora o verbo,
se prova que cada um deles a busca aceita e resolve.
"""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parents[2]
LIB = RAIZ / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from busca.catalogo_db import Ficha, ResultadoNome
from busca.nome import consultar_por_nome
from busca.pedido import receber_pedido

# Os `proximo` que o leitor emite nos casos levantados pela busca (xyz:lousa, verbo:tarefa,
# seletivo) e para a página de wiki inexistente; o leitor-escritor prova que são estes.
PROXIMOS_DE_FICHA = ("busca consultar lousa", "busca consultar tarefa", "busca consultar seletivo")
PROXIMO_DE_OBRA = "busca buscar Inexistente"


def _rodar_proximo_busca(comando: str) -> subprocess.CompletedProcess[str]:
    partes = shlex.split(comando)
    assert partes and partes[0] == "busca", f"esperava comando busca, veio {comando!r}"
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
        [str(RAIZ / "bin" / "busca"), *partes[1:]],
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
        check=False,
    )


class _SessaoBuscaLocal:
    """Sessão mínima com as três fichas do referencial para quando o sandbox não alcança o banco."""

    _FICHAS = {
        "lousa": ("shape", "lousa", "O substrato de curta duração da memória da cadeira."),
        "tarefa": ("shape", "tarefa", "O trabalho que não é card."),
        "seletivo": ("postura", "seletivo", "Postura seletiva."),
    }

    def ficha_da_chave(self, chave: str) -> Ficha | None:
        info = self._FICHAS.get(chave)
        if info is None:
            return None
        classe, slug, _ = info
        return Ficha(uuid=f"00000000-0000-0000-0000-{slug:0>12}"[:36], chave=slug, classe=classe, classe_uuid="c")

    def ler_ficha(self, chave: str, *, com_ligacoes: bool = True) -> dict[str, Any]:
        del com_ligacoes
        classe, slug, defn = self._FICHAS[chave]
        return {"chave": slug, "classe": classe, "declaracao": {"definicao": defn}}

    def resolver_nomes(self, termos: list[str]) -> ResultadoNome:
        linhas = []
        for t in termos:
            if t in self._FICHAS:
                classe, slug, _ = self._FICHAS[t]
                linhas.append({"chave": slug, "classe": classe, "passo": 1})
        return ResultadoNome(linhas, frozenset())

    def classes_disponiveis(self) -> list[str]:
        return ["shape", "postura", "verbo"]


def test_proximos_de_ficha_saem_0_na_busca() -> None:
    """Cada `busca consultar` do leitor sai 0; sem banco no sandbox, a gramática se prova no pedido."""
    sessao_local = _SessaoBuscaLocal()
    for proximo in PROXIMOS_DE_FICHA:
        assert not proximo.startswith("busca buscar"), f"ficha apontou busca buscar: {proximo!r}"
        res = _rodar_proximo_busca(proximo)
        if res.returncode == 0:
            continue
        # No sandbox isolado do runner `teste`, o banco casa não é acessível (saída 3/5).
        assert res.returncode in (3, 5), f"proximo {proximo!r} falhou de uso/acesso ({res.returncode}): {res.stderr}"
        partes = shlex.split(proximo)
        assert partes[:2] == ["busca", "consultar"]
        ped = receber_pedido(partes[2:])
        out = consultar_por_nome(sessao_local, ped)  # type: ignore[arg-type]
        assert out["tipo_resultado"] == "nome-casou"
        assert len(out["fichas"]) == 1


def test_proximo_de_obra_nao_falha_de_uso_na_busca() -> None:
    res = _rodar_proximo_busca(PROXIMO_DE_OBRA)
    assert res.returncode not in (2, 4), f"proximo da wiki falhou de uso/acesso ({res.returncode}): {res.stderr}"
