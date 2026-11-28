# componente: componente:leitor-universal
"""Regressões dos DTs 1412, 1415, 1419 e 1497."""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Self

import pytest

_RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_RAIZ / "lib"))

from leitura import resolvedor
from leitura.moradas import ErroMorada
from leitura.moradas.banco import SQL_LER_FICHA, AdaptadorBanco
from leitura.moradas.git import AdaptadorGit
from leitura.tipos import AlvoResolvido, SeletorParte


def _carregar_fitas() -> Any:
    spec = importlib.util.spec_from_file_location("fitas_dt1497", _RAIZ / "bin" / "_metrica" / "fitas.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ==================================================================== DT 1412
def test_dt1412_politica_resolve_por_prefixo_de_numero(tmp_path: Path) -> None:
    """DT 1412: busca ler politica:0011 resolve instancias/politica/0011-<trecho>.md."""
    pasta = tmp_path / "instancias" / "politica"
    pasta.mkdir(parents=True)
    arq = pasta / "0011-atos-dos-verbos-seguem-um-padrao.md"
    arq.write_text("# Política 0011\n", encoding="utf-8")

    alvo, membro = resolvedor.resolver_alvo("busca", "politica:0011")
    assert membro is None
    assert alvo.endereco == "instancias/politica/0011-*.md"

    bruto = AdaptadorGit(tmp_path).ler_objeto(alvo, SeletorParte(), 5_000)
    assert bruto.dados == b"# Pol\xc3\xadtica 0011\n"
    assert bruto.nome_arquivo == "0011-atos-dos-verbos-seguem-um-padrao.md"


def test_dt1412_politica_slug_completo_continua_resolvendo(tmp_path: Path) -> None:
    """DT 1412: politica:<numero>-<trecho> continua resolvendo o arquivo exato."""
    pasta = tmp_path / "instancias" / "politica"
    pasta.mkdir(parents=True)
    arq = pasta / "0011-atos-dos-verbos-seguem-um-padrao.md"
    arq.write_text("# Política 0011\n", encoding="utf-8")

    alvo, _ = resolvedor.resolver_alvo("busca", "politica:0011-atos-dos-verbos-seguem-um-padrao")
    assert alvo.endereco == "instancias/politica/0011-atos-dos-verbos-seguem-um-padrao.md"

    bruto = AdaptadorGit(tmp_path).ler_objeto(alvo, SeletorParte(), 5_000)
    assert bruto.dados == b"# Pol\xc3\xadtica 0011\n"


def test_dt1412_politica_prefixo_ausente_sai_1_com_cura(tmp_path: Path) -> None:
    """DT 1412: prefixo ausente sai 1 com cura indicando ausência."""
    (tmp_path / "instancias" / "politica").mkdir(parents=True)
    alvo, _ = resolvedor.resolver_alvo("busca", "politica:9999")

    with pytest.raises(ErroMorada) as exc_info:
        AdaptadorGit(tmp_path).ler_objeto(alvo, SeletorParte(), 5_000)
    rec = exc_info.value.recusa
    assert rec.saida == 1
    assert rec.codigo == "chave-inexistente"
    assert "ausente" in rec.cura
    assert "9999-" in rec.cura


def test_dt1412_politica_prefixo_repetido_sai_1_com_cura(tmp_path: Path) -> None:
    """DT 1412: prefixo repetido sai 1 com cura listando os arquivos ambíguos."""
    pasta = tmp_path / "instancias" / "politica"
    pasta.mkdir(parents=True)
    (pasta / "0011-primeira.md").write_text("# A\n", encoding="utf-8")
    (pasta / "0011-segunda.md").write_text("# B\n", encoding="utf-8")
    alvo, _ = resolvedor.resolver_alvo("busca", "politica:0011")

    with pytest.raises(ErroMorada) as exc_info:
        AdaptadorGit(tmp_path).ler_objeto(alvo, SeletorParte(), 5_000)
    rec = exc_info.value.recusa
    assert rec.saida == 1
    assert rec.codigo == "chave-ambigua"
    assert "repetido" in rec.cura
    assert "0011-primeira.md" in rec.cura
    assert "0011-segunda.md" in rec.cura


def test_dt1412_politica_symlink_recusado_com_saida_4(tmp_path: Path) -> None:
    """DT 1412: resolução por prefixo mantém recusa de symlink (O_NOFOLLOW)."""
    pasta = tmp_path / "instancias" / "politica"
    pasta.mkdir(parents=True)
    fora = tmp_path / "segredo.txt"
    fora.write_text("x", encoding="utf-8")
    (pasta / "0011-link.md").symlink_to(fora)
    alvo, _ = resolvedor.resolver_alvo("busca", "politica:0011")

    with pytest.raises(ErroMorada) as exc_info:
        AdaptadorGit(tmp_path).ler_objeto(alvo, SeletorParte(), 5_000)
    assert exc_info.value.recusa.saida == 4


# ==================================================================== DT 1415
class _CursorFalso:
    def __init__(self, linha: tuple[Any, ...]) -> None:
        self._linha = linha
        self.consultas: list[tuple[str, Any]] = []

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_a: object) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self.consultas.append((sql, params))

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._linha


