"""escritor_borda.py — leitura stdlib-pura de escrita.yaml e borda do pedido de escrita."""
from __future__ import annotations

import json
import os
import re
import resource
import secrets
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from .escritor_tipos import (
    DOCUMENTOS_ALVO,
    DOCUMENTOS_RESIDUO,
    FORMAS_ENSAIAR,
    FORMAS_ESCRITA,
    FORMAS_NOMES,
    FORMATOS_CONTEUDO,
    ContextoEscrita,
    ErroEscrita,
    HunkPatch,
    ItemNome,
    PatchEstrito,
    PedidoEscrita,
    PoliticaEscrita,
    RecusaEscrita,
    TrocaTrecho,
)

_VARIANTES_FORMA: dict[str, str] = {
    "escrever": "gravar",
    "editar": "trocar",
    "atualizar": "trocar",
    "substituir": "trocar",
    "salvar": "gravar",
}
_VARIANTES_FLAG = frozenset({"--dry-run", "--ensaio"})
_FLAGS_COM_VALOR = frozenset({"--pedido", "--documento", "--formato"})
_FLAGS_SEM_VALOR = frozenset({"--permitir-vazio", "--json"})
_FORMAS_SEM_STDIN = frozenset(
    {"retirar", "restaurar", "renomear", "apagar", "transitar", "nomes", "gerar"}
)
_RE_UUIDV7 = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
_RE_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_RE_PARCIAL_ENVELOPE = re.compile(r'"(?:parcial|com_perda)"\s*:\s*true\b')
_PREFIXOS_CAMINHO_SOLTO = ("/", "./", "../", "instancias/", "referencias/", "verbetes/")
_TETO_TOKEN_BYTES = 16_384
_FD_STDERR = 2
_MIN_ASCII_IMPRIMIVEL = 32
_MIN_PARTES_CHAVE_CAMINHO = 2
_MIN_POS_COM_CLASSE = 2
_POS_RECOMPOR = 2
_POS_RENOMEAR = 3
_POS_RENOMEAR_COM_FLAG = 2
_POS_APAGAR_MIN = 3
_POS_TRANSITAR = 3
_POS_NOMES_ABRIR = 3
_POS_NOMES_ENCERRAR = 2
_COM_PASSO = 3


@dataclass(frozen=True)
class _EntradaSeparada:
    pos: list[str]
    valores: dict[str, str]
    bools: set[str]
    com_pares: list[tuple[str, str]]


@dataclass(frozen=True)
class _DadosForma:
    forma: str
    forma_ensaiada: str | None
    classe: str | None
    chave: str
    versao: str | None = None
    nova_chave: str | None = None
    motivo: str | None = None
    com: tuple[tuple[str, str], ...] | None = None
    para: str | None = None
    sub_ato: str | None = None
    itens_nomes: tuple[ItemNome, ...] | None = None


def _erro_politica(onde: str, recebido: str, cura: str) -> RecusaEscrita:
    return RecusaEscrita(
        ErroEscrita(
            saida=3,
            codigo="politica-indisponivel",
            onde=onde,
            recebido=recebido,
            regra="registro/escrita.yaml deve existir e declarar limites e listas válidas",
            cura=cura,
            proximo="",
        )
    )


_MIN_PAR_ASPAS = 2


def _desempacotar_escalar_yaml(bruto: str) -> Any:
    s = bruto.strip()
    if len(s) >= _MIN_PAR_ASPAS and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1]
    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "~"):
        return None
    if s.lstrip("-").isdigit():
        return int(s)
    return s


def _parsear_lista_inline(s: str, onde: str) -> list[Any]:
    if not s.endswith("]"):
        raise _erro_politica(onde, s, "feche colchetes na lista inline de registro/escrita.yaml")
    miolo = s[1:-1].strip()
    if not miolo:
        return []
    return [_desempacotar_escalar_yaml(p) for p in miolo.split(",") if p.strip()]


def _remover_comentario_yaml(raw: str) -> str:
    aspas: str | None = None
    for i, ch in enumerate(raw):
        if aspas is not None:
            if ch == aspas:
                aspas = None
        elif ch in ("'", '"'):
            aspas = ch
        elif ch == "#" and (i == 0 or raw[i - 1].isspace()):
            return raw[:i].rstrip()
    return raw.rstrip()


def _parsear_mapa_inline(s: str, onde: str) -> dict[str, Any]:
    if not s.endswith("}"):
        raise _erro_politica(onde, s, "feche chaves no objeto inline de registro/escrita.yaml")
    miolo = s[1:-1].strip()
    if not miolo:
        return {}
    out: dict[str, Any] = {}
    for par in miolo.split(","):
        if not par.strip():
            continue
        if ":" not in par:
            raise _erro_politica(onde, s, "par chave:valor inválido no objeto inline de escrita.yaml")
        k, v = par.split(":", 1)
        out[str(_desempacotar_escalar_yaml(k))] = _desempacotar_escalar_yaml(v)
    return out


def _preparar_linhas_yaml(bruto: str, onde: str) -> list[tuple[int, str]]:
    linhas: list[tuple[int, str]] = []
    for raw in bruto.splitlines():
        if "\t" in raw:
            raise _erro_politica(onde, raw, "não use tabulação em registro/escrita.yaml")
        sem_comentario = _remover_comentario_yaml(raw)
        if not sem_comentario.strip():
            continue
        indent = len(sem_comentario) - len(sem_comentario.lstrip(" "))
        linhas.append((indent, sem_comentario.strip()))
    return linhas


def _eh_item_lista_yaml(txt: str) -> bool:
    return txt.startswith("- ") or txt == "-"


def _parsear_bloco_yaml(
    linhas: list[tuple[int, str]], idx: int, indent_base: int, onde: str
) -> tuple[Any, int]:
    if idx >= len(linhas):
        return {}, idx
    if _eh_item_lista_yaml(linhas[idx][1]):
        itens: list[Any] = []
        while idx < len(linhas) and linhas[idx][0] == indent_base and _eh_item_lista_yaml(linhas[idx][1]):
            txt = linhas[idx][1]
            val = txt[1:].strip()
            if not val:
                raise _erro_politica(onde, txt, "item de lista vazio em escrita.yaml")
            itens.append(_desempacotar_escalar_yaml(val))
            idx += 1
        return itens, idx

    mapa: dict[str, Any] = {}
    while idx < len(linhas) and linhas[idx][0] == indent_base and not _eh_item_lista_yaml(linhas[idx][1]):
        txt = linhas[idx][1]
        if ":" not in txt:
            raise _erro_politica(onde, txt, "esperada chave `nome: valor` em escrita.yaml")
        chave, resto = txt.split(":", 1)
        chave_limpa = str(_desempacotar_escalar_yaml(chave))
        val_txt = resto.strip()
        if not chave_limpa:
            raise _erro_politica(onde, txt, "chave vazia em escrita.yaml")
        idx += 1
        if val_txt:
            if val_txt.startswith("["):
                mapa[chave_limpa] = _parsear_lista_inline(val_txt, onde)
            elif val_txt.startswith("{"):
                mapa[chave_limpa] = _parsear_mapa_inline(val_txt, onde)
            else:
                mapa[chave_limpa] = _desempacotar_escalar_yaml(val_txt)
        elif idx < len(linhas) and (
            linhas[idx][0] > indent_base
            or (linhas[idx][0] == indent_base and _eh_item_lista_yaml(linhas[idx][1]))
        ):
            sub, idx = _parsear_bloco_yaml(linhas, idx, linhas[idx][0], onde)
            mapa[chave_limpa] = sub
        else:
            mapa[chave_limpa] = {}
    return mapa, idx


