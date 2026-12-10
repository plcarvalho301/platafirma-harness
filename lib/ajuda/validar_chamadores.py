"""Validação estática dos chamadores internos de `ajuda.servir` contra `registro/verbos/*.yaml` (dt-2017)."""
from __future__ import annotations

import ast
import re
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from pathlib import Path

_FUNCOES_AJUDA_VERBO = frozenset(
    {
        "atender_ajuda_se_pedida",
        "avaliar_pedido_ajuda",
        "construir_recusa_ato",
        "construir_recusa_flag",
        "construir_recusa_uso",
        "recusar_ato",
        "recusar_flag",
        "recusar_uso",
    }
)
_PASTAS_IGNORADAS = frozenset({"__pycache__", ".git", ".pytest_cache", ".ruff_cache"})
_RE_SHEBANG_PY = re.compile(r"^#!.*\bpython[0-9.]*\b")
_RE_SHEBANG_SH = re.compile(r"^#!.*\b(ba|da|k)?sh\b")
_RE_CHAMADA_SH = re.compile(
    r"\b(ajuda_atender_se_pedida|ajuda_recusar_ato|ajuda_recusar_flag|ajuda_recusar_uso)\s+(\S+)"
)
_RE_DEFAULT_VAR_SH = re.compile(r'^\$\{[A-Za-z_][A-Za-z0-9_]*:-([a-z][a-z0-9_-]*)\}$')
_RE_VERBO_SIMPLES = re.compile(r"^[a-z][a-z0-9_-]*$")


@dataclass(frozen=True, slots=True)
class ChamadorInvalido:
    """Chamada em código interno que passa a `ajuda.servir` um verbo sem YAML registrado."""

    verbo: str
    arquivo: str
    linha: int
    funcao: str


def _iterar_arquivos_fonte(arvore: Path) -> Iterator[Path]:
    ajuda_dir = (arvore / "lib" / "ajuda").resolve()
    for raiz_nome in ("bin", "lib"):
        base = arvore / raiz_nome
        if not base.is_dir():
            continue
        for caminho in sorted(base.rglob("*")):
            if not caminho.is_file():
                continue
            if any(p in _PASTAS_IGNORADAS for p in caminho.parts):
                continue
            try:
                if caminho.resolve().is_relative_to(ajuda_dir):
                    continue
            except OSError:
                continue
            yield caminho


def _tipo_arquivo(caminho: Path, texto: str) -> str:
    sufixo = caminho.suffix.lower()
    if sufixo == ".py":
        return "py"
    if sufixo == ".sh":
        return "sh"
    if sufixo:
        return ""
    primeira = texto.splitlines()[0] if texto else ""
    if _RE_SHEBANG_PY.match(primeira):
        return "py"
    if _RE_SHEBANG_SH.match(primeira):
        return "sh"
    return ""


def _constantes_modulo(modulo: ast.Module) -> dict[str, str]:
    constantes: dict[str, str] = {}
    for stmt in modulo.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            alvo = stmt.targets[0]
            if (
                isinstance(alvo, ast.Name)
                and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)
            ):
                constantes[alvo.id] = stmt.value.value
        elif (
            isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.target, ast.Name)
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
        ):
            constantes[stmt.target.id] = stmt.value.value
    return constantes


def _mapear_imports_ajuda(modulo: ast.Module) -> tuple[dict[str, str], set[str], bool]:
    funcs: dict[str, str] = {}
    modulos: set[str] = set()
    tem_ajuda = False
    for no in ast.walk(modulo):
        if isinstance(no, ast.ImportFrom):
            mod = no.module or ""
            if mod == "ajuda.servir":
                tem_ajuda = True
                for alias in no.names:
                    if alias.name in _FUNCOES_AJUDA_VERBO:
                        funcs[alias.asname or alias.name] = alias.name
            elif mod == "ajuda":
                for alias in no.names:
                    if alias.name == "servir":
                        tem_ajuda = True
                        modulos.add(alias.asname or alias.name)
        elif isinstance(no, ast.Import):
            for alias in no.names:
                if alias.name == "ajuda.servir":
                    tem_ajuda = True
                    modulos.add(alias.asname or "ajuda.servir")
    return funcs, modulos, tem_ajuda


