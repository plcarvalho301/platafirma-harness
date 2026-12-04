"""front — camada de serviço única da lista declarada de consumidores da Taipa.

Carrega `registro/consumidores-taipa.json`, extrai versões da imagem `platafirma/ui`
em Dockerfiles (`COPY --from=platafirma/ui:<versao>[@sha256:<digest>]` e estágio
`FROM platafirma/ui:<versao>[@sha256:<digest>] AS <alias>` pareado com
`COPY --from=<alias>`), mede todos os consumidores declarados contra a versão
publicada em `platafirma-ui/src/base/package.json` e aponta Dockerfiles fora da
lista que copiam a Taipa.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

ESQUEMA_CONSUMIDORES = "consumidores-taipa/1"
REPOSITORIO_UI = "platafirma-ui"
IMAGEM_TAIPA = "platafirma/ui"
PACOTE_UI_REL = Path("src/base/package.json")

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


class ErroListaConsumidores(ValueError):
    """Lista declarada de consumidores da Taipa ausente, ilegível ou fora do esquema."""


@dataclass(frozen=True, slots=True)
class ConsumidorTaipa:
    """Entrada declarada em `registro/consumidores-taipa.json`."""

    id: str
    repositorio: str
    dockerfile: str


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


def caminho_lista_padrao() -> Path:
    """Localiza `registro/consumidores-taipa.json` a partir de `PF_HARNESS_DIR` ou do módulo."""
    env_dir = os.environ.get("PF_HARNESS_DIR", "").strip()
    base = Path(env_dir) if env_dir else Path(__file__).resolve().parents[2]
    return base / "registro" / "consumidores-taipa.json"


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


def _validar_entrada_consumidor(
    entrada: Any,
    indice: int,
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

    par = (repo, dockerfile)
    if par in vistos_pares:
        raise ErroListaConsumidores(f"consumidor duplicado em (repositorio, dockerfile): {repo}/{dockerfile}")
    if cid in vistos_ids:
        raise ErroListaConsumidores(f"consumidor com id duplicado: {cid!r}")
    vistos_pares.add(par)
    vistos_ids.add(cid)
    return ConsumidorTaipa(id=cid, repositorio=repo, dockerfile=dockerfile)


def carregar_consumidores(caminho: Path | None = None) -> tuple[ConsumidorTaipa, ...]:
    """Lê e valida a lista declarada de consumidores da Taipa."""
    alvo = caminho if caminho is not None else caminho_lista_padrao()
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
    if dado.get("esquema") != ESQUEMA_CONSUMIDORES:
        raise ErroListaConsumidores(
            f"esquema inválido em {alvo}: esperado {ESQUEMA_CONSUMIDORES!r}, obtido {dado.get('esquema')!r}"
        )

    itens_raw = dado.get("consumidores")
    if not isinstance(itens_raw, list) or not itens_raw:
        raise ErroListaConsumidores(f"campo 'consumidores' em {alvo} deve ser lista não vazia")

    vistos_pares: set[tuple[str, str]] = set()
    vistos_ids: set[str] = set()
    return tuple(
        _validar_entrada_consumidor(entrada, idx, vistos_pares, vistos_ids)
        for idx, entrada in enumerate(itens_raw)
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


def extrair_refs_taipa(texto: str) -> list[RefTaipa]:
    """Extrai referências estruturadas `RefTaipa` de `COPY --from` e `FROM ... AS`.

    Parser único consumido pelo lint de front, limpeza de imagens e preparo de build.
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
            par_est = _parsear_ref_taipa(imagem_from)
            if par_est is not None:
                refs.append(
                    RefTaipa(linha=linha_from, tag=par_est[0], digest=par_est[1], referencia=imagem_from.strip())
                )

    return refs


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


