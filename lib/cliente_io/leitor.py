"""leitor.py — protocolo TransporteLeitor, ClienteLeitor e borda leve (stdlib pura, card #4515)."""

from __future__ import annotations

import base64
import codecs
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import socket
import stat
import threading
import time
from typing import Any, Literal, Protocol, runtime_checkable

from .fatiar import teto_pagina_leitura
from .quadro import MAX_QUADRO_RESPOSTA, VERSAO_PROTOCOLO, enviar_quadro_json, receber_quadro_json
from .recusa import CAMPOS, Recusa, cortar_recebido

ModoLeitura = Literal["texto", "pagina", "sumario", "visivel"]
TipoFiltro = Literal[
    "prop", "sem_prop", "ligacao", "sem_ligacao", "estado", "filhas", "aponta_para", "capacidade"
]

SOCKET_LEITOR_PADRAO = Path("/run/platafirma/leitor/leitor.sock")
ORCAMENTO_MAX = 200_000
INTEIRO_MAX = 16 * 1024 * 1024
DPI_MIN = 36
DPI_MAX = 300
DPI_PADRAO = 150
LIMITE_PADRAO = 100
LIMITE_MAX = 500
PRAZO_LEITOR_PADRAO_MS = 15_000
MODOS_VALIDOS = frozenset({"texto", "pagina", "sumario", "visivel"})
FORMAS_VALIDAS = frozenset({"ler", "listar"})
VERSAO_CURSOR = "v1"
_PARTES_TOKEN_CURSOR = 3
_MAX_TENTATIVAS = 2
_MARGEM_REPETICAO_S = 0.02
_MIN_POS_COM_CLASSE = 2
_FD_STDERR = 2

_RE_CHAVE_CANONICA = re.compile(
    r"^[a-z0-9][a-z0-9-]*:[a-z0-9][a-z0-9._/-]*(?::[a-z0-9][a-z0-9._/-]*)*$"
)
_RE_SECAO = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
_RE_CHAVE_RASCUNHO = re.compile(
    r"^rascunho:[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9._-]+)+$"
)
_RE_CAMINHO_VAR_TMP = re.compile(
    r"(?:^|/)var/tmp/([A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._/-]+)$"
)
_RE_SO_CLASSE = re.compile(r"^[a-z0-9][a-z0-9-]*:?$")
_RE_SLUG_CURTO = re.compile(r"^[a-z0-9][a-z0-9._/-]*$")
_RE_DRIVE_WIN = re.compile(r"^[A-Za-z]:[\\/]")
_RE_SEGREDO_INLINE = re.compile(
    r"(?i)(bearer\s+\S+|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)"
)
_SEGREDO_CURSOR_PROCESSO = os.urandom(32)


@dataclass(frozen=True, slots=True)
class ContextoChamada:
    """Contexto imutável da chamada enviada ao leitor único."""

    sujeito_jwt: bytes | None = None
    sujeito: str = ""
    sessao_id: str | None = None
    ordem_id: str | None = None
    verbo: str = ""
    origem_autenticada: str = ""
    origem_declarada: str = ""
    prazo_ms: int = 30_000


@dataclass(frozen=True, slots=True)
class SeletorParte:
    """Recorte e modo de renderização validados na borda."""

    modo: ModoLeitura = "texto"
    linhas: tuple[int, int | None] | None = None
    cauda_linhas: int | None = None
    paginas: tuple[int, int | None] | None = None
    cauda_paginas: int | None = None
    offset: int | None = None
    max_bytes: int = field(default_factory=teto_pagina_leitura)
    inteiro: bool = False
    dpi: int = DPI_PADRAO
    encoding: str | None = None
    versao_pedida: str | None = None
    membro: str | None = None
    termo: str | None = None
    com_decisoes_ancestrais: bool = False


@dataclass(frozen=True, slots=True)
class FiltroCatalogo:
    """Filtro validado para a forma `listar`."""

    tipo: TipoFiltro
    nome: str
    valor: str | None = None


@dataclass(frozen=True, slots=True)
class CursorDecodificado:
    """Cursor opaco de continuação validado e decodificado."""

    versao_token: str
    sujeito: str
    verbo: str
    classe: str
    query_hash: str
    versao_retrato: str
    ultima_ordem: str | int
    ultima_chave: str


@dataclass(frozen=True, slots=True)
class PedidoLer:
    """Pedido validado da forma `ler`."""

    verbo: str
    classe: str | None
    chaves: tuple[str, ...]
    seletor: SeletorParte = field(default_factory=SeletorParte)
    como_json: bool = False
    avisos_borda: tuple[str, ...] = ()
    verboso: bool = False


@dataclass(frozen=True, slots=True)
class PedidoListar:
    """Pedido validado da forma `listar`."""

    verbo: str
    classe: str | None
    filtros: tuple[FiltroCatalogo, ...] = ()
    termo: str | None = None
    limite: int = LIMITE_PADRAO
    cursor: CursorDecodificado | None = None
    como_json: bool = False
    avisos_borda: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CredencialChamador:
    """Credencial local sintética para injeção de `leitor_local` em testes."""

    pid: int
    uid: int
    gid: int
    conta: str


@runtime_checkable
class TransporteLeitor(Protocol):
    """Protocolo do transporte de leitura via soquete AF_UNIX."""

    def ler(
        self,
        contexto: ContextoChamada,
        chaves: Sequence[str],
        *,
        classe: str | None = None,
        seletor: SeletorParte | None = None,
        pesada: bool = False,
    ) -> dict[str, Any]: ...

    def listar(  # noqa: PLR0913 -- assinatura contratual de TransporteLeitor (card #4515)
        self,
        contexto: ContextoChamada,
        classe: str,
        *,
        filtros: Sequence[FiltroCatalogo] = (),
        termo: str | None = None,
        limite: int = 100,
        cursor: str | None = None,
    ) -> dict[str, Any]: ...


class ErroClienteLeitor(Exception):
    """Recusa estruturada de transporte ou resposta do leitor único."""

    def __init__(self, recusa: Recusa) -> None:
        self.recusa = recusa
        self.saida = recusa.saida
        super().__init__(recusa.codigo)


