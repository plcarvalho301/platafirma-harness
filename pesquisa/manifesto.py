"""Manifesto por trabalho e layout em disco (2026.4473.r10, r12, r22; #4849 t2).

    /srv/platafirma/coleta/deposito/<trabalho>/  (override PF_PESQUISA_DIR)
      bruto/          # imutável: <n>.<ext> + <n>.resposta.json
      derivado/       # .md, .raw.md, .dom.html, .captura.png, .rede.json
      MANIFESTO.jsonl # fonte única sob trava exclusiva fcntl.flock(LOCK_EX)

Em modo sem custódia (`custodia=False`), `Trabalho` não cria diretórios nem
arquivos no depósito; conexões seguem registradas no log estruturado efêmero do
serviço e devolvidas no resumo do envelope.
"""

from __future__ import annotations

import datetime as _dt
import fcntl
import hashlib
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

# lib/ da própria árvore do harness, por realpath.
_LIB = Path(__file__).resolve().parents[1] / "lib"
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))
from raizes import instancia

RAIZ_VAR = Path(os.environ.get("PF_PESQUISA_DIR", str(instancia() / "var" / "pesquisa")))
UA = "PlataFirma-pesquisa/1.0 (+https://platafirma.org; verbo pesquisar)"


def sha256_bytes(dados: bytes) -> str:
    return hashlib.sha256(dados).hexdigest()


def sha256_texto(texto: str) -> str:
    return sha256_bytes(texto.encode("utf-8"))


def agora_utc() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def slug_trabalho(explicito: str | None) -> str:
    if explicito:
        return explicito
    ordem = os.environ.get("PF_ORDEM_ID")
    if ordem:
        return ordem
    return "manual-" + _dt.datetime.now(_dt.timezone.utc).date().isoformat()


def anexar_jsonl_travado(caminho: Path, registro: dict[str, Any], *, trava: Path | None = None) -> int:
    """Anexa uma linha JSONL sob trava exclusiva `flock(LOCK_EX)` e devolve índice 1-based."""
    caminho.parent.mkdir(parents=True, exist_ok=True)
    arq_trava = trava or caminho.with_name(f".{caminho.name}.lock")
    with arq_trava.open("a", encoding="utf-8") as fh_lock:
        fcntl.flock(fh_lock.fileno(), fcntl.LOCK_EX)
        try:
            with caminho.open("a+", encoding="utf-8") as fh:
                fh.seek(0, os.SEEK_END)
                fh.write(json.dumps(registro, ensure_ascii=False) + "\n")
                fh.flush()
                fh.seek(0)
                return sum(1 for ln in fh if ln.strip())
        finally:
            fcntl.flock(fh_lock.fileno(), fcntl.LOCK_UN)


