"""Medidas de identidade e ciclo da fita, sem expor conteúdo do bruto (#2856 linhas 44 e 197)."""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import shlex
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Any

_BIN_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
_RAIZ_REPO = os.path.dirname(_BIN_DIR)
_LIB_DIR = os.path.join(_RAIZ_REPO, "lib")
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

import oplog  # noqa: E402
from ajuda.servir import (  # noqa: E402
    DetalheRecusaUso,
    atender_ajuda_se_pedida,
    construir_recusa_uso,
    recusar_flag,
)
from cliente_io.recusa import escrever_lista as _escrever_recusa_lista  # noqa: E402

_VERBO_AJUDA = "ops"
_ATO_AJUDA = "ler"
_AJUDA_TOKENS = frozenset({"--help", "-h", "--ajuda", "ajuda", "help", "--ajuda-flags", "--usage"})
_FLAGS_COM_VALOR = frozenset({
    "--linhas",
    "--paginas",
    "--offset",
    "--max-bytes",
    "--modo",
    "--dpi",
    "--encoding",
    "--termo",
    "--versao",
    "--capitulo",
    "--destino",
    "--tabela",
    "--projecao",
    "--limite",
    "--cursor",
})
_PARTICOES_ACERVO = frozenset({"biblioteca", "casa", "tesauro"})
_PARTICOES_ACERVO_MIN_POS = 3


def _tokens_args(args: Any) -> list[str]:
    if isinstance(args, list):
        return [str(x) for x in args if str(x)]
    if isinstance(args, str):
        texto = args.strip()
        if not texto:
            return []
        try:
            return shlex.split(texto)
        except ValueError:
            return texto.split()
    return []


def _posicionais(tokens: list[str]) -> list[str]:
    pos: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in _FLAGS_COM_VALOR:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        pos.append(tok)
        i += 1
    return pos


def _identidade_por_args(tool: str, pos: list[str]) -> tuple[str | None, str | None]:
    if not pos:
        return None, None
    primeiro = pos[0].strip()
    if not primeiro:
        return None, None
    if ":" in primeiro:
        return primeiro.split(":", 1)[0], primeiro
    if tool == "busca":
        return "documento", primeiro
    if primeiro in _PARTICOES_ACERVO and len(pos) >= _PARTICOES_ACERVO_MIN_POS:
        ent = pos[1].strip()
        sel = pos[2].strip()
        if primeiro == "casa":
            return ent, f"{ent}:{sel}"
        return f"{primeiro}:{ent}", f"{primeiro}:{ent}:{sel}"
    if len(pos) >= 2:
        return primeiro, f"{primeiro}:{pos[1].strip()}"
    return "acervo", primeiro


def _identificar_documento(reg: dict[str, Any]) -> tuple[str | None, str | None, bool]:
    tool = reg.get("tool")
    ato = reg.get("ato")
    exit_code = reg.get("exit_code")
    if exit_code not in (0, None):
        return None, None, False
    if tool == "ler_arquivo":
        chave_raw = str(reg.get("chave") or "").strip()
        if ":" in chave_raw:
            return chave_raw.split(":", 1)[0], chave_raw, True
        return None, None, False
    if tool not in ("busca", "acervo") or ato != "ler":
        return None, None, False
    tokens = _tokens_args(reg.get("args"))
    if any(t in _AJUDA_TOKENS for t in tokens):
        return None, None, False
    esp, chave = reg.get("documento_especie"), reg.get("documento_chave")
    if esp and chave:
        return str(esp), str(chave), True
    esp_arg, chave_arg = _identidade_por_args(str(tool), _posicionais(tokens))
    return esp_arg, chave_arg, True


