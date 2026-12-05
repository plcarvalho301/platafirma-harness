#!/usr/bin/env python3
"""Orquestrador de ensaio e preparação de volume para subida de versão maior do PostgreSQL."""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import migrador
from migrador import AlvoBanco, DetalheErro, ErroMigracao

_PG_MAJOR_MINIMO = 180000
_CASA_GATILHOS_ESPERADOS = 6
_MARGEM_DISCO_FATOR = 2.5
_MARGEM_DISCO_EXTRA_BYTES = 2 * 1024**3
_MARGEM_BACKUP_EXTRA_BYTES = 1024**3
_RESTORE_JOBS = 4
_TIMEOUT_DOCKER_S = 60
_TIMEOUT_STOP_DB_S = 90
_TIMEOUT_STOP_APP_S = 45
_TIMEOUT_PULL_S = 600
_TIMEOUT_PRONTO_S = 120
_TIMEOUT_OPERACAO_PG_S = 3600
_PASTA_MONTAGEM_DUMP = "/mnt/virada"
_RE_IMAGEM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/-]{1,254}$")
_RE_VOLUME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_RE_CONTEINER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_RE_SENHA_SQL = re.compile(r"PASSWORD\s+'[^']*'", re.IGNORECASE)

_SQL_TAMANHO_BANCO = "SELECT pg_database_size(current_database());\n"
_SQL_PAPEIS_MD5 = (
    "SELECT rolname FROM pg_authid "
    "WHERE rolpassword IS NOT NULL AND rolpassword LIKE 'md5%' "
    "ORDER BY rolname;\n"
)
_SQL_EXPORTAR_ROLE_SETTINGS = (
    "SELECT format("
    "  'ALTER ROLE %I IN DATABASE %I SET %I TO %s;', "
    "  r.rolname, d.datname, split_part(cfg, '=', 1), "
    "  CASE WHEN split_part(cfg, '=', 1) = 'search_path' "
    "    THEN substr(cfg, strpos(cfg, '=') + 1) "
    "    ELSE quote_literal(substr(cfg, strpos(cfg, '=') + 1)) "
    "  END"
    ") "
    "FROM pg_db_role_setting s "
    "JOIN pg_database d ON d.oid = s.setdatabase "
    "JOIN pg_roles r ON r.oid = s.setrole "
    "CROSS JOIN LATERAL unnest(s.setconfig) AS cfg "
    "WHERE d.datname = current_database() AND s.setrole <> 0 "
    "ORDER BY r.rolname, cfg;\n"
)
_SQL_PARIDADE_ROLE_SETTINGS = (
    "SELECT r.rolname || E'\\t' || array_to_string(s.setconfig, E'\\x1f') "
    "FROM pg_db_role_setting s "
    "JOIN pg_database d ON d.oid = s.setdatabase "
    "JOIN pg_roles r ON r.oid = s.setrole "
    "WHERE d.datname = current_database() AND s.setrole <> 0 "
    "ORDER BY r.rolname;\n"
)
_SQL_CONTAR_SCHEMA_MIGRATIONS = (
    "SELECT CASE WHEN to_regclass('public.schema_migrations') IS NULL "
    "THEN -1 ELSE (SELECT count(*) FROM public.schema_migrations) END;\n"
)
_SQL_CONTAR_TABELAS_USUARIO = (
    "SELECT count(*) "
    "FROM pg_class c "
    "JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE c.relkind IN ('r', 'p') "
    "  AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
    "  AND n.nspname NOT LIKE 'pg_toast%';\n"
)
_SQL_LISTAR_PAPEIS = (
    "SELECT rolname FROM pg_roles WHERE rolname NOT LIKE 'pg_%' ORDER BY rolname;\n"
)
_SQL_LISTAR_EXTENSOES = "SELECT extname FROM pg_extension ORDER BY extname;\n"
_SQL_GATILHOS_ADIADOS = (
    "SELECT tgname || E'\\t' || tgrelid::regclass::text || E'\\t' || "
    "  tgenabled::text || E'\\t' || tgdeferrable::text || E'\\t' || tginitdeferred::text "
    "FROM pg_trigger "
    "WHERE NOT tgisinternal AND tgdeferrable "
    "ORDER BY tgname;\n"
)


@dataclass(frozen=True, slots=True)
class SessaoPg:
    """Conexão a um contêiner PostgreSQL via docker exec."""

    docker_bin: str
    conteiner: str
    alvo: AlvoBanco


@dataclass(frozen=True, slots=True)
class DespejoBanco:
    """Arquivos e comandos gerados pelo despejo lógico do banco origem."""

    caminho_dump: Path
    caminho_globais: Path
    role_settings_sql: str


@dataclass(frozen=True, slots=True)
class PedidoSubida:
    """Parâmetros validados de uma execução de subir-major."""

    banco: str
    modo: str
    imagem: str
    teto_min: float | None
    volume: str
    pausar: tuple[str, ...]
    recriar_volume: bool
    em_json: bool


@dataclass(frozen=True, slots=True)
class RetratoBanco:
    """Instantâneo estrutural coletado antes e depois da restauração."""

    versao: str
    versao_num: int
    data_checksums: str
    schema_migrations: int
    tabelas_usuario: int
    papeis: tuple[str, ...]
    role_settings: tuple[str, ...]
    extensoes: tuple[str, ...]
    gatilhos_adiados: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TemposSubida:
    """Durações medidas em segundos por etapa da virada."""

    despejo: float
    restauracao: float
    analise: float
    conferencia: float
    total: float


@dataclass(frozen=True, slots=True)
class ResumoExecucao:
    """Dados consolidados para compor o retorno da virada."""

    pedido: PedidoSubida
    alvo: AlvoBanco
    volume: str | None
    pausados: tuple[str, ...]
    caminho_dump: Path
    tamanho_banco_bytes: int
    livre_docker_bytes: int
    origem: RetratoBanco
    destino: RetratoBanco
    tempos: TemposSubida


def _sanitizar_texto(texto: str) -> str:
    return _RE_SENHA_SQL.sub("PASSWORD '***'", texto).strip()


