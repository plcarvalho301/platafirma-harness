"""Leitura analítica de bases, resultados e execuções da busca."""
from __future__ import annotations

import dataclasses
import json
import os
import re
import shlex
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

from ajuda.servir import construir_recusa_flag
from cliente_io.fatiar import ORCAMENTO_MAX, le_memoria, teto_pagina_leitura
from cliente_io.recusa import Recusa, escrever_lista

REGRA_ANALITICO = "interface-de-verbo:busca §Leitura analítica"
USO_LER_ANALISE = (
    "busca ler-analise <base:<id>|resultado:<id>|execucao:<id>|receita:<slug>> "
    "[--tabela <t>] [--linhas <a-b>] [--projecao <p>] [--offset <bytes>] "
    "[--max-bytes <n>] [--inteiro] [--json]"
)

CLASSES_OBJETO_ANALISE = frozenset({"base", "resultado", "execucao", "receita"})
CLASSES_CARD = frozenset({
    "card",
    "story",
    "feature",
    "solucao",
    "epico",
    "tarefa",
    "task",
    "ideia",
    "incidente",
    "debito-tecnico",
})

PRAZO_ANALISE_S = 60.0
LINHAS_TABELA_PADRAO = "1-50"
TETO_LINHAS_PAGINA = 500

SAIDA_ENGANO = 1
SAIDA_ERRO = 2
SAIDA_QUEBRA = 3
SAIDA_BLOQUEIO = 4
SAIDA_INDETERMINAVEL = 5

_RAIZ = Path(__file__).resolve().parents[2]
_RE_FAIXA_TABELA = re.compile(r"^\s*(\d+)(?:\s*-\s*(\d+))?\s*$")
_RE_SLUG_RECEITA = re.compile(r"^[a-z0-9][a-z0-9_-]{0,80}$")
_FLAGS_COM_VALOR = frozenset({"--tabela", "--linhas", "--projecao", "--offset", "--max-bytes"})
_FLAGS_SEM_VALOR = frozenset({"--inteiro", "--json"})
_PREFIXOS_OBJETO = (("bs-", "base"), ("rs-", "resultado"), ("ex-", "execucao"))


@dataclasses.dataclass(frozen=True, slots=True)
class AlvoAnalitico:
    """Alvo validado de `busca ler-analise`."""

    classe: str
    identificador: str
    chave: str


@dataclasses.dataclass(frozen=True, slots=True)
class PedidoAnalitico:
    """Argumentos validados de `busca ler-analise`."""

    alvo: AlvoAnalitico
    tabela: str | None = None
    linhas: str | None = None
    projecao: str | None = None
    offset: int | None = None
    max_bytes: int | None = None
    inteiro: bool = False
    como_json: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class ContextoAnalise:
    """Dependências de execução de `busca ler-analise`."""

    env: Mapping[str, str]
    bin_analise: Path
    prazo: float = PRAZO_ANALISE_S


def _classificar_com_prefixo(chave: str) -> AlvoAnalitico:
    cls_raw, resto_raw = chave.split(":", 1)
    cls = cls_raw.strip().lower()
    resto = resto_raw.strip()
    if cls in CLASSES_OBJETO_ANALISE:
        if not resto:
            raise Recusa(
                SAIDA_ERRO,
                "forma-invalida",
                onde="chave",
                recebido=chave,
                regra=REGRA_ANALITICO,
                cura=f"informe o identificador após {cls}:",
                proximo="busca ler-analise --help",
            )
        if cls == "receita" and not _RE_SLUG_RECEITA.fullmatch(resto):
            raise Recusa(
                SAIDA_ERRO,
                "forma-invalida",
                onde="chave",
                recebido=chave,
                regra=REGRA_ANALITICO,
                cura="o slug da receita usa letras minúsculas, dígitos, hífen e sublinhado",
                proximo="busca ler-analise --help",
            )
        return AlvoAnalitico(classe=cls, identificador=resto, chave=f"{cls}:{resto}")
    if cls in CLASSES_CARD:
        ref = resto.lstrip("#").strip()
        raise Recusa(
            SAIDA_ERRO,
            "card-fora-do-ato-analitico",
            onde="chave",
            recebido=chave,
            regra=REGRA_ANALITICO,
            fatos={"card": ref},
            cura="leia o card, aberto ou fechado, por busca ler",
            proximo=f"busca ler card:{ref}" if ref else "busca listar card",
        )
    raise Recusa(
        SAIDA_ERRO,
        "classe-fora-do-ato-analitico",
        onde="chave",
        recebido=chave,
        regra=REGRA_ANALITICO,
        cura=f"a classe '{cls}' pertence ao fichário ou à biblioteca e fica fora de busca ler-analise",
        proximo=f"busca ler {shlex.quote(chave)}",
    )


