"""Ensaio de provas de stack em bancada descartável (`ops ensaiar instancia stack:<slug>`)."""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_LIB_DIR = Path(__file__).resolve().parents[2] / "lib"
if str(_LIB_DIR) not in sys.path:
    sys.path.insert(0, str(_LIB_DIR))

from _ops.ensaiar_banco_v2 import executar_ensaio_banco_v2, imprimir_texto_banco_v2
from cliente_io.recusa import Recusa, escrever
from desfechante import Fatos, resolver

_RE_CARD_SEGURO = re.compile(r"^[A-Za-z0-9._-]+$")
_IMAGEM_PG_RASTREADOR = "postgres:18.7-trixie"
_IMAGEM_API_RASTREADOR = "platafirma/rastreador-api:local"
_TIMEOUT_PURO_S = 60
_TIMEOUT_INIT_DB_S = 90
_TIMEOUT_SELF_CHECK_S = 180
_TIMEOUT_DOCKER_CMD_S = 30
_MAX_SAIDA_ERRO = 2000

MODULOS_PUROS_RASTREADOR: tuple[str, ...] = (
    "authn.py",
    "balde.py",
    "balde_carga.py",
    "borda.py",
    "comentario_carga.py",
    "comentario_reconverte.py",
    "compromisso.py",
    "dora.py",
    "figura.py",
    "logica.py",
    "lote.py",
    "maquina.py",
    "metrica.py",
    "numeracao.py",
    "projecao.py",
)


@dataclass(frozen=True, slots=True)
class ResultadoProva:
    """Resultado de uma prova executada no ensaio."""

    nome: str
    ok: bool
    exit_code: int
    duracao_s: float
    saida: str

    def como_dict(self) -> dict[str, Any]:
        return {
            "nome": self.nome,
            "ok": self.ok,
            "exit_code": self.exit_code,
            "duracao_s": round(self.duracao_s, 3),
            "saida": self.saida,
        }


class ErroEnsaioStack(Exception):
    """Recusa ou indisponibilidade controlada durante o ensaio da stack."""

    def __init__(self, saida: int, codigo: str, recebido: str, regra: str, cura: str) -> None:
        super().__init__(regra)
        self.saida = saida
        self.codigo = codigo
        self.recebido = recebido
        self.regra = regra
        self.cura = cura


def _env_docker(env: Mapping[str, str]) -> dict[str, str]:
    out = dict(env)
    if not out.get("DOCKER_HOST"):
        out["DOCKER_HOST"] = f"unix:///run/user/{os.getuid()}/docker.sock"
    return out


def _env_puro(env: Mapping[str, str]) -> dict[str, str]:
    limpo = {
        k: v
        for k, v in env.items()
        if not k.startswith(("POSTGRES_", "PF_", "OLARIA_", "CASA_PG_", "FILA_REDIS_"))
    }
    limpo["PYTHONDONTWRITEBYTECODE"] = "1"
    return limpo


def _resolver_arvore_rastreador(card: str, env: Mapping[str, str]) -> tuple[Path, str]:
    release_raiz = Path(env.get("PF_RELEASE_RAIZ") or "/opt/platafirma")
    if not card:
        arvore = (release_raiz / "current" / "rastreador").resolve()
        if not (arvore / "api").is_dir():
            raise ErroEnsaioStack(
                3,
                "dependencia-sem-resposta",
                str(arvore),
                "release servida de platafirma-rastreador ausente",
                "confira /opt/platafirma/current/rastreador antes de ensaiar",
            )
        return arvore, "release"

    card_limpo = card.strip().lstrip("#")
    if not card_limpo or not _RE_CARD_SEGURO.match(card_limpo) or ".." in card_limpo:
        raise ErroEnsaioStack(
            2,
            "uso-invalido",
            card,
            "identificador de bancada inválido em --bancada",
            "informe o identificador do card sem barras nem '..' (ex.: --bancada dt-2075)",
        )
    raiz_bancadas = Path(env.get("PF_BANCADA") or (Path.home() / "AI"))
    arvore = (raiz_bancadas / "wt" / "platafirma-rastreador" / card_limpo).resolve()
    if not (arvore / "api").is_dir():
        raise ErroEnsaioStack(
            1,
            "alvo-inexistente",
            f"platafirma-rastreador:{card_limpo}",
            f"bancada de platafirma-rastreador não encontrada em {arvore}",
            f"abra a bancada com `dev abrir bancada platafirma-rastreador {card_limpo}`",
        )
    return arvore, f"bancada:{card_limpo}"