class Trabalho:
    """Pasta de trabalho sob custódia ou contexto em memória sem tocar no depósito."""

    def __init__(
        self,
        slug: str,
        *,
        raiz: Path | None = None,
        custodia: bool = True,
        log_conexoes: Path | None = None,
    ) -> None:
        self.slug = slug
        self.custodia = bool(custodia)
        self.dir = (raiz or RAIZ_VAR) / slug
        self.bruto = self.dir / "bruto"
        self.derivado = self.dir / "derivado"
        self.manifesto = self.dir / "MANIFESTO.jsonl"
        self._lock_manifesto = self.dir / ".manifesto.lock"
        self._log_conexoes = log_conexoes
        self._mem_lock = threading.Lock()
        self._linhas_memoria: list[dict[str, Any]] = []
        self._conexoes: list[dict[str, Any]] = []
        if self.custodia:
            for d in (self.bruto, self.derivado):
                d.mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------------- leitura
    def linhas(self) -> list[dict[str, Any]]:
        if not self.custodia:
            with self._mem_lock:
                return list(self._linhas_memoria)
        if not self.manifesto.exists():
            return []
        out: list[dict[str, Any]] = []
        for ln in self.manifesto.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if ln:
                out.append(json.loads(ln))
        return out

    def conexoes(self) -> list[dict[str, Any]]:
        with self._mem_lock:
            return list(self._conexoes)

    def proximo_n(self) -> int:
        """Reserva o próximo `n` do trabalho, único mesmo com atos concorrentes."""
        if not self.custodia:
            with self._mem_lock:
                return len(self._linhas_memoria) + 1
        trava = self.dir / ".proximo_n.lock"
        reserva = self.dir / ".proximo_n"
        with trava.open("a", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                maior = 0
                for ln in self.linhas():
                    n = ln.get("n")
                    if isinstance(n, int) and n > maior:
                        maior = n
                try:
                    maior = max(maior, int(reserva.read_text(encoding="utf-8").strip() or 0))
                except (OSError, ValueError):
                    pass
                for d in (self.bruto, self.derivado):
                    for p in d.iterdir():
                        cabeca = p.name.split(".", 1)[0].split("-", 1)[0]
                        if cabeca.isdigit():
                            maior = max(maior, int(cabeca))
                novo = maior + 1
                reserva.write_text(str(novo), encoding="utf-8")
                return novo
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    # ---------------------------------------------------------------- escrita
    def grava_linha(self, campos: dict[str, Any]) -> int:
        """Anexa uma linha ao MANIFESTO.jsonl sob trava exclusiva (ou em memória)."""
        reg = dict(campos)
        reg.setdefault("ts", agora_utc())
        reg.setdefault("ua", UA)
        if not self.custodia:
            with self._mem_lock:
                self._linhas_memoria.append(reg)
                return len(self._linhas_memoria)
        return anexar_jsonl_travado(self.manifesto, reg, trava=self._lock_manifesto)

    def grava_conexao(self, evento: dict[str, Any]) -> None:
        """Registra conexão aceita ou negada no log do serviço e, sob custódia, no manifesto."""
        reg = dict(evento)
        reg.setdefault("ato", "conexao")
        reg.setdefault("ts", agora_utc())
        reg.setdefault("trabalho", self.slug)
        with self._mem_lock:
            self._conexoes.append(reg)
        if self._log_conexoes is not None:
            anexar_jsonl_travado(self._log_conexoes, reg)
        if self.custodia:
            self.grava_linha(reg)

    def guarda_bruto(self, n: int, dados: bytes, ext: str = "html") -> Path:
        if not self.custodia:
            raise RuntimeError("guarda_bruto chamada sem custódia ativa")
        p = self.bruto / f"{n}.{ext}"
        p.write_bytes(dados)
        try:
            p.chmod(0o644)
        except OSError:
            pass
        return p

    def guarda_derivado(self, n: int, texto: str, ext: str) -> Path:
        if not self.custodia:
            raise RuntimeError("guarda_derivado chamada sem custódia ativa")
        p = self.derivado / f"{n}.{ext}"
        p.write_text(texto, encoding="utf-8")
        return p

    def ref_manifesto(self, linha: int) -> dict[str, Any] | None:
        if not self.custodia:
            return None
        return {"arquivo": str(self.manifesto), "linha": linha}


def _detalhes_consultar(ln: dict[str, Any]) -> str | None:
    if ln.get("ato") != "consultar":
        return None
    partes: list[str] = []
    if ln.get("pagina") is not None:
        partes.append(f"página {ln['pagina']}")
    if ln.get("incluir_dominios"):
        partes.append(f"incluir: {', '.join(ln['incluir_dominios'])}")
    if ln.get("excluir_dominios"):
        partes.append(f"excluir: {', '.join(ln['excluir_dominios'])}")
    rep = ln.get("repetidos")
    if isinstance(rep, int) and rep > 0:
        partes.append(f"repetidos: {rep}")
    return ("   " + " · ".join(partes)) if partes else None


def _detalhes_api(ln: dict[str, Any]) -> str | None:
    if ln.get("ato") != "api":
        return None
    partes: list[str] = []
    if ln.get("tipo_api"):
        partes.append(f"tipo: `{ln['tipo_api']}`")
    if ln.get("versao_catalogo"):
        partes.append(f"catálogo: `{ln['versao_catalogo']}`")
    if ln.get("sha256_consulta"):
        partes.append(f"sha256_consulta: `{str(ln['sha256_consulta'])[:16]}…`")
    if ln.get("bytes") is not None:
        partes.append(f"bytes: {ln['bytes']}")
    return ("   " + " · ".join(partes)) if partes else None


def _formatar_lista_motores(valor: Any) -> str:
    if isinstance(valor, list):
        return ", ".join(valor) if valor else "nenhum"
    return "indeterminado"


def _detalhes_engines(ln: dict[str, Any]) -> str | None:
    vivos = ln.get("engines_vivos")
    falha = ln.get("engines_falha")
    web_vivos = ln.get("engines_web_vivos")
    aux_vivos = ln.get("engines_auxiliares_vivos")
    cobertura = ln.get("cobertura_web")
    if vivos is None and not falha and web_vivos is None and aux_vivos is None and not cobertura:
        return None
    partes: list[str] = []
    if vivos is not None or falha:
        v_txt = _formatar_lista_motores(vivos)
        f_txt = ", ".join(falha) if isinstance(falha, list) and falha else "nenhum"
        partes.append(f"engines_vivos: {v_txt}")
        partes.append(f"engines_falha: {f_txt}")
    if web_vivos is not None:
        partes.append(f"engines_web_vivos: {_formatar_lista_motores(web_vivos)}")
    if aux_vivos is not None:
        partes.append(f"engines_auxiliares_vivos: {_formatar_lista_motores(aux_vivos)}")
    if cobertura:
        partes.append(f"cobertura_web: `{cobertura}`")
    return "   " + " · ".join(partes)


def _formatar_detalhes_linha(ln: dict[str, Any]) -> list[str]:
    detalhes: list[str] = []
    if ln.get("sha256"):
        detalhes.append(f"   sha256 `{ln['sha256'][:16]}…`  bruto `{ln.get('bruto', '')}`")
    if ln.get("causa"):
        detalhes.append(f"   causa: `{ln['causa']}`")
    for extra in (_detalhes_consultar(ln), _detalhes_api(ln), _detalhes_engines(ln)):
        if extra:
            detalhes.append(extra)
    if ln.get("segunda_tentativa"):
        detalhes.append(f"   segunda_tentativa: `{ln['segunda_tentativa']}`")
    if ln.get("quase_duplicata_de") is not None:
        detalhes.append(f"   quase_duplicata_de: `{ln['quase_duplicata_de']}`")
    if ln.get("resolvedor"):
        detalhes.append(f"   resolvedor: `{ln['resolvedor']}`")
    return detalhes


def render_md(slug: str, linhas: list[dict[str, Any]]) -> str:
    """Vista humana do manifesto, incluindo conexões e falhas/não-achados de descoberta."""
    out = [f"# Manifesto de pesquisa — trabalho `{slug}`", "", f"{len(linhas)} registros.", ""]
    for i, ln in enumerate(linhas, 1):
        ato = ln.get("ato") or "—"
        ts = ln.get("ts", "")
        if ato == "conexao":
            decisao = ln.get("decisao") or "—"
            host = ln.get("host") or ln.get("url") or "—"
            porta = f":{ln['porta']}" if ln.get("porta") else ""
            ip = f" ({ln['ip']})" if ln.get("ip") else ""
            causa = f" — `{ln['causa']}`" if ln.get("causa") else ""
            origem = f" [{ln['origem']}]" if ln.get("origem") else ""
            out.append(f"{i}. `conexao` {decisao}{origem} {host}{porta}{ip}{causa}  ({ts})")
            continue
        alvo = ln.get("alvo") or ln.get("url") or ln.get("consulta") or ln.get("endpoint") or ln.get("identificador") or "—"
        if ln.get("falha"):
            marca = f"✗ falha ({ln.get('causa', 'erro')})"
        elif ln.get("nao_achado"):
            marca = f"∅ não-achado ({ln['causa']})" if ln.get("causa") else "∅ não-achado"
        else:
            marca = str(ln.get("status", ""))
        n = f"[m:{ln['n']}] " if isinstance(ln.get("n"), int) else ""
        out.append(f"{i}. {n}`{ato}` {alvo} — {marca}  ({ts})")
        out.extend(_formatar_detalhes_linha(ln))
    return "\n".join(out)
