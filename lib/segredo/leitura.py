# componente: componente:ocultacao-de-segredo
"""Leitura reservada ao verbo `seg` para armário de chaves, arquivos de acesso e trilha.

Serve `deploy/armario-de-chaves.yaml`, a pasta `acesso/` de `platafirma-core` (da release
servida ou da bancada de um card) e a trilha de `var/log/seg` (com ocultação de segredos via
`ler_log_publicado`). Nunca lê valores do cofre de segredos.
"""
from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from cliente_io.recusa import Recusa, escrever
from raizes import BancadaNaoDeclarada, BancadaProibida, bancada, release

_OPS_DIR = Path(__file__).resolve().parents[2] / "bin" / "_ops"
if str(_OPS_DIR) not in sys.path:
    sys.path.insert(0, str(_OPS_DIR))

from ler_log_publicado import (
    FLAGS_COM_VALOR_LEITURA,
    _aplicar_linhas,
    _padrao_do_termo,
    _recuar_fronteira_utf8,
    ler_log_publicado,
)

MORADAS: tuple[str, ...] = ("armario", "custodia", "acesso", "trilha")
_TETO_PADRAO = 50_000
_MAX_POSICIONAIS = 2
_PREFIXO_CARD = "card:"
_FORA_DO_NOME_DE_RAMO = re.compile(r"[^A-Za-z0-9._-]+")
_RE_CARD_ANO_4 = re.compile(r"^(\d{4})\.(\d+)$")
_FLAGS_COM_VALOR = (*FLAGS_COM_VALOR_LEITURA, "--bancada")
_FLAGS_SEM_VALOR = ("--literal", "--numerar", "--json")
_IGNORAR_ACESSO = frozenset({"__pycache__", ".DS_Store"})


@dataclass(frozen=True, slots=True)
class OpcoesLeitura:
    """Opções de recorte, filtro e origem compartilhadas pelas moradas de `seg ler`."""

    bancada_card: str | None = None
    linhas: str | None = None
    termo: str | None = None
    literal: bool = False
    offset: int = 0
    max_bytes: int | None = None
    numerar: bool = False
    como_json: bool = False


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


def _fatiar_texto(corpo: str, op: OpcoesLeitura) -> tuple[str, int, int, bool]:
    linha_ini = 1
    if op.linhas:
        try:
            corpo, linha_ini = _aplicar_linhas(corpo, str(op.linhas))
        except ValueError:
            raise Recusa(2, "forma-invalida", onde="--linhas", recebido=str(op.linhas)) from None

    if op.termo is not None and str(op.termo) != "":
        padrao = _padrao_do_termo(str(op.termo), literal=op.literal)
        achadas = [
            f"{idx}: {ln}" + ("" if ln.endswith("\n") else "\n")
            for idx, ln in enumerate(corpo.splitlines(keepends=True), start=linha_ini)
            if padrao.search(ln)
        ]
        corpo = "".join(achadas)
    elif op.numerar:
        corpo = "".join(
            f"{idx}: {ln}" + ("" if ln.endswith("\n") else "\n")
            for idx, ln in enumerate(corpo.splitlines(keepends=True), start=linha_ini)
        )

    bruto = corpo.encode("utf-8", errors="replace")
    limite = int(op.max_bytes) if (op.max_bytes is not None and int(op.max_bytes) > 0) else _TETO_PADRAO
    fatia = bruto[op.offset : op.offset + limite]
    parcial = (op.offset + len(fatia)) < len(bruto)
    if parcial:
        fatia = _recuar_fronteira_utf8(fatia)
    return fatia.decode("utf-8", errors="replace"), len(fatia), len(bruto), parcial


def _ler_arquivo_fatiado(
    arq: Path,
    *,
    morada: str,
    origem: str,
    caminho_logico: str,
    op: OpcoesLeitura,
) -> dict[str, Any]:
    onde = f"seg ler {morada}"
    if not arq.is_file():
        raise Recusa(1, "arquivo-inexistente", onde=onde, recebido=caminho_logico, fatos={"caminho": caminho_logico})
    try:
        bruto = arq.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise Recusa(
            3,
            "dependencia-indisponivel",
            onde=onde,
            recebido=caminho_logico,
            fatos={"dependencia": f"leitura de {caminho_logico}: {exc}", "ato": "ler"},
        ) from exc

    conteudo, servidos, total, parcial = _fatiar_texto(bruto, op)
    payload: dict[str, Any] = {
        "exit_code": 0,
        "morada": morada,
        "origem": origem,
        "caminho": caminho_logico,
        "conteudo": conteudo,
        "offset": op.offset,
        "bytes_servidos": servidos,
        "bytes_total": total,
        "parcial": parcial,
    }
    if parcial:
        alvo_prox = f" {caminho_logico.removeprefix('acesso/')}" if morada == "acesso" else ""
        flag_b = f" --bancada {op.bancada_card}" if op.bancada_card else ""
        payload["proximo"] = f"{onde}{alvo_prox}{flag_b} --offset {op.offset + servidos}"
    return payload


