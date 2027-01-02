# componente: componente:ocultacao-de-segredo
"""Leitura reservada ao verbo `seg` para armário de chaves, arquivos de acesso e trilha.

Serve o conteúdo de `deploy/armario-de-chaves.yaml`, da pasta `acesso/` de `platafirma-core`
(na release servida ou na bancada de um card) e da trilha de `var/log/seg` (com ocultação de
segredos via `ler_log_publicado`). Nunca lê valores do cofre de segredos.
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

from cliente_io.recusa import Recusa, escrever
from raizes import BancadaNaoDeclarada, BancadaProibida, bancada, release

MORADAS: tuple[str, ...] = ("armario", "acesso", "trilha")
_TETO_PADRAO = 50_000
_CONTINUACAO_UTF8 = range(0x80, 0xC0)
_PREFIXO_CARD = "card:"
_FORA_DO_NOME_DE_RAMO = re.compile(r"[^A-Za-z0-9._-]+")
_RE_CARD_ANO_4 = re.compile(r"^(\d{4})\.(\d+)$")
_FLAGS_COM_VALOR = ("--bancada", "--linhas", "--termo", "--offset", "--max-bytes")
_FLAGS_SEM_VALOR = ("--literal", "--ignore-case", "--numerar", "--inteiro", "--json")
_IGNORAR_ACESSO = frozenset({"__pycache__", ".DS_Store"})


def _limpar_card(card: str) -> str:
    chave = card.strip().lstrip("#")
    if chave.startswith(_PREFIXO_CARD):
        chave = chave[len(_PREFIXO_CARD) :].lstrip("#")
    chave = _FORA_DO_NOME_DE_RAMO.sub("-", chave)
    chave = re.sub(r"\.{2,}", ".", chave).strip("-.")
    if chave.endswith(".lock"):
        chave = chave[: -len(".lock")] + "-lock"
    return chave


def _candidatos_card(card: str) -> list[str]:
    limpo = _limpar_card(card)
    nomes: list[str] = []
    for cand in (card.strip(), limpo):
        if cand and cand not in nomes:
            nomes.append(cand)
    casou = _RE_CARD_ANO_4.fullmatch(limpo)
    if casou:
        curto = f"{casou.group(1)[2:]}.{casou.group(2)}"
        if curto not in nomes:
            nomes.append(curto)
    return nomes


def _resolver_core_raiz(bancada_card: str | None) -> tuple[Path, str]:
    if not bancada_card:
        env_core = (os.environ.get("PF_CORE_DIR") or "").strip()
        base = Path(env_core) if env_core else (release() / "core")
        return base.resolve(), "release"

    try:
        raiz_bancadas = bancada()
    except (BancadaNaoDeclarada, BancadaProibida) as exc:
        raise Recusa(
            3,
            "dependencia-indisponivel",
            onde="seg ler",
            recebido=bancada_card,
            fatos={"dependencia": str(exc), "ato": "ler"},
        ) from exc

    raiz_repo = raiz_bancadas / "wt" / "platafirma-core"
    candidatos = _candidatos_card(bancada_card)
    for nome in candidatos:
        exata = raiz_repo / nome
        if exata.is_dir() and (exata / ".git").exists():
            return exata.resolve(), f"bancada:{exata.name}"

    if raiz_repo.is_dir():
        achadas: list[Path] = []
        vistas: set[Path] = set()
        for pref in candidatos:
            for pasta in sorted(raiz_repo.glob(f"{pref}-*")):
                if pasta.is_dir() and (pasta / ".git").exists() and pasta not in vistas:
                    vistas.add(pasta)
                    achadas.append(pasta)
        if len(achadas) == 1:
            return achadas[0].resolve(), f"bancada:{achadas[0].name}"

    raise Recusa(
        1,
        "bancada-inexistente",
        onde="seg ler",
        recebido=f"platafirma-core {bancada_card}",
        fatos={"repositorio": "platafirma-core", "card": bancada_card},
    )


def _confinar(raiz: Path, relativo: str, *, onde: str, recebido: str) -> Path:
    limpo = relativo.strip().lstrip("/")
    if not limpo or relativo.startswith(("/", "~")) or ".." in Path(limpo).parts:
        raise Recusa(
            2,
            "caminho-fora-da-raiz",
            onde=onde,
            recebido=recebido,
            fatos={"caminho": recebido},
        )
    raiz_real = raiz.resolve()
    alvo = raiz_real / limpo
    if alvo.exists() or alvo.is_symlink():
        try:
            Path(os.path.realpath(alvo)).relative_to(raiz_real)
        except ValueError:
            raise Recusa(
                2,
                "caminho-fora-da-raiz",
                onde=onde,
                recebido=recebido,
                fatos={"caminho": recebido},
            ) from None
    return alvo


def _recuar_fronteira_utf8(dados: bytes) -> bytes:
    fim = len(dados)
    while fim > 0 and dados[fim - 1] in _CONTINUACAO_UTF8:
        fim -= 1
    if fim < len(dados):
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


def _aplicar_linhas(texto: str, spec: str) -> tuple[str, int]:
    s = spec.strip()
    todas = texto.splitlines(keepends=True)
    total = len(todas)
    if s.startswith("-") and s[1:].isdigit():
        n = int(s[1:])
        if n <= 0:
            raise ValueError("faixa inválida")
        ini = max(1, total - n + 1)
        return "".join(todas[ini - 1 :]), ini
    if "-" in s:
        p_ini, p_fim = s.split("-", 1)
        if not p_ini.isdigit() or (p_fim and not p_fim.isdigit()):
            raise ValueError("faixa inválida")
        ini = int(p_ini)
        fim = int(p_fim) if p_fim else None
        if ini < 1 or (fim is not None and fim < ini):
            raise ValueError("faixa inválida")
        fatia = todas[ini - 1 : fim] if fim is not None else todas[ini - 1 :]
        return "".join(fatia), ini
    if s.isdigit():
        ini = int(s)
        if ini < 1:
            raise ValueError("faixa inválida")
        return "".join(todas[ini - 1 : ini]), ini
    raise ValueError("faixa inválida")


def _compilar_termo(termo: str, *, literal: bool) -> re.Pattern[str]:
    try:
        return re.compile(re.escape(termo) if literal else termo, re.IGNORECASE)
    except re.error:
        raise Recusa(2, "forma-invalida", onde="--termo", recebido=termo) from None


def _fatiar_texto(
    corpo: str,
    *,
    linhas: str | None = None,
    termo: str | None = None,
    literal: bool = False,
    offset: int = 0,
    max_bytes: int | None = None,
    numerar: bool = False,
) -> tuple[str, int, int, bool]:
    linha_ini = 1
    if linhas:
        try:
            corpo, linha_ini = _aplicar_linhas(corpo, str(linhas))
        except ValueError:
            raise Recusa(2, "forma-invalida", onde="--linhas", recebido=str(linhas)) from None

    if termo is not None and str(termo) != "":
        padrao = _compilar_termo(str(termo), literal=literal)
        achadas: list[str] = []
        for idx, ln in enumerate(corpo.splitlines(keepends=True), start=linha_ini):
            if padrao.search(ln):
                sufixo = "" if ln.endswith("\n") else "\n"
                achadas.append(f"{idx}: {ln}{sufixo}")
        corpo = "".join(achadas)
    elif numerar:
        numeradas: list[str] = []
        for idx, ln in enumerate(corpo.splitlines(keepends=True), start=linha_ini):
            sufixo = "" if ln.endswith("\n") else "\n"
            numeradas.append(f"{idx}: {ln}{sufixo}")
        corpo = "".join(numeradas)

    bruto = corpo.encode("utf-8", errors="replace")
    limite = int(max_bytes) if (max_bytes is not None and int(max_bytes) > 0) else _TETO_PADRAO
    fatia = bruto[offset : offset + limite]
    parcial = (offset + len(fatia)) < len(bruto)
    if parcial:
        fatia = _recuar_fronteira_utf8(fatia)
    return fatia.decode("utf-8", errors="replace"), len(fatia), len(bruto), parcial


def _listar_arquivos_acesso(raiz_acesso: Path, base_listagem: Path) -> list[str]:
    raiz_real = raiz_acesso.resolve()
    arqs: list[str] = []
    for atual, dirs, files in os.walk(base_listagem):
        dirs[:] = sorted(d for d in dirs if d not in _IGNORAR_ACESSO)
        for nome in sorted(files):
            if nome in _IGNORAR_ACESSO or nome.endswith(".pyc"):
                continue
            cand = Path(atual) / nome
            try:
                real = Path(os.path.realpath(cand))
                rel = real.relative_to(raiz_real)
            except ValueError:
                continue
            if real.is_file():
                arqs.append(rel.as_posix())
    return sorted(arqs)


def ler_armario(
    *,
    bancada_card: str | None = None,
    linhas: str | None = None,
    termo: str | None = None,
    literal: bool = False,
    offset: int = 0,
    max_bytes: int | None = None,
    numerar: bool = False,
) -> dict[str, Any]:
    """Lê `deploy/armario-de-chaves.yaml` da release de `platafirma-core` ou da bancada do card."""
    raiz_core, origem = _resolver_core_raiz(bancada_card)
    arq = _confinar(
        raiz_core,
        "deploy/armario-de-chaves.yaml",
        onde="seg ler armario",
        recebido="deploy/armario-de-chaves.yaml",
    )
    if not arq.is_file():
        raise Recusa(
            1,
            "arquivo-inexistente",
            onde="seg ler armario",
            recebido="deploy/armario-de-chaves.yaml",
            fatos={"caminho": "deploy/armario-de-chaves.yaml"},
        )
    try:
        bruto = arq.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise Recusa(
            3,
            "dependencia-indisponivel",
            onde="seg ler armario",
            recebido=str(arq),
            fatos={"dependencia": f"leitura de {arq}: {exc}", "ato": "ler"},
        ) from exc

    conteudo, servidos, total, parcial = _fatiar_texto(
        bruto,
        linhas=linhas,
        termo=termo,
        literal=literal,
        offset=offset,
        max_bytes=max_bytes,
        numerar=numerar,
    )
    payload: dict[str, Any] = {
        "exit_code": 0,
        "morada": "armario",
        "origem": origem,
        "caminho": "deploy/armario-de-chaves.yaml",
        "conteudo": conteudo,
        "offset": offset,
        "bytes_servidos": servidos,
        "bytes_total": total,
        "parcial": parcial,
    }
    if parcial:
        flag_b = f" --bancada {bancada_card}" if bancada_card else ""
        payload["proximo"] = f"seg ler armario{flag_b} --offset {offset + servidos}"
    return payload


def ler_acesso(
    arquivo: str | None = None,
    *,
    bancada_card: str | None = None,
    linhas: str | None = None,
    termo: str | None = None,
    literal: bool = False,
    offset: int = 0,
    max_bytes: int | None = None,
    numerar: bool = False,
) -> dict[str, Any]:
    """Lista ou lê arquivos sob `acesso/` em `platafirma-core` (release ou bancada do card)."""
    raiz_core, origem = _resolver_core_raiz(bancada_card)
    raiz_acesso = _confinar(raiz_core, "acesso", onde="seg ler acesso", recebido="acesso")
    if not raiz_acesso.is_dir():
        raise Recusa(
            1,
            "arquivo-inexistente",
            onde="seg ler acesso",
            recebido="acesso",
            fatos={"caminho": "acesso"},
        )

    rel_norm = (arquivo or "").strip()
    if rel_norm.startswith("acesso/"):
        rel_norm = rel_norm[len("acesso/") :]
    elif rel_norm == "acesso":
        rel_norm = ""

    alvo = raiz_acesso if not rel_norm else _confinar(
        raiz_acesso, rel_norm, onde="seg ler acesso", recebido=arquivo or ""
    )

    if alvo.is_dir():
        arqs = _listar_arquivos_acesso(raiz_acesso, alvo)
        if termo is not None and str(termo) != "":
            padrao = _compilar_termo(str(termo), literal=literal)
            achadas: list[str] = []
            for rel in arqs:
                texto = (raiz_acesso / rel).read_text(encoding="utf-8", errors="replace")
                for idx, ln in enumerate(texto.splitlines(), start=1):
                    if padrao.search(ln):
                        achadas.append(f"{rel}:{idx}: {ln}")
            corpo = ("\n".join(achadas) + "\n") if achadas else ""
            conteudo, servidos, total, parcial = _fatiar_texto(
                corpo, offset=offset, max_bytes=max_bytes
            )
            return {
                "exit_code": 0,
                "morada": "acesso",
                "origem": origem,
                "caminho": f"acesso/{rel_norm}" if rel_norm else "acesso/",
                "termo": str(termo),
                "conteudo": conteudo,
                "offset": offset,
                "bytes_servidos": servidos,
                "bytes_total": total,
                "parcial": parcial,
            }
        corpo = ("\n".join(arqs) + "\n") if arqs else ""
        return {
            "exit_code": 0,
            "morada": "acesso",
            "origem": origem,
            "caminho": f"acesso/{rel_norm}" if rel_norm else "acesso/",
            "arquivos": arqs,
            "conteudo": corpo,
            "offset": 0,
            "bytes_servidos": len(corpo.encode("utf-8")),
            "bytes_total": len(corpo.encode("utf-8")),
            "parcial": False,
        }

    if not alvo.is_file():
        raise Recusa(
            1,
            "arquivo-inexistente",
            onde="seg ler acesso",
            recebido=arquivo or "",
            fatos={"caminho": arquivo or ""},
        )
    try:
        bruto = alvo.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise Recusa(
            3,
            "dependencia-indisponivel",
            onde="seg ler acesso",
            recebido=arquivo or "",
            fatos={"dependencia": f"leitura de {alvo}: {exc}", "ato": "ler"},
        ) from exc

    conteudo, servidos, total, parcial = _fatiar_texto(
        bruto,
        linhas=linhas,
        termo=termo,
        literal=literal,
        offset=offset,
        max_bytes=max_bytes,
        numerar=numerar,
    )
    payload: dict[str, Any] = {
        "exit_code": 0,
        "morada": "acesso",
        "origem": origem,
        "caminho": f"acesso/{rel_norm}",
        "conteudo": conteudo,
        "offset": offset,
        "bytes_servidos": servidos,
        "bytes_total": total,
        "parcial": parcial,
    }
    if parcial:
        flag_b = f" --bancada {bancada_card}" if bancada_card else ""
        payload["proximo"] = f"seg ler acesso {rel_norm}{flag_b} --offset {offset + servidos}"
    return payload


def ler_trilha(
    arquivo: str | None = None,
    *,
    bancada_card: str | None = None,
    linhas: str | None = None,
    termo: str | None = None,
    literal: bool = False,
    offset: int = 0,
    max_bytes: int | None = None,
) -> dict[str, Any]:
    """Lê um arquivo da trilha de `var/log/seg` (padrão: arquivo do dia) ocultando senhas."""
    if bancada_card:
        raise Recusa(
            2,
            "combinacao-invalida",
            onde="seg ler trilha",
            recebido="--bancada",
            fatos={
                "opcoes": ["trilha", "--bancada"],
                "motivo_conflito": "a trilha mora na instância e não em bancada de código",
            },
        )

    ops_dir = Path(__file__).resolve().parents[2] / "bin" / "_ops"
    if str(ops_dir) not in sys.path:
        sys.path.insert(0, str(ops_dir))
    from ler_log_publicado import ler_log_publicado

    nome = (arquivo or "").strip()
    if not nome:
        nome = f"seg-{date.today().isoformat()}.jsonl"
    elif nome.startswith("log:seg/"):
        nome = nome[len("log:seg/") :]

    chave = f"log:seg/{nome}"
    try:
        res = ler_log_publicado(
            chave,
            linhas=linhas,
            termo=termo,
            literal=literal,
            offset=offset,
            max_bytes=max_bytes,
            permitir_seg=True,
            via="seg ler trilha",
            alvo_proximo=nome,
        )
    except Recusa as exc:
        if exc.codigo == "log-inexistente":
            raise Recusa(
                1,
                "arquivo-inexistente",
                onde="seg ler trilha",
                recebido=nome,
                fatos={"caminho": nome},
            ) from None
        raise
    res["morada"] = "trilha"
    return res


def _parse_args(argv: list[str]) -> dict[str, Any]:
    posicionais: list[str] = []
    opcoes: dict[str, Any] = {
        "bancada": None,
        "linhas": None,
        "termo": None,
        "literal": False,
        "ignore_case": False,
        "offset": 0,
        "max_bytes": None,
        "numerar": False,
        "inteiro": False,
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
            opcoes[tok[2:].replace("-", "_")] = argv[i + 1]
            i += 2
        elif tok.startswith("--") and "=" in tok:
            flag, val = tok.split("=", 1)
            if flag not in _FLAGS_COM_VALOR:
                raise Recusa(
                    2,
                    "flag-desconhecida",
                    onde=flag,
                    recebido=tok,
                    fatos={"flag": flag, "aceitas": [*_FLAGS_COM_VALOR, *_FLAGS_SEM_VALOR]},
                )
            opcoes[flag[2:].replace("-", "_")] = val
            i += 1
        elif tok.startswith("-"):
            raise Recusa(
                2,
                "flag-desconhecida",
                onde=tok,
                recebido=tok,
                fatos={"flag": tok, "aceitas": [*_FLAGS_COM_VALOR, *_FLAGS_SEM_VALOR]},
            )
        else:
            posicionais.append(tok)
            i += 1

    if not posicionais:
        raise Recusa(
            2,
            "argumento-ausente",
            onde="seg ler",
            fatos={"argumento": "<armario|acesso|trilha>", "validos": list(MORADAS)},
        )
    if len(posicionais) > 2:
        raise Recusa(
            2,
            "argumento-excedente",
            onde="seg ler",
            recebido=posicionais[2],
            fatos={"excedente": posicionais[2], "aceitos": "<morada> [<arquivo>]"},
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

    opcoes["morada"] = posicionais[0]
    opcoes["arquivo"] = posicionais[1] if len(posicionais) > 1 else None
    return opcoes


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada CLI de `seg ler`."""
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        op = _parse_args(args)
        morada = op["morada"]
        arquivo = op["arquivo"]
        if morada == "armario":
            if arquivo is not None:
                raise Recusa(
                    2,
                    "argumento-excedente",
                    onde="seg ler armario",
                    recebido=arquivo,
                    fatos={"excedente": arquivo, "aceitos": "seg ler armario sem arquivo posicional"},
                )
            res = ler_armario(
                bancada_card=op["bancada"],
                linhas=op["linhas"],
                termo=op["termo"],
                literal=op["literal"],
                offset=op["offset"],
                max_bytes=op["max_bytes"],
                numerar=op["numerar"],
            )
        elif morada == "acesso":
            res = ler_acesso(
                arquivo,
                bancada_card=op["bancada"],
                linhas=op["linhas"],
                termo=op["termo"],
                literal=op["literal"],
                offset=op["offset"],
                max_bytes=op["max_bytes"],
                numerar=op["numerar"],
            )
        elif morada == "trilha":
            res = ler_trilha(
                arquivo,
                bancada_card=op["bancada"],
                linhas=op["linhas"],
                termo=op["termo"],
                literal=op["literal"],
                offset=op["offset"],
                max_bytes=op["max_bytes"],
            )
        else:
            raise Recusa(
                1,
                "arquivo-inexistente",
                onde="seg ler",
                recebido=morada,
                fatos={"caminho": morada, "validos": list(MORADAS)},
            )
    except Recusa as recusa:
        return escrever(recusa, verbo="seg", ato="ler")

    if "aviso" in res:
        sys.stderr.write(f"seg ler: aviso — {res['aviso']}\n")
    if op["json"]:
        sys.stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(res["conteudo"])
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