def _parsear_yaml_escrita(bruto: str, onde: str) -> dict[str, Any]:
    linhas = _preparar_linhas_yaml(bruto, onde)
    if not linhas:
        raise _erro_politica(onde, "(vazio)", "preencha registro/escrita.yaml")
    dados, fim = _parsear_bloco_yaml(linhas, 0, linhas[0][0], onde)
    if fim != len(linhas) or not isinstance(dados, dict):
        raise _erro_politica(onde, onde, "indentação inválida em registro/escrita.yaml")
    return dados


def _int_positivo(mapa: dict[str, Any], chave: str, onde: str) -> int:
    valor = mapa.get(chave)
    if isinstance(valor, bool) or not isinstance(valor, int) or valor <= 0:
        raise _erro_politica(f"{onde}.{chave}", repr(valor), f"declare inteiro positivo em {onde}.{chave}")
    return valor


def _lista_texto(valor: Any, onde: str) -> tuple[str, ...]:
    if not isinstance(valor, list) or not all(isinstance(x, str) and x for x in valor):
        raise _erro_politica(onde, repr(valor), f"declare lista de strings em {onde}")
    return tuple(valor)


def _mapa_listas(valor: Any, onde: str) -> dict[str, tuple[str, ...]]:
    if not isinstance(valor, dict):
        raise _erro_politica(onde, repr(valor), f"declare mapa repositório -> lista em {onde}")
    return {str(repo): _lista_texto(itens, f"{onde}.{repo}") for repo, itens in valor.items()}


def caminho_politica_padrao() -> Path:
    """Resolve o caminho de `registro/escrita.yaml` na release ativa ou na árvore local."""
    env = (os.environ.get("PF_ESCRITA_CONFIG") or "").strip()
    if env:
        return Path(env)
    rel_cur = Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))
    cands = (
        rel_cur / "leitor-escritor" / "registro" / "escrita.yaml",
        Path(__file__).resolve().parents[2] / "registro" / "escrita.yaml",
        rel_cur / "harness" / "registro" / "escrita.yaml",
    )
    for cand in cands:
        if cand.is_file():
            return cand
    return cands[0]


_CACHE_POLITICA_TRAVA = threading.Lock()
_CACHE_POLITICA_MAX = 16
_CACHE_POLITICA: dict[str, tuple[tuple[int, int, int, int, int], PoliticaEscrita]] = {}


def _stat_completo_arquivo(alvo: Path) -> tuple[int, int, int, int, int]:
    st = os.stat(alvo)
    return (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)


def _parsear_politica_arquivo(alvo: Path) -> PoliticaEscrita:
    try:
        bruto = alvo.read_text(encoding="utf-8")
    except OSError as exc:
        raise _erro_politica(str(alvo), str(exc), "confira o arquivo registro/escrita.yaml") from exc

    dados = _parsear_yaml_escrita(bruto, str(alvo))
    limites = dados.get("limites")
    vedadas = dados.get("superficies_vedadas")
    if not isinstance(limites, dict) or not isinstance(vedadas, dict):
        raise _erro_politica(str(alvo), "chaves ausentes", "declare limites e superficies_vedadas")

    return PoliticaEscrita(
        versao=_int_positivo(dados, "versao", "raiz"),
        entrada_max_bytes=_int_positivo(limites, "entrada_max_bytes", "limites"),
        prazo_max_s=_int_positivo(limites, "prazo_max_s", "limites"),
        retencao_repeticao_s=_int_positivo(limites, "retencao_repeticao_s", "limites"),
        espera_trava_passo_ms=_int_positivo(limites, "espera_trava_passo_ms", "limites"),
        verbos_ligados=frozenset(_lista_texto(dados.get("verbos_ligados"), "verbos_ligados")),
        nomes_vedados=frozenset(_lista_texto(vedadas.get("nomes_arquivo"), "superficies_vedadas.nomes_arquivo")),
        prefixos_nome_vedados=_lista_texto(vedadas.get("prefixos_nome"), "superficies_vedadas.prefixos_nome"),
        sufixos_vedados=frozenset(_lista_texto(vedadas.get("sufixos_arquivo"), "superficies_vedadas.sufixos_arquivo")),
        segmentos_vedados=frozenset(_lista_texto(vedadas.get("segmentos_caminho"), "superficies_vedadas.segmentos_caminho")),
        prefixos_caminho_vedados=_lista_texto(vedadas.get("prefixos_caminho"), "superficies_vedadas.prefixos_caminho"),
        caminhos_relativos_vedados=_lista_texto(vedadas.get("caminhos_relativos"), "superficies_vedadas.caminhos_relativos"),
        diretorios_executaveis=_mapa_listas(dados.get("diretorios_executaveis"), "diretorios_executaveis"),
    )


def carregar_politica(caminho: Path | None = None) -> PoliticaEscrita:
    """Lê e valida `registro/escrita.yaml` com cache por stat lógico completo sem TTL (stdlib)."""
    alvo = caminho_politica_padrao() if caminho is None else Path(caminho)
    chave = str(alvo)
    try:
        assinatura = _stat_completo_arquivo(alvo)
    except OSError as exc:
        with _CACHE_POLITICA_TRAVA:
            _CACHE_POLITICA.pop(chave, None)
        raise _erro_politica(str(alvo), str(exc), "confira o arquivo registro/escrita.yaml") from exc
    with _CACHE_POLITICA_TRAVA:
        entrada = _CACHE_POLITICA.get(chave)
        if entrada is not None and entrada[0] == assinatura:
            return entrada[1]
    try:
        politica = _parsear_politica_arquivo(alvo)
    except RecusaEscrita:
        with _CACHE_POLITICA_TRAVA:
            _CACHE_POLITICA.pop(chave, None)
        raise
    with _CACHE_POLITICA_TRAVA:
        if len(_CACHE_POLITICA) >= _CACHE_POLITICA_MAX and chave not in _CACHE_POLITICA:
            _CACHE_POLITICA.pop(next(iter(_CACHE_POLITICA)))
        _CACHE_POLITICA[chave] = (assinatura, politica)
    return politica


def verbo_ligado(politica: PoliticaEscrita, verbo: str) -> bool:
    """Informa se o verbo está ativado para usar o escritor único."""
    return verbo in politica.verbos_ligados


def verbo_esta_ligado(verbo: str, *, politica: PoliticaEscrita | None = None) -> bool:
    """Informa se o verbo está ativado em `registro/escrita.yaml`."""
    pol = carregar_politica() if politica is None else politica
    return verbo_ligado(pol, verbo)


def desligar_core_dump() -> None:
    """Zera RLIMIT_CORE no início do processo."""
    try:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (OSError, ValueError):
        pass


def _erro_token_invalido(onde: str, recebido: str, cura: str) -> RecusaEscrita:
    return RecusaEscrita(
        ErroEscrita(
            saida=4,
            codigo="token-invalido",
            onde=onde,
            recebido=recebido,
            regra="token deve chegar por descritor herdado válido em UTF-8",
            cura=cura,
            proximo="",
        )
    )