def _listar_arquivos_acesso(raiz_acesso: Path, base_listagem: Path) -> list[str]:
    raiz_real = raiz_acesso.resolve()
    arqs: list[str] = []
    for atual, dirs, files in os.walk(base_listagem):
        dirs[:] = sorted(d for d in dirs if d not in _IGNORAR_ACESSO)
        for nome in sorted(files):
            if nome in _IGNORAR_ACESSO or nome.endswith(".pyc"):
                continue
            real = Path(os.path.realpath(Path(atual) / nome))
            if real.is_file() and real.is_relative_to(raiz_real):
                arqs.append(real.relative_to(raiz_real).as_posix())
    return sorted(arqs)


def _listar_ou_buscar_acesso(
    raiz_acesso: Path,
    alvo: Path,
    *,
    origem: str,
    rel_norm: str,
    op: OpcoesLeitura,
) -> dict[str, Any]:
    arqs = _listar_arquivos_acesso(raiz_acesso, alvo)
    caminho_dir = f"acesso/{rel_norm}" if rel_norm else "acesso/"
    if op.termo is not None and str(op.termo) != "":
        padrao = _padrao_do_termo(str(op.termo), literal=op.literal)
        achadas = [
            f"{rel}:{idx}: {ln}"
            for rel in arqs
            for idx, ln in enumerate((raiz_acesso / rel).read_text(encoding="utf-8", errors="replace").splitlines(), 1)
            if padrao.search(ln)
        ]
        corpo = ("\n".join(achadas) + "\n") if achadas else ""
        conteudo, servidos, total, parcial = _fatiar_texto(
            corpo,
            OpcoesLeitura(offset=op.offset, max_bytes=op.max_bytes),
        )
        return {
            "exit_code": 0,
            "morada": "acesso",
            "origem": origem,
            "caminho": caminho_dir,
            "termo": str(op.termo),
            "conteudo": conteudo,
            "offset": op.offset,
            "bytes_servidos": servidos,
            "bytes_total": total,
            "parcial": parcial,
        }
    corpo = ("\n".join(arqs) + "\n") if arqs else ""
    total_b = len(corpo.encode("utf-8"))
    return {
        "exit_code": 0,
        "morada": "acesso",
        "origem": origem,
        "caminho": caminho_dir,
        "arquivos": arqs,
        "conteudo": corpo,
        "offset": 0,
        "bytes_servidos": total_b,
        "bytes_total": total_b,
        "parcial": False,
    }


def ler_armario(opcoes: OpcoesLeitura | None = None) -> dict[str, Any]:
    """Lê `deploy/armario-de-chaves.yaml` da release de `platafirma-core` ou da bancada do card."""
    op = opcoes or OpcoesLeitura()
    raiz_core, origem = _resolver_core_raiz(op.bancada_card)
    arq = _confinar(
        raiz_core,
        "deploy/armario-de-chaves.yaml",
        onde="seg ler armario",
        recebido="deploy/armario-de-chaves.yaml",
    )
    return _ler_arquivo_fatiado(
        arq,
        morada="armario",
        origem=origem,
        caminho_logico="deploy/armario-de-chaves.yaml",
        op=op,
    )


def _carregar_prescricoes(arq: Path) -> list[dict[str, Any]]:
    if not arq.is_file():
        raise Recusa(
            1,
            "arquivo-inexistente",
            onde="seg ler custodia",
            recebido="deploy/custodia-de-segredos.yaml",
            fatos={"caminho": "deploy/custodia-de-segredos.yaml"},
        )
    try:
        bruto = yaml.safe_load(arq.read_text(encoding="utf-8", errors="replace"))
    except (OSError, yaml.YAMLError) as exc:
        raise Recusa(
            3,
            "dependencia-indisponivel",
            onde="seg ler custodia",
            recebido="deploy/custodia-de-segredos.yaml",
            fatos={"dependencia": f"leitura das prescrições de custódia: {exc}", "ato": "ler"},
        ) from exc
    itens = bruto.get("prescricoes") if isinstance(bruto, dict) else None
    if not isinstance(itens, list):
        raise Recusa(
            3,
            "dependencia-indisponivel",
            onde="seg ler custodia",
            recebido="deploy/custodia-de-segredos.yaml",
            fatos={"dependencia": "formato inválido em deploy/custodia-de-segredos.yaml", "ato": "ler"},
        )
    return [item for item in itens if isinstance(item, dict) and item.get("slug")]