def _acumular_fita(fitas: dict[str, dict[str, Any]], reg: dict[str, Any], sid: str) -> None:
    fita = fitas.setdefault(
        sid,
        {"sessao_id": sid, "cadeira": reg.get("cadeira"), "abriu": None, "fechou": None, "desfecho": None, "giros": 0},
    )
    if not fita["cadeira"] and reg.get("cadeira"):
        fita["cadeira"] = reg.get("cadeira")
    ts = reg.get("ts")
    ev = reg.get("evento")
    abertura = (
        (reg.get("tool") in ("monta_sessao", "monta-sessao") and not ev and not reg.get("erro"))
        or ev in ("sessao_aberta", "abertura")
    )
    if abertura and ts:
        fita["abriu"] = min(fita["abriu"], ts) if fita["abriu"] else ts
    if ev == "fecho" and ts:
        fita["fechou"] = max(fita["fechou"], ts) if fita["fechou"] else ts
        fita["desfecho"] = fita["desfecho"] or "fecho"
    elif ev == "sessao_encerrada" and ts:
        desfecho = reg.get("desfecho") or "descanso"
        if desfecho == "descanso":
            fita["fechou"] = max(fita["fechou"], ts) if fita["fechou"] else ts
            fita["desfecho"] = "descanso"
        elif fita["desfecho"] is None:
            fita["desfecho"] = desfecho
    if oplog.tipo_da_linha(reg) == "giro":
        fita["giros"] += 1


def _fechar_fitas(fitas: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    for fita in fitas.values():
        fita["integra"] = False
        fita["duracao_s"] = None
        if not (fita["abriu"] and fita["fechou"]):
            continue
        try:
            dt_abriu = datetime.fromisoformat(fita["abriu"])
            dt_fechou = datetime.fromisoformat(fita["fechou"])
        except ValueError:
            continue
        if dt_fechou >= dt_abriu:
            fita["integra"] = True
            fita["duracao_s"] = (dt_fechou - dt_abriu).total_seconds()
    return list(fitas.values())


def _agregar_por_documento(docs: Counter[tuple[str, str, Any, str]]) -> list[dict[str, Any]]:
    totais: Counter[tuple[str, str]] = Counter()
    sessoes: dict[tuple[str, str], set[str]] = defaultdict(set)
    cadeiras: dict[tuple[str, str], set[str]] = defaultdict(set)
    for (esp, chave, cadeira, sid), count in docs.items():
        par = (esp, chave)
        totais[par] += count
        sessoes[par].add(sid)
        if cadeira:
            cadeiras[par].add(str(cadeira))
    ordenado = sorted(totais.items(), key=lambda item: (-item[1], item[0][1], item[0][0]))
    return [
        {
            "especie": esp,
            "chave": chave,
            "leituras": n,
            "sessoes": len(sessoes[(esp, chave)]),
            "cadeiras": sorted(cadeiras[(esp, chave)]),
        }
        for (esp, chave), n in ordenado
    ]


def medir(registros) -> dict[str, Any]:
    fitas: dict[str, dict[str, Any]] = {}
    docs: Counter[tuple[str, str, Any, str]] = Counter()
    sem_documento = 0
    sondas = 0
    for reg in registros:
        if oplog.origem_da_linha(reg) == "sonda" or reg.get("origem") == "sonda":
            sondas += 1
            continue
        sid = reg.get("sessao_id")
        if sid in (None, "", "-"):
            continue
        _acumular_fita(fitas, reg, str(sid))
        esp, chave, eh_leitura_doc = _identificar_documento(reg)
        if eh_leitura_doc:
            if esp and chave:
                docs[(esp, chave, reg.get("cadeira"), str(sid))] += 1
            else:
                sem_documento += 1
    fitas_lista = _fechar_fitas(fitas)
    por_documento = _agregar_por_documento(docs)
    docs_ordenados = sorted(docs.items(), key=lambda item: (-item[1], item[0][1], str(item[0][2] or ""), item[0][3]))
    return {
        "fitas": fitas_lista,
        "total_fitas": len(fitas_lista),
        "fitas_integras": sum(f["integra"] for f in fitas_lista),
        "fitas_encerradas": sum(1 for f in fitas_lista if f["fechou"] is not None),
        "fitas_sem_encerramento": sum(1 for f in fitas_lista if f["fechou"] is None),
        "fitas_abandonadas": sum(1 for f in fitas_lista if f["desfecho"] == "abandonada"),
        "sondas_excluidas": sondas,
        "total_leituras_documento": sum(docs.values()),
        "documentos_distintos": len(por_documento),
        "por_documento": por_documento,
        "documentos": [
            {"especie": k[0], "chave": k[1], "cadeira": k[2], "sessao_id": k[3], "leituras": n}
            for k, n in docs_ordenados
        ],
        "leituras_sem_identidade_documento": sem_documento,
    }


def _rotulo_janela(resultado: dict[str, Any]) -> str:
    desde = str(resultado.get("desde") or "")
    ate = str(resultado.get("ate") or "")
    return desde if desde == ate else f"{desde}..{ate}"


def _linha_csv(campos: list[Any]) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="").writerow(campos)
    return buf.getvalue()


