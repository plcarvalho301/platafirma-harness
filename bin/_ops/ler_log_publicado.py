#!/usr/bin/env python3
"""Leitura canônica de logs publicados `log:<porta|teste|release-gate|release-promover>/<arquivo>` via `ops ler telemetria` (DT 1604).

Serve fora e dentro da porta sem depender de `ler_arquivo`:
- valida o formato `log:<porta|teste|release-gate|release-promover>/<arquivo>` (sem subdiretórios; em `porta`, exige `.json`);
- confina o alvo ao diretório publicado do escopo recusando escape por symlink com saída 2 (`caminho-fora-da-raiz`) e aviso de depreciação de `fora-de-morada`;
- fatia por `--linhas`, `--termo`, `--offset` e `--max-bytes` em fronteira UTF-8 segura;
- emite texto puro (padrão) ou envelope JSON estruturado (`--json`) e recusa canônica de 6 campos em stderr.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

_RE_CHAVE_LOG = re.compile(
    r"^log:(porta|teste|release-gate|release-promover)/([A-Za-z0-9][A-Za-z0-9._@-]*)$"
)
_TETO_PADRAO = 50_000
_CONTINUACAO_UTF8 = range(0x80, 0xC0)
_REGRA_FORMATO = "verbo:ops §Ler e listar · log:<porta|teste|release-gate|release-promover>/<arquivo>"
_AVISO_DEPRECIACAO_ESCAPE = (
    "ops ler telemetria: aviso — código `fora-de-morada` (saída 4) depreciado; "
    "substituído por `caminho-fora-da-raiz` (saída 2)"
)


def _recusar(
    exit_code: int,
    codigo: str,
    *,
    onde: str,
    recebido: str,
    regra: str,
    cura: str,
    proximo: str,
    aviso: str | None = None,
) -> int:
    if aviso:
        sys.stderr.write(f"{aviso}\n")
    erro = {
        "codigo": codigo,
        "onde": onde,
        "recebido": str(recebido)[:200],
        "regra": regra,
        "cura": cura,
        "proximo": proximo,
    }
    sys.stderr.write(json.dumps({"erro": erro, "erros": [erro]}, ensure_ascii=False) + "\n")
    sys.stderr.flush()
    return exit_code


def resolver_diretorio_log(
    escopo: str,
    *,
    instancia_raiz: Path | None = None,
    resultado_dir: Path | None = None,
) -> Path:
    """Resolve o diretório físico de um escopo de log publicado (`porta`, `teste`, `release-gate`, `release-promover`)."""
    if escopo == "porta":
        if resultado_dir is not None:
            return Path(resultado_dir)
        env_res = (os.environ.get("PF_PORTA_RESULTADOS_DIR") or "").strip()
        if env_res:
            return Path(env_res)
    if instancia_raiz is not None:
        base = Path(instancia_raiz)
    else:
        env_i = (os.environ.get("PLATAFIRMA_INSTANCIA") or "").strip()
        base = Path(env_i) if env_i else Path("/srv/platafirma/casa")
    return base / "var" / "log" / escopo


def _recuar_fronteira_utf8(dados: bytes) -> bytes:
    fim = len(dados)
    while fim > 0 and dados[fim - 1] in _CONTINUACAO_UTF8:
        fim -= 1
    if fim < len(dados):
        # Garante que o byte inicial de uma sequência multibyte incompleta também seja recuado.
        try:
            dados[:fim].decode("utf-8")
            return dados[:fim]
        except UnicodeDecodeError:
            return dados[: max(0, fim - 1)]
    try:
        dados.decode("utf-8")
        return dados
    except UnicodeDecodeError:
        rec = len(dados) - 1
        while rec > 0 and (len(dados) - rec) <= 4:
            try:
                dados[:rec].decode("utf-8")
                return dados[:rec]
            except UnicodeDecodeError:
                rec -= 1
        return dados


def _filtrar_termo(texto: str, termo: str, *, linha_inicial: int = 1) -> str:
    alvo = termo.casefold()
    saida: list[str] = []
    for idx, ln in enumerate(texto.splitlines(keepends=True), start=linha_inicial):
        if alvo in ln.casefold():
            sufixo = "" if ln.endswith("\n") else "\n"
            saida.append(f"{idx}: {ln}{sufixo}")
    return "".join(saida)


def _aplicar_linhas(texto: str, spec: str) -> tuple[str, int]:
    s = spec.strip()
    todas = texto.splitlines(keepends=True)
    total = len(todas)
    if s.startswith("-") and s[1:].isdigit():
        n = int(s[1:])
        if n <= 0:
            raise ValueError("faixa de linhas inválida")
        ini = max(1, total - n + 1)
        return "".join(todas[ini - 1 :]), ini
    if "-" in s:
        p_ini, p_fim = s.split("-", 1)
        if not p_ini.isdigit() or (p_fim and not p_fim.isdigit()):
            raise ValueError("faixa de linhas inválida")
        ini = int(p_ini)
        fim = int(p_fim) if p_fim else None
        if ini < 1 or (fim is not None and fim < ini):
            raise ValueError("faixa de linhas inválida")
        fatia = todas[ini - 1 : fim] if fim is not None else todas[ini - 1 :]
        return "".join(fatia), ini
    if s.isdigit():
        ini = int(s)
        if ini < 1:
            raise ValueError("faixa de linhas inválida")
        return "".join(todas[ini - 1 : ini]), ini
    raise ValueError("faixa de linhas inválida")


def _parse_args(argv: list[str]) -> tuple[dict[str, Any] | None, int | None]:
    chave = ""
    opcoes: dict[str, Any] = {
        "linhas": None,
        "offset": 0,
        "max_bytes": None,
        "termo": None,
        "json": False,
    }
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--json":
            opcoes["json"] = True
            i += 1
        elif tok in ("--linhas", "--offset", "--max-bytes", "--termo"):
            if i + 1 >= len(argv):
                rc = _recusar(
                    2,
                    "flag-sem-valor",
                    onde=tok,
                    recebido=tok,
                    regra=_REGRA_FORMATO,
                    cura=f"{tok} exige valor",
                    proximo="ops ler telemetria log:teste/<arquivo>",
                )
                return None, rc
            chave_opt = tok[2:].replace("-", "_")
            opcoes[chave_opt] = argv[i + 1]
            i += 2
        elif tok.startswith("--") and "=" in tok:
            flag, val = tok.split("=", 1)
            if flag not in ("--linhas", "--offset", "--max-bytes", "--termo"):
                rc = _recusar(
                    2,
                    "flag-desconhecida",
                    onde=flag,
                    recebido=tok,
                    regra=_REGRA_FORMATO,
                    cura=f"flag desconhecida {flag}",
                    proximo="ops ler telemetria log:teste/<arquivo>",
                )
                return None, rc
            opcoes[flag[2:].replace("-", "_")] = val
            i += 1
        elif tok.startswith("-"):
            rc = _recusar(
                2,
                "flag-desconhecida",
                onde=tok,
                recebido=tok,
                regra=_REGRA_FORMATO,
                cura=f"flag desconhecida {tok}",
                proximo="ops ler telemetria log:teste/<arquivo>",
            )
            return None, rc
        elif not chave:
            chave = tok.strip()
            i += 1
        else:
            rc = _recusar(
                2,
                "argumento-inesperado",
                onde="ops ler telemetria",
                recebido=tok,
                regra=_REGRA_FORMATO,
                cura=f"argumento inesperado {tok!r}",
                proximo=f"ops ler telemetria {chave}",
            )
            return None, rc

    if not chave:
        rc = _recusar(
            2,
            "chave-ausente",
            onde="ops ler telemetria",
            recebido="",
            regra=_REGRA_FORMATO,
            cura="informe log:<porta|teste|release-gate|release-promover>/<arquivo>",
            proximo="ops ler telemetria log:teste/<arquivo>",
        )
        return None, rc

    try:
        offset_i = int(opcoes["offset"])
        if offset_i < 0:
            raise ValueError("offset negativo")
        opcoes["offset"] = offset_i
        if opcoes["max_bytes"] is not None:
            max_i = int(opcoes["max_bytes"])
            if max_i <= 0:
                raise ValueError("max_bytes inválido")
            opcoes["max_bytes"] = max_i
    except (TypeError, ValueError):
        rc = _recusar(
            2,
            "flag-invalida",
            onde="offset/max-bytes",
            recebido=f"offset={opcoes['offset']} max_bytes={opcoes['max_bytes']}",
            regra=_REGRA_FORMATO,
            cura="offset (>= 0) e max-bytes (>= 1) devem ser inteiros",
            proximo=f"ops ler telemetria {chave}",
        )
        return None, rc

    opcoes["chave"] = chave
    return opcoes, None


def ler_log_publicado(
    chave: str,
    *,
    linhas: str | None = None,
    termo: str | None = None,
    offset: int = 0,
    max_bytes: int | None = None,
    instancia_raiz: Path | None = None,
    resultado_dir: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    """Valida, confina e lê um log publicado, devolvendo `(exit_code, payload)`."""
    m = _RE_CHAVE_LOG.fullmatch(chave)
    if not m:
        return 2, {
            "codigo": "chave-mal-formada",
            "onde": "chave",
            "recebido": chave,
            "regra": "formato-chave-log",
            "cura": "use log:<porta|teste|release-gate|release-promover>/<arquivo> sem subdiretórios",
            "proximo": "ops ler telemetria log:teste/<arquivo>",
        }
    escopo, arquivo = m.group(1), m.group(2)
    if escopo == "porta" and not arquivo.endswith(".json"):
        return 2, {
            "codigo": "chave-mal-formada",
            "onde": "chave",
            "recebido": chave,
            "regra": "formato-chave-log",
            "cura": "log da porta aceita apenas resultado <id>.json",
            "proximo": "ops ler telemetria log:porta/<id>.json",
        }
    base = resolver_diretorio_log(
        escopo, instancia_raiz=instancia_raiz, resultado_dir=resultado_dir
    )
    arq = base / arquivo
    if arq.exists() or arq.is_symlink():
        try:
            Path(os.path.realpath(arq)).relative_to(base.resolve())
        except ValueError:
            prox = (
                "ops ler telemetria log:porta/<id>.json"
                if escopo == "porta"
                else f"ops ler telemetria log:{escopo}/<arquivo>"
            )
            return 2, {
                "codigo": "caminho-fora-da-raiz",
                "onde": "chave",
                "recebido": chave,
                "regra": "referencia:verbo#o-erro",
                "cura": (
                    f"link simbólico em var/log/{escopo} aponta para fora do diretório publicado; "
                    f"informe um arquivo dentro de log:{escopo}/"
                ),
                "proximo": prox,
                "aviso": _AVISO_DEPRECIACAO_ESCAPE,
            }
    if not arq.is_file():
        return 1, {
            "codigo": "chave-inexistente",
            "onde": "chave",
            "recebido": chave,
            "regra": "existencia-do-log",
            "cura": (
                f"arquivo de log inexistente ou ainda não gravado em {chave}; se a chamada "
                "ainda estiver em andamento, espere e leia esta chave de novo, sem repetir a chamada"
            ),
            "proximo": f"ops ler telemetria {chave}",
        }
    try:
        bruto_txt = arq.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return 3, {
            "codigo": "erro-de-leitura",
            "onde": "chave",
            "recebido": chave,
            "regra": "leitura-log-publicado",
            "cura": f"não foi possível ler {chave}: {exc}",
            "proximo": f"ops ler telemetria {chave}",
        }

    corpo = bruto_txt
    linha_ini = 1
    if linhas:
        try:
            corpo, linha_ini = _aplicar_linhas(corpo, str(linhas))
        except ValueError:
            return 2, {
                "codigo": "flag-invalida",
                "onde": "--linhas",
                "recebido": str(linhas),
                "regra": _REGRA_FORMATO,
                "cura": "--linhas aceita N, N-M, N- ou -N (base 1)",
                "proximo": f"ops ler telemetria {chave} --linhas 1-100",
            }
    if termo is not None and str(termo) != "":
        corpo = _filtrar_termo(corpo, str(termo), linha_inicial=linha_ini)

    bruto = corpo.encode("utf-8", errors="replace")
    limite = int(max_bytes) if (max_bytes is not None and int(max_bytes) > 0) else _TETO_PADRAO
    fatia_b = bruto[offset : offset + limite]
    parcial = (offset + len(fatia_b)) < len(bruto)
    if parcial:
        fatia_b = _recuar_fronteira_utf8(fatia_b)
    conteudo = fatia_b.decode("utf-8", errors="replace")
    payload: dict[str, Any] = {
        "exit_code": 0,
        "chave": chave,
        "via": "ops ler telemetria",
        "conteudo": conteudo,
        "offset": offset,
        "bytes_servidos": len(fatia_b),
        "bytes_total": len(bruto),
        "parcial": parcial,
    }
    if termo is not None and str(termo) != "":
        payload["termo"] = str(termo)
    if parcial:
        payload["proximo"] = f"ops ler telemetria {chave} --offset {offset + len(fatia_b)}"
    return 0, payload


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    opcoes, rc_err = _parse_args(args)
    if rc_err is not None or opcoes is None:
        return rc_err if rc_err is not None else 2

    rc, res = ler_log_publicado(
        opcoes["chave"],
        linhas=opcoes["linhas"],
        termo=opcoes["termo"],
        offset=opcoes["offset"],
        max_bytes=opcoes["max_bytes"],
    )
    if rc != 0:
        return _recusar(
            rc,
            res["codigo"],
            onde=res["onde"],
            recebido=res["recebido"],
            regra=res["regra"],
            cura=res["cura"],
            proximo=res["proximo"],
            aviso=res.get("aviso"),
        )
    if opcoes["json"]:
        sys.stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(res["conteudo"])
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
