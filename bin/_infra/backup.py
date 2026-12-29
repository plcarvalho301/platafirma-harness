#!/usr/bin/env python3
# _infra-backup.py — corpo de `infra backup`. Mede, dispara sob demanda e restaura
# o declarado em registro/backups.json.
# capacidade: infra
# dono: ti
"""Mede, dispara e restaura backups declarados em registro/backups.json.

Sub-atos:
  infra backup [--json]
      Mede presença, idade, piso e gerações de cada alvo declarado.
  infra backup rodar <alvo> [--json]
      Executa o script de backup declarado do alvo na release e confere a geração nova.
  infra backup restaurar <alvo> [<geracao>] [--ensaio] [--json]
      Confere integridade da geração escolhida (default: última), repõe o alvo e confere o conteúdo.
"""
from __future__ import annotations

import glob
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time


def _bytes(p: str) -> int:
    """Bytes reais de conteudo. Diretorio soma recursivo; arquivo e o proprio tamanho."""
    if os.path.isdir(p):
        t = 0
        for raiz, _dirs, arquivos in os.walk(p):
            for f in arquivos:
                try:
                    t += os.path.getsize(os.path.join(raiz, f))
                except OSError:
                    pass
        return t
    try:
        return os.path.getsize(p)
    except OSError:
        return 0


def _h(n: float) -> str:
    """Tamanho legivel (320 B, 4.5 MiB)."""
    for u in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or u == "GiB":
            return "{:.0f} B".format(n) if u == "B" else "{:.1f} {}".format(n, u)
        n /= 1024
    return "{:.1f} GiB".format(n)


class ErroRegistroBackup(Exception):
    """Falha ao ler ou decodificar registro/backups.json."""


def _carregar_registro() -> dict:
    caminho = os.environ.get("INFRA_BACKUPS_REG", "").strip()
    if not caminho:
        raise ErroRegistroBackup("variavel INFRA_BACKUPS_REG ausente")
    try:
        with open(caminho, encoding="utf-8") as fh:
            dados = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ErroRegistroBackup(f"registro ilegivel em {caminho}: {exc}") from exc
    if not isinstance(dados, dict):
        raise ErroRegistroBackup(f"registro invalido em {caminho}: esperado objeto JSON")
    return dados


def _medir_alvo(nome: str, a: dict, agora: float | None = None) -> tuple[dict, bool]:
    agora = time.time() if agora is None else agora
    item = {"alvo": nome, "o_que": a.get("o_que"), "cobertura": a.get("cobertura")}
    ruim = False
    if a.get("cobertura") == "nenhuma":
        item["estado"] = "sem-backup"
    elif a.get("alcance") == "fora":
        item["estado"] = "nao-medivel-daqui"
    else:
        d = os.path.expanduser(a.get("diretorio", ""))
        arqs = sorted(glob.glob(os.path.join(d, a.get("padrao", "*"))), key=os.path.getmtime)
        total = sum(_bytes(f) for f in arqs)
        if not arqs or total == 0:
            item["estado"] = "vazio"
            ruim = True
        else:
            prova = os.path.expanduser(a["log"]) if a.get("log") else arqs[-1]
            if not os.path.exists(prova):
                prova = arqs[-1]
            idade = (agora - os.path.getmtime(prova)) / 86400
            ultimo_bytes = _bytes(arqs[-1])
            piso = int(a.get("piso_bytes") or 0)
            item.update(
                geracoes=len(arqs),
                idade_dias=round(idade, 1),
                ultimo=os.path.basename(arqs[-1]),
                ultimo_caminho=arqs[-1],
                ultimo_mtime=os.path.getmtime(prova),
                bytes=total,
                ultimo_bytes=ultimo_bytes,
            )
            if piso:
                item["piso_bytes"] = piso
            if piso and ultimo_bytes < piso:
                item["estado"] = "abaixo-do-piso"
                ruim = True
            elif idade >= 2:
                item["estado"] = "atrasado"
                ruim = True
            else:
                item["estado"] = "ok"
    return item, ruim


