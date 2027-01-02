"""fatiar.py — fatiador local de texto/arquivo/stdin para verbos do harness (stdlib pura)."""
from __future__ import annotations

import codecs
import hashlib
import json
import os
import re
import stat as _stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .recusa import Recusa
from .vedacao import (
    AlvoReservadoSeg,
    alvo_reservado_seg,
    bancada,
    eh_reservado_seg,
    eh_segredo,
    instancia_raiz,
    release_raiz,
)

TETO_PAGINA_PADRAO = 32_768
MARGEM_PAGINA = 1_024  # cabeçalho e rodapé que o próprio ato escreve em volta da página
ORCAMENTO_MAX = 200_000
INTEIRO_MAX = 16 * 1024 * 1024
DPI_PADRAO = 150
DPI_MAX = 300
MODOS = ("texto", "sumario", "pagina", "visivel")
TOOL = "ler_arquivo"
FIM = "fim do arquivo"
_LA_TEM_MAX = 40
_UTF8_CONT_MIN = 0x80
_UTF8_CONT_MAX = 0xBF
_UTF8_4B = 0xF0
_UTF8_3B = 0xE0
_UTF8_2B = 0xC0
_UTF8_CONT_MAX_PASSOS = 3
_SURROGATO = re.compile("[\udc80-\udcff]")
_CP1252_INDEFINIDOS = (b"\x81", b"\x8d", b"\x8f", b"\x90", b"\x9d")
_BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32-le"),
    (codecs.BOM_UTF32_BE, "utf-32-be"),
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)
_ASSINATURAS_BINARIAS = (
    (b"%PDF-", "application/pdf"),
    (b"PK\x03\x04", "application/zip"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"\x1f\x8b", "application/gzip"),
    (b"\x7fELF", "application/x-elf"),
    (b"SQLite format 3\x00", "application/vnd.sqlite3"),
)
_CLASSE_EXIT = {
    "gramatica": 2,
    "faixa": 2,
    "caminho": 1,
    "binario": 1,
    "recusado": 4,
}


def teto_pagina_leitura() -> int:
    """Bytes de conteúdo por página: o teto da porta (`PF_TETO_PAGINA_BYTES`) menos a margem."""
    teto = TETO_PAGINA_PADRAO
    bruto = (os.environ.get("PF_TETO_PAGINA_BYTES") or "").strip()
    if bruto:
        if bruto.isascii() and bruto.isdigit() and int(bruto) > 0:
            teto = int(bruto)
        else:
            sys.stderr.write(
                f"PF_TETO_PAGINA_BYTES={bruto!r} não é inteiro positivo; uso {TETO_PAGINA_PADRAO}\n"
            )
    return max(1, teto - MARGEM_PAGINA)


def _erro(msg: str, classe: str, **extra: Any) -> dict[str, Any]:
    exit_code = int(extra.pop("exit_code", _CLASSE_EXIT.get(classe, 2)))
    falta = str(extra.pop("falta", msg))
    proximo = extra.pop("proximo", None)
    d: dict[str, Any] = dict(extra)
    d["exit_code"] = exit_code
    d["falta"] = falta
    d["erro"] = msg
    d["classe_erro"] = classe
    if proximo:
        d["proximo"] = proximo
    return d


def _parsear_faixa(linhas: Any, p: Path | None = None) -> tuple[int | None, int | None, int | None] | dict[str, Any]:
    if linhas in (None, ""):
        return 1, None, None
    s = str(linhas)
    m = re.fullmatch(r"\s*(\d+)\s*-\s*(\d*)\s*", s)
    if m:
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) else None
        if a >= 1 and (b is None or b >= a):
            return a, b, None
    m = re.fullmatch(r"\s*-\s*(\d+)\s*", s)
    if m and int(m.group(1)) >= 1:
        return None, None, int(m.group(1))
    m = re.fullmatch(r"\s*(\d+)\s*", s)
    if m and int(m.group(1)) >= 1:
        n = int(m.group(1))
        return n, n, None
    alvo = f'"{p}"' if p is not None else "…"
    return _erro(
        f'linhas={linhas!r}: use "a-b", "a-" ou "-n" (base 1, extremos incluídos)',
        "gramatica",
        cura=f'{TOOL}(caminho={alvo}, linhas="1-")',
    )