class ErroBorda(Exception):
    """Coleção de recusas estruturadas da borda (saída 2)."""

    def __init__(self, recusas: Sequence[Recusa]) -> None:
        if not recusas:
            raise ValueError("ErroBorda exige ao menos uma recusa")
        self.recusas = tuple(recusas)
        self.saida = self.recusas[0].saida
        super().__init__(self.recusas[0].codigo)

    def serializar_stderr(self) -> str:
        """Serializa uma recusa em JSON de seis campos ou múltiplas em erro+erros."""
        if len(self.recusas) == 1:
            return json.dumps(self.recusas[0].campos(), ensure_ascii=False) + "\n"
        itens = [r.campos() for r in self.recusas]
        return json.dumps({"erro": itens[0], "erros": itens}, ensure_ascii=False) + "\n"


def _normalizar_campos_recusa(bruto: Mapping[str, Any]) -> dict[str, str]:
    return {c: cortar_recebido(bruto.get(c, "")) if c == "recebido" else str(bruto.get(c) or "") for c in CAMPOS}


def _normalizar_lista_recusas(itens: list[Any]) -> list[Any]:
    if not any(isinstance(item, Mapping) and isinstance(item.get("recusa"), Mapping) for item in itens):
        return itens
    novos: list[Any] = []
    for item in itens:
        if isinstance(item, Mapping) and isinstance(item.get("recusa"), Mapping):
            copia = dict(item)
            copia["recusa"] = _normalizar_campos_recusa(item["recusa"])
            novos.append(copia)
        else:
            novos.append(item)
    return novos


def _normalizar_resposta_leitor(resp: Mapping[str, Any]) -> dict[str, Any]:
    recusa_topo = resp.get("recusa")
    tem_recusa_topo = isinstance(recusa_topo, Mapping)
    out: dict[str, Any] | None = dict(resp) if (tem_recusa_topo or not isinstance(resp, dict)) else None
    if tem_recusa_topo and out is not None:
        out["recusa"] = _normalizar_campos_recusa(recusa_topo)
    for chave_lista in ("resultados", "itens"):
        lista = resp.get(chave_lista)
        if isinstance(lista, list):
            normalizada = _normalizar_lista_recusas(lista)
            if normalizada is not lista:
                if out is None:
                    out = dict(resp)
                out[chave_lista] = normalizada
    return resp if out is None else out


def _recusa_indisponivel(caminho: Path, verbo: str, detalhe: str) -> Recusa:
    return Recusa(
        saida=3,
        codigo="morada-sem-resposta",
        onde="leitor",
        recebido=str(caminho),
        regra="disponibilidade-do-leitor-unico",
        cura=f"leitor único não respondeu em {caminho}: {detalhe}",
        proximo=f"{verbo} ler" if verbo else "",
    )


def _recusa_permissao(caminho: Path) -> Recusa:
    return Recusa(
        saida=4,
        codigo="acesso-negado",
        onde="leitor",
        recebido=str(caminho),
        regra="permissao-do-soquete-leitor",
        cura="verifique a permissão de acesso ao soquete /run/platafirma/leitor/leitor.sock",
        proximo="",
    )


def _recusa_tempo_esgotado(caminho: Path, prazo_ms: int) -> Recusa:
    return Recusa(
        saida=5,
        codigo="tempo-esgotado",
        onde="leitor",
        recebido=str(caminho),
        regra="prazo-da-chamada",
        cura=f"leitor único excedeu o prazo total de {prazo_ms} ms",
        proximo="",
    )


def _contexto_para_dict(ctx: ContextoChamada, prazo_restante_ms: int) -> dict[str, Any]:
    return {
        "sujeito": ctx.sujeito,
        "sessao_id": ctx.sessao_id,
        "ordem_id": ctx.ordem_id,
        "verbo": ctx.verbo,
        "origem_autenticada": ctx.origem_autenticada,
        "origem_declarada": ctx.origem_declarada,
        "prazo_ms": max(50, prazo_restante_ms),
    }


def _seletor_para_dict(sel: SeletorParte) -> dict[str, Any]:
    return {
        "modo": sel.modo,
        "linhas": list(sel.linhas) if sel.linhas is not None else None,
        "cauda_linhas": sel.cauda_linhas,
        "paginas": list(sel.paginas) if sel.paginas is not None else None,
        "cauda_paginas": sel.cauda_paginas,
        "offset": sel.offset,
        "max_bytes": sel.max_bytes,
        "inteiro": sel.inteiro,
        "dpi": sel.dpi,
        "encoding": sel.encoding,
        "versao_pedida": sel.versao_pedida,
        "membro": sel.membro,
        "termo": sel.termo,
        "com_decisoes_ancestrais": sel.com_decisoes_ancestrais,
    }