def _formatar_linha_medicao(i: dict) -> str:
    estado = i["estado"]
    if estado in ("ok", "atrasado"):
        det = "{} geracoes, ultima ha {}d com {} (soma {})".format(
            i["geracoes"], i["idade_dias"], _h(i["ultimo_bytes"]), _h(i["bytes"])
        )
    elif estado == "abaixo-do-piso":
        det = "ultima geracao {} com {}, abaixo do piso de {}".format(
            i["ultimo"], _h(i["ultimo_bytes"]), _h(i["piso_bytes"])
        )
    elif estado == "sem-backup":
        det = "declarado sem cobertura — nao propor rotina"
    elif estado == "nao-medivel-daqui":
        det = "roda em conta que este usuario nao alcanca"
    else:
        det = "diretorio declarado sem arquivo do padrao ou com conteudo real de 0 bytes"
    return "{:<18} {:<16} {}".format(estado, i["alvo"], det)


def _cmd_medir(reg: dict, como_json: bool, alvo: str | None = None) -> int:
    alvos_reg = reg.get("alvos") or {}
    agora = time.time()
    if alvo is not None:
        if alvo not in alvos_reg:
            disp = ", ".join(sorted(alvos_reg))
            print(f"backup: alvo desconhecido: {alvo}\nalvos declarados: {disp}", file=sys.stderr)
            return 1
        item, eh_ruim = _medir_alvo(alvo, alvos_reg[alvo], agora)
        item.pop("ultimo_caminho", None)
        item.pop("ultimo_mtime", None)
        if como_json:
            print(json.dumps(item, ensure_ascii=False))
        else:
            print(_formatar_linha_medicao(item))
        return 1 if eh_ruim else 0
    saida, ruim = [], 0
    for nome, a in sorted(alvos_reg.items()):
        item, eh_ruim = _medir_alvo(nome, a, agora)
        item.pop("ultimo_caminho", None)
        item.pop("ultimo_mtime", None)
        if eh_ruim:
            ruim += 1
        saida.append(item)
    if como_json:
        print(json.dumps({"alvos": saida}, ensure_ascii=False))
    else:
        for i in saida:
            print(_formatar_linha_medicao(i))
    return 1 if ruim else 0


def _alvos_com(reg: dict, campo: str) -> list[str]:
    return sorted(
        nome
        for nome, a in (reg.get("alvos") or {}).items()
        if a.get(campo) and a.get("cobertura") != "nenhuma" and a.get("alcance") != "fora"
    )


def _cmd_rodar(reg: dict, args: list[str], como_json: bool) -> int:
    alvos = reg.get("alvos") or {}
    pos = [a for a in args if not a.startswith("--")]
    flags = [a for a in args if a.startswith("--")]
    if flags or len(pos) != 1:
        disp = ", ".join(_alvos_com(reg, "script"))
        print(f"uso: infra backup rodar <alvo> [--json]\nalvos com script: {disp}", file=sys.stderr)
        return 2
    nome = pos[0]
    if nome not in alvos:
        disp = ", ".join(_alvos_com(reg, "script"))
        print(f"infra backup rodar: alvo desconhecido: {nome}\nalvos com script: {disp}", file=sys.stderr)
        return 1
    alvo = alvos[nome]
    if alvo.get("cobertura") == "nenhuma" or alvo.get("alcance") == "fora" or not alvo.get("script"):
        print(
            f"infra backup rodar: alvo '{nome}' nao tem script local executavel (cobertura={alvo.get('cobertura')}, alcance={alvo.get('alcance')})",
            file=sys.stderr,
        )
        return 4

    release_raiz = os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current")
    script_rel = alvo["script"]
    script_abs = script_rel if os.path.isabs(script_rel) else os.path.join(release_raiz, script_rel)
    if not os.path.isfile(script_abs):
        print(f"infra backup rodar: script declarado ausente: {script_abs}", file=sys.stderr)
        return 3

    antes, _ = _medir_alvo(nome, alvo)
    antes_ultimo = antes.get("ultimo")
    antes_mtime = antes.get("ultimo_mtime") or 0.0
    inicio = time.time()

    cmd = [script_abs] if os.access(script_abs, os.X_OK) else ["bash", script_abs]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        det = (proc.stderr or proc.stdout or "").strip()
        if como_json:
            print(
                json.dumps(
                    {
                        "alvo": nome,
                        "estado": "falhou",
                        "exit_script": proc.returncode,
                        "script": script_abs,
                        "saida": det,
                    },
                    ensure_ascii=False,
                )
            )
        else:
            print(f"infra backup rodar: script de '{nome}' saiu {proc.returncode}: {det}", file=sys.stderr)
        return 1

    # Para alvos com log (espelho), grava o log quando rodado sob demanda para atualizar a prova de idade
    if alvo.get("log"):
        log_path = os.path.expanduser(alvo["log"])
        try:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            with open(log_path, "a", encoding="utf-8") as lf:
                if proc.stdout:
                    lf.write(proc.stdout)
                if proc.stderr:
                    lf.write(proc.stderr)
        except OSError:
            pass

    depois, ruim = _medir_alvo(nome, alvo)
    geracao_nova = (
        depois.get("ultimo") != antes_ultimo
        or (depois.get("ultimo_mtime") or 0.0) > antes_mtime
        or (depois.get("ultimo_mtime") or 0.0) >= inicio - 1.0
    )
    ok = (not ruim) and depois.get("estado") == "ok" and geracao_nova
    resultado = {
        "alvo": nome,
        "estado": "ok" if ok else depois.get("estado", "falhou"),
        "script": script_abs,
        "geracao_nova": geracao_nova,
        "ultimo": depois.get("ultimo"),
        "ultimo_bytes": depois.get("ultimo_bytes"),
        "geracoes": depois.get("geracoes"),
        "saida": (proc.stdout or "").strip(),
    }
    if como_json:
        print(json.dumps(resultado, ensure_ascii=False))
    else:
        if ok:
            print(
                f"ok  {nome}  geracao={resultado['ultimo']}  "
                f"tamanho={_h(resultado['ultimo_bytes'] or 0)}  geracoes={resultado['geracoes']}"
            )
        else:
            print(
                f"falhou  {nome}  estado={resultado['estado']}  geracao_nova={geracao_nova}  "
                f"ultimo={resultado['ultimo']}",
                file=sys.stderr,
            )
    return 0 if ok else 1