def ler_token_descritor(var_fd: str = "PF_TOKEN_FD") -> str:
    """Lê o token exclusivamente de descritor herdado."""
    bruto_fd = (os.environ.get(var_fd) or "").strip()
    if not bruto_fd:
        return ""
    try:
        fd = int(bruto_fd)
    except ValueError as exc:
        raise _erro_token_invalido(var_fd, bruto_fd, "informe um número de descritor herdado válido") from exc
    if fd <= _FD_STDERR:
        raise _erro_token_invalido(var_fd, bruto_fd, "descritor de token deve ser maior que 2")
    try:
        partes: list[bytes] = []
        total = 0
        while True:
            bloco = os.read(fd, 4096)
            if not bloco:
                break
            total += len(bloco)
            if total > _TETO_TOKEN_BYTES:
                raise _erro_token_invalido(
                    var_fd,
                    f">{_TETO_TOKEN_BYTES} bytes",
                    f"reduza o token para no máximo {_TETO_TOKEN_BYTES} bytes",
                )
            partes.append(bloco)
        return b"".join(partes).decode("utf-8", errors="strict").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise _erro_token_invalido(var_fd, str(exc), "envie token UTF-8 íntegro pelo descritor herdado") from exc
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def gerar_uuidv7() -> str:
    """Cunha um UUIDv7 canônico em minúsculas (RFC 9562)."""
    ms = int(time.time() * 1000) & ((1 << 48) - 1)
    rand_a = secrets.randbits(12)
    rand_b = secrets.randbits(62)
    valor = (ms << 80) | (0x7 << 76) | (rand_a << 64) | (0x2 << 62) | rand_b
    h = f"{valor:032x}"
    return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


def eh_uuidv7(valor: str) -> bool:
    """Verifica se a string é um UUIDv7 canônico em minúsculas."""
    return bool(_RE_UUIDV7.match(valor))


def ler_stdin_limitado(fluxo: BinaryIO, teto_bytes: int) -> bytes:
    """Lê bytes de stdin até `teto_bytes`, recusando excesso antes de carregar tudo."""
    dados = fluxo.read(teto_bytes + 1)
    if len(dados) > teto_bytes:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="tamanho-excedido",
                onde="stdin",
                recebido=f">{teto_bytes} bytes",
                regra=f"entrada não pode exceder {teto_bytes} bytes",
                cura="reduza o conteúdo ou divida a alteração em partes menores",
                proximo="",
            )
        )
    return dados


def decodificar_utf8_estrito(dados: bytes, *, onde: str = "stdin") -> str:
    """Decodifica UTF-8 estrito, recusando byte nulo e sequência inválida."""
    if b"\x00" in dados:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="arquivo-binario",
                onde=onde,
                recebido=f"{len(dados)} bytes com NUL",
                regra="o ato escrever aceita apenas texto UTF-8 sem byte nulo",
                cura="envie conteúdo textual sem bytes NUL",
                proximo="",
            )
        )
    try:
        return dados.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="encoding-invalido",
                onde=onde,
                recebido=f"byte inválido na posição {exc.start}",
                regra="o conteúdo deve ser UTF-8 estrito válido",
                cura="converta a entrada para UTF-8 válido antes de enviar",
                proximo="",
            )
        ) from exc


def detectar_leitura_parcial(texto: str) -> bool:
    """Detecta marca de leitura fatiada no cabeçalho ou em envelope JSON de topo."""
    if not texto:
        return False
    primeira = texto.partition("\n")[0].strip()
    if primeira.startswith("# parte ") or primeira == "# parte":
        return True
    if primeira and not primeira.startswith("{"):
        return False
    limpo = texto.strip()
    if not (limpo.startswith("{") and limpo.endswith("}")):
        return False
    return bool(_RE_PARCIAL_ENVELOPE.search(limpo))


_PROXIMO_PATCH_PADRAO = "casa gravar <classe> <chave> <versao> --formato patch"
_CURA_TRECHO_PATCH = (
    'Formato trecho leva um par só {"antes": "<texto>", "depois": "<texto>"}; '
    "para várias trocas no mesmo documento numa só chamada, use --formato patch com diff unificado."
)


def parsear_trecho(texto: str, *, proximo_patch: str = "") -> TrocaTrecho:
    """Converte o JSON de entrada de `--formato trecho` em TrocaTrecho."""
    prox = proximo_patch or _PROXIMO_PATCH_PADRAO
    try:
        obj = json.loads(texto)
    except ValueError as exc:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="trecho-invalido",
                onde="stdin",
                recebido=str(exc),
                regra='formato trecho exige objeto JSON {"antes", "depois", "todos"?}',
                cura=_CURA_TRECHO_PATCH,
                proximo=prox,
            )
        ) from exc
    if not isinstance(obj, dict):
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="trecho-invalido",
                onde="stdin",
                recebido=type(obj).__name__,
                regra='formato trecho aceita um único objeto JSON {"antes", "depois"} por chamada',
                cura=_CURA_TRECHO_PATCH,
                proximo=prox,
            )
        )
    antes = obj.get("antes")
    depois = obj.get("depois")
    todos = obj.get("todos", False)
    if not isinstance(antes, str) or not antes or not isinstance(depois, str) or not isinstance(todos, bool):
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="trecho-invalido",
                onde="stdin",
                recebido=str(list(obj.keys())),
                regra='"antes" deve ser string não vazia, "depois" string e "todos" booleano',
                cura=_CURA_TRECHO_PATCH,
                proximo=prox,
            )
        )
    return TrocaTrecho(antes=antes, depois=depois, todos=todos)


def _limpar_cabecalho_diff(linha: str, prefixo_strip: str) -> str:
    caminho = linha[4:].strip().split("\t")[0]
    return caminho if caminho == "/dev/null" else caminho.removeprefix(prefixo_strip)


def _contar_linha_hunk(linha: str) -> tuple[int, int]:
    if linha.startswith("\\"):
        return 0, 0
    if linha.startswith(" "):
        return 1, 1
    if linha.startswith("-"):
        return 1, 0
    if linha.startswith("+"):
        return 0, 1
    raise RecusaEscrita(
        ErroEscrita(
            saida=2,
            codigo="patch-invalido",
            onde="stdin",
            recebido=linha.strip(),
            regra="toda linha de hunk deve iniciar com ' ', '-', '+' ou '\\\\'",
            cura="corrija as linhas internas do hunk",
            proximo="",
        )
    )