def _valida_opcoes(p: Path, opcoes: dict[str, Any]) -> dict[str, Any] | None:
    linhas = opcoes.get("linhas")
    modo = opcoes.get("modo", "texto")
    offset = opcoes.get("offset")
    paginas = opcoes.get("paginas")
    dpi = opcoes.get("dpi", DPI_PADRAO)
    encoding = opcoes.get("encoding")
    if modo not in MODOS:
        return _erro(f'modo={modo!r}: use "texto", "sumario", "pagina" ou "visivel"', "gramatica")
    if modo == "sumario" and (linhas not in (None, "") or offset is not None):
        return _erro('modo="sumario" não aceita linhas nem offset', "gramatica")
    if paginas not in (None, "") and (offset is not None or modo == "sumario"):
        return _erro("paginas não vai com offset nem com sumário", "gramatica")
    if isinstance(dpi, bool) or not isinstance(dpi, int) or dpi < 1:
        return _erro(f"dpi={dpi!r}: inteiro de 36 a {DPI_MAX}", "gramatica")
    if offset is None:
        fx = _parsear_faixa(linhas, p)
        if isinstance(fx, dict):
            return fx
    elif isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        return _erro(f"offset={offset!r}: inteiro a partir de 0", "gramatica")
    if encoding:
        try:
            codecs.lookup(str(encoding))
        except LookupError:
            return _erro(f"encoding={encoding!r} desconhecido", "gramatica")
    return None


def _detectar_binario(cabeca: bytes) -> str | None:
    for bom, _ in _BOMS:
        if cabeca.startswith(bom):
            return None
    for ass, mime in _ASSINATURAS_BINARIAS:
        if cabeca.startswith(ass):
            return mime
    if b"\x00" in cabeca:
        return "application/octet-stream"
    return None


def _decodificar_bytes_para_utf8(dados: bytes, encoding_pedido: str | None) -> tuple[bytes, str]:
    if encoding_pedido:
        enc_nome = codecs.lookup(encoding_pedido).name
        txt = dados.decode(enc_nome, "surrogateescape")
        txt = _SURROGATO.sub("\ufffd", txt)
        return txt.encode("utf-8"), enc_nome
    for bom, enc_bom in _BOMS:
        if dados.startswith(bom):
            corpo = dados[len(bom) :] if enc_bom == "utf-8" else dados
            txt = corpo.decode(enc_bom, "replace")
            return txt.encode("utf-8"), enc_bom
    try:
        dados.decode("utf-8", "strict")
        return dados, "utf-8"
    except UnicodeDecodeError:
        pass
    s_utf8 = dados.decode("utf-8", "surrogateescape")
    inv_utf8 = len(_SURROGATO.findall(s_utf8))
    limite_ascii = 0x80
    ascii_n = sum(1 for b in dados if b < limite_ascii)
    multibyte = len(s_utf8) - ascii_n - inv_utf8
    if multibyte > inv_utf8:
        return _SURROGATO.sub("\ufffd", s_utf8).encode(), "utf-8"
    cp_txt = dados.decode("cp1252", "surrogateescape")
    return _SURROGATO.sub("\ufffd", cp_txt).encode(), "cp1252"


def _e_continuacao(b: int) -> bool:
    return _UTF8_CONT_MIN <= b <= _UTF8_CONT_MAX


def _tamanho_seq(lider: int) -> int:
    if lider >= _UTF8_4B:
        return 4
    if lider >= _UTF8_3B:
        return 3
    if lider >= _UTF8_2B:
        return 2
    return 1


