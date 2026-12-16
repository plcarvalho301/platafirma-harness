"""lista_portao — verificação de listas de portão (`VERDES`) contra o gabarito da casa.

A régua é `gabarito:linha-de-lista-de-portao` (com fallback para a chave legada
`checklist-testes` em fixtures antigas): ela define, por critério, o antipadrão, a
severidade e a cura. Aqui mora o detector de cada critério (T1 a T5). Critério novo
na lista sem detector aqui sai listado como «sem detector», nunca calado.

O que se lê é a lista de portão (`VERDES`) de cada subárvore de teste do repositório,
pela mesma gramática do `teste rodar`:
`<arquivo> | <globs do raio> | degrau: imagem|rodada | regressivo #<n> | quarentena #<débito> | preparo`.
A consulta ao balde `debito-tecnico` (T4 e T5) passa exclusivamente pelo verbo `fila`
em JSON (`fila ler balde` e `fila listar balde`), reconhecendo chaves anuais
(`AAAA.NNNN.dt`) e números legados (inclusive apelidos remapeados no serviço de eventos).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from functools import cache
from pathlib import Path
from typing import Any

from .lista import resolver_lista
from .resultado import Apontamento

CHAVE_LISTA = "linha-de-lista-de-portao"
_CHAVE_LISTA_LEGADA = "checklist-testes"
BALDE_DEBITO_TECNICO = "debito-tecnico"

# demanda: a prova de tela, que não roda no portão nem na rodada, só sob pedido expresso
DEGRAUS = ("pequeno", "imagem", "rodada", "demanda")
PASTAS_FORA = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist"}

NOMEADO = re.compile(r"^([a-z][a-z-]*):")
_RE_CHAVE_ANUAL = re.compile(r"#?(\d{4}\.\d+\.[a-z0-9-]+)", re.IGNORECASE)
_RE_NUMERO_LEGADO = re.compile(r"#(\d+)\b")
_RE_CHAVE_SEQUENCIAL = re.compile(r"^\d{4}\.(\d+)\.[a-z0-9-]+$", re.IGNORECASE)

# Balde de entregas pequenas: a linha aberta com mais de 30 dias entra na pauta da revisão.
# A quarentena dura até o débito encerrar, então débito vencido é quarentena velha.
PRAZO_DEBITO_DIAS = 30
_TIMEOUT_FILA_S = 60
_SAIDA_ITEM_AUSENTE = 1
_EXIT_SEM_LISTA = 5
_TAMANHO_DATA_ISO = 10
_ESTADOS_ABERTOS = frozenset({"aberta"})


class Linha:
    """Uma linha da lista de portão, lida pela gramática do `teste`."""

    __slots__ = ("lista", "arquivo", "n", "degrau", "regressivo", "quarentena", "preparo", "globs", "erros")

    def __init__(self, arquivo: str, n: int) -> None:
        self.lista = ""
        self.arquivo = arquivo
        self.n = n
        self.degrau = ""
        self.regressivo = False
        self.quarentena = ""
        self.preparo = False
        self.globs: list[str] = []
        self.erros: list[str] = []


@dataclass(frozen=True, slots=True)
class _ItemBalde:
    chave: str
    estado: str
    idade_dias: int | None


def ler_linha(texto: str, n: int = 1) -> Linha | None:
    """A linha da lista, ou None se é comentário ou vazia. Espelha `campos_da_linha` do bin/teste."""
    if not texto.strip() or texto.lstrip().startswith("#"):
        return None
    arquivo, barra, resto = texto.partition("|")
    linha = Linha(arquivo.strip(), n)
    if not barra:
        return linha
    for campo_bruto in resto.split("|"):
        campo = campo_bruto.strip()
        if not campo:
            continue
        nomeado = NOMEADO.match(campo)
        if campo.startswith("degrau:"):
            valor = campo[len("degrau:") :].strip()
            if valor in DEGRAUS:
                linha.degrau = valor
            else:
                linha.erros.append(f"degrau: com valor '{valor}' (pequeno, imagem, rodada ou demanda)")
        elif re.fullmatch(r"regressivo(\s.*)?", campo):
            linha.regressivo = True
        elif re.fullmatch(r"quarentena(\s.*)?", campo):
            linha.quarentena = campo
        elif re.fullmatch(r"preparo(\s.*)?", campo):
            linha.preparo = True
        elif nomeado:
            linha.erros.append(f"campo desconhecido '{nomeado.group(1)}:'")
        else:
            linha.globs.extend(campo.split())
    return linha


def listas_de_portao(raiz: Path, alvo: str | None = None) -> Iterator[Path]:
    """Cada arquivo `VERDES` do repositório, ou o que `alvo` aponta (arquivo ou pasta)."""
    base = (raiz / alvo) if alvo else raiz
    if base.is_file():
        yield base
        return
    for dirpath, dirs, nomes in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in PASTAS_FORA)
        if "VERDES" in nomes:
            yield Path(dirpath) / "VERDES"


def _linhas(raiz: Path, alvo: str | None) -> Iterator[Linha]:
    for lista in listas_de_portao(raiz, alvo):
        try:
            texto = lista.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        try:
            rel = str(lista.relative_to(raiz))
        except ValueError:
            rel = str(lista)
        for n, bruta in enumerate(texto.splitlines(), 1):
            linha = ler_linha(bruta, n)
            if linha is not None and linha.arquivo:
                linha.lista = rel
                yield linha


# ------------------------------------------------------------------ consulta ao balde via `fila`


def _resolver_binario_fila() -> str:
    env_bin = (os.environ.get("PF_FILA_BIN") or "").strip()
    if env_bin:
        return env_bin
    local_bin = Path(__file__).resolve().parents[1] / "fila"
    if local_bin.is_file():
        return str(local_bin)
    release_bin = Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current")) / "harness" / "bin" / "fila"
    if release_bin.is_file():
        return str(release_bin)
    return shutil.which("fila") or "fila"


def _rodar_fila(args: Sequence[str]) -> tuple[int, str] | None:
    """Executa `fila <args>` e devolve `(returncode, stdout)`, ou `None` em falha de processo."""
    fila_bin = _resolver_binario_fila()
    try:
        proc = subprocess.run(
            [fila_bin, *args],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_FILA_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.returncode, proc.stdout or ""


def _idade_em_dias(item: Mapping[str, Any], hoje: date | None = None) -> int | None:
    """Calcula idade em dias desde `medido_em` (com fallback para `admitido_em`)."""
    ref_hoje = hoje or datetime.now(timezone.utc).date()
    for campo in ("medido_em", "admitido_em"):
        bruto = item.get(campo)
        if not isinstance(bruto, str):
            continue
        trecho = bruto.strip()[:_TAMANHO_DATA_ISO]
        if not trecho:
            continue
        try:
            medida = date.fromisoformat(trecho)
        except ValueError:
            continue
        return max(0, (ref_hoje - medida).days)
    return None


def _item_de_dict(dado: Any, *, hoje: date | None = None) -> _ItemBalde | None:
    if not isinstance(dado, Mapping):
        return None
    chave = str(dado.get("chave") or "").strip().lower()
    estado = str(dado.get("estado") or "").strip().lower()
    if not chave or not estado:
        return None
    return _ItemBalde(chave=chave, estado=estado, idade_dias=_idade_em_dias(dado, hoje=hoje))


def _ler_item_por_chave(chave: str) -> tuple[str, _ItemBalde | None]:
    """Lê um item no balde via `fila ler balde` (ativa resolução de apelidos remapeados)."""
    res = _rodar_fila(("ler", "balde", BALDE_DEBITO_TECNICO, chave, "--json"))
    if res is None:
        return "indisponivel", None
    codigo, saida = res
    if codigo == _SAIDA_ITEM_AUSENTE:
        return "ausente", None
    if codigo != 0:
        return "indisponivel", None
    try:
        dado = json.loads(saida)
    except ValueError:
        return "indisponivel", None
    item = _item_de_dict(dado)
    if item is None:
        return "indisponivel", None
    return "ok", item


def _sequencial_da_chave(chave: str) -> int | None:
    achado = _RE_CHAVE_SEQUENCIAL.fullmatch(chave.strip())
    return int(achado.group(1)) if achado else None


@cache
def _indice_balde_por_numero() -> dict[int, _ItemBalde] | None:
    """Índice de apoio por número sequencial via `fila listar balde` quando o ano difere."""
    res = _rodar_fila(("listar", "balde", BALDE_DEBITO_TECNICO, "--situacao", "todas", "--json"))
    if res is None:
        return None
    codigo, saida = res
    if codigo != 0:
        return None
    try:
        dado = json.loads(saida)
    except ValueError:
        return None
    itens = dado.get("itens") if isinstance(dado, Mapping) else None
    if not isinstance(itens, list):
        return None
    indice: dict[int, _ItemBalde] = {}
    for bruto in itens:
        item = _item_de_dict(bruto)
        if item is None:
            continue
        numero = _sequencial_da_chave(item.chave)
        if numero is None:
            continue
        atual = indice.get(numero)
        if atual is None or (atual.estado not in _ESTADOS_ABERTOS and item.estado in _ESTADOS_ABERTOS):
            indice[numero] = item
    return indice


@cache
def _consultar_debito(ref: str) -> _ItemBalde | None:
    """Consulta o débito no balde `debito-tecnico`, aceitando chave anual e número legado."""
    if not ref.isdigit():
        status, item = _ler_item_por_chave(ref)
        return item if status == "ok" else None

    status, item = _ler_item_por_chave(ref)
    if status == "ok":
        return item
    if status == "indisponivel":
        return None

    ano = datetime.now(timezone.utc).year
    chave_ano = f"{ano}.{int(ref):04d}.dt"
    status, item = _ler_item_por_chave(chave_ano)
    if status == "ok":
        return item
    if status == "indisponivel":
        return None

    indice = _indice_balde_por_numero()
    return indice.get(int(ref)) if indice is not None else None


def _debito_da_quarentena(linha: Linha) -> str | None:
    """Extrai chave anual (`AAAA.NNNN.dt`) ou número legado (`#<n>`) do campo `quarentena`."""
    if not linha.quarentena:
        return None
    anual = _RE_CHAVE_ANUAL.search(linha.quarentena)
    if anual:
        return anual.group(1).lower()
    legado = _RE_NUMERO_LEGADO.search(linha.quarentena)
    if legado:
        return legado.group(1)
    return None


def _rotulo_debito(ref: str) -> str:
    return f"#{ref}" if ref.isdigit() else ref


# ------------------------------------------------------------------ detectores
# cada um recebe a linha e devolve o detalhe do que fere, ou None


def t1(linha: Linha) -> str | None:
    """campo que a gramática não lê"""
    return "; ".join(linha.erros) if linha.erros else None


def t2(linha: Linha) -> str | None:
    """regressivo fora do pequeno"""
    if linha.regressivo and linha.degrau in ("imagem", "rodada", "demanda"):
        return f"regressivo com degrau: {linha.degrau}"
    return None


def t3(linha: Linha) -> str | None:
    """quarentena sem débito"""
    if linha.quarentena and _debito_da_quarentena(linha) is None:
        return "quarentena sem #<débito>"
    return None


def t4(linha: Linha) -> str | None:
    """quarentena que sobreviveu ao débito"""
    ref = _debito_da_quarentena(linha)
    item = _consultar_debito(ref) if ref is not None else None
    if item is None:
        return None
    if item.estado not in _ESTADOS_ABERTOS:
        return f"o débito {_rotulo_debito(ref)} já saiu do balde e a linha segue em quarentena"
    return None


def t5(linha: Linha) -> str | None:
    """quarentena de débito vencido"""
    ref = _debito_da_quarentena(linha)
    item = _consultar_debito(ref) if ref is not None else None
    if item is None or item.estado not in _ESTADOS_ABERTOS:
        return None
    if item.idade_dias is not None and item.idade_dias > PRAZO_DEBITO_DIAS:
        return f"o débito {_rotulo_debito(ref)} está aberto há {item.idade_dias} dias (prazo do rito: {PRAZO_DEBITO_DIAS})"
    return None


DETECTORES: dict[str, Callable[[Linha], str | None]] = {"T1": t1, "T2": t2, "T3": t3, "T4": t4, "T5": t5}


def _limpar_cache_balde() -> None:
    _consultar_debito.cache_clear()
    _indice_balde_por_numero.cache_clear()


def verificar_testes(
    raiz: Path | str,
    alvo: str | None = None,
) -> tuple[list[Apontamento], str, int | None]:
    raiz = Path(raiz)
    lista = resolver_lista(CHAVE_LISTA) or resolver_lista(_CHAVE_LISTA_LEGADA)
    if not lista:
        raise ValueError(_EXIT_SEM_LISTA, f"indeterminavel — lista de verificacao '{CHAVE_LISTA}' nao encontrada no acervo")

    rev = lista.get("rev", 1)
    itens = [i for i in lista.get("itens", []) if i.get("id")]
    apontamentos: list[Apontamento] = []

    for item in itens:
        if item["id"] not in DETECTORES:
            apontamentos.append(
                Apontamento(
                    CHAVE_LISTA,
                    1,
                    f"{item['id']} {item.get('o_que_fere', '')} [sem detector no lint testes]".strip(),
                    "escrever o detector em bin/_lint/lista_portao.py ou tirar o critério da lista",
                    severidade="aviso",
                    id=item["id"],
                )
            )

    _limpar_cache_balde()
    try:
        for linha in _linhas(raiz, alvo):
            for item in itens:
                detector = DETECTORES.get(item["id"])
                detalhe = detector(linha) if detector else None
                if detalhe is None:
                    continue
                apontamentos.append(
                    Apontamento(
                        linha.lista,
                        linha.n,
                        f"{item['id']} {item.get('o_que_fere', '')} [{linha.arquivo}: {detalhe}]".strip(),
                        item.get("cura", ""),
                        severidade=item.get("severidade", "aviso"),
                        id=item["id"],
                    )
                )
    finally:
        _limpar_cache_balde()
    return apontamentos, CHAVE_LISTA, rev