def _consumir_hunk(linhas: list[str], inicio: int) -> tuple[HunkPatch, int]:
    cab = linhas[inicio]
    m = _RE_HUNK.match(cab)
    if not m:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="patch-invalido",
                onde="stdin",
                recebido=cab.strip(),
                regra="cabeçalho de hunk deve seguir @@ -l,c +l,c @@",
                cura="gere um unified diff válido",
                proximo="",
            )
        )
    old_start = int(m.group(1))
    old_count = int(m.group(2)) if m.group(2) is not None else 1
    new_start = int(m.group(3))
    new_count = int(m.group(4)) if m.group(4) is not None else 1
    idx = inicio + 1
    vistos_old, vistos_new = 0, 0
    corpo: list[str] = []
    while idx < len(linhas) and not linhas[idx].startswith(("@@ ", "--- ")):
        d_old, d_new = _contar_linha_hunk(linhas[idx])
        corpo.append(linhas[idx])
        vistos_old += d_old
        vistos_new += d_new
        idx += 1
    if not corpo or vistos_old != old_count or vistos_new != new_count:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="patch-invalido",
                onde="stdin",
                recebido=f"esperado (-{old_count}, +{new_count}), lido (-{vistos_old}, +{vistos_new})",
                regra="a contagem de linhas do hunk deve bater exatamente com o cabeçalho",
                cura="gere novamente o unified diff sem truncar hunks",
                proximo="",
            )
        )
    return HunkPatch(old_start, old_count, new_start, new_count, tuple(corpo)), idx


def parsear_patch_estrito(texto: str) -> PatchEstrito:
    """Converte unified diff de um único arquivo em PatchEstrito."""
    linhas = texto.splitlines(keepends=True)
    cabecalhos = [
        i for i in range(len(linhas) - 1) if linhas[i].startswith("--- ") and linhas[i + 1].startswith("+++ ")
    ]
    if not cabecalhos:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="patch-invalido",
                onde="stdin",
                recebido="sem cabeçalhos --- / +++",
                regra="formato patch exige unified diff com cabeçalhos --- e +++",
                cura="envie um unified diff completo para o arquivo alvo",
                proximo="",
            )
        )
    if len(cabecalhos) > 1:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="patch-multi-alvo",
                onde="stdin",
                recebido=f"{len(cabecalhos)} arquivos no diff",
                regra="formato patch aceita exatamente um arquivo por chamada",
                cura="envie um patch por arquivo alvo",
                proximo="",
            )
        )
    pos = cabecalhos[0]
    old_path = _limpar_cabecalho_diff(linhas[pos], "a/")
    new_path = _limpar_cabecalho_diff(linhas[pos + 1], "b/")
    if new_path == "/dev/null":
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="remocao-nao-suportada",
                onde="stdin",
                recebido="+++ /dev/null",
                regra="patch não remove arquivos",
                cura="use o ato apagar ou operação própria do verbo",
                proximo="",
            )
        )
    idx = pos + 2
    hunks: list[HunkPatch] = []
    while idx < len(linhas):
        if not linhas[idx].startswith("@@"):
            raise RecusaEscrita(
                ErroEscrita(
                    saida=2,
                    codigo="patch-invalido",
                    onde="stdin",
                    recebido=linhas[idx].strip(),
                    regra="linha fora de hunk no unified diff",
                    cura="envie apenas cabeçalhos ---/+++ e hunks @@ válidos",
                    proximo="",
                )
            )
        hunk, idx = _consumir_hunk(linhas, idx)
        hunks.append(hunk)
    if not hunks:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="patch-invalido",
                onde="stdin",
                recebido="0 hunks",
                regra="patch deve conter ao menos um hunk válido",
                cura="adicione ao menos um hunk @@ -l,c +l,c @@",
                proximo="",
            )
        )
    return PatchEstrito(old_path=old_path, new_path=new_path, hunks=tuple(hunks))


def _tem_controle(texto: str) -> bool:
    return any(ord(c) < _MIN_ASCII_IMPRIMIVEL for c in texto)


def _validar_texto_simples(
    valor: str,
    *,
    onde: str,
    regra: str,
    cura: str,
    proximo: str = "",
) -> str:
    limpo = valor.strip()
    if not limpo or _tem_controle(valor):
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde=onde,
                recebido=valor,
                regra=regra,
                cura=cura,
                proximo=proximo,
            )
        )
    return limpo


def _decodificar_stdin_nao_parcial(stdin_bytes: bytes | None, teto_bytes: int) -> str:
    bruto = b"" if stdin_bytes is None else stdin_bytes
    if len(bruto) > teto_bytes:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="tamanho-excedido",
                onde="stdin",
                recebido=f"{len(bruto)} bytes",
                regra=f"entrada excede o teto de {teto_bytes} bytes",
                cura="reduza o conteúdo abaixo do teto configurado",
                proximo="",
            )
        )
    texto = decodificar_utf8_estrito(bruto, onde="stdin")
    if texto and detectar_leitura_parcial(texto):
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="conteudo-parcial",
                onde="stdin",
                recebido=texto.partition("\n")[0].rstrip("\r"),
                regra="conteúdo marcado como leitura fatiada não pode ser gravado",
                cura="leia o objeto inteiro antes de gravar",
                proximo="",
            )
        )
    return texto


def _consumir_flag_com(argv: Sequence[str], i: int) -> tuple[tuple[str, str], int]:
    if i + 2 >= len(argv):
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="flag-desconhecida",
                onde="--com",
                recebido=" ".join(argv[i:]),
                regra="--com exige exatamente dois valores: <classe> <chave>",
                cura="informe --com <classe> <chave>",
                proximo="",
            )
        )
    cls_raw, chv_raw = argv[i + 1], argv[i + 2]
    if (
        not cls_raw.strip()
        or not chv_raw.strip()
        or cls_raw.startswith("-")
        or chv_raw.startswith("-")
        or _tem_controle(cls_raw)
        or _tem_controle(chv_raw)
    ):
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="flag-desconhecida",
                onde="--com",
                recebido=f"--com {cls_raw} {chv_raw}",
                regra="--com exige <classe> <chave> não vazios",
                cura="informe --com <classe> <chave>",
                proximo="",
            )
        )
    return (cls_raw.strip(), chv_raw.strip()), i + _COM_PASSO


def _consumir_flag_valor(argv: Sequence[str], i: int) -> tuple[str, int]:
    arg = argv[i]
    if i + 1 >= len(argv):
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="flag-desconhecida",
                onde=arg if arg == "--classe" else "args",
                recebido=arg,
                regra=f"flag {arg} exige valor",
                cura=f"informe um valor após {arg}",
                proximo="",
            )
        )
    val = argv[i + 1]
    if arg == "--classe" and (not val.strip() or val.startswith("-") or _tem_controle(val)):
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="flag-desconhecida",
                onde="--classe",
                recebido=val,
                regra="flag --classe exige o slug da classe",
                cura="informe --classe <slug>",
                proximo="",
            )
        )
    return (val.strip() if arg == "--classe" else val), i + 2


