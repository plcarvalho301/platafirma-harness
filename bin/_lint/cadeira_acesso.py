"""cadeira_acesso — guarda contra uso de cadeira como identidade ou perfil de acesso (#5028).

Pelas políticas 0004 (autoridade é de pessoa) e 0007 (isolamento por conta), dentro da conta
do sandbox não existem perfis distintos por cadeira: `cadeira`, `PF_CADEIRA` e `x-pf-cadeira`
são contexto de domínio e recorte de caixa, nunca identidade autenticada, trava de leitura ou
perfil de acesso na malha de dados.

Regras mecânicas aplicadas sobre código, ofertas de verbo e referências:
  1. Código de erro `sessao-sem-cadeira` (recusa por falta de `PF_CADEIRA` na malha de dados);
  2. Carimbo de `dados["cadeira"]` / `dados.cadeira` em módulos de balde, evento ou lousa;
  3. Declaração afirmativa de `cadeira`, `PF_CADEIRA` ou `x-pf-cadeira` como identidade
     autenticada, perfil/barreira/controle de acesso, trava de leitura ou autorização por cadeira.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from .resultado import Apontamento

ID = "CADEIRA_ACESSO"
CURA = (
    "retire cadeira, PF_CADEIRA e x-pf-cadeira de identidade autenticada, trava de leitura ou "
    "perfil de acesso na malha de dados; use o sujeito autenticado da borda (politica:0004 e politica:0007)"
)
_TIMEOUT_GIT_S = 15

_EXTENSOES_ALVO = frozenset({
    ".py", ".sh", ".bash", ".ts", ".tsx", ".js", ".jsx", ".sql",
    ".yaml", ".yml", ".json", ".md",
})
_PASTAS_FORA = frozenset({
    ".git", ".venv", "venv", "node_modules", "__pycache__",
    ".ruff_cache", ".pytest_cache", "dist", "build",
})
_ISENTOS_CAMINHO = (
    "bin/_lint/cadeira_acesso.py",
    "registro/diarios-de-bordo-compilados.md",
)
_ISENTOS_PREFIXO = (
    "referencias/instancias/doc/",
    "referencias/instancias/levantamento/",
    "referencias/instancias/parecer/",
    "testes/",
    "tests/",
)
_RE_ALVO_MALHA = re.compile(
    r"(?:balde|evento|lousa|acervo|olaria|tesauro)",
    re.IGNORECASE,
)
_RE_SESSAO_SEM_CADEIRA = re.compile(r"\bsessao[-_]sem[-_]cadeira\b", re.IGNORECASE)
_RE_CARIMBO_DADOS_CADEIRA = re.compile(
    r"""(?:\bdados\s*\[\s*["']cadeira["']\s*\]|\bdados\.cadeira)\s*=""",
    re.IGNORECASE,
)
_RE_CADEIRA_TOKEN = re.compile(
    r"\b(?:PF_CADEIRA|x-pf-cadeira|cadeira)\b",
    re.IGNORECASE,
)
_RE_PAPEL_PROIBIDO = re.compile(
    r"\b(?:"
    r"identidade\s+autenticada"
    r"|perfil\s+de\s+acesso"
    r"|barreira\s+de\s+acesso"
    r"|trava\s+de\s+leitura"
    r"|trava\s+de\s+acesso"
    r"|controle\s+de\s+acesso"
    r"|autoriza[cç][aã]o\s+por\s+cadeira"
    r"|credencial\s+de\s+acesso"
    r")\b",
    re.IGNORECASE,
)
_RE_NEGACAO = re.compile(
    r"\b(?:"
    r"n[aã]o"
    r"|nunca"
    r"|jamais"
    r"|sem"
    r"|deix(?:a|am|ou|ar)\s+de"
    r"|imped(?:e|em|ir|indo)"
    r"|pro[ií]b(?:e|em|ir|ido|ida)"
    r"|ved(?:a|am|ar|ado|ada|ando)"
    r"|recus(?:a|am|ar)"
    r"|rejeit(?:a|am|ar)"
    r"|remov(?:e|eu|er|ida|ido)"
    r"|retir(?:a|ou|ar|ada|ado)"
    r"|contraria"
    r"|evit(?:a|ar|ando)"
    r"|desvio"
    r"|incidente"
    r"|p[oó]s-morte"
    r"|indevid[oa]"
    r"|inv[aá]lid[oa]"
    r")\b",
    re.IGNORECASE,
)


def _normalizar_rel(rel: str) -> str:
    return rel.replace("\\", "/").lstrip("./")


def _isento(rel: str) -> bool:
    norm = _normalizar_rel(rel)
    if norm in _ISENTOS_CAMINHO:
        return True
    if any(norm.startswith(pref) for pref in _ISENTOS_PREFIXO):
        return True
    suf = Path(norm).suffix.lower()
    if suf and suf not in _EXTENSOES_ALVO:
        return True
    return not suf and not norm.startswith("bin/")


def verificar_linha(linha: str, rel: str) -> str | None:
    """Devolve o motivo da violação na linha, ou None quando conforme."""
    if _isento(rel):
        return None
    limpa = linha.strip()
    if not limpa:
        return None

    tem_negacao = bool(_RE_NEGACAO.search(limpa))

    if _RE_SESSAO_SEM_CADEIRA.search(limpa) and not tem_negacao:
        return "declara código de recusa «sessao-sem-cadeira» (trava por cadeira vedada pela politica:0004)"

    norm = _normalizar_rel(rel)
    if (
        not limpa.startswith("#")
        and Path(norm).suffix.lower() in {".py", ".ts", ".tsx", ".js", ".jsx"}
        and _RE_ALVO_MALHA.search(norm)
        and _RE_CARIMBO_DADOS_CADEIRA.search(limpa)
    ):
        return "carimba cadeira em dados.cadeira na malha de dados (vedado pelo pós-morte #5028)"

    if _RE_CADEIRA_TOKEN.search(limpa):
        papel = _RE_PAPEL_PROIBIDO.search(limpa)
        if papel is not None and not tem_negacao:
            return (
                f"declara cadeira/PF_CADEIRA/x-pf-cadeira como «{papel.group(0)}» "
                "(vedado pelas políticas 0004 e 0007)"
            )
    return None


def verificar_texto(
    texto: str,
    rel: str,
    *,
    severidade: str = "bloqueante",
) -> list[Apontamento]:
    """Avalia todas as linhas de um texto em `rel`."""
    if _isento(rel):
        return []
    achados: list[Apontamento] = []
    for num, linha in enumerate(texto.splitlines(), 1):
        motivo = verificar_linha(linha, rel)
        if motivo is not None:
            achados.append(
                Apontamento(rel, num, motivo, CURA, severidade=severidade, id=ID)
            )
    return achados


def _no_stage(raiz: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"],
        cwd=raiz,
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_GIT_S,
        check=False,
    )
    nomes = [x for x in proc.stdout.split("\0") if x] if proc.returncode == 0 else []
    return [n for n in nomes if not _isento(n)]


def bloqueantes_no_stage(raiz: Path | str) -> tuple[list[Apontamento], str | None]:
    """Para o pre-commit: avalia linhas acrescentadas no stage em código, ofertas e referências."""
    from .canonico import _linhas_acrescentadas

    raiz_p = Path(raiz)
    achados: list[Apontamento] = []
    for arquivo in _no_stage(raiz_p):
        for num, texto in _linhas_acrescentadas(raiz_p, arquivo):
            motivo = verificar_linha(texto, arquivo)
            if motivo is not None:
                achados.append(
                    Apontamento(arquivo, num, motivo, CURA, severidade="bloqueante", id=ID)
                )
    return achados, None


def _arquivos(raiz: Path, alvo: str | None) -> list[Path]:
    base = (raiz / alvo).resolve() if alvo else raiz.resolve()
    if base.is_file():
        return [base]
    proc = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "-z", "--", str(base)],
        cwd=raiz,
        capture_output=True,
        timeout=_TIMEOUT_GIT_S,
        check=False,
    )
    if proc.returncode == 0:
        return [
            raiz / nome
            for nome in proc.stdout.decode("utf-8", "replace").split("\0")
            if nome and (raiz / nome).is_file()
        ]
    return [
        arq
        for arq in base.rglob("*")
        if arq.is_file() and not (set(arq.relative_to(raiz).parts) & _PASTAS_FORA)
    ]


def varrer(
    raiz: Path | str,
    alvo: str | None = None,
    *,
    severidade: str = "bloqueante",
) -> list[Apontamento]:
    """Varre arquivos rastreados do repositório ou alvo em busca de violações de cadeira como acesso."""
    raiz_p = Path(raiz)
    achados: list[Apontamento] = []
    for arq in _arquivos(raiz_p, alvo):
        try:
            rel = str(arq.relative_to(raiz_p))
        except ValueError:
            rel = str(arq)
        if _isento(rel):
            continue
        try:
            texto = arq.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        achados.extend(verificar_texto(texto, rel, severidade=severidade))
    return achados
