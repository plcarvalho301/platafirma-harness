"""lista — resolução de gabaritos da Olaria sem subprocesso legado e leitura única de catraca.

Lê fichas de gabarito via leitor único (`cliente_io.retrato.Retrato`), preservando o gancho
explícito `PF_LINT_ACERVO` apenas para fixtures de teste. Compartilha a leitura da seção
`## Cláusula da catraca` com `esteira.py`.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Collection, Mapping
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

_LIB_DIR = str(Path(__file__).resolve().parents[2] / "lib")
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

ESPECIE = "lista-de-verificacao"
ESPECIES_PADRAO = ("gabarito", "lista-de-verificacao")
_TIMEOUT_FIXTURE_S = 30

# nome da coluna no cabeçalho da tabela (normalizado) -> campo do item
COLUNAS = {
    "#": "id",
    "id": "id",
    "alvo": "alvo",
    "antipadrao": "o_que_fere",
    "o que fere": "o_que_fere",
    "o que confere": "o_que_fere",
    "criterio": "o_que_fere",
    "lei da casa": "fonte",
    "deriva de": "fonte",
    "fonte": "fonte",
    "detector": "detector",
    "sinal": "sinal",
    "sinais": "sinal",
    "classe": "severidade",
    "severidade": "severidade",
    "cura": "cura",
}

_ACENTOS = str.maketrans("áàâãéêíóôõúçÁÀÂÃÉÊÍÓÔÕÚÇ", "aaaaeeioooucAAAAEEIOOOUC")
_RE_SECAO_CATRACA = re.compile(
    r"^##\s+Cl[aá]usula\s+da\s+catraca\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_RE_PROXIMA_SECAO = re.compile(r"^##\s+", re.MULTILINE)
_RE_ITEM_ID = re.compile(r"\b([A-Z]{2,}\d+)\b")
_RE_DATA_ISO = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_RE_ESCOPO = re.compile(r"^\s*-\s*\*\*Escopo:\*\*\s*(.+)$", re.IGNORECASE)
_RE_MARCA = re.compile(r"^\s*-\s*\*\*Marca\s+no\s+veredito[^:]*:\*\*\s*(.+)$", re.IGNORECASE)
_EXIT_FIXTURE_INDISPONIVEL = frozenset({3, 5})
_MAX_TENTATIVAS_RETRATO = 3
_ESPERAS_RETRATO_S = (0.15, 0.35)
_SAIDA_DEPENDENCIA = 3
_CODIGOS_RETRATO_TRANSITORIOS = frozenset(
    {"banco-indisponivel", "conexoes-esgotadas", "morada-sem-resposta"}
)


class ListaNaoEncontrada(Exception):
    def __init__(self, chave: str, msg: str = "") -> None:
        super().__init__(msg or f"lista de verificacao '{chave}' nao encontrada no acervo")
        self.chave = chave


class ErroLeituraLista(Exception):
    """Falha de transporte ou ficha ilegível ao ler um gabarito da casa."""


def _norm(s: str) -> str:
    return s.strip().strip("*`").translate(_ACENTOS).lower()


def _celulas(linha: str) -> List[str]:
    corpo = linha.strip()
    if corpo.startswith("|"):
        corpo = corpo[1:]
    if corpo.endswith("|"):
        corpo = corpo[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", corpo)]


def _separador(linha: str) -> bool:
    return bool(re.fullmatch(r"\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?", linha.strip()))


def ler_clausula_catraca(
    texto: str,
    ids_tabela: Collection[str] | None = None,
) -> dict[str, Any] | None:
    """Lê `## Cláusula da catraca` em formato estruturado (`Escopo:`/`Marca`) ou por crases.

    Função única compartilhada por `lista.py` e `esteira.py`. Devolve `None` quando a seção
    não existe no documento; quando existe, devolve `{presente, itens, data_fim, valida, motivo_erro}`.
    """
    match = _RE_SECAO_CATRACA.search(texto)
    if not match:
        return None
    resto = texto[match.end() :]
    proxima = _RE_PROXIMA_SECAO.search(resto)
    secao = resto[: proxima.start()] if proxima else resto

    itens_escopo: list[str] = []
    data_marca: str | None = None
    data_invalida = ""
    tem_escopo = False
    tem_marca = False

    for linha in secao.splitlines():
        m_escopo = _RE_ESCOPO.match(linha)
        if m_escopo:
            tem_escopo = True
            primeira_frase = re.split(r"\.(?:\s|$)", m_escopo.group(1), maxsplit=1)[0]
            itens_escopo = list(dict.fromkeys(_RE_ITEM_ID.findall(primeira_frase)))
            continue
        m_marca = _RE_MARCA.match(linha)
        if m_marca:
            tem_marca = True
            m_data = _RE_DATA_ISO.search(m_marca.group(1))
            if m_data:
                cand = m_data.group(1)
                try:
                    date.fromisoformat(cand)
                    data_marca = cand
                except ValueError:
                    data_invalida = cand

    if tem_escopo or tem_marca:
        itens_finais = itens_escopo
        data_fim = data_marca
    else:
        ids_validos = {str(x).strip() for x in (ids_tabela or ()) if str(x).strip()}
        crases = re.findall(r"`([^`]+)`", secao)
        if ids_validos:
            itens_finais = list(dict.fromkeys(tok.strip() for tok in crases if tok.strip() in ids_validos))
        else:
            itens_finais = list(dict.fromkeys(tok.strip() for tok in crases if tok.strip()))
        data_fim = None
        m_data = _RE_DATA_ISO.search(secao)
        if m_data:
            cand = m_data.group(1)
            try:
                date.fromisoformat(cand)
                data_fim = cand
            except ValueError:
                data_invalida = cand

    motivo_erro = ""
    if data_invalida:
        motivo_erro = f"data ISO inválida na cláusula da catraca: {data_invalida}"
    elif not itens_finais:
        motivo_erro = "seção Cláusula da catraca sem IDs de item na linha Escopo"
    elif data_fim is None:
        motivo_erro = "seção Cláusula da catraca sem data ISO (AAAA-MM-DD) na linha Marca no veredito"

    return {
        "presente": True,
        "itens": itens_finais,
        "data_fim": data_fim,
        "valida": bool(itens_finais and data_fim and not data_invalida),
        "motivo_erro": motivo_erro,
    }


def parse_lista(texto: str) -> Dict[str, Any]:
    """Lê um gabarito em markdown (tabular ou narrativo) preservando versão, itens e catraca."""
    linhas = texto.splitlines()
    situacao = ""
    if linhas and " — " in linhas[0] and not linhas[0].startswith("#"):
        situacao = linhas[0]
        linhas = linhas[1:]

    titulo = ""
    metadados: Dict[str, str] = {}
    for ln in linhas:
        if not titulo and ln.startswith("# "):
            titulo = ln[2:].strip()
            continue
        m = re.match(r"^([A-ZÀ-Ú][\wÀ-ú ]{0,30}):\s+(.+)$", ln)
        if m and titulo and not ln.startswith("|"):
            metadados.setdefault(_norm(m.group(1)), m.group(2).strip())
        if ln.startswith("## "):
            break

    rev: Optional[int] = None
    if "rev" in metadados:
        m = re.search(r"\d+", metadados["rev"])
        rev = int(m.group()) if m else None

    itens: List[Dict[str, str]] = []
    i = 0
    while i < len(linhas) - 1:
        cab, sep = linhas[i], linhas[i + 1]
        if cab.strip().startswith("|") and _separador(sep):
            campos = [COLUNAS.get(_norm(c)) for c in _celulas(cab)]
            if "detector" in campos or "severidade" in campos:
                j = i + 2
                while j < len(linhas) and linhas[j].strip().startswith("|"):
                    item: dict[str, str] = {}
                    for campo, valor in zip(campos, _celulas(linhas[j])):
                        if campo and valor:
                            item[campo] = valor
                    if "severidade" in item:
                        item["severidade"] = _norm(item["severidade"])
                    if item:
                        itens.append(item)
                    j += 1
                i = j
                continue
        i += 1

    ids_tabela = {item["id"].strip() for item in itens if item.get("id")}
    catraca = ler_clausula_catraca(texto, ids_tabela=ids_tabela)

    return {
        "titulo": titulo,
        "rev": rev,
        "metadados": metadados,
        "situacao": situacao,
        "itens": itens,
        "catraca": catraca,
        "corpo": texto,
    }


def _extrair_versao_ficha(ficha: Mapping[str, Any], lista: Mapping[str, Any]) -> int | str | None:
    if lista.get("rev") is not None:
        return lista["rev"]
    dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else {}
    for campo in ("versao", "rev"):
        val = dados.get(campo) or ficha.get(campo)
        if isinstance(val, int):
            return val
        if isinstance(val, str) and val.strip():
            m = re.search(r"\d+", val)
            return int(m.group()) if m else val.strip()
    return None


def _ler_corpo_ficha_casa(retrato: Any, f: Any, ficha: Mapping[str, Any]) -> str:
    from busca.catalogo_db import resolver as resolver_alvo_casa
    from verificador.conteudos import (
        _achar_documento_ficha_na_casa,
        _ler_texto_release_casa,
        _raiz_release_platafirma,
    )

    alvo = resolver_alvo_casa(retrato, f, _raiz_release_platafirma())
    if alvo.caminho is not None and alvo.caminho.is_file():
        return alvo.caminho.read_text(encoding="utf-8", errors="replace")
    if alvo.documento:
        _, texto = _ler_texto_release_casa(alvo.documento)
        if texto:
            return texto
    slug = f.chave.split(":", 1)[1] if ":" in f.chave else f.chave
    doc = _achar_documento_ficha_na_casa(f.classe, slug, ficha)
    if doc:
        _, texto = _ler_texto_release_casa(doc)
        if texto:
            return texto
    return ""


def _eh_falha_transitoria_retrato(exc: Exception) -> bool:
    if isinstance(exc, OSError):
        return True
    return (
        getattr(exc, "saida", None) == _SAIDA_DEPENDENCIA
        and getattr(exc, "codigo", "") in _CODIGOS_RETRATO_TRANSITORIOS
    )


def _ler_lista_no_retrato(
    retrato: Any,
    chave: str,
    especies: tuple[str, ...],
    ficha_da_chave: Any,
    sql_ficha_inteira: str,
) -> Optional[Dict[str, Any]]:
    for especie in especies:
        chave_ficha = chave if ":" in chave else f"{especie}:{chave}"
        f = ficha_da_chave(retrato, chave_ficha)
        if f is None:
            continue
        linhas = retrato.consultar(sql_ficha_inteira, f.uuid)
        if not linhas or not isinstance(linhas[0].get("ficha"), Mapping):
            raise ErroLeituraLista(f"ficha '{chave_ficha}' ilegível no fichário")
        ficha = linhas[0]["ficha"]
        dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else {}
        estado = str(dados.get("estado") or ficha.get("estado") or "").strip().lower()
        if estado == "retirada":
            continue
        corpo = str(
            dados.get("corpo")
            or dados.get("conteudo")
            or dados.get("texto")
            or ficha.get("corpo")
            or ""
        )
        if not corpo.strip():
            corpo = _ler_corpo_ficha_casa(retrato, f, ficha)
        if not corpo.strip():
            raise ErroLeituraLista(f"ficha '{chave_ficha}' sem corpo legível no fichário")
        lista = parse_lista(corpo)
        if "retirada" in lista["situacao"].split(" — ")[0]:
            continue
        lista["id"] = chave
        lista["rev"] = _extrair_versao_ficha(ficha, lista)
        return lista
    return None


def _resolver_via_retrato(chave: str, especies: tuple[str, ...]) -> Optional[Dict[str, Any]]:
    from busca.catalogo_db import SQL_FICHA_INTEIRA, ficha_da_chave
    from cliente_io.recusa import Recusa
    from cliente_io.retrato import Retrato

    for tentativa in range(_MAX_TENTATIVAS_RETRATO):
        try:
            with Retrato() as retrato:
                return _ler_lista_no_retrato(
                    retrato, chave, especies, ficha_da_chave, SQL_FICHA_INTEIRA
                )
        except ErroLeituraLista:
            raise
        except (Recusa, OSError) as exc:
            if tentativa + 1 < _MAX_TENTATIVAS_RETRATO and _eh_falha_transitoria_retrato(exc):
                time.sleep(_ESPERAS_RETRATO_S[min(tentativa, len(_ESPERAS_RETRATO_S) - 1)])
                continue
            raise ErroLeituraLista(
                f"transporte do fichário indisponível ao ler '{chave}': {exc}"
            ) from exc
    return None


def _resolver_via_fixture(chave: str, especie: str, cmd: str) -> Optional[Dict[str, Any]]:
    try:
        proc = subprocess.run(
            [cmd, "ler", "casa", especie, chave],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_FIXTURE_S,
            check=False,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        raise ErroLeituraLista(f"fixture PF_LINT_ACERVO falhou ao ler '{chave}': {exc}") from exc
    if proc.returncode in _EXIT_FIXTURE_INDISPONIVEL:
        detalhe = proc.stderr.strip() or f"saída {proc.returncode}"
        raise ErroLeituraLista(f"acervo indisponível ao consultar '{chave}': {detalhe}")
    saida = proc.stdout.strip()
    if proc.returncode != 0 or not saida:
        return None

    if saida.startswith("{"):
        try:
            dado = json.loads(saida)
        except json.JSONDecodeError as exc:
            raise ErroLeituraLista(f"JSON inválido na régua '{chave}': {exc}") from exc
        if not isinstance(dado, dict):
            raise ErroLeituraLista(f"régua '{chave}' fora de objeto JSON")
        dado.setdefault("id", chave)
        return dado

    lista = parse_lista(saida)
    if "retirada" in lista["situacao"].split(" — ")[0]:
        return None
    lista["id"] = chave
    return lista


def resolver_lista(chave: str, especies: tuple[str, ...] = ESPECIES_PADRAO) -> Optional[Dict[str, Any]]:
    """Obtém a régua `chave` da Olaria sem subprocesso legado (ou via `PF_LINT_ACERVO` em fixture)."""
    if not chave:
        return None
    fixture = (os.environ.get("PF_LINT_ACERVO") or "").strip()
    if fixture:
        for especie in especies:
            lista = _resolver_via_fixture(chave, especie, fixture)
            if lista is not None:
                return lista
        return None
    return _resolver_via_retrato(chave, especies)