def ler_custodia(slug: str | None = None, opcoes: OpcoesLeitura | None = None) -> dict[str, Any]:
    """Lista as prescrições de custódia ou devolve uma prescrição completa sem resumo."""
    op = opcoes or OpcoesLeitura()
    raiz_core, origem = _resolver_core_raiz(op.bancada_card)
    arq = _confinar(
        raiz_core,
        "deploy/custodia-de-segredos.yaml",
        onde="seg ler custodia",
        recebido="deploy/custodia-de-segredos.yaml",
    )
    prescricoes = _carregar_prescricoes(arq)
    alvo_slug = (slug or "").strip().removeprefix("custodia-de-segredo:")

    if not alvo_slug:
        if op.linhas or (op.termo is not None and str(op.termo) != "") or op.numerar:
            return _ler_arquivo_fatiado(
                arq,
                morada="custodia",
                origem=origem,
                caminho_logico="deploy/custodia-de-segredos.yaml",
                op=op,
            )
        linhas_lista = [f"{item['slug']} · {item.get('rotulo', '')}".rstrip(" ·") for item in prescricoes]
        corpo = ("\n".join(linhas_lista) + "\n") if linhas_lista else ""
        total_b = len(corpo.encode("utf-8"))
        return {
            "exit_code": 0,
            "morada": "custodia",
            "origem": origem,
            "caminho": "deploy/custodia-de-segredos.yaml",
            "prescricoes": prescricoes,
            "conteudo": corpo,
            "offset": 0,
            "bytes_servidos": total_b,
            "bytes_total": total_b,
            "parcial": False,
        }

    escolhida = next((item for item in prescricoes if str(item.get("slug")) == alvo_slug), None)
    if escolhida is None:
        validos = [str(item["slug"]) for item in prescricoes]
        raise Recusa(
            1,
            "arquivo-inexistente",
            onde="seg ler custodia",
            recebido=alvo_slug,
            fatos={"caminho": alvo_slug, "validos": validos},
        )
    texto_yaml = yaml.safe_dump(escolhida, sort_keys=False, allow_unicode=True, width=100)
    conteudo, servidos, total, parcial = _fatiar_texto(texto_yaml, op)
    return {
        "exit_code": 0,
        "morada": "custodia",
        "origem": origem,
        "caminho": "deploy/custodia-de-segredos.yaml",
        "slug": alvo_slug,
        "prescricao": escolhida,
        "conteudo": conteudo,
        "offset": op.offset,
        "bytes_servidos": servidos,
        "bytes_total": total,
        "parcial": parcial,
    }


def ler_acesso(arquivo: str | None = None, opcoes: OpcoesLeitura | None = None) -> dict[str, Any]:
    """Lista ou lê arquivos sob `acesso/` em `platafirma-core` (release ou bancada do card)."""
    op = opcoes or OpcoesLeitura()
    raiz_core, origem = _resolver_core_raiz(op.bancada_card)
    raiz_acesso = _confinar(raiz_core, "acesso", onde="seg ler acesso", recebido="acesso")
    if not raiz_acesso.is_dir():
        raise Recusa(1, "arquivo-inexistente", onde="seg ler acesso", recebido="acesso", fatos={"caminho": "acesso"})

    rel_norm = (arquivo or "").strip()
    if rel_norm.startswith("acesso/"):
        rel_norm = rel_norm[len("acesso/") :]
    elif rel_norm == "acesso":
        rel_norm = ""

    alvo = raiz_acesso if not rel_norm else _confinar(
        raiz_acesso, rel_norm, onde="seg ler acesso", recebido=arquivo or ""
    )
    if alvo.is_dir():
        return _listar_ou_buscar_acesso(raiz_acesso, alvo, origem=origem, rel_norm=rel_norm, op=op)
    return _ler_arquivo_fatiado(
        alvo,
        morada="acesso",
        origem=origem,
        caminho_logico=f"acesso/{rel_norm}",
        op=op,
    )


def ler_trilha(arquivo: str | None = None, opcoes: OpcoesLeitura | None = None) -> dict[str, Any]:
    """Lê um arquivo da trilha de `var/log/seg` (padrão: arquivo do dia) ocultando senhas."""
    op = opcoes or OpcoesLeitura()
    if op.bancada_card:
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
    nome = (arquivo or "").strip()
    if not nome:
        nome = f"seg-{datetime.now().astimezone().date().isoformat()}.jsonl"
    elif nome.startswith("log:seg/"):
        nome = nome[len("log:seg/") :]

    try:
        res = ler_log_publicado(
            f"log:seg/{nome}",
            linhas=op.linhas,
            termo=op.termo,
            literal=op.literal,
            offset=op.offset,
            max_bytes=op.max_bytes,
            permitir_seg=True,
            via="seg ler trilha",
            alvo_proximo=nome,
        )
    except Recusa as exc:
        if exc.codigo == "log-inexistente":
            raise Recusa(1, "arquivo-inexistente", onde="seg ler trilha", recebido=nome, fatos={"caminho": nome}) from None
        raise
    res["morada"] = "trilha"
    return res


