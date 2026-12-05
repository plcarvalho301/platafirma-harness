"""Empacotador e publicador de lote assinado na conta isolada pf-coleta (#4787).

Empacota um trabalho do depósito isolado (`/srv/platafirma/coleta/deposito/<slug>`)
em um pacote fechado de exatamente três arquivos regulares (`dados.ndjson`,
`manifesto.json` e `manifesto.json.sig`), assinado por Ed25519 via `ssh-keygen -Y`
no namespace `platafirma-coleta-lote`, e publica atomicamente na área de troca
por meio de diretório provisório `.parcial_<id_lote>`.
"""

from __future__ import annotations

import base64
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
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .envelope import FalhaFonte, UsoInvalido

VERSAO_FORMATO = 1
NAMESPACE_LOTE = "platafirma-coleta-lote"
COLETOR_PADRAO = "pf-coleta"
TROCA_DIR_PADRAO = "/srv/platafirma/coleta-troca"
CHAVE_PRIVADA_PADRAO = "/srv/platafirma/coleta/segredos/lote/coleta_ed25519"
ESTADO_LOTE_PADRAO = "/srv/platafirma/coleta/.lote_estado.json"
MAX_BYTES_LOTE_PADRAO = 64 * 1024 * 1024
SSH_KEYGEN_TIMEOUT_S = 15.0
SUBPASTAS_TRABALHO = ("bruto", "derivado")
_MODO_DIR_HERDADO = 0o777
_MODO_ARQ_HERDADO = 0o666
_CHUNK_LEITURA = 65536
_MIN_TOKENS_FP = 2
_RE_TRABALHO_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_FLAGS_DIR_SEGURO = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FLAGS_ARQ_SEGURO = os.O_RDONLY | os.O_NOFOLLOW


@dataclass(frozen=True)
class _PacoteTroca:
    dir_troca: Path
    parcial_dir: Path
    final_dir: Path
    dados_bytes: bytes
    manifesto_bytes: bytes
    chave_privada: Path
    namespace: str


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


