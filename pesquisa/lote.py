"""Empacotador e publicador de lotes assinados (v1 e v2 particionado) em pf-coleta (#4787; #4849 t5).

Empacota um trabalho do depósito isolado (`/srv/platafirma/coleta/deposito/<slug>`)
e, sob pedido, derivados da bancada isolada (`saida/*` lidos via socket Unix) em
uma ou mais partes independentes de até 64 MiB (`dados.ndjson`, `manifesto.json` e
`manifesto.json.sig`), assinadas em Ed25519 via `ssh-keygen -Y` no namespace
`platafirma-coleta-lote`, em fluxo direto para arquivos temporários em disco.

Preserva `versao_formato=1` quando há parte única sem saídas da bancada nem
arquivos fatiados, e emite `versao_formato=2` com bloco `particao` (`conjunto_id`
UUID v7, `parte`, `total_partes`) quando particiona ou inclui a bancada.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from . import bancada
from .envelope import FalhaFonte, UsoInvalido

VERSAO_FORMATO = 1
VERSAO_FORMATO_V2 = 2
NAMESPACE_LOTE = "platafirma-coleta-lote"
COLETOR_PADRAO = "pf-coleta"
TROCA_DIR_PADRAO = "/srv/platafirma/coleta-troca"
CHAVE_PRIVADA_PADRAO = "/srv/platafirma/coleta/segredos/lote/coleta_ed25519"
ESTADO_LOTE_PADRAO = "/srv/platafirma/coleta/.lote_estado.json"
MAX_BYTES_LOTE_PADRAO = 64 * 1024 * 1024
MAX_FATIA_BRUTA_PADRAO = 32 * 1024 * 1024
MIN_FATIA_BRUTA = 1024
SSH_KEYGEN_TIMEOUT_S = 15.0
SUBPASTAS_TRABALHO = ("bruto", "derivado")
_MODO_DIR_HERDADO = 0o777
_MODO_ARQ_HERDADO = 0o666
_CHUNK_LEITURA = 65536
_MIN_TOKENS_FP = 2
_RE_TRABALHO_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_FLAGS_DIR_SEGURO = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FLAGS_ARQ_SEGURO = os.O_RDONLY | os.O_NOFOLLOW


class LeitorBancada(Protocol):
    """Interface de leitura confinada da saída da bancada (socket Unix ou injeção)."""

    def listar_saida(self, trabalho: str) -> list[dict[str, Any]]: ...

    def ler_saida_chunk(self, trabalho: str, caminho_rel: str, offset: int, tamanho: int) -> bytes: ...


class _LeitorBancadaSocket:
    def __init__(self, sock_path: str | Path | None = None) -> None:
        self._sock_path = sock_path

    def listar_saida(self, trabalho: str) -> list[dict[str, Any]]:
        return bancada.listar_saida(trabalho, sock_path=self._sock_path)

    def ler_saida_chunk(self, trabalho: str, caminho_rel: str, offset: int, tamanho: int) -> bytes:
        return bancada.ler_saida_chunk(
            trabalho,
            caminho_rel,
            offset=offset,
            tamanho=tamanho,
            sock_path=self._sock_path,
        )


@dataclass
class _ParteConstruida:
    indice: int
    arquivo_ndjson: Path
    bytes_ndjson: int = 0
    linhas: int = 0
    sha256: str = ""
    por_tipo: dict[str, int] = field(
        default_factory=lambda: {"manifesto": 0, "bruto": 0, "derivado": 0, "bancada": 0}
    )
    arquivos: int = 0
    bytes_arquivos: int = 0


@dataclass(frozen=True)
class _PartePreparada:
    indice: int
    id_lote: str
    nome_lote: str
    lote_anterior: str | None
    parcial_dir: Path
    final_dir: Path
    manifesto: dict[str, Any]


@dataclass(frozen=True)
class _ContextoPublicacao:
    slug: str
    troca_p: Path
    chave_p: Path
    estado_p: Path
    coletor: str
    namespace: str
    versao_pedida: int
    id_chave: str
    conjunto_id: str


def gerar_uuid_v7() -> str:
    """Gera identificador UUID v7 (RFC 9562) usando apenas a biblioteca padrão."""
    ts_ms = time.time_ns() // 1_000_000
    aleatorio = bytearray(os.urandom(10))
    aleatorio[0] = (aleatorio[0] & 0x0F) | 0x70
    aleatorio[2] = (aleatorio[2] & 0x3F) | 0x80
    bruto = ts_ms.to_bytes(6, "big") + bytes(aleatorio)
    return str(uuid.UUID(bytes=bruto))


def _recusar_constante_json(constante: str) -> Any:
    raise ValueError(f"constante-json-invalida:{constante}")


def _escrever_todos_fd(fd: int, conteudo: bytes) -> None:
    visao = memoryview(conteudo)
    escrito = 0
    while escrito < len(visao):
        n = os.write(fd, visao[escrito:])
        if n <= 0:
            raise OSError("escrita incompleta")
        escrito += n


def _gravar_arquivo_herdado(dir_fd: int, nome: str, conteudo: bytes) -> None:
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
    fd = os.open(nome, flags, _MODO_ARQ_HERDADO, dir_fd=dir_fd)
    try:
        _escrever_todos_fd(fd, conteudo)
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_diretorio(caminho: Path, *, ignorar_permissao: bool = False) -> None:
    try:
        fd = os.open(caminho, _FLAGS_DIR_SEGURO)
    except PermissionError:
        if ignorar_permissao:
            return
        raise
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class _ParticionadorNDJSON:
    """Escreve linhas NDJSON em fluxo direto para arquivos em disco respeitando `max_bytes_lote`."""

    def __init__(self, stage_dir: Path, max_bytes_lote: int) -> None:
        self.stage_dir = stage_dir
        self.max_bytes_lote = int(max_bytes_lote)
        self.stage_fd = os.open(stage_dir, _FLAGS_DIR_SEGURO)
        self.partes: list[_ParteConstruida] = []
        self.tem_bancada = False
        self.tem_fatia = False
        self._atual: _ParteConstruida | None = None
        self._fd_atual: int | None = None
        self._hasher_atual: Any = None

    def _fechar_parte_atual(self) -> None:
        if self._atual is None or self._fd_atual is None:
            return
        os.fsync(self._fd_atual)
        os.close(self._fd_atual)
        self._atual.sha256 = self._hasher_atual.hexdigest()
        self._atual = None
        self._fd_atual = None
        self._hasher_atual = None

    def _abrir_nova_parte(self) -> None:
        self._fechar_parte_atual()
        idx = len(self.partes) + 1
        nome = f"parte_{idx:04d}.ndjson"
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
        fd = os.open(nome, flags, _MODO_ARQ_HERDADO, dir_fd=self.stage_fd)
        parte = _ParteConstruida(indice=idx, arquivo_ndjson=self.stage_dir / nome)
        self.partes.append(parte)
        self._atual = parte
        self._fd_atual = fd
        self._hasher_atual = hashlib.sha256()

    def adicionar_linha(
        self,
        item: dict[str, Any],
        *,
        tipo: str,
        bytes_conteudo: int = 0,
        eh_fatia: bool = False,
    ) -> None:
        try:
            linha_b = (
                json.dumps(item, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise FalhaFonte("arquivo-invalido-no-deposito", detalhe=f"serializacao JSON falhou: {exc}") from exc

        if len(linha_b) > self.max_bytes_lote:
            raise FalhaFonte("lote-acima-do-teto", max_bytes=self.max_bytes_lote)
        if self._atual is None or (self._atual.bytes_ndjson + len(linha_b)) > self.max_bytes_lote:
            self._abrir_nova_parte()

        atual = self._atual
        fd_atual = self._fd_atual
        if atual is None or fd_atual is None:
            raise FalhaFonte("falha-assinatura-ou-publicacao", detalhe="parte NDJSON nao inicializada")
        _escrever_todos_fd(fd_atual, linha_b)
        self._hasher_atual.update(linha_b)
        atual.bytes_ndjson += len(linha_b)
        atual.linhas += 1
        atual.por_tipo[tipo] += 1
        if tipo != "manifesto":
            atual.arquivos += 1
            atual.bytes_arquivos += int(bytes_conteudo)
        if tipo == "bancada":
            self.tem_bancada = True
        if eh_fatia:
            self.tem_fatia = True

    def finalizar(self) -> list[_ParteConstruida]:
        self._fechar_parte_atual()
        return list(self.partes)

    def fechar(self) -> None:
        if self._fd_atual is not None:
            with contextlib.suppress(OSError):
                os.close(self._fd_atual)
            self._fd_atual = None
        if self.stage_fd >= 0:
            with contextlib.suppress(OSError):
                os.close(self.stage_fd)
            self.stage_fd = -1


def _calcular_max_fatia_bruta(max_bytes_lote: int) -> int:
    return min(MAX_FATIA_BRUTA_PADRAO, max(MIN_FATIA_BRUTA, int(max_bytes_lote) // 2))


def _medir_fd_em_fluxo(fd: int) -> tuple[int, str]:
    os.lseek(fd, 0, os.SEEK_SET)
    hasher = hashlib.sha256()
    total = 0
    while True:
        bloco = os.read(fd, _CHUNK_LEITURA)
        if not bloco:
            break
        total += len(bloco)
        hasher.update(bloco)
    os.lseek(fd, 0, os.SEEK_SET)
    return total, hasher.hexdigest()


def _ler_bloco_exato_fd(fd: int, tamanho: int) -> bytes:
    pedacos: list[bytes] = []
    restante = tamanho
    while restante > 0:
        bloco = os.read(fd, min(restante, _CHUNK_LEITURA))
        if not bloco:
            break
        pedacos.append(bloco)
        restante -= len(bloco)
    return b"".join(pedacos)


def _emitir_manifesto_em_fluxo(trab_fd: int, part: _ParticionadorNDJSON) -> None:
    try:
        fd = os.open("MANIFESTO.jsonl", _FLAGS_ARQ_SEGURO, dir_fd=trab_fd)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise FalhaFonte("arquivo-invalido-no-deposito", detalhe=f"MANIFESTO.jsonl: {exc.strerror or exc}") from exc

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise FalhaFonte("arquivo-invalido-no-deposito", detalhe="MANIFESTO.jsonl nao e arquivo regular")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            for idx, linha_b in enumerate(fh, start=1):
                try:
                    limpa = linha_b.decode("utf-8").strip()
                except UnicodeDecodeError as exc:
                    raise FalhaFonte(
                        "arquivo-invalido-no-deposito",
                        detalhe=f"MANIFESTO.jsonl linha {idx} nao e UTF-8 valido",
                    ) from exc
                if not limpa:
                    continue
                try:
                    obj = json.loads(limpa, parse_constant=_recusar_constante_json)
                except ValueError as exc:
                    raise FalhaFonte(
                        "arquivo-invalido-no-deposito",
                        detalhe=f"MANIFESTO.jsonl linha {idx}: {exc}",
                    ) from exc
                if not isinstance(obj, dict):
                    raise FalhaFonte(
                        "arquivo-invalido-no-deposito",
                        detalhe=f"MANIFESTO.jsonl linha {idx} nao e objeto",
                    )
                part.adicionar_linha({"tipo": "manifesto", "linha": idx, "registro": obj}, tipo="manifesto")
    finally:
        os.close(fd)


def _emitir_arquivo_deposito(
    sub_fd: int,
    sub: str,
    nome: str,
    part: _ParticionadorNDJSON,
    max_fatia_bruta: int,
) -> None:
    try:
        fd = os.open(nome, _FLAGS_ARQ_SEGURO, dir_fd=sub_fd)
    except OSError as exc:
        raise FalhaFonte("arquivo-invalido-no-deposito", detalhe=f"{nome}: {exc.strerror or exc}") from exc

    caminho_rel = f"{sub}/{nome}"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise FalhaFonte("arquivo-invalido-no-deposito", detalhe=f"{nome}: nao e arquivo regular")
        tamanho_total, sha_total = _medir_fd_em_fluxo(fd)
        if tamanho_total <= max_fatia_bruta:
            raw = _ler_bloco_exato_fd(fd, tamanho_total) if tamanho_total > 0 else b""
            part.adicionar_linha(
                {
                    "tipo": sub,
                    "caminho_rel": caminho_rel,
                    "tamanho": len(raw),
                    "sha256": sha_total,
                    "conteudo_b64": base64.b64encode(raw).decode("ascii"),
                },
                tipo=sub,
                bytes_conteudo=len(raw),
            )
            return

        total_fatias = (tamanho_total + max_fatia_bruta - 1) // max_fatia_bruta
        offset = 0
        for idx_fatia in range(1, total_fatias + 1):
            bloco = _ler_bloco_exato_fd(fd, min(max_fatia_bruta, tamanho_total - offset))
            part.adicionar_linha(
                {
                    "tipo": sub,
                    "caminho_rel": caminho_rel,
                    "tamanho": len(bloco),
                    "sha256": hashlib.sha256(bloco).hexdigest(),
                    "conteudo_b64": base64.b64encode(bloco).decode("ascii"),
                    "fatia": {
                        "indice": idx_fatia,
                        "total": total_fatias,
                        "offset": offset,
                        "tamanho_completo": tamanho_total,
                        "sha256_completo": sha_total,
                    },
                },
                tipo=sub,
                bytes_conteudo=len(bloco),
                eh_fatia=True,
            )
            offset += len(bloco)
    finally:
        os.close(fd)


def _emitir_subpasta_em_fluxo(
    trab_fd: int,
    sub: str,
    part: _ParticionadorNDJSON,
    max_fatia_bruta: int,
) -> None:
    try:
        sub_fd = os.open(sub, _FLAGS_DIR_SEGURO, dir_fd=trab_fd)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise FalhaFonte("arquivo-invalido-no-deposito", detalhe=f"{sub}: {exc.strerror or exc}") from exc
    try:
        for nome in sorted(os.listdir(sub_fd)):
            if nome.startswith("."):
                continue
            _emitir_arquivo_deposito(sub_fd, sub, nome, part, max_fatia_bruta)
    finally:
        os.close(sub_fd)


def _ler_fatia_bancada(
    leitor: LeitorBancada,
    slug: str,
    rel_saida: str,
    offset: int,
    tamanho: int,
) -> bytes:
    pedacos: list[bytes] = []
    restante = tamanho
    pos = offset
    while restante > 0:
        ped = min(restante, bancada.MAX_CHUNK_SAIDA_BYTES)
        bloco = leitor.ler_saida_chunk(slug, rel_saida, pos, ped)
        if not bloco:
            break
        pedacos.append(bloco)
        pos += len(bloco)
        restante -= len(bloco)
    return b"".join(pedacos)


def _emitir_bancada_em_fluxo(
    slug: str,
    leitor: LeitorBancada,
    part: _ParticionadorNDJSON,
    max_fatia_bruta: int,
) -> None:
    arquivos = leitor.listar_saida(slug)
    for info in sorted(arquivos, key=lambda x: str(x.get("caminho_rel") or "")):
        rel_saida = str(info.get("caminho_rel") or "").strip()
        tamanho_total = int(info.get("tamanho") or 0)
        sha_total = str(info.get("sha256") or "")
        if not rel_saida or tamanho_total < 0 or not sha_total:
            raise FalhaFonte("arquivo-invalido-na-bancada", detalhe=f"metadados invalidos: {rel_saida}")
        caminho_rel = f"bancada/{rel_saida}"

        if tamanho_total <= max_fatia_bruta:
            raw = _ler_fatia_bancada(leitor, slug, rel_saida, 0, tamanho_total) if tamanho_total > 0 else b""
            if len(raw) != tamanho_total or hashlib.sha256(raw).hexdigest() != sha_total:
                raise FalhaFonte("arquivo-invalido-na-bancada", detalhe=f"arquivo alterado em voo: {rel_saida}")
            part.adicionar_linha(
                {
                    "tipo": "bancada",
                    "caminho_rel": caminho_rel,
                    "tamanho": len(raw),
                    "sha256": sha_total,
                    "conteudo_b64": base64.b64encode(raw).decode("ascii"),
                },
                tipo="bancada",
                bytes_conteudo=len(raw),
            )
            continue

        total_fatias = (tamanho_total + max_fatia_bruta - 1) // max_fatia_bruta
        offset = 0
        hasher_comp = hashlib.sha256()
        for idx_fatia in range(1, total_fatias + 1):
            ped_tam = min(max_fatia_bruta, tamanho_total - offset)
            bloco = _ler_fatia_bancada(leitor, slug, rel_saida, offset, ped_tam)
            if len(bloco) != ped_tam:
                raise FalhaFonte("arquivo-invalido-na-bancada", detalhe=f"leitura truncada: {rel_saida}")
            hasher_comp.update(bloco)
            part.adicionar_linha(
                {
                    "tipo": "bancada",
                    "caminho_rel": caminho_rel,
                    "tamanho": len(bloco),
                    "sha256": hashlib.sha256(bloco).hexdigest(),
                    "conteudo_b64": base64.b64encode(bloco).decode("ascii"),
                    "fatia": {
                        "indice": idx_fatia,
                        "total": total_fatias,
                        "offset": offset,
                        "tamanho_completo": tamanho_total,
                        "sha256_completo": sha_total,
                    },
                },
                tipo="bancada",
                bytes_conteudo=len(bloco),
                eh_fatia=True,
            )
            offset += len(bloco)
        if hasher_comp.hexdigest() != sha_total:
            raise FalhaFonte("arquivo-invalido-na-bancada", detalhe=f"sha256 divergiu na bancada: {rel_saida}")


def _abrir_deposito_trabalho_opcional(raiz_deposito: Path, slug: str) -> int | None:
    try:
        raiz_fd = os.open(raiz_deposito, _FLAGS_DIR_SEGURO)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise FalhaFonte("arquivo-invalido-no-deposito", detalhe=f"deposito: {exc.strerror or exc}") from exc
    try:
        try:
            return os.open(slug, _FLAGS_DIR_SEGURO, dir_fd=raiz_fd)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise FalhaFonte("arquivo-invalido-no-deposito", detalhe=f"{slug}: {exc.strerror or exc}") from exc
    finally:
        os.close(raiz_fd)


def _obter_id_chave(chave_privada: Path) -> str:
    try:
        fd = os.open(chave_privada, _FLAGS_ARQ_SEGURO)
    except OSError as exc:
        raise FalhaFonte("falha-assinatura-ou-publicacao", detalhe=f"chave privada inacessivel: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise FalhaFonte("falha-assinatura-ou-publicacao", detalhe="chave privada nao e arquivo regular")
    finally:
        os.close(fd)

    ssh_keygen = shutil.which("ssh-keygen") or "/usr/bin/ssh-keygen"
    try:
        cp = subprocess.run(
            [ssh_keygen, "-lf", str(chave_privada)],
            capture_output=True,
            text=True,
            timeout=SSH_KEYGEN_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise FalhaFonte("falha-assinatura-ou-publicacao", detalhe=f"ssh-keygen -lf falhou: {exc}") from exc
    if cp.returncode != 0:
        raise FalhaFonte("falha-assinatura-ou-publicacao", detalhe=(cp.stderr or cp.stdout).strip()[:200])
    tokens = cp.stdout.strip().split()
    if len(tokens) < _MIN_TOKENS_FP:
        raise FalhaFonte("falha-assinatura-ou-publicacao", detalhe="impressao digital da chave ausente")
    return tokens[1]


def _ler_lote_anterior(estado_lote: Path) -> str | None:
    try:
        bruto = estado_lote.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise FalhaFonte("falha-assinatura-ou-publicacao", detalhe=f"leitura estado_lote falhou: {exc}") from exc
    try:
        dados = json.loads(bruto)
    except ValueError:
        return None
    val = dados.get("ultimo_id_lote") if isinstance(dados, dict) else None
    return str(val) if isinstance(val, str) and val else None


def _gravar_estado_lote(estado_lote: Path, id_lote: str, nome_lote: str, gerado_em: str) -> None:
    estado_lote.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {"ultimo_id_lote": id_lote, "ultimo_lote": nome_lote, "atualizado_em": gerado_em},
        ensure_ascii=False,
        allow_nan=False,
        indent=2,
    ) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".lote_estado.", dir=str(estado_lote.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, estado_lote)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _assinar_manifesto(chave_privada: Path, namespace: str, manifesto_path: Path) -> None:
    ssh_keygen = shutil.which("ssh-keygen") or "/usr/bin/ssh-keygen"
    try:
        cp = subprocess.run(
            [ssh_keygen, "-Y", "sign", "-f", str(chave_privada), "-n", namespace, str(manifesto_path)],
            capture_output=True,
            text=True,
            timeout=SSH_KEYGEN_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise FalhaFonte("falha-assinatura-ou-publicacao", detalhe=f"ssh-keygen -Y sign falhou: {exc}") from exc
    if cp.returncode != 0:
        detalhe = (cp.stderr or cp.stdout or f"exit {cp.returncode}").strip()[:200]
        raise FalhaFonte("falha-assinatura-ou-publicacao", detalhe=detalhe)

    sig_path = manifesto_path.with_name(f"{manifesto_path.name}.sig")
    try:
        fd = os.open(sig_path, _FLAGS_ARQ_SEGURO)
    except OSError as exc:
        raise FalhaFonte("falha-assinatura-ou-publicacao", detalhe=f"assinatura ausente: {exc}") from exc
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _montar_manifesto_parte(
    ctx: _ContextoPublicacao,
    parte: _ParteConstruida,
    *,
    versao_efetiva: int,
    total_partes: int,
    id_lote: str,
    lote_anterior: str | None,
    agora: datetime,
) -> dict[str, Any]:
    por_tipo = (
        dict(parte.por_tipo)
        if versao_efetiva == VERSAO_FORMATO_V2
        else {k: parte.por_tipo[k] for k in ("manifesto", "bruto", "derivado")}
    )
    manifesto: dict[str, Any] = {
        "versao_formato": versao_efetiva,
        "id_lote": id_lote,
        "data_referencia": agora.strftime("%Y-%m-%d"),
        "gerado_em": agora.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "coletor": ctx.coletor,
        "trabalho": ctx.slug,
        "id_chave": ctx.id_chave,
        "lote_anterior": lote_anterior,
        "dados": {
            "arquivo": "dados.ndjson",
            "bytes": parte.bytes_ndjson,
            "sha256": parte.sha256,
            "linhas": parte.linhas,
        },
        "contagem": {
            "por_tipo": por_tipo,
            "arquivos": parte.arquivos,
            "bytes": parte.bytes_arquivos,
        },
    }
    if versao_efetiva == VERSAO_FORMATO_V2:
        manifesto["particao"] = {
            "conjunto_id": ctx.conjunto_id,
            "parte": parte.indice,
            "total_partes": total_partes,
        }
    return manifesto


def _preparar_e_assinar_partes(
    ctx: _ContextoPublicacao,
    partes: list[_ParteConstruida],
    *,
    versao_efetiva: int,
    lote_anterior_inicial: str | None,
) -> list[_PartePreparada]:
    preparadas: list[_PartePreparada] = []
    lote_ant = lote_anterior_inicial
    total_partes = len(partes)
    try:
        for parte in partes:
            id_lote = gerar_uuid_v7()
            agora = datetime.now(timezone.utc)
            nome_lote = f"lote_{agora.strftime('%Y%m%d')}_{id_lote}"
            manifesto = _montar_manifesto_parte(
                ctx,
                parte,
                versao_efetiva=versao_efetiva,
                total_partes=total_partes,
                id_lote=id_lote,
                lote_anterior=lote_ant,
                agora=agora,
            )
            manifesto_bytes = (
                json.dumps(manifesto, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True) + "\n"
            ).encode("utf-8")

            parcial_dir = ctx.troca_p / f".parcial_{id_lote}"
            final_dir = ctx.troca_p / nome_lote
            os.mkdir(parcial_dir, _MODO_DIR_HERDADO)
            preparada = _PartePreparada(
                indice=parte.indice,
                id_lote=id_lote,
                nome_lote=nome_lote,
                lote_anterior=lote_ant,
                parcial_dir=parcial_dir,
                final_dir=final_dir,
                manifesto=manifesto,
            )
            preparadas.append(preparada)

            parcial_fd = os.open(parcial_dir, _FLAGS_DIR_SEGURO)
            try:
                os.replace(parte.arquivo_ndjson, parcial_dir / "dados.ndjson")
                _gravar_arquivo_herdado(parcial_fd, "manifesto.json", manifesto_bytes)
                _assinar_manifesto(ctx.chave_p, ctx.namespace, parcial_dir / "manifesto.json")
                os.fsync(parcial_fd)
            finally:
                os.close(parcial_fd)
            lote_ant = id_lote
        return preparadas
    except FalhaFonte:
        for p in preparadas:
            shutil.rmtree(p.parcial_dir, ignore_errors=True)
        raise
    except OSError as exc:
        for p in preparadas:
            shutil.rmtree(p.parcial_dir, ignore_errors=True)
        raise FalhaFonte("falha-assinatura-ou-publicacao", detalhe=str(exc)[:200]) from exc


def _empacotar_em_stage(
    raiz_deposito: Path,
    slug: str,
    stage_dir: Path,
    *,
    max_bytes_lote: int,
    incluir_bancada: bool,
    leitor_bancada: LeitorBancada | None,
) -> tuple[list[_ParteConstruida], bool, bool]:
    max_fatia = _calcular_max_fatia_bruta(max_bytes_lote)
    part = _ParticionadorNDJSON(stage_dir, max_bytes_lote)
    try:
        trab_fd = _abrir_deposito_trabalho_opcional(raiz_deposito, slug)
        if trab_fd is not None:
            try:
                _emitir_manifesto_em_fluxo(trab_fd, part)
                _emitir_subpasta_em_fluxo(trab_fd, "bruto", part, max_fatia)
                _emitir_subpasta_em_fluxo(trab_fd, "derivado", part, max_fatia)
            finally:
                os.close(trab_fd)

        if incluir_bancada:
            leitor = leitor_bancada or _LeitorBancadaSocket()
            _emitir_bancada_em_fluxo(slug, leitor, part, max_fatia)

        partes = part.finalizar()
        if not partes:
            raise FalhaFonte("trabalho-vazio-ou-inexistente", trabalho=slug)
        return partes, part.tem_bancada, part.tem_fatia
    finally:
        part.fechar()


def _montar_resumo_publicacao(
    preparadas: list[_PartePreparada],
    *,
    ctx: _ContextoPublicacao,
    versao_efetiva: int,
    incluiu_bancada: bool,
) -> dict[str, Any]:
    primeira = preparadas[0]
    total_partes = len(preparadas)
    por_tipo_agg = {"manifesto": 0, "bruto": 0, "derivado": 0}
    if versao_efetiva == VERSAO_FORMATO_V2:
        por_tipo_agg["bancada"] = 0
    total_arqs = 0
    total_bytes_arqs = 0
    total_bytes_ndjson = 0
    total_linhas = 0
    partes_resumo: list[dict[str, Any]] = []

    for p in preparadas:
        cont = p.manifesto["contagem"]
        for k, v in cont["por_tipo"].items():
            por_tipo_agg[k] = por_tipo_agg.get(k, 0) + int(v)
        total_arqs += int(cont["arquivos"])
        total_bytes_arqs += int(cont["bytes"])
        total_bytes_ndjson += int(p.manifesto["dados"]["bytes"])
        total_linhas += int(p.manifesto["dados"]["linhas"])
        partes_resumo.append(
            {
                "parte": p.indice,
                "total_partes": total_partes,
                "lote": p.nome_lote,
                "id_lote": p.id_lote,
                "lote_anterior": p.lote_anterior,
                "dados": p.manifesto["dados"],
                "contagem": cont,
            }
        )

    dados_resumo = (
        primeira.manifesto["dados"]
        if total_partes == 1
        else {"arquivo": "dados.ndjson", "bytes": total_bytes_ndjson, "linhas": total_linhas}
    )
    return {
        "lote": primeira.nome_lote,
        "id_lote": primeira.id_lote,
        "lote_anterior": primeira.lote_anterior,
        "conjunto_id": ctx.conjunto_id if versao_efetiva == VERSAO_FORMATO_V2 else None,
        "total_partes": total_partes,
        "incluiu_bancada": incluiu_bancada,
        "partes": partes_resumo,
        "data_referencia": primeira.manifesto["data_referencia"],
        "gerado_em": primeira.manifesto["gerado_em"],
        "coletor": ctx.coletor,
        "id_chave": ctx.id_chave,
        "versao_formato": versao_efetiva,
        "dados": dados_resumo,
        "contagem": {
            "por_tipo": por_tipo_agg,
            "arquivos": total_arqs,
            "bytes": total_bytes_arqs,
        },
    }


def publicar_lote(  # noqa: PLR0913 — contrato público retrocompatível com parâmetros opcionais nomeados
    raiz_deposito: Path | str,
    slug_trabalho: str,
    *,
    dir_troca: Path | str | None = None,
    chave_privada: Path | str | None = None,
    estado_lote: Path | str | None = None,
    coletor: str = COLETOR_PADRAO,
    versao_formato: int = VERSAO_FORMATO,
    namespace: str = NAMESPACE_LOTE,
    max_bytes_lote: int = MAX_BYTES_LOTE_PADRAO,
    incluir_bancada: bool = False,
    leitor_bancada: LeitorBancada | None = None,
) -> dict[str, Any]:
    """Empacota em fluxo, assina e publica atomicamente lote v1 ou particionado v2 na área de troca."""
    slug = (slug_trabalho or "").strip()
    if not slug or not _RE_TRABALHO_OK.fullmatch(slug) or ".." in slug:
        raise UsoInvalido("trabalho-invalido")

    troca_p = Path(dir_troca or os.environ.get("PF_COLETA_TROCA_DIR") or TROCA_DIR_PADRAO)
    chave_p = Path(chave_privada or os.environ.get("PF_COLETA_CHAVE_PRIVADA") or CHAVE_PRIVADA_PADRAO)
    estado_p = Path(estado_lote or os.environ.get("PF_COLETA_ESTADO_LOTE") or ESTADO_LOTE_PADRAO)
    conjunto_id = gerar_uuid_v7()

    stage_dir = troca_p / f".parcial_stage_{conjunto_id}"
    try:
        os.mkdir(stage_dir, _MODO_DIR_HERDADO)
    except OSError as exc:
        raise FalhaFonte("falha-assinatura-ou-publicacao", detalhe=f"stage troca falhou: {exc}") from exc

    try:
        partes, tem_bancada, tem_fatia = _empacotar_em_stage(
            Path(raiz_deposito),
            slug,
            stage_dir,
            max_bytes_lote=max_bytes_lote,
            incluir_bancada=incluir_bancada,
            leitor_bancada=leitor_bancada,
        )
        id_chave = _obter_id_chave(chave_p)
        precisa_v2 = (
            versao_formato == VERSAO_FORMATO_V2
            or len(partes) > 1
            or tem_bancada
            or tem_fatia
        )
        versao_efetiva = VERSAO_FORMATO_V2 if precisa_v2 else VERSAO_FORMATO
        ctx = _ContextoPublicacao(
            slug=slug,
            troca_p=troca_p,
            chave_p=chave_p,
            estado_p=estado_p,
            coletor=coletor,
            namespace=namespace,
            versao_pedida=versao_formato,
            id_chave=id_chave,
            conjunto_id=conjunto_id,
        )

        estado_p.parent.mkdir(parents=True, exist_ok=True)
        lock_path = estado_p.with_name(f"{estado_p.name}.lock")
        try:
            lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        except OSError as exc:
            raise FalhaFonte("falha-assinatura-ou-publicacao", detalhe=f"trava estado_lote falhou: {exc}") from exc

        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            lote_ant = _ler_lote_anterior(estado_p)
            preparadas = _preparar_e_assinar_partes(
                ctx,
                partes,
                versao_efetiva=versao_efetiva,
                lote_anterior_inicial=lote_ant,
            )
            try:
                for p in preparadas:
                    os.rename(p.parcial_dir, p.final_dir)
                _fsync_diretorio(troca_p, ignorar_permissao=True)
            except OSError as exc:
                for p in preparadas:
                    shutil.rmtree(p.parcial_dir, ignore_errors=True)
                raise FalhaFonte("falha-assinatura-ou-publicacao", detalhe=str(exc)[:200]) from exc

            ultima = preparadas[-1]
            _gravar_estado_lote(estado_p, ultima.id_lote, ultima.nome_lote, ultima.manifesto["gerado_em"])
        finally:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)

    return _montar_resumo_publicacao(
        preparadas,
        ctx=ctx,
        versao_efetiva=versao_efetiva,
        incluiu_bancada=tem_bancada,
    )