def _separar_flags(verbo: str, argv: Sequence[str]) -> _EntradaSeparada:
    pos: list[str] = []
    valores: dict[str, str] = {}
    bools: set[str] = set()
    com_pares: list[tuple[str, str]] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in _VARIANTES_FLAG:
            limpos = " ".join(a for a in argv if a not in _VARIANTES_FLAG)
            raise RecusaEscrita(
                ErroEscrita(
                    saida=2,
                    codigo="variante-nao-executa",
                    onde="args",
                    recebido=arg,
                    regra="flags de simulação são variantes e não executam",
                    cura="use a forma canônica ensaiar",
                    proximo=f"{verbo} ensaiar {limpos}".strip(),
                )
            )
        if arg == "--com":
            par, i = _consumir_flag_com(argv, i)
            com_pares.append(par)
        elif arg == "--classe" or arg in _FLAGS_COM_VALOR:
            valores[arg], i = _consumir_flag_valor(argv, i)
        elif arg in _FLAGS_SEM_VALOR:
            bools.add(arg)
            i += 1
        elif arg.startswith("-"):
            raise RecusaEscrita(
                ErroEscrita(
                    saida=2,
                    codigo="flag-desconhecida",
                    onde="args",
                    recebido=arg,
                    regra="flag não reconhecida pelo ato escrever",
                    cura=(
                        "use apenas --pedido, --documento, --formato, --permitir-vazio, "
                        "--json, --classe ou --com"
                    ),
                    proximo="",
                )
            )
        else:
            if com_pares:
                raise RecusaEscrita(
                    ErroEscrita(
                        saida=2,
                        codigo="chave-invalida",
                        onde="--com",
                        recebido=arg,
                        regra="o motivo de apagar deve vir antes do primeiro --com",
                        cura="coloque todos os termos do motivo antes de --com <classe> <chave>",
                        proximo=f"{verbo} apagar <classe> <chave> <motivo> [--com <classe> <chave>]",
                    )
                )
            pos.append(arg)
            i += 1
    return _EntradaSeparada(pos=pos, valores=valores, bools=bools, com_pares=com_pares)


def _sugerir_chave_de_caminho(caminho: str) -> str:
    limpo = caminho.removeprefix("./").lstrip("/")
    for pref in ("instancias/", "referencias/instancias/", "verbetes/"):
        if limpo.startswith(pref):
            partes = limpo[len(pref) :].split("/")
            if len(partes) >= _MIN_PARTES_CHAVE_CAMINHO:
                slug = partes[-1].removesuffix(".md").removesuffix(".html")
                return f"{partes[0]}:{slug}"
    return "<classe>:<slug>"


def _validar_chave(
    verbo: str,
    forma: str,
    chave: str,
    *,
    exige_objeto_casa: bool,
    classe: str | None = None,
) -> str:
    if not chave or _tem_controle(chave):
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde="chave",
                recebido=chave,
                regra="chave obrigatória sem caracteres de controle",
                cura="informe a chave do alvo",
                proximo="",
            )
        )
    parece_caminho = chave.startswith(_PREFIXOS_CAMINHO_SOLTO) or (
        exige_objeto_casa and ("/" in chave or chave.endswith((".md", ".html", ".yaml", ".json")))
    )
    if parece_caminho and (exige_objeto_casa or ":" not in chave):
        chave_sug = _sugerir_chave_de_caminho(chave)
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="caminho-solto-recusado",
                onde="chave",
                recebido=chave,
                regra="objetos da casa usam chave <classe>:<slug>, nunca caminho físico",
                cura="substitua o caminho físico pela chave do objeto",
                proximo=f"{verbo} {forma} {chave_sug}",
            )
        )
    if exige_objeto_casa and (classe is None or classe == "shape"):
        if ":" not in chave:
            return f"shape:{chave}"
        if chave.endswith(":"):
            return f"shape:{chave[:-1]}"
    return chave


def _validar_forma_inicial(verbo: str, pos: list[str]) -> tuple[str, str | None, list[str]]:
    if not pos:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde="args",
                recebido="",
                regra="informe <forma> [<classe>] <chave> [<versao>]",
                cura="forneça a forma e a chave do alvo",
                proximo="",
            )
        )
    forma, resto = pos[0], pos[1:]
    if forma in _VARIANTES_FORMA:
        canon = _VARIANTES_FORMA[forma]
        proximo = (
            f"{verbo} ler {' '.join(resto)}".strip()
            if canon == "trocar" and len(resto) <= _MIN_POS_COM_CLASSE
            else f"{verbo} {canon} {' '.join(resto)}".strip()
        )
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="variante-nao-executa",
                onde="forma",
                recebido=forma,
                regra="palavras variantes não executam na escrita",
                cura=f"use a forma canônica {canon}",
                proximo=proximo,
            )
        )
    if forma not in FORMAS_ESCRITA:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="ato-nao-aceito",
                onde="forma",
                recebido=forma,
                regra="forma fora do catálogo fechado do ato escrever",
                cura=(
                    "use gravar, criar, trocar, retirar, restaurar, ensaiar, "
                    "recompor, renomear, apagar, transitar, nomes ou gerar"
                ),
                proximo="",
            )
        )
    if forma != "ensaiar":
        return forma, None, resto
    if not resto or resto[0] not in FORMAS_ENSAIAR:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="forma-fora-do-regime",
                onde="forma_ensaiada",
                recebido=resto[0] if resto else "",
                regra="ensaiar exige forma-alvo criar, trocar ou recompor",
                cura="informe a forma a ensaiar logo após ensaiar",
                proximo="",
            )
        )
    return forma, resto[0], resto[1:]


def _extrair_recompor(verbo: str, resto: list[str]) -> _DadosForma:
    if len(resto) < _POS_RECOMPOR:
        cls_sug = resto[0].strip() if resto and resto[0].strip() else "<classe>"
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="versao-ausente",
                onde="versao",
                recebido=" ".join(resto) or "(vazio)",
                regra="recompor exige <classe> <versao> em posição com YAML em stdin",
                cura="informe a classe e a versão UUIDv7 lida antes de recompor",
                proximo=f"busca ler shape:{cls_sug} --fichas",
            )
        )
    if len(resto) > _POS_RECOMPOR:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde="args",
                recebido=" ".join(resto),
                regra="recompor aceita apenas <classe> <versao> em posição",
                cura="passe <classe> <versao> e envie o YAML em stdin",
                proximo=f"{verbo} recompor {resto[0]} <versao>",
            )
        )
    classe = _validar_texto_simples(
        resto[0],
        onde="classe",
        regra="classe em recompor não pode ser vazia",
        cura="informe o slug da classe",
        proximo=f"{verbo} recompor <classe> <versao>",
    )
    versao = resto[1].strip()
    if not eh_uuidv7(versao):
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="versao-invalida",
                onde="versao",
                recebido=versao,
                regra="a versão em recompor deve ser um UUIDv7 canônico em minúsculas",
                cura="leia a versão atual da classe antes de recompor",
                proximo=f"busca ler shape:{classe} --fichas",
            )
        )
    return _DadosForma(
        forma="recompor",
        forma_ensaiada=None,
        classe=classe,
        chave=f"{classe}:lote",
        versao=versao,
    )