def classificar_chave(raw: str) -> AlvoAnalitico:
    """Valida que a chave pertence estritamente a bases, resultados ou execuções."""
    chave = raw.strip()
    if not chave:
        raise Recusa(
            SAIDA_ERRO,
            "argumento-ausente",
            onde="busca ler-analise",
            recebido=raw,
            regra=REGRA_ANALITICO,
            cura="informe base:<id>, resultado:<id> ou execucao:<id>",
            proximo="busca ler-analise --help",
            fatos={"argumento": "<chave>", "formato": "base:<id> | resultado:<id> | execucao:<id>"},
        )
    if "/" in chave:
        raise Recusa(
            SAIDA_ERRO,
            "classe-fora-do-ato-analitico",
            onde="chave",
            recebido=chave,
            regra=REGRA_ANALITICO,
            cura="busca ler-analise não aceita caminho de arquivo; use chave lógica analítica ou busca ler",
            proximo="busca ler --help",
        )
    if ":" in chave:
        return _classificar_com_prefixo(chave)
    for prefixo, cls in _PREFIXOS_OBJETO:
        if chave.startswith(prefixo):
            return AlvoAnalitico(classe=cls, identificador=chave, chave=f"{cls}:{chave}")
    raise Recusa(
        SAIDA_ERRO,
        "classe-fora-do-ato-analitico",
        onde="chave",
        recebido=chave,
        regra=REGRA_ANALITICO,
        cura="busca ler-analise lê apenas base:<id>, resultado:<id> e execucao:<id>",
        proximo=f"busca ler {shlex.quote(chave)}",
    )


def _parse_inteiro(flag: str, valor: str, minimo: int) -> int:
    try:
        n = int(valor)
    except ValueError:
        n = minimo - 1
    if n < minimo:
        raise Recusa(
            SAIDA_ERRO,
            "flag-invalida",
            onde=flag,
            recebido=valor,
            regra=REGRA_ANALITICO,
            cura=f"{flag} exige inteiro a partir de {minimo}",
            proximo=USO_LER_ANALISE,
        )
    return n


def _consumir_flag(
    args: Sequence[str],
    idx: int,
    valores: dict[str, str],
    sinais: set[str],
) -> int:
    tok = args[idx]
    flag, sep, val_inline = tok.partition("=")
    if flag in _FLAGS_SEM_VALOR:
        if sep:
            raise Recusa(
                SAIDA_ERRO,
                "combinacao-invalida",
                onde=f"busca ler-analise {flag}",
                recebido=tok,
                regra=REGRA_ANALITICO,
                fatos={"opcoes": [flag, val_inline], "motivo_conflito": f"{flag} não recebe valor"},
                cura=f"{flag} não recebe valor",
                proximo=USO_LER_ANALISE,
            )
        sinais.add(flag)
        return idx + 1
    if flag not in _FLAGS_COM_VALOR:
        raise construir_recusa_flag("busca", "ler-analise", flag)
    if sep:
        val = val_inline
        prox_idx = idx + 1
    else:
        if idx + 1 >= len(args):
            raise Recusa(
                SAIDA_ERRO,
                "flag-sem-valor",
                onde=flag,
                recebido=tok,
                regra=REGRA_ANALITICO,
                cura=f"{flag} exige um valor",
                proximo=USO_LER_ANALISE,
            )
        val = args[idx + 1]
        prox_idx = idx + 2
    if not val:
        raise Recusa(
            SAIDA_ERRO,
            "flag-sem-valor",
            onde=flag,
            recebido=tok,
            regra=REGRA_ANALITICO,
            cura=f"{flag} exige um valor não vazio",
            proximo=USO_LER_ANALISE,
        )
    valores[flag] = val
    return prox_idx


