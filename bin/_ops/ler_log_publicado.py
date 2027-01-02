#!/usr/bin/env python3
"""Leitura canônica de logs publicados `log:<porta|teste|release-gate|release-promover>/<arquivo>` via `ops ler telemetria` (DT 1604).

Serve fora e dentro da porta sem depender de `ler_arquivo`:
- valida o formato `log:<porta|teste|release-gate|release-promover>/<arquivo>` (sem subdiretórios; em `porta`, exige `.json`); `seg` fica reservado ao verbo `seg ler trilha` (`permitir_seg=True`);
- em `seg`, a trilha do verbo de segurança, oculta a senha antes de fatiar e de procurar, e avisa em que linhas o arquivo a guarda em claro;
- confina o alvo ao diretório publicado do escopo recusando escape por symlink com saída 2 (`caminho-fora-da-raiz`) e aviso de depreciação de `fora-de-morada`;
- fatia por `--linhas`, `--termo`, `--offset` e `--max-bytes` em fronteira UTF-8 segura;
- lê `--termo` como expressão regular, sempre sem diferenciar maiúscula, e como texto exato com `--literal`;
- emite texto puro (padrão) ou envelope JSON estruturado (`--json`) e recusa pelo emissor comum `cliente_io.recusa`.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

_LIB_DIR = Path(__file__).resolve().parents[2] / "lib"
if str(_LIB_DIR) not in sys.path:
    sys.path.insert(0, str(_LIB_DIR))

from cliente_io.recusa import Recusa, escrever
from segredo.ocultar_da_trilha import ocultar_na_linha

ESCOPOS_LOG_PUBLICADO: tuple[str, ...] = (
    "porta",
    "teste",
    "release-gate",
    "release-promover",
)
_ESCOPOS_ALT = "|".join(ESCOPOS_LOG_PUBLICADO)
_RE_CHAVE_LOG = re.compile(
    rf"^log:({_ESCOPOS_ALT})/([A-Za-z0-9][A-Za-z0-9._@-]*)$"
)
_TETO_PADRAO = 50_000
_CONTINUACAO_UTF8 = range(0x80, 0xC0)
_ONDE = "ops ler telemetria"
_FORMATO_CHAVE = f"log:<{_ESCOPOS_ALT}>/<arquivo>"
FLAGS_COM_VALOR_LEITURA = ("--linhas", "--offset", "--max-bytes", "--termo")
_FLAGS_COM_VALOR = FLAGS_COM_VALOR_LEITURA
# `--ignore-case` não muda a leitura do log; aceitá-la deixa a chamada que serve à árvore da release servir aqui.
_FLAGS_SEM_VALOR = ("--literal", "--ignore-case", "--json")
_AVISO_DEPRECIACAO_ESCAPE = (
    "ops ler telemetria: aviso — código `fora-de-morada` (saída 4) depreciado; "
    "substituído por `caminho-fora-da-raiz` (saída 2)"
)


def _flag_desconhecida(flag: str, recebido: str) -> Recusa:
    return Recusa(
        2,
        "flag-desconhecida",
        onde=flag,
        recebido=recebido,
        fatos={"flag": flag, "aceitas": [*_FLAGS_COM_VALOR, *_FLAGS_SEM_VALOR]},
    )


def resolver_diretorio_log(
    escopo: str,
    *,
    instancia_raiz: Path | None = None,
    resultado_dir: Path | None = None,
) -> Path:
    """Resolve o diretório físico de um escopo de log publicado (`porta`, `teste`, `release-gate`, `release-promover`, `seg`)."""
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


def _ocultar_na_trilha(texto: str) -> tuple[str, list[int]]:
    """Oculta a senha na trilha do verbo seg e diz os números das linhas em que ela estava em claro."""
    gravadas = texto.split("\n")
    servidas = [ocultar_na_linha(linha) for linha in gravadas]
    em_claro = [
        numero
        for numero, (gravada, servida) in enumerate(zip(gravadas, servidas, strict=True), start=1)
        if gravada != servida
    ]
    return "\n".join(servidas), em_claro


def _padrao_do_termo(termo: str, *, literal: bool) -> re.Pattern[str]:
    try:
        return re.compile(re.escape(termo) if literal else termo, re.IGNORECASE)
    except re.error:
        raise Recusa(2, "padrao-invalido", onde="--termo", recebido=termo) from None


def _filtrar_termo(texto: str, padrao: re.Pattern[str], *, linha_inicial: int = 1) -> str:
    saida: list[str] = []
    for idx, ln in enumerate(texto.splitlines(keepends=True), start=linha_inicial):
        if padrao.search(ln):
            sufixo = "" if ln.endswith("\n") else "\n"
            saida.append(f"{idx}: {ln}{sufixo}")
    return "".join(saida)


def _procurar(texto: str, termo: str, *, literal: bool, linha_inicial: int) -> tuple[str, list[str]]:
    """As linhas que casam com o termo e, quando nenhuma casa mas o texto exato existe, o aviso que diz isso."""
    achadas = _filtrar_termo(texto, _padrao_do_termo(termo, literal=literal), linha_inicial=linha_inicial)
    if achadas or literal or not _filtrar_termo(texto, _padrao_do_termo(termo, literal=True)):
        return achadas, []
    return "", ["o padrão não casou linha nenhuma, mas o texto exato aparece no log; repita com --literal"]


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


def _parse_args(argv: list[str]) -> dict[str, Any]:
    chave = ""
    opcoes: dict[str, Any] = {
        "linhas": None,
        "offset": 0,
        "max_bytes": None,
        "termo": None,
        "literal": False,
        "json": False,
    }
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok in _FLAGS_SEM_VALOR:
            opcoes[tok[2:].replace("-", "_")] = True
            i += 1
        elif tok in _FLAGS_COM_VALOR:
            if i + 1 >= len(argv):
                raise Recusa(
                    2,
                    "argumento-ausente",
                    onde=tok,
                    recebido=tok,
                    fatos={"argumento": f"valor de {tok}"},
                )
            chave_opt = tok[2:].replace("-", "_")
            opcoes[chave_opt] = argv[i + 1]
            i += 2
        elif tok.startswith("--") and "=" in tok:
            flag, val = tok.split("=", 1)
            if flag not in _FLAGS_COM_VALOR:
                raise _flag_desconhecida(flag, tok)
            opcoes[flag[2:].replace("-", "_")] = val
            i += 1
        elif tok.startswith("-"):
            raise _flag_desconhecida(tok, tok)
        elif not chave:
            chave = tok.strip()
            i += 1
        else:
            raise Recusa(
                2,
                "argumento-excedente",
                onde=_ONDE,
                recebido=tok,
                fatos={"excedente": tok, "aceitos": "uma chave de log"},
            )

    if not chave:
        raise Recusa(
            2,
            "argumento-ausente",
            onde=_ONDE,
            fatos={"argumento": "<chave>", "formato": _FORMATO_CHAVE},
        )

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
        raise Recusa(
            2,
            "forma-invalida",
            onde="--offset/--max-bytes",
            recebido=f"offset={opcoes['offset']} max_bytes={opcoes['max_bytes']}",
        ) from None

    opcoes["chave"] = chave
    return opcoes


_RE_CHAVE_LOG_COM_SEG = re.compile(
    r"^log:(porta|teste|release-gate|release-promover|seg)/([A-Za-z0-9][A-Za-z0-9._@-]*)$"
)


def _abrir_log(
    chave: str,
    *,
    instancia_raiz: Path | None,
    resultado_dir: Path | None,
    permitir_seg: bool = False,
    onde: str = _ONDE,
) -> tuple[str, str]:
    """Valida a chave, confina o arquivo à pasta do escopo e devolve o escopo e o texto cru.

    Levanta `Recusa` para chave fora do formato, link que sai da pasta, log inexistente ou ilegível.
    """
    if not permitir_seg and (chave == "log:seg" or chave.startswith("log:seg/")):
        arquivo_seg = chave.removeprefix("log:seg/").strip() if chave.startswith("log:seg/") else ""
        chamada = f"seg ler trilha {arquivo_seg}".strip() if arquivo_seg else "seg ler trilha"
        fatos: dict[str, Any] = {"caminho": chave, "chamada": chamada, "morada": "trilha"}
        if arquivo_seg:
            fatos["alvo"] = arquivo_seg
        raise Recusa(
            4,
            "leitura-reservada-ao-seg",
            onde=onde,
            recebido=chave,
            regra="politica:0007",
            cura=f"A leitura de {chave} é reservada ao verbo de segurança; use `{chamada}`."
            ,
            proximo=chamada,
            fatos=fatos,
        )
    padrao = _RE_CHAVE_LOG_COM_SEG if permitir_seg else _RE_CHAVE_LOG
    m = padrao.fullmatch(chave)
    if not m or (m.group(1) == "porta" and not m.group(2).endswith(".json")):
        raise Recusa(2, "chave-mal-formada", onde=onde, recebido=chave)
    escopo, arquivo = m.group(1), m.group(2)
    base = resolver_diretorio_log(
        escopo, instancia_raiz=instancia_raiz, resultado_dir=resultado_dir
    )
    arq = base / arquivo
    if arq.exists() or arq.is_symlink():
        try:
            Path(os.path.realpath(arq)).relative_to(base.resolve())
        except ValueError:
            sys.stderr.write(f"{_AVISO_DEPRECIACAO_ESCAPE}\n")
            raise Recusa(
                2,
                "caminho-fora-da-raiz",
                onde=onde,
                recebido=chave,
                fatos={"caminho": chave},
            ) from None
    if not arq.is_file():
        raise Recusa(1, "log-inexistente", onde=onde, recebido=chave)
    try:
        return escopo, arq.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise Recusa(
            3, "morada-sem-resposta", onde=onde, recebido=chave, fatos={"morada": chave}
        ) from exc


def ler_log_publicado(
    chave: str,
    *,
    linhas: str | None = None,
    termo: str | None = None,
    literal: bool = False,
    offset: int = 0,
    max_bytes: int | None = None,
    instancia_raiz: Path | None = None,
    resultado_dir: Path | None = None,
    permitir_seg: bool = False,
    via: str = _ONDE,
    alvo_proximo: str | None = None,
) -> dict[str, Any]:
    """Valida, confina e lê um log publicado; levanta `Recusa` quando não pode servir."""
    escopo, corpo = _abrir_log(
        chave,
        instancia_raiz=instancia_raiz,
        resultado_dir=resultado_dir,
        permitir_seg=permitir_seg,
        onde=via,
    )
    em_claro: list[int] = []
    avisos: list[str] = []
    if escopo == "seg":
        # Antes da fatia e do termo: a procura no texto cru confirmaria a senha a quem a adivinhasse.
        corpo, em_claro = _ocultar_na_trilha(corpo)
    if em_claro:
        avisos.append(
            "o arquivo guarda em claro o que esta leitura ocultou, nas linhas "
            f"{', '.join(map(str, em_claro))}"
        )
    linha_ini = 1
    if linhas:
        try:
            corpo, linha_ini = _aplicar_linhas(corpo, str(linhas))
        except ValueError:
            raise Recusa(
                2, "forma-invalida", onde="--linhas", recebido=str(linhas)
            ) from None
    if termo is not None and str(termo) != "":
        corpo, avisos_da_procura = _procurar(corpo, str(termo), literal=literal, linha_inicial=linha_ini)
        avisos += avisos_da_procura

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
        "via": via,
        "conteudo": conteudo,
        "offset": offset,
        "bytes_servidos": len(fatia_b),
        "bytes_total": len(bruto),
        "parcial": parcial,
    }
    if avisos:
        payload["aviso"] = "; ".join(avisos)
    if termo is not None and str(termo) != "":
        payload["termo"] = str(termo)
    if parcial:
        destino = alvo_proximo if alvo_proximo is not None else chave
        payload["proximo"] = f"{via} {destino} --offset {offset + len(fatia_b)}"
    return payload


def main(argv: list[str] | None = None) -> int:
    """Lê o log pedido na linha de comando e devolve a saída do ato."""
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        opcoes = _parse_args(args)
        res = ler_log_publicado(
            opcoes["chave"],
            linhas=opcoes["linhas"],
            termo=opcoes["termo"],
            literal=opcoes["literal"],
            offset=opcoes["offset"],
            max_bytes=opcoes["max_bytes"],
        )
    except Recusa as recusa:
        return escrever(recusa, verbo="ops", ato="ler")
    if "aviso" in res:
        sys.stderr.write(f"{_ONDE}: aviso — {res['aviso']}\n")
    if opcoes["json"]:
        sys.stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(res["conteudo"])
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
