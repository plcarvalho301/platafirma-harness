"""recorte_codigo — recorte por linha/função, deduplicação e filtro por coluna sinal (card #5282).

Separa os apontamentos da família de gabaritos de código, interface e desenho nos três blocos
(`corrija`, `leia` e `refinamento`), filtra o que cai fora das linhas e funções alteradas
(mantendo avisos antigos de segurança à parte) e aplica o filtro determinístico da coluna
`sinal` sobre os critérios de leitura.
"""
from __future__ import annotations

import ast
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import codigo as _codigo
from .resultado import Apontamento

CRITERIOS_SEGURANCA: frozenset[str] = frozenset(
    {"X1", "X2", "X3", "X4", "X5", "X6", "X7", "X8", "X9", "X10", "D17", "G10", "G11"}
)
CRITERIOS_FUNCAO_INTEIRA: frozenset[str] = frozenset({"D4", "D3", "T5", "S12"})
ORIGENS_FUNCAO_INTEIRA: frozenset[str] = frozenset(
    {"C901", "PLR0912", "PLR0915", "PLR0911", "REPASSE", "PREPARACAO_LONGA", "BASH_SET_E"}
)
CRITERIOS_ARQUIVO_TOCADO: frozenset[str] = frozenset({"T11"})
CRITERIOS_ARQUIVO_NOVO: frozenset[str] = frozenset({"S14"})

_SLUG_SEGURANCA = "codigo-seguranca"
_SLUG_DESENHO = "desenho-do-componente"
_MARCA_CANDIDATA = "candidata, confirme lendo"
_SINAIS_VAZIOS = frozenset({"", "-", "—", "–", "nenhum", "n/a", "nao", "não"})
_PREFIXOS_SINAL_SEMPRE = ("sempre", "toda mudanca", "todo arquivo")

_RE_HUNK = re.compile(r"^@@\s+-\d+(?:,\d+)?\s+\+(\d+)(?:,(\d+))?\s+@@")
_RE_ORIGEM_DETECTOR = re.compile(r"\[([A-Za-z0-9_]+):")
_RE_LEITURA_COM_NOME = re.compile(r"^`?\s*leitura\s+([A-Z][A-Z_]+)\b", re.IGNORECASE)
_RE_FN_SHELL = re.compile(r"^\s*(?:function\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*(?:\(\s*\))?\s*\{")
_RE_TOKEN_ALFANUM = re.compile(r"^[A-Za-z0-9_]+$")
_RE_CRASE = re.compile(r"`([^`]+)`")
_RE_PARENTESES = re.compile(r"\([^)]*\)")


@dataclass(frozen=True, slots=True)
class FaixaFuncao:
    """Intervalo inclusivo de linhas de uma função em Python ou shell."""

    nome: str
    inicio: int
    fim: int


@dataclass(frozen=True, slots=True)
class DiffCodigo:
    """Resumo estruturado das linhas e trechos alterados num `git diff -U0`."""

    arquivos: tuple[Path, ...]
    arquivos_novos: frozenset[str]
    linhas_por_arquivo: Mapping[str, frozenset[int]]
    trechos_por_arquivo: Mapping[str, tuple[tuple[int, str], ...]]
    tem_base: bool = True


@dataclass(frozen=True, slots=True)
class ResultadoRecorte:
    """Saída do recorte sobre apontamentos mecânicos de código."""

    apontamentos: tuple[Apontamento, ...]
    avisos_antigos_fora: int


def _normalizar_ascii(texto: str) -> str:
    nfd = unicodedata.normalize("NFD", texto.strip().lower())
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


def _limpar_caminho_git(bruto: str) -> str:
    caminho = bruto.strip()
    if caminho.startswith('"') and caminho.endswith('"'):
        caminho = caminho[1:-1]
    if caminho.startswith("b/"):
        caminho = caminho[2:]
    return Path(caminho).as_posix()