def documentos_csv(resultado: dict[str, Any]) -> list[str]:
    linhas = [_linha_csv(["chave", "especie", "leituras", "sessoes", "cadeiras"])]
    for item in resultado.get("por_documento", []):
        linhas.append(
            _linha_csv([
                item["chave"],
                item["especie"],
                item["leituras"],
                item["sessoes"],
                ";".join(item.get("cadeiras") or []),
            ])
        )
    return linhas


def documentos_texto(resultado: dict[str, Any]) -> list[str]:
    rotulo = _rotulo_janela(resultado)
    total = int(resultado.get("total_leituras_documento") or 0)
    distintos = int(resultado.get("documentos_distintos") or 0)
    sem_id = int(resultado.get("leituras_sem_identidade_documento") or 0)
    linhas = [
        f"== metrica documentos — {rotulo} · fonte: bruto == "
        f"{total} leituras · {distintos} documentos · {sem_id} sem identidade"
    ]
    if resultado.get("dias_ausentes"):
        linhas.append("dias ausentes: " + ", ".join(resultado["dias_ausentes"]))
    linhas.append(f"{'leituras':>8s}  {'sess':>4s}  {'chave':48s}  cadeiras")
    for item in resultado.get("por_documento", []):
        cads = ",".join(item.get("cadeiras") or []) or "-"
        linhas.append(f"{item['leituras']:8d}  {item['sessoes']:4d}  {item['chave']:48s}  {cads}")
    if resultado.get("linhas_ilegiveis"):
        linhas.append(f"({resultado['linhas_ilegiveis']} linhas ilegiveis: disco ou escrita interrompida)")
    return linhas


def fitas_csv(resultado: dict[str, Any]) -> list[str]:
    linhas = [_linha_csv(["sessao_id", "cadeira", "abriu", "fechou", "desfecho", "integra", "duracao_s", "giros"])]
    for item in resultado.get("fitas", []):
        linhas.append(
            _linha_csv([
                item["sessao_id"],
                item["cadeira"] or "",
                item["abriu"] or "",
                item["fechou"] or "",
                item["desfecho"] or "",
                item["integra"],
                "" if item["duracao_s"] is None else item["duracao_s"],
                item["giros"],
            ])
        )
    return linhas


def fitas_texto(resultado: dict[str, Any]) -> list[str]:
    rotulo = _rotulo_janela(resultado)
    linhas = [
        f"== metrica fitas — {rotulo} · fonte: bruto == "
        f"{resultado['total_fitas']} fitas · {resultado['fitas_integras']} integras · "
        f"{resultado['fitas_encerradas']} encerradas · {resultado['fitas_sem_encerramento']} sem encerramento · "
        f"{resultado['fitas_abandonadas']} abandonadas"
    ]
    if resultado.get("dias_ausentes"):
        linhas.append("dias ausentes: " + ", ".join(resultado["dias_ausentes"]))
    if resultado.get("linhas_ilegiveis"):
        linhas.append(f"({resultado['linhas_ilegiveis']} linhas ilegiveis: disco ou escrita interrompida)")
    return linhas


def _recusar_uso(ato: str, recebido: str, cura: str) -> int:
    rec = construir_recusa_uso(
        _VERBO_AJUDA,
        _ATO_AJUDA,
        DetalheRecusaUso(
            codigo="forma-invalida",
            onde=f"ops ler telemetria {ato}",
            recebido=recebido,
            cura=cura,
            proximo="ops ler --help",
        ),
    )
    _escrever_recusa_lista([rec])
    return 2