def _validar_combinacoes(alvo: AlvoAnalitico, valores: Mapping[str, str]) -> None:
    tabela = valores.get("--tabela")
    projecao = valores.get("--projecao")
    if alvo.classe == "receita" and (tabela or projecao):
        raise Recusa(
            SAIDA_ERRO,
            "combinacao-invalida",
            onde="--tabela/--projecao",
            recebido=alvo.chave,
            regra=REGRA_ANALITICO,
            cura="receita:<slug> devolve a última montagem; leia tabela ou projeção pelo resultado:<id> que ela traz",
            proximo=f"busca ler-analise {shlex.quote(alvo.chave)} --json",
        )
    if tabela and projecao:
        raise Recusa(
            SAIDA_ERRO,
            "combinacao-invalida",
            onde="--tabela/--projecao",
            recebido=f"--tabela {tabela} --projecao {projecao}",
            regra=REGRA_ANALITICO,
            cura="escolha apenas --tabela ou --projecao por chamada",
            proximo=f"busca ler-analise {shlex.quote(alvo.chave)} --tabela {shlex.quote(tabela)}",
        )


def parsear_pedido(args: Sequence[str]) -> PedidoAnalitico:
    """Valida opções e argumentos posicionais de `busca ler-analise`."""
    valores: dict[str, str] = {}
    sinais: set[str] = set()
    posicionais: list[str] = []
    i = 0
    while i < len(args):
        if args[i].startswith("--"):
            i = _consumir_flag(args, i, valores, sinais)
        else:
            posicionais.append(args[i])
            i += 1

    if not posicionais:
        raise Recusa(
            SAIDA_ERRO,
            "argumento-ausente",
            onde="busca ler-analise",
            recebido="",
            regra=REGRA_ANALITICO,
            cura="informe base:<id>, resultado:<id> ou execucao:<id>",
            proximo="busca ler-analise --help",
            fatos={"argumento": "<chave>", "formato": "base:<id> | resultado:<id> | execucao:<id>"},
        )
    if len(posicionais) > 1:
        raise Recusa(
            SAIDA_ERRO,
            "forma-invalida",
            onde="chave",
            recebido=" ".join(posicionais),
            regra=REGRA_ANALITICO,
            cura="informe exatamente uma chave lógica por chamada",
            proximo=USO_LER_ANALISE,
        )

    alvo = classificar_chave(posicionais[0])
    _validar_combinacoes(alvo, valores)
    offset = _parse_inteiro("--offset", valores["--offset"], 0) if "--offset" in valores else None
    max_bytes = (
        min(_parse_inteiro("--max-bytes", valores["--max-bytes"], 1), ORCAMENTO_MAX)
        if "--max-bytes" in valores
        else None
    )
    return PedidoAnalitico(
        alvo=alvo,
        tabela=valores.get("--tabela"),
        linhas=valores.get("--linhas"),
        projecao=valores.get("--projecao"),
        offset=offset,
        max_bytes=max_bytes,
        inteiro="--inteiro" in sinais,
        como_json="--json" in sinais,
    )


def _exigir_sujeito(env: Mapping[str, str], chave: str) -> None:
    if not (env.get("PF_SUJEITO") or "").strip():
        raise Recusa(
            SAIDA_BLOQUEIO,
            "acesso-negado",
            onde="PF_SUJEITO",
            recebido=chave,
            regra=REGRA_ANALITICO,
            cura="PF_SUJEITO ausente; a leitura analítica exige identidade da sessão",
            proximo="",
        )