def _funcao_chamada_ajuda(
    chamada: ast.Call,
    funcs: dict[str, str],
    modulos: set[str],
) -> str | None:
    alvo = chamada.func
    if isinstance(alvo, ast.Name):
        return funcs.get(alvo.id)
    if isinstance(alvo, ast.Attribute) and alvo.attr in _FUNCOES_AJUDA_VERBO:
        if isinstance(alvo.value, ast.Name) and alvo.value.id in modulos:
            return alvo.attr
        if isinstance(alvo.value, ast.Attribute) and alvo.value.attr == "servir":
            return alvo.attr
    return None


def _extrair_verbo_chamada(chamada: ast.Call, constantes: dict[str, str]) -> str | None:
    no_verbo: ast.AST | None = None
    for kw in chamada.keywords:
        if kw.arg == "verbo":
            no_verbo = kw.value
            break
    if no_verbo is None and chamada.args:
        no_verbo = chamada.args[0]
    if isinstance(no_verbo, ast.Constant) and isinstance(no_verbo.value, str):
        return no_verbo.value.strip()
    if isinstance(no_verbo, ast.Name):
        valor = constantes.get(no_verbo.id)
        return valor.strip() if valor is not None else None
    return None


def _validar_python(rel: str, texto: str, verbos_validos: set[str]) -> list[ChamadorInvalido]:
    if "ajuda" not in texto or "servir" not in texto:
        return []
    try:
        arvore_ast = ast.parse(texto, filename=rel)
    except SyntaxError:
        return []
    funcs, modulos, tem_ajuda = _mapear_imports_ajuda(arvore_ast)
    if not tem_ajuda:
        return []
    constantes = _constantes_modulo(arvore_ast)
    achados: list[ChamadorInvalido] = []
    for no in ast.walk(arvore_ast):
        if not isinstance(no, ast.Call):
            continue
        func_nome = _funcao_chamada_ajuda(no, funcs, modulos)
        if func_nome is None:
            continue
        verbo = _extrair_verbo_chamada(no, constantes)
        if verbo and verbo not in verbos_validos:
            achados.append(ChamadorInvalido(verbo=verbo, arquivo=rel, linha=no.lineno, funcao=func_nome))
    return achados


def _resolver_token_verbo_sh(token: str) -> str | None:
    limpo = token.strip().strip('"').strip("'")
    if not limpo:
        return None
    m_def = _RE_DEFAULT_VAR_SH.fullmatch(limpo)
    if m_def is not None:
        return m_def.group(1)
    if "$" in limpo:
        return None
    if _RE_VERBO_SIMPLES.fullmatch(limpo):
        return limpo
    return None


def _validar_shell(rel: str, texto: str, verbos_validos: set[str]) -> list[ChamadorInvalido]:
    if "ajuda/servir.sh" not in texto:
        return []
    achados: list[ChamadorInvalido] = []
    for num, linha in enumerate(texto.splitlines(), start=1):
        sem_coment = linha.split("#", 1)[0]
        if "()" in sem_coment:
            continue
        for m in _RE_CHAMADA_SH.finditer(sem_coment):
            func_nome = m.group(1)
            verbo = _resolver_token_verbo_sh(m.group(2))
            if verbo and verbo not in verbos_validos:
                achados.append(ChamadorInvalido(verbo=verbo, arquivo=rel, linha=num, funcao=func_nome))
    return achados


def validar_chamadores_ajuda(
    arvore: Path,
    verbos_validos: Collection[str],
) -> list[ChamadorInvalido]:
    """Confere se chamadores internos de `ajuda.servir` em `bin/` e `lib/` citam apenas verbos registrados."""
    raiz = Path(arvore).resolve()
    validos = {v.strip() for v in verbos_validos if str(v).strip()}
    achados: list[ChamadorInvalido] = []
    for caminho in _iterar_arquivos_fonte(raiz):
        try:
            texto = caminho.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        tipo = _tipo_arquivo(caminho, texto)
        if not tipo:
            continue
        rel = caminho.relative_to(raiz).as_posix()
        if tipo == "py":
            achados.extend(_validar_python(rel, texto, validos))
        elif tipo == "sh":
            achados.extend(_validar_shell(rel, texto, validos))
    return achados
