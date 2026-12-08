"""Puxador, conferente em sete passos e remontador v2 do lado da casa (#4787; #4849 t5).

Roda exclusivamente na conta da casa (`claudinho`), sem privilégio de root e sem
abrir conexão com a conta isolada `pf-coleta`. Varre a área de troca ignorando
entradas provisórias iniciadas por ponto, copia defensivamente cada lote para
área privada do sandbox via `O_NOFOLLOW` e `fstat(S_ISREG)`, aplica a conferência
em sete passos em fluxo sobre a cópia isolada e entrega em `chegada/` ou preserva
intacto em `recusados/` com `recusa.json`.

Em lotes `versao_formato=2`, valida `tipo="bancada"`, `particao` e `fatia`,
informa partes recebidas/faltantes por `conjunto_id` e remonta atomicamente
`chegada/<trabalho>/conjunto_<conjunto_id>/` assim que todas as partes
`1..total_partes` são aprovadas, conferindo `tamanho_completo` e `sha256_completo`.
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
from dataclasses import dataclass, field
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
VERSOES_CONHECIDAS = frozenset({1, 2})
VERSAO_V1 = 1
VERSAO_V2 = 2
MAX_BYTES_LOTE_PADRAO = 64 * 1024 * 1024
MAX_BYTES_MANIFESTO = 1 * 1024 * 1024
MAX_BYTES_SIG = 64 * 1024
SSH_VERIFY_TIMEOUT_S = 15.0
ARQUIVOS_ESPERADOS = frozenset({"dados.ndjson", "manifesto.json", "manifesto.json.sig"})
TIPOS_LINHA = frozenset({"manifesto", "bruto", "derivado"})
TIPOS_LINHA_V2 = frozenset({"manifesto", "bruto", "derivado", "bancada"})
_TIPOS_ARQUIVO_V1 = frozenset({"bruto", "derivado"})
_TIPOS_ARQUIVO_V2 = frozenset({"bruto", "derivado", "bancada"})
_CHAVES_PARTICAO = frozenset({"conjunto_id", "parte", "total_partes"})
_CHAVES_FATIA = frozenset({"indice", "total", "offset", "tamanho_completo", "sha256_completo"})
_PASSO_ESTRUTURA = 1
_PASSO_ASSINATURA = 2
_PASSO_VERSAO = 3
_PASSO_INTEGRIDADE = 4
_PASSO_CONTAGENS = 5
_PASSO_REPLAY = 6
_PASSO_FORMATO = 7
_PARTES_CAMINHO_REL = 2
_MAX_PROFUNDIDADE_BANCADA = 8
_MAX_PROFUNDIDADE_REMOCAO = 8
_CHUNK_LEITURA = 65536
_UTF8_BOM = b"\xef\xbb\xbf"
_RE_UUID_V7 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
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


class _ErroRemontagem(Exception):
    def __init__(self, causa: str, detalhe: str) -> None:
        super().__init__(f"{causa}: {detalhe}")
        self.causa = causa
        self.detalhe = detalhe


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
class _ConteudoMaterializado:
    trabalho: str
    nome: str
    staging_dir: Path
    conteudo_dir: Path


@dataclass(frozen=True)
class _FatiaValidada:
    indice: int
    total: int
    offset: int
    tamanho_completo: int
    sha256_completo: str

    def como_dict(self) -> dict[str, Any]:
        return {
            "indice": self.indice,
            "total": self.total,
            "offset": self.offset,
            "tamanho_completo": self.tamanho_completo,
            "sha256_completo": self.sha256_completo,
        }


@dataclass(frozen=True)
class _LinhaArquivoDecodificada:
    caminho: str
    dados: bytes
    fatia: _FatiaValidada | None


@dataclass
class _EstadoPasso7:
    id_lote: str
    versao: int
    tipos_perm: frozenset[str]
    conteudo_dir: Path
    por_tipo: dict[str, int]
    vistos_inteiros: set[str] = field(default_factory=set)
    vistos_fatias: dict[str, set[int]] = field(default_factory=dict)
    meta_fatias: list[dict[str, Any]] = field(default_factory=list)
    arquivos_n: int = 0
    bytes_arqs: int = 0
    manifesto_fh: Any = None


@dataclass
class _AcumuladorConjunto:
    tmp_conj: Path
    vistos_inteiros: set[str] = field(default_factory=set)
    fatias_por_caminho: dict[str, list[tuple[Path, dict[str, Any]]]] = field(default_factory=dict)
    manifesto_fh: Any = None
    arqs_inteiros: int = 0
    partes_nomes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _ResultadoEntrada:
    status: str
    item: dict[str, Any]
    alertas: list[dict[str, Any]]
    ultimo_id: str | None
    conjunto_montado: dict[str, Any] | None = None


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


def _tipos_da_versao(versao: int) -> frozenset[str]:
    return TIPOS_LINHA_V2 if versao == VERSAO_V2 else TIPOS_LINHA


def _tipos_arquivo_da_versao(versao: int) -> frozenset[str]:
    return _TIPOS_ARQUIVO_V2 if versao == VERSAO_V2 else _TIPOS_ARQUIVO_V1


def _garantir_dir_privado(pasta: Path) -> None:
    if pasta.is_symlink():
        raise FalhaFonte("ambiente-recepcao-indisponivel", detalhe=f"diretorio {pasta} e symlink")
    try:
        pasta.mkdir(parents=True, exist_ok=True)
        os.chmod(pasta, 0o700)
    except OSError as exc:
        raise FalhaFonte("ambiente-recepcao-indisponivel", detalhe=f"nao foi possivel criar {pasta}: {exc}") from exc


def _garantir_pais_privados(base: Path, destino: Path) -> None:
    rel = destino.parent.relative_to(base)
    atual = base
    for seg in rel.parts:
        atual = atual / seg
        atual.mkdir(exist_ok=True)
        os.chmod(atual, 0o700)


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


def _validar_bloco_particao(manifesto: dict[str, Any], versao: int, id_lote: str) -> None:
    if versao == VERSAO_V1:
        if "particao" in manifesto:
            raise _RecusaLote(_PASSO_VERSAO, "particao-nao-permitida-v1", "particao em lote v1", id_lote=id_lote)
        return
    particao = manifesto.get("particao")
    if not isinstance(particao, dict) or set(particao.keys()) != _CHAVES_PARTICAO:
        raise _RecusaLote(_PASSO_VERSAO, "particao-invalida", "bloco particao ausente ou fora do contrato", id_lote=id_lote)
    cid = particao.get("conjunto_id")
    parte = particao.get("parte")
    total = particao.get("total_partes")
    if (
        not isinstance(cid, str)
        or not _RE_UUID_V7.fullmatch(cid)
        or not _eh_int_puro(parte)
        or not _eh_int_puro(total)
        or total < 1
        or parte < 1
        or parte > total
    ):
        raise _RecusaLote(_PASSO_VERSAO, "particao-invalida", f"particao={particao!r}", id_lote=id_lote)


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
    tipos_esp = _tipos_da_versao(int(versao))
    if (
        not _eh_int_puro(dados.get("bytes"))
        or dados["bytes"] <= 0
        or not isinstance(dados.get("sha256"), str)
        or not _RE_SHA256.fullmatch(dados["sha256"])
        or not _eh_int_puro(dados.get("linhas"))
        or dados["linhas"] <= 0
        or not isinstance(por_tipo, dict)
        or set(por_tipo.keys()) != tipos_esp
        or not all(_eh_int_puro(v) and v >= 0 for v in por_tipo.values())
        or not _eh_int_puro(contagem.get("arquivos"))
        or contagem["arquivos"] < 0
        or not _eh_int_puro(contagem.get("bytes"))
        or contagem["bytes"] < 0
    ):
        raise _RecusaLote(_PASSO_VERSAO, "manifesto-campos-invalidos", "campos dados/contagem fora do contrato", id_lote=id_lote)
    _validar_bloco_particao(manifesto, int(versao), id_lote)
    return manifesto


def _passo4_integridade_dados(staging_dir: Path, manifesto: dict[str, Any]) -> Path:
    id_lote = str(manifesto["id_lote"])
    dados_path = staging_dir / "dados.ndjson"
    hasher = hashlib.sha256()
    total = 0
    primeiro = True
    with dados_path.open("rb") as fh:
        while True:
            bloco = fh.read(_CHUNK_LEITURA)
            if not bloco:
                break
            if primeiro:
                primeiro = False
                if bloco.startswith(_UTF8_BOM):
                    raise _RecusaLote(_PASSO_INTEGRIDADE, "dados-com-bom", "dados.ndjson traz BOM UTF-8", id_lote=id_lote)
            total += len(bloco)
            hasher.update(bloco)

    esp_bytes = int(manifesto["dados"]["bytes"])
    if total != esp_bytes:
        raise _RecusaLote(
            _PASSO_INTEGRIDADE,
            "tamanho-dados-divergente",
            f"real={total} manifesto={esp_bytes}",
            id_lote=id_lote,
        )
    sha_real = hasher.hexdigest()
    if sha_real != manifesto["dados"]["sha256"]:
        raise _RecusaLote(
            _PASSO_INTEGRIDADE,
            "sha256-dados-divergente",
            f"real={sha_real[:16]} manifesto={str(manifesto['dados']['sha256'])[:16]}",
            id_lote=id_lote,
        )
    return dados_path


def _passo5_contagens(dados_path: Path, manifesto: dict[str, Any]) -> None:
    id_lote = str(manifesto["id_lote"])
    versao = int(manifesto["versao_formato"])
    tipos_perm = _tipos_da_versao(versao)
    tipos_arq = _tipos_arquivo_da_versao(versao)
    por_tipo = {t: 0 for t in tipos_perm}
    n_linhas = 0
    arquivos = 0
    bytes_arqs = 0
    invalida_sintaxe = False

    with dados_path.open("rb") as fh:
        for linha in fh:
            n_linhas += 1
            if invalida_sintaxe:
                continue
            try:
                obj = json.loads(linha.decode("utf-8"))
            except (ValueError, UnicodeError):
                invalida_sintaxe = True
                continue
            if not isinstance(obj, dict) or obj.get("tipo") not in tipos_perm:
                invalida_sintaxe = True
                continue
            tipo = str(obj["tipo"])
            por_tipo[tipo] += 1
            if tipo in tipos_arq:
                arquivos += 1
                tam = obj.get("tamanho")
                if not _eh_int_puro(tam) or tam < 0:
                    invalida_sintaxe = True
                    continue
                bytes_arqs += int(tam)

    esp_linhas = int(manifesto["dados"]["linhas"])
    if n_linhas != esp_linhas:
        raise _RecusaLote(
            _PASSO_CONTAGENS,
            "contagem-linhas-divergente",
            f"real={n_linhas} manifesto={esp_linhas}",
            id_lote=id_lote,
        )
    if invalida_sintaxe:
        return
    esp_cont = manifesto["contagem"]
    if por_tipo != esp_cont["por_tipo"] or arquivos != esp_cont["arquivos"] or bytes_arqs != esp_cont["bytes"]:
        raise _RecusaLote(
            _PASSO_CONTAGENS,
            "contagens-divergentes",
            f"real=(por_tipo={por_tipo}, arquivos={arquivos}, bytes={bytes_arqs})",
            id_lote=id_lote,
        )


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
    if not isinstance(caminho_rel, str) or "\\" in caminho_rel or "\x00" in caminho_rel or caminho_rel.startswith("/"):
        raise _RecusaLote(_PASSO_FORMATO, "caminho-rel-invalido", repr(caminho_rel), id_lote=id_lote)
    partes = PurePosixPath(caminho_rel).parts
    if not partes or partes[0] != tipo:
        raise _RecusaLote(_PASSO_FORMATO, "caminho-rel-invalido", caminho_rel, id_lote=id_lote)
    if tipo == "bancada":
        if len(partes) < _PARTES_CAMINHO_REL or len(partes) > (1 + _MAX_PROFUNDIDADE_BANCADA):
            raise _RecusaLote(_PASSO_FORMATO, "caminho-rel-invalido", caminho_rel, id_lote=id_lote)
        if any(p in ("", ".", "..") or p.startswith(".") for p in partes[1:]):
            raise _RecusaLote(_PASSO_FORMATO, "caminho-rel-invalido", caminho_rel, id_lote=id_lote)
        return "/".join(partes)

    if (
        len(partes) != _PARTES_CAMINHO_REL
        or partes[1] in ("", ".", "..")
        or partes[1].startswith(".")
    ):
        raise _RecusaLote(_PASSO_FORMATO, "caminho-rel-invalido", caminho_rel, id_lote=id_lote)
    return f"{partes[0]}/{partes[1]}"


def _validar_bloco_fatia(obj: dict[str, Any], versao: int, tam: int, id_lote: str) -> _FatiaValidada | None:
    if "fatia" not in obj or obj["fatia"] is None:
        return None
    if versao == VERSAO_V1:
        raise _RecusaLote(_PASSO_FORMATO, "fatia-nao-permitida-v1", "fatia em lote v1", id_lote=id_lote)
    fatia = obj["fatia"]
    if not isinstance(fatia, dict) or set(fatia.keys()) != _CHAVES_FATIA:
        raise _RecusaLote(_PASSO_FORMATO, "fatia-invalida", "bloco fatia fora do contrato", id_lote=id_lote)
    indice = fatia.get("indice")
    total = fatia.get("total")
    offset = fatia.get("offset")
    tam_comp = fatia.get("tamanho_completo")
    sha_comp = fatia.get("sha256_completo")
    if (
        not _eh_int_puro(indice)
        or not _eh_int_puro(total)
        or not _eh_int_puro(offset)
        or not _eh_int_puro(tam_comp)
        or total < 1
        or indice < 1
        or indice > total
        or offset < 0
        or tam_comp <= 0
        or (offset + tam) > tam_comp
        or not isinstance(sha_comp, str)
        or not _RE_SHA256.fullmatch(sha_comp)
    ):
        raise _RecusaLote(_PASSO_FORMATO, "fatia-invalida", f"fatia={fatia!r}", id_lote=id_lote)
    return _FatiaValidada(
        indice=int(indice),
        total=int(total),
        offset=int(offset),
        tamanho_completo=int(tam_comp),
        sha256_completo=sha_comp,
    )


def _validar_linha_arquivo(
    obj: dict[str, Any],
    tipo: str,
    idx: int,
    *,
    versao: int,
    id_lote: str,
) -> _LinhaArquivoDecodificada:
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
    fatia = _validar_bloco_fatia(obj, versao, int(tam), id_lote)
    try:
        dec = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise _RecusaLote(_PASSO_FORMATO, "base64-invalido", f"{caminho}: {exc}", id_lote=id_lote) from exc
    if len(dec) != tam or hashlib.sha256(dec).hexdigest() != sha_esp:
        raise _RecusaLote(_PASSO_FORMATO, "integridade-arquivo-invalida", caminho, id_lote=id_lote)
    return _LinhaArquivoDecodificada(caminho=caminho, dados=dec, fatia=fatia)


def _registrar_arquivo_no_staging(est: _EstadoPasso7, dec: _LinhaArquivoDecodificada) -> None:
    if dec.fatia is None:
        if dec.caminho in est.vistos_inteiros or dec.caminho in est.vistos_fatias:
            raise _RecusaLote(_PASSO_FORMATO, "caminho-rel-duplicado", dec.caminho, id_lote=est.id_lote)
        est.vistos_inteiros.add(dec.caminho)
        arq_dest = est.conteudo_dir / dec.caminho
        _garantir_pais_privados(est.conteudo_dir, arq_dest)
        arq_dest.write_bytes(dec.dados)
        os.chmod(arq_dest, 0o600)
        return

    if dec.caminho in est.vistos_inteiros:
        raise _RecusaLote(_PASSO_FORMATO, "caminho-rel-duplicado", dec.caminho, id_lote=est.id_lote)
    indices = est.vistos_fatias.setdefault(dec.caminho, set())
    if dec.fatia.indice in indices:
        raise _RecusaLote(_PASSO_FORMATO, "fatia-duplicada", f"{dec.caminho}#{dec.fatia.indice}", id_lote=est.id_lote)
    indices.add(dec.fatia.indice)

    dir_fatias = est.conteudo_dir / ".fatias"
    dir_fatias.mkdir(exist_ok=True)
    os.chmod(dir_fatias, 0o700)
    nome_bin = f"f{len(est.meta_fatias) + 1:06d}.bin"
    arq_bin = dir_fatias / nome_bin
    arq_bin.write_bytes(dec.dados)
    os.chmod(arq_bin, 0o600)
    est.meta_fatias.append(
        {
            "caminho_rel": dec.caminho,
            "arquivo_fatia": f".fatias/{nome_bin}",
            "tamanho": len(dec.dados),
            "sha256": hashlib.sha256(dec.dados).hexdigest(),
            **dec.fatia.como_dict(),
        }
    )


def _processar_linha_passo7(est: _EstadoPasso7, idx: int, linha: bytes) -> None:
    try:
        obj = _loads_json_estrito(linha)
    except (ValueError, UnicodeError) as exc:
        raise _RecusaLote(_PASSO_FORMATO, "json-linha-invalido", f"linha {idx}: {exc}", id_lote=est.id_lote) from exc
    if not isinstance(obj, dict):
        raise _RecusaLote(_PASSO_FORMATO, "linha-nao-objeto", f"linha {idx}", id_lote=est.id_lote)
    tipo = obj.get("tipo")
    if tipo not in est.tipos_perm:
        raise _RecusaLote(_PASSO_FORMATO, "tipo-linha-desconhecido", f"linha {idx}: {tipo!r}", id_lote=est.id_lote)
    est.por_tipo[tipo] += 1

    if tipo == "manifesto":
        reg = obj.get("registro")
        if not isinstance(reg, dict):
            raise _RecusaLote(_PASSO_FORMATO, "registro-manifesto-invalido", f"linha {idx}", id_lote=est.id_lote)
        if est.manifesto_fh is None:
            est.manifesto_fh = (est.conteudo_dir / "MANIFESTO.jsonl").open("w", encoding="utf-8")
        est.manifesto_fh.write(json.dumps(reg, ensure_ascii=False, allow_nan=False) + "\n")
        return

    dec = _validar_linha_arquivo(obj, tipo, idx, versao=est.versao, id_lote=est.id_lote)
    _registrar_arquivo_no_staging(est, dec)
    est.arquivos_n += 1
    est.bytes_arqs += len(dec.dados)


def _passo7_formato_dados(
    dados_path: Path,
    manifesto: dict[str, Any],
    conteudo_dir: Path,
) -> None:
    versao = int(manifesto["versao_formato"])
    tipos_perm = _tipos_da_versao(versao)
    est = _EstadoPasso7(
        id_lote=str(manifesto["id_lote"]),
        versao=versao,
        tipos_perm=tipos_perm,
        conteudo_dir=conteudo_dir,
        por_tipo={t: 0 for t in tipos_perm},
    )
    try:
        with dados_path.open("rb") as fh:
            for idx, linha in enumerate(fh, start=1):
                _processar_linha_passo7(est, idx, linha)
    finally:
        if est.manifesto_fh is not None:
            est.manifesto_fh.close()
            os.chmod(conteudo_dir / "MANIFESTO.jsonl", 0o600)

    if est.meta_fatias:
        arq_f = conteudo_dir / "fatias.json"
        arq_f.write_text(
            json.dumps(est.meta_fatias, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(arq_f, 0o600)

    esp_cont = manifesto["contagem"]
    if est.por_tipo != esp_cont["por_tipo"] or est.arquivos_n != esp_cont["arquivos"] or est.bytes_arqs != esp_cont["bytes"]:
        raise _RecusaLote(_PASSO_FORMATO, "contagens-finais-divergentes", f"por_tipo={est.por_tipo}", id_lote=est.id_lote)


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


def _materializar_aprovado(chegada_dir: Path, conteudo: _ConteudoMaterializado) -> Path:
    trab_dir = chegada_dir / conteudo.trabalho
    _garantir_dir_privado(trab_dir)
    destino_final = trab_dir / conteudo.nome
    tmp_dir = Path(tempfile.mkdtemp(prefix=f".tmp_{conteudo.nome}_", dir=str(trab_dir)))
    os.chmod(tmp_dir, 0o700)
    try:
        for arq_nome in ("dados.ndjson", "manifesto.json", "manifesto.json.sig"):
            shutil.copyfile(conteudo.staging_dir / arq_nome, tmp_dir / arq_nome)
            os.chmod(tmp_dir / arq_nome, 0o600)
        for item in sorted(conteudo.conteudo_dir.iterdir()):
            shutil.move(str(item), str(tmp_dir / item.name))
        os.rename(tmp_dir, destino_final)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    return destino_final


def _coletar_partes_conjunto_em_disco(
    trab_dir: Path,
    conjunto_id: str,
    total_partes_esp: int,
) -> tuple[dict[int, Path], list[dict[str, Any]]]:
    partes_dirs: dict[int, Path] = {}
    alertas: list[dict[str, Any]] = []
    if not trab_dir.is_dir():
        return partes_dirs, alertas
    for entrada in sorted(trab_dir.iterdir()):
        if not entrada.is_dir() or entrada.is_symlink() or not entrada.name.startswith("lote_"):
            continue
        arq_m = entrada / "manifesto.json"
        if not arq_m.is_file() or arq_m.is_symlink():
            continue
        try:
            man = json.loads(arq_m.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        part = man.get("particao") if isinstance(man, dict) else None
        if not isinstance(part, dict) or part.get("conjunto_id") != conjunto_id:
            continue
        if part.get("total_partes") != total_partes_esp:
            alertas.append(
                {
                    "tipo": "particao-inconsistente",
                    "conjunto_id": conjunto_id,
                    "lote": entrada.name,
                    "detalhe": f"total_partes={part.get('total_partes')} != {total_partes_esp}",
                }
            )
            continue
        num = part.get("parte")
        if _eh_int_puro(num) and 1 <= int(num) <= total_partes_esp:
            partes_dirs[int(num)] = entrada
    return partes_dirs, alertas


def _copiar_subarvore_parte(parte_dir: Path, sub: str, tmp_conj: Path, vistos: set[str]) -> int:
    origem_sub = parte_dir / sub
    if not origem_sub.is_dir() or origem_sub.is_symlink():
        return 0
    copiados = 0
    for raiz, dirs, arqs in os.walk(origem_sub, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        raiz_p = Path(raiz)
        for nome in sorted(arqs):
            if nome.startswith("."):
                continue
            src = raiz_p / nome
            if src.is_symlink() or not src.is_file():
                continue
            rel = str(src.relative_to(parte_dir).as_posix())
            if rel in vistos:
                raise _ErroRemontagem("arquivo-duplicado-no-conjunto", rel)
            vistos.add(rel)
            dest = tmp_conj / rel
            _garantir_pais_privados(tmp_conj, dest)
            shutil.copyfile(src, dest)
            os.chmod(dest, 0o600)
            copiados += 1
    return copiados


def _remontar_um_arquivo_fatiado(
    tmp_conj: Path,
    caminho_rel: str,
    fatias_itens: list[tuple[Path, dict[str, Any]]],
    vistos_inteiros: set[str],
) -> None:
    if caminho_rel in vistos_inteiros:
        raise _ErroRemontagem("conflito-arquivo-inteiro-e-fatiado", caminho_rel)
    ordenado = sorted(fatias_itens, key=lambda par: int(par[1]["indice"]))
    primeiro = ordenado[0][1]
    total_esp = int(primeiro["total"])
    tam_comp_esp = int(primeiro["tamanho_completo"])
    sha_comp_esp = str(primeiro["sha256_completo"])

    if len(ordenado) != total_esp:
        raise _ErroRemontagem("lacuna-de-fatia", f"{caminho_rel}: recebidas={len(ordenado)} esperado={total_esp}")

    dest = tmp_conj / caminho_rel
    _garantir_pais_privados(tmp_conj, dest)
    hasher = hashlib.sha256()
    offset_esp = 0
    with dest.open("wb") as out:
        for idx_esp, (parte_dir, desc) in enumerate(ordenado, start=1):
            if (
                int(desc["indice"]) != idx_esp
                or int(desc["total"]) != total_esp
                or int(desc["tamanho_completo"]) != tam_comp_esp
                or str(desc["sha256_completo"]) != sha_comp_esp
                or int(desc["offset"]) != offset_esp
            ):
                raise _ErroRemontagem("sequencia-fatia-invalida", f"{caminho_rel}#{idx_esp}")
            arq_f = parte_dir / str(desc["arquivo_fatia"])
            try:
                fd_f = os.open(arq_f, _FLAGS_ARQ_SEGURO)
            except OSError as exc:
                raise _ErroRemontagem("arquivo-fatia-ausente", f"{caminho_rel}#{idx_esp}") from exc
            lidos_f = 0
            try:
                if not stat.S_ISREG(os.fstat(fd_f).st_mode):
                    raise _ErroRemontagem("arquivo-fatia-ausente", f"{caminho_rel}#{idx_esp}")
                while True:
                    bloco = os.read(fd_f, _CHUNK_LEITURA)
                    if not bloco:
                        break
                    out.write(bloco)
                    hasher.update(bloco)
                    lidos_f += len(bloco)
            finally:
                os.close(fd_f)
            if lidos_f != int(desc["tamanho"]):
                raise _ErroRemontagem("tamanho-fatia-divergente", f"{caminho_rel}#{idx_esp}")
            offset_esp += lidos_f

    os.chmod(dest, 0o600)
    if offset_esp != tam_comp_esp or hasher.hexdigest() != sha_comp_esp:
        raise _ErroRemontagem(
            "sha256-completo-divergente",
            f"{caminho_rel}: bytes={offset_esp}/{tam_comp_esp}",
        )


def _incorporar_parte_no_conjunto(acum: _AcumuladorConjunto, pdir: Path) -> None:
    acum.partes_nomes.append(pdir.name)
    try:
        fd_m = os.open(pdir / "MANIFESTO.jsonl", _FLAGS_ARQ_SEGURO)
    except FileNotFoundError:
        fd_m = -1
    if fd_m >= 0:
        try:
            if stat.S_ISREG(os.fstat(fd_m).st_mode):
                if acum.manifesto_fh is None:
                    acum.manifesto_fh = (acum.tmp_conj / "MANIFESTO.jsonl").open("w", encoding="utf-8")
                with os.fdopen(fd_m, "r", encoding="utf-8", closefd=False) as fh_m:
                    for ln in fh_m:
                        acum.manifesto_fh.write(ln)
        finally:
            os.close(fd_m)

    for sub in ("bruto", "derivado", "bancada"):
        acum.arqs_inteiros += _copiar_subarvore_parte(pdir, sub, acum.tmp_conj, acum.vistos_inteiros)

    try:
        fd_f = os.open(pdir / "fatias.json", _FLAGS_ARQ_SEGURO)
    except FileNotFoundError:
        return
    try:
        if not stat.S_ISREG(os.fstat(fd_f).st_mode):
            return
        with os.fdopen(fd_f, "r", encoding="utf-8", closefd=False) as fh_f:
            lista = json.loads(fh_f.read())
    except ValueError as exc:
        raise _ErroRemontagem("fatias-json-invalido", pdir.name) from exc
    finally:
        os.close(fd_f)
    if not isinstance(lista, list):
        raise _ErroRemontagem("fatias-json-invalido", pdir.name)
    for desc in lista:
        if not isinstance(desc, dict) or not isinstance(desc.get("caminho_rel"), str):
            raise _ErroRemontagem("fatias-json-invalido", pdir.name)
        acum.fatias_por_caminho.setdefault(desc["caminho_rel"], []).append((pdir, desc))


def _remontar_conjunto(
    trab_dir: Path,
    trabalho: str,
    conjunto_id: str,
    partes_dirs: dict[int, Path],
    total_partes: int,
) -> dict[str, Any]:
    destino = trab_dir / f"conjunto_{conjunto_id}"
    tmp_conj = Path(tempfile.mkdtemp(prefix=f".tmp_conjunto_{conjunto_id}_", dir=str(trab_dir)))
    os.chmod(tmp_conj, 0o700)
    acum = _AcumuladorConjunto(tmp_conj=tmp_conj)
    try:
        try:
            for num in range(1, total_partes + 1):
                _incorporar_parte_no_conjunto(acum, partes_dirs[num])
        finally:
            if acum.manifesto_fh is not None:
                acum.manifesto_fh.close()
                os.chmod(tmp_conj / "MANIFESTO.jsonl", 0o600)

        for caminho_rel in sorted(acum.fatias_por_caminho):
            _remontar_um_arquivo_fatiado(
                tmp_conj,
                caminho_rel,
                acum.fatias_por_caminho[caminho_rel],
                acum.vistos_inteiros,
            )

        montado_em = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        meta_conj = {
            "conjunto_id": conjunto_id,
            "trabalho": trabalho,
            "total_partes": total_partes,
            "partes": acum.partes_nomes,
            "arquivos_inteiros": acum.arqs_inteiros,
            "arquivos_fatiados": len(acum.fatias_por_caminho),
            "montado_em": montado_em,
        }
        arq_meta = tmp_conj / "conjunto.json"
        arq_meta.write_text(json.dumps(meta_conj, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
        os.chmod(arq_meta, 0o600)
        os.rename(tmp_conj, destino)
        return {**meta_conj, "destino": str(destino)}
    except Exception:
        shutil.rmtree(tmp_conj, ignore_errors=True)
        raise


def _avaliar_particao_pos_aprovacao(
    chegada_dir: Path,
    trabalho: str,
    manifesto: dict[str, Any],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, list[dict[str, Any]]]:
    particao = manifesto.get("particao")
    if not isinstance(particao, dict):
        return None, None, []
    conjunto_id = str(particao["conjunto_id"])
    parte = int(particao["parte"])
    total_partes = int(particao["total_partes"])
    trab_dir = chegada_dir / trabalho
    partes_dirs, alertas = _coletar_partes_conjunto_em_disco(trab_dir, conjunto_id, total_partes)
    recebidas = sorted(partes_dirs.keys())
    faltantes = [n for n in range(1, total_partes + 1) if n not in partes_dirs]
    info_particao: dict[str, Any] = {
        "conjunto_id": conjunto_id,
        "parte": parte,
        "total_partes": total_partes,
        "partes_recebidas": recebidas,
        "partes_faltantes": faltantes,
        "completo": not faltantes,
    }
    if faltantes or alertas:
        return info_particao, None, alertas

    destino_conj = trab_dir / f"conjunto_{conjunto_id}"
    if destino_conj.exists():
        return info_particao, None, alertas
    try:
        montado = _remontar_conjunto(trab_dir, trabalho, conjunto_id, partes_dirs, total_partes)
        return info_particao, montado, alertas
    except _ErroRemontagem as exc:
        alertas.append(
            {
                "tipo": "falha-remontagem-conjunto",
                "conjunto_id": conjunto_id,
                "trabalho": trabalho,
                "causa": exc.causa,
                "detalhe": exc.detalhe,
            }
        )
        return info_particao, None, alertas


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
) -> _ResultadoEntrada:
    staging_dir = Path(tempfile.mkdtemp(prefix=".lote_", dir=str(ctx.staging_base)))
    os.chmod(staging_dir, 0o700)
    conteudo_dir = staging_dir / "_conteudo"
    conteudo_dir.mkdir(mode=0o700)
    max_total = ctx.max_bytes_lote + MAX_BYTES_MANIFESTO + MAX_BYTES_SIG
    try:
        copia = _copiar_entrada_defensiva(troca_fd, nome, staging_dir, max_total)
        try:
            data_c, id_lote = _passo1_estrutura(nome, copia, staging_dir, ctx.max_bytes_lote)
            _passo2_assinatura(staging_dir, ctx, id_lote)
            manifesto = _passo3_manifesto(staging_dir, data_c, id_lote, ctx.principal)
            dados_path = _passo4_integridade_dados(staging_dir, manifesto)
            _passo5_contagens(dados_path, manifesto)
            alerta = _passo6_anti_replay(manifesto, recebidos_ids, ultimo_id, nome)
            _passo7_formato_dados(dados_path, manifesto, conteudo_dir)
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
            return _ResultadoEntrada("recusado", item_rec, [], ultimo_id)

        trabalho = str(manifesto["trabalho"])
        destino = _materializar_aprovado(
            ctx.chegada_dir,
            _ConteudoMaterializado(
                trabalho=trabalho,
                nome=nome,
                staging_dir=staging_dir,
                conteudo_dir=conteudo_dir,
            ),
        )
        recebido_em = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        reg_rec: dict[str, Any] = {
            "id_lote": id_lote,
            "lote": nome,
            "trabalho": trabalho,
            "coletor": manifesto["coletor"],
            "versao_formato": manifesto["versao_formato"],
            "sha256_dados": manifesto["dados"]["sha256"],
            "recebido_em": recebido_em,
            "destino": str(destino),
        }
        if isinstance(manifesto.get("particao"), dict):
            reg_rec["particao"] = manifesto["particao"]
        _registrar_recebido(ctx.recebidos_arq, reg_rec)
        recebidos_ids.add(id_lote)
        erro_limpeza = None
        try:
            _remover_entrada_troca(troca_fd, nome)
        except OSError as exc:
            erro_limpeza = str(exc)[:200]

        alertas_item: list[dict[str, Any]] = [alerta] if alerta is not None else []
        info_part, conj_montado, alertas_conj = _avaliar_particao_pos_aprovacao(ctx.chegada_dir, trabalho, manifesto)
        alertas_item.extend(alertas_conj)

        item_ok: dict[str, Any] = {
            "lote": nome,
            "id_lote": id_lote,
            "trabalho": trabalho,
            "versao_formato": manifesto["versao_formato"],
            "destino": str(destino),
            "dados": manifesto["dados"],
            "contagem": manifesto["contagem"],
            "recebido_em": recebido_em,
        }
        if info_part is not None:
            item_ok["particao"] = info_part
        if erro_limpeza:
            item_ok["erro_limpeza"] = erro_limpeza
        return _ResultadoEntrada("aprovado", item_ok, alertas_item, id_lote, conjunto_montado=conj_montado)
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)


def puxar_lotes(  # noqa: PLR0913 — contrato público retrocompatível com parâmetros opcionais nomeados
    *,
    dir_troca: Path | str | None = None,
    dir_lotes_casa: Path | str | None = None,
    signatarios_arq: Path | str | None = None,
    principal: str = PRINCIPAL_PADRAO,
    namespace: str = NAMESPACE_PADRAO,
    max_bytes_lote: int = MAX_BYTES_LOTE_PADRAO,
) -> dict[str, Any]:
    """Busca, confere em sete passos e materializa lotes v1/v2 da área de troca."""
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
    conjuntos_montados: list[dict[str, Any]] = []
    falha_limpeza = False

    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        recebidos_ids, ultimo_id = _ler_recebidos(ctx.recebidos_arq)
        for nome in sorted(os.listdir(troca_fd)):
            if nome.startswith("."):
                ignorados_parciais.append(nome)
                continue
            res_ent = _processar_entrada(ctx, troca_fd, nome, recebidos_ids, ultimo_id)
            ultimo_id = res_ent.ultimo_id
            if res_ent.item.get("erro_limpeza"):
                falha_limpeza = True
            if res_ent.status == "aprovado":
                aprovados.append(res_ent.item)
            else:
                recusados.append(res_ent.item)
            alertas.extend(res_ent.alertas)
            if res_ent.conjunto_montado is not None:
                conjuntos_montados.append(res_ent.conjunto_montado)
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
        "conjuntos_montados": conjuntos_montados,
        "chegada_dir": str(ctx.chegada_dir),
        "recusados_dir": str(ctx.recusados_dir),
    }
    if falha_limpeza:
        resultado["causa"] = "falha-limpeza-troca"
    return resultado