def _extrair_renomear(
    verbo: str,
    resto: list[str],
    classe_flag: str | None,
    *,
    exige_objeto_casa: bool,
) -> _DadosForma:
    forma_uso = f"{verbo} renomear <classe> <chave> <nova_chave>"
    if classe_flag is not None and len(resto) == _POS_RENOMEAR_COM_FLAG:
        classe_bruta, chave_bruta, nova_bruta = classe_flag, resto[0], resto[1]
    elif classe_flag is None and len(resto) == _POS_RENOMEAR:
        classe_bruta, chave_bruta, nova_bruta = resto[0], resto[1], resto[2]
    else:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde="args",
                recebido=" ".join(resto),
                regra="renomear exige <classe> <chave> <nova_chave> (ou --classe <slug> <chave> <nova_chave>)",
                cura="informe classe, chave atual e nova chave",
                proximo=forma_uso,
            )
        )
    classe = _validar_texto_simples(
        classe_bruta,
        onde="classe",
        regra="classe em renomear não pode ser vazia",
        cura="informe o slug da classe",
        proximo=forma_uso,
    )
    chave_limpa = _validar_texto_simples(
        chave_bruta,
        onde="chave",
        regra="chave atual em renomear não pode ser vazia",
        cura="informe a chave atual da ficha",
        proximo=forma_uso,
    )
    nova_limpa = _validar_texto_simples(
        nova_bruta,
        onde="nova_chave",
        regra="nova chave em renomear não pode ser vazia",
        cura="informe a nova chave humana da ficha",
        proximo=forma_uso,
    )
    chave = _validar_chave(
        verbo, "renomear", chave_limpa, exige_objeto_casa=exige_objeto_casa, classe=classe
    )
    nova_chave = _validar_chave(
        verbo, "renomear", nova_limpa, exige_objeto_casa=exige_objeto_casa, classe=classe
    )
    return _DadosForma(
        forma="renomear",
        forma_ensaiada=None,
        classe=classe,
        chave=chave,
        nova_chave=nova_chave,
    )


def _extrair_apagar(
    verbo: str,
    resto: list[str],
    com_pares: list[tuple[str, str]],
    *,
    exige_objeto_casa: bool,
) -> _DadosForma:
    forma_uso = f"{verbo} apagar <classe> <chave> <motivo> [--com <classe> <chave>]..."
    if len(resto) < _POS_APAGAR_MIN:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde="args",
                recebido=" ".join(resto),
                regra="apagar exige <classe> <chave> <motivo> antes de qualquer --com",
                cura="informe classe, chave e motivo não vazio",
                proximo=forma_uso,
            )
        )
    classe = _validar_texto_simples(
        resto[0],
        onde="classe",
        regra="classe em apagar não pode ser vazia",
        cura="informe o slug da classe",
        proximo=forma_uso,
    )
    chave_limpa = _validar_texto_simples(
        resto[1],
        onde="chave",
        regra="chave em apagar não pode ser vazia",
        cura="informe a chave da ficha a apagar",
        proximo=forma_uso,
    )
    motivo = _validar_texto_simples(
        " ".join(resto[2:]),
        onde="motivo",
        regra="motivo do descarte não pode ser vazio",
        cura="informe o motivo do descarte após a chave",
        proximo=forma_uso,
    )
    chave = _validar_chave(
        verbo, "apagar", chave_limpa, exige_objeto_casa=exige_objeto_casa, classe=classe
    )
    com_validados: list[tuple[str, str]] = []
    for cls_c, chv_c in com_pares:
        cls_ok = _validar_texto_simples(
            cls_c,
            onde="--com",
            regra="classe de --com não pode ser vazia",
            cura="informe --com <classe> <chave>",
            proximo=forma_uso,
        )
        chv_ok = _validar_chave(
            verbo, "apagar", chv_c, exige_objeto_casa=exige_objeto_casa, classe=cls_ok
        )
        com_validados.append((cls_ok, chv_ok))
    return _DadosForma(
        forma="apagar",
        forma_ensaiada=None,
        classe=classe,
        chave=chave,
        motivo=motivo,
        com=tuple(com_validados) if com_validados else None,
    )


def _extrair_transitar(
    verbo: str,
    resto: list[str],
    *,
    exige_objeto_casa: bool,
) -> _DadosForma:
    forma_uso = f"{verbo} transitar <classe> <chave> <estado>"
    if len(resto) != _POS_TRANSITAR:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde="args",
                recebido=" ".join(resto),
                regra="transitar exige <classe> <chave> <estado>",
                cura="informe classe, chave e estado de destino",
                proximo=forma_uso,
            )
        )
    classe = _validar_texto_simples(
        resto[0],
        onde="classe",
        regra="classe em transitar não pode ser vazia",
        cura="informe o slug da classe",
        proximo=forma_uso,
    )
    chave_limpa = _validar_texto_simples(
        resto[1],
        onde="chave",
        regra="chave em transitar não pode ser vazia",
        cura="informe a chave da ficha",
        proximo=forma_uso,
    )
    para = _validar_texto_simples(
        resto[2],
        onde="para",
        regra="estado de destino em transitar não pode ser vazio",
        cura="informe o estado de destino",
        proximo=forma_uso,
    )
    chave = _validar_chave(
        verbo, "transitar", chave_limpa, exige_objeto_casa=exige_objeto_casa, classe=classe
    )
    return _DadosForma(
        forma="transitar",
        forma_ensaiada=None,
        classe=classe,
        chave=chave,
        para=para,
    )


def _validar_termo_posicional(termo: str, proximo: str) -> str:
    if not termo.strip() or _tem_controle(termo):
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde="termo",
                recebido=termo,
                regra="termo de nome não pode ser vazio",
                cura="informe um termo válido",
                proximo=proximo,
            )
        )
    return termo


def _parsear_item_nome(idx: int, raw: object, sub_ato: str, verbo: str) -> ItemNome:
    proximo = f"{verbo} nomes {sub_ato}"
    if not isinstance(raw, dict):
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde=f"/nomes/{idx}",
                recebido=type(raw).__name__,
                regra="cada item do lote de nomes deve ser um objeto JSON ou YAML",
                cura="informe objetos com termo e chave (e origem em abrir)",
                proximo=proximo,
            )
        )
    termo = raw.get("termo")
    chave_raw = raw.get("chave")
    origem_raw = raw.get("origem")
    if not isinstance(termo, str) or not termo.strip() or _tem_controle(termo):
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde=f"/nomes/{idx}/termo",
                recebido=repr(termo),
                regra="termo de nome deve ser texto não vazio sem caracteres de controle",
                cura="informe um termo textual válido",
                proximo=proximo,
            )
        )
    if not isinstance(chave_raw, str) or not chave_raw.strip() or _tem_controle(chave_raw):
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde=f"/nomes/{idx}/chave",
                recebido=repr(chave_raw),
                regra="chave de nome deve ser texto não vazio sem caracteres de controle",
                cura="informe a chave da ficha alvo",
                proximo=proximo,
            )
        )
    origem: str | None = None
    if sub_ato == "abrir":
        if not isinstance(origem_raw, str) or not origem_raw.strip() or _tem_controle(origem_raw):
            raise RecusaEscrita(
                ErroEscrita(
                    saida=2,
                    codigo="chave-invalida",
                    onde=f"/nomes/{idx}/origem",
                    recebido=repr(origem_raw),
                    regra="nomes abrir exige origem textual não vazia em cada item",
                    cura="informe origem sinonimia, curadoria ou renomeacao",
                    proximo=proximo,
                )
            )
        origem = origem_raw.strip()
    elif origem_raw is not None:
        if not isinstance(origem_raw, str) or not origem_raw.strip() or _tem_controle(origem_raw):
            raise RecusaEscrita(
                ErroEscrita(
                    saida=2,
                    codigo="chave-invalida",
                    onde=f"/nomes/{idx}/origem",
                    recebido=repr(origem_raw),
                    regra="origem opcional em nomes encerrar deve ser texto não vazio",
                    cura="omita origem ou informe texto válido",
                    proximo=proximo,
                )
            )
        origem = origem_raw.strip()
    return ItemNome(termo=termo, chave=chave_raw.strip(), origem=origem)