def _fatia_utf8_bytes(dados: bytes, offset: int, orcamento: int) -> tuple[bytes, int, int]:
    total = len(dados)
    ini = min(offset, total)
    passos = 0
    while ini < total and passos < _UTF8_CONT_MAX_PASSOS and _e_continuacao(dados[ini]):
        ini += 1
        passos += 1
    fim = min(offset + orcamento, total)
    if fim < total:
        k = fim - 1
        while k > ini and (fim - 1 - k) < _UTF8_CONT_MAX_PASSOS and _e_continuacao(dados[k]):
            k -= 1
        if k >= ini and dados[k] >= _UTF8_2B and k + _tamanho_seq(dados[k]) > fim:
            fim = k
        if fim <= ini < total:
            fim = min(total, ini + _tamanho_seq(dados[ini]))
    return dados[ini:fim], ini, fim


def _fatiar_por_linhas(
    dados_utf8: bytes,
    p: Path,
    faixa: tuple[int | None, int | None, int | None],
    orcamento: int,
) -> dict[str, Any]:
    total_bytes = len(dados_utf8)
    versao = hashlib.sha256(dados_utf8).hexdigest()[:12]
    if total_bytes == 0:
        a_req, _, _ = faixa
        if a_req is not None and a_req > 1:
            return _erro("faixa além do fim", "faixa", caminho=str(p), linhas_total=0)
        return {
            "conteudo": "",
            "bytes": [0, 0],
            "bytes_total": 0,
            "linhas": None,
            "linhas_total": 0,
            "versao": versao,
            "proximo": FIM,
        }

    linhas_b = dados_utf8.splitlines(keepends=True)
    total_linhas = len(linhas_b)
    a, b, cauda = faixa
    if cauda is not None:
        ini_idx = max(0, total_linhas - cauda)
        fim_idx = total_linhas
        acum = bytearray()
        escolhidas: list[bytes] = []
        for lb in reversed(linhas_b[ini_idx:fim_idx]):
            if escolhidas and len(acum) + len(lb) > orcamento:
                break
            escolhidas.append(lb)
            acum.extend(lb)
        escolhidas.reverse()
        real_ini_idx = fim_idx - len(escolhidas)
        ini_b = sum(len(x) for x in linhas_b[:real_ini_idx])
        corpo = b"".join(escolhidas)
        fim_b = ini_b + len(corpo)
        faixa_servida = [real_ini_idx + 1, fim_idx] if escolhidas else None
    else:
        ini_l = a or 1
        if ini_l > total_linhas:
            return _erro("faixa além do fim", "faixa", caminho=str(p), linhas_total=total_linhas)
        fim_l = min(b, total_linhas) if b is not None else total_linhas
        ini_b = sum(len(x) for x in linhas_b[: ini_l - 1])
        escolhidas = []
        usados = 0
        for lb in linhas_b[ini_l - 1 : fim_l]:
            if escolhidas and usados + len(lb) > orcamento:
                break
            if not escolhidas and len(lb) > orcamento:
                pedaco, sub_i, sub_f = _fatia_utf8_bytes(lb, 0, orcamento)
                return {
                    "conteudo": pedaco.decode("utf-8", "replace"),
                    "bytes": [ini_b + sub_i, ini_b + sub_f],
                    "bytes_total": total_bytes,
                    "linhas": [ini_l, ini_l],
                    "linhas_total": total_linhas,
                    "versao": versao,
                    "parcial": (ini_b + sub_f) < total_bytes,
                    "proximo": FIM if (ini_b + sub_f) >= total_bytes else f"{ini_b + sub_f}",
                }
            escolhidas.append(lb)
            usados += len(lb)
        corpo = b"".join(escolhidas)
        fim_b = ini_b + len(corpo)
        faixa_servida = [ini_l, ini_l + len(escolhidas) - 1] if escolhidas else None

    parcial = fim_b < total_bytes
    return {
        "conteudo": corpo.decode("utf-8", "replace"),
        "bytes": [ini_b, fim_b],
        "bytes_total": total_bytes,
        "linhas": faixa_servida,
        "linhas_total": total_linhas,
        "versao": versao,
        "parcial": parcial,
        "proximo": f"{TOOL}(caminho={json.dumps(str(p))})" if parcial else FIM,
    }