def _resolver_python_rastreador(env: Mapping[str, str]) -> str:
    release_raiz = Path(env.get("PF_RELEASE_RAIZ") or "/opt/platafirma")
    cand = release_raiz / "current" / "venv" / "rastreador" / "bin" / "python"
    if cand.is_file() and os.access(cand, os.X_OK):
        return str(cand)
    return sys.executable


def _selecionar_modulos_puros(api_dir: Path, pedidos: Sequence[str]) -> list[str]:
    if not pedidos:
        return [m for m in MODULOS_PUROS_RASTREADOR if (api_dir / m).is_file()]
    escolhidos: list[str] = []
    for raw in pedidos:
        nome = raw.strip().removeprefix("api/")
        if not nome.endswith(".py"):
            nome = f"{nome}.py"
        if "/" in nome or ".." in nome or nome == "app.py":
            raise ErroEnsaioStack(
                2,
                "uso-invalido",
                raw,
                "módulo puro inválido em --modulo",
                "informe o nome de um módulo puro de api/ (ex.: --modulo logica)",
            )
        if not (api_dir / nome).is_file():
            raise ErroEnsaioStack(
                1,
                "alvo-inexistente",
                f"api/{nome}",
                f"módulo api/{nome} não existe na árvore alvo",
                "confira os arquivos de api/ antes de repetir o ensaio",
            )
        if nome not in escolhidos:
            escolhidos.append(nome)
    return escolhidos


def _resumir_saida(stdout: str, stderr: str) -> str:
    partes = [p.strip() for p in (stdout, stderr) if p and p.strip()]
    texto = "\n".join(partes)
    if len(texto) > _MAX_SAIDA_ERRO:
        return texto[-_MAX_SAIDA_ERRO:]
    return texto


def _rodar_modulos_puros(
    arvore: Path,
    modulos: Sequence[str],
    env: Mapping[str, str],
) -> list[ResultadoProva]:
    py = _resolver_python_rastreador(env)
    api_dir = arvore / "api"
    env_exec = _env_puro(env)
    resultados: list[ResultadoProva] = []
    for mod in modulos:
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                [py, mod],
                cwd=api_dir,
                env=env_exec,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_TIMEOUT_PURO_S,
                check=False,
            )
            dur = time.monotonic() - t0
            resultados.append(
                ResultadoProva(
                    nome=f"api/{mod}",
                    ok=proc.returncode == 0,
                    exit_code=proc.returncode,
                    duracao_s=dur,
                    saida=_resumir_saida(proc.stdout, proc.stderr),
                )
            )
        except subprocess.TimeoutExpired:
            resultados.append(
                ResultadoProva(
                    nome=f"api/{mod}",
                    ok=False,
                    exit_code=124,
                    duracao_s=time.monotonic() - t0,
                    saida=f"tempo esgotado após {_TIMEOUT_PURO_S}s",
                )
            )
    return resultados