def _caminho_bin_analise(bin_analise: Path | None, env: Mapping[str, str]) -> Path:
    if bin_analise is not None:
        return Path(bin_analise)
    env_bin = env.get("PF_BIN_ANALISE")
    return Path(env_bin) if env_bin else (_RAIZ / "bin" / "analise")


def _chamar_analise_ler(
    ctx: ContextoAnalise,
    obj_id: str,
    *,
    extras: Sequence[str] = (),
) -> tuple[int, dict[str, Any], str]:
    cmd = [str(ctx.bin_analise), "ler", *([obj_id] if obj_id else []), *extras]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=ctx.prazo,
            env=dict(ctx.env),
            check=False,
        )
    except (FileNotFoundError, PermissionError) as exc:
        raise Recusa(
            SAIDA_QUEBRA,
            "dependencia-indisponivel",
            onde="analise",
            recebido=str(ctx.bin_analise),
            regra=REGRA_ANALITICO,
            cura=f"executor de analise indisponível ({exc})",
            proximo="ops listar instancia",
        ) from None
    except subprocess.TimeoutExpired:
        raise Recusa(
            SAIDA_INDETERMINAVEL,
            "tempo-esgotado",
            onde="analise",
            recebido=obj_id,
            regra=REGRA_ANALITICO,
            cura="a leitura analítica excedeu o prazo máximo",
            proximo=f"busca ler-analise {shlex.quote(obj_id)}",
        ) from None

    dados: dict[str, Any] = {}
    if proc.stdout.strip():
        try:
            parsed = json.loads(proc.stdout.strip().splitlines()[-1])
            if isinstance(parsed, dict):
                dados = parsed
        except ValueError:
            dados = {}
    return int(proc.returncode), dados, proc.stderr.strip()


def _traduzir_erro_analise(
    rc: int,
    dados: Mapping[str, Any],
    stderr_txt: str,
    alvo: AlvoAnalitico,
) -> Recusa:
    causa = str(dados.get("causa") or "").strip()
    correcao = str(dados.get("correcao") or "").strip()
    if causa == "identificador-desconhecido":
        return Recusa(
            SAIDA_ENGANO,
            "chave-inexistente",
            onde="chave",
            recebido=alvo.chave,
            regra=REGRA_ANALITICO,
            cura=f"objeto analítico '{alvo.identificador}' não existe no catálogo",
            proximo="acervo listar analise",
        )
    if rc == SAIDA_BLOQUEIO or causa in {"acesso-negado", "identidade-ausente"}:
        return Recusa(
            SAIDA_BLOQUEIO,
            "acesso-negado",
            onde="analise",
            recebido=alvo.chave,
            regra=REGRA_ANALITICO,
            cura=f"acesso negado à leitura analítica ({causa or 'sem permissão'})",
            proximo="",
        )
    if rc == SAIDA_QUEBRA or causa in {"registro-ausente", "dependencia-ou-executor-indisponivel"}:
        return Recusa(
            SAIDA_QUEBRA,
            "dependencia-indisponivel",
            onde="analise",
            recebido=alvo.chave,
            regra=REGRA_ANALITICO,
            cura=f"serviço ou banco de análise indisponível ({causa or stderr_txt or 'sem resposta'})",
            proximo="ops listar instancia",
        )
    if causa in {"objeto-vencido", "execucao-vencida"}:
        return Recusa(
            SAIDA_INDETERMINAVEL,
            "objeto-vencido",
            onde="chave",
            recebido=alvo.chave,
            regra=REGRA_ANALITICO,
            cura=f"o objeto '{alvo.identificador}' venceu ({causa})",
            proximo="acervo listar analise",
        )
    if causa == "pagina-invalida":
        return Recusa(
            SAIDA_ERRO,
            "flag-invalida",
            onde="--linhas",
            recebido=alvo.chave,
            regra=REGRA_ANALITICO,
            cura="faixa de linhas inválida para tabela analítica; use a-b com até 500 linhas (ex.: 1-50)",
            proximo=f"busca ler-analise {shlex.quote(alvo.chave)} --linhas 1-50",
        )
    if rc == SAIDA_INDETERMINAVEL:
        cod = "tempo-esgotado" if ("tempo" in causa or "prazo" in causa) else "falha-interna"
        return Recusa(
            SAIDA_INDETERMINAVEL,
            cod,
            onde="analise",
            recebido=alvo.chave,
            regra=REGRA_ANALITICO,
            cura=causa or correcao or stderr_txt or "falha interna na leitura analítica",
            proximo=f"busca ler-analise {shlex.quote(alvo.chave)}",
        )
    return Recusa(
        SAIDA_ERRO,
        "forma-invalida",
        onde="analise",
        recebido=alvo.chave,
        regra=REGRA_ANALITICO,
        cura=causa or correcao or stderr_txt or "chamada inválida à leitura analítica",
        proximo=f"busca ler-analise {shlex.quote(alvo.chave)}",
    )