def _processar_bytes(dados_brutos: bytes, p: Path, opcoes: dict[str, Any]) -> dict[str, Any]:
    erro_op = _valida_opcoes(p, opcoes)
    if erro_op is not None:
        return erro_op
    if opcoes.get("termo"):
        return _erro("termo só se aplica a diretório: filtra a listagem pelo nome", "gramatica", caminho=str(p))

    mime_bin = _detectar_binario(dados_brutos[:8192])
    if mime_bin is not None:
        return _erro(f"formato binário ({mime_bin}) exige leitor único", "binario", caminho=str(p), tipo=mime_bin)

    inteiro = bool(opcoes.get("inteiro", False))
    max_bytes_raw = opcoes.get("max_bytes")
    if inteiro and max_bytes_raw is None:
        orcamento = INTEIRO_MAX
    else:
        orcamento = max(1, min(int(max_bytes_raw or teto_pagina_leitura()), ORCAMENTO_MAX))

    dados_utf8, _enc = _decodificar_bytes_para_utf8(dados_brutos, opcoes.get("encoding"))
    total_bytes = len(dados_utf8)
    versao = hashlib.sha256(dados_brutos).hexdigest()[:12]

    offset = opcoes.get("offset")
    if offset is not None:
        if offset > total_bytes or (offset == total_bytes and total_bytes > 0):
            return _erro("offset além do fim", "faixa", caminho=str(p), bytes_total=total_bytes)
        pedaco, ini_b, fim_b = _fatia_utf8_bytes(dados_utf8, offset, orcamento)
        linha_ini = dados_utf8[:ini_b].count(b"\n") + 1 if total_bytes > 0 else 1
        parcial = fim_b < total_bytes
        return {
            "conteudo": pedaco.decode("utf-8", "replace"),
            "bytes": [ini_b, fim_b],
            "bytes_total": total_bytes,
            "linha_inicio": linha_ini,
            "versao": versao,
            "parcial": parcial,
            "proximo": f"{TOOL}(caminho={json.dumps(str(p))}, offset={fim_b})" if parcial else FIM,
        }

    fx = _parsear_faixa(opcoes.get("linhas"), p)
    if isinstance(fx, dict):
        return fx
    res = _fatiar_por_linhas(dados_utf8, p, fx, orcamento)
    res["versao"] = versao
    return res


def _vizinhanca(p: Path) -> dict[str, Any]:
    anc = p.parent
    while not anc.exists() and anc != anc.parent:
        anc = anc.parent
    r: dict[str, Any] = {"existe_ate": str(anc)}
    if not anc.is_dir():
        return r
    try:
        nomes = sorted(
            f"{e.name}/" if e.is_dir() else e.name
            for e in os.scandir(anc)
            if not eh_segredo(e.path) and not eh_reservado_seg(e.path)
        )
    except OSError:
        return r
    r.update(la_tem=nomes[:_LA_TEM_MAX], la_tem_total=len(nomes))
    return r


def le_memoria(dados: bytes, nome: str = "memoria.txt", **opcoes: Any) -> dict[str, Any]:
    """Lê bytes em memória com fatiamento por linhas ou bytes UTF-8."""
    return _processar_bytes(dados, Path(nome), opcoes)