class _ConexaoFalsa:
    def __init__(self, cursor: _CursorFalso) -> None:
        self._cursor = cursor

    def cursor(self) -> _CursorFalso:
        return self._cursor

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


def test_dt1415_sql_ler_ficha_inclui_ligacoes_e_versao_da_fornada_da_ficha() -> None:
    """DT 1415: SQL_LER_FICHA inclui ligações (saída/chegada) e calcula versão pela última fornada da ficha."""
    assert "'ligacoes'" in SQL_LER_FICHA
    assert "'saida'" in SQL_LER_FICHA
    assert "'chegada'" in SQL_LER_FICHA
    assert "SELECT d.iniciou AS ev FROM casa.dado d" in SQL_LER_FICHA
    assert 'SELECT l.iniciou AS ev FROM casa.ligacao l WHERE l."de" = f.uuid' in SQL_LER_FICHA
    assert "JOIN casa.ficha_evento fe ON fe.uuid = cand.ev" in SQL_LER_FICHA
    assert "ORDER BY fe.ocorrido_em DESC, fe.uuid DESC" in SQL_LER_FICHA


def test_dt1415_adaptador_banco_devolve_versao_e_ligacoes_da_ficha() -> None:
    """DT 1415: AdaptadorBanco entrega a versão atual da ficha e suas ligações no corpo."""
    corpo = {
        "chave": "missao:mapear-processos-de-capacidade",
        "classe": "missao",
        "criada_em": "2026-11-16T09:36:46+00:00",
        "dados": {},
        "ligacoes": {
            "saida": {
                "chama": ["missao:desenhar-fluxo"],
                "implementa": ["capacidade:processos"],
            },
            "chegada": {},
        },
        "declaracao": None,
    }
    versao_olaria = "01a21cc0-048f-7fdc-b9cc-ad67d49f220c"
    cur = _CursorFalso(("uid-1", "missao:mapear-processos-de-capacidade", "missao", versao_olaria, corpo))
    adapt = AdaptadorBanco(fabrica_conexao=lambda: _ConexaoFalsa(cur))
    alvo = AlvoResolvido(
        chave_pedida="missao:mapear-processos-de-capacidade",
        chave_canonica="missao:mapear-processos-de-capacidade",
        classe="missao",
        morada="banco",
        endereco="missao:mapear-processos-de-capacidade",
        universo_fechado=True,
        digest_release=None,
    )

    bruto = adapt.ler_objeto(alvo, SeletorParte(), 5_000)
    assert bruto.versao == versao_olaria
    texto = bruto.dados.decode("utf-8")
    assert '"chama"' in texto
    assert '"implementa"' in texto


# ==================================================================== DT 1419
def _montar_bancada_com_shim_push(tmp_path: Path) -> dict[str, str]:
    remoto = tmp_path / "remoto.git"
    bancada_raiz = tmp_path / "bancada"
    clone = bancada_raiz / "wt" / "meu-repo" / "engenharia" / "teste-push"
    clone.parent.mkdir(parents=True)
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Teste",
        "GIT_AUTHOR_EMAIL": "teste@example.com",
        "GIT_COMMITTER_NAME": "Teste",
        "GIT_COMMITTER_EMAIL": "teste@example.com",
    }
    subprocess.run(["git", "init", "--bare", "-b", "main", str(remoto)], check=True, env=git_env, timeout=15)
    subprocess.run(["git", "clone", str(remoto), str(clone)], check=True, env=git_env, timeout=15)
    (clone / "a.txt").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(clone), "add", "a.txt"], check=True, env=git_env, timeout=15)
    subprocess.run(["git", "-C", str(clone), "commit", "-m", "init"], check=True, env=git_env, timeout=15)
    subprocess.run(["git", "-C", str(clone), "push", "-u", "origin", "main"], check=True, env=git_env, timeout=15)

    subprocess.run(["git", "-C", str(clone), "checkout", "-b", "engenharia/teste-push"], check=True, env=git_env, timeout=15)
    (clone / "b.txt").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(clone), "add", "b.txt"], check=True, env=git_env, timeout=15)
    subprocess.run(["git", "-C", str(clone), "commit", "-m", "c1"], check=True, env=git_env, timeout=15)

    shim_dir = tmp_path / "shim"
    shim_dir.mkdir()
    git_real = subprocess.check_output(["which", "git"], text=True, timeout=15).strip()
    git_shim = shim_dir / "git"
    git_shim.write_text(
        f"""#!/usr/bin/env bash
set -e
if printf '%s\\n' "$@" | grep -qx 'push'; then
  repo_dir=""
  prev=""
  for arg in "$@"; do
    if [ "$prev" = "-C" ]; then repo_dir="$arg"; break; fi
    prev="$arg"
  done
  if [ -n "$repo_dir" ]; then
    echo "v2" > "$repo_dir/b.txt"
    "{git_real}" -C "$repo_dir" add b.txt
    "{git_real}" -C "$repo_dir" commit -q -m "c2-no-push"
  fi
fi
exec "{git_real}" "$@"
""",
        encoding="utf-8",
    )
    git_shim.chmod(0o755)
    return {
        **git_env,
        "PLATAFIRMA_BANCADA": str(bancada_raiz),
        "PF_CADEIRA": "engenharia",
        "PF_GIT": str(git_shim),
        "PATH": f"{shim_dir}:{os.environ.get('PATH', '')}",
    }