def _parsear_faixa_tabela(faixa_raw: str | None) -> tuple[int, int, str]:
    texto = (faixa_raw or LINHAS_TABELA_PADRAO).strip()
    m = _RE_FAIXA_TABELA.fullmatch(texto)
    if not m:
        raise Recusa(
            SAIDA_ERRO,
            "flag-invalida",
            onde="--linhas",
            recebido=texto,
            regra=REGRA_ANALITICO,
            cura="use faixa a-b (ex.: 1-50, máximo 500 linhas por página)",
            proximo=USO_LER_ANALISE,
        )
    ini = int(m.group(1))
    fim = int(m.group(2)) if m.group(2) is not None else ini
    if ini < 1 or fim < ini or (fim - ini) >= TETO_LINHAS_PAGINA:
        raise Recusa(
            SAIDA_ERRO,
            "flag-invalida",
            onde="--linhas",
            recebido=texto,
            regra=REGRA_ANALITICO,
            cura="use faixa a-b com 1 <= a <= b e no máximo 500 linhas por página",
            proximo=USO_LER_ANALISE,
        )
    return ini, fim, f"{ini}-{fim}"


def _total_linhas_tabela(manifesto: Mapping[str, Any], tabela: str) -> int | None:
    saidas = manifesto.get("saidas")
    if not isinstance(saidas, Mapping):
        return None
    meta = saidas.get(tabela)
    if isinstance(meta, Mapping) and isinstance(meta.get("linhas"), int):
        return int(meta["linhas"])
    return None


def _formatar_saidas_manifesto(alvo: AlvoAnalitico, saidas: Mapping[str, Any]) -> list[str]:
    linhas = ["saidas:"]
    for nome, meta in sorted(saidas.items()):
        if not isinstance(meta, Mapping):
            continue
        if "linhas" in meta:
            linhas.append(
                f"  - tabela {nome}: {meta['linhas']} linhas · {meta.get('bytes', '?')} bytes "
                f"(busca ler-analise {alvo.chave} --tabela {nome} --linhas 1-50)"
            )
        else:
            linhas.append(
                f"  - projecao {nome}: {meta.get('largura', '?')}x{meta.get('altura', '?')} "
                f"(busca ler-analise {alvo.chave} --projecao {nome})"
            )
    return linhas


_ESTADOS_EXECUCAO_LEGIVEIS = {"ativa": "em andamento"}


