"""esteira_cadeia — predicados do gabarito da cadeia de fornecimento (CF1 a CF5, card #4415).

Implementa os cinco detectores mecânicos nomeados em `gabarito:cadeia-de-fornecimento`:
- CF1: AMBIENTE_SEM_TRAVA_COM_HASH
- CF2: DOCKERFILE_FORA_DA_TRAVA
- CF3: IMAGEM_EXTERNA_SEM_DIGEST
- CF4: PACOTE_EM_QUARENTENA
- CF5: VERSAO_FORA_DO_ALVO

Nenhum predicado abre rede nem lê o relógio do processo: o veredito depende só
da árvore julgada, das fichas de versão alvo do fichário e do dia injetado.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import tomllib
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from .esteira import (
    AchadoEsteira,
    ContextoGuarda,
    Indeterminado,
    PredicadoEsteira,
    RetornoPredicado,
)

_PASTAS_FORA = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "build",
        "dist",
    }
)
_DIAS_QUARENTENA = 7
_MOTIVO_QUARENTENA = "quarentena-depende-do-dia"
_CHAVE_CPYTHON = "dependencia-externa:host:cpython"
_CHAVE_UV = "dependencia-externa:host:uv"

_RE_COMPOSE = re.compile(r"^(?:docker-)?compose.*\.ya?ml$")
_RE_DIGEST_SHA256 = re.compile(r"@sha256:[0-9a-f]{64}\b")
_RE_HASH_PREFIXO = re.compile(r"^(?:sha256|sha384|sha512):[0-9a-f]{64,}$")
_RE_PEP503 = re.compile(r"[-_.]+")
_RE_SEGMENTO_SHELL = re.compile(r"\s*(?:&&|\|\||;|\n)\s*")
_RE_INSTALA_PIP = re.compile(
    r"(?:^|\s)(?:(?:python3?\s+-m\s+)?pip3?|uv\s+pip)\s+install\b"
)
_RE_UV_SYNC = re.compile(r"(?:^|\s)uv\s+sync\b")
_RE_UV_FORA_TRAVA = re.compile(r"(?:^|\s)uv\s+(?:tool\s+install|add)\b")
_RE_NPM_INSTALL = re.compile(r"(?:^|\s)npm\s+(?:install|i)\b")
_RE_YARN_PNPM_ADD = re.compile(r"(?:^|\s)(?:yarn|pnpm)\s+add\b")
_RE_YARN_PNPM_INSTALL = re.compile(r"(?:^|\s)(?:yarn|pnpm)\s+install\b")
_RE_PYTHON_IMG = re.compile(r"^(?:(?:docker\.io/)?(?:library/)?)?python(?::([^\s@]+))?$")
_RE_UV_IMG = re.compile(r"(?:^|/)astral-sh/uv(?::([^\s@]+))?(?:@sha256:[0-9a-f]{64})?$")
_RE_VERSAO_MAJ_MIN = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?(?:[-+]|$)")
_RE_SPEC_CLAUSULA = re.compile(r"^(===|==|!=|<=|>=|~=|==|<|>)\s*([0-9]+(?:\.[0-9]+)*(?:\.\*)?)$")
_RE_COPY_FROM = re.compile(r"--from=([^\s]+)")
_RE_CURL_UV = re.compile(r"https?://astral\.sh/uv/([^\s\"']+)")


def _norm_pkg(nome: str) -> str:
    return _RE_PEP503.sub("-", nome.strip()).lower()


def _eh_dockerfile(nome: str) -> bool:
    return nome == "Dockerfile" or nome.startswith("Dockerfile.") or nome.endswith(".Dockerfile")


def _eh_compose(nome: str) -> bool:
    return bool(_RE_COMPOSE.fullmatch(nome))


_SUBPASTAS_FIXTURE = frozenset({"testes/fixtures", "tests/fixtures"})


def _caminhos_arvore(raiz: Path) -> list[tuple[Path, str]]:
    saida: list[tuple[Path, str]] = []
    for dirpath, dirs, nomes in os.walk(raiz):
        pasta = Path(dirpath)
        rel_dir = pasta.relative_to(raiz).as_posix()
        filtrados: list[str] = []
        for d in sorted(dirs):
            if d in _PASTAS_FORA:
                continue
            rel_sub = d if rel_dir == "." else f"{rel_dir}/{d}"
            if rel_sub in _SUBPASTAS_FIXTURE:
                continue
            filtrados.append(d)
        dirs[:] = filtrados
        for nome in sorted(nomes):
            arq = pasta / nome
            if arq.is_symlink() and not arq.exists():
                continue
            rel = arq.relative_to(raiz).as_posix()
            saida.append((arq, rel))
    return saida


def _instrucoes_dockerfile(texto: str) -> list[tuple[int, str, str]]:
    """Devolve `(linha_inicio, diretiva_upper, argumentos)` com continuações `\\` unidas."""
    linhas = texto.splitlines()
    saida: list[tuple[int, str, str]] = []
    idx = 0
    total = len(linhas)
    while idx < total:
        bruta = linhas[idx]
        limpa = bruta.strip()
        if not limpa or limpa.startswith("#"):
            idx += 1
            continue
        inicio = idx + 1
        partes = [limpa[:-1].rstrip()] if limpa.endswith("\\") else [limpa]
        continua = limpa.endswith("\\")
        idx += 1
        while continua and idx < total:
            prox = linhas[idx].strip()
            idx += 1
            if not prox or prox.startswith("#"):
                continue
            if prox.endswith("\\"):
                partes.append(prox[:-1].rstrip())
            else:
                partes.append(prox)
                continua = False
        completa = " ".join(p for p in partes if p).strip()
        if not completa:
            continue
        tokens = completa.split(None, 1)
        diretiva = tokens[0].upper()
        resto = tokens[1].strip() if len(tokens) > 1 else ""
        saida.append((inicio, diretiva, resto))
    return saida


def _linhas_pacotes_uv_lock(texto: str) -> list[int]:
    """Retorna o número da linha de cada bloco `[[package]]` na ordem do arquivo."""
    return [
        lineno
        for lineno, ln in enumerate(texto.splitlines(), 1)
        if ln.strip() == "[[package]]"
    ]


def _linha_chave_json(texto: str, chave: str) -> int:
    alvo = json.dumps(chave)
    for lineno, ln in enumerate(texto.splitlines(), 1):
        if alvo in ln:
            return lineno
    return 1


def _linha_padrao(texto: str, padrao: str) -> int:
    for lineno, ln in enumerate(texto.splitlines(), 1):
        if padrao in ln:
            return lineno
    return 1


def _entradas_requirements(texto: str) -> list[tuple[int, str]]:
    """Agrupa continuações `\\` em requirements.txt preservando a linha inicial."""
    linhas = texto.splitlines()
    saida: list[tuple[int, str]] = []
    idx = 0
    total = len(linhas)
    while idx < total:
        limpa = linhas[idx].strip()
        if not limpa or limpa.startswith("#"):
            idx += 1
            continue
        inicio = idx + 1
        partes = [limpa[:-1].rstrip()] if limpa.endswith("\\") else [limpa]
        continua = limpa.endswith("\\")
        idx += 1
        while continua and idx < total:
            prox = linhas[idx].strip()
            idx += 1
            if not prox or prox.startswith("#"):
                continue
            if prox.endswith("\\"):
                partes.append(prox[:-1].rstrip())
            else:
                partes.append(prox)
                continua = False
        completa = " ".join(p for p in partes if p).strip()
        if completa:
            saida.append((inicio, completa))
    return saida


def _checar_requirements_arquivo(arq: Path, rel: str, origem: str) -> list[AchadoEsteira]:
    try:
        texto = arq.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [AchadoEsteira(rel, 1, f"lista de requisitos ilegível ({origem}): {exc}")]
    achados: list[AchadoEsteira] = []
    for lineno, entrada in _entradas_requirements(texto):
        if entrada.startswith(("-r", "--requirement", "-c", "--constraint", "--index-url", "--extra-index-url", "-f", "--find-links")):
            continue
        if "--hash=" not in entrada:
            achados.append(
                AchadoEsteira(
                    rel,
                    lineno,
                    f"requisito sem --hash em lista instalada por {origem} ({entrada})",
                )
            )
    return achados


def _checar_uv_lock_hashes(arq: Path, rel: str) -> list[AchadoEsteira]:
    try:
        texto = arq.read_text(encoding="utf-8", errors="replace")
        dados = tomllib.loads(texto)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return [AchadoEsteira(rel, 1, f"trava uv.lock ilegível: {exc}")]

    pacotes = dados.get("package")
    if not isinstance(pacotes, list):
        return []
    linhas_blocos = _linhas_pacotes_uv_lock(texto)
    achados: list[AchadoEsteira] = []
    for idx, pkg in enumerate(pacotes):
        if not isinstance(pkg, Mapping):
            continue
        source = pkg.get("source")
        if not (isinstance(source, Mapping) and "registry" in source):
            continue
        lineno = linhas_blocos[idx] if idx < len(linhas_blocos) else 1
        nome = str(pkg.get("name") or "?").strip()
        versao = str(pkg.get("version") or "?").strip()

        sdist = pkg.get("sdist")
        wheels = pkg.get("wheels")
        artefatos: list[Mapping[str, Any]] = []
        if isinstance(sdist, Mapping):
            artefatos.append(sdist)
        if isinstance(wheels, list):
            artefatos.extend(w for w in wheels if isinstance(w, Mapping))

        sem_hash = not artefatos or any(
            not _RE_HASH_PREFIXO.fullmatch(str(art.get("hash") or "").strip())
            for art in artefatos
        )
        if sem_hash:
            achados.append(
                AchadoEsteira(
                    rel,
                    lineno,
                    f"pacote de registro '{nome}' ({versao}) sem hash na trava uv.lock",
                )
            )
    return achados


def _checar_package_lock_hashes(arq: Path, rel: str) -> list[AchadoEsteira]:
    try:
        texto = arq.read_text(encoding="utf-8", errors="replace")
        dados = json.loads(texto)
    except (OSError, ValueError) as exc:
        return [AchadoEsteira(rel, 1, f"trava package-lock.json ilegível: {exc}")]

    pkgs = dados.get("packages") if isinstance(dados, Mapping) else None
    if not isinstance(pkgs, Mapping):
        return []
    achados: list[AchadoEsteira] = []
    for chave, meta in pkgs.items():
        if not chave or not isinstance(meta, Mapping):
            continue
        if meta.get("link") is True or meta.get("inBundle") is True:
            continue
        integrity = str(meta.get("integrity") or "").strip()
        if not integrity:
            lineno = _linha_chave_json(texto, str(chave))
            achados.append(
                AchadoEsteira(
                    rel,
                    lineno,
                    f"pacote '{chave}' sem campo integrity em package-lock.json",
                )
            )
    return achados


def _reqs_instalados_por_venvs(raiz: Path, familia: str) -> tuple[dict[str, str], list[AchadoEsteira]]:
    """Devolve `{rel_requirements: origem}` e achados de erro para `registro/venvs.json`."""
    arq = raiz / "registro" / "venvs.json"
    if not arq.is_file():
        return {}, []
    try:
        dados = json.loads(arq.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError) as exc:
        return {}, [AchadoEsteira("registro/venvs.json", 1, f"registro/venvs.json ilegível: {exc}")]
    if not isinstance(dados, Mapping):
        return {}, [AchadoEsteira("registro/venvs.json", 1, "registro/venvs.json fora de objeto JSON")]

    mapa: dict[str, str] = {}
    achados: list[AchadoEsteira] = []
    for nome_env, cfg in dados.items():
        if str(nome_env).startswith("_") or not isinstance(cfg, Mapping):
            continue
        fam_cfg = str(cfg.get("familia") or "").strip()
        if familia and fam_cfg and fam_cfg != familia:
            continue
        lock = str(cfg.get("lock") or "").strip()
        if not lock or lock.endswith(("uv.lock", "package-lock.json")):
            continue
        rel_lock = Path(lock).as_posix()
        caminho = raiz / rel_lock
        if caminho.is_file():
            mapa[rel_lock] = f"registro/venvs.json ({nome_env})"
        else:
            achados.append(
                AchadoEsteira(
                    "registro/venvs.json",
                    1,
                    f"ambiente '{nome_env}' aponta lista sem trava '{rel_lock}'",
                )
            )
    return mapa, achados


def _extrair_reqs_dockerfile(arq: Path, raiz: Path) -> list[str]:
    try:
        texto = arq.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    instrucoes = _instrucoes_dockerfile(texto)
    copiados: dict[str, Path] = {}
    for _, diretiva, resto in instrucoes:
        if diretiva != "COPY":
            continue
        try:
            toks = [t for t in shlex.split(resto) if not t.startswith("--")]
        except ValueError:
            toks = [t for t in resto.split() if not t.startswith("--")]
        if len(toks) >= 2:
            dest = toks[-1]
            for src in toks[:-1]:
                cand = (arq.parent / src).resolve()
                if cand.is_file():
                    nome_dest = Path(src).name if dest in (".", "./") or dest.endswith("/") else Path(dest).name
                    copiados[nome_dest] = cand

    encontrados: list[str] = []
    raiz_res = raiz.resolve()
    for _, diretiva, resto in instrucoes:
        if diretiva != "RUN":
            continue
        for seg in _RE_SEGMENTO_SHELL.split(resto):
            if not _RE_INSTALA_PIP.search(seg):
                continue
            try:
                toks = shlex.split(seg)
            except ValueError:
                toks = seg.split()
            for idx, tok in enumerate(toks):
                req_ref = ""
                if tok in ("-r", "--requirement") and idx + 1 < len(toks):
                    req_ref = toks[idx + 1]
                elif tok.startswith("--requirement="):
                    req_ref = tok.split("=", 1)[1]
                elif tok.startswith("-r") and len(tok) > 2:
                    req_ref = tok[2:]
                if not req_ref:
                    continue
                candidatos = [
                    (arq.parent / req_ref).resolve(),
                    (raiz / req_ref).resolve(),
                ]
                if Path(req_ref).name in copiados:
                    candidatos.insert(0, copiados[Path(req_ref).name])
                for cand in candidatos:
                    if cand.is_file() and cand.is_relative_to(raiz_res):
                        rel_cand = cand.relative_to(raiz_res).as_posix()
                        if rel_cand not in encontrados:
                            encontrados.append(rel_cand)
                        break
    return encontrados


# ------------------------------------------------------------------ CF1


def ambiente_sem_trava_com_hash(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """CF1: pacote de registro sem hash na trava ou ambiente instalado de lista sem trava."""
    if ctx.raiz is None or not ctx.raiz.is_dir():
        return Indeterminado("árvore indisponível")

    achados: list[AchadoEsteira] = []
    reqs_instalados, erros_venvs = _reqs_instalados_por_venvs(ctx.raiz, ctx.familia)
    achados.extend(erros_venvs)

    for arq, rel in _caminhos_arvore(ctx.raiz):
        nome = arq.name
        if nome == "uv.lock":
            achados.extend(_checar_uv_lock_hashes(arq, rel))
        elif nome == "package-lock.json":
            achados.extend(_checar_package_lock_hashes(arq, rel))
        elif _eh_dockerfile(nome):
            for rel_req in _extrair_reqs_dockerfile(arq, ctx.raiz):
                reqs_instalados.setdefault(rel_req, f"Dockerfile ({rel})")

    for rel_req, origem in sorted(reqs_instalados.items()):
        achados.extend(_checar_requirements_arquivo(ctx.raiz / rel_req, rel_req, origem))

    return achados


# ------------------------------------------------------------------ CF2


def _segmento_instala_fora_da_trava(seg: str) -> str | None:
    if _RE_INSTALA_PIP.search(seg):
        if "--require-hashes" not in seg:
            return f"pip install sem --require-hashes ({seg.strip()})"
        return None
    if _RE_UV_SYNC.search(seg):
        if "--frozen" not in seg and "--locked" not in seg:
            return f"uv sync sem --frozen/--locked ({seg.strip()})"
        return None
    if _RE_UV_FORA_TRAVA.search(seg):
        return f"instalação uv fora da trava ({seg.strip()})"
    if _RE_NPM_INSTALL.search(seg):
        return f"npm install fora de trava limpa; use npm ci ({seg.strip()})"
    if _RE_YARN_PNPM_ADD.search(seg):
        return f"instalação de pacote fora da trava ({seg.strip()})"
    if _RE_YARN_PNPM_INSTALL.search(seg) and "--frozen-lockfile" not in seg:
        return f"instalação sem --frozen-lockfile ({seg.strip()})"
    return None


def dockerfile_fora_da_trava(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """CF2: instrução RUN de Dockerfile que instala pacote sem partir de trava com hash."""
    if ctx.raiz is None or not ctx.raiz.is_dir():
        return Indeterminado("árvore indisponível")

    achados: list[AchadoEsteira] = []
    for arq, rel in _caminhos_arvore(ctx.raiz):
        if not _eh_dockerfile(arq.name):
            continue
        try:
            texto = arq.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            achados.append(AchadoEsteira(rel, 1, f"Dockerfile ilegível: {exc}"))
            continue
        for lineno, diretiva, resto in _instrucoes_dockerfile(texto):
            if diretiva != "RUN":
                continue
            for seg in _RE_SEGMENTO_SHELL.split(resto):
                motivo = _segmento_instala_fora_da_trava(seg)
                if motivo:
                    achados.append(AchadoEsteira(rel, lineno, motivo))
    return achados


# ------------------------------------------------------------------ CF3


def _linhas_imagens_compose(texto: str) -> dict[str, int]:
    """Mapa `nome_servico -> linha de image:` via AST do PyYAML."""
    mapa: dict[str, int] = {}
    try:
        raiz_no = yaml.compose(texto)
    except yaml.YAMLError:
        return mapa
    if not isinstance(raiz_no, yaml.MappingNode):
        return mapa
    for k_no, v_no in raiz_no.value:
        if getattr(k_no, "value", None) != "services" or not isinstance(v_no, yaml.MappingNode):
            continue
        for svc_k, svc_v in v_no.value:
            if not isinstance(svc_v, yaml.MappingNode):
                continue
            svc_nome = str(getattr(svc_k, "value", ""))
            for prop_k, prop_v in svc_v.value:
                if getattr(prop_k, "value", None) == "image":
                    mapa[svc_nome] = prop_v.start_mark.line + 1
                    break
    return mapa


def _checar_compose_digest(arq: Path, rel: str) -> list[AchadoEsteira]:
    try:
        texto = arq.read_text(encoding="utf-8", errors="replace")
        dados = yaml.safe_load(texto)
    except (OSError, yaml.YAMLError) as exc:
        return [AchadoEsteira(rel, 1, f"compose ilegível: {exc}")]

    if not isinstance(dados, Mapping):
        return []
    services = dados.get("services")
    if not isinstance(services, Mapping):
        return []

    linhas_img = _linhas_imagens_compose(texto)
    achados: list[AchadoEsteira] = []
    for svc_nome, svc_cfg in services.items():
        if not isinstance(svc_cfg, Mapping):
            continue
        if svc_cfg.get("build"):
            continue
        imagem = svc_cfg.get("image")
        if not isinstance(imagem, str) or not imagem.strip():
            continue
        img_limpa = imagem.strip()
        if not _RE_DIGEST_SHA256.search(img_limpa):
            lineno = linhas_img.get(str(svc_nome), _linha_padrao(texto, img_limpa))
            achados.append(
                AchadoEsteira(
                    rel,
                    lineno,
                    f"imagem de fora sem digest @sha256: ({img_limpa})",
                )
            )
    return achados


def _parse_from(resto: str) -> tuple[str, str | None]:
    """Devolve `(imagem_base, nome_estagio_ou_none)` de uma instrução `FROM`."""
    toks = resto.split()
    pos: list[str] = [t for t in toks if not t.startswith("--")]
    if not pos:
        return "", None
    base = pos[0].strip("\"'")
    estagio: str | None = None
    if len(pos) >= 3 and pos[1].upper() == "AS":
        estagio = pos[2].strip("\"'").lower()
    return base, estagio


def _checar_dockerfile_digest(arq: Path, rel: str) -> list[AchadoEsteira]:
    try:
        texto = arq.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [AchadoEsteira(rel, 1, f"Dockerfile ilegível: {exc}")]

    estagios: set[str] = set()
    achados: list[AchadoEsteira] = []
    for lineno, diretiva, resto in _instrucoes_dockerfile(texto):
        if diretiva != "FROM":
            continue
        base, estagio = _parse_from(resto)
        if base:
            base_low = base.lower()
            if base_low != "scratch" and base_low not in estagios and not _RE_DIGEST_SHA256.search(base):
                achados.append(
                    AchadoEsteira(
                        rel,
                        lineno,
                        f"base de Dockerfile sem digest @sha256: ({base})",
                    )
                )
        if estagio:
            estagios.add(estagio)
    return achados


def imagem_externa_sem_digest(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """CF3: imagem de fora da casa em compose ou Dockerfile sem digest @sha256."""
    if ctx.raiz is None or not ctx.raiz.is_dir():
        return Indeterminado("árvore indisponível")

    achados: list[AchadoEsteira] = []
    for arq, rel in _caminhos_arvore(ctx.raiz):
        nome = arq.name
        if _eh_compose(nome):
            achados.extend(_checar_compose_digest(arq, rel))
        elif _eh_dockerfile(nome):
            achados.extend(_checar_dockerfile_digest(arq, rel))
    return achados


# ------------------------------------------------------------------ CF4


def _parse_data_iso(valor: Any) -> date | None:
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    if not isinstance(valor, str):
        return None
    limpo = valor.strip()
    if not limpo:
        return None
    try:
        if len(limpo) == 10 and limpo[4] == "-" and limpo[7] == "-":
            return date.fromisoformat(limpo)
        return datetime.fromisoformat(limpo.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _ler_excecoes_quarentena(pasta: Path) -> dict[str, date]:
    arq = pasta / "pyproject.toml"
    if not arq.is_file():
        return {}
    try:
        dados = tomllib.loads(arq.read_text(encoding="utf-8", errors="replace"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    tool = dados.get("tool") if isinstance(dados.get("tool"), Mapping) else {}
    uv_cfg = tool.get("uv") if isinstance(tool.get("uv"), Mapping) else {}
    mapa_raw = uv_cfg.get("exclude-newer-package")
    if not isinstance(mapa_raw, Mapping):
        return {}
    excecoes: dict[str, date] = {}
    for pkg, val in mapa_raw.items():
        if isinstance(val, bool):
            continue
        dt = _parse_data_iso(val)
        if dt is not None:
            excecoes[_norm_pkg(str(pkg))] = dt
    return excecoes


def _datas_publicacao_pacote(pkg: Mapping[str, Any]) -> tuple[list[date], bool]:
    """Devolve `(datas_encontradas, tem_artefatos)` dos artefatos de registro de `pkg`."""
    artefatos: list[Mapping[str, Any]] = []
    sdist = pkg.get("sdist")
    if isinstance(sdist, Mapping):
        artefatos.append(sdist)
    wheels = pkg.get("wheels")
    if isinstance(wheels, list):
        artefatos.extend(w for w in wheels if isinstance(w, Mapping))
    datas: list[date] = []
    for art in artefatos:
        dt = _parse_data_iso(art.get("upload-time"))
        if dt is not None:
            datas.append(dt)
    return datas, bool(artefatos)


def _checar_uv_lock_quarentena(arq: Path, rel: str, hoje: date) -> list[AchadoEsteira | Indeterminado]:
    try:
        texto = arq.read_text(encoding="utf-8", errors="replace")
        dados = tomllib.loads(texto)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return [AchadoEsteira(rel, 1, f"trava uv.lock ilegível: {exc}")]

    pacotes = dados.get("package")
    if not isinstance(pacotes, list):
        return []
    linhas_blocos = _linhas_pacotes_uv_lock(texto)
    excecoes = _ler_excecoes_quarentena(arq.parent)
    saida: list[AchadoEsteira | Indeterminado] = []

    for idx, pkg in enumerate(pacotes):
        if not isinstance(pkg, Mapping):
            continue
        source = pkg.get("source")
        if not (isinstance(source, Mapping) and "registry" in source):
            continue
        lineno = linhas_blocos[idx] if idx < len(linhas_blocos) else 1
        nome = str(pkg.get("name") or "?").strip()
        versao = str(pkg.get("version") or "?").strip()
        datas, tem_artefatos = _datas_publicacao_pacote(pkg)
        if tem_artefatos and not datas:
            saida.append(Indeterminado(f"trava {rel} sem data de publicação para '{nome}' ({versao})"))
            continue
        if not datas:
            continue

        pub = max(datas)
        sai_em = pub + timedelta(days=_DIAS_QUARENTENA)
        if hoje >= sai_em:
            continue

        excecao_ate = excecoes.get(_norm_pkg(nome))
        if excecao_ate is not None and hoje <= excecao_ate:
            saida.append(
                AchadoEsteira(
                    rel,
                    lineno,
                    (
                        f"pacote '{nome}' ({versao}) publicado em {pub.isoformat()} "
                        f"em quarentena até {sai_em.isoformat()}, coberto por exceção vigente até {excecao_ate.isoformat()}"
                    ),
                    severidade="aviso",
                )
            )
            continue

        sufixo = f" (exceção vencida em {excecao_ate.isoformat()})" if excecao_ate is not None else ""
        saida.append(
            AchadoEsteira(
                rel,
                lineno,
                (
                    f"pacote '{nome}' ({versao}) publicado em {pub.isoformat()} "
                    f"sai da quarentena em {sai_em.isoformat()}{sufixo}"
                ),
                reutilizavel=False,
                motivo_sem_reuso=_MOTIVO_QUARENTENA,
            )
        )
    return saida


def pacote_em_quarentena(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """CF4: pacote de trava uv publicado há menos de sete dias sem exceção vigente."""
    if ctx.raiz is None or not ctx.raiz.is_dir():
        return Indeterminado("árvore indisponível")

    saida: list[AchadoEsteira | Indeterminado] = []
    for arq, rel in _caminhos_arvore(ctx.raiz):
        if arq.name == "uv.lock":
            saida.extend(_checar_uv_lock_quarentena(arq, rel, ctx.hoje))
    return saida


# ------------------------------------------------------------------ CF5


def _primeiro_campo(ficha: Mapping[str, Any], campo: str) -> str:
    dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else {}
    bruto = dados.get(campo) if campo in dados else ficha.get(campo)
    if isinstance(bruto, str):
        return bruto.strip()
    if isinstance(bruto, Sequence) and bruto:
        return str(bruto[0]).strip()
    return ""


def _parse_tupla_versao(texto: str) -> tuple[int, ...] | None:
    limpo = texto.strip().split("+", 1)[0]
    partes = limpo.split(".")
    if not partes or not all(p.isdigit() for p in partes):
        return None
    return tuple(int(p) for p in partes)


def _pad_versao(v: tuple[int, ...], tamanho: int = 3) -> tuple[int, ...]:
    if len(v) >= tamanho:
        return v[:tamanho]
    return v + (0,) * (tamanho - len(v))


def _cumpre_clausula_pep440(versao: tuple[int, ...], op: str, alvo_txt: str) -> bool:
    if alvo_txt.endswith(".*"):
        prefixo = _parse_tupla_versao(alvo_txt[:-2])
        if prefixo is None:
            return True
        casa = versao[: len(prefixo)] == prefixo
        return casa if op in ("==", "===") else (not casa if op == "!=" else True)

    alvo = _parse_tupla_versao(alvo_txt)
    if alvo is None:
        return True
    v_pad = _pad_versao(versao)
    a_pad = _pad_versao(alvo)
    if op == ">=":
        return v_pad >= a_pad
    if op == "<=":
        return v_pad <= a_pad
    if op == ">":
        return v_pad > a_pad
    if op == "<":
        return v_pad < a_pad
    if op in ("==", "==="):
        return v_pad == a_pad
    if op == "!=":
        return v_pad != a_pad
    if op == "~=":
        if len(alvo) < 2:
            return v_pad >= a_pad
        teto = alvo[:-1]
        teto_inc = (*teto[:-1], teto[-1] + 1)
        return v_pad >= a_pad and v_pad < _pad_versao(teto_inc)
    return True


def _especificador_aceita(spec: str, candidatos: Sequence[tuple[int, ...]]) -> bool:
    clausulas: list[tuple[str, str]] = []
    for bruta in spec.split(","):
        limpa = bruta.strip()
        if not limpa:
            continue
        m = _RE_SPEC_CLAUSULA.fullmatch(limpa)
        if not m:
            continue
        clausulas.append((m.group(1), m.group(2)))
    if not clausulas:
        return True
    return any(all(_cumpre_clausula_pep440(cand, op, val) for op, val in clausulas) for cand in candidatos)


def _checar_dockerfile_versoes(
    arq: Path,
    rel: str,
    alvo_py_str: str,
    alvo_py_mm: tuple[int, int],
    alvo_uv: str,
) -> list[AchadoEsteira]:
    try:
        texto = arq.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [AchadoEsteira(rel, 1, f"Dockerfile ilegível: {exc}")]

    achados: list[AchadoEsteira] = []
    for lineno, diretiva, resto in _instrucoes_dockerfile(texto):
        if diretiva == "FROM":
            base, _ = _parse_from(resto)
            sem_digest = base.split("@", 1)[0]
            m_py = _RE_PYTHON_IMG.fullmatch(sem_digest)
            if m_py:
                tag = m_py.group(1) or ""
                m_ver = _RE_VERSAO_MAJ_MIN.match(tag)
                if not m_ver or (int(m_ver.group(1)), int(m_ver.group(2))) != alvo_py_mm:
                    achados.append(
                        AchadoEsteira(
                            rel,
                            lineno,
                            f"base Python '{base}' fora da versão alvo {alvo_py_str}",
                        )
                    )
            m_uv = _RE_UV_IMG.search(base)
            if m_uv:
                tag_uv = m_uv.group(1) or ""
                if tag_uv != alvo_uv and not tag_uv.startswith(f"{alvo_uv}-"):
                    achados.append(
                        AchadoEsteira(
                            rel,
                            lineno,
                            f"imagem uv '{base}' fora da versão alvo {alvo_uv}",
                        )
                    )
        elif diretiva == "COPY":
            for m_cf in _RE_COPY_FROM.finditer(resto):
                origem = m_cf.group(1).strip("\"'")
                m_uv = _RE_UV_IMG.search(origem)
                if m_uv:
                    tag_uv = m_uv.group(1) or ""
                    if tag_uv != alvo_uv and not tag_uv.startswith(f"{alvo_uv}-"):
                        achados.append(
                            AchadoEsteira(
                                rel,
                                lineno,
                                f"imagem uv '{origem}' fora da versão alvo {alvo_uv}",
                            )
                        )
        elif diretiva == "RUN":
            achados.extend(_checar_run_uv_versao(rel, lineno, resto, alvo_uv))
    return achados


def _checar_run_uv_versao(rel: str, lineno: int, resto: str, alvo_uv: str) -> list[AchadoEsteira]:
    achados: list[AchadoEsteira] = []
    for seg in _RE_SEGMENTO_SHELL.split(resto):
        m_curl = _RE_CURL_UV.search(seg)
        if m_curl and not m_curl.group(1).startswith(f"{alvo_uv}/"):
            achados.append(
                AchadoEsteira(
                    rel,
                    lineno,
                    f"instalação de uv por URL '{m_curl.group(0)}' fora da versão alvo {alvo_uv}",
                )
            )
        if not _RE_INSTALA_PIP.search(seg):
            continue
        try:
            toks = shlex.split(seg)
        except ValueError:
            toks = seg.split()
        apos_install = False
        pular_proximo = False
        for tok in toks:
            if not apos_install:
                if tok == "install":
                    apos_install = True
                continue
            if pular_proximo:
                pular_proximo = False
                continue
            if tok in ("-r", "--requirement", "-c", "--constraint", "-i", "--index-url", "--extra-index-url", "-f", "--find-links", "-t", "--target"):
                pular_proximo = True
                continue
            if tok.startswith("-"):
                continue
            m_pkg = re.fullmatch(r"uv(?:([=<>!~]+)(.+))?", tok.strip("\"'"), re.IGNORECASE)
            if not m_pkg:
                continue
            op = m_pkg.group(1) or ""
            ver = (m_pkg.group(2) or "").strip()
            if op not in ("==", "===") or ver != alvo_uv:
                achados.append(
                    AchadoEsteira(
                        rel,
                        lineno,
                        f"instalação de uv '{tok}' fora da versão alvo {alvo_uv}",
                    )
                )
    return achados


def _checar_pyproject_versoes(
    arq: Path,
    rel: str,
    alvo_py_str: str,
    candidatos_py: Sequence[tuple[int, ...]],
    alvo_uv_str: str,
    alvo_uv_tupla: tuple[int, ...] | None,
) -> list[AchadoEsteira]:
    try:
        texto = arq.read_text(encoding="utf-8", errors="replace")
        dados = tomllib.loads(texto)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return [AchadoEsteira(rel, 1, f"manifesto pyproject.toml ilegível: {exc}")]

    achados: list[AchadoEsteira] = []
    proj = dados.get("project") if isinstance(dados.get("project"), Mapping) else {}
    req_py = proj.get("requires-python")
    if isinstance(req_py, str) and req_py.strip():
        if not _especificador_aceita(req_py, candidatos_py):
            lineno = _linha_padrao(texto, "requires-python")
            achados.append(
                AchadoEsteira(
                    rel,
                    lineno,
                    f"requires-python '{req_py.strip()}' exclui a versão alvo {alvo_py_str}",
                )
            )

    tool = dados.get("tool") if isinstance(dados.get("tool"), Mapping) else {}
    uv_cfg = tool.get("uv") if isinstance(tool.get("uv"), Mapping) else {}
    req_uv = uv_cfg.get("required-version")
    if isinstance(req_uv, str) and req_uv.strip() and alvo_uv_tupla is not None:
        if not _especificador_aceita(req_uv, [alvo_uv_tupla]):
            lineno = _linha_padrao(texto, "required-version")
            achados.append(
                AchadoEsteira(
                    rel,
                    lineno,
                    f"tool.uv.required-version '{req_uv.strip()}' exclui a versão alvo {alvo_uv_str}",
                )
            )
    return achados


def versao_fora_do_alvo(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """CF5: Python ou uv em Dockerfile ou manifesto fora da versão alvo das fichas."""
    if ctx.raiz is None or not ctx.raiz.is_dir():
        return Indeterminado("árvore indisponível")
    if ctx.fichario is None:
        return Indeterminado("fichário indisponível para consultar versão alvo de Python e uv")

    ficha_py = ctx.fichario.ficha(_CHAVE_CPYTHON)
    ficha_uv = ctx.fichario.ficha(_CHAVE_UV)
    if not isinstance(ficha_py, Mapping) or not isinstance(ficha_uv, Mapping):
        return Indeterminado("fichas de versão alvo (cpython/uv) indisponíveis no fichário")

    alvo_py_str = _primeiro_campo(ficha_py, "versao-alvo")
    alvo_uv_str = _primeiro_campo(ficha_uv, "versao-alvo")
    py_tupla = _parse_tupla_versao(alvo_py_str)
    if py_tupla is None or len(py_tupla) < 2 or not alvo_uv_str:
        return Indeterminado("versão alvo inválida ou ausente nas fichas de cpython/uv")

    alvo_py_mm = (py_tupla[0], py_tupla[1])
    pino_py = _parse_tupla_versao(_primeiro_campo(ficha_py, "pino"))
    candidatos_py: list[tuple[int, ...]] = (
        [pino_py] if pino_py and pino_py[:2] == alvo_py_mm else [(alvo_py_mm[0], alvo_py_mm[1], 0), (alvo_py_mm[0], alvo_py_mm[1], 99)]
    )
    alvo_uv_tupla = _parse_tupla_versao(alvo_uv_str)

    achados: list[AchadoEsteira] = []
    for arq, rel in _caminhos_arvore(ctx.raiz):
        nome = arq.name
        if _eh_dockerfile(nome):
            achados.extend(_checar_dockerfile_versoes(arq, rel, alvo_py_str, alvo_py_mm, alvo_uv_str))
        elif nome == "pyproject.toml":
            achados.extend(
                _checar_pyproject_versoes(arq, rel, alvo_py_str, candidatos_py, alvo_uv_str, alvo_uv_tupla)
            )
    return achados


def _desligado(_ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    return []


PREDICADOS_CADEIA: dict[str, PredicadoEsteira] = {
    "AMBIENTE_SEM_TRAVA_COM_HASH": _desligado,
    "DOCKERFILE_FORA_DA_TRAVA": _desligado,
    "IMAGEM_EXTERNA_SEM_DIGEST": _desligado,
    "PACOTE_EM_QUARENTENA": _desligado,
    "VERSAO_FORA_DO_ALVO": _desligado,
}
