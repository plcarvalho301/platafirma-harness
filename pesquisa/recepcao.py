"""Puxador e conferente em sete passos do lado da casa (#4787).

Roda exclusivamente na conta da casa (`claudinho`), sem privilégio de root e sem
abrir conexão com a conta isolada `pf-coleta`. Varre a área de troca ignorando
entradas provisórias iniciadas por ponto, copia defensivamente cada lote para
área privada do sandbox via `O_NOFOLLOW` e `fstat(S_ISREG)`, aplica a conferência
em sete passos sobre a cópia isolada e entrega em `chegada/` ou preserva intacto
em `recusados/` com `recusa.json`.
"""

from __future__ import annotations

import base64
import binascii
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from .envelope import FalhaFonte

TROCA_DIR_PADRAO = "/srv/platafirma/coleta-troca"
LOTES_DIR_PADRAO = "/srv/platafirma/casa/var/coleta-lotes"
SIGNATARIOS_NOME = "signatarios_permitidos"
RECEBIDOS_NOME = "recebidos.jsonl"
PRINCIPAL_PADRAO = "pf-coleta"
NAMESPACE_PADRAO = "platafirma-coleta-lote"
VERSOES_CONHECIDAS = frozenset({1})
MAX_BYTES_LOTE_PADRAO = 64 * 1024 * 1024
MAX_BYTES_MANIFESTO = 1 * 1024 * 1024
MAX_BYTES_SIG = 64 * 1024
SSH_VERIFY_TIMEOUT_S = 15.0
ARQUIVOS_ESPERADOS = frozenset({"dados.ndjson", "manifesto.json", "manifesto.json.sig"})
TIPOS_LINHA = frozenset({"manifesto", "bruto", "derivado"})
_PASSO_ESTRUTURA = 1
_PASSO_ASSINATURA = 2
_PASSO_VERSAO = 3
_PASSO_INTEGRIDADE = 4
_PASSO_CONTAGENS = 5
_PASSO_REPLAY = 6
_PASSO_FORMATO = 7
_PARTES_CAMINHO_REL = 2
_MAX_PROFUNDIDADE_REMOCAO = 8
_CHUNK_LEITURA = 65536
_UTF8_BOM = b"\xef\xbb\xbf"
_RE_NOME_LOTE = re.compile(
    r"^lote_(\d{8})_([0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$"
)
_RE_TRABALHO_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_RE_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_FLAGS_DIR_SEGURO = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FLAGS_ARQ_SEGURO = os.O_RDONLY | os.O_NOFOLLOW


class _RecusaLote(Exception):
    def __init__(self, passo: int, causa: str, detalhe: str, id_lote: str | None = None) -> None:
        super().__init__(f"passo {passo}: {causa}")
        self.passo = passo
        self.causa = causa
        self.detalhe = detalhe
        self.id_lote = id_lote


@dataclass(frozen=True)
class _ContextoRecepcao:
    dir_troca: Path
    dir_lotes: Path
    chegada_dir: Path
    recusados_dir: Path
    staging_base: Path
    signatarios_arq: Path
    recebidos_arq: Path
    principal: str
    namespace: str
    max_bytes_lote: int


@dataclass(frozen=True)
class _CopiaDefensiva:
    tipo_entrada: str
    nomes: list[str]
    anomalias: list[str]


@dataclass(frozen=True)
class _ConteudoAprovado:
    trabalho: str
    nome: str
    staging_dir: Path
    linhas_manifesto: list[dict[str, Any]]
    arquivos_dec: dict[str, bytes]


def _recusar_constante_json(constante: str) -> Any:
    raise ValueError(f"constante-json-invalida:{constante}")