def test_dt1419_repo_empurrar_compara_com_head_apos_push(tmp_path: Path) -> None:
    """DT 1419: repo empurrar sai 0 quando o forge fica no HEAD da bancada após o push."""
    env_repo = _montar_bancada_com_shim_push(tmp_path)
    proc = subprocess.run(
        [str(_RAIZ / "bin" / "repo"), "empurrar", "meu-repo@teste-push"],
        capture_output=True,
        text=True,
        env=env_repo,
        check=False,
        timeout=15,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert "empurrado:" in proc.stdout


# ==================================================================== DT 1497
def test_dt1497_metrica_fitas_reconhece_descanso_e_conta_encerradas_e_abertas() -> None:
    """DT 1497: fita encerrada pelo descansar sai com fechou, duração e integra=True; abandonada/aberta com fechou=None."""
    fitas_mod = _carregar_fitas()
    registros = [
        {
            "ts": "2026-11-28T10:00:00-03:00",
            "sessao_id": "s-descanso",
            "cadeira": "engenharia",
            "tool": "monta_sessao",
        },
        {
            "ts": "2026-11-28T10:05:30-03:00",
            "sessao_id": "s-descanso",
            "cadeira": "engenharia",
            "tool": "descanso",
            "evento": "sessao_encerrada",
            "desfecho": "descanso",
        },
        {
            "ts": "2026-11-28T11:00:00-03:00",
            "sessao_id": "s-abandonada",
            "cadeira": "produto",
            "tool": "abertura",
            "evento": "sessao_aberta",
        },
        {
            "ts": "2026-11-28T13:00:00-03:00",
            "sessao_id": "s-abandonada",
            "cadeira": "produto",
            "tool": "descanso",
            "evento": "sessao_encerrada",
            "desfecho": "abandonada",
        },
        {
            "ts": "2026-11-28T12:00:00-03:00",
            "sessao_id": "s-aberta",
            "cadeira": "ti",
            "tool": "monta_sessao",
        },
    ]

    res = fitas_mod.medir(registros)
    por_id = {f["sessao_id"]: f for f in res["fitas"]}

    assert por_id["s-descanso"]["abriu"] == "2026-11-28T10:00:00-03:00"
    assert por_id["s-descanso"]["fechou"] == "2026-11-28T10:05:30-03:00"
    assert por_id["s-descanso"]["integra"] is True
    assert por_id["s-descanso"]["duracao_s"] == 330.0
    assert por_id["s-descanso"]["desfecho"] == "descanso"

    assert por_id["s-abandonada"]["abriu"] == "2026-11-28T11:00:00-03:00"
    assert por_id["s-abandonada"]["fechou"] is None
    assert por_id["s-abandonada"]["integra"] is False
    assert por_id["s-abandonada"]["duracao_s"] is None
    assert por_id["s-abandonada"]["desfecho"] == "abandonada"

    assert por_id["s-aberta"]["fechou"] is None
    assert por_id["s-aberta"]["integra"] is False
    assert por_id["s-aberta"]["desfecho"] is None

    assert res["total_fitas"] == 3
    assert res["fitas_integras"] == 1
    assert res["fitas_encerradas"] == 1
    assert res["fitas_sem_encerramento"] == 2
    assert res["fitas_abandonadas"] == 1