def _linhas_estado_execucao(alvo: AlvoAnalitico, dados: Mapping[str, Any]) -> list[str]:
    """Linhas do estado de uma execução no resumo em texto; nenhuma para base e resultado."""
    estado = str(dados.get("estado") or "").strip()
    if alvo.classe != "execucao" or not estado:
        return []
    linhas = [f"estado: {_ESTADOS_EXECUCAO_LEGIVEIS.get(estado, estado)}"]
    if estado == "ativa":
        if dados.get("iniciada_em"):
            linhas.append(f"iniciada em: {dados['iniciada_em']}")
        linhas.append(f"a análise ainda não terminou; repita `busca ler-analise {alvo.chave}` depois.")
        return linhas
    if dados.get("terminada_em"):
        linhas.append(f"terminada em: {dados['terminada_em']}")
    if estado in ("incompleta", "reprovada"):
        linhas.append(f"causa: {str(dados.get('causa') or 'causa não informada').strip()}")
    return linhas


def _renderizar_manifesto_texto(alvo: AlvoAnalitico, dados: Mapping[str, Any]) -> str:
    manifesto = dados.get("manifesto") if isinstance(dados.get("manifesto"), Mapping) else {}
    campos = (
        ("execucao_id", manifesto.get("execucao_id") or dados.get("execucao_id")),
        ("pergunta", manifesto.get("pergunta")),
        ("corte", manifesto.get("corte")),
        ("base_consumida", manifesto.get("base_consumida")),
        ("expires_at", dados.get("expires_at") or manifesto.get("expires_at")),
    )
    linhas = [f"chave: {alvo.chave}", *_linhas_estado_execucao(alvo, dados)]
    slug_r = str(manifesto.get("slug") or "").strip()
    ato_r = str(manifesto.get("ato") or "").strip()
    receita = f"{slug_r} ({ato_r})" if slug_r and ato_r else (slug_r or ato_r)
    if receita:
        linhas.append(f"receita: {receita}")
    linhas.extend(f"{rot}: {val}" for rot, val in campos if val is not None and str(val))
    saidas = manifesto.get("saidas")
    if isinstance(saidas, Mapping) and saidas:
        linhas.extend(_formatar_saidas_manifesto(alvo, saidas))
    return "\n".join(linhas) + "\n"


def _ler_tabela_analise(ped: PedidoAnalitico, ctx: ContextoAnalise, saida: TextIO) -> int:
    tabela = ped.tabela or ""
    ini, fim, faixa_str = _parsear_faixa_tabela(ped.linhas)
    rc, dados, err_txt = _chamar_analise_ler(
        ctx, ped.alvo.identificador, extras=("--tabela", tabela, "--linhas", faixa_str),
    )
    if rc != 0:
        raise _traduzir_erro_analise(rc, dados, err_txt, ped.alvo)

    total_linhas: int | None = None
    if not ped.alvo.identificador.startswith("ex-"):
        rc_m, dados_m, _ = _chamar_analise_ler(ctx, ped.alvo.identificador)
        if rc_m == 0 and isinstance(dados_m.get("manifesto"), Mapping):
            total_linhas = _total_linhas_tabela(dados_m["manifesto"], tabela)

    colunas = list(dados.get("colunas") or ())
    rows = list(dados.get("linhas") or ())
    fim_real = ini + len(rows) - 1 if rows else ini - 1
    parcial = total_linhas is not None and bool(rows) and fim < total_linhas
    proximo = "fim"
    if parcial and total_linhas is not None:
        prox_ini = fim + 1
        prox_fim = min(total_linhas, prox_ini + (fim - ini))
        proximo = (
            f"busca ler-analise {shlex.quote(ped.alvo.chave)} "
            f"--tabela {shlex.quote(tabela)} --linhas {prox_ini}-{prox_fim}"
        )

    parte = (
        f"linhas {ini}-{fim_real} de {total_linhas}"
        if total_linhas is not None and rows
        else f"linhas {faixa_str}"
    )
    payload: dict[str, Any] = {
        "cabecalho": f"{ped.alvo.chave} · tabela {tabela} · {parte}",
        "chave": ped.alvo.chave,
        "classe": ped.alvo.classe,
        "tabela": tabela,
        "colunas": colunas,
        "linhas": rows,
        "faixa": [ini, fim_real if rows else ini],
        "total_linhas": total_linhas,
        "parcial": parcial,
        "proximo": proximo,
        "expires_at": dados.get("expires_at"),
        "estado": dados.get("estado", "pronta"),
    }
    if ped.como_json:
        saida.write(json.dumps(payload, ensure_ascii=False) + "\n")
        saida.flush()
        return 0
    linhas_out = [payload["cabecalho"] + "\n"]
    if colunas:
        linhas_out.append("\t".join(str(c) for c in colunas) + "\n")
    linhas_out.extend("\t".join("" if v is None else str(v) for v in row) + "\n" for row in rows)
    if parcial:
        linhas_out.extend(("--\n", f"proximo: {proximo}\n"))
    saida.writelines(linhas_out)
    saida.flush()
    return 0