def _sem_chaves_duplicadas(pares: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for chave, valor in pares:
        if chave in obj:
            raise ValueError(f"chave-duplicada:{chave}")
        obj[chave] = valor
    return obj


def _loads_json_estrito(bruto: bytes) -> Any:
    if bruto.startswith(_UTF8_BOM):
        raise ValueError("utf8-com-bom-proibido")
    texto = bruto.decode("utf-8")
    return json.loads(
        texto,
        parse_constant=_recusar_constante_json,
        object_pairs_hook=_sem_chaves_duplicadas,
    )


def _eh_int_puro(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _garantir_dir_privado(pasta: Path) -> None:
    if pasta.is_symlink():
        raise FalhaFonte("ambiente-recepcao-indisponivel", detalhe=f"diretorio {pasta} e symlink")
    try:
        pasta.mkdir(parents=True, exist_ok=True)
        os.chmod(pasta, 0o700)
    except OSError as exc:
        raise FalhaFonte("ambiente-recepcao-indisponivel", detalhe=f"nao foi possivel criar {pasta}: {exc}") from exc


def _preparar_contexto(
    caminhos: tuple[Path | str | None, Path | str | None, Path | str | None],
    principal: str,
    namespace: str,
    max_bytes_lote: int,
) -> tuple[_ContextoRecepcao, int]:
    dir_troca, dir_lotes_casa, signatarios_arq = caminhos
    troca_p = Path(dir_troca or os.environ.get("PF_COLETA_TROCA_DIR") or TROCA_DIR_PADRAO)
    lotes_p = Path(dir_lotes_casa or os.environ.get("PF_COLETA_LOTES_DIR") or LOTES_DIR_PADRAO)
    sig_p = Path(signatarios_arq) if signatarios_arq else (lotes_p / SIGNATARIOS_NOME)

    try:
        troca_fd = os.open(troca_p, _FLAGS_DIR_SEGURO)
    except OSError as exc:
        raise FalhaFonte("ambiente-recepcao-indisponivel", detalhe=f"area de troca inacessivel: {exc}") from exc

    try:
        sig_fd = os.open(sig_p, _FLAGS_ARQ_SEGURO)
    except OSError as exc:
        os.close(troca_fd)
        raise FalhaFonte("ambiente-recepcao-indisponivel", detalhe=f"signatarios inacessivel: {exc}") from exc
    try:
        if not stat.S_ISREG(os.fstat(sig_fd).st_mode):
            os.close(troca_fd)
            raise FalhaFonte("ambiente-recepcao-indisponivel", detalhe="signatarios nao e arquivo regular")
    finally:
        os.close(sig_fd)

    try:
        _garantir_dir_privado(lotes_p)
        chegada_dir = lotes_p / "chegada"
        recusados_dir = lotes_p / "recusados"
        staging_base = lotes_p / ".staging"
        for sub in (chegada_dir, recusados_dir, staging_base):
            _garantir_dir_privado(sub)
    except FalhaFonte:
        os.close(troca_fd)
        raise

    ctx = _ContextoRecepcao(
        dir_troca=troca_p,
        dir_lotes=lotes_p,
        chegada_dir=chegada_dir,
        recusados_dir=recusados_dir,
        staging_base=staging_base,
        signatarios_arq=sig_p,
        recebidos_arq=lotes_p / RECEBIDOS_NOME,
        principal=principal,
        namespace=namespace,
        max_bytes_lote=max_bytes_lote,
    )
    return ctx, troca_fd


def _copiar_arquivo_regular_fd(dir_fd: int, nome: str, destino: Path, max_bytes: int) -> tuple[bool, int]:
    try:
        fd = os.open(nome, _FLAGS_ARQ_SEGURO, dir_fd=dir_fd)
    except OSError:
        return False, 0
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return False, 0
        if st.st_size > max_bytes:
            return False, st.st_size
        lidos = 0
        with destino.open("wb") as out:
            while True:
                bloco = os.read(fd, _CHUNK_LEITURA)
                if not bloco:
                    break
                lidos += len(bloco)
                if lidos > max_bytes:
                    return False, lidos
                out.write(bloco)
        return True, lidos
    finally:
        os.close(fd)


def _copiar_filho_lote(lote_fd: int, sub: str, staging_dir: Path, restante: int) -> tuple[str | None, int]:
    try:
        sub_st = os.lstat(sub, dir_fd=lote_fd)
    except OSError as exc:
        return f"lstat-sub:{sub}:{exc.strerror or exc}", 0
    if stat.S_ISLNK(sub_st.st_mode):
        return f"link-simbolico:{sub}", 0
    if stat.S_ISDIR(sub_st.st_mode):
        return f"subdiretorio-proibido:{sub}", 0
    if not stat.S_ISREG(sub_st.st_mode):
        return f"arquivo-especial:{sub}", 0
    ok, lidos = _copiar_arquivo_regular_fd(lote_fd, sub, staging_dir / sub, max(0, restante))
    if not ok:
        (staging_dir / sub).unlink(missing_ok=True)
        return f"arquivo-acima-do-teto-ou-ilegivel:{sub}", 0
    return None, lidos


def _copiar_entrada_defensiva(
    troca_fd: int,
    nome: str,
    staging_dir: Path,
    max_total: int,
) -> _CopiaDefensiva:
    try:
        st = os.lstat(nome, dir_fd=troca_fd)
    except OSError as exc:
        return _CopiaDefensiva("erro", [], [f"lstat-falhou:{exc.strerror or exc}"])

    if stat.S_ISLNK(st.st_mode):
        return _CopiaDefensiva("symlink", [], ["entrada-raiz-symlink"])
    if stat.S_ISREG(st.st_mode):
        _copiar_arquivo_regular_fd(troca_fd, nome, staging_dir / Path(nome).name, max_total)
        return _CopiaDefensiva("arquivo", [nome], ["entrada-raiz-nao-diretorio"])
    if not stat.S_ISDIR(st.st_mode):
        return _CopiaDefensiva("especial", [], ["entrada-raiz-especial"])

    try:
        lote_fd = os.open(nome, _FLAGS_DIR_SEGURO, dir_fd=troca_fd)
    except OSError as exc:
        return _CopiaDefensiva("erro", [], [f"abertura-lote-falhou:{exc.strerror or exc}"])

    nomes: list[str] = []
    anomalias: list[str] = []
    restante = max_total
    try:
        for sub in sorted(os.listdir(lote_fd)):
            nomes.append(sub)
            anomalia, lidos = _copiar_filho_lote(lote_fd, sub, staging_dir, restante)
            if anomalia is not None:
                anomalias.append(anomalia)
            else:
                restante -= lidos
    finally:
        os.close(lote_fd)
    return _CopiaDefensiva("diretorio", nomes, anomalias)


def _passo1_estrutura(
    nome: str,
    copia: _CopiaDefensiva,
    staging_dir: Path,
    max_bytes_lote: int,
) -> tuple[str, str]:
    m = _RE_NOME_LOTE.fullmatch(nome)
    id_lote_cand = m.group(2) if m else None
    if copia.tipo_entrada != "diretorio" or copia.anomalias:
        detalhe = "; ".join(copia.anomalias) or f"tipo={copia.tipo_entrada}"
        raise _RecusaLote(_PASSO_ESTRUTURA, "estrutura-invalida", detalhe, id_lote=id_lote_cand)
    if not m:
        raise _RecusaLote(_PASSO_ESTRUTURA, "nome-lote-invalido", f"nome fora do padrao: {nome}")
    data_compacta, id_lote = m.group(1), m.group(2)
    try:
        date(int(data_compacta[:4]), int(data_compacta[4:6]), int(data_compacta[6:8]))
    except ValueError as exc:
        raise _RecusaLote(_PASSO_ESTRUTURA, "data-nome-lote-invalida", data_compacta, id_lote=id_lote) from exc

    conjunto = set(copia.nomes)
    if conjunto != ARQUIVOS_ESPERADOS:
        faltam = sorted(ARQUIVOS_ESPERADOS - conjunto)
        extras = sorted(conjunto - ARQUIVOS_ESPERADOS)
        raise _RecusaLote(
            _PASSO_ESTRUTURA,
            "arquivos-lote-invalidos",
            f"faltam={faltam}, extras={extras}",
            id_lote=id_lote,
        )

    limites = {
        "dados.ndjson": max_bytes_lote,
        "manifesto.json": MAX_BYTES_MANIFESTO,
        "manifesto.json.sig": MAX_BYTES_SIG,
    }
    for arq_nome, limite in limites.items():
        tam = (staging_dir / arq_nome).stat().st_size
        if tam == 0 or tam > limite:
            raise _RecusaLote(
                _PASSO_ESTRUTURA,
                "tamanho-arquivo-invalido",
                f"{arq_nome}: {tam} bytes (limite 1..{limite})",
                id_lote=id_lote,
            )
    return data_compacta, id_lote


def _passo2_assinatura(staging_dir: Path, ctx: _ContextoRecepcao, id_lote: str) -> None:
    ssh_keygen = shutil.which("ssh-keygen") or "/usr/bin/ssh-keygen"
    manifesto_bytes = (staging_dir / "manifesto.json").read_bytes()
    sig_path = staging_dir / "manifesto.json.sig"
    try:
        cp = subprocess.run(
            [
                ssh_keygen,
                "-Y",
                "verify",
                "-f",
                str(ctx.signatarios_arq),
                "-I",
                ctx.principal,
                "-n",
                ctx.namespace,
                "-s",
                str(sig_path),
            ],
            input=manifesto_bytes,
            capture_output=True,
            timeout=SSH_VERIFY_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise _RecusaLote(_PASSO_ASSINATURA, "assinatura-invalida", str(exc)[:200], id_lote=id_lote) from exc
    if cp.returncode != 0:
        err = (cp.stderr or cp.stdout or b"").decode("utf-8", "replace").strip()[:200]
        raise _RecusaLote(_PASSO_ASSINATURA, "assinatura-invalida", err or f"exit {cp.returncode}", id_lote=id_lote)


def _passo3_manifesto(staging_dir: Path, data_compacta: str, id_lote: str, principal: str) -> dict[str, Any]:
    try:
        manifesto = _loads_json_estrito((staging_dir / "manifesto.json").read_bytes())
    except (ValueError, UnicodeError) as exc:
        raise _RecusaLote(_PASSO_VERSAO, "manifesto-json-invalido", str(exc), id_lote=id_lote) from exc
    if not isinstance(manifesto, dict):
        raise _RecusaLote(_PASSO_VERSAO, "manifesto-invalido", "manifesto nao e objeto JSON", id_lote=id_lote)

    versao = manifesto.get("versao_formato")
    if not _eh_int_puro(versao) or versao not in VERSOES_CONHECIDAS:
        raise _RecusaLote(_PASSO_VERSAO, "versao-formato-desconhecida", f"versao_formato={versao!r}", id_lote=id_lote)
    if manifesto.get("id_lote") != id_lote:
        raise _RecusaLote(_PASSO_VERSAO, "id-lote-divergente", f"manifesto={manifesto.get('id_lote')!r}", id_lote=id_lote)

    data_esp = f"{data_compacta[:4]}-{data_compacta[4:6]}-{data_compacta[6:8]}"
    if manifesto.get("data_referencia") != data_esp:
        raise _RecusaLote(_PASSO_VERSAO, "data-referencia-divergente", f"esperado {data_esp}", id_lote=id_lote)

    trabalho = manifesto.get("trabalho")
    if not isinstance(trabalho, str) or not _RE_TRABALHO_OK.fullmatch(trabalho) or ".." in trabalho:
        raise _RecusaLote(_PASSO_VERSAO, "trabalho-invalido-no-manifesto", repr(trabalho), id_lote=id_lote)
    if manifesto.get("coletor") != principal:
        raise _RecusaLote(_PASSO_VERSAO, "coletor-divergente", repr(manifesto.get("coletor")), id_lote=id_lote)

    dados = manifesto.get("dados")
    contagem = manifesto.get("contagem")
    if not isinstance(dados, dict) or not isinstance(contagem, dict):
        raise _RecusaLote(_PASSO_VERSAO, "manifesto-incompleto", "dados ou contagem ausentes", id_lote=id_lote)
    por_tipo = contagem.get("por_tipo")
    if (
        not _eh_int_puro(dados.get("bytes"))
        or dados["bytes"] <= 0
        or not isinstance(dados.get("sha256"), str)
        or not _RE_SHA256.fullmatch(dados["sha256"])
        or not _eh_int_puro(dados.get("linhas"))
        or dados["linhas"] <= 0
        or not isinstance(por_tipo, dict)
        or set(por_tipo.keys()) != TIPOS_LINHA
        or not all(_eh_int_puro(v) and v >= 0 for v in por_tipo.values())
        or not _eh_int_puro(contagem.get("arquivos"))
        or contagem["arquivos"] < 0
        or not _eh_int_puro(contagem.get("bytes"))
        or contagem["bytes"] < 0
    ):
        raise _RecusaLote(_PASSO_VERSAO, "manifesto-campos-invalidos", "campos dados/contagem fora do contrato", id_lote=id_lote)
    return manifesto


def _passo4_integridade_dados(staging_dir: Path, manifesto: dict[str, Any]) -> bytes:
    id_lote = str(manifesto["id_lote"])
    raw = (staging_dir / "dados.ndjson").read_bytes()
    if raw.startswith(_UTF8_BOM):
        raise _RecusaLote(_PASSO_INTEGRIDADE, "dados-com-bom", "dados.ndjson traz BOM UTF-8", id_lote=id_lote)
    esp_bytes = int(manifesto["dados"]["bytes"])
    if len(raw) != esp_bytes:
        raise _RecusaLote(
            _PASSO_INTEGRIDADE,
            "tamanho-dados-divergente",
            f"real={len(raw)} manifesto={esp_bytes}",
            id_lote=id_lote,
        )
    sha_real = hashlib.sha256(raw).hexdigest()
    if sha_real != manifesto["dados"]["sha256"]:
        raise _RecusaLote(
            _PASSO_INTEGRIDADE,
            "sha256-dados-divergente",
            f"real={sha_real[:16]} manifesto={str(manifesto['dados']['sha256'])[:16]}",
            id_lote=id_lote,
        )
    return raw


def _passo5_contagens(raw_dados: bytes, manifesto: dict[str, Any]) -> list[bytes]:
    id_lote = str(manifesto["id_lote"])
    linhas_raw = raw_dados.splitlines()
    esp_linhas = int(manifesto["dados"]["linhas"])
    if len(linhas_raw) != esp_linhas:
        raise _RecusaLote(
            _PASSO_CONTAGENS,
            "contagem-linhas-divergente",
            f"real={len(linhas_raw)} manifesto={esp_linhas}",
            id_lote=id_lote,
        )

    por_tipo = {"manifesto": 0, "bruto": 0, "derivado": 0}
    arquivos = 0
    bytes_arqs = 0
    for linha in linhas_raw:
        try:
            obj = json.loads(linha.decode("utf-8"))
        except (ValueError, UnicodeError):
            return linhas_raw
        if not isinstance(obj, dict) or obj.get("tipo") not in TIPOS_LINHA:
            return linhas_raw
        tipo = str(obj["tipo"])
        por_tipo[tipo] += 1
        if tipo in ("bruto", "derivado"):
            arquivos += 1
            tam = obj.get("tamanho")
            if not _eh_int_puro(tam) or tam < 0:
                return linhas_raw
            bytes_arqs += int(tam)

    esp_cont = manifesto["contagem"]
    if por_tipo != esp_cont["por_tipo"] or arquivos != esp_cont["arquivos"] or bytes_arqs != esp_cont["bytes"]:
        raise _RecusaLote(
            _PASSO_CONTAGENS,
            "contagens-divergentes",
            f"real=(por_tipo={por_tipo}, arquivos={arquivos}, bytes={bytes_arqs})",
            id_lote=id_lote,
        )
    return linhas_raw


def _passo6_anti_replay(
    manifesto: dict[str, Any],
    recebidos_ids: set[str],
    ultimo_id: str | None,
    nome: str,
) -> dict[str, Any] | None:
    id_lote = str(manifesto["id_lote"])
    if id_lote in recebidos_ids:
        raise _RecusaLote(_PASSO_REPLAY, "lote-duplicado-replay", f"id_lote ja recebido: {id_lote}", id_lote=id_lote)
    lote_ant = manifesto.get("lote_anterior")
    if ultimo_id is not None and lote_ant != ultimo_id:
        return {
            "lote": nome,
            "tipo": "lacuna-lote-anterior",
            "esperado": ultimo_id,
            "recebido": lote_ant,
        }
    return None


def _validar_caminho_rel(caminho_rel: Any, tipo: str, id_lote: str) -> str:
    if not isinstance(caminho_rel, str) or "\\" in caminho_rel or "\x00" in caminho_rel:
        raise _RecusaLote(_PASSO_FORMATO, "caminho-rel-invalido", repr(caminho_rel), id_lote=id_lote)
    partes = PurePosixPath(caminho_rel).parts
    if (
        len(partes) != _PARTES_CAMINHO_REL
        or partes[0] != tipo
        or partes[1] in ("", ".", "..")
        or partes[1].startswith(".")
    ):
        raise _RecusaLote(_PASSO_FORMATO, "caminho-rel-invalido", caminho_rel, id_lote=id_lote)
    return f"{partes[0]}/{partes[1]}"


def _validar_linha_arquivo(obj: dict[str, Any], tipo: str, idx: int, id_lote: str) -> tuple[str, bytes]:
    caminho = _validar_caminho_rel(obj.get("caminho_rel"), tipo, id_lote)
    tam = obj.get("tamanho")
    sha_esp = obj.get("sha256")
    b64 = obj.get("conteudo_b64")
    if (
        not _eh_int_puro(tam)
        or tam < 0
        or not isinstance(sha_esp, str)
        or not _RE_SHA256.fullmatch(sha_esp)
        or not isinstance(b64, str)
    ):
        raise _RecusaLote(_PASSO_FORMATO, "metadados-arquivo-invalidos", f"linha {idx}: {caminho}", id_lote=id_lote)
    try:
        dec = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise _RecusaLote(_PASSO_FORMATO, "base64-invalido", f"{caminho}: {exc}", id_lote=id_lote) from exc
    if len(dec) != tam or hashlib.sha256(dec).hexdigest() != sha_esp:
        raise _RecusaLote(_PASSO_FORMATO, "integridade-arquivo-invalida", caminho, id_lote=id_lote)
    return caminho, dec


def _passo7_formato_dados(
    linhas_raw: list[bytes],
    manifesto: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, bytes]]:
    id_lote = str(manifesto["id_lote"])
    linhas_manifesto: list[dict[str, Any]] = []
    arquivos_dec: dict[str, bytes] = {}
    por_tipo = {"manifesto": 0, "bruto": 0, "derivado": 0}
    bytes_arqs = 0

    for idx, linha in enumerate(linhas_raw, start=1):
        try:
            obj = _loads_json_estrito(linha)
        except (ValueError, UnicodeError) as exc:
            raise _RecusaLote(_PASSO_FORMATO, "json-linha-invalido", f"linha {idx}: {exc}", id_lote=id_lote) from exc
        if not isinstance(obj, dict):
            raise _RecusaLote(_PASSO_FORMATO, "linha-nao-objeto", f"linha {idx}", id_lote=id_lote)
        tipo = obj.get("tipo")
        if tipo not in TIPOS_LINHA:
            raise _RecusaLote(_PASSO_FORMATO, "tipo-linha-desconhecido", f"linha {idx}: {tipo!r}", id_lote=id_lote)
        por_tipo[tipo] += 1

        if tipo == "manifesto":
            reg = obj.get("registro")
            if not isinstance(reg, dict):
                raise _RecusaLote(_PASSO_FORMATO, "registro-manifesto-invalido", f"linha {idx}", id_lote=id_lote)
            linhas_manifesto.append(reg)
            continue

        caminho, dec = _validar_linha_arquivo(obj, tipo, idx, id_lote)
        if caminho in arquivos_dec:
            raise _RecusaLote(_PASSO_FORMATO, "caminho-rel-duplicado", caminho, id_lote=id_lote)
        arquivos_dec[caminho] = dec
        bytes_arqs += len(dec)

    esp_cont = manifesto["contagem"]
    if por_tipo != esp_cont["por_tipo"] or len(arquivos_dec) != esp_cont["arquivos"] or bytes_arqs != esp_cont["bytes"]:
        raise _RecusaLote(_PASSO_FORMATO, "contagens-finais-divergentes", f"por_tipo={por_tipo}", id_lote=id_lote)
    return linhas_manifesto, arquivos_dec


def _ler_recebidos(recebidos_arq: Path) -> tuple[set[str], str | None]:
    try:
        texto = recebidos_arq.read_text(encoding="utf-8")
    except FileNotFoundError:
        return set(), None
    ids: set[str] = set()
    ultimo: str | None = None
    for linha in texto.splitlines():
        limpa = linha.strip()
        if not limpa:
            continue
        try:
            obj = json.loads(limpa)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("id_lote"), str) and obj["id_lote"]:
            ids.add(obj["id_lote"])
            ultimo = obj["id_lote"]
    return ids, ultimo


def _registrar_recebido(recebidos_arq: Path, registro: dict[str, Any]) -> None:
    linha = (json.dumps(registro, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    flags = os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW
    fd = os.open(recebidos_arq, flags, 0o600)
    try:
        os.write(fd, linha)
        os.fsync(fd)
    finally:
        os.close(fd)


def _materializar_aprovado(chegada_dir: Path, conteudo: _ConteudoAprovado) -> Path:
    trab_dir = chegada_dir / conteudo.trabalho
    _garantir_dir_privado(trab_dir)
    destino_final = trab_dir / conteudo.nome
    tmp_dir = Path(tempfile.mkdtemp(prefix=f".tmp_{conteudo.nome}_", dir=str(trab_dir)))
    os.chmod(tmp_dir, 0o700)
    try:
        for arq_nome in ("dados.ndjson", "manifesto.json", "manifesto.json.sig"):
            shutil.copyfile(conteudo.staging_dir / arq_nome, tmp_dir / arq_nome)
            os.chmod(tmp_dir / arq_nome, 0o600)
        if conteudo.linhas_manifesto:
            conteudo_m = "\n".join(
                json.dumps(reg, ensure_ascii=False, allow_nan=False) for reg in conteudo.linhas_manifesto
            ) + "\n"
            arq_m = tmp_dir / "MANIFESTO.jsonl"
            arq_m.write_text(conteudo_m, encoding="utf-8")
            os.chmod(arq_m, 0o600)
        for caminho_rel, dados in conteudo.arquivos_dec.items():
            arq_dest = tmp_dir / caminho_rel
            arq_dest.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(arq_dest.parent, 0o700)
            arq_dest.write_bytes(dados)
            os.chmod(arq_dest, 0o600)
        os.rename(tmp_dir, destino_final)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    return destino_final


def _preservar_recusado(
    recusados_dir: Path,
    nome: str,
    staging_dir: Path,
    recusa: _RecusaLote,
) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    seguro = re.sub(r"[^A-Za-z0-9._-]", "_", nome)[:96] or "entrada"
    dest = recusados_dir / f"{seguro}__{ts}"
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    for item in sorted(staging_dir.iterdir()):
        if item.is_file() and not item.is_symlink():
            shutil.copyfile(item, dest / item.name)
            os.chmod(dest / item.name, 0o600)
    meta = {
        "lote": nome,
        "id_lote": recusa.id_lote,
        "passo_falha": recusa.passo,
        "causa": recusa.causa,
        "detalhe": recusa.detalhe,
        "recusado_em": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    arq_meta = dest / "recusa.json"
    arq_meta.write_text(json.dumps(meta, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(arq_meta, 0o600)
    return dest


def _remover_entrada_troca(dir_fd: int, nome: str, profundidade: int = 0) -> None:
    st = os.lstat(nome, dir_fd=dir_fd)
    if not stat.S_ISDIR(st.st_mode):
        os.unlink(nome, dir_fd=dir_fd)
        return
    sub_fd = os.open(nome, _FLAGS_DIR_SEGURO, dir_fd=dir_fd)
    try:
        for filho in os.listdir(sub_fd):
            cst = os.lstat(filho, dir_fd=sub_fd)
            if stat.S_ISDIR(cst.st_mode) and profundidade < _MAX_PROFUNDIDADE_REMOCAO:
                _remover_entrada_troca(sub_fd, filho, profundidade + 1)
            else:
                os.unlink(filho, dir_fd=sub_fd)
    finally:
        os.close(sub_fd)
    os.rmdir(nome, dir_fd=dir_fd)


def _processar_entrada(
    ctx: _ContextoRecepcao,
    troca_fd: int,
    nome: str,
    recebidos_ids: set[str],
    ultimo_id: str | None,
) -> tuple[str, dict[str, Any], dict[str, Any] | None, str | None]:
    staging_dir = Path(tempfile.mkdtemp(prefix=".lote_", dir=str(ctx.staging_base)))
    os.chmod(staging_dir, 0o700)
    max_total = ctx.max_bytes_lote + MAX_BYTES_MANIFESTO + MAX_BYTES_SIG
    try:
        copia = _copiar_entrada_defensiva(troca_fd, nome, staging_dir, max_total)
        try:
            data_c, id_lote = _passo1_estrutura(nome, copia, staging_dir, ctx.max_bytes_lote)
            _passo2_assinatura(staging_dir, ctx, id_lote)
            manifesto = _passo3_manifesto(staging_dir, data_c, id_lote, ctx.principal)
            raw_dados = _passo4_integridade_dados(staging_dir, manifesto)
            linhas_raw = _passo5_contagens(raw_dados, manifesto)
            alerta = _passo6_anti_replay(manifesto, recebidos_ids, ultimo_id, nome)
            linhas_manifesto, arquivos_dec = _passo7_formato_dados(linhas_raw, manifesto)
        except _RecusaLote as rec:
            dest_rec = _preservar_recusado(ctx.recusados_dir, nome, staging_dir, rec)
            erro_limpeza: str | None = None
            try:
                _remover_entrada_troca(troca_fd, nome)
            except OSError as exc:
                erro_limpeza = str(exc)[:200]
            item_rec: dict[str, Any] = {
                "lote": nome,
                "id_lote": rec.id_lote,
                "passo_falha": rec.passo,
                "causa": rec.causa,
                "detalhe": rec.detalhe,
                "preservado_em": str(dest_rec),
            }
            if erro_limpeza:
                item_rec["erro_limpeza"] = erro_limpeza
            return "recusado", item_rec, None, ultimo_id

        trabalho = str(manifesto["trabalho"])
        destino = _materializar_aprovado(
            ctx.chegada_dir,
            _ConteudoAprovado(
                trabalho=trabalho,
                nome=nome,
                staging_dir=staging_dir,
                linhas_manifesto=linhas_manifesto,
                arquivos_dec=arquivos_dec,
            ),
        )
        recebido_em = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        _registrar_recebido(
            ctx.recebidos_arq,
            {
                "id_lote": id_lote,
                "lote": nome,
                "trabalho": trabalho,
                "coletor": manifesto["coletor"],
                "sha256_dados": manifesto["dados"]["sha256"],
                "recebido_em": recebido_em,
                "destino": str(destino),
            },
        )
        recebidos_ids.add(id_lote)
        erro_limpeza = None
        try:
            _remover_entrada_troca(troca_fd, nome)
        except OSError as exc:
            erro_limpeza = str(exc)[:200]

        item_ok: dict[str, Any] = {
            "lote": nome,
            "id_lote": id_lote,
            "trabalho": trabalho,
            "destino": str(destino),
            "dados": manifesto["dados"],
            "contagem": manifesto["contagem"],
            "recebido_em": recebido_em,
        }
        if erro_limpeza:
            item_ok["erro_limpeza"] = erro_limpeza
        return "aprovado", item_ok, alerta, id_lote
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)


def puxar_lotes(
    *,
    dir_troca: Path | str | None = None,
    dir_lotes_casa: Path | str | None = None,
    signatarios_arq: Path | str | None = None,
    principal: str = PRINCIPAL_PADRAO,
    namespace: str = NAMESPACE_PADRAO,
    max_bytes_lote: int = MAX_BYTES_LOTE_PADRAO,
) -> dict[str, Any]:
    """Busca, confere em sete passos e materializa lotes finalizados da área de troca."""
    ctx, troca_fd = _preparar_contexto(
        (dir_troca, dir_lotes_casa, signatarios_arq),
        principal,
        namespace,
        max_bytes_lote,
    )
    lock_path = ctx.dir_lotes / ".recepcao.lock"
    try:
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        os.close(troca_fd)
        raise FalhaFonte("ambiente-recepcao-indisponivel", detalhe=f"trava recepcao falhou: {exc}") from exc

    aprovados: list[dict[str, Any]] = []
    recusados: list[dict[str, Any]] = []
    ignorados_parciais: list[str] = []
    alertas: list[dict[str, Any]] = []
    falha_limpeza = False

    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        recebidos_ids, ultimo_id = _ler_recebidos(ctx.recebidos_arq)
        for nome in sorted(os.listdir(troca_fd)):
            if nome.startswith("."):
                ignorados_parciais.append(nome)
                continue
            status, item, alerta, ultimo_id = _processar_entrada(ctx, troca_fd, nome, recebidos_ids, ultimo_id)
            if item.get("erro_limpeza"):
                falha_limpeza = True
            if status == "aprovado":
                aprovados.append(item)
            else:
                recusados.append(item)
            if alerta is not None:
                alertas.append(alerta)
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)
            os.close(troca_fd)

    resultado: dict[str, Any] = {
        "ok": not falha_limpeza,
        "aprovados": aprovados,
        "recusados": recusados,
        "ignorados_parciais": ignorados_parciais,
        "alertas": alertas,
        "chegada_dir": str(ctx.chegada_dir),
        "recusados_dir": str(ctx.recusados_dir),
    }
    if falha_limpeza:
        resultado["causa"] = "falha-limpeza-troca"
    return resultado
