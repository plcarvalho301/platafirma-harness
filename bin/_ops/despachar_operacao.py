"""Executor local de pipelines operacionais sem artefato compilado em `ops despachar pipeline`.

Cobre os slugs de `SLUGS_OPERACIONAIS` na forma canônica
`ops despachar pipeline <slug> [--param chave=valor ...] [--json] [-- <args>...]`.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_BIN_DIR = Path(__file__).resolve().parent.parent
_RAIZ_REPO = _BIN_DIR.parent
if str(_RAIZ_REPO / "lib") not in sys.path:
    sys.path.insert(0, str(_RAIZ_REPO / "lib"))

import raizes
from _ops.copiar_lousas import executar as _executar_copia_lousas
from cliente_io.recusa import Recusa, escrever_lista
from dependencias_gabarito import executar_coleta_cli as _executar_dependencias_coleta

SLUGS_BACKUP = frozenset({"backup", "restaurar-backup"})
SLUGS_LOUSA = frozenset({"copiar-lousas"})
SLUGS_DEPENDENCIAS = frozenset({"dependencias-coleta"})
SLUGS_PROJECOES = frozenset({"compilar-projecoes", "reverter-projecoes"})
SLUGS_PECA = frozenset(
    {
        "diagrama", "despejo-caderno", "carga-baldes-legados", "carga-acervo-obras",
        "carga-acervo-tesauro", "carga-acervo-leitura", "corte-acervo", "posto-gerador",
        "rodador-de-bateria", "sintonia", "frases-da-pratica",
    }
)
# O verbo motor fica fora da lista de tools da porta, e é por aqui que a cadeira o chama.
SLUGS_MOTOR = frozenset({"motor"})
SLUGS_OPERACIONAIS = (
    SLUGS_BACKUP | SLUGS_LOUSA | SLUGS_DEPENDENCIAS | SLUGS_PROJECOES | SLUGS_PECA | SLUGS_MOTOR
)
_PARAMS_MOTOR = frozenset({"args", "entrada"})
_PARAMS_COMPILAR_PROJECOES = frozenset({"forcar", "ensaio", "bancada", "arvore", "raiz", "revisao"})
_PARAMS_REVERTER_PROJECOES = frozenset({"raiz"})
_ESPERA_TRAVA_PADRAO_S = 900
_PASSO_TRAVA_S = 0.2
_TIMEOUT_GIT_S = 5
_SAIDA_ENGANO = 1
_SAIDA_USO = 2
_SAIDA_DEPENDENCIA = 3
_SAIDA_NEGADA = 4
_SAIDA_VERSAO = 5
_CODIGO_DA_PARADA = {
    _SAIDA_ENGANO: "pipeline-parou-por-inexistente",
    _SAIDA_USO: "pipeline-parou-por-regra",
    _SAIDA_DEPENDENCIA: "pipeline-parou-por-falha",
    _SAIDA_NEGADA: "pipeline-parou-por-politica",
    _SAIDA_VERSAO: "pipeline-parou-sem-certeza",
}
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
    fatos: dict[str, str] | None = None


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
                fatos=erro.fatos or {},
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


def _rodar_backup(slug: str, cmd: list[str], *, env: dict[str, str] | None = None) -> int:
    try:
        proc = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=_TIMEOUT_EXEC_S,
        )
    except subprocess.TimeoutExpired:
        return _recusar(
            _ErroLocal(
                5,
                "tempo-esgotado",
                f"ops despachar pipeline {slug}",
                " ".join(cmd[:3]),
                f"execução local passou do teto de {_TIMEOUT_EXEC_S}s",
                "verifique o estado da instância e tente de novo",
            )
        )
    if proc.returncode == 0:
        if proc.stderr:
            sys.stderr.write(proc.stderr)
        if proc.stdout:
            sys.stdout.write(proc.stdout)
        return 0
    linhas_err = [ln.strip() for ln in (proc.stderr or "").splitlines() if ln.strip()]
    detalhe = " | ".join(linhas_err[-6:]) if linhas_err else (proc.stdout or "").strip()[:400]
    detalhe = detalhe or f"pipeline {slug} saiu {proc.returncode}"
    if proc.returncode in (2, 4):
        return _recusar(
            _ErroLocal(
                2,
                "parametro-invalido",
                f"ops despachar pipeline {slug}",
                detalhe[:200],
                detalhe,
                "corrija os parâmetros informados e repita",
            )
        )
    return _recusar(
        _ErroLocal(
            3,
            "dependencia-sem-resposta",
            f"ops despachar pipeline {slug}",
            detalhe[:200],
            detalhe,
            f"corrija a falha reportada em {slug} e repita",
            fatos={"motivo": detalhe},
        )
    )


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
    return _rodar_backup(slug, cmd, env=env)


def _separar_args(valor: Any) -> list[str]:
    if isinstance(valor, list):
        return [str(x) for x in valor]
    return shlex.split(valor) if isinstance(valor, str) else []


def _executar_motor(params: dict[str, Any], extra_pos: list[str], *, como_json: bool) -> int:
    desconhecidos = sorted(set(params) - _PARAMS_MOTOR)
    if desconhecidos:
        return _recusar(
            _ErroLocal(
                2,
                "parametro-invalido",
                "ops despachar pipeline motor",
                ", ".join(desconhecidos),
                f"parâmetro(s) não aceito(s) em motor: {', '.join(desconhecidos)}",
                "passe a chamada do motor em --param args='<ato> <particao>' e o texto de entrada em --param entrada",
                "ops despachar motor --param args=--help",
            )
        )
    args = _separar_args(params.get("args")) + extra_pos
    if como_json and "--json" not in args:
        args.append("--json")
    entrada = params.get("entrada")
    if entrada is not None and not isinstance(entrada, str):
        entrada = json.dumps(entrada, ensure_ascii=False)
    return _executar_peca_estruturada("motor", [sys.executable, str(_BIN_DIR / "motor"), *args], entrada)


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
    args_peca = _separar_args(params.get("args")) + extra_pos
    if args_peca:
        cmd.append("--")
        cmd.extend(args_peca)
    if slug not in {
        "rodador-de-bateria",
        "sintonia",
        "carga-acervo-obras",
        "carga-acervo-tesauro",
        "carga-acervo-leitura",
        "corte-acervo",
    }:
        return _rodar_subprocesso(cmd)
    return _executar_peca_estruturada(slug, cmd)


def _executar_peca_estruturada(slug: str, cmd: list[str], entrada: str | None = None) -> int:
    try:
        proc = subprocess.run(
            cmd,
            input=entrada,
            capture_output=True,
            text=True,
            check=False,
            timeout=_TIMEOUT_EXEC_S,
        )
    except subprocess.TimeoutExpired:
        return _recusar(
            _ErroLocal(
                5,
                "tempo-esgotado",
                f"ops despachar pipeline {slug}",
                slug,
                f"execução local passou do teto de {_TIMEOUT_EXEC_S}s",
                "repita a chamada para continuar a rodada em aberto",
            )
        )
    # A medição que acusa diferença sai 1 com o laudo na saída padrão: ele acompanha a recusa.
    if proc.stdout:
        sys.stdout.write(proc.stdout)
        sys.stdout.flush()
    if proc.returncode == 0:
        if proc.stderr:
            sys.stderr.write(proc.stderr)
        return 0
    linhas_err = [
        ln.strip()
        for ln in (proc.stderr or "").splitlines()
        if ln.strip() and not ln.strip().startswith(("peça: ", "peça saiu "))
    ]
    detalhe = " | ".join(linhas_err[-6:]) if linhas_err else (proc.stdout or "").strip()[:400]
    detalhe = detalhe or f"peça {slug} saiu {proc.returncode}"
    return _recusar_falha_peca(slug, proc.returncode, detalhe)


def _recusar_falha_peca(slug: str, returncode: int, detalhe: str) -> int:
    """Repete a saída da peça, com o motivo dela no campo que o código leva até quem chamou."""
    saida = returncode if returncode in _CODIGO_DA_PARADA else _SAIDA_VERSAO
    proximo = f"ops despachar {slug} --param args=--help"
    return _recusar(
        _ErroLocal(
            saida,
            _CODIGO_DA_PARADA[saida],
            f"ops despachar pipeline {slug}",
            detalhe[:200],
            detalhe,
            detalhe,
            proximo=proximo,
            fatos={"orientacao": detalhe, "proxima_chamada": proximo},
        )
    )


@contextlib.contextmanager
def _trava_troca_projecoes(slug: str) -> Iterator[None]:
    """Serializa ativação e reversão de projeções na mesma trava `.troca.lock` da promoção."""
    pontos = raizes.instancia() / "var" / "release"
    pontos.mkdir(parents=True, exist_ok=True)
    lock_arq = pontos / ".troca.lock"
    dono_arq = pontos / ".troca.dono"
    espera_s = max(1, int(os.environ.get("PF_TROCA_ESPERA") or _ESPERA_TRAVA_PADRAO_S))
    limite = time.monotonic() + espera_s
    with lock_arq.open("a+", encoding="utf-8") as fh:
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if time.monotonic() >= limite:
                    dono = (
                        dono_arq.read_text(encoding="utf-8").strip()
                        if dono_arq.is_file()
                        else "dono desconhecido"
                    )
                    raise TimeoutError(
                        f"troca no host em andamento há mais de {espera_s}s ({dono})"
                    ) from exc
                time.sleep(_PASSO_TRAVA_S)
        try:
            cadeira = os.environ.get("PF_CADEIRA") or "?"
            agora = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            dono_arq.write_text(
                f"projecoes {slug} · pid {os.getpid()} · cadeira {cadeira} · desde {agora}\n",
                encoding="utf-8",
            )
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _resolver_bancada_harness(chave: str) -> tuple[Path | None, int | None]:
    try:
        raiz_b = raizes.bancada()
    except (raizes.BancadaNaoDeclarada, raizes.BancadaProibida) as exc:
        return None, _recusar(
            _ErroLocal(
                3,
                "dependencia-sem-resposta",
                "ops despachar pipeline compilar-projecoes",
                chave,
                "bancada declarada é obrigatória ao usar --param bancada=<card>",
                str(exc),
            )
        )
    limpa = chave.removeprefix("platafirma-harness@").strip()
    cadeira = os.environ.get("PF_CADEIRA", "").strip()
    for prefixo in ("claudinho-", "claudinha-"):
        if cadeira.startswith(prefixo):
            cadeira = cadeira[len(prefixo) :]
    base_wt = raiz_b / "wt" / "platafirma-harness"
    direto = base_wt / limpa
    if (direto / ".git").exists():
        return direto, None
    if cadeira:
        cand = base_wt / cadeira / limpa
        if (cand / ".git").exists():
            return cand, None
    achadas = (
        sorted(p for p in base_wt.glob(f"*/{limpa}") if (p / ".git").exists())
        if base_wt.is_dir()
        else []
    )
    if len(achadas) == 1:
        return achadas[0], None
    return None, _recusar(
        _ErroLocal(
            2,
            "parametro-invalido",
            "ops despachar pipeline compilar-projecoes",
            f"bancada={chave}",
            "--param bancada exige uma bancada aberta de platafirma-harness",
            f"nenhuma bancada única encontrada para '{limpa}' em {base_wt}",
            "dev estado bancada platafirma-harness",
        )
    )


def _resolver_revisao_arvore(arvore: Path, informada: str) -> str:
    if informada:
        return informada
    try:
        proc = subprocess.run(
            ["git", "-C", str(arvore), "rev-parse", "--short=12", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=_TIMEOUT_GIT_S,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "local"


def _resolver_arvore_projecoes(params: dict[str, Any]) -> tuple[Path | None, int | None]:
    arvore_param = str(params.get("arvore") or "").strip()
    bancada_param = str(params.get("bancada") or "").strip()
    if arvore_param and bancada_param:
        return None, _recusar(
            _ErroLocal(
                2,
                "parametro-invalido",
                "ops despachar pipeline compilar-projecoes",
                "arvore, bancada",
                "--param arvore e --param bancada não podem ser combinados",
                "informe apenas um deles ou omita ambos para usar a release atual",
            )
        )
    if arvore_param:
        arvore = Path(arvore_param)
        if not arvore.is_dir():
            return None, _recusar(
                _ErroLocal(
                    2,
                    "parametro-invalido",
                    "ops despachar pipeline compilar-projecoes",
                    f"arvore={arvore_param}",
                    "--param arvore deve apontar um diretório existente do harness",
                    f"diretório inexistente: {arvore_param}",
                )
            )
        return arvore, None
    if bancada_param:
        return _resolver_bancada_harness(bancada_param)
    return _RAIZ_REPO, None


def _montar_cmd_compilar_projecoes(
    params: dict[str, Any],
    *,
    como_json: bool,
) -> tuple[list[str] | None, Path | None, bool, int | None]:
    desconhecidos = sorted(set(params) - _PARAMS_COMPILAR_PROJECOES)
    if desconhecidos:
        return None, None, False, _recusar(
            _ErroLocal(
                2,
                "parametro-invalido",
                "ops despachar pipeline compilar-projecoes",
                ", ".join(desconhecidos),
                f"parâmetro(s) não aceito(s) em compilar-projecoes: {', '.join(desconhecidos)}",
                f"use apenas: {', '.join(sorted(_PARAMS_COMPILAR_PROJECOES))}",
            )
        )
    forcar, err_f = _interpretar_booleano(params.get("forcar", False), "forcar")
    if err_f is not None:
        return None, None, False, err_f
    ensaio, err_e = _interpretar_booleano(params.get("ensaio", False), "ensaio")
    if err_e is not None:
        return None, None, False, err_e
    arvore, err_arv = _resolver_arvore_projecoes(params)
    if err_arv is not None or arvore is None:
        return None, None, False, err_arv
    revisao = _resolver_revisao_arvore(arvore, str(params.get("revisao") or "").strip())
    cmd = [
        sys.executable,
        "-m",
        "projecoes.compilador",
        "compilar",
        "--arvore",
        str(arvore),
        "--revisao",
        revisao,
    ]
    raiz_param = str(params.get("raiz") or "").strip()
    if raiz_param:
        cmd.extend(["--raiz", raiz_param])
    if ensaio:
        cmd.append("--ensaio")
    else:
        cmd.append("--ativar")
    if forcar:
        cmd.append("--forcar")
    if como_json:
        cmd.append("--json")
    return cmd, arvore, ensaio, None


def _traduzir_erro_projecoes(slug: str, rc: int, detalhe: str) -> int:
    msg = detalhe or f"projecoes.compilador saiu com código {rc}"
    if rc == _SAIDA_DEPENDENCIA:
        return _recusar(
            _ErroLocal(
                _SAIDA_DEPENDENCIA,
                "dependencia-sem-resposta",
                f"ops despachar pipeline {slug}",
                msg,
                "leitor único ou banco indisponível sem projeção ativa para herdar",
                msg,
                "ops verificar instancia stack:leitor-escritor",
            )
        )
    if rc == _SAIDA_VERSAO:
        return _recusar(
            _ErroLocal(
                5,
                "guarda-contrato-desconhecido",
                f"ops despachar pipeline {slug}",
                msg,
                "versão de formato de projeção desconhecida",
                msg,
                "ops despachar --help",
            )
        )
    return _recusar(
        _ErroLocal(
            4,
            "projecao-invalida",
            f"ops despachar pipeline {slug}",
            msg,
            "compilação ou reversão de projeção recusada mantendo a cópia ativa intacta",
            msg,
            "ops despachar pipeline compilar-projecoes --param ensaio=true",
        )
    )


def _executar_projecoes(slug: str, params: dict[str, Any], *, como_json: bool) -> int:
    if slug == "compilar-projecoes":
        cmd, arvore, ensaio, err = _montar_cmd_compilar_projecoes(params, como_json=como_json)
        if err is not None or cmd is None or arvore is None:
            return err or 2
        precisa_trava = not ensaio
    else:
        desconhecidos = sorted(set(params) - _PARAMS_REVERTER_PROJECOES)
        if desconhecidos:
            return _recusar(
                _ErroLocal(
                    2,
                    "parametro-invalido",
                    "ops despachar pipeline reverter-projecoes",
                    ", ".join(desconhecidos),
                    f"parâmetro(s) não aceito(s) em reverter-projecoes: {', '.join(desconhecidos)}",
                    "omita parâmetros ou passe apenas --param raiz=<diretorio>",
                )
            )
        arvore = _RAIZ_REPO
        cmd = [sys.executable, "-m", "projecoes.compilador", "reverter"]
        raiz_param = str(params.get("raiz") or "").strip()
        if raiz_param:
            cmd.extend(["--raiz", raiz_param])
        if como_json:
            cmd.append("--json")
        precisa_trava = True

    env = dict(os.environ)
    caminhos_py = [str(arvore / "lib"), str(_RAIZ_REPO / "lib")]
    if env.get("PYTHONPATH"):
        caminhos_py.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(caminhos_py)

    ctx_trava = _trava_troca_projecoes(slug) if precisa_trava else contextlib.nullcontext()
    try:
        with ctx_trava:
            proc = subprocess.run(
                cmd,
                env=env,
                capture_output=True,
                text=True,
                check=False,
                timeout=_TIMEOUT_EXEC_S,
            )
    except TimeoutError as exc:
        return _recusar(
            _ErroLocal(
                3,
                "dependencia-sem-resposta",
                f"ops despachar pipeline {slug}",
                ".troca.lock",
                "trava de troca de produção ocupada acima do prazo",
                str(exc),
            )
        )
    except subprocess.TimeoutExpired:
        return _recusar(
            _ErroLocal(
                5,
                "tempo-esgotado",
                f"ops despachar pipeline {slug}",
                "projecoes.compilador",
                f"execução local passou do teto de {_TIMEOUT_EXEC_S}s",
                "verifique o estado da instância e tente de novo",
            )
        )
    if proc.returncode != 0:
        bruto = (proc.stderr or proc.stdout).strip()
        linhas_proj = [ln.strip() for ln in bruto.splitlines() if ln.strip().startswith("projecoes:")]
        detalhe = "\n".join(linhas_proj) if linhas_proj else bruto
        return _traduzir_erro_projecoes(slug, proc.returncode, detalhe)
    if proc.stderr:
        sys.stderr.write(proc.stderr)
    if proc.stdout:
        sys.stdout.write(proc.stdout)
    return 0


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
                f"informe um destes: {', '.join(sorted(SLUGS_OPERACIONAIS))}",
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
                f"use um pipeline compilado ou um destes: {', '.join(sorted(SLUGS_OPERACIONAIS))}",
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
    if slug in SLUGS_PROJECOES:
        if extra_pos:
            return _recusar_extra_pos(slug, extra_pos[0], "passe parâmetros com --param chave=valor")
        return _executar_projecoes(slug, params, como_json=como_json)
    if slug in SLUGS_MOTOR:
        return _executar_motor(params, extra_pos, como_json=como_json)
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
