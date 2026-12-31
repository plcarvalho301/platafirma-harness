"""borda — entrada comum de `<verbo> despachar` e `<verbo> ler execucao` (card #4455, t11).

Todo verbo que declara o ato `despachar` em `registro/porta.yaml` delega a esta peça:
- `<verbo> despachar [<classe>] <chave> [--fan-out <n>] [--pedido <id>] [--json]`, lendo os
  parâmetros da entrada padrão como objeto JSON e o prazo de espera de `PF_PRAZO_S`;
- `<verbo> ler execucao <chave> [--json]`, lendo o estado pelo evento `execucao` na trilha.

Aplica Parse, don't validate na fronteira: verbo sem `despachar` declarado sai `2`
(`ato-nao-declarado`), classe diferente de `pipeline` ou `stdin` que não seja objeto JSON
saem `2` sem chamar o core, e ausência de resposta do core sai `3` (`dependencia-sem-resposta`).
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, TextIO

import yaml
from cliente_io.recusa import Recusa, cortar, escrever

from .cliente import (
    PRAZO_ESPERA_PADRAO_S,
    ConfigClienteDespacho,
    PedidoClienteDespacho,
    RespostaClienteDespacho,
    despachar_pelo_core,
)
from .execucao import (
    PAPEIS,
    SENIORIDADE_SENIOR,
    SENIORIDADES,
    ler_desfechos_delegacao,
    ler_execucao,
    ler_feitas_na_hora,
)

SAIDA_OK = 0
SAIDA_INEXISTENTE = 1
SAIDA_USO = 2
SAIDA_DEPENDENCIA = 3
SAIDA_NEGADA = 4
SAIDA_INDETERMINAVEL = 5

# Código comum que repete a saída do pipeline; o código interno vai na orientação.
_CODIGO_DA_PARADA: dict[int, str] = {
    SAIDA_INEXISTENTE: "pipeline-parou-por-inexistente",
    SAIDA_USO: "pipeline-parou-por-regra",
    SAIDA_DEPENDENCIA: "pipeline-parou-por-falha",
    SAIDA_NEGADA: "pipeline-parou-por-politica",
    SAIDA_INDETERMINAVEL: "pipeline-parou-sem-certeza",
}
_CODIGO_DA_DELEGACAO: dict[int, str] = {
    SAIDA_USO: "delegacao-parou-por-regra",
    SAIDA_DEPENDENCIA: "delegacao-parou-por-falha",
}
_TETO_APONTAMENTOS_NA_FITA = 10
_TETO_RETORNO_DO_PASSO = 600
# A porta conta PF_PRAZO_S desde o começo da chamada, e o core só começa a esperar depois de abrir a
# execução. Sem a folga, a porta desiste antes de a chave da execução chegar a quem chamou.
FOLGA_DA_PORTA_S = 8.0
ESPERA_MINIMA_S = 1.0

REGRA_DECLARACAO_ATO = "ato:despachar §O que o verbo declara para aceitar o despachar?"
REGRA_FORMA_DESPACHAR = "ato:despachar §Qual é a forma?"
REGRA_LEITURA_EXECUCAO = "ato:despachar §Acompanhamento assíncrono por ler execucao"
REGRA_DELEGACAO_UNICA = "2026.4777.r1"
CHAVE_FEITA_NA_HORA = "feita-na-hora"
CLASSES_DESPACHO_ACEITAS: frozenset[str] = frozenset({"pipeline", "delegacao"})

_RE_KEBAB = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_RE_PEDIDO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_RE_PARENTESES = re.compile(r"\([^)]*\)")
_RE_ATOS_DESCRICAO = re.compile(r"(?:^|·|\s)atos:\s*(.+)$", re.IGNORECASE | re.DOTALL)
_MAX_POSICIONAIS_DESPACHAR = 2
_POSICIONAIS_LER_COM_SUBATO = 2


@dataclass(frozen=True, slots=True)
class PedidoBordaDespachar:
    """Chamada validada de `<verbo> despachar [<classe>] <chave>`."""

    verbo: str
    alvo_classe: str
    alvo_chave: str
    parametros: Mapping[str, Any]
    fan_out: int = 1
    pedido_id: str = ""
    prazo_espera_s: float = PRAZO_ESPERA_PADRAO_S
    como_json: bool = False


@dataclass(frozen=True, slots=True)
class PedidoBordaLerExecucao:
    """Chamada validada de `<verbo> ler execucao <chave>`."""

    verbo: str
    chave_execucao: str
    como_json: bool = False
    feitas_na_hora: bool = False
    desfechos: bool = False
    papel: str = ""
    senioridade: str = ""
    desde: str = ""
    ate: str = ""


@dataclass(frozen=True, slots=True)
class AmbienteBordaDespachar:
    """Dependências e fluxos injetáveis da borda comum do `despachar`."""

    porta_yaml: Path | None = None
    config_cliente: ConfigClienteDespacho | None = None
    diretorio_oplog: Path | None = None
    projecoes_dir: Path | None = None
    delegacoes_compiladas: frozenset[str] | None = None
    sujeito: str | None = None
    ident: Mapping[str, Any] = field(default_factory=dict)
    prazo_espera_s: float | None = None
    stdin: TextIO | None = None
    stdout: TextIO | None = None
    stderr: TextIO | None = None
    invocar_core: Callable[..., RespostaClienteDespacho] = despachar_pelo_core


def _caminho_porta_yaml_padrao(amb: AmbienteBordaDespachar) -> Path:
    if amb.porta_yaml is not None:
        return Path(amb.porta_yaml)
    env_yaml = (os.environ.get("PF_PORTA_YAML") or "").strip()
    if env_yaml:
        return Path(env_yaml)
    env_harness = (os.environ.get("PF_HARNESS_DIR") or "").strip()
    if env_harness:
        return Path(env_harness) / "registro" / "porta.yaml"
    raiz_harness = Path(__file__).resolve().parents[2]
    return raiz_harness / "registro" / "porta.yaml"


def _extrair_atos_descricao(descricao: str) -> frozenset[str]:
    corresp = _RE_ATOS_DESCRICAO.search(descricao)
    if corresp is None:
        return frozenset()
    fatias = [
        " ".join(pedaco.split()).strip().rstrip(".")
        for pedaco in re.split(r"[,·;]", _RE_PARENTESES.sub("", corresp.group(1)))
    ]
    return frozenset({tok for item in fatias if item for tok in (item, item.split(" ", 1)[0])})


def _extrair_atos_registro_verbo(porta_yaml: Path, slug: str) -> frozenset[str]:
    arq = porta_yaml.parent / "verbos" / f"{slug}.yaml"
    if not arq.is_file():
        return frozenset()
    try:
        bruto = yaml.safe_load(arq.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return frozenset()
    if not isinstance(bruto, dict):
        return frozenset()
    operacoes = bruto.get("operacoes")
    if not isinstance(operacoes, list):
        return frozenset()
    atos: set[str] = set()
    for op in operacoes:
        if not isinstance(op, dict):
            continue
        nome = str(op.get("nome") or "").strip()
        if nome:
            atos.add(nome)
        aliases = op.get("aliases")
        if isinstance(aliases, list):
            for alias in aliases:
                limpo = str(alias or "").strip()
                if limpo:
                    atos.add(limpo)
    return frozenset(atos)


def verbo_declara_despachar(verbo: str, porta_yaml: Path | None = None) -> bool:
    """Retorna `True` se `verbo` existe em `porta.yaml` e declara o ato `despachar`."""
    arq_yaml = porta_yaml if porta_yaml is not None else _caminho_porta_yaml_padrao(AmbienteBordaDespachar())
    try:
        bruto = yaml.safe_load(arq_yaml.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise Recusa(
            SAIDA_DEPENDENCIA,
            "dependencia-sem-resposta",
            onde=f"{verbo} despachar",
            recebido=str(exc),
            regra=REGRA_DECLARACAO_ATO,
            cura="garanta registro/porta.yaml legível na release do harness",
        ) from exc

    verbos = bruto.get("verbos") if isinstance(bruto, dict) else None
    if not isinstance(verbos, dict):
        raise Recusa(
            SAIDA_DEPENDENCIA,
            "dependencia-sem-resposta",
            onde=f"{verbo} despachar",
            recebido=type(bruto).__name__,
            regra=REGRA_DECLARACAO_ATO,
            cura="garanta o mapa 'verbos' em registro/porta.yaml",
        )

    entrada = verbos.get(verbo)
    if not isinstance(entrada, dict):
        return False

    lista_explicita = entrada.get("atos")
    if isinstance(lista_explicita, list):
        atos = frozenset(str(a).strip() for a in lista_explicita if str(a).strip())
    else:
        atos = _extrair_atos_descricao(str(entrada.get("descricao") or ""))
        if not atos:
            atos = _extrair_atos_registro_verbo(arq_yaml, verbo)
    return "despachar" in atos


def _exigir_verbo_com_despachar(verbo: str, porta_yaml: Path, *, ato_chamado: str) -> str:
    verbo_limpo = verbo.strip().lower()
    onde = f"{verbo_limpo or '<verbo>'} {ato_chamado}"
    if not verbo_limpo or not _RE_KEBAB.fullmatch(verbo_limpo):
        raise Recusa(
            SAIDA_USO,
            "chave-invalida",
            onde="verbo",
            recebido=verbo,
            regra=REGRA_DECLARACAO_ATO,
            cura="informe um nome de verbo válido em kebab-case",
        )
    if not verbo_declara_despachar(verbo_limpo, porta_yaml):
        raise Recusa(
            SAIDA_USO,
            "ato-nao-declarado",
            onde=onde,
            recebido=onde,
            regra=REGRA_DECLARACAO_ATO,
            cura=f"declare 'despachar' na lista de atos do verbo '{verbo_limpo}' em registro/porta.yaml",
        )
    return verbo_limpo


def _resolver_prazo_espera(verbo: str, amb: AmbienteBordaDespachar) -> float:
    if amb.prazo_espera_s is not None:
        prazo = float(amb.prazo_espera_s)
        if not math.isfinite(prazo) or prazo <= 0:
            raise Recusa(
                SAIDA_USO,
                "parametro-invalido",
                onde=f"{verbo} despachar/prazo",
                recebido=str(amb.prazo_espera_s),
                regra=REGRA_FORMA_DESPACHAR,
                cura="informe prazo de espera positivo em segundos",
            )
        return prazo

    bruto_espera = (os.environ.get("PF_PRAZO_ESPERA_S") or "").strip()
    if bruto_espera:
        try:
            espera_env = float(bruto_espera)
        except ValueError as exc:
            raise Recusa(
                SAIDA_USO,
                "parametro-invalido",
                onde=f"{verbo} despachar/PF_PRAZO_ESPERA_S",
                recebido=bruto_espera,
                regra=REGRA_FORMA_DESPACHAR,
                cura="defina PF_PRAZO_ESPERA_S com número positivo em segundos",
            ) from exc
        if not math.isfinite(espera_env) or espera_env <= 0:
            raise Recusa(
                SAIDA_USO,
                "parametro-invalido",
                onde=f"{verbo} despachar/PF_PRAZO_ESPERA_S",
                recebido=bruto_espera,
                regra=REGRA_FORMA_DESPACHAR,
                cura="defina PF_PRAZO_ESPERA_S com número maior que zero",
            )
        return max(ESPERA_MINIMA_S, espera_env)

    bruto_env = (os.environ.get("PF_PRAZO_S") or "").strip()
    if not bruto_env:
        return PRAZO_ESPERA_PADRAO_S
    try:
        prazo_env = float(bruto_env)
    except ValueError as exc:
        raise Recusa(
            SAIDA_USO,
            "parametro-invalido",
            onde=f"{verbo} despachar/PF_PRAZO_S",
            recebido=bruto_env,
            regra=REGRA_FORMA_DESPACHAR,
            cura="defina PF_PRAZO_S com número positivo em segundos",
        ) from exc
    if not math.isfinite(prazo_env) or prazo_env <= 0:
        raise Recusa(
            SAIDA_USO,
            "parametro-invalido",
            onde=f"{verbo} despachar/PF_PRAZO_S",
            recebido=bruto_env,
            regra=REGRA_FORMA_DESPACHAR,
            cura="defina PF_PRAZO_S com número maior que zero",
        )
    return max(ESPERA_MINIMA_S, prazo_env - FOLGA_DA_PORTA_S)


def _converter_fan_out(verbo: str, valor: str) -> int:
    limpo = valor.strip()
    if not limpo or not limpo.lstrip("+-").isdigit():
        raise Recusa(
            SAIDA_USO,
            "valor-fora-da-lista",
            onde=f"{verbo} despachar/--fan-out",
            recebido=valor,
            fatos={"campo": "--fan-out", "valor": valor, "validos": ["inteiro >= 1"]},
        )
    numero = int(limpo)
    if numero < 1:
        raise Recusa(
            SAIDA_USO,
            "valor-fora-da-lista",
            onde=f"{verbo} despachar/--fan-out",
            recebido=valor,
            fatos={"campo": "--fan-out", "valor": valor, "validos": ["inteiro >= 1"]},
        )
    return numero


def _converter_pedido_id(verbo: str, valor: str) -> str:
    limpo = valor.strip()
    if not limpo or ".." in limpo or "/" in limpo or "\\" in limpo or not _RE_PEDIDO.fullmatch(limpo):
        raise Recusa(
            SAIDA_USO,
            "valor-fora-da-lista",
            onde=f"{verbo} despachar/--pedido",
            recebido=valor,
            fatos={"campo": "--pedido", "valor": valor, "validos": ["identificador seguro sem '/' nem '..'"]},
        )
    return limpo


def _decodificar_parametros_stdin(verbo: str, stdin_texto: str | None) -> dict[str, Any]:
    texto = (stdin_texto or "").strip()
    if not texto:
        return {}
    try:
        lido = json.loads(texto)
    except ValueError as exc:
        raise Recusa(
            SAIDA_USO,
            "parametro-invalido",
            onde=f"{verbo} despachar/stdin",
            recebido=texto,
            regra=REGRA_FORMA_DESPACHAR,
            cura="envie os parâmetros na entrada padrão como objeto JSON válido ({...})",
        ) from exc
    if not isinstance(lido, dict):
        raise Recusa(
            SAIDA_USO,
            "parametro-invalido",
            onde=f"{verbo} despachar/stdin",
            recebido=type(lido).__name__,
            regra=REGRA_FORMA_DESPACHAR,
            cura="envie os parâmetros na entrada padrão como objeto JSON ({...}), não lista ou escalar",
        )
    return dict(lido)


def _coercao_valor_param(bruto: str) -> Any:
    if bruto == "true":
        return True
    if bruto == "false":
        return False
    if re.fullmatch(r"-?[0-9]+", bruto):
        return int(bruto)
    return bruto


def _converter_par_param(verbo: str, bruto: str) -> tuple[str, Any]:
    if "=" not in bruto:
        raise Recusa(
            SAIDA_USO,
            "valor-fora-da-lista",
            onde=f"{verbo} despachar/--param",
            recebido=bruto,
            fatos={"campo": "--param", "valor": bruto, "validos": ["chave=valor"]},
        )
    chave, valor = bruto.split("=", 1)
    chave_limpa = chave.strip()
    if not chave_limpa:
        raise Recusa(
            SAIDA_USO,
            "valor-fora-da-lista",
            onde=f"{verbo} despachar/--param",
            recebido=bruto,
            fatos={"campo": "--param", "valor": bruto, "validos": ["chave=valor"]},
        )
    return chave_limpa, _coercao_valor_param(valor)


def _consumir_flag_param(
    verbo: str,
    arg: str,
    prox: str | None,
    estado_flags: dict[str, Any],
) -> bool | None:
    if arg == "--param":
        if prox is None:
            raise Recusa(
                SAIDA_USO,
                "argumento-ausente",
                onde=f"{verbo} despachar/--param",
                recebido=arg,
                fatos={"argumento": "--param <chave=valor>", "formato": "chave=valor"},
            )
        ch_p, val_p = _converter_par_param(verbo, prox)
        estado_flags["params_cli"][ch_p] = val_p
        return True
    if arg.startswith("--param="):
        ch_p, val_p = _converter_par_param(verbo, arg.split("=", 1)[1])
        estado_flags["params_cli"][ch_p] = val_p
        return False
    return None


def _consumir_flag_despachar(
    verbo: str,
    arg: str,
    prox: str | None,
    estado_flags: dict[str, Any],
) -> bool:
    if arg == "--json":
        estado_flags["como_json"] = True
        return False
    res_param = _consumir_flag_param(verbo, arg, prox, estado_flags)
    if res_param is not None:
        return res_param
    if arg == "--fan-out":
        if prox is None or prox.startswith("--"):
            raise Recusa(
                SAIDA_USO,
                "argumento-ausente",
                onde=f"{verbo} despachar/--fan-out",
                recebido=arg,
                fatos={"argumento": "--fan-out <n>", "formato": "inteiro >= 1"},
            )
        estado_flags["fan_out"] = _converter_fan_out(verbo, prox)
        return True
    if arg.startswith("--fan-out="):
        estado_flags["fan_out"] = _converter_fan_out(verbo, arg.split("=", 1)[1])
        return False
    if arg == "--pedido":
        if prox is None or prox.startswith("-"):
            raise Recusa(
                SAIDA_USO,
                "argumento-ausente",
                onde=f"{verbo} despachar/--pedido",
                recebido=arg,
                fatos={"argumento": "--pedido <id>", "formato": "identificador seguro"},
            )
        estado_flags["pedido_id"] = _converter_pedido_id(verbo, prox)
        return True
    if arg.startswith("--pedido="):
        estado_flags["pedido_id"] = _converter_pedido_id(verbo, arg.split("=", 1)[1])
        return False
    raise Recusa(
        SAIDA_USO,
        "flag-desconhecida",
        onde=f"{verbo} despachar",
        recebido=arg,
        fatos={"flag": arg.split("=", 1)[0], "aceitas": ["--fan-out", "--pedido", "--param", "--json"]},
    )


def converter_chamada_despachar(
    verbo: str,
    argv: Sequence[str],
    *,
    stdin_texto: str | None = None,
    prazo_espera_s: float = PRAZO_ESPERA_PADRAO_S,
) -> PedidoBordaDespachar:
    """Converte `argv` (após `despachar`) e `stdin` num `PedidoBordaDespachar` imutável."""
    verbo_limpo = verbo.strip().lower()
    posicionais: list[str] = []
    estado_flags: dict[str, Any] = {
        "fan_out": 1,
        "pedido_id": "",
        "como_json": False,
        "params_cli": {},
    }
    args = list(argv)
    idx = 0
    somente_posicionais = False

    while idx < len(args):
        tok = args[idx]
        if not somente_posicionais and tok == "--":
            somente_posicionais = True
            idx += 1
            continue
        if not somente_posicionais and tok.startswith("-"):
            prox = args[idx + 1] if idx + 1 < len(args) else None
            consumiu = _consumir_flag_despachar(verbo_limpo, tok, prox, estado_flags)
            idx += 2 if consumiu else 1
            continue
        posicionais.append(tok)
        idx += 1

    if not posicionais:
        raise Recusa(
            SAIDA_USO,
            "argumento-ausente",
            onde=f"{verbo_limpo} despachar",
            recebido="",
            fatos={"argumento": "<chave>", "formato": "[<classe>] <chave>"},
            args=tuple(args),
        )
    if len(posicionais) > _MAX_POSICIONAIS_DESPACHAR:
        raise Recusa(
            SAIDA_USO,
            "argumento-excedente",
            onde=f"{verbo_limpo} despachar",
            recebido=" ".join(posicionais),
            fatos={
                "excedente": " ".join(posicionais[_MAX_POSICIONAIS_DESPACHAR:]),
                "aceitos": "[<classe>] <chave>",
            },
            args=tuple(args),
        )

    if posicionais == ["delegacao"]:
        # Sem chave, a senioridade dita nos parâmetros escolhe quem roda.
        alvo_classe, chave_bruta = "delegacao", CHAVE_FEITA_NA_HORA
    elif len(posicionais) == 1:
        chave_bruta = posicionais[0].strip()
        alvo_classe = "delegacao" if chave_bruta.startswith("delegacao:") else "pipeline"
    else:
        alvo_classe = posicionais[0].strip()
        chave_bruta = posicionais[1].strip()

    if alvo_classe not in CLASSES_DESPACHO_ACEITAS:
        raise Recusa(
            SAIDA_USO,
            "classe-invalida",
            onde=f"{verbo_limpo} despachar",
            recebido=alvo_classe,
            regra=REGRA_FORMA_DESPACHAR,
            cura="as classes aceitas pela borda de verbo são 'pipeline' e 'delegacao'",
            proximo=f"{verbo_limpo} despachar <pipeline|delegacao> <chave>",
        )

    chave_norm = chave_bruta.removeprefix(f"{alvo_classe}:")
    if not chave_norm or not _RE_KEBAB.fullmatch(chave_norm):
        raise Recusa(
            SAIDA_USO,
            "chave-invalida",
            onde=f"{verbo_limpo} despachar/chave",
            recebido=chave_bruta,
            regra=REGRA_FORMA_DESPACHAR,
            cura=f"informe o slug de {alvo_classe} em kebab-case ASCII",
            proximo=f"{verbo_limpo} despachar {alvo_classe} <slug>",
        )

    parametros_stdin = _decodificar_parametros_stdin(verbo_limpo, stdin_texto)
    parametros = {**estado_flags["params_cli"], **parametros_stdin}
    chave_norm, parametros = _escolher_pela_senioridade(alvo_classe, chave_norm, parametros)
    return PedidoBordaDespachar(
        verbo=verbo_limpo,
        alvo_classe=alvo_classe,
        alvo_chave=chave_norm,
        parametros=parametros,
        fan_out=int(estado_flags["fan_out"]),
        pedido_id=str(estado_flags["pedido_id"]),
        prazo_espera_s=prazo_espera_s,
        como_json=bool(estado_flags["como_json"]),
    )


def _escolher_pela_senioridade(
    classe: str, chave: str, parametros: Mapping[str, Any]
) -> tuple[str, dict[str, Any]]:
    """A sênior abre a cadeira dita, pela projeção dela; a júnior e a pleno sem chave se montam na hora."""
    ditos = dict(parametros)
    if classe != "delegacao":
        return chave, ditos
    senior = str(ditos.get("senioridade") or "").strip() == SENIORIDADE_SENIOR
    if senior and chave in (CHAVE_FEITA_NA_HORA, SENIORIDADE_SENIOR):
        del ditos["senioridade"]
        return SENIORIDADE_SENIOR, ditos
    return chave, ditos


_VALORES_DO_FILTRO = {"--papel": PAPEIS, "--senioridade": SENIORIDADES}
_FORMATO_DATA = "AAAA-MM-DD"
_RE_DATA = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
# Leituras que juntam várias execuções, com os filtros que cada uma aceita.
_FILTROS_POR_LEITURA: dict[str, tuple[str, ...]] = {
    "--feitas-na-hora": ("--papel", "--senioridade"),
    "--desfechos": ("--papel", "--senioridade", "--desde", "--ate"),
}


def _e_data(valor: str) -> bool:
    if not _RE_DATA.fullmatch(valor):
        return False
    try:
        date.fromisoformat(valor)
    except ValueError:
        return False
    return True


def _recusar_valor_do_filtro(
    onde: str, flag: str, valor: str, validos: Sequence[str], argv: Sequence[str]
) -> Recusa:
    return Recusa(
        SAIDA_USO,
        "valor-fora-da-lista",
        onde=f"{onde}/{flag}",
        recebido=valor,
        fatos={"campo": flag, "valor": valor or "(ausente)", "validos": list(validos)},
        args=tuple(argv),
    )


def _converter_leitura_agregada(verbo: str, argv: Sequence[str], leitura: str) -> PedidoBordaLerExecucao:
    """`ler execucao --feitas-na-hora|--desfechos [filtros da leitura] [--json]`."""
    onde = f"{verbo} ler execucao"
    aceitos = _FILTROS_POR_LEITURA[leitura]
    filtros: dict[str, str] = {}
    como_json = False
    # O pedido direto à borda repete a palavra «execucao» na frente.
    restantes = [tok for tok in argv if tok not in ("execucao", leitura)]
    while restantes:
        tok = restantes.pop(0)
        if tok == "--json":
            como_json = True
            continue
        flag, igual, valor = tok.partition("=")
        if flag not in aceitos:
            fatos: dict[str, Any] = {"flag": flag, "aceitas": [leitura, *aceitos, "--json"]}
            codigo = "flag-desconhecida"
            if not tok.startswith("-") or flag in _FILTROS_POR_LEITURA:
                fatos = {"excedente": tok, "aceitos": f"{leitura}, sem chave nem outra leitura junto"}
                codigo = "argumento-excedente"
            raise Recusa(SAIDA_USO, codigo, onde=onde, recebido=tok, fatos=fatos, args=tuple(argv))
        if not igual:
            valor = restantes.pop(0) if restantes else ""
        validos = _VALORES_DO_FILTRO.get(flag, (_FORMATO_DATA,))
        if not (valor in validos if flag in _VALORES_DO_FILTRO else _e_data(valor)):
            raise _recusar_valor_do_filtro(onde, flag, valor, validos, argv)
        filtros[flag] = valor
    desde, ate = filtros.get("--desde", ""), filtros.get("--ate", "")
    if desde and ate and desde > ate:
        raise _recusar_valor_do_filtro(onde, "--ate", ate, (f"data a partir de {desde}",), argv)
    return PedidoBordaLerExecucao(
        verbo=verbo,
        chave_execucao="",
        como_json=como_json,
        feitas_na_hora=leitura == "--feitas-na-hora",
        desfechos=leitura == "--desfechos",
        papel=filtros.get("--papel", ""),
        senioridade=filtros.get("--senioridade", ""),
        desde=desde,
        ate=ate,
    )


def _converter_chamada_ler_execucao(verbo: str, argv: Sequence[str]) -> PedidoBordaLerExecucao:
    leitura = next((tok for tok in argv if tok in _FILTROS_POR_LEITURA), "")
    if leitura:
        return _converter_leitura_agregada(verbo, argv, leitura)
    posicionais: list[str] = []
    como_json = False
    somente_pos = False
    for tok in argv:
        if not somente_pos and tok == "--":
            somente_pos = True
            continue
        if not somente_pos and tok == "--json":
            como_json = True
            continue
        if not somente_pos and tok.startswith("-"):
            raise Recusa(
                SAIDA_USO,
                "flag-desconhecida",
                onde=f"{verbo} ler execucao",
                recebido=tok,
                fatos={"flag": tok.split("=", 1)[0], "aceitas": [*_FILTROS_POR_LEITURA, "--json"]},
                args=tuple(argv),
            )
        posicionais.append(tok)

    if len(posicionais) == _POSICIONAIS_LER_COM_SUBATO and posicionais[0] == "execucao":
        chave = posicionais[1].strip()
    elif len(posicionais) == 1 and posicionais[0] != "execucao":
        chave = posicionais[0].strip()
    elif not posicionais or (len(posicionais) == 1 and posicionais[0] == "execucao"):
        raise Recusa(
            SAIDA_USO,
            "argumento-ausente",
            onde=f"{verbo} ler execucao",
            recebido="",
            fatos={"argumento": "<chave>", "formato": "execucao <chave>"},
            args=tuple(argv),
        )
    else:
        raise Recusa(
            SAIDA_USO,
            "argumento-excedente",
            onde=f"{verbo} ler execucao",
            recebido=" ".join(posicionais),
            fatos={"excedente": " ".join(posicionais), "aceitos": "execucao <chave>"},
            args=tuple(argv),
        )

    if not chave:
        raise Recusa(
            SAIDA_USO,
            "chave-invalida",
            onde=f"{verbo} ler execucao",
            recebido=chave,
            regra=REGRA_LEITURA_EXECUCAO,
            cura="informe a chave não vazia da execução",
            proximo=f"{verbo} ler execucao <chave>",
        )
    return PedidoBordaLerExecucao(verbo=verbo, chave_execucao=chave, como_json=como_json)


def _ler_stdin_seguro(amb: AmbienteBordaDespachar) -> str:
    if amb.stdin is not None:
        return amb.stdin.read()
    if sys.stdin is None or sys.stdin.closed or sys.stdin.isatty():
        return ""
    return sys.stdin.read()


_RESPOSTA_POR_EXTENSO = {"sim": "sim", "nao": "não", "nao-sei": "não sei"}
_PERGUNTAS_DO_CONTRATO = (
    ("quesito:delegacao-desfecho-declarado", "declarou desfecho"),
    ("quesito:delegacao-entrega-concluida", "concluiu a entrega"),
)


def _material_do_laudo(dados: Mapping[str, Any]) -> Mapping[str, Any]:
    material = dados.get("material")
    return material if isinstance(material, Mapping) else {}


def _fecho_do_laudo(dados: Mapping[str, Any]) -> list[str]:
    """Resultado e motivo do fecho para o cabeçalho; vazio no retorno sem laudo."""
    laudo = dados.get("laudo")
    if not isinstance(laudo, Mapping):
        return []
    resultado = str(laudo.get("resultado") or "")
    return [
        f"resultado={_RESPOSTA_POR_EXTENSO.get(resultado, resultado)}",
        f"fechou por={laudo.get('fechou_por')}",
    ]


def _respostas_do_contrato(dados: Mapping[str, Any]) -> list[str]:
    """A resposta das duas perguntas do contrato da delegação, numa linha só."""
    if not isinstance(dados.get("laudo"), Mapping):
        return []
    respostas = {
        v.get("quesito"): str(v.get("resultado") or "")
        for v in dados.get("vereditos") or ()
        if isinstance(v, Mapping)
    }
    ditas = [
        f"{pergunta}: {_RESPOSTA_POR_EXTENSO.get(respostas.get(quesito, ''), 'não julgado')}"
        for quesito, pergunta in _PERGUNTAS_DO_CONTRATO
    ]
    return [" · ".join(ditas)]


def _formatar_texto_resposta_core(pedido: PedidoBordaDespachar, resp: RespostaClienteDespacho) -> str:
    if resp.em_andamento:
        proximo = resp.proximo or f"{pedido.verbo} ler execucao {resp.execucao_id}"
        return f"em andamento {resp.execucao_id}\nproximo: {proximo}\n"

    dados = resp.dados
    if isinstance(dados.get("execucoes"), list):
        pipeline_nome = str(dados.get("pipeline") or pedido.alvo_chave)
        linhas_fan = [
            f"{item['execucao_id']}\texit={item.get('exit_code', 0)}\t{pipeline_nome}"
            for item in dados["execucoes"]
            if isinstance(item, Mapping) and "execucao_id" in item
        ]
        return ("\n".join(linhas_fan) + "\n") if linhas_fan else ""

    if resp.exit_code != SAIDA_OK and not dados.get("passos") and not dados.get("desfecho"):
        return ""

    linhas: list[str] = []
    material = _material_do_laudo(dados)
    desfecho = str(material.get("desfecho") or dados.get("desfecho") or "").strip()
    cabecalho = [resp.execucao_id] if resp.execucao_id else []
    if desfecho:
        cabecalho.append(f"desfecho={desfecho}")
    cabecalho.extend(_fecho_do_laudo(dados))
    if cabecalho:
        linhas.append("\t".join(cabecalho))
    linhas.extend(_respostas_do_contrato(dados))
    for p in dados.get("passos") or ():
        if isinstance(p, Mapping):
            linhas.append(f"{p.get('id', '')}\texit={p.get('exit', 0)}\t{p.get('linha', '')}")
    conteudo = str((material.get("entrega") if material else dados.get("conteudo")) or "")
    if conteudo:
        linhas.append(conteudo.rstrip("\n"))
    return ("\n".join(linhas) + "\n") if linhas else ""


def _escrever_recusa_borda(
    recusa: Recusa,
    *,
    como_json: bool,
    out: TextIO,
    err: TextIO,
    verbo: str = "",
    ato: str = "",
) -> int:
    _ = (como_json, out)
    return escrever(recusa, fluxo=err, verbo=verbo, ato=ato)


# O pré-voo diz na cura o que aceita: modelos, atos, alvos, faixa do teto ou parâmetros.
_RE_VALORES_ACEITOS = re.compile(r"\baceit(?:[ao]s?(?: em \S+)?: |a )(.+)$", re.DOTALL)


def _recusa_do_pre_voo(resp: RespostaClienteDespacho, verbo: str) -> Recusa | None:
    """Recusa dada pelo core antes de qualquer passo, ou `None` nos demais retornos.

    Vale para a política (saída 4) e para o parâmetro recusado (saída 2). Sem desfecho gravado, a
    porta lê as duas como resultado incerto e esconde a cura, que traz os valores aceitos.
    """
    erro = resp.dados.get("erro")
    if resp.exit_code not in (SAIDA_USO, SAIDA_NEGADA) or not isinstance(erro, Mapping):
        return None
    parada = erro.get("parada")
    if not isinstance(parada, Mapping) or parada.get("fase") != "pre-voo":
        return None
    onde = str(erro.get("onde") or "")
    recebido = str(erro.get("recebido") or "")
    cura = str(erro.get("cura") or "")
    parametro = onde.rsplit("/", 1)[-1]
    codigo = str(erro.get("codigo") or "acesso-negado")
    fatos = {"pipeline": str(parada.get("pipeline") or ""), "parametro": parametro}
    if resp.exit_code == SAIDA_USO:
        # A cura que chega a quem chamou vem do catálogo de recusas, preenchida pelos fatos.
        codigo = "parametro-invalido"
        if cura.startswith("informe o"):
            nomes = [parametro] if recebido == "(ausente)" else recebido.split(", ")
            codigo = "argumento-ausente"
            fatos |= {
                "argumento": ", ".join(nomes),
                "formato": " ".join(f"--param {nome}=<valor>" for nome in nomes),
            }
        elif erro.get("codigo") == "peca-inexistente":
            codigo = "peca-inexistente"
            fatos |= {"peca": recebido.split(" ", 1)[0]}
        elif aceito := _RE_VALORES_ACEITOS.search(cura):
            codigo = "valor-fora-da-lista"
            campo = "parametros" if cura.startswith("delegacao:") else parametro
            fatos |= {"campo": campo, "valor": recebido, "validos": aceito.group(1)}
    proximo = str(erro.get("proximo") or "").strip()
    if verbo == "ops" and resp.exit_code == SAIDA_USO and proximo.startswith("ops despachar delegacao"):
        # A chamada corrigida pela porta vai inteira num fato: o texto padrão do catálogo é só a ajuda.
        codigo = "parametro-de-delegacao-recusado"
        fatos |= {"orientacao": f"{cura[:1].upper()}{cura[1:]}".rstrip(".") + ".", "proxima_chamada": proximo}
    return Recusa(
        resp.exit_code,
        codigo,
        onde=onde,
        recebido=recebido,
        regra=str(erro.get("regra") or ""),
        cura=cura,
        proximo=proximo,
        fatos=fatos,
    )


def _recusa_da_delegacao(resp: RespostaClienteDespacho) -> Recusa | None:
    """Parada da delegação sem laudo, com o motivo, ou `None` nos demais retornos.

    O motivo vem em texto quando o agente para depois de aberta a execução, e no envelope de erro
    quando a porta para antes. Sem desfecho gravado, a porta troca as duas por resultado incerto.
    """
    codigo = _CODIGO_DA_DELEGACAO.get(resp.exit_code)
    if codigo is None or "erro" not in resp.dados:
        return None
    erro = resp.dados.get("erro")
    envelope: Mapping[str, Any] = erro if isinstance(erro, Mapping) else {}
    motivo = envelope.get("recebido") if envelope else erro
    frases = [_frase_final(cortar(str(motivo or ""), _TETO_RETORNO_DO_PASSO))]
    proximo = "ops despachar delegacao --help"
    if envelope:
        frases += [_frase_final(str(envelope.get("cura") or "")), "Nenhuma execução foi aberta."]
    else:
        frases += [
            "Despache de novo com outro modelo ou outra conta.",
            "Se a tarefa grava, confira antes o que já foi gravado.",
        ]
        if resp.execucao_id:
            proximo = f"ops ler execucao {resp.execucao_id}"
    return Recusa(
        resp.exit_code,
        codigo,
        onde=str(envelope.get("onde") or "delegacao"),
        recebido=str(envelope.get("codigo") or resp.dados.get("codigo") or ""),
        regra=str(envelope.get("regra") or ""),
        proximo=proximo,
        fatos={"orientacao": " ".join(f for f in frases if f), "proxima_chamada": proximo},
    )


def _passos_concluidos(parada: Mapping[str, Any]) -> list[str]:
    """Passos concluídos do pipeline e, quando a parada veio de dentro, os do pipeline interno."""
    efeito = parada.get("efeito_parcial")
    concluidos = efeito.get("passos_concluidos") if isinstance(efeito, Mapping) else None
    passos = [str(p) for p in concluidos or ()]
    causa = parada.get("causa")
    interna = causa.get("parada") if isinstance(causa, Mapping) else None
    if isinstance(interna, Mapping):
        passos.extend(f"{interna.get('pipeline') or 'interno'}/{p}" for p in _passos_concluidos(interna))
    return passos


def _frase_do_efeito(resp: RespostaClienteDespacho, parada: Mapping[str, Any]) -> str:
    if isinstance(resp.dados.get("execucoes"), list):
        # O erro é da pior execução do fan-out e não conta o que as outras mudaram.
        return ""
    if passos := _passos_concluidos(parada):
        return f"Passos concluídos antes da parada: {', '.join(passos)}."
    if resp.exit_code in (SAIDA_INEXISTENTE, SAIDA_USO, SAIDA_NEGADA):
        return "Nenhum passo concluiu, e nada foi alterado."
    return "Nenhum passo concluiu."


def _frase_final(texto: str) -> str:
    limpo = " ".join(texto.split())
    return f"{limpo[:1].upper()}{limpo[1:]}".rstrip(".") + "." if limpo else ""


def _frases_da_guarda(parada: Mapping[str, Any], *, recusou: bool) -> list[str]:
    """Guarda, régua e linhas apontadas, que o envelope traz fora da cura."""
    guarda = parada.get("guarda")
    if not isinstance(guarda, Mapping):
        return []
    reguas = ", ".join(str(r) for r in guarda.get("reguas") or ()) or "régua não informada"
    verbo = "recusou" if recusou else "parou"
    frases = [f"A guarda {guarda.get('id') or '(sem nome)'} {verbo} pela régua {reguas}."]
    apontamentos = [a for a in parada.get("apontamentos") or () if isinstance(a, Mapping)]
    for item in apontamentos[:_TETO_APONTAMENTOS_NA_FITA]:
        lugar = ":".join(str(item[c]) for c in ("alvo", "lugar") if item.get(c))
        motivo = "; ".join(str(item[c]) for c in ("exigencia", "cura") if item.get(c))
        frases.append(_frase_final(" — ".join(p for p in (lugar, motivo) if p)))
    if (restantes := len(apontamentos) - _TETO_APONTAMENTOS_NA_FITA) > 0:
        frases.append(f"Há mais {restantes} apontamentos no retorno com --json.")
    if not apontamentos and guarda.get("constatacao"):
        frases.append(_frase_final(str(guarda["constatacao"])))
    return [f for f in frases if f]


def _o_que_faltou(parada: Mapping[str, Any]) -> str:
    """O que a cadeirinha disse que faltou; vazio quando a parada tem outro desfecho.

    A cura manda informar esse dado, e quem chamou só o vê se ele vier na orientação.
    """
    desfecho = parada.get("desfecho")
    return " ".join(str(desfecho.get("faltou") or "").split()) if isinstance(desfecho, Mapping) else ""


def _recusa_da_parada(resp: RespostaClienteDespacho, verbo: str) -> Recusa | None:
    """Parada do pipeline com a saída, o código e a cura do envelope interno, ou `None` sem envelope.

    O pipeline já julgou o próprio efeito ao escolher a saída. Sem desfecho gravado, a porta troca
    essa saída por resultado incerto e esconde a causa.
    """
    erro = resp.dados.get("erro")
    if resp.exit_code not in _CODIGO_DA_PARADA or not isinstance(erro, Mapping):
        return None
    bruta = erro.get("parada")
    parada: Mapping[str, Any] = bruta if isinstance(bruta, Mapping) else {}
    interno = str(erro.get("codigo") or "passo-quebrou")
    onde = str(erro.get("onde") or "")
    recebido = " ".join(str(erro.get("recebido") or "").split())
    cura = str(erro.get("cura") or "")

    recusou = interno == "guarda-recusou"
    sem_paciencia = interno == "guarda-paciencia-esgotada"
    frases = _frases_da_guarda(parada, recusou=recusou)
    codigo = _CODIGO_DA_PARADA[resp.exit_code]
    if verbo == "ops" and resp.exit_code == SAIDA_USO and (recusou or sem_paciencia):
        codigo = interno
        if sem_paciencia:
            # A guarda não julgou o código: a orientação traz a cura de repetir o mesmo pedido.
            frases.append(_frase_final(cura))
    else:
        frases.insert(0, f"Código da parada: {interno}.")
        if recebido and not parada.get("guarda"):
            frases.append(f"Retorno do passo: {_frase_final(cortar(recebido, _TETO_RETORNO_DO_PASSO))}")
        if faltou := _o_que_faltou(parada):
            frases.append(f"O que faltou: {_frase_final(cortar(faltou, _TETO_RETORNO_DO_PASSO))}")
        frases.append(_frase_final(cura))
    frases.append(_frase_do_efeito(resp, parada))

    execucao = resp.execucao_id or str(parada.get("execucao_id") or "")
    reserva = f"{verbo} ler execucao {execucao}" if execucao else f"{verbo} despachar --help"
    proximo = str(erro.get("proximo") or "").strip() or reserva
    return Recusa(
        resp.exit_code,
        codigo,
        onde=onde,
        recebido=recebido,
        regra=str(erro.get("regra") or ""),
        cura=cura,
        proximo=proximo,
        fatos={"orientacao": " ".join(f for f in frases if f), "proxima_chamada": proximo},
    )


def executar_despachar(
    verbo: str,
    argv: Sequence[str],
    *,
    ambiente: AmbienteBordaDespachar | None = None,
) -> int:
    """Entrada comum de `<verbo> despachar [<classe>] <chave> [--fan-out <n>] [--pedido <id>] [--json]`."""
    amb = ambiente or AmbienteBordaDespachar()
    out = amb.stdout if amb.stdout is not None else sys.stdout
    err = amb.stderr if amb.stderr is not None else sys.stderr
    pediu_json_bruto = "--json" in argv

    try:
        porta_yaml = _caminho_porta_yaml_padrao(amb)
        verbo_limpo = _exigir_verbo_com_despachar(verbo, porta_yaml, ato_chamado="despachar")
        prazo_s = _resolver_prazo_espera(verbo_limpo, amb)
        stdin_txt = _ler_stdin_seguro(amb)
        pedido = converter_chamada_despachar(
            verbo_limpo,
            argv,
            stdin_texto=stdin_txt,
            prazo_espera_s=prazo_s,
        )
        if pedido.alvo_classe == "delegacao":
            _validar_delegacao_compilada(verbo_limpo, pedido.alvo_chave, amb)
        resp = amb.invocar_core(
            PedidoClienteDespacho(
                verbo_entrada=pedido.verbo,
                alvo_classe=pedido.alvo_classe,
                alvo_chave=pedido.alvo_chave,
                parametros=pedido.parametros,
                ident=amb.ident,
                pedido_id=pedido.pedido_id,
                fan_out=pedido.fan_out,
                prazo_espera_s=pedido.prazo_espera_s,
            ),
            config=amb.config_cliente,
        )
    except Recusa as recusa:
        return _escrever_recusa_borda(
            recusa,
            como_json=pediu_json_bruto,
            out=out,
            err=err,
            verbo=verbo.strip().lower(),
            ato="despachar",
        )

    if pedido.como_json:
        texto_json = resp.stdout if resp.stdout.strip() else (json.dumps(resp.dados, ensure_ascii=False) + "\n")
        out.write(texto_json if texto_json.endswith("\n") else texto_json + "\n")
        out.flush()
    else:
        texto_out = _formatar_texto_resposta_core(pedido, resp)
        if texto_out:
            out.write(texto_out)
            out.flush()

    recusa_core = _recusa_do_pre_voo(resp, pedido.verbo)
    if recusa_core is None and pedido.alvo_classe == "pipeline":
        recusa_core = _recusa_da_parada(resp, pedido.verbo)
    if recusa_core is None and pedido.alvo_classe == "delegacao" and pedido.verbo == "ops":
        recusa_core = _recusa_da_delegacao(resp)
    if recusa_core is not None:
        escrever(recusa_core, fluxo=err, verbo=pedido.verbo, ato="despachar")
    if resp.stderr:
        err.write(resp.stderr if resp.stderr.endswith("\n") else resp.stderr + "\n")
        err.flush()
    elif resp.exit_code != SAIDA_OK and "erro" in resp.dados:
        env_err = {"erro": resp.dados["erro"], "erros": resp.dados.get("erros", [resp.dados["erro"]])}
        err.write(json.dumps(env_err, ensure_ascii=False) + "\n")
        err.flush()

    return resp.exit_code


def _validar_delegacao_compilada(verbo: str, slug: str, amb: AmbienteBordaDespachar) -> None:
    if slug == CHAVE_FEITA_NA_HORA:
        return
    if amb.delegacoes_compiladas is not None:
        compiladas = amb.delegacoes_compiladas
    else:
        from delegacao import ErroDelegacao
        from delegacao.montador import listar_delegacoes_compiladas

        try:
            compiladas = listar_delegacoes_compiladas(projecoes_dir=amb.projecoes_dir)
        except ErroDelegacao as exc:
            raise Recusa(
                exc.saida,
                exc.codigo,
                onde=f"{verbo} despachar",
                recebido=slug,
                regra=REGRA_DELEGACAO_UNICA,
                cura=exc.detalhe,
            ) from exc
    if slug not in compiladas:
        raise Recusa(
            SAIDA_USO,
            "alvo-desconhecido",
            onde=f"{verbo} despachar",
            recebido=slug,
            regra=REGRA_DELEGACAO_UNICA,
            cura=f"delegação '{slug}' fora da lista compilada; confira com 'ops listar fichario delegacao'",
            proximo="ops listar fichario delegacao",
        )


_CAMPOS_DELEGACAO: tuple[tuple[str, str], ...] = (
    ("encargo", "encargo"),
    ("papel", "papel"),
    ("senioridade", "senioridade"),
    ("modelo", "modelo"),
    ("conta_pagadora", "conta pagadora"),
    ("em_nome_de", "quem chamou"),
)


def _texto_da_cota(valor: Any) -> str:
    if not isinstance(valor, (int, float)):
        return "?"
    return f"{valor:.1%}" if valor <= 1 else f"{valor:g}"


def _linhas_de_gasto(gasto: Mapping[str, Any]) -> list[str]:
    linhas: list[str] = []
    contagens = (("entrada", "entrada"), ("saida", "saída"))
    tokens = [f"{gasto[c]} de {nome}" for c, nome in contagens if gasto.get(c) is not None]
    linhas.append(f"tokens: {', '.join(tokens) or 'não medidos'}")
    if gasto.get("turnos") is not None:
        linhas.append(f"turnos: {gasto['turnos']}")
    custo = gasto.get("custo_usd")
    linhas.append("custo não estimado" if custo is None else f"custo estimado: US$ {custo:.6f}")
    variacao = gasto.get("variacao_uso")
    if isinstance(variacao, Mapping):
        antes, depois = variacao.get("antes") or {}, variacao.get("depois") or {}
        janelas = [f"{j} {_texto_da_cota(v)} → {_texto_da_cota(depois.get(j))}" for j, v in antes.items()]
        linhas.append(f"cota restante da assinatura ({variacao.get('grupo')}): {', '.join(janelas)}")
    elif gasto.get("regime") == "plano":
        linhas.append("cota restante da assinatura: não medida")
    return linhas


def _linhas_de_delegacao(dados: Mapping[str, Any]) -> list[str]:
    linhas = [f"{nome}: {dados[campo]}" for campo, nome in _CAMPOS_DELEGACAO if dados.get(campo)]
    if dados.get("feita_na_hora"):
        linhas.append("feita na hora: sim")
        linhas.append(f"instrução: {dados.get('instrucao_dita') or 'não registrada'}")
    if isinstance(dados.get("limites"), Mapping):
        linhas.extend(_linhas_de_limites(dados["limites"]))
    if isinstance(dados.get("gasto"), Mapping):
        linhas.extend(_linhas_de_gasto(dados["gasto"]))
    parada = dados.get("parada")
    if isinstance(parada, Mapping):
        if parada.get("tipos"):
            linhas.append(f"parada: {', '.join(parada['tipos'])}")
        if parada.get("motivo"):
            linhas.append(f"motivo da parada: {parada['motivo']}")
        if parada.get("canal"):
            destino = f" para {parada['destinatario']}" if parada.get("destinatario") else ""
            linhas.append(f"caminho da pergunta: {parada['canal']}{destino}")
    return linhas


def _formatar_texto_feitas_na_hora(grupos: Sequence[Mapping[str, Any]]) -> str:
    if not grupos:
        return "nenhuma cadeirinha feita na hora no registro para este filtro\n"
    linhas = ["VEZES\tPAPEL\tSENIORIDADE\tCANDIDATA A PRONTA\tULTIMA EXECUCAO\tINSTRUCAO"]
    for g in grupos:
        candidata = "sim" if g["candidata_a_pronta"] else "não"
        instrucao = " ".join(g["instrucao"].split())
        campos = (g["vezes"], g["papel"], g["senioridade"], candidata, g["ultima_execucao"], instrucao)
        linhas.append("\t".join(str(c) for c in campos))
    return "\n".join(linhas) + "\n"


def _formatar_texto_desfechos(dados: Mapping[str, Any]) -> str:
    janela, grupos = dados["janela"], dados["grupos"]
    linhas = ["nenhuma cadeirinha encerrada no registro para este filtro"]
    if grupos:
        linhas = [
            "PAPEL\tSENIORIDADE\tTOTAL\tFALTOU INFORMACAO\tPARCELA\tSEM DESFECHO DECLARADO\tPARCELA"
            "\tCONCLUIU\tPAROU NO TETO\tOUTROS"
        ]
        geral = [{"papel": "todos", "senioridade": "todas", **dados["totais"]}] if len(grupos) > 1 else []
        for g in (*grupos, *geral):
            campos = (
                g["papel"] or "—",
                g["senioridade"],
                g["total"],
                g["faltou_informacao"],
                f"{g['parcela_faltou_informacao']:.1%}",
                g["sem_desfecho_declarado"],
                f"{g['parcela_sem_desfecho_declarado']:.1%}",
                g["concluiu"],
                g["parou_no_teto"],
                g["outros"],
            )
            linhas.append("\t".join(str(c) for c in campos))
    if janela["dias_lidos"]:
        linhas.append(f"janela: {janela['primeiro_dia']} a {janela['ultimo_dia']}")
    if ignoradas := janela["ignoradas_sem_papel_senioridade"]:
        linhas.append(f"fora da conta, sem papel ou senioridade: {ignoradas}")
    return "\n".join(linhas) + "\n"


def _texto_da_leitura_agregada(pedido: PedidoBordaLerExecucao, dir_oplog: Path | None) -> str:
    if pedido.desfechos:
        dados = ler_desfechos_delegacao(
            pedido.verbo,
            papel=pedido.papel,
            senioridade=pedido.senioridade,
            desde=pedido.desde,
            ate=pedido.ate,
            diretorio_oplog=dir_oplog,
        )
        return json.dumps(dados, ensure_ascii=False) + "\n" if pedido.como_json else _formatar_texto_desfechos(dados)
    grupos = ler_feitas_na_hora(
        pedido.verbo, papel=pedido.papel, senioridade=pedido.senioridade, diretorio_oplog=dir_oplog
    )
    if pedido.como_json:
        return json.dumps({"feitas_na_hora": grupos}, ensure_ascii=False) + "\n"
    return _formatar_texto_feitas_na_hora(grupos)


def _linhas_de_limites(limites: Mapping[str, Any]) -> list[str]:
    linhas: list[str] = []
    teto = limites.get("teto")
    if isinstance(teto, Mapping):
        nomes = (("turnos", "turnos"), ("chamadas", "chamadas"), ("tempo_maximo", "segundos"))
        linhas.append("teto: " + ", ".join(f"{teto[c]} {nome}" for c, nome in nomes if c in teto))
    atos, alvos = limites.get("atos_por_verbo") or {}, limites.get("alvos_por_verbo") or {}
    for verbo, lista in atos.items():
        ditos = [f"{ato} em {', '.join(a)}" if (a := (alvos.get(verbo) or {}).get(ato)) else ato for ato in lista]
        linhas.append(f"alcance em {verbo}: {'; '.join(ditos)}")
    return linhas


def _linhas_da_parada_do_pipeline(dados: Mapping[str, Any]) -> list[str]:
    """Código, passo, guarda, régua, apontamentos e cura do pipeline parado, como a porta gravou."""
    parada = dados.get("parada")
    if dados.get("alvo_classe") != "pipeline" or not isinstance(parada, Mapping):
        return []
    passo = parada.get("passo") if isinstance(parada.get("passo"), Mapping) else {}
    onde = passo.get("id") or parada.get("fase") or ""
    linhas = [f"parada: {parada.get('codigo') or 'sem código'}" + (f" em {onde}" if onde else "")]
    guarda = parada.get("guarda")
    if isinstance(guarda, Mapping):
        reguas = ", ".join(str(r) for r in guarda.get("reguas") or ()) or "régua não informada"
        constatacao = f" · constatação {guarda['constatacao']}" if guarda.get("constatacao") else ""
        linhas.append(f"guarda: {guarda.get('id') or '(sem nome)'} · régua {reguas}{constatacao}")
    apontamentos = [a for a in parada.get("apontamentos") or () if isinstance(a, Mapping)]
    for item in apontamentos[:_TETO_APONTAMENTOS_NA_FITA]:
        lugar = ":".join(str(item[c]) for c in ("alvo", "lugar") if item.get(c))
        motivo = "; ".join(str(item[c]) for c in ("exigencia", "cura") if item.get(c))
        linhas.append(f"apontamento: {' — '.join(p for p in (lugar, motivo) if p)}")
    if (restantes := len(apontamentos) - _TETO_APONTAMENTOS_NA_FITA) > 0:
        linhas.append(f"mais {restantes} apontamentos no retorno com --json")
    if parada.get("cura"):
        linhas.append(f"cura: {parada['cura']}")
    efeito = parada.get("efeito_parcial")
    if isinstance(efeito, Mapping) and efeito.get("repetir_com_mesmo_pedido"):
        linhas.append("repetir com o mesmo pedido: sim")
    return linhas


def _formatar_texto_execucao(dados: Mapping[str, Any]) -> str:
    material = _material_do_laudo(dados)
    desfecho = str(material.get("desfecho") or dados.get("desfecho") or "").strip()
    cabecalho = [str(dados["execucao_id"]), f"estado={dados['estado']}", f"exit={dados.get('exit_code')}"]
    if desfecho:
        cabecalho.append(f"desfecho={desfecho.replace('sem-desfecho-declarado', 'sem desfecho declarado')}")
    cabecalho.extend(_fecho_do_laudo(dados))
    linhas = ["\t".join(cabecalho), *_respostas_do_contrato(dados)]
    linhas.extend(_linhas_de_delegacao(dados))
    linhas.extend(_linhas_da_parada_do_pipeline(dados))
    for f in dados.get("fases") or ():
        if isinstance(f, Mapping):
            linhas.append(
                f"{f.get('id', '')}\t{f.get('estado', '')}\texit={f.get('exit_code')}\t{f.get('linha', '')}"
            )
    log_resultado = str(dados.get("log_resultado") or "").strip()
    if log_resultado:
        linhas.append(f"log: {log_resultado}")
    corpo = str(
        material.get("entrega") or dados.get("conteudo") or dados.get("erro") or ""
    ).rstrip("\n")
    if corpo:
        linhas.append("")
        linhas.append(corpo)
    return "\n".join(linhas) + "\n"


def executar_ler_execucao(
    verbo: str,
    argv: Sequence[str],
    *,
    ambiente: AmbienteBordaDespachar | None = None,
) -> int:
    """Entrada comum de `<verbo> ler execucao <chave> [--json]`."""
    amb = ambiente or AmbienteBordaDespachar()
    out = amb.stdout if amb.stdout is not None else sys.stdout
    err = amb.stderr if amb.stderr is not None else sys.stderr
    pediu_json_bruto = "--json" in argv

    try:
        porta_yaml = _caminho_porta_yaml_padrao(amb)
        verbo_limpo = _exigir_verbo_com_despachar(verbo, porta_yaml, ato_chamado="ler execucao")
        pedido = _converter_chamada_ler_execucao(verbo_limpo, argv)
        sujeito = (
            amb.sujeito
            if amb.sujeito is not None
            else str(amb.ident.get("sujeito") or os.environ.get("PF_SUJEITO") or "")
        )
        dir_oplog = amb.diretorio_oplog
        if dir_oplog is None:
            env_oplog = (os.environ.get("PF_OPLOG_DIR") or "").strip()
            if env_oplog:
                dir_oplog = Path(env_oplog)
        if pedido.feitas_na_hora or pedido.desfechos:
            out.write(_texto_da_leitura_agregada(pedido, dir_oplog))
            out.flush()
            return SAIDA_OK
        dados = ler_execucao(
            verbo_limpo,
            pedido.chave_execucao,
            sujeito=sujeito,
            diretorio_oplog=dir_oplog,
        )
    except Recusa as recusa:
        return _escrever_recusa_borda(
            recusa,
            como_json=pediu_json_bruto,
            out=out,
            err=err,
            verbo=verbo.strip().lower(),
            ato="ler",
        )

    if pedido.como_json:
        out.write(json.dumps(dados, ensure_ascii=False) + "\n")
    else:
        out.write(_formatar_texto_execucao(dados))
    out.flush()
    return SAIDA_OK


def despachar_pela_borda(
    verbo: str,
    argv: Sequence[str],
    **opcoes: Any,
) -> RespostaClienteDespacho:
    """Valida a declaração de `despachar` no registro e despacha o alvo ao core."""
    porta_yaml: Path | None = opcoes.get("porta_yaml")
    config_cliente: ConfigClienteDespacho | None = opcoes.get("config_cliente")
    ident_raw: Mapping[str, Any] = dict(opcoes.get("ident") or {})
    parametros_extra: Mapping[str, Any] = dict(opcoes.get("parametros_extra") or {})
    amb = AmbienteBordaDespachar(
        porta_yaml=porta_yaml,
        config_cliente=config_cliente,
        ident=ident_raw,
    )
    arq_yaml = _caminho_porta_yaml_padrao(amb)
    verbo_limpo = _exigir_verbo_com_despachar(verbo, arq_yaml, ato_chamado="despachar")
    prazo_s = _resolver_prazo_espera(verbo_limpo, amb)
    pedido = converter_chamada_despachar(verbo_limpo, argv, prazo_espera_s=prazo_s)
    if pedido.alvo_classe == "delegacao":
        _validar_delegacao_compilada(verbo_limpo, pedido.alvo_chave, amb)
    parametros = {**pedido.parametros, **parametros_extra}
    return despachar_pelo_core(
        PedidoClienteDespacho(
            verbo_entrada=pedido.verbo,
            alvo_classe=pedido.alvo_classe,
            alvo_chave=pedido.alvo_chave,
            parametros=parametros,
            ident=ident_raw,
            pedido_id=pedido.pedido_id,
            fan_out=pedido.fan_out,
            prazo_espera_s=pedido.prazo_espera_s,
        ),
        config=config_cliente,
    )


def ler_execucao_pela_borda(
    verbo: str,
    chave_execucao: str,
    *,
    sujeito: str,
    porta_yaml: Path | None = None,
    diretorio_oplog: Path | None = None,
) -> dict[str, Any]:
    """Valida que `verbo` declara `despachar` e lê o evento `execucao` da chave."""
    amb = AmbienteBordaDespachar(porta_yaml=porta_yaml, diretorio_oplog=diretorio_oplog)
    arq_yaml = _caminho_porta_yaml_padrao(amb)
    verbo_limpo = _exigir_verbo_com_despachar(verbo, arq_yaml, ato_chamado="ler execucao")
    return ler_execucao(
        verbo_limpo,
        chave_execucao,
        sujeito=sujeito,
        diretorio_oplog=diretorio_oplog,
    )


def executar_ato(
    verbo: str,
    ato: str,
    argv: Sequence[str],
    *,
    ambiente: AmbienteBordaDespachar | None = None,
) -> int:
    """Despacha `despachar` ou `ler execucao` de qualquer verbo pela camada comum."""
    ato_limpo = ato.strip().lower()
    if ato_limpo == "despachar":
        return executar_despachar(verbo, argv, ambiente=ambiente)
    if ato_limpo == "ler" and argv and argv[0] == "execucao":
        return executar_ler_execucao(verbo, argv[1:], ambiente=ambiente)
    if ato_limpo == "ler-execucao":
        return executar_ler_execucao(verbo, argv, ambiente=ambiente)

    amb = ambiente or AmbienteBordaDespachar()
    out = amb.stdout if amb.stdout is not None else sys.stdout
    err = amb.stderr if amb.stderr is not None else sys.stderr
    recusa = Recusa(
        SAIDA_USO,
        "ato-nao-declarado",
        onde=f"{verbo.strip() or '<verbo>'} {ato_limpo or '<vazio>'}",
        recebido=f"{verbo} {ato}".strip(),
        regra=REGRA_DECLARACAO_ATO,
        cura="encaminhe à borda de despacho apenas 'despachar' ou 'ler execucao'",
    )
    return _escrever_recusa_borda(
        recusa,
        como_json=("--json" in argv),
        out=out,
        err=err,
        verbo=verbo.strip().lower(),
        ato=ato_limpo,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """CLI auxiliar `python -m despacho.borda <verbo> <ato> [args...]`."""
    args = list(sys.argv[1:] if argv is None else argv)
    min_tokens = 2
    if len(args) < min_tokens:
        recusa = Recusa(
            SAIDA_USO,
            "argumento-ausente",
            onde="despacho.borda",
            recebido=" ".join(args),
            fatos={"argumento": "<verbo> <ato>", "formato": "<verbo> <despachar|ler> ..."},
            args=tuple(args),
        )
        return _escrever_recusa_borda(recusa, como_json=False, out=sys.stdout, err=sys.stderr)
    return executar_ato(args[0], args[1], args[2:])


if __name__ == "__main__":
    raise SystemExit(main())