def _conferir_dump_gz(caminho: str, piso: int, rodape_prefixo: str) -> tuple[bool, str, int]:
    if not os.path.isfile(caminho):
        return False, f"arquivo ausente: {caminho}", 0
    tamanho = os.path.getsize(caminho)
    if piso and tamanho < piso:
        return False, f"dump com {tamanho} bytes, abaixo do piso de {piso}", tamanho
    ultimas: list[str] = []
    try:
        with gzip.open(caminho, "rt", encoding="utf-8", errors="replace") as gz:
            for linha in gz:
                ultimas.append(linha.rstrip("\r\n"))
                if len(ultimas) > 5:
                    ultimas.pop(0)
    except (OSError, EOFError, gzip.BadGzipFile) as exc:
        return False, f"gzip corrompido: {exc}", tamanho
    if not any(l.startswith(rodape_prefixo) for l in ultimas):
        return False, f"dump sem o rodape esperado ({rodape_prefixo})", tamanho
    return True, "ok", tamanho


def _conferir_arquivo_gz_jsonl(caminho: str) -> tuple[bool, str, int, bytes]:
    if not os.path.isfile(caminho):
        return False, f"arquivo ausente: {caminho}", 0, b""
    try:
        with gzip.open(caminho, "rb") as gz:
            bruto = gz.read()
    except (OSError, EOFError, gzip.BadGzipFile) as exc:
        return False, f"gzip corrompido: {exc}", 0, b""
    linhas = 0
    for idx, raw in enumerate(bruto.splitlines(), start=1):
        txt = raw.decode("utf-8", errors="strict").strip()
        if not txt:
            continue
        try:
            json.loads(txt)
        except ValueError as exc:
            return False, f"linha {idx} invalida no jsonl: {exc}", len(bruto), b""
        linhas += 1
    return True, f"{linhas} linha(s) jsonl", len(bruto), bruto