def le(p: Path | str, **opcoes: Any) -> dict[str, Any]:
    """Lê arquivo local ou lista diretório com fatiamento UTF-8 sem dependências externas."""
    caminho = Path(p)
    erro_op = _valida_opcoes(caminho, opcoes)
    if erro_op is not None:
        return erro_op
    try:
        st = os.stat(caminho)
    except (FileNotFoundError, NotADirectoryError):
        v = _vizinhanca(caminho)
        return _erro("não existe", "caminho", caminho=str(caminho), **v)
    except OSError as exc:
        return _erro(f"não consegui ler: {exc.strerror}", "caminho", caminho=str(caminho), exit_code=5)

    if _stat.S_ISDIR(st.st_mode):
        if opcoes.get("offset") is not None:
            return _erro("offset não se aplica a diretório: a listagem pagina por linhas", "gramatica")
        termo = str(opcoes.get("termo") or "").strip().casefold()
        try:
            itens = []
            for e in os.scandir(caminho):
                if eh_segredo(e.path) or eh_reservado_seg(e.path):
                    continue
                if termo and termo not in e.name.casefold():
                    continue
                itens.append(f"{e.name}/" if e.is_dir() else f"{e.name}  {e.stat().st_size}")
            itens.sort()
        except OSError as exc:
            return _erro(f"não consegui listar: {exc.strerror}", "caminho", caminho=str(caminho))
        dados_dir = "".join(f"{it}\n" for it in itens).encode("utf-8")
        res_d = _processar_bytes(dados_dir, caminho, {k: v for k, v in opcoes.items() if k != "termo"})
        res_d["diretorio"] = True
        res_d["total"] = len(itens)
        return res_d

    if not _stat.S_ISREG(st.st_mode):
        return _erro("existe mas não é arquivo comum (socket, fifo ou dispositivo)", "caminho", caminho=str(caminho))
    try:
        dados = caminho.read_bytes()
    except OSError as exc:
        return _erro(f"não consegui ler: {exc.strerror}", "caminho", caminho=str(caminho), exit_code=5)
    return _processar_bytes(dados, caminho, opcoes)


def ler(caminho: str | Path, **opcoes: Any) -> dict[str, Any]:
    """Lê arquivo confinado às moradas de release, instância ou bancada."""
    inst = opcoes.pop("instancia", None)
    rel = opcoes.pop("release", None)
    banc = opcoes.pop("bancada", None)
    p = Path(caminho)
    if eh_segredo(p, instancia=inst, release_dir=rel):
        return _erro("segredo: leitura recusada", "recusado", recusado=True, exit_code=4)
    reservado = alvo_reservado_seg(p, instancia=inst, release_dir=rel)
    if reservado is not None:
        return _erro(
            f"leitura reservada ao verbo seg; use '{reservado.chamada}'",
            "recusado",
            recusado=True,
            exit_code=4,
            proximo=reservado.chamada,
        )
    alvo_real = os.path.realpath(p)
    reservado_real = alvo_reservado_seg(alvo_real, instancia=inst, release_dir=rel)
    if reservado_real is not None:
        return _erro(
            f"leitura reservada ao verbo seg; use '{reservado_real.chamada}'",
            "recusado",
            recusado=True,
            exit_code=4,
            proximo=reservado_real.chamada,
        )
    raizes = [os.path.realpath(release_raiz(rel)), os.path.realpath(instancia_raiz(inst))]
    b = bancada(banc)
    if b is not None:
        raizes.append(os.path.realpath(b))
    if not any(alvo_real == r or alvo_real.startswith(r.rstrip(os.sep) + os.sep) for r in raizes):
        return _erro(f"fora de morada: {p}", "recusado", recusado=True, exit_code=4)
    return le(p, **opcoes)


def _recusa_vedada(caminho: Path | str) -> tuple[int, bytes, str, dict[str, Any]]:
    rec = Recusa(
        saida=4,
        codigo="segredo-fora-do-leitor",
        onde="caminho",
        recebido=str(caminho),
        regra="superficie-vedada",
        cura="segredos, política de acesso, projeção de sujeitos e trilha bruta ficam fora do leitor geral",
        proximo="",
    )
    err_s = json.dumps(rec.campos(), ensure_ascii=False) + "\n"
    meta = {"erro": rec.codigo, "exit_code": 4, "recusado": True, "recusa": rec.campos()}
    return 4, b"", err_s, meta