class ClienteLeitor:
    """Cliente leve AF_UNIX do leitor único no protocolo `versao=1`."""

    def __init__(self, socket_path: Path | str | None = None) -> None:
        env_sock = (os.environ.get("PF_LEITOR_SOCKET") or "").strip()
        if socket_path is not None:
            self._socket_path = Path(socket_path)
        elif env_sock:
            self._socket_path = Path(env_sock)
        else:
            self._socket_path = SOCKET_LEITOR_PADRAO

    @property
    def socket_path(self) -> Path:
        return self._socket_path

    def _enviar_uma_vez(self, payload: Mapping[str, Any], timeout_s: float) -> dict[str, Any]:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(timeout_s)
            sock.connect(str(self._socket_path))
            enviar_quadro_json(sock, payload)
            bruto = receber_quadro_json(sock, max_bytes=MAX_QUADRO_RESPOSTA)
            return _normalizar_resposta_leitor(bruto)
        finally:
            sock.close()

    def enviar_pedido(
        self, contexto: ContextoChamada, forma: str, corpo: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Envia quadro `versao=1` com no máximo uma repetição em queda de conexão."""
        prazo_total_ms = max(50, int(contexto.prazo_ms))
        deadline = time.monotonic() + (prazo_total_ms / 1000.0)
        ultimo_erro: Exception | None = None

        for tentativa in range(_MAX_TENTATIVAS):
            restante_s = deadline - time.monotonic()
            if restante_s <= 0:
                if ultimo_erro is not None:
                    raise ErroClienteLeitor(
                        _recusa_indisponivel(self._socket_path, contexto.verbo, str(ultimo_erro))
                    ) from None
                raise ErroClienteLeitor(
                    _recusa_tempo_esgotado(self._socket_path, prazo_total_ms)
                ) from None

            payload = {
                "versao": VERSAO_PROTOCOLO,
                "forma": forma,
                "contexto": _contexto_para_dict(contexto, int(restante_s * 1000)),
                **dict(corpo),
            }
            try:
                return self._enviar_uma_vez(payload, restante_s)
            except PermissionError:
                raise ErroClienteLeitor(_recusa_permissao(self._socket_path)) from None
            except TimeoutError:
                raise ErroClienteLeitor(
                    _recusa_tempo_esgotado(self._socket_path, prazo_total_ms)
                ) from None
            except (
                EOFError,
                BrokenPipeError,
                ConnectionResetError,
                ConnectionRefusedError,
                FileNotFoundError,
                OSError,
                ValueError,
                TypeError,
                json.JSONDecodeError,
            ) as exc:
                ultimo_erro = exc
                if tentativa + 1 < _MAX_TENTATIVAS and (deadline - time.monotonic()) > _MARGEM_REPETICAO_S:
                    continue
                raise ErroClienteLeitor(
                    _recusa_indisponivel(self._socket_path, contexto.verbo, str(exc))
                ) from None

        raise ErroClienteLeitor(
            _recusa_indisponivel(self._socket_path, contexto.verbo, str(ultimo_erro))
        )

    def ler(
        self,
        contexto: ContextoChamada,
        chaves: Sequence[str],
        *,
        classe: str | None = None,
        seletor: SeletorParte | None = None,
        pesada: bool = False,
    ) -> dict[str, Any]:
        """Executa a forma `ler` no leitor único."""
        corpo: dict[str, Any] = {
            "chaves": list(chaves),
            "classe": classe,
            "seletor": _seletor_para_dict(seletor or SeletorParte()),
            "pesada": pesada,
        }
        return self.enviar_pedido(contexto, "ler", corpo)

    def listar(  # noqa: PLR0913 -- assinatura contratual de TransporteLeitor (card #4515)
        self,
        contexto: ContextoChamada,
        classe: str,
        *,
        filtros: Sequence[FiltroCatalogo] = (),
        termo: str | None = None,
        limite: int = 100,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Executa a forma `listar` no leitor único."""
        corpo: dict[str, Any] = {
            "classe": classe,
            "filtros": [{"tipo": f.tipo, "nome": f.nome, "valor": f.valor} for f in filtros],
            "termo": termo,
            "limite": limite,
            "cursor": cursor,
        }
        return self.enviar_pedido(contexto, "listar", corpo)


_CACHE_CONFIG_LEITURA_TRAVA = threading.Lock()
_CACHE_CONFIG_LEITURA_MAX = 16
_CACHE_CONFIG_LEITURA: dict[str, tuple[tuple[int, int, int, int, int], dict[str, Any]]] = {}


def _parsear_arquivo_config_leitura(arq: Path) -> dict[str, Any]:
    valores: dict[str, Any] = {}
    for linha in arq.read_text(encoding="utf-8").splitlines():
        limpa = linha.split("#", 1)[0].strip()
        if ":" not in limpa:
            continue
        chave, val = (p.strip() for p in limpa.split(":", 1))
        if chave == "leitor_unico":
            valores["leitor_unico"] = val.lower() in {"true", "1", "sim", "yes"}
        elif chave == "socket" and val:
            valores["socket"] = val.strip("'\"")
        elif chave == "prazo_ms" and val.isdigit():
            valores["prazo_ms"] = int(val)
    return valores


def _ler_arquivo_config_leitura_cacheado(arq: Path) -> dict[str, Any] | None:
    chave = str(arq)
    try:
        st = os.stat(arq)
    except OSError:
        with _CACHE_CONFIG_LEITURA_TRAVA:
            _CACHE_CONFIG_LEITURA.pop(chave, None)
        return None
    if not stat.S_ISREG(st.st_mode):
        with _CACHE_CONFIG_LEITURA_TRAVA:
            _CACHE_CONFIG_LEITURA.pop(chave, None)
        return None
    assinatura = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    with _CACHE_CONFIG_LEITURA_TRAVA:
        entrada = _CACHE_CONFIG_LEITURA.get(chave)
        if entrada is not None and entrada[0] == assinatura:
            return dict(entrada[1])
    try:
        valores = _parsear_arquivo_config_leitura(arq)
    except OSError:
        with _CACHE_CONFIG_LEITURA_TRAVA:
            _CACHE_CONFIG_LEITURA.pop(chave, None)
        return None
    with _CACHE_CONFIG_LEITURA_TRAVA:
        if len(_CACHE_CONFIG_LEITURA) >= _CACHE_CONFIG_LEITURA_MAX and chave not in _CACHE_CONFIG_LEITURA:
            _CACHE_CONFIG_LEITURA.pop(next(iter(_CACHE_CONFIG_LEITURA)))
        _CACHE_CONFIG_LEITURA[chave] = (assinatura, valores)
    return dict(valores)


def ler_config_leitura(
    raiz: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Lê `registro/leitura.yaml` na árvore servida (leitor-escritor ou harness) sem PyYAML."""
    amb = os.environ if env is None else env
    cfg: dict[str, Any] = {
        "leitor_unico": True,
        "socket": str(SOCKET_LEITOR_PADRAO),
        "prazo_ms": PRAZO_LEITOR_PADRAO_MS,
    }
    cands: list[Path] = []
    if amb.get("PF_LEITURA_CONFIG"):
        cands.append(Path(amb["PF_LEITURA_CONFIG"]))
        cfg["leitor_unico"] = False
    else:
        rel_env = (amb.get("PLATAFIRMA_RELEASE") or "").strip()
        if rel_env:
            rel_cur = Path(rel_env)
        else:
            raiz_env = (amb.get("PF_RELEASE_RAIZ") or amb.get("PLATAFIRMA_RELEASE_RAIZ") or "").strip()
            rel_cur = (Path(raiz_env) / "current") if raiz_env else Path("/opt/platafirma/current")
        cands.append(rel_cur / "leitor-escritor" / "registro" / "leitura.yaml")
        if raiz is not None:
            cands.append(raiz / "registro" / "leitura.yaml")
        cands.append(Path(__file__).resolve().parents[2] / "registro" / "leitura.yaml")
        cands.append(rel_cur / "harness" / "registro" / "leitura.yaml")

    for arq in cands:
        valores = _ler_arquivo_config_leitura_cacheado(arq)
        if valores is not None:
            cfg.update(valores)
            break

    if amb.get("PF_LEITOR_UNICO"):
        cfg["leitor_unico"] = amb["PF_LEITOR_UNICO"].strip().lower() in {"true", "1", "sim", "yes"}
    if amb.get("PF_LEITOR_SOCKET"):
        cfg["socket"] = amb["PF_LEITOR_SOCKET"].strip()
    return cfg


def sanitizar_recebido(valor: object) -> str:
    """Remove possíveis tokens/segredos inline e corta no teto seguro."""
    texto = "" if valor is None else str(valor)
    limpo = _RE_SEGREDO_INLINE.sub("[redigido]", texto)
    return cortar_recebido(limpo)


def _chave_hmac_cursor(segredo: bytes | None = None) -> bytes:
    if segredo is not None:
        return segredo
    env_chave = os.environ.get("PF_CURSOR_CHAVE", "")
    if env_chave:
        return hashlib.sha256(env_chave.encode("utf-8")).digest()
    return _SEGREDO_CURSOR_PROCESSO


def _b64url_encode(dados: bytes) -> str:
    return base64.urlsafe_b64encode(dados).rstrip(b"=").decode("ascii")


def _b64url_decode(texto: str) -> bytes:
    pad = "=" * (-len(texto) % 4)
    return base64.urlsafe_b64decode((texto + pad).encode("ascii"))


def calcular_query_hash(
    verbo: str,
    classe: str | None,
    filtros: Sequence[FiltroCatalogo],
    termo: str | None,
) -> str:
    """Calcula hash canônico SHA-256 dos filtros para amarração do cursor."""
    canon = {
        "verbo": verbo,
        "classe": classe or "",
        "filtros": sorted((f.tipo, f.nome, f.valor or "") for f in filtros),
        "termo": termo or "",
    }
    bruto = json.dumps(canon, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(bruto).hexdigest()


def assinar_cursor(cursor: CursorDecodificado, *, segredo: bytes | None = None) -> str:
    """Assina cursor opaco `v1.<carga>.<assinatura>` com HMAC-SHA256."""
    carga = {
        "sujeito": cursor.sujeito,
        "verbo": cursor.verbo,
        "classe": cursor.classe,
        "query_hash": cursor.query_hash,
        "versao_retrato": cursor.versao_retrato,
        "ultima_ordem": cursor.ultima_ordem,
        "ultima_chave": cursor.ultima_chave,
    }
    carga_b64 = _b64url_encode(json.dumps(carga, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    corpo = f"{VERSAO_CURSOR}.{carga_b64}".encode("ascii")
    mac = hmac.new(_chave_hmac_cursor(segredo), corpo, hashlib.sha256).digest()
    return f"{VERSAO_CURSOR}.{carga_b64}.{_b64url_encode(mac)}"


def _recusa_cursor_ilegivel(token: str) -> Recusa:
    return Recusa(
        saida=2,
        codigo="continuacao-ilegivel",
        onde="--cursor",
        recebido=sanitizar_recebido(token),
        regra="cursor-opaco-assinado",
        cura="use exatamente o cursor devolvido na página anterior ou omita --cursor",
        proximo="",
    )


def validar_cursor(
    token: str,
    *,
    sujeito: str,
    verbo: str,
    classe: str,
    query_hash: str,
    segredo: bytes | None = None,
) -> CursorDecodificado | Recusa:
    """Valida integridade HMAC e amarração do cursor ao pedido."""
    partes = token.split(".")
    if len(partes) != _PARTES_TOKEN_CURSOR or partes[0] != VERSAO_CURSOR:
        return _recusa_cursor_ilegivel(token)
    carga_b64, sig_b64 = partes[1], partes[2]
    try:
        corpo = f"{VERSAO_CURSOR}.{carga_b64}".encode("ascii")
        esperada = hmac.new(_chave_hmac_cursor(segredo), corpo, hashlib.sha256).digest()
        recebida = _b64url_decode(sig_b64)
        if not hmac.compare_digest(esperada, recebida):
            return _recusa_cursor_ilegivel(token)
        dados = json.loads(_b64url_decode(carga_b64).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return _recusa_cursor_ilegivel(token)

    campos_req = ("sujeito", "verbo", "classe", "query_hash", "versao_retrato", "ultima_ordem", "ultima_chave")
    if not isinstance(dados, dict) or any(k not in dados for k in campos_req):
        return _recusa_cursor_ilegivel(token)

    if (
        dados["sujeito"] != sujeito
        or dados["verbo"] != verbo
        or dados["classe"] != classe
        or dados["query_hash"] != query_hash
    ):
        return Recusa(
            saida=2,
            codigo="continuacao-divergente",
            onde="--cursor",
            recebido=sanitizar_recebido(token),
            regra="cursor-amarrado-ao-pedido",
            cura="repita a listagem com os mesmos filtros e sujeito ou reinicie sem --cursor",
            proximo=f"{verbo} listar {classe}".strip(),
        )

    return CursorDecodificado(
        versao_token=VERSAO_CURSOR,
        sujeito=str(dados["sujeito"]),
        verbo=str(dados["verbo"]),
        classe=str(dados["classe"]),
        query_hash=str(dados["query_hash"]),
        versao_retrato=str(dados["versao_retrato"]),
        ultima_ordem=dados["ultima_ordem"],
        ultima_chave=str(dados["ultima_chave"]),
    )


def ler_e_fechar_token_fd(env: Mapping[str, str]) -> bytes | None:
    """Consome e fecha `PF_TOKEN_FD` na largada quando presente."""
    fd_str = (env.get("PF_TOKEN_FD") or "").strip()
    if not fd_str or not fd_str.isdigit():
        return None
    fd = int(fd_str)
    if fd <= _FD_STDERR:
        return None
    try:
        with os.fdopen(fd, "rb", closefd=True) as fh:
            _ = fh.read(65_536)
    except OSError:
        return None
    return None


def extrair_contexto(env: Mapping[str, str], *, verbo: str) -> ContextoChamada:
    """Extrai ContextoChamada das variáveis de ambiente da sessão."""
    _ = ler_e_fechar_token_fd(env)
    sujeito = (env.get("PF_SUJEITO") or env.get("PF_CADEIRA") or env.get("USER") or "").strip()
    sessao_id = (env.get("PF_SESSAO_ID") or "").strip() or None
    ordem_id = (env.get("PF_ORDEM_ID") or "").strip() or None
    origem_aut = (env.get("PF_ORIGEM_AUTENTICADA") or "cli").strip()
    origem_dec = (env.get("PF_ORIGEM_DECLARADA") or origem_aut).strip()
    prazo_raw = (env.get("PF_PRAZO_MS") or "").strip()
    prazo_ms = int(prazo_raw) if prazo_raw.isdigit() and int(prazo_raw) > 0 else 30_000
    return ContextoChamada(
        sujeito_jwt=None,
        sujeito=sujeito,
        sessao_id=sessao_id,
        ordem_id=ordem_id,
        verbo=verbo,
        origem_autenticada=origem_aut,
        origem_declarada=origem_dec,
        prazo_ms=prazo_ms,
    )


def eh_caminho_solto(arg: str) -> bool:
    """Identifica argumento que é caminho físico de sistema de arquivos."""
    return (
        arg.startswith(("/", "./", "../", "~"))
        or arg in (".", "..")
        or bool(_RE_DRIVE_WIN.match(arg))
    )


_RE_URL_FIGURA = re.compile(
    r"^https?://casa\.platafirma\.org/figuras/([a-z0-9][a-z0-9-]{3,63})(?:[/?#][^!]*)?(![a-z0-9._/-]+)?$",
    re.IGNORECASE,
)
_RE_FIGURA_UUID = re.compile(
    r"^(?:figura|diagrama):([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(![a-z0-9._/-]+)?$",
    re.IGNORECASE,
)


def normalizar_chave_figura(chave: str) -> str:
    """Converte endereço publicado ou chave UUID de figura na chave lógica `desenho:<id>`."""
    limpa = chave.strip()
    m_url = _RE_URL_FIGURA.fullmatch(limpa)
    if m_url is not None:
        return f"desenho:{m_url.group(1).lower()}{m_url.group(2) or ''}"
    m_uuid = _RE_FIGURA_UUID.fullmatch(limpa)
    if m_uuid is not None:
        return f"desenho:{m_uuid.group(1).lower()}{m_uuid.group(2) or ''}"
    return chave


def validar_chave(
    chave: str, *, verbo: str, permitir_slug_curto: bool = False
) -> tuple[str | None, str | None, Recusa | None]:
    """Valida a gramática de chave e membro interno opcional (`<chave>!<membro>`)."""
    if not chave or not chave.strip():
        return None, None, Recusa(
            saida=2,
            codigo="chave-ausente",
            onde="chave",
            recebido=sanitizar_recebido(chave),
            regra="gramatica-de-chave",
            cura="informe uma chave lógica como <classe>:<slug>",
            proximo=f"{verbo} listar",
        )
    chave = normalizar_chave_figura(chave)
    if eh_caminho_solto(chave):
        m_tmp = _RE_CAMINHO_VAR_TMP.search(chave)
        if m_tmp and ".." not in m_tmp.group(1).split("/"):
            chave_sug = f"rascunho:{m_tmp.group(1)}"
            return None, None, Recusa(
                saida=2,
                codigo="caminho-solto-recusado",
                onde="chave",
                recebido=sanitizar_recebido(chave),
                regra="chave-logica-obrigatoria",
                cura="passe a chave lógica do rascunho (rascunho:<ordem_id>/<arquivo>) em vez de caminho físico em var/tmp/",
                proximo=f"{verbo} ler {chave_sug}",
            )
        return None, None, Recusa(
            saida=2,
            codigo="caminho-solto-recusado",
            onde="chave",
            recebido=sanitizar_recebido(chave),
            regra="chave-logica-obrigatoria",
            cura="passe a chave lógica do objeto em vez de caminho de sistema de arquivos",
            proximo="busca consultar",
        )

    base, membro = chave, None
    if "#" in chave:
        base, ancora = chave.split("#", 1)
        if not ancora or not _RE_SECAO.fullmatch(ancora) or "!" in base:
            return None, None, Recusa(
                saida=2,
                codigo="chave-mal-formada",
                onde=f"{verbo} ler",
                recebido=sanitizar_recebido(chave),
                regra="interface-de-verbo:busca#leitura-pela-chave",
                cura="Informe a âncora de seção no formato <classe>:<slug>#<secao>, sem '!' nem espaços.",
                proximo=f"{verbo} ler --help",
            )
    if "!" in base:
        base, membro = base.split("!", 1)
        if not membro or membro.startswith("/") or "\x00" in membro or ".." in membro.split("/"):
            return None, None, Recusa(
                saida=2,
                codigo="chave-mal-formada",
                onde="chave",
                recebido=sanitizar_recebido(chave),
                regra="membro-interno-posix",
                cura="use caminho relativo POSIX em <chave>!<membro> sem '/' inicial nem '..'",
                proximo=f"{verbo} ler {base}" if (_RE_CHAVE_CANONICA.match(base) or _RE_CHAVE_RASCUNHO.match(base)) else "",
            )

    if (
        _RE_CHAVE_CANONICA.match(base)
        or (_RE_CHAVE_RASCUNHO.match(base) and ".." not in base.split("/"))
        or (permitir_slug_curto and _RE_SLUG_CURTO.match(base))
    ):
        return base, membro, None

    return None, None, Recusa(
        saida=2,
        codigo="chave-mal-formada",
        onde=f"{verbo} ler",
        recebido=sanitizar_recebido(chave),
        regra="interface-de-verbo:busca#leitura-pela-chave",
        cura="Informe a chave lógica completa no formato <classe>:<slug>.",
        proximo=f"{verbo} ler --help",
    )


def _recusa_flag_invalida(onde: str, recebido: object, cura: str) -> Recusa:
    return Recusa(
        saida=2,
        codigo="flag-invalida",
        onde=onde,
        recebido=sanitizar_recebido(recebido),
        regra="valor-de-flag",
        cura=cura,
        proximo="",
    )


def _recusa_combinacao(onde: str, recebido: object, cura: str) -> Recusa:
    return Recusa(
        saida=2,
        codigo="combinacao-invalida",
        onde=onde,
        recebido=sanitizar_recebido(recebido),
        regra="combinacao-de-flags",
        cura=cura,
        proximo="",
    )


def parsear_faixa(
    valor: str, *, onde: str
) -> tuple[tuple[int, int | None] | None, int | None, Recusa | None]:
    """Analisa faixa base 1 inclusiva: N, N-M, N- ou -N."""
    s = valor.strip()
    if not s:
        return None, None, _recusa_flag_invalida(onde, valor, "informe N, N-M, N- ou -N (>= 1)")
    if s.startswith("-"):
        resto = s[1:]
        if resto.isdigit() and int(resto) >= 1:
            return None, int(resto), None
        return None, None, _recusa_flag_invalida(onde, valor, "cauda -N exige inteiro >= 1")
    if "-" in s:
        ini_s, fim_s = s.split("-", 1)
        if not ini_s.isdigit() or int(ini_s) < 1:
            return None, None, _recusa_flag_invalida(onde, valor, "início da faixa deve ser >= 1")
        ini = int(ini_s)
        if fim_s == "":
            return (ini, None), None, None
        if not fim_s.isdigit() or int(fim_s) < ini:
            return None, None, _recusa_flag_invalida(onde, valor, "fim da faixa deve ser >= início")
        return (ini, int(fim_s)), None, None
    if s.isdigit() and int(s) >= 1:
        n = int(s)
        return (n, n), None, None
    return None, None, _recusa_flag_invalida(onde, valor, "formato de faixa inválido (use N, N-M, N- ou -N)")


@dataclass
class _EstadoLer:
    posicionais: list[str] = field(default_factory=list)
    modo: ModoLeitura = "texto"
    linhas: tuple[int, int | None] | None = None
    cauda_linhas: int | None = None
    paginas: tuple[int, int | None] | None = None
    cauda_paginas: int | None = None
    offset: int | None = None
    max_bytes: int = field(default_factory=teto_pagina_leitura)
    max_bytes_explicito: bool = False
    inteiro: bool = False
    dpi: int = DPI_PADRAO
    dpi_explicito: bool = False
    encoding: str | None = None
    versao_pedida: str | None = None
    termo: str | None = None
    com_decisoes_ancestrais: bool = False
    como_json: bool = False
    verboso: bool = False
    avisos: list[str] = field(default_factory=list)
    erros: list[Recusa] = field(default_factory=list)


_FLAGS_VALOR_LER = frozenset(
    {
        "--linhas",
        "--paginas",
        "--offset",
        "--max-bytes",
        "--modo",
        "--dpi",
        "--encoding",
        "--versao",
        "--termo",
    }
)
_FLAGS_BOOL_LER = frozenset(
    {"--inteiro", "--com-decisoes-ancestrais", "--fichas", "--json", "--verboso"}
)


def _aplicar_flag_ler(est: _EstadoLer, flag: str, valor: str | None) -> None:
    if flag == "--fichas":
        # `busca ler shape:<classe> --fichas` vai pela forma ler_fichas_da_classe em bin/busca, antes desta borda;
        # aqui só chega por outro verbo ou combinado com recorte, e recusa em vez de ler a ficha da classe.
        est.erros.append(
            Recusa(
                saida=2,
                codigo="combinacao-invalida",
                onde="--fichas",
                recebido="--fichas",
                regra="interface-de-verbo:busca#leitura-pela-chave",
                cura="--fichas só vale em busca ler shape:<classe> --fichas [--json], sem recorte",
                proximo="busca ler shape:<classe> --fichas",
            )
        )
        return
    if flag == "--inteiro":
        est.inteiro = True
        return
    if flag == "--com-decisoes-ancestrais":
        est.com_decisoes_ancestrais = True
        return
    if flag == "--json":
        est.como_json = True
        return
    if flag == "--verboso":
        # Vale só na leitura do laudo gravado da ontologia; _parsear_ler recusa outra chave.
        est.verboso = True
        return
    if valor is None:
        est.erros.append(_recusa_flag_invalida(flag, "", f"{flag} exige um valor"))
        return
    _aplicar_flag_valor_ler(est, flag, valor)


def _aplicar_flag_valor_ler(est: _EstadoLer, flag: str, valor: str) -> None:
    if flag in ("--linhas", "--paginas"):
        faixa, cauda, err = parsear_faixa(valor, onde=flag)
        if err:
            est.erros.append(err)
        elif flag == "--linhas":
            est.linhas, est.cauda_linhas = faixa, cauda
        else:
            est.paginas, est.cauda_paginas = faixa, cauda
        return
    if flag == "--offset":
        if not valor.isdigit():
            est.erros.append(_recusa_flag_invalida("--offset", valor, "--offset exige inteiro >= 0"))
        else:
            est.offset = int(valor)
        return
    if flag == "--max-bytes":
        if not valor.lstrip("-").isdigit() or int(valor) <= 0:
            est.erros.append(_recusa_flag_invalida("--max-bytes", valor, "--max-bytes exige inteiro > 0"))
            return
        est.max_bytes_explicito = True
        n = int(valor)
        if n > ORCAMENTO_MAX:
            est.max_bytes = ORCAMENTO_MAX
            est.avisos.append(f"max_bytes reduzido para o teto de {ORCAMENTO_MAX} bytes")
        else:
            est.max_bytes = n
        return
    _aplicar_flag_extra_ler(est, flag, valor)


def _aplicar_flag_extra_ler(est: _EstadoLer, flag: str, valor: str) -> None:
    if flag == "--modo":
        if valor not in MODOS_VALIDOS:
            est.erros.append(_recusa_flag_invalida("--modo", valor, "use texto, pagina, sumario ou visivel"))
        else:
            est.modo = valor  # type: ignore[assignment]
    elif flag == "--dpi":
        est.dpi_explicito = True
        if not valor.isdigit() or not (DPI_MIN <= int(valor) <= DPI_MAX):
            est.erros.append(_recusa_flag_invalida("--dpi", valor, f"--dpi exige inteiro entre {DPI_MIN} e {DPI_MAX}"))
        else:
            est.dpi = int(valor)
    elif flag == "--encoding":
        try:
            codecs.lookup(valor)
            est.encoding = valor
        except LookupError:
            est.erros.append(_recusa_flag_invalida("--encoding", valor, "informe um codificador Python conhecido"))
    elif flag == "--versao":
        if not valor.strip():
            est.erros.append(_recusa_flag_invalida("--versao", valor, "--versao exige identificador não vazio"))
        else:
            est.versao_pedida = valor.strip()
    elif flag == "--termo":
        if not valor.strip():
            est.erros.append(_recusa_flag_invalida("--termo", valor, "--termo exige termo não vazio"))
        else:
            est.termo = valor.strip()


def _validar_combinacoes_ler(est: _EstadoLer) -> None:
    tem_linhas = est.linhas is not None or est.cauda_linhas is not None
    tem_paginas = est.paginas is not None or est.cauda_paginas is not None
    if tem_linhas and tem_paginas:
        est.erros.append(_recusa_combinacao("--linhas/--paginas", "--linhas + --paginas", "use apenas --linhas ou --paginas"))
    if tem_linhas and est.offset is not None:
        est.erros.append(_recusa_combinacao("--linhas/--offset", "--linhas + --offset", "use apenas --linhas ou --offset"))
    if est.dpi_explicito and est.modo != "pagina":
        est.erros.append(_recusa_combinacao("--dpi", f"--dpi {est.dpi} sem --modo pagina", "combine --dpi apenas com --modo pagina"))


def _extrair_chaves_ler(est: _EstadoLer, *, verbo: str) -> tuple[str | None, list[str], str | None]:
    if not est.posicionais:
        est.erros.append(
            Recusa(
                saida=2,
                codigo="argumento-ausente",
                onde="chave",
                recebido="",
                regra="chave-obrigatoria-no-ler",
                cura="informe ao menos uma chave lógica",
                proximo=f"{verbo} listar",
                fatos={"argumento": "<chave>"},
            )
        )
        return None, [], None

    classe: str | None = None
    brutas = list(est.posicionais)
    if (
        len(brutas) >= _MIN_POS_COM_CLASSE
        and ":" not in brutas[0]
        and not eh_caminho_solto(brutas[0])
        and _RE_SLUG_CURTO.match(brutas[0])
        and not eh_caminho_solto(brutas[1])
        and ":" not in brutas[1]
    ):
        classe = brutas[0]
        brutas = brutas[1:]

    chaves_ok: list[str] = []
    membro_unico: str | None = None
    for ch in brutas:
        ch_norm = normalizar_chave_figura(ch)
        base, mem, err = validar_chave(ch_norm, verbo=verbo, permitir_slug_curto=classe is not None)
        if err or base is None:
            if err:
                est.erros.append(err)
            continue
        chaves_ok.append(ch_norm)
        if mem is not None and membro_unico is None:
            membro_unico = mem
    return classe, chaves_ok, membro_unico


def _parsear_ler(argv: Sequence[str], *, verbo: str) -> PedidoLer:
    est = _EstadoLer()
    i = 0
    fim_flags = False
    while i < len(argv):
        tok = argv[i]
        if not fim_flags and tok == "--":
            fim_flags = True
            i += 1
            continue
        if not fim_flags and tok.startswith("-"):
            if tok in _FLAGS_BOOL_LER:
                _aplicar_flag_ler(est, tok, None)
                i += 1
            elif tok in _FLAGS_VALOR_LER:
                val = argv[i + 1] if i + 1 < len(argv) else None
                _aplicar_flag_ler(est, tok, val)
                i += 2 if val is not None else 1
            else:
                aceitas = sorted(_FLAGS_BOOL_LER | _FLAGS_VALOR_LER)
                flags_aceitas = ", ".join(aceitas)
                est.erros.append(
                    Recusa(
                        saida=2,
                        codigo="flag-desconhecida",
                        onde=f"{verbo} ler",
                        recebido=sanitizar_recebido(tok),
                        regra="flags-do-ato-ler",
                        cura=f"Remova a opção desconhecida e use apenas opções aceitas neste ato: {flags_aceitas}.",
                        proximo=f"{verbo} ler --help",
                        fatos={"flag": tok, "aceitas": aceitas},
                    )
                )
                i += 1
            continue
        est.posicionais.append(tok)
        i += 1

    _validar_combinacoes_ler(est)
    classe, chaves, membro = _extrair_chaves_ler(est, verbo=verbo)
    if est.verboso and chaves and not all(c.strip().startswith("laudo:ontologia:") for c in chaves):
        est.erros.append(
            _recusa_combinacao(
                "--verboso",
                " ".join(chaves),
                "--verboso vale só na leitura do laudo gravado da ontologia (laudo:ontologia:<uuid>)",
            )
        )
    if est.modo != "texto" and any("#" in c for c in chaves):
        est.erros.append(
            _recusa_combinacao(
                "--modo",
                f"--modo {est.modo} com #secao",
                "use âncora #secao apenas no modo texto",
            )
        )
    if est.erros:
        raise ErroBorda(est.erros)

    max_bytes = INTEIRO_MAX if (est.inteiro and not est.max_bytes_explicito) else est.max_bytes
    seletor = SeletorParte(
        modo=est.modo,
        linhas=est.linhas,
        cauda_linhas=est.cauda_linhas,
        paginas=est.paginas,
        cauda_paginas=est.cauda_paginas,
        offset=est.offset,
        max_bytes=max_bytes,
        inteiro=est.inteiro,
        dpi=est.dpi,
        encoding=est.encoding,
        versao_pedida=est.versao_pedida,
        membro=membro,
        termo=est.termo,
        com_decisoes_ancestrais=est.com_decisoes_ancestrais,
    )
    return PedidoLer(
        verbo=verbo,
        classe=classe,
        chaves=tuple(chaves),
        seletor=seletor,
        como_json=est.como_json,
        avisos_borda=tuple(est.avisos),
        verboso=est.verboso,
    )


@dataclass
class _EstadoListar:
    posicionais: list[str] = field(default_factory=list)
    filtros: list[FiltroCatalogo] = field(default_factory=list)
    termo: str | None = None
    limite: int = LIMITE_PADRAO
    cursor_raw: str | None = None
    como_json: bool = False
    avisos: list[str] = field(default_factory=list)
    erros: list[Recusa] = field(default_factory=list)


_FLAGS_VALOR_LISTAR = frozenset(
    {
        "--prop", "--sem-prop", "--ligacao", "--sem-ligacao", "--estado", "--filhas",
        "--aponta-para", "--capacidade", "--termo", "--limite", "--cursor",
    }
)


def _aplicar_flag_listar(est: _EstadoListar, flag: str, valor: str | None) -> None:
    if flag == "--json":
        est.como_json = True
        return
    if valor is None:
        est.erros.append(_recusa_flag_invalida(flag, "", f"{flag} exige um valor"))
        return
    if flag in ("--prop", "--ligacao"):
        if "=" not in valor or not valor.split("=", 1)[0].strip():
            est.erros.append(_recusa_flag_invalida(flag, valor, f"use {flag} <nome>=<valor>"))
            return
        nome, val = valor.split("=", 1)
        tipo: TipoFiltro = "prop" if flag == "--prop" else "ligacao"
        est.filtros.append(FiltroCatalogo(tipo=tipo, nome=nome.strip(), valor=val.strip()))
        return
    if flag in ("--sem-prop", "--sem-ligacao", "--estado", "--filhas", "--aponta-para", "--capacidade"):
        mapa: dict[str, TipoFiltro] = {
            "--sem-prop": "sem_prop",
            "--sem-ligacao": "sem_ligacao",
            "--estado": "estado",
            "--filhas": "filhas",
            "--aponta-para": "aponta_para",
            "--capacidade": "capacidade",
        }
        est.filtros.append(FiltroCatalogo(tipo=mapa[flag], nome=valor.strip(), valor=None))
        return
    if flag == "--termo":
        est.termo = valor
        return
    if flag == "--limite":
        if not valor.lstrip("-").isdigit() or int(valor) <= 0:
            est.erros.append(_recusa_flag_invalida("--limite", valor, "--limite exige inteiro > 0"))
            return
        n = int(valor)
        if n > LIMITE_MAX:
            est.limite = LIMITE_MAX
            est.avisos.append(f"limite reduzido para o teto de {LIMITE_MAX} itens")
        else:
            est.limite = n
        return
    if flag == "--cursor":
        est.cursor_raw = valor


def _parsear_listar(
    argv: Sequence[str],
    *,
    ctx: ContextoChamada,
    segredo_cursor: bytes | None = None,
    validar_hmac_cursor: bool = True,
) -> PedidoListar:
    est = _EstadoListar()
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--json":
            _aplicar_flag_listar(est, tok, None)
            i += 1
        elif tok == "--filhas":
            # Mesma gramática da borda do leitor: valor opcional (o slug da mãe em listar shape).
            if i + 1 < len(argv) and not argv[i + 1].startswith("-"):
                _aplicar_flag_listar(est, tok, argv[i + 1])
                i += 2
            else:
                _aplicar_flag_listar(est, tok, "sim")
                i += 1
        elif tok.startswith("--cursor="):
            _aplicar_flag_listar(est, "--cursor", tok.split("=", 1)[1])
            i += 1
        elif tok in _FLAGS_VALOR_LISTAR:
            val = argv[i + 1] if i + 1 < len(argv) else None
            _aplicar_flag_listar(est, tok, val)
            i += 2 if val is not None else 1
        elif tok.startswith("-"):
            aceitas = sorted({"--json"} | _FLAGS_VALOR_LISTAR)
            flags_aceitas = ", ".join(aceitas)
            est.erros.append(
                Recusa(
                    saida=2,
                    codigo="flag-desconhecida",
                    onde=f"{ctx.verbo} listar",
                    recebido=sanitizar_recebido(tok),
                    regra="flags-do-ato-listar",
                    cura=f"Remova a opção desconhecida e use apenas opções aceitas neste ato: {flags_aceitas}.",
                    proximo=f"{ctx.verbo} listar --help",
                    fatos={"flag": tok, "aceitas": aceitas},
                )
            )
            i += 1
        else:
            est.posicionais.append(tok)
            i += 1

    if len(est.posicionais) > 1:
        est.erros.append(
            Recusa(
                saida=2,
                codigo="argumento-excedente",
                onde="argumentos",
                recebido=sanitizar_recebido(" ".join(est.posicionais[1:])),
                regra="listar-sem-chaves-posicionais",
                cura="listar aceita no máximo o nome da classe em posição",
                proximo=f"{ctx.verbo} listar {est.posicionais[0]}",
                fatos={"excedente": " ".join(est.posicionais[1:]), "aceitos": "<classe>"},
            )
        )
    classe = est.posicionais[0] if est.posicionais else None
    if classe is None and est.cursor_raw is None and not est.erros:
        est.erros.append(
            Recusa(
                saida=2,
                codigo="argumento-ausente",
                onde=f"{ctx.verbo} listar",
                recebido="",
                regra="interface-de-verbo:busca#listagem-de-chaves",
                cura="Informe a classe a listar.",
                proximo=f"{ctx.verbo} listar --help",
                fatos={"argumento": "<classe>"},
            )
        )
    cursor_dec: CursorDecodificado | None = None
    if est.cursor_raw is not None:
        if not validar_hmac_cursor:
            if not est.cursor_raw.strip():
                est.erros.append(_recusa_cursor_ilegivel(est.cursor_raw))
        else:
            qhash = calcular_query_hash(ctx.verbo, classe, est.filtros, est.termo)
            res_cur = validar_cursor(
                est.cursor_raw,
                sujeito=ctx.sujeito,
                verbo=ctx.verbo,
                classe=classe or "",
                query_hash=qhash,
                segredo=segredo_cursor,
            )
            if isinstance(res_cur, Recusa):
                est.erros.append(res_cur)
            else:
                cursor_dec = res_cur

    if est.erros:
        raise ErroBorda(est.erros)

    return PedidoListar(
        verbo=ctx.verbo,
        classe=classe,
        filtros=tuple(est.filtros),
        termo=est.termo,
        limite=est.limite,
        cursor=cursor_dec,
        como_json=est.como_json,
        avisos_borda=tuple(est.avisos),
    )


def parsear_chamada_ler(
    argv: Sequence[str],
    env: Mapping[str, str],
    *,
    verbo: str = "busca",
    segredo_cursor: bytes | None = None,
    validar_hmac_cursor: bool = True,
) -> tuple[ContextoChamada, PedidoLer | PedidoListar]:
    """Converte `argv` e `env` em `ContextoChamada` + `PedidoLer|PedidoListar`."""
    ctx = extrair_contexto(env, verbo=verbo)
    if not argv:
        raise ErroBorda(
            [
                Recusa(
                    saida=2,
                    codigo="ato-nao-aceito",
                    onde="ato",
                    recebido="",
                    regra="forma-obrigatoria",
                    cura="informe a forma ler ou listar",
                    proximo=f"{verbo} listar",
                )
            ]
        )

    forma = argv[0]
    resto = argv[1:]
    if forma not in FORMAS_VALIDAS:
        raise ErroBorda(
            [
                Recusa(
                    saida=2,
                    codigo="ato-nao-aceito",
                    onde="ato",
                    recebido=sanitizar_recebido(forma),
                    regra="formas-do-ato-ler",
                    cura="use ler ou listar",
                    proximo=f"{verbo} ler",
                )
            ]
        )
    if forma == "ler":
        return ctx, _parsear_ler(resto, verbo=verbo)
    return ctx, _parsear_listar(
        resto,
        ctx=ctx,
        segredo_cursor=segredo_cursor,
        validar_hmac_cursor=validar_hmac_cursor,
    )