def _ler_projecao_analise(ped: PedidoAnalitico, ctx: ContextoAnalise, saida: TextIO) -> int:
    projecao = ped.projecao or ""
    rc, dados, err_txt = _chamar_analise_ler(ctx, ped.alvo.identificador, extras=("--projecao", projecao))
    if rc != 0:
        raise _traduzir_erro_analise(rc, dados, err_txt, ped.alvo)
    payload = {
        "cabecalho": f"{ped.alvo.chave} · projeção {projecao}",
        "chave": ped.alvo.chave,
        "classe": ped.alvo.classe,
        "projecao": projecao,
        "caminho": dados.get("caminho"),
        "parcial": False,
        "proximo": "fim",
        "estado": dados.get("estado", "pronta"),
    }
    if ped.como_json:
        saida.write(json.dumps(payload, ensure_ascii=False) + "\n")
    else:
        saida.write(f"{payload['cabecalho']}\ncaminho: {payload['caminho']}\n")
    saida.flush()
    return 0


def _ler_ultima_montagem(ped: PedidoAnalitico, ctx: ContextoAnalise, saida: TextIO) -> int:
    rc, dados, err_txt = _chamar_analise_ler(
        ctx, "", extras=("--receita", ped.alvo.identificador)
    )
    if rc != 0:
        raise _traduzir_erro_analise(rc, dados, err_txt, ped.alvo)
    payload: dict[str, Any] = {
        "chave": ped.alvo.chave,
        "classe": "receita",
        "receita": ped.alvo.identificador,
        "estado": "sem-montagem",
        "parcial": False,
        "proximo": "fim",
    }
    resultado_id = str(dados.get("resultado_id") or "").strip()
    if dados.get("estado") == "pronta" and resultado_id:
        payload.update(
            {
                "estado": "pronta",
                "resultado": f"resultado:{resultado_id}",
                "resultado_id": resultado_id,
                "terminada_em": dados.get("terminada_em"),
                "expires_at": dados.get("expires_at"),
                "manifesto": dados.get("manifesto"),
                "proximo": f"busca ler-analise resultado:{resultado_id}",
            }
        )
    if ped.como_json:
        saida.write(json.dumps(payload, ensure_ascii=False) + "\n")
    elif payload["estado"] == "pronta":
        saida.write(
            f"chave: {ped.alvo.chave}\nestado: montada\n"
            f"resultado: {payload['resultado']}\n"
            f"terminada em: {payload['terminada_em']}\n"
            f"vence em: {payload['expires_at']}\n"
            f"proximo: {payload['proximo']}\n"
        )
    else:
        saida.write(
            f"chave: {ped.alvo.chave}\nestado: sem montagem que esta conta possa ler\n"
        )
    saida.flush()
    return 0