def _recusa_reservada_seg(caminho: Path | str, reservado: AlvoReservadoSeg) -> tuple[int, bytes, str, dict[str, Any]]:
    fatos: dict[str, Any] = {
        "caminho": str(caminho),
        "chamada": reservado.chamada,
        "morada": reservado.morada,
    }
    if reservado.alvo:
        fatos["alvo"] = reservado.alvo
    if reservado.bancada:
        fatos["bancada"] = reservado.bancada
    rec = Recusa(
        saida=4,
        codigo="leitura-reservada-ao-seg",
        onde="caminho",
        recebido=str(caminho),
        regra="politica:0007",
        cura=f"A leitura de {caminho} é reservada ao verbo de segurança; use `{reservado.chamada}`."
        ,
        proximo=reservado.chamada,
        fatos=fatos,
    )
    err_s = json.dumps(rec.campos(), ensure_ascii=False) + "\n"
    meta = {"erro": rec.codigo, "exit_code": 4, "recusado": True, "recusa": rec.campos(), "fatos": fatos}
    return 4, b"", err_s, meta


def _formatar_numerado(conteudo: str, linha_inicial: int, *, garantir_nl_final: bool) -> bytes:
    if not conteudo:
        return b""
    saida: list[bytes] = []
    for idx, linha in enumerate(conteudo.splitlines(keepends=True), start=linha_inicial):
        bloco = f"{idx}: {linha}".encode()
        if garantir_nl_final and not bloco.endswith(b"\n"):
            bloco += b"\n"
        saida.append(bloco)
    return b"".join(saida)


def _formatar_erro_leitura(res: dict[str, Any], *, rotulo: str, offset: Any, linhas: Any) -> tuple[int, str]:
    rc = int(res.get("exit_code") or 2)
    msg = str(res.get("erro") or res.get("falta") or res.get("motivo") or "falha na leitura")
    if msg == "offset além do fim":
        total = res.get("bytes_total", 0)
        return 2, f"{rotulo}: --offset {offset} passa do fim ({total} bytes)\n"
    if msg == "faixa além do fim":
        total_l = res.get("linhas_total")
        det = f" ({total_l} linhas)" if total_l is not None else ""
        return 2, f"{rotulo}: --linhas {linhas!r}: faixa além do fim{det}\n"
    return rc, f"{rotulo}: {msg}\n"


def ler_conteudo_verbo(
    *,
    caminho: Path | str | None = None,
    dados: bytes | None = None,
    **opcoes_verbo: Any,
) -> tuple[int, bytes, str, dict[str, Any]]:
    """Fatia arquivo ou buffer em memória e devolve `(exit_code, stdout_bytes, stderr_str, meta)`."""
    rotulo_erro = str(opcoes_verbo.get("rotulo_erro") or "ler")
    linhas = opcoes_verbo.get("linhas")
    offset = opcoes_verbo.get("offset")
    max_bytes = opcoes_verbo.get("max_bytes")
    inteiro = bool(opcoes_verbo.get("inteiro", True)) and max_bytes is None
    numerar = bool(opcoes_verbo.get("numerar", False))
    nome_memoria = str(opcoes_verbo.get("nome_memoria") or "conteudo.txt")

    opcoes_nucleo: dict[str, Any] = {
        "linhas": linhas,
        "offset": offset,
        "max_bytes": max_bytes,
        "inteiro": inteiro,
    }
    caminho_logico = opcoes_verbo.get("caminho_logico")
    repositorio = opcoes_verbo.get("repositorio")
    bancada_card = opcoes_verbo.get("bancada_card")
    if caminho_logico is not None:
        if eh_segredo(caminho_logico):
            return _recusa_vedada(caminho_logico)
        reservado_log = alvo_reservado_seg(caminho_logico, repositorio=repositorio, bancada_card=bancada_card)
        if reservado_log is not None:
            return _recusa_reservada_seg(caminho_logico, reservado_log)

    if caminho is not None:
        if eh_segredo(caminho):
            return _recusa_vedada(caminho)
        reservado_cam = alvo_reservado_seg(caminho, repositorio=repositorio, bancada_card=bancada_card)
        if reservado_cam is not None:
            return _recusa_reservada_seg(caminho_logico or caminho, reservado_cam)
        res = le(Path(caminho), **opcoes_nucleo)
    elif dados is not None:
        res = le_memoria(dados, nome=nome_memoria, **opcoes_nucleo)
    else:
        return 2, b"", f"{rotulo_erro}: informe --arquivo ou --stdin\n", {}

    if "erro" in res or res.get("recusado"):
        rc, err_msg = _formatar_erro_leitura(res, rotulo=rotulo_erro, offset=offset, linhas=linhas)
        return rc, b"", err_msg, res

    conteudo = str(res.get("conteudo") or "")
    if not numerar:
        return 0, conteudo.encode("utf-8"), "", res

    faixa_res = res.get("linhas")
    ini_l = (
        int(faixa_res[0])
        if isinstance(faixa_res, list) and faixa_res and isinstance(faixa_res[0], int)
        else int(res.get("linha_inicio") or 1)
    )
    corpo_b = _formatar_numerado(conteudo, ini_l, garantir_nl_final=bool(linhas))
    return 0, corpo_b, "", res


