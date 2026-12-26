"""Orquestração do ensaio em bancada do banco v2 do rastreador (`--banco-v2`).

Extrai despejo lógico somente leitura de `rastreador-db` pela conta `leitura`, sobe um
contêiner `postgres:18.7-trixie` descartável em tmpfs e rede isolada, restaura a origem,
aplica o esquema v2, executa o carregador e as cinco medições e remove contêiner, rede
e temporários no bloco `finally`.
"""

from __future__ import annotations

import json
import secrets
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_IMAGEM_PG_RASTREADOR = "postgres:18.7-trixie"
_CONTEINER_ORIGEM = "rastreador-db"
_TMPFS_BANCO_V2 = "/var/lib/postgresql:size=512m"
_TIMEOUT_DOCKER_CMD_S = 30
_TIMEOUT_DUMP_RESTORE_S = 180
_TIMEOUT_ENSAIO_S = 180
_MAX_SAIDA_ERRO = 2000


@dataclass(frozen=True, slots=True)
class AmbienteEnsaioV2:
    """Dependências injetadas pela camada de CLI do ensaio de stack."""

    env: Mapping[str, str]
    env_docker: Mapping[str, str]
    python_bin: str
    erro_cls: type[Exception]
    aguardar_db: Callable[[str, str, Mapping[str, str], str, str], tuple[bool, str]]
    limpar_docker: Callable[[str, str, str, Mapping[str, str]], None]


@dataclass(frozen=True, slots=True)
class _ExecucaoDocker:
    """Identifica um contêiner PostgreSQL descartável em execução."""

    docker_bin: str
    db_ctr: str
    env_docker: Mapping[str, str]


def _resumir_erro(stdout: str, stderr: str) -> str:
    partes = [p.strip() for p in (stdout, stderr) if p and p.strip()]
    texto = "\n".join(partes)
    return texto[-_MAX_SAIDA_ERRO:] if len(texto) > _MAX_SAIDA_ERRO else texto


def _executar_arquivo_sql(
    ctx: _ExecucaoDocker,
    base: str,
    arquivo: Path,
    *,
    transacao_unica: bool = False,
) -> tuple[bool, str]:
    cmd = [ctx.docker_bin, "exec", "-i", ctx.db_ctr, "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1"]
    if transacao_unica:
        cmd.append("-1")
    cmd.extend(["-U", "postgres", "-d", base])
    with arquivo.open("rb") as entrada:
        proc = subprocess.run(
            cmd,
            stdin=entrada,
            env=ctx.env_docker,
            capture_output=True,
            timeout=_TIMEOUT_DUMP_RESTORE_S,
            check=False,
        )
    if proc.returncode != 0:
        out = proc.stdout.decode("utf-8", errors="replace")
        err = proc.stderr.decode("utf-8", errors="replace")
        return False, _resumir_erro(out, err)
    return True, ""


def _localizar_insumos_v2(
    arvore: Path,
    amb: AmbienteEnsaioV2,
) -> tuple[str, Path, Path, Path, Path]:
    docker_bin = shutil.which("docker")
    if not docker_bin:
        raise amb.erro_cls(
            3,
            "dependencia-sem-resposta",
            "docker",
            "executável docker ausente no PATH",
            "verifique o ambiente Docker rootless antes de ensaiar --banco-v2",
        )

    ensaio_dir = arvore / "bancada" / "ensaio-v2"
    esquema_sql = ensaio_dir / "esquema.sql"
    script_py = ensaio_dir / "ensaiar_banco_v2.py"
    if not esquema_sql.is_file() or not script_py.is_file():
        raise amb.erro_cls(
            1,
            "alvo-inexistente",
            str(ensaio_dir),
            "arquivos bancada/ensaio-v2/esquema.sql ou ensaiar_banco_v2.py ausentes",
            "verifique a árvore ou bancada de platafirma-rastreador antes de repetir --banco-v2",
        )

    release_raiz = Path(amb.env.get("PF_RELEASE_RAIZ") or "/opt/platafirma")
    trilha_dir = release_raiz / "current" / "conhecimento" / "analise" / "trilha-do-card"
    aposta_dir = release_raiz / "current" / "conhecimento" / "analise" / "aposta-e-stories"
    if not (trilha_dir / "preparar.py").is_file() or not (aposta_dir / "montar.py").is_file():
        raise amb.erro_cls(
            3,
            "dependencia-sem-resposta",
            str(release_raiz / "current" / "conhecimento" / "analise"),
            "receitas trilha-do-card ou aposta-e-stories ausentes na release servida",
            "confira a release de platafirma-conhecimento antes de repetir --banco-v2",
        )
    return docker_bin, esquema_sql, script_py, trilha_dir, aposta_dir