def _flag_desconhecida(flag: str, recebido: str) -> Recusa:
    return Recusa(
        2,
        "flag-desconhecida",
        onde=flag,
        recebido=recebido,
        fatos={"flag": flag, "aceitas": [*_FLAGS_COM_VALOR, *_FLAGS_SEM_VALOR]},
    )


def _consumir_flag(argv: list[str], indice: int, bruto: dict[str, Any]) -> int:
    tok = argv[indice]
    if tok in _FLAGS_SEM_VALOR:
        bruto[tok[2:].replace("-", "_")] = True
        return indice + 1
    if tok in _FLAGS_COM_VALOR:
        if indice + 1 >= len(argv):
            raise Recusa(2, "argumento-ausente", onde=tok, recebido=tok, fatos={"argumento": f"valor de {tok}"})
        bruto[tok[2:].replace("-", "_")] = argv[indice + 1]
        return indice + 2
    if tok.startswith("--") and "=" in tok:
        flag, val = tok.split("=", 1)
        if flag not in _FLAGS_COM_VALOR:
            raise _flag_desconhecida(flag, tok)
        bruto[flag[2:].replace("-", "_")] = val
        return indice + 1
    raise _flag_desconhecida(tok, tok)


def _parse_inteiros(bruto: dict[str, Any]) -> tuple[int, int | None]:
    try:
        offset_i = int(bruto["offset"])
        if offset_i < 0:
            raise ValueError("offset negativo")
        max_i = int(bruto["max_bytes"]) if bruto["max_bytes"] is not None else None
        if max_i is not None and max_i <= 0:
            raise ValueError("max_bytes inválido")
        return offset_i, max_i
    except (TypeError, ValueError):
        raise Recusa(
            2,
            "forma-invalida",
            onde="--offset/--max-bytes",
            recebido=f"offset={bruto['offset']} max_bytes={bruto['max_bytes']}",
        ) from None


def _parse_args(argv: list[str]) -> tuple[str, str | None, OpcoesLeitura]:
    posicionais: list[str] = []
    bruto: dict[str, Any] = {
        "bancada": None,
        "linhas": None,
        "termo": None,
        "literal": False,
        "offset": 0,
        "max_bytes": None,
        "numerar": False,
        "json": False,
    }
    i = 0
    while i < len(argv):
        if argv[i].startswith("-"):
            i = _consumir_flag(argv, i, bruto)
        else:
            posicionais.append(argv[i])
            i += 1

    if not posicionais:
        raise Recusa(2, "argumento-ausente", onde="seg ler", fatos={"argumento": "<armario|custodia|acesso|trilha>", "validos": list(MORADAS)})
    if len(posicionais) > _MAX_POSICIONAIS:
        raise Recusa(
            2,
            "argumento-excedente",
            onde="seg ler",
            recebido=posicionais[_MAX_POSICIONAIS],
            fatos={"excedente": posicionais[_MAX_POSICIONAIS], "aceitos": "<morada> [<arquivo>]"},
        )
    offset_i, max_i = _parse_inteiros(bruto)
    op = OpcoesLeitura(
        bancada_card=bruto["bancada"],
        linhas=bruto["linhas"],
        termo=bruto["termo"],
        literal=bool(bruto["literal"]),
        offset=offset_i,
        max_bytes=max_i,
        numerar=bool(bruto["numerar"]),
        como_json=bool(bruto["json"]),
    )
    return posicionais[0], (posicionais[1] if len(posicionais) == _MAX_POSICIONAIS else None), op


def main(argv: list[str] | None = None) -> int:
    """Executa a CLI de `seg ler`, devolvendo texto puro ou JSON conforme `--json`."""
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        morada, arquivo, op = _parse_args(args)
        if morada == "armario":
            if arquivo is not None:
                raise Recusa(
                    2,
                    "argumento-excedente",
                    onde="seg ler armario",
                    recebido=arquivo,
                    fatos={"excedente": arquivo, "aceitos": "seg ler armario sem arquivo posicional"},
                )
            res = ler_armario(op)
        elif morada == "custodia":
            res = ler_custodia(arquivo, op)
        elif morada == "acesso":
            res = ler_acesso(arquivo, op)
        elif morada == "trilha":
            res = ler_trilha(arquivo, op)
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
    if op.como_json:
        sys.stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(res["conteudo"])
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
