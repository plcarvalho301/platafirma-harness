"""Poda: lavagem, ledger de sessão e resolvedor único de ato.

Requisitos cobertos:
- Resolvedor único `resolver_ato` compartilhado entre porta e poda para verbos
  com instância (ex.: `motor rag trocar` → `trocar`; `motor listar` → `listar`).
- Confirmações de escrita nunca saem deduplicadas no ledger (`[igual ao giro N]`).
- Nenhuma linha sai por tamanho: o corte de retorno grande é só da paginação da porta.
- Erro e recusa (saída 2 ou maior) passam sem alteração.
- Sem detecção de segredo.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

REPETICAO_MIN = 4
LEDGER_DISTANCIA_MAX = 15
SUFIXO_REENVIO = "inteiro=true reenvia"
SO_LE = "sim — só lê"
SAIDA_ERRO_MIN = 2


def poda_desligada() -> bool:
    """Retorna True quando PF_PODA=0 (ou equivalente) desliga a poda explicitamente."""
    val = os.environ.get("PF_PODA", "").strip().lower()
    return val in ("0", "false", "nao", "off")


def _ledger_distancia_max() -> int:
    bruto = os.environ.get("PF_LEDGER_DISTANCIA", "").strip()
    if bruto:
        try:
            v = int(bruto)
            if v >= 0:
                return v
        except ValueError:
            pass
    return LEDGER_DISTANCIA_MAX


def _eh_json_valido(texto: str) -> bool:
    s = texto.strip()
    if not s or s[0] not in ("{", "["):
        return False
    try:
        json.loads(s)
        return True
    except ValueError:
        return False

_RE_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_RE_BRANCOS_MULTI = re.compile(r"\n{3,}")
_RE_CHAVE = re.compile(r"^#\s*(forma|cauda|poda|instancia)\s*:\s*(\S+)", re.MULTILINE)
_RE_VOLTA = re.compile(r"^#\s*volta\s*:\s*([\w-]+)\s*=\s*(.*?)\s*$")
_RE_ATO_PAR = re.compile(r"([\w-]+)\s*\(([^,)]*),")
_FORMAS = ("json", "listagem", "relatorio", "log")

_PERFIS: dict[tuple[str, str], dict[str, Any]] = {}
_ESCREVEM: dict[tuple[str, str], frozenset[str]] = {}


def sha_servido(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8", "replace")).hexdigest()[:12]


def _instancias_declaradas(
    binario: str | Path | None = None,
    faces: dict[str, Any] | None = None,
) -> tuple[set[str], set[str]]:
    instancias: set[str] = set()
    sem_instancia: set[str] = set()
    if isinstance(faces, dict):
        for cfg in faces.values():
            if not isinstance(cfg, dict):
                continue
            inst = cfg.get("instancia")
            if isinstance(inst, str) and inst.strip():
                instancias.add(inst.strip())
            for ato_sem in cfg.get("sem_instancia") or ():
                if isinstance(ato_sem, str) and ato_sem.strip():
                    sem_instancia.add(ato_sem.strip())
    if binario:
        try:
            with open(binario, encoding="utf-8", errors="replace") as fh:
                cab = "".join(next(fh, "") for _ in range(60))
            for chave, valor in _RE_CHAVE.findall(cab):
                if chave == "instancia":
                    for item in valor.split(","):
                        if item.strip():
                            instancias.add(item.strip())
        except OSError:
            pass
    return instancias, sem_instancia


def resolver_ato(
    argv: list[str],
    *,
    binario: str | Path | None = None,
    faces: dict[str, Any] | None = None,
) -> str:
    """Resolvedor único de ato a partir do argv do verbo.

    Pula o executável (`argv[0]`) e flags (`-...`). Se o primeiro token posicional
    for uma instância declarada do verbo (ex.: `rag` em `motor rag trocar`) e houver
    um próximo token posicional, retorna esse próximo token como ato efetivo.
    """
    if not argv or len(argv) < 2:
        return ""
    instancias, sem_instancia = _instancias_declaradas(binario=binario, faces=faces)
    # Compatibilidade para o caso canônico `motor rag <ato>` mesmo sem faces explícitas
    nome_bin = Path(argv[0]).name
    if nome_bin == "motor" and not instancias:
        instancias.add("rag")
        sem_instancia.add("listar")

    posicionais = [tok for tok in argv[1:] if tok and not tok.startswith("-")]
    if not posicionais:
        return ""
    primeiro = posicionais[0]
    if primeiro in sem_instancia:
        return primeiro
    if primeiro in instancias and len(posicionais) >= 2:
        return posicionais[1]
    return primeiro


def perfil_verbo(slug: str, binario: str | Path | None) -> dict[str, Any]:
    """Lê forma, cauda e regime de poda do cabeçalho do verbo."""
    bin_str = str(binario or "")
    chave = (slug, bin_str)
    if chave in _PERFIS:
        return _PERFIS[chave]
    perfil: dict[str, Any] = {
        "forma": "listagem",
        "cauda": False,
        "poda": "inteira",
        "poda_atos": (),
    }
    if not bin_str:
        return perfil
    try:
        with open(bin_str, encoding="utf-8", errors="replace") as fh:
            cab = "".join(next(fh, "") for _ in range(40))
    except OSError:
        return perfil
    for k, valor in _RE_CHAVE.findall(cab):
        if k == "forma" and valor in _FORMAS:
            perfil["forma"] = valor
        elif k == "cauda":
            perfil["cauda"] = valor.lower() in ("sim", "1", "true")
        elif k == "poda":
            regime, _, atos = valor.partition("@")
            reg_low = regime.lower()
            if reg_low in ("cosmetica", "constitutiva"):
                perfil["poda"] = reg_low
                perfil["poda_atos"] = tuple(a for a in atos.split(",") if a)
    _PERFIS[chave] = perfil
    return perfil


def eh_cosmetica(perfil: dict[str, Any], ato: str | None) -> bool:
    if perfil.get("poda") != "cosmetica":
        return False
    atos = perfil.get("poda_atos") or ()
    return not atos or (ato or "") in atos


def eh_constitutiva(perfil: dict[str, Any], ato: str | None) -> bool:
    if perfil.get("poda") != "constitutiva":
        return False
    atos = perfil.get("poda_atos") or ()
    return not atos or (ato or "") in atos


def atos_que_escrevem(slug: str, binario: str | Path | None) -> frozenset[str]:
    """Extrai do cabeçalho do binário os atos que escrevem (cache indexado por slug+binário)."""
    bin_str = str(binario or "")
    if not bin_str:
        return frozenset()
    chave = (slug, bin_str)
    if chave in _ESCREVEM:
        return _ESCREVEM[chave]
    escrevem: set[str] = set()
    try:
        with open(bin_str, encoding="utf-8", errors="replace") as fh:
            linhas = [next(fh, "") for _ in range(80)]
    except OSError:
        # Lição c1290: não gravar frozenset() no cache quando o arquivo não abriu
        return frozenset()
    for linha in linhas:
        m_volta = _RE_VOLTA.match(linha)
        if m_volta:
            ato_v, desc = m_volta.group(1), m_volta.group(2).strip()
            if desc and desc != SO_LE:
                escrevem.add(ato_v)
        if linha.lstrip().startswith("#") and "atos:" in linha:
            for ato_p, acao in _RE_ATO_PAR.findall(linha):
                if "escrita" in acao.lower():
                    escrevem.add(ato_p)
    res = frozenset(escrevem)
    _ESCREVEM[chave] = res
    return res


def eh_escrita(slug: str, binario: str | Path | None, ato: str | None) -> bool:
    if not ato:
        return False
    return ato in atos_que_escrevem(slug, binario)


def lavar(
    texto: str,
    *,
    forma: str = "listagem",
    constitutiva: bool = False,
    preservar_branco: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Remove ruído preservando JSON válido, conteúdo sob poda constitutiva e brancos em leitura."""
    bytes_antes = len(texto.encode("utf-8", "replace"))
    classes: list[str] = []
    atual = texto

    sem_ansi = _RE_ANSI.sub("", atual)
    if sem_ansi != atual:
        classes.append("ansi")
        atual = sem_ansi

    if forma == "json" or _eh_json_valido(atual):
        return atual, {"classes": classes, "bytes_antes": bytes_antes}

    # Leitura de arquivo (`ler`) chega byte a byte; a poda de branco não se aplica a `ler`.
    if not preservar_branco:
        sem_branco = _RE_BRANCOS_MULTI.sub("\n\n", atual)
        sem_branco = "\n".join(ln.rstrip() for ln in sem_branco.split("\n"))
        if sem_branco != atual:
            classes.append("branco")
            atual = sem_branco

    if constitutiva:
        return atual, {"classes": classes, "bytes_antes": bytes_antes}

    linhas = atual.split("\n")
    colapsadas: list[str] = []
    marcou_rep = False
    i = 0
    while i < len(linhas):
        j = i + 1
        while j < len(linhas) and linhas[j] == linhas[i] and linhas[i].strip():
            j += 1
        qtd = j - i
        if qtd >= REPETICAO_MIN:
            marcou_rep = True
            colapsadas.append(linhas[i])
            colapsadas.append(f"[… {qtd - 1} linhas idênticas omitidas]")
        else:
            colapsadas.extend(linhas[i:j])
        i = j
    if marcou_rep:
        classes.append("repeticao")
    atual = "\n".join(colapsadas)

    return atual, {"classes": classes, "bytes_antes": bytes_antes}