def _extrair_dump_origem(docker_bin: str, dump_path: Path, amb: AmbienteEnsaioV2) -> float:
    t0 = time.monotonic()
    with dump_path.open("wb") as out:
        dump = subprocess.run(
            [
                docker_bin,
                "exec",
                _CONTEINER_ORIGEM,
                "pg_dump",
                "-U",
                "leitura",
                "--no-owner",
                "--no-privileges",
                "rastreador",
            ],
            env=amb.env_docker,
            stdout=out,
            stderr=subprocess.PIPE,
            timeout=_TIMEOUT_DUMP_RESTORE_S,
            check=False,
        )
    if dump.returncode != 0:
        err_txt = dump.stderr.decode("utf-8", errors="replace")
        raise amb.erro_cls(
            3,
            "dependencia-sem-resposta",
            _CONTEINER_ORIGEM,
            f"falha no pg_dump somente leitura de {_CONTEINER_ORIGEM}: {_resumir_erro('', err_txt)}",
            "confira se rastreador-db está saudável e com o papel leitura ativo",
        )
    return round(time.monotonic() - t0, 3)


def _subir_banco_descartavel(
    docker_bin: str,
    rede: str,
    db_ctr: str,
    amb: AmbienteEnsaioV2,
) -> tuple[bool, bool]:
    criou_rede = False
    criou_db = False
    net = subprocess.run(
        [docker_bin, "network", "create", "--internal", rede],
        env=amb.env_docker,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_TIMEOUT_DOCKER_CMD_S,
        check=False,
    )
    if net.returncode != 0:
        raise amb.erro_cls(
            3,
            "dependencia-sem-resposta",
            rede,
            f"falha ao criar rede isolada: {_resumir_erro(net.stdout, net.stderr)}",
            "verifique o daemon Docker rootless",
        )
    criou_rede = True

    senha = secrets.token_urlsafe(24)
    subiu = subprocess.run(
        [
            docker_bin,
            "run",
            "-d",
            "--name",
            db_ctr,
            "--network",
            rede,
            "--tmpfs",
            _TMPFS_BANCO_V2,
            "-e",
            "POSTGRES_USER=postgres",
            "-e",
            "POSTGRES_DB=postgres",
            "-e",
            f"POSTGRES_PASSWORD={senha}",
            _IMAGEM_PG_RASTREADOR,
        ],
        env=amb.env_docker,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_TIMEOUT_DOCKER_CMD_S,
        check=False,
    )
    if subiu.returncode != 0:
        raise amb.erro_cls(
            3,
            "dependencia-sem-resposta",
            _IMAGEM_PG_RASTREADOR,
            f"falha ao subir banco descartável: {_resumir_erro(subiu.stdout, subiu.stderr)}",
            f"verifique se a imagem {_IMAGEM_PG_RASTREADOR} está disponível no host",
        )
    criou_db = True
    return criou_rede, criou_db