@dataclass
class _CliPedido:
    caminho: str | None = None
    caminho_logico: str | None = None
    checar_vedado: str | None = None
    repositorio: str | None = None
    usar_stdin: bool = False
    validar_opcoes: bool = False
    linhas: str | None = None
    offset: int | None = None
    max_bytes: int | None = None
    inteiro: bool = True
    numerar: bool = False
    erro_json: bool = False
    rotulo: str = "ler"


_FLAGS_SEM_VALOR = {
    "--stdin": "usar_stdin",
    "--validar-opcoes": "validar_opcoes",
    "--inteiro": "inteiro",
    "--numerar": "numerar",
    "-n": "numerar",
    "--erro-json": "erro_json",
}


def _parse_int_nao_negativo(valor: str, flag: str, rotulo: str, *, minimo: int = 0) -> int | tuple[int, str]:
    if not valor or not valor.lstrip("-").isdigit():
        return 2, f"{rotulo}: {flag} pede um número inteiro (>= {minimo})\n"
    n = int(valor)
    if n < minimo:
        return 2, f"{rotulo}: {flag} pede um número inteiro (>= {minimo})\n"
    return n


def _aplicar_flag_valor(ped: _CliPedido, tok: str, valor: str | None) -> str | None:
    if tok == "--arquivo":
        if valor is None:
            return f"{ped.rotulo}: --arquivo exige caminho\n"
        ped.caminho = valor
        return None
    if tok == "--caminho-logico":
        if valor is None:
            return f"{ped.rotulo}: --caminho-logico exige caminho\n"
        ped.caminho_logico = valor
        return None
    if tok == "--checar-vedado":
        if valor is None:
            return f"{ped.rotulo}: --checar-vedado exige caminho\n"
        ped.checar_vedado = valor
        return None
    if tok == "--repositorio":
        if valor is None:
            return f"{ped.rotulo}: --repositorio exige valor\n"
        ped.repositorio = valor
        return None
    if tok == "--rotulo":
        if valor is None:
            return "ler: --rotulo exige valor\n"
        ped.rotulo = valor
        return None
    if tok == "--linhas":
        if not valor:
            return f"{ped.rotulo}: --linhas exige uma faixa (ex.: 1-25, 10-, -20)\n"
        ped.linhas = valor
        return None
    if tok in ("--offset", "--max-bytes"):
        minimo = 0 if tok == "--offset" else 1
        if valor is None:
            return f"{ped.rotulo}: {tok} pede um número de bytes (>= {minimo})\n"
        parsed = _parse_int_nao_negativo(valor, tok, ped.rotulo, minimo=minimo)
        if isinstance(parsed, tuple):
            return parsed[1]
        if tok == "--offset":
            ped.offset = parsed
        else:
            ped.max_bytes = parsed
            ped.inteiro = False
        return None
    return f"{ped.rotulo}: opção desconhecida: {tok}\n"