def parsear_diff_u0(texto_diff: str, raiz: Path) -> DiffCodigo:
    """Extrai arquivos tocados, novos, linhas alteradas e trechos `+` de `git diff -U0`."""
    raiz_res = raiz.resolve()
    linhas_map: dict[str, set[int]] = {}
    trechos_map: dict[str, list[tuple[int, str]]] = {}
    novos: set[str] = set()
    ordem_arquivos: list[str] = []

    rel_atual: str | None = None
    origem_nula = False
    linha_cursor = 0
    em_hunk = False

    for linha in texto_diff.splitlines():
        if linha.startswith("diff --git "):
            rel_atual = None
            origem_nula = False
            em_hunk = False
            continue
        if linha.startswith("--- "):
            origem_nula = linha[4:].strip() == "/dev/null"
            continue
        if linha.startswith("+++ "):
            alvo = linha[4:].strip()
            if alvo == "/dev/null":
                rel_atual = None
                em_hunk = False
                continue
            rel_atual = _limpar_caminho_git(alvo)
            if rel_atual not in linhas_map:
                linhas_map[rel_atual] = set()
                trechos_map[rel_atual] = []
                ordem_arquivos.append(rel_atual)
            if origem_nula:
                novos.add(rel_atual)
            em_hunk = False
            continue
        if rel_atual is None:
            continue
        m_hunk = _RE_HUNK.match(linha)
        if m_hunk:
            b_ini = int(m_hunk.group(1))
            b_qtd = 1 if m_hunk.group(2) is None else int(m_hunk.group(2))
            if b_qtd > 0:
                linhas_map[rel_atual].update(range(b_ini, b_ini + b_qtd))
            else:
                linhas_map[rel_atual].add(max(1, b_ini))
            linha_cursor = b_ini
            em_hunk = True
            continue
        if em_hunk and linha.startswith("+") and not linha.startswith("+++"):
            trechos_map[rel_atual].append((linha_cursor, linha[1:]))
            linha_cursor += 1

    arquivos_existentes = tuple(
        raiz_res / rel for rel in ordem_arquivos if (raiz_res / rel).is_file()
    )
    return DiffCodigo(
        arquivos=arquivos_existentes,
        arquivos_novos=frozenset(novos),
        linhas_por_arquivo={k: frozenset(v) for k, v in linhas_map.items()},
        trechos_por_arquivo={k: tuple(v) for k, v in trechos_map.items()},
        tem_base=True,
    )


