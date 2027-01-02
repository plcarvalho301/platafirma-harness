"""Leitura de fontes reais da casa pelos verbos declarados (politica:0001)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

from . import ErroDependencia, ErroEntrada, FonteCaso

_FATIA_LINHAS = 1200
_TIMEOUT_VERBO_S = 60
_RE_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_RE_PROXIMO_LINHAS = re.compile(r"^proximo:\s*--linhas\s+(\d+)-", re.MULTILINE)
_RE_TOTAL_LINHAS = re.compile(r"linhas\s+\d+-\d+\s+de\s+(\d+)")
_RE_CABECALHO_BUSCA = re.compile(r"^[^\n]+ · versão [^\n]+ · linhas [^\n]+\n")


def bin_do_harness(nome: str) -> str:
    """Resolve o executável de um verbo da casa (PF_BIN, PATH ou árvore local)."""
    pf_bin = (os.environ.get("PF_BIN") or "").strip()
    if pf_bin and (Path(pf_bin) / nome).is_file():
        return str(Path(pf_bin) / nome)
    achado = shutil.which(nome)
    if achado:
        return achado
    local = Path(__file__).resolve().parents[2] / "bin" / nome
    if local.is_file():
        return str(local)
    raise ErroDependencia("verbo-ausente", f"verbo '{nome}' não encontrado em PF_BIN nem no PATH")


def rodar_verbo(
    nome: str,
    args: Sequence[str],
    *,
    entrada: str | None = None,
    timeout_s: int = _TIMEOUT_VERBO_S,
) -> subprocess.CompletedProcess[str]:
    """Executa um verbo da casa por subprocesso capturando stdout e stderr."""
    cmd = [bin_do_harness(nome), *args]
    try:
        return subprocess.run(
            cmd,
            input=entrada,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ErroDependencia(
            "verbo-tempo-esgotado",
            f"{nome} {' '.join(args[:3])} estourou o teto de {timeout_s} s",
        ) from exc
    except OSError as exc:
        raise ErroDependencia(
            "verbo-nao-abriu",
            f"falha ao abrir verbo {nome}: {exc}",
        ) from exc


def _limpar_saida_dev_ler(bruto: str) -> list[str]:
    """Remove o SHA na primeira linha e o aviso de fatiamento ao final de `dev ler`."""
    linhas = bruto.splitlines()
    if linhas and _RE_SHA40.fullmatch(linhas[0].strip()):
        linhas = linhas[1:]
    while linhas and (
        linhas[-1].startswith("[linhas ")
        or linhas[-1].startswith("proximo:")
        or linhas[-1] == "--"
    ):
        linhas.pop()
    return linhas


def _ler_codigo_completo(fonte: FonteCaso) -> str:
    """Lê um arquivo de código na revisão fixada em fatias até a última linha."""
    todas: list[str] = []
    inicio = 1
    while True:
        fim = inicio + _FATIA_LINHAS - 1
        args = [
            "ler",
            f"repositorio:{fonte.repositorio}",
            fonte.caminho,
            "--versao",
            fonte.revisao,
            "--linhas",
            f"{inicio}-{fim}",
        ]
        proc = rodar_verbo("dev", args)
        if proc.returncode == 1 or proc.returncode == 2:
            detalhe = (proc.stderr or proc.stdout).strip()[:240]
            raise ErroEntrada(
                "fonte-codigo-invalida",
                f"não foi possível ler {fonte.identificador}: {detalhe}",
            )
        if proc.returncode != 0:
            detalhe = (proc.stderr or proc.stdout).strip()[:240]
            raise ErroDependencia(
                "fonte-codigo-indisponivel",
                f"dev ler falhou ({proc.returncode}) em {fonte.identificador}: {detalhe}",
            )
        fatia = _limpar_saida_dev_ler(proc.stdout)
        if not fatia:
            break
        todas.extend(fatia)
        if len(fatia) < _FATIA_LINHAS:
            break
        inicio += len(fatia)
    return "\n".join(todas)


def _limpar_saida_busca_ler(bruto: str) -> tuple[str, int | None]:
    """Extrai corpo e próxima linha (se parcial) da saída de `busca ler`."""
    prox: int | None = None
    m_prox = _RE_PROXIMO_LINHAS.search(bruto)
    if m_prox:
        prox = int(m_prox.group(1))
    corpo = _RE_CABECALHO_BUSCA.sub("", bruto, count=1)
    marcador = "\n--\n"
    if marcador in corpo:
        corpo = corpo.split(marcador, 1)[0]
    return corpo, prox


def ler_documento_casa(chave: str) -> str:
    """Lê documento ou ficha da casa por `busca ler`, seguindo todas as fatias."""
    partes: list[str] = []
    linha_ini: int | None = None
    vistos: set[int | None] = set()
    while linha_ini not in vistos:
        vistos.add(linha_ini)
        args = ["ler", chave]
        if linha_ini is not None:
            args.extend(["--linhas", f"{linha_ini}-"])
        proc = rodar_verbo("busca", args)
        if proc.returncode in (1, 2):
            detalhe = (proc.stderr or proc.stdout).strip()[:240]
            raise ErroEntrada("fonte-casa-invalida", f"busca ler {chave} falhou: {detalhe}")
        if proc.returncode != 0:
            detalhe = (proc.stderr or proc.stdout).strip()[:240]
            raise ErroDependencia(
                "fonte-casa-indisponivel",
                f"busca ler {chave} saiu {proc.returncode}: {detalhe}",
            )
        corpo, prox = _limpar_saida_busca_ler(proc.stdout)
        partes.append(corpo)
        if prox is None:
            break
        linha_ini = prox
    return "\n".join(partes)


def ler_insumo_card(card: str, iid: str) -> str:
    """Lê o texto integral de um insumo de card pelo verbo `tarefas`."""
    proc = rodar_verbo("tarefas", ["insumo", "ler", card, iid])
    if proc.returncode in (1, 2):
        detalhe = (proc.stderr or proc.stdout).strip()[:240]
        raise ErroEntrada("insumo-invalido", f"insumo {card}/{iid} indisponível: {detalhe}")
    if proc.returncode != 0:
        detalhe = (proc.stderr or proc.stdout).strip()[:240]
        raise ErroDependencia(
            "insumo-indisponivel",
            f"tarefas insumo ler {card} {iid} saiu {proc.returncode}: {detalhe}",
        )
    return proc.stdout


def _ler_card(chave: str) -> str:
    proc = rodar_verbo("tarefas", ["ler", chave, "--inteiro"])
    if proc.returncode in (1, 2):
        detalhe = (proc.stderr or proc.stdout).strip()[:240]
        raise ErroEntrada("fonte-card-invalida", f"tarefas ler {chave} falhou: {detalhe}")
    if proc.returncode != 0:
        detalhe = (proc.stderr or proc.stdout).strip()[:240]
        raise ErroDependencia(
            "fonte-card-indisponivel",
            f"tarefas ler {chave} saiu {proc.returncode}: {detalhe}",
        )
    return proc.stdout


def _ler_obra(secao_id: str) -> str:
    chave = secao_id if secao_id.startswith("secao:") else f"secao:{secao_id}"
    proc = rodar_verbo("busca", ["ler", chave, "--inteiro"])
    if proc.returncode in (1, 2):
        detalhe = (proc.stderr or proc.stdout).strip()[:240]
        raise ErroEntrada("fonte-obra-invalida", f"busca ler {chave} falhou: {detalhe}")
    if proc.returncode != 0:
        detalhe = (proc.stderr or proc.stdout).strip()[:240]
        raise ErroDependencia(
            "fonte-obra-indisponivel",
            f"busca ler {chave} saiu {proc.returncode}: {detalhe}",
        )
    return proc.stdout


def ler_fonte(fonte: FonteCaso, cache: dict[str, str] | None = None) -> str:
    """Lê o texto completo da fonte, reutilizando apenas cache em memória da chamada."""
    if cache is not None and fonte.identificador in cache:
        return cache[fonte.identificador]
    if fonte.tipo == "codigo":
        texto = _ler_codigo_completo(fonte)
    elif fonte.tipo == "casa":
        texto = ler_documento_casa(fonte.chave)
    elif fonte.tipo == "card":
        texto = _ler_card(fonte.chave)
    elif fonte.tipo == "obra":
        texto = _ler_obra(fonte.chave)
    else:
        raise ErroEntrada("tipo-fonte-invalido", f"tipo de fonte não suportado: {fonte.tipo!r}")
    if cache is not None:
        cache[fonte.identificador] = texto
    return texto


def extrair_linhas(texto: str, linhas_num: Sequence[int], *, contexto: str) -> list[str]:
    """Devolve as linhas 1-indexadas pedidas; sai 2 se alguma estiver fora do arquivo."""
    linhas = texto.splitlines()
    total = len(linhas)
    saida: list[str] = []
    for num in linhas_num:
        if num < 1 or num > total:
            raise ErroEntrada(
                "linha-esperada-fora-da-fonte",
                f"{contexto}: linha {num} fora do intervalo 1..{total}",
            )
        saida.append(linhas[num - 1])
    return saida