def _ler_arquivo_regular_fd(dir_fd: int, nome: str, max_bytes: int) -> bytes:
    try:
        fd = os.open(nome, _FLAGS_ARQ_SEGURO, dir_fd=dir_fd)
    except OSError as exc:
        raise FalhaFonte("arquivo-invalido-no-deposito", detalhe=f"{nome}: {exc.strerror or exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise FalhaFonte("arquivo-invalido-no-deposito", detalhe=f"{nome}: nao e arquivo regular")
        if st.st_size > max_bytes:
            raise FalhaFonte("lote-acima-do-teto", max_bytes=max_bytes)
        pedacos: list[bytes] = []
        lidos = 0
        while True:
            bloco = os.read(fd, _CHUNK_LEITURA)
            if not bloco:
                break
            lidos += len(bloco)
            if lidos > max_bytes:
                raise FalhaFonte("lote-acima-do-teto", max_bytes=max_bytes)
            pedacos.append(bloco)
        return b"".join(pedacos)
    finally:
        os.close(fd)


def _parsear_linhas_manifesto(texto: str) -> list[dict[str, Any]]:
    registros: list[dict[str, Any]] = []
    for idx, linha in enumerate(texto.splitlines(), start=1):
        limpa = linha.strip()
        if not limpa:
            continue
        try:
            obj = json.loads(limpa, parse_constant=_recusar_constante_json)
        except ValueError as exc:
            raise FalhaFonte("arquivo-invalido-no-deposito", detalhe=f"MANIFESTO.jsonl linha {idx}: {exc}") from exc
        if not isinstance(obj, dict):
            raise FalhaFonte("arquivo-invalido-no-deposito", detalhe=f"MANIFESTO.jsonl linha {idx} nao e objeto")
        registros.append({"tipo": "manifesto", "linha": idx, "registro": obj})
    return registros


def _coletar_manifesto(trab_fd: int, max_bytes_lote: int) -> list[dict[str, Any]]:
    try:
        fd = os.open("MANIFESTO.jsonl", _FLAGS_ARQ_SEGURO, dir_fd=trab_fd)
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise FalhaFonte("arquivo-invalido-no-deposito", detalhe=f"MANIFESTO.jsonl: {exc.strerror or exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise FalhaFonte("arquivo-invalido-no-deposito", detalhe="MANIFESTO.jsonl nao e arquivo regular")
        if st.st_size > max_bytes_lote:
            raise FalhaFonte("lote-acima-do-teto", max_bytes=max_bytes_lote)
        bruto = os.read(fd, max_bytes_lote + 1)
        if len(bruto) > max_bytes_lote:
            raise FalhaFonte("lote-acima-do-teto", max_bytes=max_bytes_lote)
    finally:
        os.close(fd)
    try:
        texto = bruto.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FalhaFonte("arquivo-invalido-no-deposito", detalhe="MANIFESTO.jsonl nao e UTF-8 valido") from exc
    return _parsear_linhas_manifesto(texto)


def _coletar_subpasta(trab_fd: int, sub: str, max_bytes_lote: int) -> tuple[list[dict[str, Any]], int]:
    try:
        sub_fd = os.open(sub, _FLAGS_DIR_SEGURO, dir_fd=trab_fd)
    except FileNotFoundError:
        return [], 0
    except OSError as exc:
        raise FalhaFonte("arquivo-invalido-no-deposito", detalhe=f"{sub}: {exc.strerror or exc}") from exc

    itens: list[dict[str, Any]] = []
    bytes_arqs = 0
    try:
        for nome in sorted(os.listdir(sub_fd)):
            if nome.startswith("."):
                continue
            raw = _ler_arquivo_regular_fd(sub_fd, nome, max_bytes_lote)
            bytes_arqs += len(raw)
            if bytes_arqs > max_bytes_lote:
                raise FalhaFonte("lote-acima-do-teto", max_bytes=max_bytes_lote)
            itens.append(
                {
                    "tipo": sub,
                    "caminho_rel": f"{sub}/{nome}",
                    "tamanho": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "conteudo_b64": base64.b64encode(raw).decode("ascii"),
                }
            )
    finally:
        os.close(sub_fd)
    return itens, bytes_arqs


def _montar_dados_ndjson(
    raiz_deposito: Path,
    slug: str,
    max_bytes_lote: int,
) -> tuple[bytes, str, int, dict[str, Any]]:
    try:
        raiz_fd = os.open(raiz_deposito, _FLAGS_DIR_SEGURO)
    except FileNotFoundError as exc:
        raise FalhaFonte("trabalho-vazio-ou-inexistente", trabalho=slug) from exc
    except OSError as exc:
        raise FalhaFonte("arquivo-invalido-no-deposito", detalhe=f"deposito: {exc.strerror or exc}") from exc

    try:
        try:
            trab_fd = os.open(slug, _FLAGS_DIR_SEGURO, dir_fd=raiz_fd)
        except FileNotFoundError as exc:
            raise FalhaFonte("trabalho-vazio-ou-inexistente", trabalho=slug) from exc
        except OSError as exc:
            raise FalhaFonte("arquivo-invalido-no-deposito", detalhe=f"{slug}: {exc.strerror or exc}") from exc
    finally:
        os.close(raiz_fd)

    try:
        linhas_manifesto = _coletar_manifesto(trab_fd, max_bytes_lote)
        linhas_bruto, bytes_bruto = _coletar_subpasta(trab_fd, "bruto", max_bytes_lote)
        linhas_derivado, bytes_derivado = _coletar_subpasta(trab_fd, "derivado", max_bytes_lote)
    finally:
        os.close(trab_fd)

    todas = [*linhas_manifesto, *linhas_bruto, *linhas_derivado]
    if not todas:
        raise FalhaFonte("trabalho-vazio-ou-inexistente", trabalho=slug)

    partes: list[bytes] = []
    hasher = hashlib.sha256()
    total_bytes = 0
    for item in todas:
        try:
            linha_b = (json.dumps(item, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise FalhaFonte("arquivo-invalido-no-deposito", detalhe=f"serializacao JSON falhou: {exc}") from exc
        total_bytes += len(linha_b)
        if total_bytes > max_bytes_lote:
            raise FalhaFonte("lote-acima-do-teto", max_bytes=max_bytes_lote)
        hasher.update(linha_b)
        partes.append(linha_b)

    contagem = {
        "por_tipo": {
            "manifesto": len(linhas_manifesto),
            "bruto": len(linhas_bruto),
            "derivado": len(linhas_derivado),
        },
        "arquivos": len(linhas_bruto) + len(linhas_derivado),
        "bytes": bytes_bruto + bytes_derivado,
    }
    return b"".join(partes), hasher.hexdigest(), len(todas), contagem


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


def _gravar_arquivo_herdado(dir_fd: int, nome: str, conteudo: bytes) -> None:
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
    fd = os.open(nome, flags, _MODO_ARQ_HERDADO, dir_fd=dir_fd)
    try:
        visao = memoryview(conteudo)
        escrito = 0
        while escrito < len(visao):
            n = os.write(fd, visao[escrito:])
            if n <= 0:
                raise OSError("escrita incompleta")
            escrito += n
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


def _publicar_na_troca(pacote: _PacoteTroca) -> None:
    criou_parcial = False
    try:
        os.mkdir(pacote.parcial_dir, _MODO_DIR_HERDADO)
        criou_parcial = True
        parcial_fd = os.open(pacote.parcial_dir, _FLAGS_DIR_SEGURO)
        try:
            _gravar_arquivo_herdado(parcial_fd, "dados.ndjson", pacote.dados_bytes)
            _gravar_arquivo_herdado(parcial_fd, "manifesto.json", pacote.manifesto_bytes)
            _assinar_manifesto(pacote.chave_privada, pacote.namespace, pacote.parcial_dir / "manifesto.json")
            os.fsync(parcial_fd)
        finally:
            os.close(parcial_fd)
        os.rename(pacote.parcial_dir, pacote.final_dir)
        criou_parcial = False
        _fsync_diretorio(pacote.dir_troca, ignorar_permissao=True)
    except FalhaFonte:
        if criou_parcial:
            shutil.rmtree(pacote.parcial_dir, ignore_errors=True)
        raise
    except OSError as exc:
        if criou_parcial:
            shutil.rmtree(pacote.parcial_dir, ignore_errors=True)
        raise FalhaFonte("falha-assinatura-ou-publicacao", detalhe=str(exc)[:200]) from exc


def publicar_lote(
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
) -> dict[str, Any]:
    """Empacota, assina e publica atomicamente um lote de um trabalho na área de troca."""
    slug = (slug_trabalho or "").strip()
    if not slug or not _RE_TRABALHO_OK.fullmatch(slug) or ".." in slug:
        raise UsoInvalido("trabalho-invalido")

    troca_p = Path(dir_troca or os.environ.get("PF_COLETA_TROCA_DIR") or TROCA_DIR_PADRAO)
    chave_p = Path(chave_privada or os.environ.get("PF_COLETA_CHAVE_PRIVADA") or CHAVE_PRIVADA_PADRAO)
    estado_p = Path(estado_lote or os.environ.get("PF_COLETA_ESTADO_LOTE") or ESTADO_LOTE_PADRAO)

    dados_bytes, dados_sha256, n_linhas, contagem = _montar_dados_ndjson(Path(raiz_deposito), slug, max_bytes_lote)
    id_chave = _obter_id_chave(chave_p)

    estado_p.parent.mkdir(parents=True, exist_ok=True)
    lock_path = estado_p.with_name(f"{estado_p.name}.lock")
    try:
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise FalhaFonte("falha-assinatura-ou-publicacao", detalhe=f"trava estado_lote falhou: {exc}") from exc

    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        lote_anterior = _ler_lote_anterior(estado_p)
        id_lote = gerar_uuid_v7()
        agora = datetime.now(timezone.utc)
        data_ref = agora.strftime("%Y-%m-%d")
        data_compacta = agora.strftime("%Y%m%d")
        gerado_em = agora.strftime("%Y-%m-%dT%H:%M:%SZ")
        nome_lote = f"lote_{data_compacta}_{id_lote}"

        manifesto: dict[str, Any] = {
            "versao_formato": versao_formato,
            "id_lote": id_lote,
            "data_referencia": data_ref,
            "gerado_em": gerado_em,
            "coletor": coletor,
            "trabalho": slug,
            "id_chave": id_chave,
            "lote_anterior": lote_anterior,
            "dados": {
                "arquivo": "dados.ndjson",
                "bytes": len(dados_bytes),
                "sha256": dados_sha256,
                "linhas": n_linhas,
            },
            "contagem": contagem,
        }
        manifesto_bytes = (
            json.dumps(manifesto, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")

        pacote = _PacoteTroca(
            dir_troca=troca_p,
            parcial_dir=troca_p / f".parcial_{id_lote}",
            final_dir=troca_p / nome_lote,
            dados_bytes=dados_bytes,
            manifesto_bytes=manifesto_bytes,
            chave_privada=chave_p,
            namespace=namespace,
        )
        _publicar_na_troca(pacote)
        _gravar_estado_lote(estado_p, id_lote, nome_lote, gerado_em)
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)

    return {
        "lote": nome_lote,
        "id_lote": id_lote,
        "lote_anterior": lote_anterior,
        "data_referencia": data_ref,
        "gerado_em": gerado_em,
        "coletor": coletor,
        "id_chave": id_chave,
        "versao_formato": versao_formato,
        "dados": manifesto["dados"],
        "contagem": contagem,
    }
