"""visual_suporte — trava exclusiva de vaga única e manifesto atômico v1 de capturas (card #5202).

Garante no máximo um navegador Chromium ativo por host em todo uso de `servico:harness:visual`
(telas e diagramas) via `fcntl.flock` exclusivo com liberação automática pelo kernel, e grava
capturas PNG acompanhadas de `manifesto.json` v1 compatível com `platafirma-porta@porta/capturas.py`.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cliente_io.leitor import sanitizar_recebido
from cliente_io.recusa import Recusa

_REGRA_VISUAL_SUPORTE = "ato:verificar §Contra que régua e como ocorre o casamento?"
SERVICO_VISUAL_ONDE = "servico:harness:visual"

ESPERA_TRAVA_VISUAL_S = 10.0
INTERVALO_TRAVA_VISUAL_S = 0.1

VERSAO_MANIFESTO_CAPTURAS = 1
NOME_MANIFESTO_CAPTURAS = "manifesto.json"
ASSINATURA_PNG = b"\x89PNG\r\n\x1a\n"
TETO_CAPTURA_BYTES = 16 * 1024 * 1024

_RE_CARACTERE_INVALIDO = re.compile(r"[^a-z0-9._-]+")
_RE_NOME_PNG_VALIDO = re.compile(r"^[a-z0-9][a-z0-9._-]*\.png$")
_MAX_NOME_PNG = 120


def resolver_caminho_trava_visual(env: Mapping[str, str] | None = None) -> Path:
    """Resolve o caminho do arquivo de trava exclusiva por host sem estado global."""
    fonte = os.environ if env is None else env
    override = (fonte.get("PF_VISUAL_LOCK_CAMINHO") or "").strip()
    if override:
        return Path(override)
    instancia = (fonte.get("PLATAFIRMA_INSTANCIA") or "").strip()
    if instancia:
        return Path(instancia) / "var" / "run" / "visual-navegador.lock"
    runtime_dir = (fonte.get("XDG_RUNTIME_DIR") or "").strip() or "/tmp"
    return Path(runtime_dir) / f"platafirma-visual-{os.geteuid()}.lock"


def preparar_pasta_capturas(env: Mapping[str, str] | None = None) -> Path:
    """Resolve e prepara o diretório de saída de capturas da rodada."""
    fonte = os.environ if env is None else env
    override = (fonte.get("PF_SAIDA_CAPTURAS") or "").strip()
    if override:
        pasta = Path(override)
        pasta.mkdir(parents=True, exist_ok=True)
        return pasta
    instancia = (fonte.get("PLATAFIRMA_INSTANCIA") or "").strip()
    if instancia:
        base_inst = Path(instancia) / "var" / "capturas-visuais"
        try:
            base_inst.mkdir(parents=True, exist_ok=True)
            return Path(tempfile.mkdtemp(prefix="visual-", dir=str(base_inst)))
        except OSError:
            pass
    return Path(tempfile.mkdtemp(prefix="pf-visual-"))


def _abrir_trava_segura(caminho: Path) -> int:
    try:
        caminho.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde=SERVICO_VISUAL_ONDE,
            recebido=sanitizar_recebido(str(caminho.parent)),
            regra=_REGRA_VISUAL_SUPORTE,
            cura=f"não foi possível preparar o diretório da trava visual: {exc}",
        ) from exc

    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(str(caminho), flags, 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise Recusa(
                3,
                "dependencia-sem-resposta",
                onde=SERVICO_VISUAL_ONDE,
                recebido=sanitizar_recebido(str(caminho)),
                regra=_REGRA_VISUAL_SUPORTE,
                cura="arquivo de trava visual é link simbólico e foi recusado sem seguir",
            ) from exc
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde=SERVICO_VISUAL_ONDE,
            recebido=sanitizar_recebido(str(caminho)),
            regra=_REGRA_VISUAL_SUPORTE,
            cura=f"não foi possível abrir o arquivo de trava visual: {exc}",
        ) from exc

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid():
            raise Recusa(
                3,
                "dependencia-sem-resposta",
                onde=SERVICO_VISUAL_ONDE,
                recebido=sanitizar_recebido(str(caminho)),
                regra=_REGRA_VISUAL_SUPORTE,
                cura="arquivo de trava visual não é regular ou pertence a outro dono",
            )
        with contextlib.suppress(OSError):
            os.fchmod(fd, 0o600)
        return fd
    except Exception:
        with contextlib.suppress(OSError):
            os.close(fd)
        raise


@contextmanager
def trava_vaga_visual(
    alvo_chave: str,
    *,
    espera_s: float = ESPERA_TRAVA_VISUAL_S,
    prazo_restante_s: float | None = None,
    env: Mapping[str, str] | None = None,
) -> Iterator[Path]:
    """Adquire trava exclusiva por host por até `min(espera_s, prazo_restante_s)` segundos."""
    caminho = resolver_caminho_trava_visual(env)
    fd = _abrir_trava_segura(caminho)
    espera_ef = max(0.0, float(espera_s))
    if prazo_restante_s is not None:
        espera_ef = min(espera_ef, max(0.0, float(prazo_restante_s)))
    limite = time.monotonic() + espera_ef
    adquirida = False
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                adquirida = True
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                    raise Recusa(
                        3,
                        "dependencia-sem-resposta",
                        onde=SERVICO_VISUAL_ONDE,
                        recebido=sanitizar_recebido(str(caminho)),
                        regra=_REGRA_VISUAL_SUPORTE,
                        cura=f"falha ao adquirir a trava visual exclusiva: {exc}",
                    ) from exc
                restante = limite - time.monotonic()
                if restante <= 0.0:
                    raise Recusa(
                        5,
                        "ocupado",
                        onde=SERVICO_VISUAL_ONDE,
                        recebido=sanitizar_recebido(alvo_chave),
                        regra=_REGRA_VISUAL_SUPORTE,
                        cura=(
                            f"a vaga única de navegador do julgador visual segue ocupada após "
                            f"{espera_ef:.1f}s de espera; aguarde a conferência em andamento "
                            "encerrar e repita o mesmo pedido"
                        ),
                        proximo="ops verificar --help",
                    ) from exc
                time.sleep(min(INTERVALO_TRAVA_VISUAL_S, restante))
        with contextlib.suppress(OSError):
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        yield caminho
    finally:
        if adquirida:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(fd)


def normalizar_nome_png(bruto: str, *, fallback: str = "captura") -> str:
    """Normaliza um nome para `^[a-z0-9][a-z0-9._-]*\\.png$` sem `..`."""
    base = (bruto or "").strip().lower()
    if base.endswith(".png"):
        base = base[:-4]
    limpo = _RE_CARACTERE_INVALIDO.sub("-", base)
    while ".." in limpo:
        limpo = limpo.replace("..", "-")
    limpo = limpo.lstrip("._-").rstrip(".-")
    if not limpo:
        limpo = _RE_CARACTERE_INVALIDO.sub("-", fallback.lower()).lstrip("._-") or "captura"
    teto_base = _MAX_NOME_PNG - 4
    if len(limpo) > teto_base:
        limpo = limpo[:teto_base].rstrip(".-") or "captura"
    nome = f"{limpo}.png"
    if not _RE_NOME_PNG_VALIDO.fullmatch(nome) or ".." in nome:
        return "captura.png"
    return nome


def _escrever_bytes_seguro(destino: Path, dados: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(str(destino), flags, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid():
            raise OSError(errno.EPERM, "destino não regular ou dono divergente")
        with contextlib.suppress(OSError):
            os.fchmod(fd, 0o600)
        visao = memoryview(dados)
        enviado = 0
        while enviado < len(dados):
            n = os.write(fd, visao[enviado:])
            if n <= 0:
                raise OSError(errno.EIO, "escrita curta ao gravar captura")
            enviado += n
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)


def _escrever_json_atomico(destino: Path, payload: Mapping[str, Any]) -> None:
    corpo = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    tmp_nome = f".{destino.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    tmp_caminho = destino.parent / tmp_nome
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(str(tmp_caminho), flags, 0o600)
    try:
        visao = memoryview(corpo)
        enviado = 0
        while enviado < len(corpo):
            n = os.write(fd, visao[enviado:])
            if n <= 0:
                raise OSError(errno.EIO, "escrita curta ao gravar manifesto")
            enviado += n
        with contextlib.suppress(OSError):
            os.fsync(fd)
    except Exception:
        with contextlib.suppress(OSError):
            os.close(fd)
        with contextlib.suppress(OSError):
            tmp_caminho.unlink()
        raise
    os.close(fd)
    try:
        os.replace(tmp_caminho, destino)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_caminho.unlink()
        raise


@dataclass(frozen=True, slots=True)
class CapturaGravada:
    """Metadados de uma captura PNG gravada no manifesto v1 da rodada."""

    arquivo: str
    sha256: str
    recorte: str
    rotulo: str
    caminho: Path
    tamanho: int

    def como_item_manifesto(self) -> dict[str, str]:
        return {
            "arquivo": self.arquivo,
            "sha256": self.sha256,
            "recorte": self.recorte,
            "rotulo": self.rotulo,
        }


class GravadorManifestoCapturas:
    """Grava PNGs com nome simples e atualiza `manifesto.json` v1 de forma atômica a cada captura."""

    def __init__(self, pasta: Path, recorte: str) -> None:
        self._pasta = Path(pasta)
        self._pasta.mkdir(parents=True, exist_ok=True)
        self._recorte = (recorte or "").strip() or "padrao"
        self._capturas: list[CapturaGravada] = []
        self._avisos: list[str] = []
        self._nomes_usados: set[str] = set()

    @property
    def pasta(self) -> Path:
        return self._pasta

    @property
    def caminho_manifesto(self) -> Path:
        return self._pasta / NOME_MANIFESTO_CAPTURAS

    @property
    def capturas(self) -> tuple[CapturaGravada, ...]:
        return tuple(self._capturas)

    @property
    def avisos(self) -> tuple[str, ...]:
        return tuple(self._avisos)

    def _nome_unico(self, nome_base: str) -> str:
        candidato = normalizar_nome_png(nome_base)
        if candidato not in self._nomes_usados:
            self._nomes_usados.add(candidato)
            return candidato
        raiz = candidato[:-4]
        idx = 2
        while True:
            tent = normalizar_nome_png(f"{raiz}-{idx}")
            if tent not in self._nomes_usados:
                self._nomes_usados.add(tent)
                return tent
            idx += 1

    def _gravar_manifesto(self) -> None:
        payload = {
            "versao": VERSAO_MANIFESTO_CAPTURAS,
            "recorte": self._recorte,
            "capturas": [item.como_item_manifesto() for item in self._capturas],
        }
        _escrever_json_atomico(self.caminho_manifesto, payload)

    def registrar_bytes(
        self,
        nome_sugerido: str,
        dados: bytes,
        *,
        recorte_item: str | None = None,
        rotulo: str = "",
    ) -> CapturaGravada | None:
        """Valida PNG, persiste sem seguir symlinks e regrava `manifesto.json` atomicamente."""
        nome_log = normalizar_nome_png(nome_sugerido)
        if not dados:
            self._avisos.append(f"captura '{nome_log}' descartada: imagem vazia")
            return None
        if not dados.startswith(ASSINATURA_PNG):
            self._avisos.append(f"captura '{nome_log}' descartada: assinatura PNG inválida")
            return None
        if len(dados) > TETO_CAPTURA_BYTES:
            self._avisos.append(
                f"captura '{nome_log}' descartada: tamanho {len(dados)} acima do teto de {TETO_CAPTURA_BYTES} bytes"
            )
            return None

        nome_final = self._nome_unico(nome_log)
        destino = self._pasta / nome_final
        try:
            _escrever_bytes_seguro(destino, dados)
        except OSError as exc:
            self._avisos.append(f"captura '{nome_final}' descartada: falha ao gravar arquivo ({exc})")
            return None

        item = CapturaGravada(
            arquivo=nome_final,
            sha256=hashlib.sha256(dados).hexdigest(),
            recorte=(recorte_item or "").strip() or self._recorte,
            rotulo=(rotulo or "").strip() or nome_final[:-4],
            caminho=destino,
            tamanho=len(dados),
        )
        self._capturas.append(item)
        try:
            self._gravar_manifesto()
        except OSError as exc:
            self._avisos.append(f"falha ao atualizar {NOME_MANIFESTO_CAPTURAS}: {exc}")
        return item

    def como_resumo(self) -> dict[str, Any]:
        dados: dict[str, Any] = {
            "pasta_capturas": str(self._pasta),
            "manifesto": str(self.caminho_manifesto) if self._capturas else None,
            "capturas": [item.como_item_manifesto() for item in self._capturas],
        }
        if self._avisos:
            dados["avisos_capturas"] = list(self._avisos)
        return dados