def _preparar_origem_e_destino(
    ctx: _ExecucaoDocker,
    dump_path: Path,
    esquema_sql: Path,
    amb: AmbienteEnsaioV2,
) -> tuple[float, float | None, str]:
    pronto, err_pg = amb.aguardar_db(ctx.docker_bin, ctx.db_ctr, ctx.env_docker, "postgres", "postgres")
    if not pronto:
        raise amb.erro_cls(
            3,
            "dependencia-sem-resposta",
            ctx.db_ctr,
            f"banco descartável não respondeu: {err_pg}",
            "confira memória disponível para tmpfs de 512 MiB e logs do Docker",
        )

    cria_dbs = subprocess.run(
        [ctx.docker_bin, "exec", "-i", ctx.db_ctr, "psql", "-X", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "postgres"],
        input="CREATE DATABASE origem;\nCREATE DATABASE destino;\n",
        env=ctx.env_docker,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_TIMEOUT_DOCKER_CMD_S,
        check=False,
    )
    if cria_dbs.returncode != 0:
        raise amb.erro_cls(
            3,
            "dependencia-sem-resposta",
            ctx.db_ctr,
            f"falha ao criar bases origem/destino: {_resumir_erro(cria_dbs.stdout, cria_dbs.stderr)}",
            "verifique o contêiner descartável",
        )

    t_rest = time.monotonic()
    ok_rest, err_rest = _executar_arquivo_sql(ctx, "origem", dump_path)
    if not ok_rest:
        raise amb.erro_cls(
            3,
            "dependencia-sem-resposta",
            "origem",
            f"falha ao restaurar cópia da produção na base origem: {err_rest}",
            "verifique a integridade do dump de rastreador-db e o tamanho do tmpfs",
        )
    rest_s = round(time.monotonic() - t_rest, 3)

    t_esq = time.monotonic()
    ok_esq, err_esq = _executar_arquivo_sql(ctx, "destino", esquema_sql, transacao_unica=True)
    if not ok_esq:
        return rest_s, None, err_esq
    return rest_s, round(time.monotonic() - t_esq, 3), ""


def _rodar_carregador(
    ctx: _ExecucaoDocker,
    script_py: Path,
    receitas: tuple[Path, Path],
    amb: AmbienteEnsaioV2,
) -> tuple[int, dict[str, Any], str, float]:
    trilha_dir, aposta_dir = receitas
    t0 = time.monotonic()
    env_script = dict(ctx.env_docker)
    env_script["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [
            amb.python_bin,
            str(script_py),
            "--conteiner",
            ctx.db_ctr,
            "--base-origem",
            "origem",
            "--base-destino",
            "destino",
            "--trilha-dir",
            str(trilha_dir),
            "--aposta-dir",
            str(aposta_dir),
            "--docker-bin",
            ctx.docker_bin,
        ],
        env=env_script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_TIMEOUT_ENSAIO_S,
        check=False,
    )
    ensaio_s = round(time.monotonic() - t0, 3)
    saida = proc.stdout.strip()
    try:
        laudo = json.loads(saida) if saida else {}
    except json.JSONDecodeError:
        laudo = {}
    return proc.returncode, laudo, _resumir_erro(proc.stdout, proc.stderr), ensaio_s