def _falha_subida(
    banco: str,
    etapa: str,
    regra: str,
    cura: str,
    *,
    detalhe: str = "",
) -> ErroMigracao:
    return ErroMigracao(
        DetalheErro(
            saida=1,
            codigo="subir-major-falhou",
            recebido=etapa,
            regra=regra,
            cura=cura,
            onde="ops migrar subir-major",
            proximo=f"ops migrar banco:{banco} subir-major --help",
            fatos={"banco": banco, "etapa": etapa, "detalhe": (detalhe or regra)[:300]},
        )
    )


def _falha_dep(recebido: str, regra: str, cura: str, *, banco: str = "") -> ErroMigracao:
    fatos = {"dependencia": recebido}
    if banco:
        fatos["banco"] = banco
    return ErroMigracao(
        DetalheErro(
            saida=3,
            codigo="dependencia-sem-resposta",
            recebido=recebido,
            regra=regra,
            cura=cura,
            onde="ops migrar subir-major",
            proximo="ops listar instancia",
            fatos=fatos,
        )
    )


def _resolver_banco(slug: str, env: Mapping[str, str]) -> AlvoBanco:
    bancos = migrador._carregar_bancos_json(env)
    if slug not in bancos:
        raise ErroMigracao(
            DetalheErro(
                saida=4,
                codigo="migracao-pasta-nao-declarada",
                recebido=slug,
                regra=f"Banco '{slug}' fora da allowlist de bancos declarados.",
                cura="Informe um slug declarado em ops migrar bancos.",
                onde="ops migrar subir-major",
                proximo="ops migrar bancos",
                fatos={"banco": slug},
            )
        )
    return bancos[slug]


def _garantir_docker() -> str:
    docker_bin = shutil.which("docker")
    if not docker_bin:
        raise _falha_dep(
            "docker",
            "Executável 'docker' não encontrado no PATH desta conta.",
            "Verifique a instalação do Docker no host antes de repetir.",
        )
    return docker_bin