def _avaliar_consumidor(
    consumidor: ConsumidorTaipa,
    versao_esperada: str | None,
    erro_versao: str,
    raizes: Mapping[str, Path],
) -> ItemConsumidor:
    if not versao_esperada:
        return ItemConsumidor(
            id=consumidor.id,
            repositorio=consumidor.repositorio,
            dockerfile=consumidor.dockerfile,
            estado=ESTADO_NAO_CONSEGUI_OLHAR,
            versoes_lidas=(),
            linha=None,
            detalhe=erro_versao or f"não consegui olhar: {PACOTE_UI_REL.as_posix()} sem version",
        )

    raiz_repo = raizes.get(consumidor.repositorio)
    if raiz_repo is None or not raiz_repo.is_dir():
        return ItemConsumidor(
            id=consumidor.id,
            repositorio=consumidor.repositorio,
            dockerfile=consumidor.dockerfile,
            estado=ESTADO_NAO_CONSEGUI_OLHAR,
            versoes_lidas=(),
            linha=None,
            detalhe=f"não consegui olhar: árvore de {consumidor.repositorio} ausente",
        )

    caminho_df = raiz_repo / consumidor.dockerfile
    if not caminho_df.is_file():
        return ItemConsumidor(
            id=consumidor.id,
            repositorio=consumidor.repositorio,
            dockerfile=consumidor.dockerfile,
            estado=ESTADO_NAO_CONSEGUI_OLHAR,
            versoes_lidas=(),
            linha=None,
            detalhe=f"não consegui olhar: {consumidor.id} ausente",
        )

    try:
        texto = caminho_df.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return ItemConsumidor(
            id=consumidor.id,
            repositorio=consumidor.repositorio,
            dockerfile=consumidor.dockerfile,
            estado=ESTADO_NAO_CONSEGUI_OLHAR,
            versoes_lidas=(),
            linha=None,
            detalhe=f"não consegui olhar: falha ao ler {consumidor.id}: {exc}",
        )

    versoes, sem_tag = analisar_dockerfile_taipa(texto)
    versoes_distintas = tuple(sorted({v for _, v in versoes}))
    linha_principal = versoes[0][0] if versoes else (sem_tag[0][0] if sem_tag else None)

    if versoes_distintas and versoes_distintas != (versao_esperada,):
        return ItemConsumidor(
            id=consumidor.id,
            repositorio=consumidor.repositorio,
            dockerfile=consumidor.dockerfile,
            estado=ESTADO_DIVERGENTE,
            versoes_lidas=versoes_distintas,
            linha=linha_principal,
            detalhe=f"copia platafirma/ui em {', '.join(versoes_distintas)}; esperado {versao_esperada}",
        )

    if sem_tag:
        return ItemConsumidor(
            id=consumidor.id,
            repositorio=consumidor.repositorio,
            dockerfile=consumidor.dockerfile,
            estado=ESTADO_NAO_CONSEGUI_OLHAR,
            versoes_lidas=versoes_distintas,
            linha=sem_tag[0][0],
            detalhe=(
                "não consegui olhar: referência a platafirma/ui sem tag semântica de versão "
                f"({sem_tag[0][1]}); use platafirma/ui:<versao>@sha256:<digest>"
            ),
        )

    if not versoes_distintas:
        return ItemConsumidor(
            id=consumidor.id,
            repositorio=consumidor.repositorio,
            dockerfile=consumidor.dockerfile,
            estado=ESTADO_NAO_CONSEGUI_OLHAR,
            versoes_lidas=(),
            linha=None,
            detalhe="não consegui olhar: o Dockerfile não copia platafirma/ui:<versao>",
        )

    return ItemConsumidor(
        id=consumidor.id,
        repositorio=consumidor.repositorio,
        dockerfile=consumidor.dockerfile,
        estado=ESTADO_CONFORME,
        versoes_lidas=versoes_distintas,
        linha=linha_principal,
        detalhe=f"copia platafirma/ui:{versao_esperada}",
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
                try:
                    texto = caminho_df.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                versoes, sem_tag = analisar_dockerfile_taipa(texto)
                if not versoes and not sem_tag:
                    continue
                versoes_distintas = tuple(sorted({v for _, v in versoes}))
                linha = versoes[0][0] if versoes else sem_tag[0][0]
                if versoes_distintas:
                    detalhe = (
                        f"consumidor fora da lista declarada copia platafirma/ui em "
                        f"{', '.join(versoes_distintas)}"
                    )
                else:
                    detalhe = (
                        "consumidor fora da lista declarada referencia platafirma/ui "
                        "sem tag semântica de versão"
                    )
                encontrados.append(
                    ConsumidorNaoMedido(
                        id=f"{repo}/{rel}",
                        repositorio=repo,
                        dockerfile=rel,
                        versoes_lidas=versoes_distintas,
                        linha=linha,
                        detalhe=detalhe,
                    )
                )
    return tuple(encontrados)


def conferir_consumidores(
    consumidores: Sequence[ConsumidorTaipa] | None = None,
    *,
    versao_esperada: str | None = None,
    raizes: Mapping[str, Path] | None = None,
    varrer_nao_declarados: bool = True,
    caminho_lista: Path | None = None,
) -> ResultadoFront:
    """Confere todos os consumidores declarados da Taipa e detecta cópias fora da lista."""
    lista = tuple(consumidores) if consumidores is not None else carregar_consumidores(caminho_lista)
    raizes_efetivas: dict[str, Path] = (
        {k: Path(v) for k, v in raizes.items()} if raizes is not None else raizes_release_padrao()
    )

    erro_versao = ""
    if versao_esperada is None:
        versao_efetiva, erro_versao = ler_versao_esperada(raizes_efetivas.get(REPOSITORIO_UI))
    else:
        versao_efetiva = versao_esperada.strip() or None
        if versao_efetiva is None:
            erro_versao = f"não consegui olhar: {PACOTE_UI_REL.as_posix()} sem campo version"

    itens = tuple(
        _avaliar_consumidor(consumidor, versao_efetiva, erro_versao, raizes_efetivas)
        for consumidor in lista
    )
    declarados = {(c.repositorio, c.dockerfile) for c in lista}
    nao_medidos = _varrer_nao_declarados(declarados, raizes_efetivas) if varrer_nao_declarados else ()
    return ResultadoFront(
        versao_esperada=versao_efetiva,
        itens=itens,
        nao_medidos=nao_medidos,
        erro_versao_esperada=erro_versao,
    )