def _extrair_funcoes_python(texto: str) -> tuple[FaixaFuncao, ...]:
    try:
        arvore = ast.parse(texto)
    except (SyntaxError, ValueError):
        return ()

    faixas: list[FaixaFuncao] = []

    def _visitar(no: ast.AST, prefixo: tuple[str, ...]) -> None:
        for filho in ast.iter_child_nodes(no):
            if isinstance(filho, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nome_comp = ".".join((*prefixo, filho.name))
                inicio = min([filho.lineno, *(d.lineno for d in filho.decorator_list)])
                fim = filho.end_lineno or filho.lineno
                faixas.append(FaixaFuncao(nome=nome_comp, inicio=inicio, fim=fim))
                _visitar(filho, (*prefixo, filho.name))
            elif isinstance(filho, ast.ClassDef):
                _visitar(filho, (*prefixo, filho.name))
            else:
                _visitar(filho, prefixo)

    _visitar(arvore, ())
    return tuple(faixas)


def _contar_chaves_shell(linha: str) -> tuple[int, int]:
    sem_coment = linha.split("#", 1)[0]
    return sem_coment.count("{"), sem_coment.count("}")


def _extrair_funcoes_shell(texto: str) -> tuple[FaixaFuncao, ...]:
    faixas: list[FaixaFuncao] = []
    pilha: list[tuple[str, int, int]] = []
    for num, linha in enumerate(texto.splitlines(), 1):
        if not pilha:
            m = _RE_FN_SHELL.match(linha)
            if m:
                abre, fecha = _contar_chaves_shell(linha)
                saldo = abre - fecha
                if saldo <= 0:
                    faixas.append(FaixaFuncao(nome=m.group(1), inicio=num, fim=num))
                else:
                    pilha.append((m.group(1), num, saldo))
            continue
        nome_fn, ini_fn, saldo_ant = pilha[-1]
        abre, fecha = _contar_chaves_shell(linha)
        saldo = saldo_ant + abre - fecha
        if saldo <= 0:
            faixas.append(FaixaFuncao(nome=nome_fn, inicio=ini_fn, fim=num))
            pilha.pop()
        else:
            pilha[-1] = (nome_fn, ini_fn, saldo)
    return tuple(faixas)


def extrair_funcoes(caminho: Path, lingua: str | None = None) -> tuple[FaixaFuncao, ...]:
    """Extrai faixas de funções de um arquivo Python ou shell."""
    ling = lingua if lingua is not None else _codigo.linguagem(caminho)
    if ling not in ("python", "shell"):
        return ()
    try:
        texto = caminho.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ()
    if ling == "python":
        return _extrair_funcoes_python(texto)
    return _extrair_funcoes_shell(texto)


def funcao_da_linha(funcoes: Sequence[FaixaFuncao], linha: int) -> FaixaFuncao | None:
    """Devolve a função mais interna que contém `linha`, ou None."""
    candidatas = [f for f in funcoes if f.inicio <= linha <= f.fim]
    if not candidatas:
        return None
    return min(candidatas, key=lambda f: (f.fim - f.inicio, f.inicio))


def _origem_detector(exigencia: str) -> str:
    m = _RE_ORIGEM_DETECTOR.search(exigencia)
    return m.group(1) if m else ""


def _bloco_apontamento(ap: Apontamento, slug_regua: str) -> str:
    if slug_regua == _SLUG_DESENHO:
        return "refinamento"
    if ap.severidade.strip().lower() == "bloqueante":
        return "corrija"
    if _MARCA_CANDIDATA in ap.o_que_fere:
        return "leia"
    return "corrija"


def _eh_criterio_seguranca(ap: Apontamento, slug_regua: str) -> bool:
    cid = (ap.id or "").strip()
    return slug_regua == _SLUG_SEGURANCA or cid in CRITERIOS_SEGURANCA


def _eh_criterio_funcao_inteira(ap: Apontamento) -> bool:
    cid = (ap.id or "").strip()
    if cid in CRITERIOS_FUNCAO_INTEIRA:
        return True
    return _origem_detector(ap.o_que_fere) in ORIGENS_FUNCAO_INTEIRA


def _deduplicar_por_funcao(
    apontamentos: Sequence[Apontamento],
    mapa_funcoes: Mapping[str, tuple[FaixaFuncao, ...]],
) -> tuple[Apontamento, ...]:
    grupos_fn: dict[tuple[str, str, str, str], list[Apontamento]] = {}
    ordem_chaves: list[tuple[str, Any]] = []
    vistos_modulo: set[tuple[str, int, str, str, str]] = set()
    modulo_itens: dict[tuple[str, int, str, str, str], Apontamento] = {}

    for ap in apontamentos:
        fn = funcao_da_linha(mapa_funcoes.get(ap.arquivo, ()), ap.linha)
        if fn is not None:
            chave_fn = (ap.arquivo, fn.nome, ap.id or "", ap.bloco)
            if chave_fn not in grupos_fn:
                grupos_fn[chave_fn] = []
                ordem_chaves.append(("fn", chave_fn))
            grupos_fn[chave_fn].append(ap)
        else:
            chave_mod = (ap.arquivo, ap.linha, ap.id or "", ap.o_que_fere, ap.bloco)
            if chave_mod not in vistos_modulo:
                vistos_modulo.add(chave_mod)
                modulo_itens[chave_mod] = ap
                ordem_chaves.append(("mod", chave_mod))

    saida: list[Apontamento] = []
    for tipo, chave in ordem_chaves:
        if tipo == "mod":
            saida.append(modulo_itens[chave])
            continue
        grupo = sorted(grupos_fn[chave], key=lambda item: item.linha)
        primeiro = grupo[0]
        extras = len(grupo) - 1
        sev = (
            "bloqueante"
            if any(item.severidade.strip().lower() == "bloqueante" for item in grupo)
            else primeiro.severidade
        )
        exig = f"{primeiro.o_que_fere} (+{extras} na mesma função)" if extras > 0 else primeiro.o_que_fere
        saida.append(
            Apontamento(
                arquivo=primeiro.arquivo,
                linha=primeiro.linha,
                o_que_fere=exig,
                cura=primeiro.cura,
                severidade=sev,
                id=primeiro.id,
                na_catraca=primeiro.na_catraca,
                bloco=primeiro.bloco,
            )
        )
    return tuple(sorted(saida, key=lambda a: (a.arquivo, a.linha, a.id or "")))


def _esta_no_recorte(
    ap: Apontamento,
    diff: DiffCodigo,
    funcoes_arq: tuple[FaixaFuncao, ...],
) -> bool:
    cid = (ap.id or "").strip()
    if cid in CRITERIOS_ARQUIVO_NOVO:
        return ap.arquivo in diff.arquivos_novos
    if cid in CRITERIOS_ARQUIVO_TOCADO or ap.severidade.strip().lower() == "bloqueante":
        return True
    linhas_mud = diff.linhas_por_arquivo.get(ap.arquivo, frozenset())
    if not linhas_mud:
        return False
    if _eh_criterio_funcao_inteira(ap):
        fn = funcao_da_linha(funcoes_arq, ap.linha)
        if fn is None:
            return ap.linha in linhas_mud
        return any(fn.inicio <= ln <= fn.fim for ln in linhas_mud)
    return ap.linha in linhas_mud


def classificar_e_recortar_apontamentos(
    apontamentos: Sequence[Apontamento],
    slug_por_item: Mapping[str, str],
    raiz: Path,
    diff: DiffCodigo | None,
) -> ResultadoRecorte:
    """Recorta apontamentos pelo diff, separa blocos e deduplica repetições na mesma função."""
    raiz_res = raiz.resolve()
    mapa_funcoes: dict[str, tuple[FaixaFuncao, ...]] = {}

    def _funcoes(rel: str) -> tuple[FaixaFuncao, ...]:
        if rel not in mapa_funcoes:
            mapa_funcoes[rel] = extrair_funcoes(raiz_res / rel)
        return mapa_funcoes[rel]

    mantidos: list[Apontamento] = []
    avisos_antigos_fora = 0

    for ap in apontamentos:
        cid = (ap.id or "").strip()
        slug_regua = slug_por_item.get(cid, "")
        bloco = ap.bloco or _bloco_apontamento(ap, slug_regua)
        funcoes_arq = _funcoes(ap.arquivo)

        if diff is not None and diff.tem_base:
            if not _esta_no_recorte(ap, diff, funcoes_arq):
                if _eh_criterio_seguranca(ap, slug_regua):
                    mantidos.append(
                        Apontamento(
                            arquivo=ap.arquivo,
                            linha=ap.linha,
                            o_que_fere=f"{ap.o_que_fere} (aviso antigo · segurança)",
                            cura=ap.cura,
                            severidade=ap.severidade,
                            id=ap.id,
                            na_catraca=ap.na_catraca,
                            bloco=bloco,
                        )
                    )
                else:
                    avisos_antigos_fora += 1
                continue

        mantidos.append(
            Apontamento(
                arquivo=ap.arquivo,
                linha=ap.linha,
                o_que_fere=ap.o_que_fere,
                cura=ap.cura,
                severidade=ap.severidade,
                id=ap.id,
                na_catraca=ap.na_catraca,
                bloco=bloco,
            )
        )

    deduplicados = _deduplicar_por_funcao(mantidos, mapa_funcoes)
    return ResultadoRecorte(apontamentos=deduplicados, avisos_antigos_fora=avisos_antigos_fora)


def _extrair_padroes_sinal(sinal_raw: str) -> tuple[str, ...]:
    com_crase = [p.strip() for p in _RE_CRASE.findall(sinal_raw) if p.strip()]
    if com_crase:
        return tuple(dict.fromkeys(com_crase))
    limpo = _RE_PARENTESES.sub("", sinal_raw)
    partes = re.split(r"[,;]", limpo)
    return tuple(dict.fromkeys(p.strip() for p in partes if p.strip()))


def _compilar_padrao_sinal(padrao: str) -> re.Pattern[str]:
    escapado = re.escape(padrao)
    if _RE_TOKEN_ALFANUM.fullmatch(padrao):
        return re.compile(rf"\b{escapado}\b", re.IGNORECASE)
    return re.compile(escapado, re.IGNORECASE)


def _trechos_para_sinal(
    raiz: Path,
    diff: DiffCodigo | None,
    arquivos_escopo: Sequence[Path],
) -> list[tuple[str, tuple[tuple[int, str], ...]]]:
    raiz_res = raiz.resolve()
    if diff is not None and diff.tem_base:
        saida: list[tuple[str, tuple[tuple[int, str], ...]]] = []
        for arq in diff.arquivos:
            rel = arq.resolve().relative_to(raiz_res).as_posix()
            saida.append((rel, diff.trechos_por_arquivo.get(rel, ())))
        return saida
    saida_esc: list[tuple[str, tuple[tuple[int, str], ...]]] = []
    for arq in arquivos_escopo:
        try:
            rel = arq.resolve().relative_to(raiz_res).as_posix()
            linhas = arq.read_text(encoding="utf-8", errors="replace").splitlines()
        except (OSError, ValueError):
            continue
        saida_esc.append((rel, tuple((i, ln) for i, ln in enumerate(linhas, 1))))
    return saida_esc


def _casar_sinal_no_arquivo(
    rel: str,
    trechos: tuple[tuple[int, str], ...],
    compilados: Sequence[tuple[str, re.Pattern[str]]],
) -> tuple[int, str] | None:
    for padrao, regex in compilados:
        if regex.search(rel):
            linha_ref = trechos[0][0] if trechos else 1
            return linha_ref, padrao
    for num_linha, texto_linha in trechos:
        for padrao, regex in compilados:
            if regex.search(texto_linha):
                return num_linha, padrao
    return None


def avaliar_sinais_leitura(
    itens_leitura: Sequence[Mapping[str, Any]],
    raiz: Path,
    diff: DiffCodigo | None,
    arquivos_escopo: Sequence[Path],
) -> tuple[list[Apontamento], list[tuple[str, str]]]:
    """Aplica o filtro determinístico da coluna `sinal` e devolve `(apontamentos_leia, nao_conferidos)`."""
    alvos_texto = _trechos_para_sinal(raiz, diff, arquivos_escopo)
    apontamentos: list[Apontamento] = []
    nao_conferidos: list[tuple[str, str]] = []
    vistos_leia: set[tuple[str, str]] = set()
    vistos_nc: set[str] = set()

    for item in itens_leitura:
        cid = str(item.get("id") or "").strip()
        if not cid:
            continue
        slug_regua = str(item.get("_regua_slug") or "").strip()
        if slug_regua == _SLUG_DESENHO:
            if cid not in vistos_nc:
                vistos_nc.add(cid)
                nao_conferidos.append((cid, "leitura de desenho (confere-se no plano do refinamento)"))
            continue

        sinal_raw = str(item.get("sinal") or "").strip()
        sinal_norm = _normalizar_ascii(sinal_raw)
        if sinal_norm in _SINAIS_VAZIOS:
            if cid not in vistos_nc:
                vistos_nc.add(cid)
                det = str(item.get("detector") or "").strip()
                motivo = (
                    "leitura assistida fora do modo determinístico"
                    if _RE_LEITURA_COM_NOME.match(det)
                    else "sem detector mecânico nem sinal de filtro"
                )
                nao_conferidos.append((cid, motivo))
            continue

        o_que_fere = str(item.get("o_que_fere") or cid).strip()
        cura = str(item.get("cura") or "confira lendo o trecho alterado").strip()

        if any(sinal_norm.startswith(pref) for pref in _PREFIXOS_SINAL_SEMPRE):
            if alvos_texto:
                rel0, trechos0 = alvos_texto[0]
                linha0 = trechos0[0][0] if trechos0 else 1
                chave_v = (rel0, cid)
                if chave_v not in vistos_leia:
                    vistos_leia.add(chave_v)
                    apontamentos.append(
                        Apontamento(
                            arquivo=rel0,
                            linha=linha0,
                            o_que_fere=f"{cid} {o_que_fere} [sinal: sempre]",
                            cura=cura,
                            severidade="aviso",
                            id=cid,
                            bloco="leia",
                        )
                    )
            continue

        padroes = _extrair_padroes_sinal(sinal_raw)
        if not padroes:
            if cid not in vistos_nc:
                vistos_nc.add(cid)
                nao_conferidos.append((cid, "sinal sem padrão legível"))
            continue

        compilados = [(p, _compilar_padrao_sinal(p)) for p in padroes]
        for rel, trechos in alvos_texto:
            casou = _casar_sinal_no_arquivo(rel, trechos, compilados)
            if casou is None:
                continue
            linha_hit, padrao_hit = casou
            chave_v = (rel, cid)
            if chave_v in vistos_leia:
                continue
            vistos_leia.add(chave_v)
            apontamentos.append(
                Apontamento(
                    arquivo=rel,
                    linha=linha_hit,
                    o_que_fere=f"{cid} {o_que_fere} [sinal: {padrao_hit}]",
                    cura=cura,
                    severidade="aviso",
                    id=cid,
                    bloco="leia",
                )
            )

    return apontamentos, nao_conferidos