def _rodar_cmd(
    args: Sequence[str],
    *,
    timeout: int = _TIMEOUT_DOCKER_S,
    stdin_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        list(args),
        input=stdin_bytes,
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def _inspecionar_conteiner_origem(docker_bin: str, alvo: AlvoBanco) -> dict[str, Any]:
    proc = _rodar_cmd([docker_bin, "inspect", alvo.conteiner])
    if proc.returncode != 0:
        raise _falha_dep(
            alvo.conteiner,
            f"Contêiner '{alvo.conteiner}' do banco '{alvo.slug}' não encontrado.",
            "Suba a stack do banco antes de iniciar subir-major.",
            banco=alvo.slug,
        )
    try:
        dados = json.loads(proc.stdout.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise _falha_dep(
            alvo.conteiner,
            f"Saída inválida de docker inspect para '{alvo.conteiner}': {exc}",
            "Verifique a saúde do daemon Docker antes de repetir.",
            banco=alvo.slug,
        ) from exc
    if not isinstance(dados, list) or not dados or not dados[0].get("State", {}).get("Running"):
        raise _falha_dep(
            alvo.conteiner,
            f"Contêiner '{alvo.conteiner}' do banco '{alvo.slug}' não está em execução.",
            "Suba a stack do banco e confirme que o contêiner está de pé.",
            banco=alvo.slug,
        )
    return dados[0]


def _cmd_psql(sessao: SessaoPg, *extras: str, interativo: bool = False) -> list[str]:
    base_cmd = [sessao.docker_bin, "exec"]
    if interativo:
        base_cmd.append("-i")
    base_cmd.extend(
        [
            sessao.conteiner,
            "psql",
            "-U",
            sessao.alvo.dono,
            "-d",
            sessao.alvo.base,
            "-X",
            "-t",
            "-A",
            "-v",
            "ON_ERROR_STOP=1",
            "-P",
            "pager=off",
            *extras,
        ]
    )
    return base_cmd


def _psql_texto(
    sessao: SessaoPg,
    sql: str,
    etapa: str,
    *,
    timeout: int = _TIMEOUT_DOCKER_S,
) -> str:
    cmd = _cmd_psql(sessao, "-f", "-", interativo=True)
    proc = _rodar_cmd(cmd, timeout=timeout, stdin_bytes=sql.encode("utf-8"))
    if proc.returncode != 0:
        detalhe = _sanitizar_texto(proc.stderr.decode("utf-8", errors="replace")) or "psql falhou"
        raise _falha_subida(
            sessao.alvo.slug,
            etapa,
            f"Falha em {etapa} ({sessao.conteiner}): {detalhe}",
            "Inspecione o erro retornado pelo PostgreSQL antes de repetir.",
            detalhe=detalhe,
        )
    return proc.stdout.decode("utf-8", errors="replace")


def _linhas_nao_vazias(texto: str, *, limpar: bool = True) -> tuple[str, ...]:
    if limpar:
        return tuple(ln.strip() for ln in texto.splitlines() if ln.strip())
    return tuple(ln for ln in texto.splitlines() if ln.strip())


def _coletar_retrato(sessao: SessaoPg, etapa_prefixo: str) -> RetratoBanco:
    versao = _psql_texto(sessao, "SHOW server_version;\n", f"{etapa_prefixo}:versao").strip()
    versao_num = int(_psql_texto(sessao, "SHOW server_version_num;\n", f"{etapa_prefixo}:versao_num").strip())
    checksums = _psql_texto(sessao, "SHOW data_checksums;\n", f"{etapa_prefixo}:data_checksums").strip()
    schema_migs = int(
        _psql_texto(sessao, _SQL_CONTAR_SCHEMA_MIGRATIONS, f"{etapa_prefixo}:schema_migrations").strip()
    )
    tabelas = int(_psql_texto(sessao, _SQL_CONTAR_TABELAS_USUARIO, f"{etapa_prefixo}:tabelas").strip())
    papeis = _linhas_nao_vazias(_psql_texto(sessao, _SQL_LISTAR_PAPEIS, f"{etapa_prefixo}:papeis"))
    settings = _linhas_nao_vazias(
        _psql_texto(sessao, _SQL_PARIDADE_ROLE_SETTINGS, f"{etapa_prefixo}:pg_db_role_setting"),
        limpar=False,
    )
    extensoes = _linhas_nao_vazias(_psql_texto(sessao, _SQL_LISTAR_EXTENSOES, f"{etapa_prefixo}:extensoes"))
    gatilhos: tuple[str, ...] = ()
    if sessao.alvo.slug == "casa":
        gatilhos = _linhas_nao_vazias(
            _psql_texto(sessao, _SQL_GATILHOS_ADIADOS, f"{etapa_prefixo}:gatilhos_after"),
            limpar=False,
        )
    return RetratoBanco(
        versao=versao,
        versao_num=versao_num,
        data_checksums=checksums,
        schema_migrations=schema_migs,
        tabelas_usuario=tabelas,
        papeis=papeis,
        role_settings=settings,
        extensoes=extensoes,
        gatilhos_adiados=gatilhos,
    )


def _garantir_imagem(docker_bin: str, imagem: str, banco_slug: str) -> None:
    if _rodar_cmd([docker_bin, "image", "inspect", imagem], timeout=_TIMEOUT_DOCKER_S).returncode == 0:
        return
    pull = _rodar_cmd([docker_bin, "pull", imagem], timeout=_TIMEOUT_PULL_S)
    if pull.returncode != 0:
        detalhe = _sanitizar_texto(pull.stderr.decode("utf-8", errors="replace")) or "docker pull falhou"
        raise _falha_subida(
            banco_slug,
            "docker-pull",
            f"Não foi possível baixar a imagem '{imagem}': {detalhe}",
            "Confira a tag da imagem e a conectividade do Docker antes de repetir.",
            detalhe=detalhe,
        )


def _verificar_espaco_particao(
    caminho: Path,
    exigido: int,
    banco_slug: str,
    *,
    etapa: str,
    rotulo: str,
) -> int:
    livre = shutil.disk_usage(caminho).free
    if livre < exigido:
        raise _falha_subida(
            banco_slug,
            etapa,
            (
                f"Espaço livre insuficiente em {caminho}: "
                f"{livre / 1024**3:.2f} GiB disponíveis, "
                f"{exigido / 1024**3:.2f} GiB exigidos ({rotulo})."
            ),
            "Libere espaço em disco antes de iniciar a virada.",
            detalhe=f"livre={livre} exigido={exigido}",
        )
    return livre


def _verificar_disco_e_md5(sessao: SessaoPg, pasta_backup: Path) -> tuple[int, int]:
    proc_root = _rodar_cmd([sessao.docker_bin, "info", "-f", "{{.DockerRootDir}}"])
    raiz_str = proc_root.stdout.decode("utf-8", errors="replace").strip()
    if proc_root.returncode != 0 or not raiz_str:
        raise _falha_dep(
            "docker",
            "Não foi possível obter DockerRootDir via docker info.",
            "Verifique a saúde do daemon Docker rootless.",
            banco=sessao.alvo.slug,
        )
    tamanho_bytes = int(_psql_texto(sessao, _SQL_TAMANHO_BANCO, "tamanho-banco").strip())
    exigido_docker = int(tamanho_bytes * _MARGEM_DISCO_FATOR) + _MARGEM_DISCO_EXTRA_BYTES
    livre_docker = _verificar_espaco_particao(
        Path(raiz_str),
        exigido_docker,
        sessao.alvo.slug,
        etapa="espaco-disco",
        rotulo="2,5x banco + 2 GiB",
    )
    _verificar_espaco_particao(
        pasta_backup,
        tamanho_bytes + _MARGEM_BACKUP_EXTRA_BYTES,
        sessao.alvo.slug,
        etapa="espaco-backup",
        rotulo="despejo + 1 GiB",
    )
    papeis_md5 = _linhas_nao_vazias(_psql_texto(sessao, _SQL_PAPEIS_MD5, "pg_authid-md5"))
    if papeis_md5:
        lista = ", ".join(papeis_md5)
        raise _falha_subida(
            sessao.alvo.slug,
            "pg_authid-md5",
            f"Há papel(éis) com senha MD5 em '{sessao.alvo.slug}': {lista}.",
            "Rotacione essas senhas para scram-sha-256 via seg antes de subir para o PG 18.",
            detalhe=lista,
        )
    return tamanho_bytes, livre_docker


def _preparar_pasta_backup(env: Mapping[str, str], banco_slug: str) -> Path:
    instancia = Path((env.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa").strip())
    pasta = instancia / "dados" / "backups" / "virada-pg18" / banco_slug
    pasta.mkdir(parents=True, exist_ok=True)
    os.chmod(pasta, 0o700)
    return pasta


def _gravar_arquivo_0600(caminho: Path, dados: bytes) -> None:
    fd = os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as arq:
            arq.write(dados)
    except Exception:
        with contextlib.suppress(OSError):
            caminho.unlink()
        raise
    os.chmod(caminho, 0o600)


def _filtrar_globais(texto_globais: str, dono: str) -> str:
    padrao_dono = re.compile(
        rf'^\s*CREATE\s+ROLE\s+(?:"{re.escape(dono)}"|{re.escape(dono)})\s*;\s*$',
        re.IGNORECASE,
    )
    return "".join(ln for ln in texto_globais.splitlines(keepends=True) if not padrao_dono.match(ln))


def _gerar_despejos(sessao: SessaoPg, pasta_backup: Path, prefixo: str) -> DespejoBanco:
    caminho_dump = pasta_backup / f"{prefixo}.dump"
    caminho_globais = pasta_backup / f"{prefixo}.globals.sql"
    fd_dump = os.open(caminho_dump, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd_dump, "wb") as arq_dump:
            proc_dump = subprocess.run(
                [
                    sessao.docker_bin,
                    "exec",
                    sessao.conteiner,
                    "pg_dump",
                    "-U",
                    sessao.alvo.dono,
                    "-d",
                    sessao.alvo.base,
                    "-Fc",
                ],
                stdout=arq_dump,
                stderr=subprocess.PIPE,
                timeout=_TIMEOUT_OPERACAO_PG_S,
                check=False,
            )
    except Exception:
        with contextlib.suppress(OSError):
            caminho_dump.unlink()
        raise

    if proc_dump.returncode != 0:
        with contextlib.suppress(OSError):
            caminho_dump.unlink()
        detalhe = _sanitizar_texto(proc_dump.stderr.decode("utf-8", errors="replace")) or "pg_dump falhou"
        raise _falha_subida(
            sessao.alvo.slug,
            "pg_dump",
            f"pg_dump -Fc falhou em '{sessao.alvo.slug}': {detalhe}",
            "Verifique a saúde do banco e espaço em disco antes de repetir.",
            detalhe=detalhe,
        )
    os.chmod(caminho_dump, 0o600)

    proc_globais = _rodar_cmd(
        [sessao.docker_bin, "exec", sessao.conteiner, "pg_dumpall", "-U", sessao.alvo.dono, "--globals-only"],
        timeout=_TIMEOUT_DOCKER_S,
    )
    if proc_globais.returncode != 0:
        detalhe = _sanitizar_texto(proc_globais.stderr.decode("utf-8", errors="replace")) or "pg_dumpall falhou"
        raise _falha_subida(
            sessao.alvo.slug,
            "pg_dumpall",
            f"pg_dumpall --globals-only falhou em '{sessao.alvo.slug}': {detalhe}",
            "Confira as permissões de superusuário do dono do banco.",
            detalhe=detalhe,
        )
    globais_filtrados = _filtrar_globais(proc_globais.stdout.decode("utf-8"), sessao.alvo.dono)
    _gravar_arquivo_0600(caminho_globais, globais_filtrados.encode("utf-8"))
    role_settings_sql = _psql_texto(sessao, _SQL_EXPORTAR_ROLE_SETTINGS, "exportar-pg_db_role_setting")
    return DespejoBanco(
        caminho_dump=caminho_dump,
        caminho_globais=caminho_globais,
        role_settings_sql=role_settings_sql,
    )


def _garantir_volume_vazio(docker_bin: str, pedido: PedidoSubida) -> None:
    check = _rodar_cmd(
        [
            docker_bin,
            "run",
            "--rm",
            "--network",
            "none",
            "-v",
            f"{pedido.volume}:/check:ro",
            "--entrypoint",
            "sh",
            pedido.imagem,
            "-c",
            "ls -A /check",
        ],
        timeout=_TIMEOUT_DOCKER_S,
    )
    if check.returncode != 0:
        detalhe = _sanitizar_texto(check.stderr.decode("utf-8", errors="replace"))
        raise _falha_subida(
            pedido.banco,
            "volume-check",
            f"Não foi possível inspecionar conteúdo do volume '{pedido.volume}': {detalhe}",
            "Verifique o volume no Docker antes de repetir.",
            detalhe=detalhe,
        )
    if check.stdout.decode("utf-8", errors="replace").strip():
        raise _falha_subida(
            pedido.banco,
            "volume-nao-vazio",
            f"Volume alvo '{pedido.volume}' já existe e não está vazio.",
            "Informe um volume novo ou use --recriar-volume se o volume alvo estiver fora de uso.",
            detalhe=pedido.volume,
        )


def _remover_volume_sem_uso(
    docker_bin: str,
    pedido: PedidoSubida,
    volumes_origem: frozenset[str],
) -> None:
    if pedido.volume in volumes_origem:
        raise _falha_subida(
            pedido.banco,
            "volume-origem",
            f"Recusado remover '{pedido.volume}': é volume montado no contêiner origem.",
            "Informe um volume novo diferente do volume do PostgreSQL 16.",
            detalhe=pedido.volume,
        )
    em_uso = _rodar_cmd([docker_bin, "ps", "-a", "--filter", f"volume={pedido.volume}", "-q"])
    if em_uso.returncode != 0 or em_uso.stdout.decode("utf-8", errors="replace").strip():
        raise _falha_subida(
            pedido.banco,
            "volume-em-uso",
            f"Volume alvo '{pedido.volume}' está referenciado por contêiner e não pode ser recriado.",
            "Desmonte o contêiner que referencia o volume antes de usar --recriar-volume.",
            detalhe=pedido.volume,
        )
    proc_rm = _rodar_cmd([docker_bin, "volume", "rm", pedido.volume])
    if proc_rm.returncode != 0:
        detalhe = _sanitizar_texto(proc_rm.stderr.decode("utf-8", errors="replace"))
        raise _falha_subida(
            pedido.banco,
            "volume-remover",
            f"Falha ao remover volume sem uso '{pedido.volume}': {detalhe}",
            "Verifique o estado do volume no Docker antes de repetir.",
            detalhe=detalhe,
        )


def _preparar_volume_alvo(
    docker_bin: str,
    pedido: PedidoSubida,
    projeto_compose: str,
    volumes_origem: frozenset[str],
) -> tuple[str, bool]:
    if pedido.modo == "ensaio":
        vol_temp = f"pf-virada-ensaio-{pedido.banco}-{secrets.token_hex(4)}"
        proc = _rodar_cmd([docker_bin, "volume", "create", vol_temp])
        if proc.returncode != 0:
            detalhe = _sanitizar_texto(proc.stderr.decode("utf-8", errors="replace"))
            raise _falha_subida(
                pedido.banco,
                "volume-temp",
                f"Não foi possível criar volume temporário '{vol_temp}': {detalhe}",
                "Verifique o daemon Docker antes de repetir.",
                detalhe=detalhe,
            )
        return vol_temp, True

    if _rodar_cmd([docker_bin, "volume", "inspect", pedido.volume]).returncode == 0:
        if pedido.recriar_volume:
            _remover_volume_sem_uso(docker_bin, pedido, volumes_origem)
        else:
            _garantir_volume_vazio(docker_bin, pedido)
            return pedido.volume, False

    cmd = [docker_bin, "volume", "create"]
    if projeto_compose:
        prefixo = f"{projeto_compose}_"
        nome_compose = pedido.volume.removeprefix(prefixo) if pedido.volume.startswith(prefixo) else pedido.volume
        cmd.extend(
            [
                "--label",
                f"com.docker.compose.project={projeto_compose}",
                "--label",
                f"com.docker.compose.volume={nome_compose}",
            ]
        )
    cmd.append(pedido.volume)
    proc_criar = _rodar_cmd(cmd)
    if proc_criar.returncode != 0:
        detalhe = _sanitizar_texto(proc_criar.stderr.decode("utf-8", errors="replace"))
        raise _falha_subida(
            pedido.banco,
            "volume-criar",
            f"Não foi possível criar volume alvo '{pedido.volume}': {detalhe}",
            "Verifique o daemon Docker antes de repetir.",
            detalhe=detalhe,
        )
    return pedido.volume, True


def _pausar_conteineres(docker_bin: str, nomes: Sequence[str], banco_slug: str) -> list[str]:
    parados: list[str] = []
    for nome in nomes:
        insp = _rodar_cmd([docker_bin, "inspect", "-f", "{{.State.Running}}", nome])
        if insp.returncode != 0:
            raise _falha_subida(
                banco_slug,
                "pausar",
                f"Contêiner '{nome}' informado em --pausar não existe.",
                "Informe apenas contêineres existentes em --pausar.",
                detalhe=nome,
            )
        if insp.stdout.decode("utf-8", errors="replace").strip() != "true":
            continue
        stop = _rodar_cmd([docker_bin, "stop", "-t", "30", nome], timeout=_TIMEOUT_STOP_APP_S)
        if stop.returncode != 0:
            detalhe = _sanitizar_texto(stop.stderr.decode("utf-8", errors="replace"))
            raise _falha_subida(
                banco_slug,
                "pausar",
                f"Falha ao pausar contêiner '{nome}': {detalhe}",
                "Confira o estado do contêiner antes de repetir.",
                detalhe=detalhe,
            )
        parados.append(nome)
    return parados


def _religar_conteineres(docker_bin: str, nomes: Sequence[str]) -> None:
    for nome in reversed(nomes):
        with contextlib.suppress(subprocess.SubprocessError):
            _rodar_cmd([docker_bin, "start", nome], timeout=_TIMEOUT_DOCKER_S)


def _subir_conteiner_temp(
    docker_bin: str,
    alvo: AlvoBanco,
    imagem: str,
    volume: str,
    pasta_backup: Path,
) -> str:
    nome_ctr = f"pf-virada-pg18-{alvo.slug}-{secrets.token_hex(4)}"
    fd, caminho_env_str = tempfile.mkstemp(prefix="pf-pg18-", suffix=".env", dir=str(pasta_backup))
    caminho_env = Path(caminho_env_str)
    try:
        os.chmod(caminho_env, 0o600)
        conteudo_env = (
            f"POSTGRES_USER={alvo.dono}\n"
            f"POSTGRES_DB={alvo.base}\n"
            f"POSTGRES_PASSWORD={secrets.token_urlsafe(24)}\n"
            "POSTGRES_INITDB_ARGS=--data-checksums\n"
        )
        with os.fdopen(fd, "w", encoding="utf-8") as arq:
            arq.write(conteudo_env)

        proc = _rodar_cmd(
            [
                docker_bin,
                "run",
                "-d",
                "--name",
                nome_ctr,
                "--network",
                "none",
                "--shm-size=512m",
                "--env-file",
                str(caminho_env),
                "-v",
                f"{volume}:/var/lib/postgresql",
                "-v",
                f"{pasta_backup}:{_PASTA_MONTAGEM_DUMP}:ro",
                imagem,
                "postgres",
                "-c",
                "shared_preload_libraries=pg_stat_statements",
                "-c",
                "maintenance_work_mem=512MB",
            ],
            timeout=_TIMEOUT_DOCKER_S,
        )
    finally:
        with contextlib.suppress(OSError):
            caminho_env.unlink()

    if proc.returncode != 0:
        detalhe = _sanitizar_texto(proc.stderr.decode("utf-8", errors="replace"))
        raise _falha_subida(
            alvo.slug,
            "subir-temp",
            f"Falha ao iniciar contêiner temporário PG 18 '{nome_ctr}': {detalhe}",
            "Confira a imagem e os recursos do host antes de repetir.",
            detalhe=detalhe,
        )
    return nome_ctr


def _pg18_aceita_sql(sessao: SessaoPg) -> bool:
    pronto = _rodar_cmd(
        [sessao.docker_bin, "exec", sessao.conteiner, "pg_isready", "-U", sessao.alvo.dono, "-d", sessao.alvo.base]
    )
    if pronto.returncode != 0:
        return False
    teste = _rodar_cmd(_cmd_psql(sessao, "-c", "SELECT 1;"))
    return teste.returncode == 0 and teste.stdout.decode("utf-8", errors="replace").strip() == "1"


def _aguardar_pg18_pronto(sessao: SessaoPg) -> None:
    inicio = time.monotonic()
    while time.monotonic() - inicio < _TIMEOUT_PRONTO_S:
        insp = _rodar_cmd([sessao.docker_bin, "inspect", "-f", "{{.State.Running}}", sessao.conteiner])
        if insp.returncode != 0 or insp.stdout.decode("utf-8", errors="replace").strip() != "true":
            logs = _rodar_cmd([sessao.docker_bin, "logs", "--tail", "40", sessao.conteiner])
            detalhe = _sanitizar_texto((logs.stdout + logs.stderr).decode("utf-8", errors="replace"))
            raise _falha_subida(
                sessao.alvo.slug,
                "initdb-temp",
                f"Contêiner temporário PG 18 encerrou durante initdb: {detalhe[:300]}",
                "Inspecione o erro de inicialização do PostgreSQL 18.",
                detalhe=detalhe,
            )
        logs = _rodar_cmd([sessao.docker_bin, "logs", sessao.conteiner])
        texto_logs = (logs.stdout + logs.stderr).decode("utf-8", errors="replace")
        if "PostgreSQL init process complete; ready for start up." in texto_logs and _pg18_aceita_sql(sessao):
            return
        time.sleep(1.0)

    raise _falha_subida(
        sessao.alvo.slug,
        "aguardar-temp",
        f"Contêiner temporário PG 18 não ficou pronto em {_TIMEOUT_PRONTO_S}s.",
        "Verifique carga de disco/CPU no host antes de repetir.",
        detalhe="timeout",
    )


def _restaurar_e_analisar(sessao: SessaoPg, despejo: DespejoBanco) -> tuple[float, float]:
    t0 = time.monotonic()
    globais_sql = despejo.caminho_globais.read_text(encoding="utf-8")
    if globais_sql.strip():
        _psql_texto(sessao, globais_sql, "restaurar-globais")

    proc_restore = _rodar_cmd(
        [
            sessao.docker_bin,
            "exec",
            sessao.conteiner,
            "pg_restore",
            "-U",
            sessao.alvo.dono,
            "-d",
            sessao.alvo.base,
            "-j",
            str(_RESTORE_JOBS),
            "--exit-on-error",
            f"{_PASTA_MONTAGEM_DUMP}/{despejo.caminho_dump.name}",
        ],
        timeout=_TIMEOUT_OPERACAO_PG_S,
    )
    if proc_restore.returncode != 0:
        detalhe = _sanitizar_texto(proc_restore.stderr.decode("utf-8", errors="replace")) or "pg_restore falhou"
        raise _falha_subida(
            sessao.alvo.slug,
            "pg_restore",
            f"pg_restore falhou em '{sessao.alvo.slug}': {detalhe}",
            "Inspecione o erro de restauração antes de virar este banco.",
            detalhe=detalhe,
        )

    if despejo.role_settings_sql.strip():
        _psql_texto(sessao, despejo.role_settings_sql, "reaplicar-pg_db_role_setting")
    restauracao_s = time.monotonic() - t0

    t_ana = time.monotonic()
    proc_ana = _rodar_cmd(
        [
            sessao.docker_bin,
            "exec",
            sessao.conteiner,
            "vacuumdb",
            "-U",
            sessao.alvo.dono,
            "-d",
            sessao.alvo.base,
            "--analyze-only",
            "-j",
            str(_RESTORE_JOBS),
        ],
        timeout=_TIMEOUT_OPERACAO_PG_S,
    )
    if proc_ana.returncode != 0:
        detalhe = _sanitizar_texto(proc_ana.stderr.decode("utf-8", errors="replace")) or "ANALYZE falhou"
        raise _falha_subida(
            sessao.alvo.slug,
            "analyze",
            f"ANALYZE falhou em '{sessao.alvo.slug}': {detalhe}",
            "Inspecione o erro do ANALYZE antes de repetir.",
            detalhe=detalhe,
        )
    return restauracao_s, time.monotonic() - t_ana


def _erros_gatilhos_casa(origem: RetratoBanco, destino: RetratoBanco) -> list[str]:
    if len(destino.gatilhos_adiados) != _CASA_GATILHOS_ESPERADOS:
        msg = (
            f"gatilhos AFTER adiados em casa={len(destino.gatilhos_adiados)} "
            f"(esperado {_CASA_GATILHOS_ESPERADOS})"
        )
        return [msg]
    if destino.gatilhos_adiados != origem.gatilhos_adiados:
        return ["definição dos 6 gatilhos AFTER adiados divergiu em casa"]
    return []


def _conferir_paridade(alvo: AlvoBanco, origem: RetratoBanco, destino: RetratoBanco) -> None:
    regras: tuple[tuple[bool, str], ...] = (
        (destino.versao_num < _PG_MAJOR_MINIMO, f"versão destino {destino.versao} ({destino.versao_num}) < 18"),
        (destino.data_checksums != "on", f"data_checksums={destino.data_checksums} (esperado on)"),
        (
            destino.schema_migrations != origem.schema_migrations,
            f"schema_migrations divergiu (origem={origem.schema_migrations}, destino={destino.schema_migrations})",
        ),
        (
            destino.tabelas_usuario != origem.tabelas_usuario,
            f"tabelas de usuário divergiram (origem={origem.tabelas_usuario}, destino={destino.tabelas_usuario})",
        ),
        (destino.papeis != origem.papeis, f"papéis divergiram (origem={origem.papeis}, destino={destino.papeis})"),
        (
            destino.role_settings != origem.role_settings,
            f"pg_db_role_setting divergiu (origem={origem.role_settings}, destino={destino.role_settings})",
        ),
        (
            destino.extensoes != origem.extensoes,
            f"extensões divergiram (origem={origem.extensoes}, destino={destino.extensoes})",
        ),
    )
    erros = [msg for falhou, msg in regras if falhou]
    if alvo.slug == "casa":
        erros.extend(_erros_gatilhos_casa(origem, destino))
    if erros:
        resumo = "; ".join(erros)
        raise _falha_subida(
            alvo.slug,
            "conferencia",
            f"Conferência pós-restauração falhou em '{alvo.slug}': {resumo}",
            "Corrija a divergência antes de virar o banco; o PG 16 permanece intacto.",
            detalhe=resumo,
        )


def _parar_temp_com_checkpoint(sessao: SessaoPg) -> None:
    _psql_texto(sessao, "CHECKPOINT;\n", "checkpoint", timeout=_TIMEOUT_STOP_DB_S)
    proc_stop = _rodar_cmd([sessao.docker_bin, "stop", "-t", "60", sessao.conteiner], timeout=_TIMEOUT_STOP_DB_S)
    if proc_stop.returncode != 0:
        detalhe = _sanitizar_texto(proc_stop.stderr.decode("utf-8", errors="replace"))
        raise _falha_subida(
            sessao.alvo.slug,
            "docker-stop",
            f"Falha ao parar contêiner temporário PG 18 com segurança: {detalhe}",
            "Inspecione o contêiner temporário antes de promover o volume.",
            detalhe=detalhe,
        )


def _retrato_para_dict(retrato: RetratoBanco) -> dict[str, Any]:
    return {
        "versao": retrato.versao,
        "data_checksums": retrato.data_checksums,
        "schema_migrations": retrato.schema_migrations,
        "tabelas_usuario": retrato.tabelas_usuario,
        "papeis": list(retrato.papeis),
        "role_settings": list(retrato.role_settings),
        "extensoes": list(retrato.extensoes),
        "gatilhos_adiados": len(retrato.gatilhos_adiados),
    }


def _montar_resultado_subida(resumo: ResumoExecucao) -> dict[str, Any]:
    return {
        "ato": "subir-major",
        "modo": resumo.pedido.modo,
        "banco": resumo.alvo.slug,
        "conteiner_origem": resumo.alvo.conteiner,
        "imagem": resumo.pedido.imagem,
        "volume": resumo.volume,
        "pausados": list(resumo.pausados),
        "dump": str(resumo.caminho_dump),
        "tamanho_banco_bytes": resumo.tamanho_banco_bytes,
        "livre_docker_bytes": resumo.livre_docker_bytes,
        "origem": _retrato_para_dict(resumo.origem),
        "destino": _retrato_para_dict(resumo.destino),
        "tempos_s": {
            "despejo": round(resumo.tempos.despejo, 2),
            "restauracao": round(resumo.tempos.restauracao, 2),
            "analise": round(resumo.tempos.analise, 2),
            "conferencia": round(resumo.tempos.conferencia, 2),
            "total": round(resumo.tempos.total, 2),
        },
    }


def _verificar_teto_ensaio(pedido: PedidoSubida, total_s: float) -> None:
    if pedido.modo == "ensaio" and pedido.teto_min is not None and total_s > pedido.teto_min * 60.0:
        raise _falha_subida(
            pedido.banco,
            "teto-min",
            (
                f"Tempo total do ensaio ({total_s / 60.0:.2f} min) superou o teto "
                f"de {pedido.teto_min:g} min em '{pedido.banco}'."
            ),
            "Não inicie a virada deste banco sem reduzir a janela ou ampliar o teto aprovado.",
            detalhe=f"total_s={round(total_s, 2)} teto_min={pedido.teto_min}",
        )


def _volumes_montados(info_origem: Mapping[str, Any]) -> frozenset[str]:
    mounts = info_origem.get("Mounts") or []
    return frozenset(str(m.get("Name")) for m in mounts if isinstance(m, dict) and m.get("Name"))


def _executar_subida(pedido: PedidoSubida, env: Mapping[str, str]) -> dict[str, Any]:
    alvo = _resolver_banco(pedido.banco, env)
    docker_bin = _garantir_docker()
    info_origem = _inspecionar_conteiner_origem(docker_bin, alvo)
    projeto_compose = str((info_origem.get("Config", {}).get("Labels") or {}).get("com.docker.compose.project") or "").strip()
    sessao_origem = SessaoPg(docker_bin=docker_bin, conteiner=alvo.conteiner, alvo=alvo)

    pasta_backup = _preparar_pasta_backup(env, alvo.slug)
    _garantir_imagem(docker_bin, pedido.imagem, alvo.slug)
    tamanho_bytes, livre_docker = _verificar_disco_e_md5(sessao_origem, pasta_backup)
    volume_usado, volume_criado = _preparar_volume_alvo(
        docker_bin, pedido, projeto_compose, _volumes_montados(info_origem)
    )

    pausados: list[str] = []
    nome_ctr_temp = ""
    caminho_globais: Path | None = None
    sucesso = False

    try:
        inicio_total = time.monotonic()
        if pedido.modo == "preparar-volume" and pedido.pausar:
            pausados = _pausar_conteineres(docker_bin, pedido.pausar, alvo.slug)

        retrato_origem = _coletar_retrato(sessao_origem, "origem")
        prefixo = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{pedido.modo}"

        t_dump = time.monotonic()
        despejo = _gerar_despejos(sessao_origem, pasta_backup, prefixo)
        caminho_globais = despejo.caminho_globais
        despejo_s = time.monotonic() - t_dump

        nome_ctr_temp = _subir_conteiner_temp(docker_bin, alvo, pedido.imagem, volume_usado, pasta_backup)
        sessao_dest = SessaoPg(docker_bin=docker_bin, conteiner=nome_ctr_temp, alvo=alvo)
        _aguardar_pg18_pronto(sessao_dest)
        restauracao_s, analise_s = _restaurar_e_analisar(sessao_dest, despejo)

        t_conf = time.monotonic()
        retrato_destino = _coletar_retrato(sessao_dest, "destino")
        _conferir_paridade(alvo, retrato_origem, retrato_destino)
        conferencia_s = time.monotonic() - t_conf

        if pedido.modo == "preparar-volume":
            _parar_temp_com_checkpoint(sessao_dest)

        total_s = time.monotonic() - inicio_total
        _verificar_teto_ensaio(pedido, total_s)
        sucesso = True
        return _montar_resultado_subida(
            ResumoExecucao(
                pedido=pedido,
                alvo=alvo,
                volume=volume_usado if pedido.modo == "preparar-volume" else None,
                pausados=tuple(pausados),
                caminho_dump=despejo.caminho_dump,
                tamanho_banco_bytes=tamanho_bytes,
                livre_docker_bytes=livre_docker,
                origem=retrato_origem,
                destino=retrato_destino,
                tempos=TemposSubida(despejo_s, restauracao_s, analise_s, conferencia_s, total_s),
            )
        )
    finally:
        if caminho_globais is not None:
            with contextlib.suppress(OSError):
                caminho_globais.unlink()
        if nome_ctr_temp:
            with contextlib.suppress(subprocess.SubprocessError):
                _rodar_cmd([docker_bin, "rm", "-f", nome_ctr_temp], timeout=_TIMEOUT_DOCKER_S)
        if pedido.modo == "ensaio" or (not sucesso and volume_criado):
            with contextlib.suppress(subprocess.SubprocessError):
                _rodar_cmd([docker_bin, "volume", "rm", "-f", volume_usado], timeout=_TIMEOUT_DOCKER_S)
        if not sucesso and pausados:
            _religar_conteineres(docker_bin, pausados)


def _construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ops migrar subir-major",
        description=(
            "Ensaia ou prepara volume nomeado para virada de versão maior do PostgreSQL "
            "nos modos ensaio e preparar-volume."
        ),
    )
    parser.add_argument("banco", help="slug do banco declarado (ex: eventos, rastreador, casa, rag)")
    parser.add_argument(
        "modo",
        choices=("ensaio", "preparar-volume"),
        help="modo de execução: ensaio (temporário) ou preparar-volume (popula volume alvo)",
    )
    parser.add_argument("--imagem", required=True, help="imagem pinada do PostgreSQL 18 (ex: postgres:18.7-trixie)")
    parser.add_argument("--teto-min", type=float, default=None, help="teto de tempo total em minutos (modo ensaio)")
    parser.add_argument("--volume", default="", help="nome do volume Docker alvo (obrigatório em preparar-volume)")
    parser.add_argument(
        "--pausar",
        action="append",
        default=[],
        help="contêiner(es) a pausar antes do despejo final em preparar-volume (separados por vírgula)",
    )
    parser.add_argument(
        "--recriar-volume",
        action="store_true",
        help="remove o volume alvo antes de popular, somente se não estiver em uso por nenhum contêiner",
    )
    parser.add_argument("--json", action="store_true", help="emite o resultado estruturado em JSON")
    return parser


def _falhar_uso(mensagem: str) -> None:
    sys.stderr.write(f"ops migrar subir-major: erro: {mensagem}; consulte --help\n")
    raise SystemExit(2)


def _validar_modo(ns: argparse.Namespace, volume: str) -> None:
    if ns.modo == "preparar-volume":
        if not volume or not _RE_VOLUME.match(volume):
            _falhar_uso("--volume válido é obrigatório em preparar-volume")
        if ns.teto_min is not None:
            _falhar_uso("--teto-min só se aplica ao modo ensaio")
        return
    if volume:
        _falhar_uso("--volume não se aplica ao modo ensaio")
    if ns.pausar or ns.recriar_volume:
        _falhar_uso("--pausar e --recriar-volume só se aplicam ao modo preparar-volume")
    if ns.teto_min is not None and ns.teto_min <= 0:
        _falhar_uso("--teto-min deve ser maior que zero")


def _validar_pausar(entradas: Sequence[str]) -> tuple[str, ...]:
    pausar_lista: list[str] = []
    for item in entradas:
        for nome in str(item).split(","):
            limpo = nome.strip()
            if not limpo:
                continue
            if not _RE_CONTEINER.match(limpo):
                _falhar_uso(f"nome de contêiner inválido em --pausar: {limpo}")
            if limpo not in pausar_lista:
                pausar_lista.append(limpo)
    return tuple(pausar_lista)


def _validar_pedido(ns: argparse.Namespace) -> PedidoSubida:
    banco = str(ns.banco).strip().removeprefix("banco:")
    imagem = str(ns.imagem).strip()
    if not _RE_IMAGEM.match(imagem):
        _falhar_uso(f"imagem inválida: {imagem}")
    volume = str(ns.volume or "").strip()
    _validar_modo(ns, volume)
    return PedidoSubida(
        banco=banco,
        modo=str(ns.modo),
        imagem=imagem,
        teto_min=ns.teto_min,
        volume=volume,
        pausar=_validar_pausar(ns.pausar),
        recriar_volume=bool(ns.recriar_volume),
        em_json=bool(ns.json),
    )


def _imprimir_texto(res: Mapping[str, Any], verbo: str) -> None:
    tempos = res["tempos_s"]
    orig = res["origem"]
    dest = res["destino"]
    vol_txt = f" · volume={res['volume']}" if res.get("volume") else ""
    sys.stdout.write(
        f"{verbo} subir-major ({res['modo']}): {res['banco']} · "
        f"{orig['versao']} -> {dest['versao']} · checksums={dest['data_checksums']} · "
        f"migracoes={dest['schema_migrations']} · tabelas={dest['tabelas_usuario']} · "
        f"papeis={len(dest['papeis'])} · role_settings={len(dest['role_settings'])}"
        f"{vol_txt}\n"
    )
    sys.stdout.write(
        f"  tempos: despejo={tempos['despejo']}s · restauracao={tempos['restauracao']}s · "
        f"analise={tempos['analise']}s · conferencia={tempos['conferencia']}s · total={tempos['total']}s\n"
    )
    sys.stdout.write(f"  dump: {res['dump']}\n")
    if res.get("pausados"):
        sys.stdout.write(f"  pausados: {', '.join(res['pausados'])}\n")


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada CLI do orquestrador de subida de versão maior."""
    env = os.environ
    args_lista = list(argv) if argv is not None else sys.argv[1:]
    if "--ajuda" in args_lista or "ajuda" in args_lista:
        args_lista = ["--help"]
    ns = _construir_parser().parse_args(args_lista)
    pedido = _validar_pedido(ns)
    verbo_nome = (env.get("PF_VERBO_NOME") or "ops migrar").strip()

    try:
        resultado = _executar_subida(pedido, env)
    except ErroMigracao as exc:
        return migrador._emitir_erro(exc, env)

    if pedido.em_json:
        verbo = (env.get("VERBO_ATUAL") or "ops").strip() or "ops"
        ato = (env.get("ATO_ATUAL") or "migrar").strip() or "migrar"
        envelope = migrador.anexar_desfecho_sucesso(resultado, verbo=verbo, ato=ato)
        sys.stdout.write(json.dumps(envelope, ensure_ascii=False) + "\n")
    else:
        _imprimir_texto(resultado, verbo_nome)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
