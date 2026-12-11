"""front — camada de serviço única da lista declarada de consumidores da Taipa.

Carrega `registro/consumidores-taipa.json` e `registro/taipa-versao.json`, extrai
versões da imagem `platafirma/ui` em Dockerfiles (cópia literal ou estágio via
`ARG TAIPA_IMAGEM` / `FROM ${TAIPA_IMAGEM} AS <alias>`), consulta a versão servida
na origem para consumidores em modo serviço, mede todos os consumidores declarados
contra a versão publicada em `platafirma-ui/src/base/package.json` e aponta
Dockerfiles fora da lista que copiam a Taipa.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

ESQUEMA_CONSUMIDORES = "consumidores-taipa/1"
ESQUEMA_CONSUMIDORES_V2 = "consumidores-taipa/2"
ESQUEMAS_CONSUMIDORES = frozenset({ESQUEMA_CONSUMIDORES, ESQUEMA_CONSUMIDORES_V2})
ESQUEMA_TAIPA_VERSAO = "taipa-versao/1"

REPOSITORIO_UI = "platafirma-ui"
REPOSITORIO_HARNESS = "platafirma-harness"
IMAGEM_TAIPA = "platafirma/ui"
PACOTE_UI_REL = Path("src/base/package.json")

MODO_COPIA = "copia"
MODO_SERVICO = "servico"
MODOS_VALIDOS = frozenset({MODO_COPIA, MODO_SERVICO})

FONTE_DOCKERFILE = "dockerfile"
FONTE_LUGAR_UNICO = "lugar-unico"
FONTES_COPIA_VALIDAS = frozenset({FONTE_DOCKERFILE, FONTE_LUGAR_UNICO})

TIMEOUT_ORIGEM_S = 5.0
TIMEOUT_DOCKER_S = 30.0
_FORMATO_INSPECT = "{{.Id}} {{range .RepoDigests}}{{.}} {{end}}"
MAX_BYTES_VERSAO_TXT = 256
MAX_PREVIA_CORPO = 60
HTTP_OK = 200

ESTADO_CONFORME = "conforme"
ESTADO_DIVERGENTE = "divergente"
ESTADO_NAO_CONSEGUI_OLHAR = "nao-consegui-olhar"

DIRS_IGNORADOS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv"})
SUBCAMINHOS_IGNORADOS = frozenset({("testes", "fixtures")})

_RE_FROM_AS = re.compile(
    r"^\s*FROM\s+(?:--\S+\s+)*(\S+)\s+AS\s+(\S+)\s*$",
    re.IGNORECASE,
)
_RE_COPY = re.compile(r"^\s*COPY\s+(.+)$", re.IGNORECASE)
_RE_FLAG_FROM = re.compile(r"^--from=(\S+)$", re.IGNORECASE)
_RE_ARG_TAIPA = re.compile(r"^\s*ARG\s+TAIPA_IMAGEM(?:\s*=\s*(.*))?\s*$", re.IGNORECASE)
_RE_VAR_TAIPA_IMAGEM = re.compile(r"^\$\{?TAIPA_IMAGEM\}?$")
_RE_SEMVER = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?$")
_RE_DIGEST_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
_RE_VERSAO_TXT = re.compile(r"^platafirma-ui ([0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?)$")
_RE_SLUG_SIMPLES = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class ErroListaConsumidores(ValueError):
    """Lista declarada de consumidores ou lugar único da Taipa ausente, ilegível ou fora do esquema."""


@dataclass(frozen=True, slots=True)
class TaipaVersao:
    """Versão e digest sha256 vigentes da imagem da Taipa em `registro/taipa-versao.json`."""

    imagem: str
    versao: str
    digest: str

    @property
    def referencia(self) -> str:
        """Referência completa `<imagem>:<versao>@<digest>`."""
        return f"{self.imagem}:{self.versao}@{self.digest}"


@dataclass(frozen=True, slots=True)
class ConsumidorTaipa:
    """Entrada declarada em `registro/consumidores-taipa.json`."""

    id: str
    repositorio: str
    dockerfile: str
    modo: str = MODO_COPIA
    fonte_copia: str = FONTE_DOCKERFILE
    origem: str | None = None
    stack: str | None = None
    servico: str | None = None


@dataclass(frozen=True, slots=True)
class ItemConsumidor:
    """Resultado determinístico da conferência de um consumidor declarado."""

    id: str
    repositorio: str
    dockerfile: str
    estado: str
    versoes_lidas: tuple[str, ...]
    linha: int | None
    detalhe: str


@dataclass(frozen=True, slots=True)
class ConsumidorNaoMedido:
    """Dockerfile fora da lista declarada que referencia `platafirma/ui`."""

    id: str
    repositorio: str
    dockerfile: str
    versoes_lidas: tuple[str, ...]
    linha: int | None
    detalhe: str


@dataclass(frozen=True, slots=True)
class ResultadoFront:
    """Saída agregada da conferência sobre a lista declarada e varredura de não medidos."""

    versao_esperada: str | None
    itens: tuple[ItemConsumidor, ...]
    nao_medidos: tuple[ConsumidorNaoMedido, ...]
    erro_versao_esperada: str = ""


@dataclass(frozen=True, slots=True)
class RefTaipa:
    """Referência à imagem `platafirma/ui` extraída de um Dockerfile."""

    linha: int
    tag: str
    digest: str
    referencia: str


@dataclass(frozen=True, slots=True)
class AnaliseLugarUnico:
    """Resultado da inspeção de um Dockerfile que consome a Taipa pelo lugar único."""

    linha_arg: int | None
    arg_com_valor_padrao: bool
    linha_estagio: int | None
    tem_copy_estagio: bool


@dataclass(frozen=True, slots=True)
class _ContextoConferencia:
    versao_esperada: str | None
    erro_versao: str
    raizes: Mapping[str, Path]
    taipa_versao: TaipaVersao | None
    consultar_origem: bool
    leitor_origem: Callable[[str], str] | None
    conferencia_digest: tuple[str, str] | None = None


class _SemRedirect(urllib.request.HTTPRedirectHandler):
    """Recusa qualquer 3xx para evitar seguir redirecionamento a página HTML de login."""

    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def _item(
    consumidor: ConsumidorTaipa,
    estado: str,
    detalhe: str,
    *,
    versoes: tuple[str, ...] = (),
    linha: int | None = None,
) -> ItemConsumidor:
    return ItemConsumidor(
        id=consumidor.id,
        repositorio=consumidor.repositorio,
        dockerfile=consumidor.dockerfile,
        estado=estado,
        versoes_lidas=versoes,
        linha=linha,
        detalhe=detalhe,
    )


def _base_registro_harness(
    nome_arquivo: str,
    raizes: Mapping[str, Path] | None = None,
) -> Path:
    """Resolve `registro/<nome_arquivo>` priorizando `raizes['platafirma-harness']` quando presente."""
    if raizes is not None:
        raiz_h = raizes.get(REPOSITORIO_HARNESS)
        if raiz_h is not None:
            cand = Path(raiz_h) / "registro" / nome_arquivo
            if cand.is_file():
                return cand
    env_dir = os.environ.get("PF_HARNESS_DIR", "").strip()
    base = Path(env_dir) if env_dir else Path(__file__).resolve().parents[2]
    return base / "registro" / nome_arquivo


def caminho_lista_padrao(raizes: Mapping[str, Path] | None = None) -> Path:
    """Localiza `registro/consumidores-taipa.json` a partir de `raizes`, `PF_HARNESS_DIR` ou do módulo."""
    return _base_registro_harness("consumidores-taipa.json", raizes)


def caminho_taipa_versao_padrao(raizes: Mapping[str, Path] | None = None) -> Path:
    """Localiza `registro/taipa-versao.json` a partir de `raizes`, `PF_HARNESS_DIR` ou do módulo."""
    return _base_registro_harness("taipa-versao.json", raizes)


def raizes_release_padrao() -> dict[str, Path]:
    """Mapeia `<familia> -> <PF_RELEASE_RAIZ>/<familia>/current` para famílias no ar."""
    raiz = Path(os.environ.get("PF_RELEASE_RAIZ", "/opt/platafirma"))
    if not raiz.is_dir():
        return {}
    mapa: dict[str, Path] = {}
    try:
        entradas = sorted(raiz.iterdir())
    except OSError:
        return {}
    for fam in entradas:
        if not fam.is_dir() or not fam.name.startswith("platafirma-"):
            continue
        atual = fam / "current"
        if atual.is_dir():
            mapa[fam.name] = atual
    return mapa


def ler_taipa_versao(
    caminho: Path | None = None,
    *,
    raizes: Mapping[str, Path] | None = None,
) -> TaipaVersao:
    """Lê e valida o lugar único `registro/taipa-versao.json`."""
    alvo = caminho if caminho is not None else caminho_taipa_versao_padrao(raizes)
    try:
        bruto = alvo.read_text(encoding="utf-8")
    except OSError as exc:
        raise ErroListaConsumidores(f"não consegui ler o lugar único da Taipa em {alvo}: {exc}") from exc

    try:
        dado = json.loads(bruto)
    except ValueError as exc:
        raise ErroListaConsumidores(f"JSON inválido em {alvo}: {exc}") from exc

    if not isinstance(dado, Mapping):
        raise ErroListaConsumidores(f"raiz de {alvo} deve ser objeto JSON")
    if dado.get("esquema") != ESQUEMA_TAIPA_VERSAO:
        raise ErroListaConsumidores(
            f"esquema inválido em {alvo}: esperado {ESQUEMA_TAIPA_VERSAO!r}, obtido {dado.get('esquema')!r}"
        )

    imagem_raw = dado.get("imagem")
    versao_raw = dado.get("versao")
    digest_raw = dado.get("digest")

    if not isinstance(imagem_raw, str) or imagem_raw.strip() != IMAGEM_TAIPA:
        raise ErroListaConsumidores(
            f"campo 'imagem' inválido em {alvo}: esperado {IMAGEM_TAIPA!r}, obtido {imagem_raw!r}"
        )
    if not isinstance(versao_raw, str) or not _RE_SEMVER.fullmatch(versao_raw.strip()):
        raise ErroListaConsumidores(f"campo 'versao' sem semver válido em {alvo}: {versao_raw!r}")
    if not isinstance(digest_raw, str) or not _RE_DIGEST_SHA256.fullmatch(digest_raw.strip()):
        raise ErroListaConsumidores(
            f"campo 'digest' inválido em {alvo} (esperado sha256:<64 hex>): {digest_raw!r}"
        )

    return TaipaVersao(
        imagem=imagem_raw.strip(),
        versao=versao_raw.strip(),
        digest=digest_raw.strip(),
    )


def _validar_caminho_relativo(valor: str, campo: str, indice: int) -> str:
    limpo = valor.strip()
    if not limpo:
        raise ErroListaConsumidores(f"consumidores[{indice}].{campo} vazio")
    if limpo.startswith("/") or "\\" in limpo:
        raise ErroListaConsumidores(f"consumidores[{indice}].{campo} deve ser caminho relativo POSIX: {valor!r}")
    partes = PurePosixPath(limpo).parts
    if ".." in partes or not partes:
        raise ErroListaConsumidores(f"consumidores[{indice}].{campo} contém segmento inválido '..': {valor!r}")
    return PurePosixPath(limpo).as_posix()


def _validar_origem_opcional(valor: Any, indice: int) -> str | None:
    if valor is None:
        return None
    if not isinstance(valor, str):
        raise ErroListaConsumidores(f"consumidores[{indice}].origem deve ser string ou null")
    limpo = valor.strip().rstrip("/")
    if not limpo:
        return None
    if not limpo.startswith(("https://", "http://")):
        raise ErroListaConsumidores(
            f"consumidores[{indice}].origem deve iniciar por https:// ou http://: {valor!r}"
        )
    return limpo


def _validar_slug_opcional(valor: Any, campo: str, indice: int) -> str | None:
    if valor is None:
        return None
    if not isinstance(valor, str) or not _RE_SLUG_SIMPLES.fullmatch(valor.strip()):
        raise ErroListaConsumidores(f"consumidores[{indice}].{campo} inválido: {valor!r}")
    return valor.strip()


def _validar_modo_e_fonte(entrada: Mapping[str, Any], esquema: str, indice: int) -> tuple[str, str]:
    modo_raw = entrada.get("modo")
    if modo_raw is None:
        if esquema == ESQUEMA_CONSUMIDORES_V2:
            raise ErroListaConsumidores(f"consumidores[{indice}].modo obrigatório em {esquema}")
        modo = MODO_COPIA
    elif isinstance(modo_raw, str) and modo_raw.strip() in MODOS_VALIDOS:
        modo = modo_raw.strip()
    else:
        raise ErroListaConsumidores(f"consumidores[{indice}].modo inválido: {modo_raw!r}")

    fonte_raw = entrada.get("fonte_copia")
    if modo == MODO_COPIA:
        if fonte_raw is None:
            if esquema == ESQUEMA_CONSUMIDORES_V2:
                raise ErroListaConsumidores(
                    f"consumidores[{indice}].fonte_copia obrigatório quando modo='copia' em {esquema}"
                )
            fonte_copia = FONTE_DOCKERFILE
        elif isinstance(fonte_raw, str) and fonte_raw.strip() in FONTES_COPIA_VALIDAS:
            fonte_copia = fonte_raw.strip()
        else:
            raise ErroListaConsumidores(f"consumidores[{indice}].fonte_copia inválido: {fonte_raw!r}")
    else:
        if fonte_raw is not None:
            raise ErroListaConsumidores(
                f"consumidores[{indice}].fonte_copia deve ser ausente/null quando modo='servico'"
            )
        fonte_copia = FONTE_DOCKERFILE
    return modo, fonte_copia


def _validar_entrada_consumidor(
    entrada: Any,
    indice: int,
    esquema: str,
    vistos_pares: set[tuple[str, str]],
    vistos_ids: set[str],
) -> ConsumidorTaipa:
    if not isinstance(entrada, Mapping):
        raise ErroListaConsumidores(f"consumidores[{indice}] deve ser objeto JSON")
    cid_raw = entrada.get("id")
    repo_raw = entrada.get("repositorio")
    df_raw = entrada.get("dockerfile")
    if not isinstance(cid_raw, str) or not cid_raw.strip():
        raise ErroListaConsumidores(f"consumidores[{indice}].id ausente ou inválido")
    if not isinstance(repo_raw, str) or not repo_raw.strip():
        raise ErroListaConsumidores(f"consumidores[{indice}].repositorio ausente ou inválido")
    if not isinstance(df_raw, str) or not df_raw.strip():
        raise ErroListaConsumidores(f"consumidores[{indice}].dockerfile ausente ou inválido")

    cid = cid_raw.strip()
    repo = _validar_caminho_relativo(repo_raw, "repositorio", indice)
    if "/" in repo:
        raise ErroListaConsumidores(f"consumidores[{indice}].repositorio não pode conter '/': {repo_raw!r}")
    dockerfile = _validar_caminho_relativo(df_raw, "dockerfile", indice)

    modo, fonte_copia = _validar_modo_e_fonte(entrada, esquema, indice)
    origem = _validar_origem_opcional(entrada.get("origem"), indice)
    stack = _validar_slug_opcional(entrada.get("stack"), "stack", indice)
    servico = _validar_slug_opcional(entrada.get("servico"), "servico", indice)

    if modo == MODO_COPIA and fonte_copia == FONTE_LUGAR_UNICO and (bool(stack) != bool(servico)):
        raise ErroListaConsumidores(
            f"consumidores[{indice}] deve informar 'stack' e 'servico' em par"
        )

    par = (repo, dockerfile)
    if par in vistos_pares:
        raise ErroListaConsumidores(f"consumidor duplicado em (repositorio, dockerfile): {repo}/{dockerfile}")
    if cid in vistos_ids:
        raise ErroListaConsumidores(f"consumidor com id duplicado: {cid!r}")
    vistos_pares.add(par)
    vistos_ids.add(cid)
    return ConsumidorTaipa(
        id=cid,
        repositorio=repo,
        dockerfile=dockerfile,
        modo=modo,
        fonte_copia=fonte_copia,
        origem=origem,
        stack=stack,
        servico=servico,
    )


def carregar_consumidores(
    caminho: Path | None = None,
    *,
    raizes: Mapping[str, Path] | None = None,
) -> tuple[ConsumidorTaipa, ...]:
    """Lê e valida a lista declarada de consumidores da Taipa."""
    alvo = caminho if caminho is not None else caminho_lista_padrao(raizes)
    try:
        bruto = alvo.read_text(encoding="utf-8")
    except OSError as exc:
        raise ErroListaConsumidores(f"não consegui ler a lista de consumidores em {alvo}: {exc}") from exc

    try:
        dado = json.loads(bruto)
    except ValueError as exc:
        raise ErroListaConsumidores(f"JSON inválido em {alvo}: {exc}") from exc

    if not isinstance(dado, Mapping):
        raise ErroListaConsumidores(f"raiz de {alvo} deve ser objeto JSON")
    esquema = dado.get("esquema")
    if not isinstance(esquema, str) or esquema not in ESQUEMAS_CONSUMIDORES:
        esperados = ", ".join(sorted(ESQUEMAS_CONSUMIDORES))
        raise ErroListaConsumidores(
            f"esquema inválido em {alvo}: esperado um de ({esperados}), obtido {esquema!r}"
        )

    itens_raw = dado.get("consumidores")
    if not isinstance(itens_raw, list) or not itens_raw:
        raise ErroListaConsumidores(f"campo 'consumidores' em {alvo} deve ser lista não vazia")

    vistos_pares: set[tuple[str, str]] = set()
    vistos_ids: set[str] = set()
    return tuple(
        _validar_entrada_consumidor(entrada, idx, esquema, vistos_pares, vistos_ids)
        for idx, entrada in enumerate(itens_raw)
    )


def listar_copias_lugar_unico(
    caminho: Path | None = None,
    *,
    raizes: Mapping[str, Path] | None = None,
) -> tuple[ConsumidorTaipa, ...]:
    """Devolve as consumidoras em modo cópia que leem a imagem da Taipa do lugar único."""
    return tuple(
        c
        for c in carregar_consumidores(caminho, raizes=raizes)
        if c.modo == MODO_COPIA and c.fonte_copia == FONTE_LUGAR_UNICO
    )


def _linhas_logicas(texto: str) -> list[tuple[int, str]]:
    """Une continuações com `\\` preservando o número da linha inicial (1-based)."""
    resultado: list[tuple[int, str]] = []
    acum: list[str] = []
    linha_inicio: int | None = None

    for numero, linha_raw in enumerate(texto.splitlines(), start=1):
        sem_dir = linha_raw.rstrip()
        if linha_inicio is None:
            if not sem_dir or sem_dir.lstrip().startswith("#"):
                continue
            linha_inicio = numero
        elif sem_dir.lstrip().startswith("#"):
            continue

        if sem_dir.endswith("\\"):
            acum.append(sem_dir[:-1].strip())
        else:
            acum.append(sem_dir.strip())
            resultado.append((linha_inicio, " ".join(p for p in acum if p)))
            acum = []
            linha_inicio = None

    if linha_inicio is not None and acum:
        resultado.append((linha_inicio, " ".join(p for p in acum if p)))
    return resultado


def _parsear_ref_taipa(ref: str) -> tuple[str, str] | None:
    """Separa `(tag, digest)` de uma referência à imagem `platafirma/ui`.

    Devolve `None` quando não aponta para `platafirma/ui`, `("", "")` quando falta
    tag semântica ou o digest após `@` não começa por `sha256:<hex>`,
    `("", "sha256:...")` quando traz apenas digest, e `(tag, digest)` com tag semântica.
    """
    limpo = ref.strip()
    if limpo == IMAGEM_TAIPA:
        return "", ""
    if limpo.startswith(f"{IMAGEM_TAIPA}@"):
        dig = limpo.split("@", 1)[1].strip()
        return ("", dig) if dig.startswith("sha256:") and len(dig) > len("sha256:") else ("", "")
    prefixo = f"{IMAGEM_TAIPA}:"
    if not limpo.startswith(prefixo):
        return None
    resto = limpo[len(prefixo) :]
    tag, sep, digest = resto.partition("@")
    tag = tag.strip()
    digest = digest.strip()
    if not tag or (sep and not (digest.startswith("sha256:") and len(digest) > len("sha256:"))):
        return "", ""
    return tag, digest if sep else ""


def _interpretar_ref_taipa(ref: str) -> tuple[str | None, bool]:
    """Separa `(versao, sem_tag)` de uma referência à imagem `platafirma/ui`."""
    par = _parsear_ref_taipa(ref)
    if par is None:
        return None, False
    return (par[0], False) if par[0] else (None, True)


def _extrair_flag_from_copy(corpo_copy: str) -> str | None:
    """Extrai o valor de `--from=<alvo>` das flags de uma instrução `COPY`."""
    for token in corpo_copy.split():
        if not token.startswith("--"):
            break
        m = _RE_FLAG_FROM.match(token)
        if m:
            return m.group(1)
    return None


def extrair_refs_taipa(
    texto: str,
    *,
    taipa_imagem: str | None = None,
) -> list[RefTaipa]:
    """Extrai referências estruturadas `RefTaipa` de `COPY --from` e `FROM ... AS`.

    Parser único consumido pelo lint de front, limpeza de imagens e preparo de build.
    Quando `taipa_imagem` é informado, resolve também estágios `FROM ${TAIPA_IMAGEM} AS <alias>`.
    """
    estagios: dict[str, tuple[int, str]] = {}
    refs: list[RefTaipa] = []

    for numero, instrucao in _linhas_logicas(texto):
        m_from = _RE_FROM_AS.match(instrucao)
        if m_from:
            imagem, alias = m_from.group(1), m_from.group(2).lower()
            estagios[alias] = (numero, imagem)
            continue

        m_copy = _RE_COPY.match(instrucao)
        if not m_copy:
            continue
        alvo_from = _extrair_flag_from_copy(m_copy.group(1))
        if not alvo_from:
            continue

        par_dir = _parsear_ref_taipa(alvo_from)
        if par_dir is not None:
            refs.append(RefTaipa(linha=numero, tag=par_dir[0], digest=par_dir[1], referencia=alvo_from.strip()))
            continue

        estagio = estagios.get(alvo_from.lower())
        if estagio is not None:
            linha_from, imagem_from = estagio
            if taipa_imagem and _RE_VAR_TAIPA_IMAGEM.fullmatch(imagem_from.strip()):
                imagem_resolvida = taipa_imagem.strip()
            else:
                imagem_resolvida = imagem_from.strip()
            par_est = _parsear_ref_taipa(imagem_resolvida)
            if par_est is not None:
                refs.append(
                    RefTaipa(linha=linha_from, tag=par_est[0], digest=par_est[1], referencia=imagem_resolvida)
                )

    return refs


def analisar_dockerfile_lugar_unico(texto: str) -> AnaliseLugarUnico:
    """Inspeciona se o Dockerfile declara `ARG TAIPA_IMAGEM` e `FROM ${TAIPA_IMAGEM} AS <alias>` com `COPY --from`."""
    linha_arg: int | None = None
    arg_com_valor_padrao = False
    estagios_taipa: dict[str, int] = {}
    linha_estagio: int | None = None
    tem_copy_estagio = False

    for numero, instrucao in _linhas_logicas(texto):
        m_arg = _RE_ARG_TAIPA.match(instrucao)
        if m_arg:
            if linha_arg is None:
                linha_arg = numero
            padrao = (m_arg.group(1) or "").strip().strip("\"'")
            if padrao:
                arg_com_valor_padrao = True
            continue

        m_from = _RE_FROM_AS.match(instrucao)
        if m_from:
            imagem, alias = m_from.group(1).strip(), m_from.group(2).lower()
            if _RE_VAR_TAIPA_IMAGEM.fullmatch(imagem):
                estagios_taipa[alias] = numero
                if linha_estagio is None:
                    linha_estagio = numero
            continue

        m_copy = _RE_COPY.match(instrucao)
        if m_copy:
            alvo_from = _extrair_flag_from_copy(m_copy.group(1))
            if alvo_from and alvo_from.lower() in estagios_taipa:
                tem_copy_estagio = True

    return AnaliseLugarUnico(
        linha_arg=linha_arg,
        arg_com_valor_padrao=arg_com_valor_padrao,
        linha_estagio=linha_estagio,
        tem_copy_estagio=tem_copy_estagio,
    )


def analisar_dockerfile_taipa(texto: str) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """Extrai cópias legíveis da Taipa e referências sem tag semântica num Dockerfile.

    Devolve `(versoes, sem_tag)`:
    - `versoes`: lista de `(linha, versao)` em ordem de leitura;
    - `sem_tag`: lista de `(linha, referencia)` para referências a `platafirma/ui` sem tag semântica.
    """
    versoes: list[tuple[int, str]] = []
    sem_tag: list[tuple[int, str]] = []
    for ref in extrair_refs_taipa(texto):
        if ref.tag:
            versoes.append((ref.linha, ref.tag))
        else:
            sem_tag.append((ref.linha, ref.referencia))
    return versoes, sem_tag


def extrair_versoes_taipa(texto: str) -> list[tuple[int, str]]:
    """Devolve lista `(linha, versao)` de cada cópia de `platafirma/ui` no Dockerfile."""
    versoes, _ = analisar_dockerfile_taipa(texto)
    return versoes


def ler_versao_esperada(raiz_ui: Path | None) -> tuple[str | None, str]:
    """Lê a versão esperada da Taipa em `platafirma-ui/src/base/package.json`."""
    if raiz_ui is None or not raiz_ui.is_dir():
        return None, "não consegui olhar: árvore de platafirma-ui ausente"
    pacote_path = raiz_ui / PACOTE_UI_REL
    try:
        dado = json.loads(pacote_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, f"não consegui olhar: {PACOTE_UI_REL.as_posix()} ausente ou ilegível em platafirma-ui"
    if not isinstance(dado, Mapping):
        return None, f"não consegui olhar: {PACOTE_UI_REL.as_posix()} fora do formato esperado"
    versao = dado.get("version")
    if not isinstance(versao, str) or not versao.strip():
        return None, f"não consegui olhar: {PACOTE_UI_REL.as_posix()} sem campo version"
    return versao.strip(), ""


def _ler_versao_txt_http(url: str, *, timeout: float = TIMEOUT_ORIGEM_S) -> str:
    opener = urllib.request.build_opener(_SemRedirect())
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "platafirma-front-check/1", "Accept": "text/plain"},
        method="GET",
    )
    with opener.open(req, timeout=timeout) as resp:
        status = getattr(resp, "status", None)
        if status is None:
            status = resp.getcode()
        if status != HTTP_OK:
            raise urllib.error.HTTPError(url, int(status or 0), f"HTTP {status}", resp.headers, None)
        return resp.read(MAX_BYTES_VERSAO_TXT).decode("utf-8", errors="replace")


def consultar_versao_origem(
    origem: str,
    *,
    leitor_origem: Callable[[str], str] | None = None,
    timeout: float = TIMEOUT_ORIGEM_S,
) -> tuple[str | None, str]:
    """Lê `<origem>/taipa/versao.txt` e valida o formato estrito `platafirma-ui <versao>`."""
    url = f"{origem.rstrip('/')}/taipa/versao.txt"
    try:
        corpo = (
            leitor_origem(url)
            if leitor_origem is not None
            else _ler_versao_txt_http(url, timeout=timeout)
        )
    except urllib.error.HTTPError as exc:
        return None, f"não consegui olhar: {url} devolveu HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return None, f"não consegui olhar: falha ao consultar {url}: {exc}"

    if not isinstance(corpo, str):
        return None, f"não consegui olhar: resposta ilegível de {url}"
    limpo = corpo.strip()
    m = _RE_VERSAO_TXT.fullmatch(limpo)
    if not m:
        previa = limpo[:MAX_PREVIA_CORPO].replace("\n", " ")
        return None, f"não consegui olhar: {url} devolveu conteúdo fora do formato esperado ({previa!r})"
    return m.group(1), ""


def _inspecionar_imagem_docker(referencia: str) -> tuple[str, tuple[str, ...]] | None:
    """Lê `Id` e `RepoDigests` da imagem local; None quando o docker não conhece a referência."""
    docker_bin = shutil.which("docker")
    if docker_bin is None:
        raise OSError("dependência ausente: docker")
    env = dict(os.environ)
    env.setdefault("DOCKER_HOST", f"unix:///run/user/{os.getuid()}/docker.sock")
    proc = subprocess.run(
        [docker_bin, "image", "inspect", "--format", _FORMATO_INSPECT, referencia],
        capture_output=True,
        text=True,
        check=False,
        timeout=TIMEOUT_DOCKER_S,
        env=env,
    )
    if proc.returncode != 0:
        if "no such image" in proc.stderr.lower():
            return None
        raise OSError(proc.stderr.strip() or f"docker image inspect saiu {proc.returncode}")
    partes = proc.stdout.split()
    if not partes:
        return None
    return partes[0], tuple(partes[1:])


def conferir_digest_taipa(
    taipa_versao: TaipaVersao,
    *,
    inspetor_imagem: Callable[[str], tuple[str, tuple[str, ...]] | None] | None = None,
) -> tuple[str, str]:
    """Confere se o digest do lugar único pertence à imagem local `<imagem>:<versao>` (Id ou RepoDigests)."""
    ref = f"{taipa_versao.imagem}:{taipa_versao.versao}"
    inspetor = inspetor_imagem if inspetor_imagem is not None else _inspecionar_imagem_docker
    try:
        lido = inspetor(ref)
    except (OSError, subprocess.SubprocessError) as exc:
        return ESTADO_NAO_CONSEGUI_OLHAR, f"não consegui olhar o digest de {ref}: {exc}"
    if lido is None:
        return ESTADO_NAO_CONSEGUI_OLHAR, f"não consegui olhar: imagem local {ref} ausente para conferir o digest"
    id_local, repo_digests = lido
    digest = taipa_versao.digest
    if digest == id_local or any(rd.endswith(f"@{digest}") for rd in repo_digests):
        return ESTADO_CONFORME, ""
    return ESTADO_DIVERGENTE, (
        f"digest em registro/taipa-versao.json ({digest}) não pertence à imagem local {ref} ({id_local})"
    )


def _ler_texto_dockerfile(
    consumidor: ConsumidorTaipa,
    raizes: Mapping[str, Path],
) -> tuple[str | None, ItemConsumidor | None]:
    raiz_repo = raizes.get(consumidor.repositorio)
    if raiz_repo is None or not raiz_repo.is_dir():
        return None, _item(
            consumidor,
            ESTADO_NAO_CONSEGUI_OLHAR,
            f"não consegui olhar: árvore de {consumidor.repositorio} ausente",
        )

    caminho_df = raiz_repo / consumidor.dockerfile
    if not caminho_df.is_file():
        return None, _item(
            consumidor,
            ESTADO_NAO_CONSEGUI_OLHAR,
            f"não consegui olhar: {consumidor.id} ausente",
        )

    try:
        texto = caminho_df.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return None, _item(
            consumidor,
            ESTADO_NAO_CONSEGUI_OLHAR,
            f"não consegui olhar: falha ao ler {consumidor.id}: {exc}",
        )
    return texto, None


def _avaliar_modo_servico(
    consumidor: ConsumidorTaipa,
    texto: str,
    versao_esperada: str,
    ctx: _ContextoConferencia,
) -> ItemConsumidor:
    refs_literais = extrair_refs_taipa(texto)
    if refs_literais:
        versoes_lidas = tuple(sorted({r.tag for r in refs_literais if r.tag}))
        return _item(
            consumidor,
            ESTADO_DIVERGENTE,
            "consumidor em modo serviço ainda copia platafirma/ui no Dockerfile",
            versoes=versoes_lidas,
            linha=refs_literais[0].linha,
        )

    analise_lu = analisar_dockerfile_lugar_unico(texto)
    if analise_lu.tem_copy_estagio:
        return _item(
            consumidor,
            ESTADO_DIVERGENTE,
            "consumidor em modo serviço ainda copia estágio TAIPA_IMAGEM no Dockerfile",
            linha=analise_lu.linha_estagio or analise_lu.linha_arg,
        )

    if not ctx.consultar_origem:
        return _item(
            consumidor,
            ESTADO_NAO_CONSEGUI_OLHAR,
            "não consegui olhar: consulta à origem desativada (modo offline)",
        )
    if not consumidor.origem:
        return _item(
            consumidor,
            ESTADO_NAO_CONSEGUI_OLHAR,
            "não consegui olhar: consumidor em modo serviço sem origem declarada",
        )

    versao_servida, erro_http = consultar_versao_origem(
        consumidor.origem,
        leitor_origem=ctx.leitor_origem,
    )
    if not versao_servida:
        return _item(consumidor, ESTADO_NAO_CONSEGUI_OLHAR, erro_http)
    if versao_servida != versao_esperada:
        return _item(
            consumidor,
            ESTADO_DIVERGENTE,
            f"origem {consumidor.origem} serve platafirma-ui {versao_servida}; esperado {versao_esperada}",
            versoes=(versao_servida,),
        )
    return _item(
        consumidor,
        ESTADO_CONFORME,
        f"origem {consumidor.origem} serve platafirma-ui {versao_servida}",
        versoes=(versao_servida,),
    )


def _avaliar_copia_lugar_unico(
    consumidor: ConsumidorTaipa,
    texto: str,
    versao_esperada: str,
    taipa_versao: TaipaVersao,
    conferencia_digest: tuple[str, str] | None = None,
) -> ItemConsumidor:
    refs_literais = extrair_refs_taipa(texto)
    if refs_literais:
        versoes_lidas = tuple(sorted({r.tag for r in refs_literais if r.tag}))
        return _item(
            consumidor,
            ESTADO_DIVERGENTE,
            f"cópia pelo lugar único ainda traz referência literal a platafirma/ui ({refs_literais[0].referencia})",
            versoes=versoes_lidas,
            linha=refs_literais[0].linha,
        )

    analise = analisar_dockerfile_lugar_unico(texto)
    erro_df: tuple[str, int | None] | None = None
    if analise.linha_arg is None:
        erro_df = ("cópia pelo lugar único sem declaração ARG TAIPA_IMAGEM", None)
    elif analise.arg_com_valor_padrao:
        erro_df = ("ARG TAIPA_IMAGEM não pode declarar valor padrão escrito à mão", analise.linha_arg)
    elif analise.linha_estagio is None or not analise.tem_copy_estagio:
        erro_df = (
            "cópia pelo lugar único sem estágio FROM ${TAIPA_IMAGEM} AS <alias> pareado com COPY --from=<alias>",
            analise.linha_estagio or analise.linha_arg,
        )
    if erro_df is not None:
        return _item(consumidor, ESTADO_DIVERGENTE, erro_df[0], linha=erro_df[1])

    if taipa_versao.versao != versao_esperada:
        return _item(
            consumidor,
            ESTADO_DIVERGENTE,
            f"lugar único (registro/taipa-versao.json) em {taipa_versao.versao}; esperado {versao_esperada}",
            versoes=(taipa_versao.versao,),
            linha=analise.linha_estagio,
        )
    if conferencia_digest is not None and conferencia_digest[0] != ESTADO_CONFORME:
        return _item(
            consumidor,
            conferencia_digest[0],
            conferencia_digest[1],
            versoes=(taipa_versao.versao,),
            linha=analise.linha_estagio,
        )
    return _item(
        consumidor,
        ESTADO_CONFORME,
        f"cópia pelo lugar único em platafirma/ui:{taipa_versao.versao}",
        versoes=(taipa_versao.versao,),
        linha=analise.linha_estagio,
    )


def _avaliar_copia_dockerfile(
    consumidor: ConsumidorTaipa,
    texto: str,
    versao_esperada: str,
) -> ItemConsumidor:
    versoes, sem_tag = analisar_dockerfile_taipa(texto)
    versoes_distintas = tuple(sorted({v for _, v in versoes}))
    linha_principal = versoes[0][0] if versoes else (sem_tag[0][0] if sem_tag else None)

    if versoes_distintas and versoes_distintas != (versao_esperada,):
        return _item(
            consumidor,
            ESTADO_DIVERGENTE,
            f"copia platafirma/ui em {', '.join(versoes_distintas)}; esperado {versao_esperada}",
            versoes=versoes_distintas,
            linha=linha_principal,
        )
    if sem_tag:
        return _item(
            consumidor,
            ESTADO_NAO_CONSEGUI_OLHAR,
            (
                "não consegui olhar: referência a platafirma/ui sem tag semântica de versão "
                f"({sem_tag[0][1]}); use platafirma/ui:<versao>@sha256:<digest>"
            ),
            versoes=versoes_distintas,
            linha=sem_tag[0][0],
        )
    if not versoes_distintas:
        return _item(
            consumidor,
            ESTADO_NAO_CONSEGUI_OLHAR,
            "não consegui olhar: o Dockerfile não copia platafirma/ui:<versao>",
        )
    return _item(
        consumidor,
        ESTADO_CONFORME,
        f"copia platafirma/ui:{versao_esperada}",
        versoes=versoes_distintas,
        linha=linha_principal,
    )


def _avaliar_consumidor(
    consumidor: ConsumidorTaipa,
    ctx: _ContextoConferencia,
) -> ItemConsumidor:
    if not ctx.versao_esperada:
        return _item(
            consumidor,
            ESTADO_NAO_CONSEGUI_OLHAR,
            ctx.erro_versao or f"não consegui olhar: {PACOTE_UI_REL.as_posix()} sem version",
        )

    texto, erro_item = _ler_texto_dockerfile(consumidor, ctx.raizes)
    if erro_item is not None or texto is None:
        return erro_item if erro_item is not None else _item(
            consumidor,
            ESTADO_NAO_CONSEGUI_OLHAR,
            f"não consegui olhar: {consumidor.id} ilegível",
        )

    if consumidor.modo == MODO_SERVICO:
        return _avaliar_modo_servico(consumidor, texto, ctx.versao_esperada, ctx)
    if consumidor.fonte_copia == FONTE_LUGAR_UNICO:
        if ctx.taipa_versao is None:
            return _item(
                consumidor,
                ESTADO_NAO_CONSEGUI_OLHAR,
                "não consegui olhar: registro/taipa-versao.json não carregado",
            )
        return _avaliar_copia_lugar_unico(
            consumidor, texto, ctx.versao_esperada, ctx.taipa_versao, ctx.conferencia_digest
        )
    return _avaliar_copia_dockerfile(consumidor, texto, ctx.versao_esperada)


def _inspecionar_dockerfile_nao_declarado(
    repo: str,
    rel: str,
    caminho_df: Path,
) -> ConsumidorNaoMedido | None:
    try:
        texto = caminho_df.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    versoes, sem_tag = analisar_dockerfile_taipa(texto)
    analise_lu = analisar_dockerfile_lugar_unico(texto)
    if not versoes and not sem_tag and not analise_lu.tem_copy_estagio:
        return None
    versoes_distintas = tuple(sorted({v for _, v in versoes}))
    linha = versoes[0][0] if versoes else (sem_tag[0][0] if sem_tag else analise_lu.linha_estagio)
    if versoes_distintas:
        detalhe = f"consumidor fora da lista declarada copia platafirma/ui em {', '.join(versoes_distintas)}"
    elif sem_tag:
        detalhe = "consumidor fora da lista declarada referencia platafirma/ui sem tag semântica de versão"
    else:
        detalhe = (
            "consumidor fora da lista declarada copia estágio TAIPA_IMAGEM "
            "sem constar em registro/consumidores-taipa.json"
        )
    return ConsumidorNaoMedido(
        id=f"{repo}/{rel}",
        repositorio=repo,
        dockerfile=rel,
        versoes_lidas=versoes_distintas,
        linha=linha,
        detalhe=detalhe,
    )


def _varrer_nao_declarados(
    declarados: set[tuple[str, str]],
    raizes: Mapping[str, Path],
) -> tuple[ConsumidorNaoMedido, ...]:
    encontrados: list[ConsumidorNaoMedido] = []
    for repo, raiz_repo in sorted(raizes.items()):
        if not raiz_repo.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(raiz_repo):
            rel_dir = Path(dirpath).relative_to(raiz_repo)
            dirnames[:] = sorted(
                d
                for d in dirnames
                if d not in DIRS_IGNORADOS
                and (rel_dir / d).parts not in SUBCAMINHOS_IGNORADOS
            )
            for fn in sorted(filenames):
                if fn != "Dockerfile" and not fn.startswith("Dockerfile."):
                    continue
                rel = (rel_dir / fn).as_posix()
                if (repo, rel) in declarados:
                    continue
                caminho_df = Path(dirpath) / fn
                achado = _inspecionar_dockerfile_nao_declarado(repo, rel, caminho_df)
                if achado is not None:
                    encontrados.append(achado)
    return tuple(encontrados)


def conferir_consumidores(  # noqa: PLR0913
    consumidores: Sequence[ConsumidorTaipa] | None = None,
    *,
    versao_esperada: str | None = None,
    raizes: Mapping[str, Path] | None = None,
    varrer_nao_declarados: bool = True,
    caminho_lista: Path | None = None,
    caminho_taipa_versao: Path | None = None,
    consultar_origem: bool = True,
    leitor_origem: Callable[[str], str] | None = None,
    inspetor_imagem: Callable[[str], tuple[str, tuple[str, ...]] | None] | None = None,
) -> ResultadoFront:
    """Confere todos os consumidores declarados da Taipa e detecta cópias fora da lista.

    O digest do lugar único se confere contra a imagem local `platafirma/ui:<versao>`
    (`inspetor_imagem`, por padrão `docker image inspect`).
    """
    raizes_efetivas: dict[str, Path] = (
        {k: Path(v) for k, v in raizes.items()} if raizes is not None else raizes_release_padrao()
    )
    lista = (
        tuple(consumidores)
        if consumidores is not None
        else carregar_consumidores(caminho_lista, raizes=raizes_efetivas)
    )

    precisa_lugar_unico = any(
        c.modo == MODO_COPIA and c.fonte_copia == FONTE_LUGAR_UNICO for c in lista
    )
    taipa_versao = (
        ler_taipa_versao(caminho_taipa_versao, raizes=raizes_efetivas)
        if precisa_lugar_unico
        else None
    )

    erro_versao = ""
    if versao_esperada is None:
        versao_efetiva, erro_versao = ler_versao_esperada(raizes_efetivas.get(REPOSITORIO_UI))
    else:
        versao_efetiva = versao_esperada.strip() or None
        if versao_efetiva is None:
            erro_versao = f"não consegui olhar: {PACOTE_UI_REL.as_posix()} sem campo version"

    conferencia_digest = (
        conferir_digest_taipa(taipa_versao, inspetor_imagem=inspetor_imagem)
        if taipa_versao is not None and taipa_versao.versao == versao_efetiva
        else None
    )
    ctx = _ContextoConferencia(
        versao_esperada=versao_efetiva,
        erro_versao=erro_versao,
        raizes=raizes_efetivas,
        taipa_versao=taipa_versao,
        consultar_origem=consultar_origem,
        leitor_origem=leitor_origem,
        conferencia_digest=conferencia_digest,
    )
    itens = tuple(_avaliar_consumidor(consumidor, ctx) for consumidor in lista)
    declarados = {(c.repositorio, c.dockerfile) for c in lista}
    nao_medidos = _varrer_nao_declarados(declarados, raizes_efetivas) if varrer_nao_declarados else ()
    return ResultadoFront(
        versao_esperada=versao_efetiva,
        itens=itens,
        nao_medidos=nao_medidos,
        erro_versao_esperada=erro_versao,
    )