def _ler_objeto_analise(ped: PedidoAnalitico, ctx: ContextoAnalise, saida: TextIO) -> int:
    _exigir_sujeito(ctx.env, ped.alvo.chave)
    if ped.alvo.classe == "receita":
        return _ler_ultima_montagem(ped, ctx, saida)
    if ped.tabela:
        return _ler_tabela_analise(ped, ctx, saida)
    if ped.projecao:
        return _ler_projecao_analise(ped, ctx, saida)
    rc, dados, err_txt = _chamar_analise_ler(ctx, ped.alvo.identificador)
    if rc != 0:
        raise _traduzir_erro_analise(rc, dados, err_txt, ped.alvo)
    if ped.como_json:
        payload = {"chave": ped.alvo.chave, "classe": ped.alvo.classe, "parcial": False, "proximo": "fim", **dados}
        saida.write(json.dumps(payload, ensure_ascii=False) + "\n")
        saida.flush()
        return 0
    texto = _renderizar_manifesto_texto(ped.alvo, dados)
    return _emitir_texto_fatiado(ped, texto, versao=ped.alvo.identificador[:12], saida=saida)


def _emitir_texto_fatiado(
    ped: PedidoAnalitico,
    texto: str,
    *,
    versao: str,
    saida: TextIO,
) -> int:
    max_b = ped.max_bytes if ped.max_bytes is not None else (None if ped.inteiro else teto_pagina_leitura())
    res = le_memoria(
        texto.encode("utf-8"),
        nome=ped.alvo.chave,
        linhas=ped.linhas,
        offset=ped.offset,
        max_bytes=max_b,
        inteiro=ped.inteiro,
    )
    if "erro" in res and "conteudo" not in res:
        raise Recusa(
            int(res.get("exit_code") or SAIDA_ERRO),
            "flag-invalida",
            onde="--linhas/--offset",
            recebido=ped.linhas or str(ped.offset),
            regra=REGRA_ANALITICO,
            cura=str(res.get("erro") or "faixa inválida"),
            proximo=f"busca ler-analise {shlex.quote(ped.alvo.chave)}",
        )
    ini_b, fim_b = res["bytes"]
    total_b = int(res.get("bytes_total") or 0)
    parcial = bool(res.get("parcial"))
    versao_final = versao or str(res.get("versao") or "")
    parte = "inteiro" if not parcial and ini_b == 0 else f"bytes {ini_b}–{fim_b} de {total_b}"
    extra_mb = f" --max-bytes {ped.max_bytes}" if ped.max_bytes else ""
    proximo = (
        f"busca ler-analise {shlex.quote(ped.alvo.chave)} --offset {fim_b}{extra_mb}"
        if parcial
        else "fim"
    )
    payload: dict[str, Any] = {
        "cabecalho": f"{ped.alvo.chave} · versão {versao_final} · {parte}",
        "chave": ped.alvo.chave,
        "classe": ped.alvo.classe,
        "versao": versao_final,
        "parte": parte,
        "parcial": parcial,
        "proximo": proximo,
        "bytes": [ini_b, fim_b],
        "total": total_b,
        "conteudo": str(res.get("conteudo") or ""),
    }
    if ped.como_json:
        saida.write(json.dumps(payload, ensure_ascii=False) + "\n")
        saida.flush()
        return 0
    saida.write(payload["cabecalho"] + "\n")
    conteudo = payload["conteudo"]
    if conteudo:
        saida.write(conteudo if conteudo.endswith("\n") else conteudo + "\n")
    if parcial:
        saida.write(f"--\nproximo: {proximo}\n")
    saida.flush()
    return 0


def executar_ler_analise(
    args: Sequence[str],
    *,
    saida: TextIO,
    erro: TextIO,
    env: Mapping[str, str] | None = None,
    bin_analise: Path | None = None,
) -> int:
    """Ponto de entrada do ato `busca ler-analise`."""
    amb = os.environ if env is None else env
    ctx = ContextoAnalise(env=amb, bin_analise=_caminho_bin_analise(bin_analise, amb))
    try:
        ped = parsear_pedido(args)
        return _ler_objeto_analise(ped, ctx, saida)
    except Recusa as rec:
        return escrever_lista([rec], fluxo=erro, verbo="busca", ato="ler-analise")