def _aguardar_db_bancada(docker_bin: str, db_ctr: str, env_dk: Mapping[str, str]) -> tuple[bool, str]:
    prazo = time.monotonic() + _TIMEOUT_INIT_DB_S
    while time.monotonic() < prazo:
        insp = subprocess.run(
            [docker_bin, "inspect", "-f", "{{.State.Running}}", db_ctr],
            env=env_dk,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_TIMEOUT_DOCKER_CMD_S,
            check=False,
        )
        if insp.returncode != 0 or insp.stdout.strip() != "true":
            logs = subprocess.run(
                [docker_bin, "logs", "--tail", "120", db_ctr],
                env=env_dk,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_TIMEOUT_DOCKER_CMD_S,
                check=False,
            )
            bruto = "\n".join(p.strip() for p in (logs.stdout, logs.stderr) if p and p.strip())
            erros = [ln for ln in bruto.splitlines() if "ERROR:" in ln or "FATAL:" in ln or "bancada init:" in ln]
            resumo = "\n".join(erros[-25:]) if erros else _resumir_saida(logs.stdout, logs.stderr)
            return False, resumo or "bancada-db parou durante initdb"
        probe = subprocess.run(
            [
                docker_bin,
                "exec",
                db_ctr,
                "psql",
                "-h",
                "127.0.0.1",
                "-U",
                "rastreador",
                "-d",
                "rastreador",
                "-tAc",
                "SELECT 1",
            ],
            env=env_dk,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        if probe.returncode == 0 and probe.stdout.strip() == "1":
            return True, ""
        time.sleep(1.0)
    logs = subprocess.run(
        [docker_bin, "logs", "--tail", "80", db_ctr],
        env=env_dk,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_TIMEOUT_DOCKER_CMD_S,
        check=False,
    )
    return False, _resumir_saida(logs.stdout, logs.stderr) or "tempo esgotado aguardando bancada-db"


def _limpar_docker(docker_bin: str, db_ctr: str, rede: str, env_dk: Mapping[str, str]) -> None:
    subprocess.run(
        [docker_bin, "rm", "-f", db_ctr],
        env=env_dk,
        capture_output=True,
        timeout=_TIMEOUT_DOCKER_CMD_S,
        check=False,
    )
    subprocess.run(
        [docker_bin, "network", "rm", rede],
        env=env_dk,
        capture_output=True,
        timeout=_TIMEOUT_DOCKER_CMD_S,
        check=False,
    )


def _rodar_self_check_integracao(arvore: Path, env: Mapping[str, str]) -> ResultadoProva:
    docker_bin = shutil.which("docker")
    if not docker_bin:
        raise ErroEnsaioStack(
            3,
            "dependencia-sem-resposta",
            "docker",
            "executável docker ausente no PATH",
            "verifique o ambiente Docker rootless antes de ensaiar stack:rastreador",
        )
    init_sh = arvore / "bancada" / "init-db.sh"
    sql_dir = arvore / "sql"
    if not init_sh.is_file() or not sql_dir.is_dir():
        raise ErroEnsaioStack(
            3,
            "dependencia-sem-resposta",
            str(arvore),
            "bancada/init-db.sh ou sql/ ausentes na árvore de platafirma-rastreador",
            "confira a integridade da árvore alvo antes de repetir o ensaio",
        )

    env_dk = _env_docker(env)
    rid = secrets.token_hex(6)
    senha = secrets.token_urlsafe(24)
    rede = f"pf-ensaio-rastreador-{rid}"
    db_ctr = f"pf-ensaio-rastreador-db-{rid}"
    release_raiz = Path(env.get("PF_RELEASE_RAIZ") or "/opt/platafirma")
    politica_dir = Path(env.get("PF_POLITICA_ACESSO") or (release_raiz / "current" / "politica-acesso"))
    projecoes_dir = Path(env.get("PF_PROJECOES_DIR") or (release_raiz / "projecoes"))

    t0 = time.monotonic()
    criou_rede = False
    criou_db = False
    try:
        net = subprocess.run(
            [docker_bin, "network", "create", "--internal", rede],
            env=env_dk,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_TIMEOUT_DOCKER_CMD_S,
            check=False,
        )
        if net.returncode != 0:
            raise ErroEnsaioStack(
                3,
                "dependencia-sem-resposta",
                rede,
                f"falha ao criar rede isolada de ensaio: {_resumir_saida(net.stdout, net.stderr)}",
                "verifique o daemon Docker rootless",
            )
        criou_rede = True

        db_cmd = [
            docker_bin,
            "run",
            "-d",
            "--name",
            db_ctr,
            "--network",
            rede,
            "--network-alias",
            "bancada-db",
            "--tmpfs",
            "/var/lib/postgresql",
            "-e",
            "POSTGRES_DB=rastreador",
            "-e",
            "POSTGRES_USER=rastreador",
            "-e",
            f"POSTGRES_PASSWORD={senha}",
            "-v",
            f"{init_sh}:/docker-entrypoint-initdb.d/00_init.sh:ro",
            "-v",
            f"{sql_dir}:/opt/rastreador-sql:ro",
            _IMAGEM_PG_RASTREADOR,
        ]
        subiu = subprocess.run(
            db_cmd,
            env=env_dk,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_TIMEOUT_DOCKER_CMD_S,
            check=False,
        )
        if subiu.returncode != 0:
            raise ErroEnsaioStack(
                3,
                "dependencia-sem-resposta",
                _IMAGEM_PG_RASTREADOR,
                f"falha ao subir banco descartável: {_resumir_saida(subiu.stdout, subiu.stderr)}",
                f"verifique se a imagem {_IMAGEM_PG_RASTREADOR} está disponível no host",
            )
        criou_db = True

        pronto, err_db = _aguardar_db_bancada(docker_bin, db_ctr, env_dk)
        if not pronto:
            return ResultadoProva(
                nome="api/app.py --self-check",
                ok=False,
                exit_code=1,
                duracao_s=time.monotonic() - t0,
                saida=f"falha ao inicializar sql/ na bancada:\n{err_db}",
            )

        app_cmd = [
            docker_bin,
            "run",
            "--rm",
            "--network",
            rede,
            "-e",
            "POSTGRES_HOST=bancada-db",
            "-e",
            "POSTGRES_PORT=5432",
            "-e",
            "POSTGRES_DB=rastreador",
            "-e",
            "POSTGRES_USER=rastreador",
            "-e",
            f"POSTGRES_PASSWORD={senha}",
            "-e",
            "RASTREADOR_IRRESTRITOS=*",
            "-e",
            "PF_SUJEITOS=/opt/politica-acesso/sujeitos.yaml",
            "-e",
            "PF_CAPACIDADES_ARQUIVO=/opt/projecoes/current/capacidades.json",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            "-v",
            f"{arvore / 'api'}:/app:ro",
        ]
        if politica_dir.is_dir():
            app_cmd.extend(["-v", f"{politica_dir}:/opt/politica-acesso:ro"])
        if projecoes_dir.is_dir():
            app_cmd.extend(["-v", f"{projecoes_dir}:/opt/projecoes:ro"])
        app_cmd.extend([_IMAGEM_API_RASTREADOR, "python", "app.py", "--self-check"])

        try:
            proc = subprocess.run(
                app_cmd,
                env=env_dk,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_TIMEOUT_SELF_CHECK_S,
                check=False,
            )
            return ResultadoProva(
                nome="api/app.py --self-check",
                ok=proc.returncode == 0,
                exit_code=proc.returncode,
                duracao_s=time.monotonic() - t0,
                saida=_resumir_saida(proc.stdout, proc.stderr),
            )
        except subprocess.TimeoutExpired:
            return ResultadoProva(
                nome="api/app.py --self-check",
                ok=False,
                exit_code=124,
                duracao_s=time.monotonic() - t0,
                saida=f"tempo esgotado após {_TIMEOUT_SELF_CHECK_S}s",
            )
    finally:
        if criou_db or criou_rede:
            _limpar_docker(docker_bin, db_ctr, rede, env_dk)


def _construir_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ops ensaiar instancia stack:<slug>", add_help=False)
    p.add_argument("stack")
    p.add_argument("--bancada", default="")
    p.add_argument("--so-puro", action="store_true")
    p.add_argument("--modulo", action="append", default=[])
    p.add_argument("--banco-v2", action="store_true")
    p.add_argument("--json", action="store_true", dest="em_json")
    return p


def _imprimir_texto(relatorio: Mapping[str, Any]) -> None:
    print(f"ensaio stack:{relatorio['stack']} ({relatorio['origem']})")
    for item in relatorio["puros"]:
        marca = "ok" if item["ok"] else f"FALHOU (exit {item['exit_code']})"
        print(f"  - {item['nome']}: {marca} ({item['duracao_s']:.2f}s)")
        if not item["ok"] and item["saida"]:
            for ln in item["saida"].splitlines()[:20]:
                print(f"      {ln}")
    integ = relatorio.get("integracao")
    if integ is not None:
        marca = "ok" if integ["ok"] else f"FALHOU (exit {integ['exit_code']})"
        print(f"  - {integ['nome']}: {marca} ({integ['duracao_s']:.2f}s)")
        if integ["saida"]:
            linhas = integ["saida"].splitlines()
            amostra = linhas if not integ["ok"] else linhas[-4:]
            for ln in amostra[:30]:
                print(f"      {ln}")
    estado = "VERDE" if relatorio["ok"] else "VERMELHO"
    print(f"resultado: {estado} ({relatorio['duracao_s']:.2f}s)")


def _falhar(
    *,
    saida: int,
    codigo: str,
    onde: str,
    recebido: str,
    regra: str = "",
    cura: str = "",
    fatos: Mapping[str, Any] | None = None,
) -> int:
    return escrever(
        Recusa(
            saida=saida,
            codigo=codigo,
            onde=onde,
            recebido=recebido,
            regra=regra,
            cura=cura,
            fatos=fatos or {},
        ),
        verbo="ops",
        ato="ensaiar",
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = _construir_parser()
    try:
        ns, extras = parser.parse_known_args(list(argv) if argv is not None else sys.argv[1:])
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    if extras:
        if extras[0].startswith("-"):
            return _falhar(
                saida=2,
                codigo="flag-desconhecida",
                onde="ops ensaiar instancia stack",
                recebido=extras[0],
                fatos={
                    "flag": extras[0],
                    "aceitas": ["--bancada", "--so-puro", "--modulo", "--banco-v2", "--json"],
                },
            )
        return _falhar(
            saida=2,
            codigo="argumento-excedente",
            onde="ops ensaiar instancia stack",
            recebido=extras[0],
            fatos={"excedente": extras[0]},
        )

    stack = ns.stack.strip().removeprefix("stack:")
    if stack != "rastreador":
        return _falhar(
            saida=2,
            codigo="valor-fora-da-lista",
            onde="ops ensaiar instancia stack",
            recebido=f"stack:{stack}",
            fatos={"campo": "stack", "valor": f"stack:{stack}", "validos": ["stack:rastreador"]},
        )

    if ns.banco_v2 and (ns.so_puro or ns.modulo):
        return _falhar(
            saida=2,
            codigo="combinacao-invalida",
            onde="ops ensaiar instancia stack:rastreador",
            recebido="--banco-v2",
            regra="--banco-v2 não combina com --so-puro nem --modulo",
            cura="execute ops ensaiar instancia stack:rastreador --banco-v2 sem --so-puro/--modulo",
        )

    if ns.banco_v2:
        try:
            arvore, origem = _resolver_arvore_rastreador(ns.bancada, os.environ)
            relatorio_v2 = executar_ensaio_banco_v2(
                arvore,
                origem,
                os.environ,
                env_docker=_env_docker(os.environ),
                python_bin=_resolver_python_rastreador(os.environ),
                erro_cls=ErroEnsaioStack,
            )
        except ErroEnsaioStack as exc:
            return _falhar(
                saida=exc.saida,
                codigo=exc.codigo,
                onde="ops ensaiar instancia stack:rastreador",
                recebido=exc.recebido,
                regra=exc.regra,
                cura=exc.cura,
            )
        ok_v2 = bool(relatorio_v2.get("ok"))
        if ns.em_json:
            if ok_v2:
                desf_ok = resolver(Fatos("ops", "ensaiar", "nenhum", codigo="ok"))
                envelope_v2 = {"desfecho": desf_ok.como_dict()["sessao"]["desfecho"], **relatorio_v2}
                print(json.dumps(envelope_v2, ensure_ascii=False))
            else:
                print(json.dumps(relatorio_v2, ensure_ascii=False))
        else:
            imprimir_texto_banco_v2(relatorio_v2)
        if not ok_v2:
            return _falhar(
                saida=1,
                codigo="regra-violada",
                onde="ops ensaiar instancia stack:rastreador",
                recebido="--banco-v2",
                regra="esquema, carga, sequências, cascata, backup, isolamento e receitas devem concluir sem falha",
                cura="leia o laudo do ensaio --banco-v2, corrija o ponto falho e repita o comando",
            )
        return 0

    t0 = time.monotonic()
    try:
        arvore, origem = _resolver_arvore_rastreador(ns.bancada, os.environ)
        modulos = _selecionar_modulos_puros(arvore / "api", ns.modulo)
        puros = _rodar_modulos_puros(arvore, modulos, os.environ)
        integracao: ResultadoProva | None = None
        if not ns.so_puro:
            integracao = _rodar_self_check_integracao(arvore, os.environ)
    except ErroEnsaioStack as exc:
        return _falhar(
            saida=exc.saida,
            codigo=exc.codigo,
            onde="ops ensaiar instancia stack:rastreador",
            recebido=exc.recebido,
            regra=exc.regra,
            cura=exc.cura,
        )

    ok_puros = all(r.ok for r in puros)
    ok_integ = True if integracao is None else integracao.ok
    ok_geral = ok_puros and ok_integ
    relatorio: dict[str, Any] = {
        "ok": ok_geral,
        "stack": stack,
        "origem": origem,
        "arvore": str(arvore),
        "puros": [r.como_dict() for r in puros],
        "integracao": integracao.como_dict() if integracao is not None else None,
        "duracao_s": round(time.monotonic() - t0, 3),
    }

    if ns.em_json:
        if ok_geral:
            desf_ok = resolver(Fatos("ops", "ensaiar", "nenhum", codigo="ok"))
            envelope = {"desfecho": desf_ok.como_dict()["sessao"]["desfecho"], **relatorio}
            print(json.dumps(envelope, ensure_ascii=False))
        else:
            print(json.dumps(relatorio, ensure_ascii=False))
    else:
        _imprimir_texto(relatorio)

    if not ok_geral:
        falhos = [r.nome for r in puros if not r.ok]
        if integracao is not None and not integracao.ok:
            falhos.append(integracao.nome)
        return _falhar(
            saida=1,
            codigo="regra-violada",
            onde="ops ensaiar instancia stack:rastreador",
            recebido=", ".join(falhos),
            regra="todas as provas puras e o self-check de integração do rastreador devem sair 0",
            cura="corrija as provas ou migrações que falharam e repita ops ensaiar instancia stack:rastreador",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