def _carregar_yaml_lote_nomes(verbo: str, sub_ato: str, texto: str) -> Any:
    try:
        import yaml
    except ModuleNotFoundError as exc:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde="stdin",
                recebido=str(exc),
                regra="lote de nomes exige JSON válido quando PyYAML não está disponível",
                cura="envie o lote de nomes em JSON",
                proximo=f"{verbo} nomes {sub_ato}",
            )
        ) from exc
    try:
        return yaml.safe_load(texto)
    except yaml.YAMLError as exc:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde="stdin",
                recebido=str(exc),
                regra="lote de nomes deve ser JSON ou YAML válido",
                cura="corrija a sintaxe JSON ou YAML da entrada",
                proximo=f"{verbo} nomes {sub_ato}",
            )
        ) from exc


def _parsear_lote_nomes(
    verbo: str, sub_ato: str, stdin_bytes: bytes | None, teto_bytes: int
) -> tuple[ItemNome, ...]:
    texto = _decodificar_stdin_nao_parcial(stdin_bytes, teto_bytes)
    if not texto.strip():
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde="stdin",
                recebido="(vazio)",
                regra="lote de nomes exige entrada JSON ou YAML não vazia em stdin",
                cura="envie uma lista JSON ou YAML de objetos em stdin ou passe argumentos posicionais",
                proximo=f"{verbo} nomes {sub_ato}",
            )
        )
    try:
        dados = json.loads(texto)
    except ValueError:
        dados = _carregar_yaml_lote_nomes(verbo, sub_ato, texto)
    if isinstance(dados, dict) and isinstance(dados.get("nomes"), list):
        dados = dados["nomes"]
    if not isinstance(dados, list) or not dados:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde="stdin",
                recebido=type(dados).__name__,
                regra="lote de nomes deve ser uma lista não vazia de objetos",
                cura="envie uma lista JSON ou YAML com ao menos um item",
                proximo=f"{verbo} nomes {sub_ato}",
            )
        )
    return tuple(_parsear_item_nome(idx, item, sub_ato, verbo) for idx, item in enumerate(dados))


def _extrair_nomes_posicional(
    verbo: str, sub_ato: str, args_n: list[str]
) -> tuple[ItemNome, ...]:
    esperado = _POS_NOMES_ABRIR if sub_ato == "abrir" else _POS_NOMES_ENCERRAR
    proximo = (
        f"{verbo} nomes abrir <termo> <chave> <origem>"
        if sub_ato == "abrir"
        else f"{verbo} nomes encerrar <termo> <chave>"
    )
    if len(args_n) != esperado:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde="args",
                recebido=" ".join(args_n),
                regra=f"nomes {sub_ato} exige argumentos posicionais completos ou lote JSON/YAML em stdin",
                cura=f"informe {proximo} ou envie um lote em stdin",
                proximo=proximo,
            )
        )
    termo = _validar_termo_posicional(args_n[0], proximo)
    chave_item = _validar_texto_simples(
        args_n[1],
        onde="chave",
        regra=f"chave em nomes {sub_ato} não pode ser vazia",
        cura="informe a chave da ficha",
        proximo=proximo,
    )
    if sub_ato == "abrir":
        origem_item = _validar_texto_simples(
            args_n[2],
            onde="origem",
            regra="origem em nomes abrir não pode ser vazia",
            cura="informe sinonimia, curadoria ou renomeacao",
            proximo=proximo,
        )
        return (ItemNome(termo=termo, chave=chave_item, origem=origem_item),)
    return (ItemNome(termo=termo, chave=chave_item),)


def _extrair_nomes(
    verbo: str,
    resto: list[str],
    stdin_bytes: bytes | None,
    teto_bytes: int,
    *,
    exige_objeto_casa: bool,
) -> _DadosForma:
    if not resto or resto[0] not in FORMAS_NOMES:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="ato-nao-aceito",
                onde="sub_ato",
                recebido=resto[0] if resto else "",
                regra="nomes exige o sub-ato abrir ou encerrar",
                cura="use nomes abrir ou nomes encerrar",
                proximo=f"{verbo} nomes abrir <termo> <chave> <origem>",
            )
        )
    sub_ato, args_n = resto[0], resto[1:]
    itens = (
        _parsear_lote_nomes(verbo, sub_ato, stdin_bytes, teto_bytes)
        if not args_n
        else _extrair_nomes_posicional(verbo, sub_ato, args_n)
    )
    itens_validados: list[ItemNome] = []
    for item in itens:
        cls_item = item.chave.split(":", 1)[0] if ":" in item.chave else None
        chv_ok = _validar_chave(
            verbo, "nomes", item.chave, exige_objeto_casa=exige_objeto_casa, classe=cls_item
        )
        itens_validados.append(ItemNome(termo=item.termo, chave=chv_ok, origem=item.origem))
    chave0 = itens_validados[0].chave
    classe0 = chave0.split(":", 1)[0] if ":" in chave0 else None
    return _DadosForma(
        forma="nomes",
        forma_ensaiada=None,
        classe=classe0,
        chave=chave0,
        sub_ato=sub_ato,
        itens_nomes=tuple(itens_validados),
    )


def _extrair_gerar(verbo: str, resto: list[str]) -> _DadosForma:
    if resto:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde="args",
                recebido=" ".join(resto),
                regra="gerar não recebe argumentos posicionais",
                cura="remova os argumentos após gerar",
                proximo=f"{verbo} gerar",
            )
        )
    return _DadosForma(
        forma="gerar",
        forma_ensaiada=None,
        classe="shape",
        chave="shape:modelo",
    )


def _extrair_posicionais_padrao(
    verbo: str,
    forma: str,
    forma_ensaiada: str | None,
    resto: list[str],
    ctx: ContextoEscrita,
) -> _DadosForma:
    if not resto:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde="chave",
                recebido="",
                regra="chave do alvo é obrigatória",
                cura="informe a chave após a forma",
                proximo="",
            )
        )
    if ctx.classe_unica is not None:
        classe: str | None = ctx.classe_unica
        chave_bruta = resto[0]
        versao = resto[1] if len(resto) > 1 else None
    elif (
        len(resto) >= _MIN_POS_COM_CLASSE
        and ":" not in resto[0]
        and not resto[0].startswith(_PREFIXOS_CAMINHO_SOLTO)
    ):
        classe = resto[0]
        chave_bruta = resto[1]
        versao = resto[2] if len(resto) > _MIN_POS_COM_CLASSE else None
    else:
        classe = None
        chave_bruta = resto[0]
        versao = resto[1] if len(resto) > 1 else None
    chave = _validar_chave(
        verbo,
        forma,
        chave_bruta,
        exige_objeto_casa=ctx.exige_objeto_casa,
        classe=classe,
    )
    return _DadosForma(
        forma=forma,
        forma_ensaiada=forma_ensaiada,
        classe=classe,
        chave=chave,
        versao=versao,
    )