def _docker_cmd(args: list[str], stdin_bytes: bytes | None = None, stdin_file=None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.setdefault("DOCKER_HOST", f"unix:///run/user/{os.getuid()}/docker.sock")
    if stdin_file is not None:
        return subprocess.run(["docker", *args], stdin=stdin_file, capture_output=True, env=env, timeout=600)
    return subprocess.run(
        ["docker", *args], input=stdin_bytes, capture_output=True, env=env, timeout=600
    )


def _resolver_conteiner(rest: dict) -> tuple[str | None, str]:
    if rest.get("conteiner"):
        nome = rest["conteiner"]
        p = _docker_cmd(["ps", "-q", "--filter", f"name=^/{nome}$"])
        if p.returncode != 0:
            return None, f"docker indisponivel: {p.stderr.decode(errors='replace').strip()}"
        cid = p.stdout.decode().strip()
        if not cid:
            return None, f"conteiner '{nome}' nao esta de pe"
        return nome, ""
    proj, svc = rest.get("projeto"), rest.get("servico")
    p = _docker_cmd(
        [
            "ps",
            "-q",
            "--filter",
            f"label=com.docker.compose.project={proj}",
            "--filter",
            f"label=com.docker.compose.service={svc}",
        ]
    )
    if p.returncode != 0:
        return None, f"docker indisponivel: {p.stderr.decode(errors='replace').strip()}"
    linhas = [l for l in p.stdout.decode().splitlines() if l.strip()]
    if not linhas:
        return None, f"conteiner {proj}/{svc} nao esta de pe"
    if len(linhas) > 1:
        return None, f"mais de um conteiner {proj}/{svc} — nao escolho"
    return linhas[0], ""


def _resolver_geracao(alvo: dict, geracao: str | None) -> tuple[str | None, str]:
    d = os.path.expanduser(alvo.get("diretorio", ""))
    padrao = alvo.get("padrao", "*")
    if not geracao or geracao == "ultima":
        arqs = sorted(glob.glob(os.path.join(d, padrao)), key=os.path.getmtime)
        if not arqs:
            return None, f"nenhuma geracao encontrada em {d} ({padrao})"
        return arqs[-1], ""
    if "/" in geracao or "\\" in geracao or geracao in (".", "..") or ".." in geracao:
        return None, "nome de geracao invalido (nao aceita caminho)"
    caminho = os.path.join(d, geracao)
    if not os.path.exists(caminho):
        return None, f"geracao nao encontrada: {caminho}"
    return caminho, ""


_RE_IDENT_PG = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _identificador_pg(rest: dict, campo: str) -> tuple[str | None, str]:
    valor = rest.get(campo)
    if valor is None:
        return None, ""
    if not isinstance(valor, str) or not _RE_IDENT_PG.fullmatch(valor):
        return None, f"{campo} invalido em restauracao: {valor!r}"
    return valor, ""


def _opcoes_postgres(rest: dict) -> tuple[str | None, str | None, str]:
    database, err = _identificador_pg(rest, "database")
    if err:
        return None, None, err
    schema, err = _identificador_pg(rest, "schema")
    return (None, None, err) if err else (database, schema, "")


def _contar_tabelas_postgres(ctr: str, db_flag: str, schema: str | None) -> tuple[bool, int]:
    sql_q = (
        f"SELECT count(*) FROM information_schema.tables WHERE table_schema = '{schema}'"
        if schema
        else (
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema NOT IN ('pg_catalog','information_schema')"
        )
    )
    p_chk = _docker_cmd(
        ["exec", ctr, "sh", "-c", f'psql -tAc "{sql_q}" -U "$POSTGRES_USER" {db_flag}']
    )
    if p_chk.returncode != 0:
        return False, 0
    linhas = [ln.strip() for ln in p_chk.stdout.decode().splitlines() if ln.strip()]
    tabelas = int(linhas[-1]) if linhas else 0
    return tabelas > 0, tabelas


def _listar_schemas_postgres(ctr: str, db_flag: str) -> tuple[bool, dict[str, int]]:
    sql_q = (
        "SELECT table_schema, count(*) FROM information_schema.tables "
        "WHERE table_schema NOT IN ('pg_catalog','information_schema') "
        "GROUP BY table_schema ORDER BY table_schema"
    )
    p_chk = _docker_cmd(
        ["exec", ctr, "sh", "-c", f'psql -tAF "|" -c "{sql_q}" -U "$POSTGRES_USER" {db_flag}']
    )
    if p_chk.returncode != 0:
        return False, {}
    schemas: dict[str, int] = {}
    for ln in p_chk.stdout.decode(errors="replace").splitlines():
        if "|" not in ln:
            continue
        sch, qtd = ln.split("|", 1)
        sch = sch.strip()
        if sch:
            schemas[sch] = int(qtd.strip() or "0")
    return True, schemas


def _contar_linhas_postgres(
    ctr: str, db_flag: str, tabelas: list[str]
) -> tuple[bool, dict[str, int], str]:
    contagens: dict[str, int] = {}
    for ref in tabelas:
        partes = ref.split(".")
        if len(partes) != 2 or not all(_RE_IDENT_PG.fullmatch(p) for p in partes):
            return False, contagens, f"tabela invalida em conferir_linhas: {ref!r}"
        sch, tab = partes
        p_chk = _docker_cmd(
            [
                "exec",
                ctr,
                "sh",
                "-c",
                f'psql -X -v ON_ERROR_STOP=1 -tAc "SELECT count(*) FROM {sch}.{tab}" -U "$POSTGRES_USER" {db_flag}',
            ]
        )
        if p_chk.returncode != 0:
            det = (
                p_chk.stderr.decode(errors="replace").strip()
                or p_chk.stdout.decode(errors="replace").strip()
            )
            return False, contagens, f"falha ao contar {ref}: {det}"
        linhas = [ln.strip() for ln in p_chk.stdout.decode(errors="replace").splitlines() if ln.strip()]
        contagens[ref] = int(linhas[-1]) if linhas else 0
    return True, contagens, ""


def _executar_ddl_banco(ctr: str, sql: str) -> tuple[bool, str]:
    p = _docker_cmd(
        [
            "exec",
            ctr,
            "sh",
            "-c",
            f'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -c "{sql}"',
        ]
    )
    if p.returncode == 0:
        return True, ""
    det = p.stderr.decode(errors="replace").strip() or p.stdout.decode(errors="replace").strip()
    return False, det


def _restaurar_postgres_temporario(
    nome: str,
    geracao_info: tuple[str, int],
    rest_pg: tuple[str, str | None, list[str]],
    como_json: bool,
) -> int:
    caminho, tam = geracao_info
    ctr, schema, conferir_linhas = rest_pg
    db_tmp = f"pf_tmp_rest_{time.strftime('%Y%m%d_%H%M%S')}_{os.getpid()}"
    ok_cria, err_cria = _executar_ddl_banco(ctr, f"CREATE DATABASE {db_tmp} TEMPLATE template0;")
    if not ok_cria:
        print(f"infra backup restaurar: falha ao criar '{db_tmp}': {err_cria}", file=sys.stderr)
        return 1
    ok_drop = True
    schemas: dict[str, int] = {}
    linhas_cont: dict[str, int] = {}
    try:
        with gzip.open(caminho, "rb") as gz:
            cmd = [
                "exec",
                "-i",
                ctr,
                "sh",
                "-c",
                f'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d {db_tmp}',
            ]
            p_rest = _docker_cmd(cmd, stdin_bytes=gz.read())
        if p_rest.returncode != 0:
            det = (
                p_rest.stderr.decode(errors="replace").strip()
                or p_rest.stdout.decode(errors="replace").strip()
            )
            print(
                f"infra backup restaurar: restauracao temporaria falhou (exit {p_rest.returncode}): {det}",
                file=sys.stderr,
            )
            return 1
        ok_chk, tabelas = _contar_tabelas_postgres(ctr, f"-d {db_tmp}", schema)
        if not ok_chk:
            print(
                f"infra backup restaurar: conferencia temporaria reprovou em '{nome}' (tabelas={tabelas})",
                file=sys.stderr,
            )
            return 1
        _ok_sch, schemas = _listar_schemas_postgres(ctr, f"-d {db_tmp}")
        if conferir_linhas:
            ok_lin, linhas_cont, err_lin = _contar_linhas_postgres(ctr, f"-d {db_tmp}", conferir_linhas)
            if not ok_lin:
                print(
                    f"infra backup restaurar: conferencia de linhas reprovou em '{nome}': {err_lin}",
                    file=sys.stderr,
                )
                return 1
    finally:
        ok_drop, err_drop = _executar_ddl_banco(ctr, f"DROP DATABASE IF EXISTS {db_tmp} WITH (FORCE);")
        if not ok_drop:
            print(f"infra backup restaurar: falha ao apagar '{db_tmp}': {err_drop}", file=sys.stderr)
    if not ok_drop:
        return 1
    res: dict[str, object] = {
        "alvo": nome,
        "estado": "restaurado-temporario",
        "tipo": "postgres",
        "geracao": os.path.basename(caminho),
        "bytes": tam,
        "tabelas": tabelas,
        "banco_temporario": db_tmp,
    }
    if schemas:
        res["schemas"] = schemas
    if linhas_cont:
        res["linhas"] = linhas_cont
    partes = [f"restaurado-temporario  {nome}  geracao={res['geracao']} ({_h(tam)})  tabelas={tabelas}"]
    if schemas:
        partes.append("schemas=" + ",".join(f"{k}:{v}" for k, v in schemas.items()))
    if linhas_cont:
        partes.append("linhas=" + ",".join(f"{k}:{v}" for k, v in linhas_cont.items()))
    print(json.dumps(res, ensure_ascii=False) if como_json else "  ".join(partes))
    return 0


def _cmd_restaurar(reg: dict, args: list[str], como_json: bool) -> int:
    alvos = reg.get("alvos") or {}
    ensaio = "--ensaio" in args
    temporario = "--temporario" in args
    flags_ok = {"--ensaio", "--temporario"}
    pos = [a for a in args if a not in flags_ok and not a.startswith("--")]
    outras_flags = [a for a in args if a.startswith("--") and a not in flags_ok]
    if outras_flags or (ensaio and temporario) or len(pos) < 1 or len(pos) > 2:
        disp = ", ".join(_alvos_com(reg, "restauracao"))
        print(
            f"uso: infra backup restaurar <alvo> [<geracao>|ultima] [--ensaio|--temporario] [--json]\n"
            f"alvos restauraveis: {disp}",
            file=sys.stderr,
        )
        return 2
    nome = pos[0]
    geracao_pedida = pos[1] if len(pos) == 2 else "ultima"
    if nome not in alvos:
        disp = ", ".join(_alvos_com(reg, "restauracao"))
        print(f"infra backup restaurar: alvo desconhecido: {nome}\nalvos restauraveis: {disp}", file=sys.stderr)
        return 1
    alvo = alvos[nome]
    rest = alvo.get("restauracao")
    if alvo.get("cobertura") == "nenhuma" or alvo.get("alcance") == "fora" or not isinstance(rest, dict):
        print(f"infra backup restaurar: alvo '{nome}' nao tem restauracao local declarada", file=sys.stderr)
        return 4

    if not ensaio and not os.environ.get("PF_SUJEITO"):
        print("infra backup restaurar: PF_SUJEITO ausente — mutacao exige identidade", file=sys.stderr)
        return 3

    tipo = rest.get("tipo")
    if temporario and tipo != "postgres":
        print(
            f"uso: infra backup restaurar <alvo> [<geracao>|ultima] [--temporario] [--json]\n"
            f"infra backup restaurar: --temporario exige alvo postgres (alvo '{nome}' tem tipo '{tipo}')",
            file=sys.stderr,
        )
        return 2
    piso = int(alvo.get("piso_bytes") or 0)
    d = os.path.expanduser(alvo.get("diretorio", ""))

    # 1. Selecionar e conferir a geracao antes de tocar no destino
    if tipo in ("postgres", "mariadb"):
        database, schema, err_pg = _opcoes_postgres(rest) if tipo == "postgres" else (None, None, "")
        if err_pg:
            print(f"infra backup restaurar: {err_pg}", file=sys.stderr)
            return 1
        caminho, err = _resolver_geracao(alvo, geracao_pedida)
        if not caminho:
            print(f"infra backup restaurar: {err}", file=sys.stderr)
            return 4 if "nao aceita caminho" in err else 1
        rodape = "-- PostgreSQL database dump complete" if tipo == "postgres" else "-- Dump completed"
        ok_dump, mot, tam = _conferir_dump_gz(caminho, piso, rodape)
        if not ok_dump:
            print(f"infra backup restaurar: geracao recusada ({os.path.basename(caminho)}): {mot}", file=sys.stderr)
            return 1
        ctr, err_ctr = _resolver_conteiner(rest)
        if not ctr:
            print(f"infra backup restaurar: {err_ctr}", file=sys.stderr)
            return 3
        if ensaio:
            res = {
                "alvo": nome,
                "estado": "ensaio-ok",
                "tipo": tipo,
                "geracao": os.path.basename(caminho),
                "bytes": tam,
                "conteiner": ctr,
            }
            if database:
                res["database"] = database
            print(json.dumps(res, ensure_ascii=False) if como_json else f"ensaio-ok  {nome}  geracao={res['geracao']} ({_h(tam)}) -> conteiner={ctr}")
            return 0
        if temporario:
            conferir_linhas = [str(x) for x in (rest.get("conferir_linhas") or []) if str(x).strip()]
            return _restaurar_postgres_temporario(nome, (caminho, tam), (ctr, schema, conferir_linhas), como_json)
        # Restaurar
        db_flag = f"-d {database}" if database else '-d "$POSTGRES_DB"'
        with gzip.open(caminho, "rb") as gz:
            if tipo == "postgres":
                cmd = ["exec", "-i", ctr, "sh", "-c", f'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" {db_flag}']
            else:
                cmd = ["exec", "-i", ctr, "sh", "-c", 'exec mariadb -u"$MARIADB_USER" -p"$MARIADB_PASSWORD" "$MARIADB_DATABASE"']
            p_rest = _docker_cmd(cmd, stdin_bytes=gz.read())
        if p_rest.returncode != 0:
            det = p_rest.stderr.decode(errors="replace").strip() or p_rest.stdout.decode(errors="replace").strip()
            print(f"infra backup restaurar: restauracao de '{nome}' falhou (exit {p_rest.returncode}): {det}", file=sys.stderr)
            return 1
        # Conferencia pos-restauracao
        if tipo == "postgres":
            sql_q = (
                f"SELECT count(*) FROM information_schema.tables WHERE table_schema = '{schema}'"
                if schema
                else "SELECT count(*) FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog','information_schema')"
            )
            p_chk = _docker_cmd(["exec", ctr, "sh", "-c", f'psql -tAc "{sql_q}" -U "$POSTGRES_USER" {db_flag}'])
        else:
            p_chk = _docker_cmd(
                [
                    "exec",
                    ctr,
                    "sh",
                    "-c",
                    'mariadb -Nse "SELECT count(*) FROM information_schema.tables WHERE table_schema = DATABASE()" -u"$MARIADB_USER" -p"$MARIADB_PASSWORD" "$MARIADB_DATABASE"',
                ]
            )
        tabelas = int((p_chk.stdout.decode().strip() or "0").splitlines()[-1]) if p_chk.returncode == 0 else 0
        if p_chk.returncode != 0 or tabelas <= 0:
            print(
                f"infra backup restaurar: conferencia pos-restauracao reprovou em '{nome}' (tabelas={tabelas})",
                file=sys.stderr,
            )
            return 1
        res = {
            "alvo": nome,
            "estado": "restaurado",
            "tipo": tipo,
            "geracao": os.path.basename(caminho),
            "bytes": tam,
            "tabelas": tabelas,
        }
        if database:
            res["database"] = database
        print(json.dumps(res, ensure_ascii=False) if como_json else f"restaurado  {nome}  geracao={res['geracao']} ({_h(tam)})  tabelas={tabelas}")
        return 0

    if tipo == "minio-mirror":
        buckets = list(rest.get("buckets") or [])
        if geracao_pedida not in ("ultima", "") and geracao_pedida not in buckets:
            print(f"infra backup restaurar: bucket desconhecido '{geracao_pedida}' (declarados: {', '.join(buckets)})", file=sys.stderr)
            return 1
        buckets_alvo = [geracao_pedida] if geracao_pedida in buckets else buckets
        presentes = [b for b in buckets_alvo if os.path.isdir(os.path.join(d, b)) and _bytes(os.path.join(d, b)) > 0]
        if not presentes:
            print(f"infra backup restaurar: espelho vazio em {d} para buckets {buckets_alvo}", file=sys.stderr)
            return 1
        mc = os.environ.get("MC_BIN") or shutil.which("mc") or os.path.expanduser("~/.local/bin/mc")
        alias = os.environ.get("MC_ALIAS", "platafirma")
        if not (shutil.which(mc) or os.path.isfile(mc)):
            print(f"infra backup restaurar: cliente mc nao encontrado: {mc}", file=sys.stderr)
            return 3
        total_b = sum(_bytes(os.path.join(d, b)) for b in presentes)
        if ensaio:
            res = {"alvo": nome, "estado": "ensaio-ok", "tipo": tipo, "buckets": presentes, "bytes": total_b}
            print(json.dumps(res, ensure_ascii=False) if como_json else f"ensaio-ok  {nome}  buckets={','.join(presentes)} ({_h(total_b)})")
            return 0
        contagens = {}
        for b in presentes:
            src = os.path.join(d, b)
            p_m = subprocess.run([mc, "mirror", "--overwrite", src, f"{alias}/{b}"], capture_output=True, text=True, timeout=600)
            if p_m.returncode != 0:
                print(f"infra backup restaurar: mc mirror falhou em {b}: {p_m.stderr.strip()}", file=sys.stderr)
                return 1
            p_ls = subprocess.run([mc, "ls", "--recursive", f"{alias}/{b}"], capture_output=True, text=True, timeout=120)
            n_obj = len([l for l in p_ls.stdout.splitlines() if l.strip()]) if p_ls.returncode == 0 else 0
            if p_ls.returncode != 0 or n_obj <= 0:
                print(f"infra backup restaurar: conferencia pos-restauracao reprovou no bucket '{b}'", file=sys.stderr)
                return 1
            contagens[b] = n_obj
        res = {"alvo": nome, "estado": "restaurado", "tipo": tipo, "buckets": contagens, "bytes": total_b}
        print(json.dumps(res, ensure_ascii=False) if como_json else f"restaurado  {nome}  buckets={contagens} ({_h(total_b)})")
        return 0

    if tipo == "arquivo-gz":
        caminho, err = _resolver_geracao(alvo, geracao_pedida)
        if not caminho:
            print(f"infra backup restaurar: {err}", file=sys.stderr)
            return 4 if "nao aceita caminho" in err else 1
        ok_a, mot, tam_desc, bruto = _conferir_arquivo_gz_jsonl(caminho)
        if not ok_a:
            print(f"infra backup restaurar: geracao recusada ({os.path.basename(caminho)}): {mot}", file=sys.stderr)
            return 1
        instancia = os.environ.get("PLATAFIRMA_INSTANCIA", "/srv/platafirma/casa")
        dest_rel = rest["destino"]
        destino = dest_rel if os.path.isabs(dest_rel) else os.path.join(instancia, dest_rel)
        if ensaio:
            res = {
                "alvo": nome,
                "estado": "ensaio-ok",
                "tipo": tipo,
                "geracao": os.path.basename(caminho),
                "bytes_descomprimidos": tam_desc,
                "destino": destino,
                "detalhe": mot,
            }
            print(json.dumps(res, ensure_ascii=False) if como_json else f"ensaio-ok  {nome}  geracao={res['geracao']} ({mot}) -> {destino}")
            return 0
        os.makedirs(os.path.dirname(destino), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(destino), prefix=".restore-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(bruto)
            os.replace(tmp, destino)
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        sha_esperado = hashlib.sha256(bruto).hexdigest()
        sha_gravado = hashlib.sha256(open(destino, "rb").read()).hexdigest()
        if sha_gravado != sha_esperado:
            print(f"infra backup restaurar: divergencia de sha256 apos restaurar {destino}", file=sys.stderr)
            return 1
        res = {
            "alvo": nome,
            "estado": "restaurado",
            "tipo": tipo,
            "geracao": os.path.basename(caminho),
            "bytes_descomprimidos": tam_desc,
            "destino": destino,
            "sha256": sha_gravado,
        }
        print(json.dumps(res, ensure_ascii=False) if como_json else f"restaurado  {nome}  geracao={res['geracao']} ({mot}) -> {destino}")
        return 0

    print(f"infra backup restaurar: tipo de restauracao desconhecido: {tipo}", file=sys.stderr)
    return 5


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    como_json = "--json" in argv
    args = [a for a in argv if a != "--json"]
    try:
        reg = _carregar_registro()
    except ErroRegistroBackup as exc:
        print(f"backup: erro: {exc}", file=sys.stderr)
        return 3
    if not args:
        return _cmd_medir(reg, como_json)
    sub, resto = args[0], args[1:]
    if sub == "rodar":
        return _cmd_rodar(reg, resto, como_json)
    if sub == "restaurar":
        return _cmd_restaurar(reg, resto, como_json)
    if sub == "--alvo" or sub.startswith("--alvo="):
        if sub == "--alvo":
            if len(resto) != 1 or not resto[0] or resto[0].startswith("-"):
                print("uso: ops ler instancia backup:<alvo> [--json] (--alvo exige um nome)", file=sys.stderr)
                return 2
            alvo_val = resto[0]
        else:
            alvo_val = sub.split("=", 1)[1]
            if not alvo_val or resto:
                print("uso: ops ler instancia backup:<alvo> [--json] (--alvo exige um nome)", file=sys.stderr)
                return 2
        return _cmd_medir(reg, como_json, alvo=alvo_val)
    print(
        "uso: ops listar instancia backups [--json] | ops ler instancia backup:<alvo> [--json] | "
        "ops despachar pipeline backup --param alvo=<alvo> | "
        "ops despachar pipeline restaurar-backup --param alvo=<alvo> [--param geracao=<g>] [--param ensaio=true|--param temporario=true]",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