def _interpretar_argv(args: list[str]) -> _CliPedido | tuple[int, str]:
    ped = _CliPedido()
    i = 0
    flags_valor = (
        "--arquivo",
        "--caminho-logico",
        "--checar-vedado",
        "--repositorio",
        "--rotulo",
        "--linhas",
        "--offset",
        "--max-bytes",
    )
    while i < len(args):
        tok = args[i]
        if tok in _FLAGS_SEM_VALOR:
            setattr(ped, _FLAGS_SEM_VALOR[tok], True)
            i += 1
            continue
        valor = args[i + 1] if (i + 1 < len(args) and tok in flags_valor) else None
        err = _aplicar_flag_valor(ped, tok, valor)
        if err is not None:
            return 2, err
        i += 2
    return ped


def _emitir_erro_cli(msg: str, res: dict[str, Any], *, em_json: bool) -> None:
    """Escreve a falha em stderr: a linha de texto ou, com `--erro-json`, os fatos dela em JSON."""
    if not em_json:
        sys.stderr.write(msg)
        return
    linha = msg.strip()
    fatos: dict[str, Any] = {
        "classe_erro": str(res.get("classe_erro") or ""),
        "detalhe": linha.partition(": ")[2] or linha,
    }
    fatos.update({campo: res[campo] for campo in ("linhas_total", "bytes_total") if campo in res})
    sys.stderr.write(json.dumps(fatos, ensure_ascii=False) + "\n")


def main(argv: list[str] | None = None) -> int:
    """CLI `python -m cliente_io.fatiar` invocada por `release`, `repo` e `tarefas`."""
    args = list(sys.argv[1:] if argv is None else argv)
    parsed = _interpretar_argv(args)
    if isinstance(parsed, tuple):
        _emitir_erro_cli(parsed[1], {"classe_erro": "gramatica"}, em_json="--erro-json" in args)
        return parsed[0]
    if parsed.checar_vedado is not None:
        if eh_segredo(parsed.checar_vedado):
            rc, _, err_s, _ = _recusa_vedada(parsed.checar_vedado)
            sys.stderr.write(err_s)
            return rc
        reservado = alvo_reservado_seg(parsed.checar_vedado, repositorio=parsed.repositorio)
        if reservado is not None:
            rc, _, err_s, _ = _recusa_reservada_seg(parsed.checar_vedado, reservado)
            sys.stderr.write(err_s)
            return rc
        return 0
    if parsed.validar_opcoes:
        err_op = _valida_opcoes(
            Path(parsed.caminho or "memoria.txt"),
            {
                "linhas": parsed.linhas,
                "offset": parsed.offset,
                "max_bytes": parsed.max_bytes,
                "inteiro": bool(parsed.inteiro and parsed.max_bytes is None),
            },
        )
        if err_op is not None:
            msg = str(err_op.get("erro") or err_op.get("falta") or "opções inválidas")
            _emitir_erro_cli(f"{parsed.rotulo}: {msg}\n", err_op, em_json=parsed.erro_json)
            return int(err_op.get("exit_code") or 2)
        return 0
    dados = sys.stdin.buffer.read() if parsed.usar_stdin else None
    rc, corpo_b, err_s, meta = ler_conteudo_verbo(
        caminho=parsed.caminho,
        caminho_logico=parsed.caminho_logico,
        dados=dados,
        linhas=parsed.linhas,
        offset=parsed.offset,
        max_bytes=parsed.max_bytes,
        inteiro=parsed.inteiro,
        numerar=parsed.numerar,
        rotulo_erro=parsed.rotulo,
    )
    if err_s:
        _emitir_erro_cli(err_s, meta, em_json=parsed.erro_json)
    if rc == 0 and corpo_b:
        sys.stdout.buffer.write(corpo_b)
        sys.stdout.buffer.flush()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