def _extrair_dados_forma(
    verbo: str,
    entrada: _EntradaSeparada,
    stdin_bytes: bytes | None,
    *,
    politica: PoliticaEscrita,
    ctx: ContextoEscrita,
) -> _DadosForma:
    forma, forma_ensaiada, resto = _validar_forma_inicial(verbo, entrada.pos)
    if entrada.com_pares and forma != "apagar":
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="flag-desconhecida",
                onde="--com",
                recebido="--com",
                regra="--com vale apenas para a forma apagar",
                cura="remova --com ou use a forma apagar",
                proximo="",
            )
        )
    if "--classe" in entrada.valores and forma != "renomear":
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="flag-desconhecida",
                onde="--classe",
                recebido="--classe",
                regra="--classe vale apenas para a forma renomear",
                cura="remova --classe ou passe a classe em posição",
                proximo="",
            )
        )
    if forma == "recompor":
        return _extrair_recompor(verbo, resto)
    if forma == "renomear":
        return _extrair_renomear(
            verbo, resto, entrada.valores.get("--classe"), exige_objeto_casa=ctx.exige_objeto_casa
        )
    if forma == "apagar":
        return _extrair_apagar(
            verbo, resto, entrada.com_pares, exige_objeto_casa=ctx.exige_objeto_casa
        )
    if forma == "transitar":
        return _extrair_transitar(verbo, resto, exige_objeto_casa=ctx.exige_objeto_casa)
    if forma == "nomes":
        return _extrair_nomes(
            verbo,
            resto,
            stdin_bytes,
            politica.entrada_max_bytes,
            exige_objeto_casa=ctx.exige_objeto_casa,
        )
    if forma == "gerar":
        return _extrair_gerar(verbo, resto)
    return _extrair_posicionais_padrao(verbo, forma, forma_ensaiada, resto, ctx)


def _validar_flags_e_opcoes(
    forma: str, valores: dict[str, str], bools: set[str]
) -> tuple[str, str | None, str, bool, bool]:
    pedido_informado = valores.get("--pedido")
    if pedido_informado:
        if not eh_uuidv7(pedido_informado):
            raise RecusaEscrita(
                ErroEscrita(
                    saida=2,
                    codigo="pedido-invalido",
                    onde="--pedido",
                    recebido=pedido_informado,
                    regra="--pedido deve ser um UUIDv7 canônico em minúsculas",
                    cura="omita --pedido ou informe um UUIDv7 válido",
                    proximo="",
                )
            )
        pedido_id = pedido_informado
    else:
        pedido_id = gerar_uuidv7()
    documento = valores.get("--documento")
    if documento is not None and documento not in DOCUMENTOS_ALVO:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="conflito-de-opcoes",
                onde="--documento",
                recebido=documento,
                regra="--documento aceita apenas golden, referencia, html, fonte ou plano",
                cura="passe --documento golden, referencia, html, fonte ou plano",
                proximo="",
            )
        )
    if documento in DOCUMENTOS_RESIDUO and forma != "retirar":
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="conflito-de-opcoes",
                onde="--documento",
                recebido=documento,
                regra="--documento fonte ou plano só se usa para retirar o resíduo de desenho da figura",
                cura="use casa retirar com --documento fonte ou plano; para gravar, use golden, referencia ou html",
                proximo="",
            )
        )
    formato = valores.get("--formato", "inteiro")
    if formato not in FORMATOS_CONTEUDO or (formato != "inteiro" and forma != "gravar"):
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="conflito-de-opcoes",
                onde="--formato",
                recebido=f"{forma} --formato {formato}",
                regra="--formato trecho e patch valem apenas para a forma gravar na morada git",
                cura="use inteiro ou troque a forma para gravar",
                proximo="",
            )
        )
    permitir_vazio = "--permitir-vazio" in bools
    if permitir_vazio and (forma != "gravar" or formato != "inteiro"):
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="conflito-de-opcoes",
                onde="--permitir-vazio",
                recebido=f"{forma}/{formato}",
                regra="--permitir-vazio vale apenas para gravar no formato inteiro",
                cura="remova --permitir-vazio",
                proximo="",
            )
        )
    return pedido_id, documento, formato, permitir_vazio, "--json" in bools


def _montar_proximo_patch(
    verbo: str,
    forma: str,
    alvo: tuple[str | None, str | None, str | None],
    documento: str | None,
) -> str:
    classe, chave, versao = alvo
    partes = [verbo, forma, classe or "<classe>", chave or "<chave>", versao or "<versao>"]
    if documento:
        partes.extend(["--documento", documento])
    partes.extend(["--formato", "patch"])
    return " ".join(partes)


def _ler_texto_entrada(
    forma: str,
    stdin_bytes: bytes | None,
    teto_bytes: int,
    *,
    permitir_vazio: bool,
) -> str | None:
    if forma in _FORMAS_SEM_STDIN:
        return None
    texto = _decodificar_stdin_nao_parcial(stdin_bytes, teto_bytes)
    if not texto:
        if permitir_vazio:
            return ""
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="conteudo-vazio",
                onde="stdin",
                recebido="0 bytes",
                regra="entrada vazia é recusada para impedir truncamento acidental",
                cura="envie o conteúdo em stdin ou passe --permitir-vazio em arquivo de código",
                proximo="",
            )
        )
    return texto


def _aplicar_formato_conteudo(
    texto: str | None,
    formato: str,
    *,
    proximo_patch: str = "",
) -> tuple[str | None, TrocaTrecho | None, PatchEstrito | None]:
    if texto is None:
        return None, None, None
    if texto == "":
        return "", None, None
    if formato == "trecho":
        return None, parsear_trecho(texto, proximo_patch=proximo_patch), None
    if formato == "patch":
        return None, None, parsear_patch_estrito(texto)
    return texto, None, None


def parsear_pedido(
    verbo: str,
    argv: Sequence[str],
    stdin_bytes: bytes | None,
    *,
    politica: PoliticaEscrita,
    contexto: ContextoEscrita | None = None,
) -> PedidoEscrita:
    """Converte `argv` e `stdin_bytes` num `PedidoEscrita` imutável."""
    ctx = ContextoEscrita(verbo=verbo) if contexto is None else contexto
    entrada = _separar_flags(verbo, argv)
    dados = _extrair_dados_forma(
        verbo,
        entrada,
        stdin_bytes,
        politica=politica,
        ctx=ctx,
    )
    pedido_id, documento, formato, permitir_vazio, como_json = _validar_flags_e_opcoes(
        dados.forma, entrada.valores, entrada.bools
    )
    texto_entrada = _ler_texto_entrada(
        dados.forma,
        stdin_bytes,
        politica.entrada_max_bytes,
        permitir_vazio=permitir_vazio,
    )
    conteudo, trecho, patch = _aplicar_formato_conteudo(
        texto_entrada,
        formato,
        proximo_patch=_montar_proximo_patch(
            verbo,
            dados.forma,
            (dados.classe, dados.chave, dados.versao),
            documento,
        ),
    )
    return PedidoEscrita(
        verbo=verbo,
        forma=dados.forma,
        classe=dados.classe,
        chave=dados.chave,
        versao=dados.versao,
        pedido=pedido_id,
        formato=formato,
        documento=documento,
        permitir_vazio=permitir_vazio,
        como_json=como_json,
        forma_ensaiada=dados.forma_ensaiada,
        conteudo=conteudo,
        trecho=trecho,
        patch=patch,
        nova_chave=dados.nova_chave,
        motivo=dados.motivo,
        com=dados.com,
        para=dados.para,
        sub_ato=dados.sub_ato,
        itens_nomes=dados.itens_nomes,
        contexto=ctx,
    )
