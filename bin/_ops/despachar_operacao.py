"""Executor local de pipelines operacionais sem artefato compilado em `ops despachar pipeline`.

Cobre backup, restaurar-backup, copiar-lousas, diagrama, despejo-caderno e posto-gerador na forma
canônica `ops despachar pipeline <slug> [--param chave=valor ...] [--json] [-- <args>...]`.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_BIN_DIR = Path(__file__).resolve().parent.parent
_RAIZ_REPO = _BIN_DIR.parent
if str(_RAIZ_REPO / "lib") not in sys.path:
    sys.path.insert(0, str(_RAIZ_REPO / "lib"))

from _ops.copiar_lousas import executar as _executar_copia_lousas
from cliente_io.recusa import Recusa, escrever_lista
from dependencias_gabarito import executar_coleta_cli as _executar_dependencias_coleta

SLUGS_BACKUP = frozenset({"backup", "restaurar-backup"})
SLUGS_LOUSA = frozenset({"copiar-lousas"})
SLUGS_DEPENDENCIAS = frozenset({"dependencias-coleta"})
SLUGS_PECA = frozenset({"diagrama", "despejo-caderno", "carga-baldes-legados", "posto-gerador"})
SLUGS_OPERACIONAIS = SLUGS_BACKUP | SLUGS_LOUSA | SLUGS_DEPENDENCIAS | SLUGS_PECA
_VERDADEIROS = frozenset({"true", "1", "sim", "yes"})
_FALSOS = frozenset({"false", "0", "nao", "não", "no", ""})
_TIMEOUT_EXEC_S = 660


@dataclass(frozen=True, slots=True)
class _ErroLocal:
    saida: int
    codigo: str
    onde: str
    recebido: str
    regra: str
    cura: str
    proximo: str = "ops despachar --help"


def _recusar(erro: _ErroLocal) -> int:
    escrever_lista(
        [
            Recusa(
                codigo=erro.codigo,
                onde=erro.onde,
                recebido=erro.recebido,
                regra=erro.regra,
                cura=erro.cura,
                proximo=erro.proximo,
                saida=erro.saida,
            )
        ],
        verbo="ops",
        ato="despachar",
    )
    return erro.saida


def _ler_stdin_params() -> tuple[dict[str, Any], int | None]:
    if sys.stdin.isatty():
        return {}, None
    bruto = sys.stdin.read().strip()
    if not bruto:
        return {}, None
    try:
        dados = json.loads(bruto)
    except ValueError as exc:
        return {}, _recusar(
            _ErroLocal(
                2,
                "json-invalido",
                "ops despachar pipeline",
                str(exc),
                "a entrada padrão de ops despachar pipeline precisa ser um objeto JSON válido",
                "envie um objeto JSON com os parâmetros ou use --param chave=valor",
            )
        )
    if not isinstance(dados, dict):
        return {}, _recusar(
            _ErroLocal(
                2,
                "json-invalido",
                "ops despachar pipeline",
                type(dados).__name__,
                "a entrada padrão de ops despachar pipeline deve ser um objeto JSON",
                'envie um objeto JSON como {"alvo": "..."}',
            )
        )
    return dados, None


def _consumir_param(argv: list[str], idx: int) -> tuple[str, str, int, int | None]:
    tok = argv[idx]
    if tok == "--param":
        if idx + 1 >= len(argv):
            return "", "", idx, _recusar(
                _ErroLocal(
                    2,
                    "parametro-invalido",
                    "ops despachar pipeline",
                    "--param",
                    "--param exige chave=valor",
                    "informe --param chave=valor",
                )
            )
        par, prox = argv[idx + 1], idx + 2
    else:
        par, prox = tok.split("=", 1)[1], idx + 1
    if "=" not in par:
        return "", "", prox, _recusar(
            _ErroLocal(
                2,
                "parametro-invalido",
                "ops despachar pipeline",
                par,
                "--param exige o formato chave=valor",
                "informe --param chave=valor",
            )
        )
    chave, valor = par.split("=", 1)
    chave = chave.strip()
    if not chave:
        return "", "", prox, _recusar(
            _ErroLocal(
                2,
                "parametro-invalido",
                "ops despachar pipeline",
                par,
                "nome de parâmetro em --param não pode ser vazio",
                "informe --param chave=valor",
            )
        )
    return chave, valor, prox, None


def _parsear_args(argv: list[str]) -> tuple[dict[str, Any], bool, list[str], int | None]:
    params, err = _ler_stdin_params()
    if err is not None:
        return {}, False, [], err
    como_json = False
    extra_pos: list[str] = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            extra_pos.extend(argv[i + 1 :])
            break
        if tok == "--json":
            como_json = True
            i += 1
        elif tok == "--param" or tok.startswith("--param="):
            chave, valor, i, err_p = _consumir_param(argv, i)
            if err_p is not None:
                return {}, False, [], err_p
            params[chave] = valor
        elif tok.startswith("-"):
            return {}, False, [], _recusar(
                _ErroLocal(
                    2,
                    "flag-desconhecida",
                    "ops despachar pipeline",
                    tok,
                    "opção não reconhecida em ops despachar pipeline",
                    "use --param chave=valor, --json ou -- <args>",
                )
            )
        else:
            extra_pos.append(tok)
            i += 1
    return params, como_json, extra_pos, None


def _interpretar_booleano(valor: Any, nome: str) -> tuple[bool, int | None]:
    if isinstance(valor, bool):
        return valor, None
    texto = str(valor).strip().lower()
    if texto in _VERDADEIROS:
        return True, None
    if texto in _FALSOS:
        return False, None
    return False, _recusar(
        _ErroLocal(
            2,
            "parametro-invalido",
            "ops despachar pipeline restaurar-backup",
            f"{nome}={valor}",
            f"--param {nome} exige true ou false",
            f"informe --param {nome}=true ou omita o parâmetro",
        )
    )


def _rodar_subprocesso(cmd: list[str], *, env: dict[str, str] | None = None) -> int:
    try:
        proc = subprocess.run(cmd, env=env, check=False, timeout=_TIMEOUT_EXEC_S)
    except subprocess.TimeoutExpired:
        return _recusar(
            _ErroLocal(
                5,
                "tempo-esgotado",
                "ops despachar pipeline",
                " ".join(cmd[:3]),
                f"execução local passou do teto de {_TIMEOUT_EXEC_S}s",
                "verifique o estado da instância e tente de novo",
            )
        )
    return proc.returncode


def _executar_backup(slug: str, params: dict[str, Any], *, como_json: bool) -> int:
    alvo = str(params.get("alvo") or "").strip()
    if not alvo:
        return _recusar(
            _ErroLocal(
                2,
                "parametro-ausente",
                f"ops despachar pipeline {slug}",
                "(ausente)",
                f"pipeline {slug} exige --param alvo=<nome>",
                "informe --param alvo=<nome> (alvos em ops listar instancia backups)",
                "ops listar instancia backups",
            )
        )
    script = _BIN_DIR / "_infra" / "backup.py"
    if not script.is_file():
        return _recusar(
            _ErroLocal(
                3,
                "dependencia-sem-resposta",
                f"ops despachar pipeline {slug}",
                str(script),
                "executor bin/_infra/backup.py ausente",
                "verifique a release do harness",
            )
        )
    reg = Path(os.environ.get("INFRA_BACKUPS") or (_RAIZ_REPO / "registro" / "backups.json"))
    if not reg.is_file():
        return _recusar(
            _ErroLocal(
                3,
                "dependencia-sem-resposta",
                f"ops despachar pipeline {slug}",
                str(reg),
                "registro de backups ausente ou ilegível",
                "verifique registro/backups.json na release do harness",
            )
        )
    env = dict(os.environ)
    env["INFRA_BACKUPS_REG"] = str(reg)
    if slug == "backup":
        cmd = [sys.executable, str(script), "rodar", alvo]
    else:
        ensaio, err = _interpretar_booleano(params.get("ensaio", False), "ensaio")
        if err is not None:
            return err
        temporario, err_tmp = _interpretar_booleano(params.get("temporario", False), "temporario")
        if err_tmp is not None:
            return err_tmp
        if ensaio and temporario:
            return _recusar(
                _ErroLocal(
                    2,
                    "parametro-invalido",
                    "ops despachar pipeline restaurar-backup",
                    "ensaio=true, temporario=true",
                    "--param ensaio=true e --param temporario=true não podem ser combinados",
                    "informe apenas --param ensaio=true ou --param temporario=true",
                )
            )
        if not ensaio and not os.environ.get("PF_SUJEITO"):
            return _recusar(
                _ErroLocal(
                    3,
                    "sujeito-ausente",
                    "ops despachar pipeline restaurar-backup",
                    "PF_SUJEITO",
                    "restauração sem --param ensaio=true exige PF_SUJEITO",
                    "rode a partir de sessão autenticada pela porta ou passe --param ensaio=true",
                )
            )
        cmd = [sys.executable, str(script), "restaurar", alvo]
        geracao = str(params.get("geracao") or "").strip()
        if geracao:
            cmd.append(geracao)
        if ensaio:
            cmd.append("--ensaio")
        if temporario:
            cmd.append("--temporario")
    if como_json:
        cmd.append("--json")
    return _rodar_subprocesso(cmd, env=env)


def _executar_peca(slug: str, params: dict[str, Any], extra_pos: list[str]) -> int:
    if not os.environ.get("PF_SUJEITO"):
        return _recusar(
            _ErroLocal(
                3,
                "sujeito-ausente",
                f"ops despachar pipeline {slug}",
                "PF_SUJEITO",
                f"despacho da peça {slug} exige PF_SUJEITO",
                "rode a partir de sessão autenticada pela porta",
            )
        )
    script = _BIN_DIR / "_infra" / "rodar-peca.py"
    if not script.is_file():
        return _recusar(
            _ErroLocal(
                3,
                "dependencia-sem-resposta",
                f"ops despachar pipeline {slug}",
                str(script),
                "executor bin/_infra/rodar-peca.py ausente",
                "verifique a release do harness",
            )
        )
    cmd = [sys.executable, str(script), "rodar", slug]
    bancada = str(params.get("bancada") or "").strip()
    if bancada:
        cmd.extend(["--bancada", bancada])
    args_peca: list[str] = []
    args_param = params.get("args")
    if isinstance(args_param, list):
        args_peca.extend(str(x) for x in args_param)
    elif isinstance(args_param, str) and args_param.strip():
        args_peca.extend(shlex.split(args_param))
    args_peca.extend(extra_pos)
    if args_peca:
        cmd.append("--")
        cmd.extend(args_peca)
    return _rodar_subprocesso(cmd)


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada de `python3 -m _ops.despachar_operacao <slug> [args...]`."""
    tokens = list(sys.argv[1:] if argv is None else argv)
    if not tokens:
        return _recusar(
            _ErroLocal(
                2,
                "argumento-ausente",
                "ops despachar pipeline",
                "(ausente)",
                "ops despachar pipeline exige o slug do pipeline operacional",
                "informe backup, restaurar-backup, copiar-lousas, diagrama, despejo-caderno ou posto-gerador",
            )
        )
    slug, resto = tokens[0], tokens[1:]
    if slug not in SLUGS_OPERACIONAIS:
        return _recusar(
            _ErroLocal(
                2,
                "pipeline-nao-operacional",
                "ops despachar pipeline",
                slug,
                f"slug '{slug}' não é pipeline operacional local",
                "use um pipeline compilado ou um dos seis slugs operacionais",
            )
        )
    params, como_json, extra_pos, err = _parsear_args(resto)
    if err is not None:
        return err
    if slug in SLUGS_BACKUP:
        if extra_pos:
            return _recusar_extra_pos(slug, extra_pos[0], "passe os parâmetros com --param alvo=<nome>")
        return _executar_backup(slug, params, como_json=como_json)
    if slug in SLUGS_LOUSA:
        if extra_pos:
            return _recusar_extra_pos(
                slug, extra_pos[0], "omita argumentos posicionais ou use --param conferir=true"
            )
        return _executar_copia_lousas(params, como_json=como_json)
    if slug in SLUGS_DEPENDENCIAS:
        if extra_pos:
            return _recusar_extra_pos(slug, extra_pos[0], "passe parâmetros opcionais com --param chave=valor")
        return _executar_dependencias_coleta(params, como_json=como_json)
    return _executar_peca(slug, params, extra_pos)


def _recusar_extra_pos(slug: str, recebido: str, cura: str) -> int:
    return _recusar(
        _ErroLocal(
            2,
            "argumento-extra",
            f"ops despachar pipeline {slug}",
            recebido,
            f"pipeline {slug} recebe parâmetros via --param chave=valor",
            cura,
        )
    )


if __name__ == "__main__":
    sys.exit(main())