def executar_ensaio_banco_v2(arvore: Path, origem: str, amb: AmbienteEnsaioV2) -> dict[str, Any]:
    """Orquestra a cópia somente leitura de `rastreador-db` e executa o ensaio v2."""
    docker_bin, esquema_sql, script_py, trilha_dir, aposta_dir = _localizar_insumos_v2(arvore, amb)
    rid = secrets.token_hex(6)
    rede = f"pf-ensaio-v2-{rid}"
    db_ctr = f"pf-ensaio-v2-db-{rid}"
    tmp_dir = Path(tempfile.mkdtemp(prefix=f"pf-ensaio-v2-{rid}-"))
    dump_path = tmp_dir / "origem.sql"

    t_inicio = time.monotonic()
    criou_rede = False
    criou_db = False
    try:
        dump_s = _extrair_dump_origem(docker_bin, dump_path, amb)
        criou_rede, criou_db = _subir_banco_descartavel(docker_bin, rede, db_ctr, amb)
        ctx = _ExecucaoDocker(docker_bin, db_ctr, amb.env_docker)
        rest_s, esq_s, err_esq = _preparar_origem_e_destino(ctx, dump_path, esquema_sql, amb)
        if esq_s is None:
            return {
                "ok": False,
                "modo": "banco-v2",
                "stack": "rastreador",
                "origem": origem,
                "arvore": str(arvore),
                "erro_esquema": err_esq,
                "duracao_s": round(time.monotonic() - t_inicio, 3),
            }

        rc, laudo, err_ensaio, ensaio_s = _rodar_carregador(ctx, script_py, (trilha_dir, aposta_dir), amb)
        if not laudo:
            return {
                "ok": False,
                "modo": "banco-v2",
                "stack": "rastreador",
                "origem": origem,
                "arvore": str(arvore),
                "exit_code": rc,
                "erro_ensaio": err_ensaio,
                "duracao_s": round(time.monotonic() - t_inicio, 3),
            }

        return {
            "ok": rc == 0 and bool(laudo.get("ok")),
            "modo": "banco-v2",
            "stack": "rastreador",
            "origem": origem,
            "arvore": str(arvore),
            "tempos_s": {
                "dump_origem": dump_s,
                "restaurar_origem": rest_s,
                "aplicar_esquema": esq_s,
                "ensaio": ensaio_s,
            },
            **{k: v for k, v in laudo.items() if k != "ok"},
            "duracao_s": round(time.monotonic() - t_inicio, 3),
        }
    finally:
        if criou_db or criou_rede:
            amb.limpar_docker(docker_bin, db_ctr, rede, amb.env_docker)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def imprimir_texto_banco_v2(relatorio: Mapping[str, Any]) -> None:
    """Formata o laudo do ensaio `--banco-v2` para leitura humana no terminal."""
    print(f"ensaio banco-v2 stack:{relatorio['stack']} ({relatorio['origem']})")
    if relatorio.get("erro_esquema"):
        print(f"  - esquema.sql: FALHOU\n      {relatorio['erro_esquema']}")
    elif relatorio.get("erro_ensaio"):
        print(f"  - ensaiar_banco_v2.py: FALHOU\n      {relatorio['erro_ensaio']}")
    else:
        carga = relatorio.get("carga", {})
        pais = relatorio.get("pais_fechados_e_sequencias", {})
        casc = relatorio.get("cascata_rascunho", {})
        bkp = relatorio.get("piso_backup", {})
        iso = relatorio.get("isolamento_papeis", {})
        rec = relatorio.get("receitas_analise", {})
        print(
            f"  - carga: {carga.get('destino_total_cards')}/{carga.get('origem_em_voo_total')} cards em voo "
            f"({carga.get('tempo_carga_s')}s, paridade={'ok' if carga.get('paridade_ok') else 'FALHOU'})"
        )
        print(
            f"  - pais fechados: {len(pais.get('pais_fechados', []))} · "
            f"sequências={'ok' if pais.get('sequencias_ok') else 'FALHOU'} · "
            f"numeração={'ok' if pais.get('numeracao_ok') else 'FALHOU'}"
        )
        print(f"  - cascata rascunho: {'ok' if casc.get('ok') else 'FALHOU'}")
        print(
            f"  - piso backup: {bkp.get('tamanho_gz_bytes')} bytes "
            f"(piso atual {bkp.get('piso_atual_bytes')}, recomendado {bkp.get('piso_recomendado_bytes')})"
        )
        print(
            f"  - isolamento papéis: {'ok' if iso.get('ok') else 'FALHOU'} "
            f"({iso.get('tabelas_public')} tabelas, {iso.get('funcoes_usuario')} funções, "
            f"{iso.get('vistas_leitura')} vistas)"
        )
        ap = rec.get("aposta_e_stories", {})
        tr = rec.get("trilha_do_card", {})
        print(
            f"  - receitas: {'ok' if rec.get('ok') else 'FALHOU'} "
            f"(trilha={tr.get('cards')} cards/{tr.get('passagens')} passagens, "
            f"apostas={ap.get('apostas_detectadas')})"
        )
    estado = "VERDE" if relatorio.get("ok") else "VERMELHO"
    print(f"resultado: {estado} ({relatorio.get('duracao_s', 0):.2f}s)")