def derrama(
    derrame_dir: Path,
    sessao_id: str,
    nome: str,
    texto: str,
) -> str:
    pasta = Path(derrame_dir) / (sessao_id or "sem-sessao")
    pasta.mkdir(parents=True, exist_ok=True)
    caminho = pasta / nome
    caminho.write_text(texto, encoding="utf-8", errors="replace")
    return str(caminho)


def _tem_sessao_aberta(sessao_id: str | None) -> bool:
    if not sessao_id:
        return False
    limpo = sessao_id.strip()
    return bool(limpo) and limpo != "-"


def _contar_linhas_texto(texto: str) -> int:
    if not texto:
        return 0
    return texto.count("\n") + (0 if texto.endswith("\n") else 1)


class LedgerSessao:
    """Ledger persistido em JSON por sessão para deduplicação entre processos."""

    def __init__(self, caminho: Path) -> None:
        self._caminho = Path(caminho)
        self._lock_caminho = self._caminho.with_name(f".{self._caminho.name}.lock")
        self._dados = self._carregar()

    @contextlib.contextmanager
    def _trava_exclusiva(self) -> Iterator[None]:
        """Serializa leitura-modificação-escrita entre processos via flock num inode fixo."""
        self._caminho.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._lock_caminho, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def _carregar(self) -> dict[str, Any]:
        try:
            d = json.loads(self._caminho.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                d.setdefault("giro", 0)
                d.setdefault("entradas", {})
                return d
        except (OSError, ValueError):
            pass
        return {"giro": 0, "entradas": {}}

    def _salvar(self) -> None:
        self._caminho.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            prefix=".ledger-", suffix=".json", dir=str(self._caminho.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._dados, fh, ensure_ascii=False)
            os.replace(tmp, self._caminho)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def proximo_giro(self) -> int:
        with self._trava_exclusiva():
            self._dados = self._carregar()
            self._dados["giro"] = int(self._dados.get("giro") or 0) + 1
            self._salvar()
            return self._dados["giro"]

    def olha(
        self,
        alca: str,
        texto: str,
        giro: int,
        *,
        esquece: bool = False,
        escrita: bool = False,
        distancia_max: int | None = None,
    ) -> dict[str, Any]:
        h = sha_servido(texto)
        tamanho = len(texto.encode("utf-8", "replace"))
        if escrita:
            # Escrita nunca deduplica (incidente #3503)
            return {"modo": "inteiro", "ledger": "escrita", "texto": texto}
        if not texto:
            # Saída vazia não tem o que repetir: o aviso de igualdade seria o único texto.
            return {"modo": "inteiro", "ledger": "novo", "texto": texto}
        with self._trava_exclusiva():
            self._dados = self._carregar()
            entradas: dict[str, Any] = self._dados.setdefault("entradas", {})
            anterior = entradas.get(alca)
            if not esquece and isinstance(anterior, dict) and anterior.get("sha") == h:
                giro_ref = int(anterior.get("giro") or 0)
                limite = distancia_max if distancia_max is not None else _ledger_distancia_max()
                if (giro - giro_ref) <= limite:
                    ponteiro = f"[igual ao giro {giro_ref} — sha {h}, {tamanho} bytes não reenviados; {SUFIXO_REENVIO}]"
                    return {
                        "modo": "igual",
                        "ledger": "igual",
                        "giro_ref": giro_ref,
                        "bytes_omitidos": tamanho,
                        "texto": ponteiro,
                    }
                entradas[alca] = {"sha": h, "giro": giro, "bytes": tamanho}
                self._salvar()
                return {
                    "modo": "inteiro",
                    "ledger": "expirado",
                    "giro_ref": giro_ref,
                    "texto": texto,
                }
            entradas[alca] = {"sha": h, "giro": giro, "bytes": tamanho}
            self._salvar()
            return {"modo": "inteiro", "ledger": "novo", "texto": texto}


def linha_humana(meta: dict[str, Any]) -> str:
    if meta.get("modo") == "igual":
        return f"poda: igual ao giro {meta.get('giro_ref')} (sha {meta.get('sha')})"
    if meta.get("lavado"):
        return "poda: lavado (" + ", ".join(meta["lavado"]) + ")"
    return ""


def podar_texto(
    texto: str,
    *,
    tool: str,
    alca: str,
    sessao_id: str,
    derrame_dir: Path,
    ledger: LedgerSessao | None = None,
    cosmetica: bool = False,
    constitutiva: bool = False,
    preservar_branco: bool = False,
    forma: str = "listagem",
    escrita: bool = False,
    esquece: bool = False,
    distancia_max: int | None = None,
    truncado_origem: bool = False,
    bytes_origem: int | None = None,
    cru_origem: str | None = None,
    intacto: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Lava o texto e tira a repetição já servida; `intacto` só registra, sem alterar."""
    giro = ledger.proximo_giro() if ledger is not None else 1
    falha = ""
    lavado, classes = texto, []
    if not intacto:
        try:
            lavado, rel = lavar(
                texto,
                forma=forma,
                constitutiva=constitutiva,
                preservar_branco=preservar_branco,
            )
            classes = rel["classes"]
        except Exception as exc:  # noqa: BLE001 — falha na lavagem serve o original, nunca perde o retorno
            falha = f"{type(exc).__name__}: {exc}"
    meta: dict[str, Any] = {
        "ato": tool,
        "giro": giro,
        "sha": sha_servido(lavado),
        "lavado": classes,
        "bytes_produzidos": max(
            int(bytes_origem or 0), len(texto.encode("utf-8", "replace"))
        ),
        "forma": forma,
        "linhas_total": _contar_linhas_texto(texto),
    }
    if falha:
        meta["falha"] = falha
    if cosmetica:
        meta["perfil"] = "cosmetica"
    elif constitutiva:
        meta["perfil"] = "constitutiva"

    if _tem_sessao_aberta(sessao_id):
        cru = cru_origem
        if not cru and "repeticao" in classes:
            cru = derrama(derrame_dir, sessao_id, f"g{giro:05d}-stdout.txt", texto)
        if cru:
            meta["cru"] = cru

    servir = lavado
    # O trecho já truncado na origem não vale pelo retorno inteiro na comparação do ledger.
    if ledger is not None and not truncado_origem and not intacto:
        dec = ledger.olha(
            alca,
            lavado,
            giro,
            esquece=esquece,
            escrita=escrita,
            distancia_max=distancia_max,
        )
        servir = dec["texto"]
        meta["ledger"] = dec.get("ledger")
        if dec["modo"] != "inteiro":
            meta.update(
                giro_ref=dec.get("giro_ref"),
                bytes_omitidos=dec.get("bytes_omitidos"),
                modo=dec["modo"],
            )
    elif ledger is not None:
        meta["ledger"] = "escrita" if escrita else "novo"

    meta["bytes_servidos"] = len(servir.encode("utf-8", "replace"))
    return servir, meta


def _eh_saida_de_erro(exit_code: Any) -> bool:
    return (
        isinstance(exit_code, int)
        and not isinstance(exit_code, bool)
        and exit_code >= SAIDA_ERRO_MIN
    )


def podar_envelope(
    envelope: dict[str, Any],
    *,
    verbo: str,
    argv: list[str],
    binario: str | Path | None,
    sessao_id: str,
    alca: str,
    derrame_dir: Path,
    ledger_dir: Path | None = None,
    inteiro: bool = False,
    faces: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Aplica a poda ao envelope de um verbo; o texto sai inteiro, só sem ruído e repetição."""
    out = dict(envelope)
    if out.get("em_andamento"):
        return out
    so = out.get("stdout")
    if not isinstance(so, dict):
        return out
    texto = str(so.get("texto") or "")
    bytes_reais = int(so.get("bytes_total") or 0)
    tem_sessao = _tem_sessao_aberta(sessao_id)
    cru_origem = str(so["cru"]) if (so.get("cru") and tem_sessao) else None

    ato_ef = resolver_ato(argv, binario=binario, faces=faces)
    if poda_desligada():
        tamanho = max(bytes_reais, len(texto.encode("utf-8", "replace")))
        out["poda"] = {
            "desligada": True,
            "ato_efetivo": ato_ef,
            "bytes_produzidos": tamanho,
            "bytes_servidos": len(texto.encode("utf-8", "replace")),
        }
        return out

    perf = perfil_verbo(verbo, binario)
    ledger = (
        LedgerSessao(Path(ledger_dir) / f"{sessao_id.strip()}.json")
        if ledger_dir is not None and tem_sessao
        else None
    )
    servido, meta = podar_texto(
        texto,
        tool=verbo,
        alca=alca,
        sessao_id=sessao_id,
        derrame_dir=derrame_dir,
        ledger=ledger,
        cosmetica=eh_cosmetica(perf, ato_ef),
        constitutiva=eh_constitutiva(perf, ato_ef) or (ato_ef == "ler"),
        preservar_branco=(ato_ef == "ler"),
        forma=str(perf.get("forma") or "listagem"),
        escrita=eh_escrita(verbo, binario, ato_ef),
        esquece=inteiro,
        truncado_origem=bool(so.get("truncado")),
        bytes_origem=bytes_reais,
        cru_origem=cru_origem,
        intacto=_eh_saida_de_erro(out.get("exit_code")),
    )
    meta["ato_efetivo"] = ato_ef
    novo_so = dict(so)
    novo_so["texto"] = servido
    if not tem_sessao:
        novo_so.pop("cru", None)
    elif meta.get("cru") and not novo_so.get("cru"):
        novo_so["cru"] = meta["cru"]
    novo_so["bytes_total"] = meta["bytes_produzidos"]
    out["stdout"] = novo_so
    out["poda"] = meta
    aviso = linha_humana(meta)
    if aviso:
        out["poda_aviso"] = aviso
    return out