def _construir_parser(ato: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=f"metrica {ato}", add_help=False)
    p.add_argument("dia", nargs="?", default="")
    p.add_argument("--desde", default="")
    p.add_argument("--ate", default="")
    p.add_argument("--cadeira", default="")
    p.add_argument("--sessao", default="")
    p.add_argument("--json", dest="como_json", action="store_true")
    p.add_argument("--resumo", action="store_true")
    p.add_argument("--csv", action="store_true")
    p.add_argument("-h", "--help", "--ajuda", dest="ajuda", action="store_true")
    return p


def _resolver_janela(args: argparse.Namespace, ato: str) -> tuple[date, date] | int:
    hoje = datetime.now().astimezone().date().isoformat()
    try:
        if args.desde or args.ate:
            inicio = date.fromisoformat(args.desde or args.ate)
            fim = date.fromisoformat(args.ate or args.dia or hoje)
        else:
            dia = date.fromisoformat(args.dia or hoje)
            inicio = fim = dia
    except ValueError:
        recebido = args.desde or args.ate or args.dia
        return _recusar_uso(ato, str(recebido), "use datas válidas no formato AAAA-MM-DD")
    if fim < inicio:
        return _recusar_uso(ato, f"--desde {inicio} --ate {fim}", "informe --desde anterior ou igual a --ate")
    return inicio, fim


def main(ato: str, argv: list[str]) -> int:
    parser = _construir_parser(ato)
    args, sobra = parser.parse_known_args(argv)
    if args.ajuda:
        return atender_ajuda_se_pedida(_VERBO_AJUDA, [_ATO_AJUDA, "--help"]) or 0
    if sobra:
        extra = sobra[0]
        if extra.startswith("-"):
            flags_validas = sorted(
                {
                    opt
                    for acao in parser._actions
                    for opt in acao.option_strings
                    if opt.startswith("--") and opt not in ("--help", "--ajuda")
                }
            )
            return recusar_flag(
                _VERBO_AJUDA,
                _ATO_AJUDA,
                extra,
                subcomando="telemetria",
                flags_validas_override=flags_validas,
                escopo_override=f"{_VERBO_AJUDA} {_ATO_AJUDA} telemetria {ato}",
            )
        return _recusar_uso(ato, extra, f"argumento inesperado em ops ler telemetria {ato}")
    if args.como_json and (args.resumo or args.csv):
        return _recusar_uso(ato, "--json", "não combine --json com --resumo ou --csv")
    if args.resumo and args.csv:
        return _recusar_uso(ato, "--resumo --csv", "escolha apenas um formato entre --resumo e --csv")

    janela = _resolver_janela(args, ato)
    if isinstance(janela, int):
        return janela
    inicio, fim = janela

    leitura = oplog.ler(inicio.isoformat(), fim.isoformat())
    registros = [
        reg
        for reg in leitura
        if (not args.cadeira or reg.get("cadeira") == args.cadeira)
        and (not args.sessao or str(reg.get("sessao_id") or "").startswith(args.sessao))
    ]
    resultado = medir(registros)
    dias = [(inicio + timedelta(days=n)).isoformat() for n in range((fim - inicio).days + 1)]
    tamanhos = {d: oplog.tamanho_dia(d) for d in dias}
    resultado.update(
        fonte="bruto",
        desde=str(inicio),
        ate=str(fim),
        log_bytes_por_dia=tamanhos,
        log_bytes=sum(n for n in tamanhos.values() if n is not None),
        dias_ausentes=[d for d, n in tamanhos.items() if n is None],
        cobertura="só a janela consultada; o bruto expira em 35 dias; abertura ou fecho fora dela não são inferidos",
        linhas_ilegiveis=leitura.ilegiveis,
    )
    if ato == "documentos":
        resultado.pop("fitas")
    if args.csv:
        linhas = documentos_csv(resultado) if ato == "documentos" else fitas_csv(resultado)
        for linha in linhas:
            print(linha)
        return 0
    if args.resumo:
        linhas = documentos_texto(resultado) if ato == "documentos" else fitas_texto(resultado)
        for linha in linhas:
            print(linha)
        return 0
    print(json.dumps(resultado, ensure_ascii=False, indent=2))
    return 0
