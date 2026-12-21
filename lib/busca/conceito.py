"""conceito.py — resolução de conceitos declarados do tesauro para `busca` (DT 1555).

Contratos:
- platafirma-casa@instancias/politica/0001-toda-acao-passa-pela-capacidade-declarada.md
  (delega ao verbo declarado `acervo`, sem cliente paralelo de banco ou HTTP).
- platafirma-casa@instancias/politica/0003-uma-fonte-viva-por-dado.md
  (o tesauro em `acervo.conceito` é a fonte viva; não cria cópia).
- platafirma-casa@referencias/instancias/verbo/busca.md (normalização única e autorização por classe).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

_RAIZ_HARNESS = Path(__file__).resolve().parents[2]
_RE_SLUG_OU_UUID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*$")
_PRAZO_ACERVO = 4.0
_SAIDAS_DEPENDENCIA = (3, 5)
_PREFIXO_CONCEITO = "conceito:"


class ErroDependenciaConceito(Exception):
    """Falha de disponibilidade ou prazo ao consultar o verbo `acervo`."""

    def __init__(self, saida: int, codigo: str, cura: str) -> None:
        super().__init__(cura)
        self.saida = saida
        self.codigo = codigo
        self.cura = cura


@dataclass(frozen=True)
class ConceitoDeclarado:
    """Conceito declarado resolvido pelo tesauro (`verbo:acervo`)."""

    id: str
    slug: str
    rotulo: str
    definicao: str
    versao: str
    outros_rotulos: tuple[str, ...] = ()
    natureza: str | None = None
    estatuto: str | None = None
    mais_amplo: str | None = None
    mais_amplo_tipo: str | None = None
    obras_vivas: int = 0
    passo: int = 4

    @property
    def chave(self) -> str:
        return f"conceito:{self.slug}"

    @property
    def chave_casa(self) -> str | None:
        return f"conceito:{self.id}" if self.id else None


ResolvedorConceito = Callable[[str], list[ConceitoDeclarado]]


def normalizar_termo(texto: str) -> str:
    """Normalização equivalente a `casa.normalizar`: NFD sem marcas U+0300..U+036F, ASCII minúsculo."""
    decomp = unicodedata.normalize("NFD", texto or "")
    sem_marcas = "".join(ch for ch in decomp if not (0x0300 <= ord(ch) <= 0x036F))
    minusc = "".join(chr(ord(ch) + 32) if "A" <= ch <= "Z" else ch for ch in sem_marcas)
    return re.sub(r"[^a-z0-9]+", " ", minusc).strip()


def _caminho_acervo(bin_acervo: Path | None = None) -> Path:
    if bin_acervo is not None:
        return Path(bin_acervo)
    env = (os.getenv("PF_ACERVO") or "").strip()
    return Path(env) if env else (_RAIZ_HARNESS / "bin" / "acervo")


def _rodar_acervo(
    args: list[str],
    *,
    bin_acervo: Path | None = None,
    prazo: float = _PRAZO_ACERVO,
) -> tuple[int, dict[str, Any] | None]:
    exe = _caminho_acervo(bin_acervo)
    if not exe.is_file():
        raise ErroDependenciaConceito(3, "dependencia-indisponivel", "executável do verbo acervo ausente")
    env_filho = {k: v for k, v in os.environ.items() if k != "PF_DESFECHO_ARQUIVO"}
    try:
        proc = subprocess.run(
            [str(exe), *args],
            capture_output=True,
            text=True,
            timeout=prazo,
            env=env_filho,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise ErroDependenciaConceito(5, "prazo-estourado", "consulta ao tesauro pelo verbo acervo excedeu o prazo") from None
    except OSError:
        raise ErroDependenciaConceito(3, "dependencia-indisponivel", "não foi possível executar o verbo acervo") from None

    if proc.returncode in _SAIDAS_DEPENDENCIA:
        raise ErroDependenciaConceito(
            proc.returncode,
            "prazo-estourado" if proc.returncode == 5 else "dependencia-indisponivel",
            "não consegui olhar o tesauro pelo verbo acervo",
        )
    if proc.returncode != 0:
        return proc.returncode, None
    try:
        dados = json.loads(proc.stdout)
    except ValueError:
        raise ErroDependenciaConceito(5, "falha-interna", "o verbo acervo devolveu JSON inválido") from None
    return 0, dados if isinstance(dados, dict) else None


def _outros_rotulos_de(bruto: Mapping[str, Any]) -> tuple[str, ...]:
    outros: list[str] = []
    for chave in ("rotulos_alternativos", "outros_rotulos"):
        val = bruto.get(chave)
        if isinstance(val, list):
            for item in val:
                txt = item.get("rotulo") if isinstance(item, Mapping) else item
                if isinstance(txt, str) and txt.strip() and txt.strip() not in outros:
                    outros.append(txt.strip())
    for item in bruto.get("rotulos") or ():
        if isinstance(item, Mapping) and item.get("papel") != "preferido":
            txt = item.get("rotulo")
            if isinstance(txt, str) and txt.strip() and txt.strip() not in outros:
                outros.append(txt.strip())
    return tuple(outros)


def _conceito_de_json(bruto: Mapping[str, Any], *, passo: int = 4) -> ConceitoDeclarado | None:
    slug = str(bruto.get("slug") or "").strip()
    if not slug:
        return None
    return ConceitoDeclarado(
        id=str(bruto.get("id") or "").strip(),
        slug=slug,
        rotulo=str(bruto.get("rotulo") or slug).strip(),
        definicao=str(bruto.get("definicao") or "").strip(),
        versao=str(bruto.get("versao") or "").strip() or "0",
        outros_rotulos=_outros_rotulos_de(bruto),
        natureza=str(bruto["natureza"]).strip() if bruto.get("natureza") else None,
        estatuto=str(bruto["estatuto"]).strip() if bruto.get("estatuto") else None,
        mais_amplo=str(bruto["mais_amplo"]).strip() if bruto.get("mais_amplo") else None,
        mais_amplo_tipo=str(bruto["mais_amplo_tipo"]).strip() if bruto.get("mais_amplo_tipo") else None,
        obras_vivas=int(bruto.get("obras_vivas") or bruto.get("obras_ancora") or 0),
        passo=passo,
    )


def _passo_casamento(norm_termo: str, c: ConceitoDeclarado) -> int | None:
    if normalizar_termo(c.rotulo) == norm_termo:
        return 2
    if any(normalizar_termo(alt) == norm_termo for alt in c.outros_rotulos):
        return 3
    if normalizar_termo(c.slug) == norm_termo:
        return 4
    return None


def ler_conceito(
    chave_ou_slug: str,
    *,
    bin_acervo: Path | None = None,
    prazo: float = _PRAZO_ACERVO,
) -> ConceitoDeclarado | None:
    """Lê um conceito exato do tesauro por `conceito:<slug>`, `<slug>` ou `<uuid>`."""
    bruto = (chave_ou_slug or "").strip()
    if bruto.lower().startswith(_PREFIXO_CONCEITO):
        bruto = bruto[len(_PREFIXO_CONCEITO) :].strip()
    if not bruto or not _RE_SLUG_OU_UUID.fullmatch(bruto):
        return None
    rc, dados = _rodar_acervo(
        ["ler", "biblioteca", "conceito", bruto, "--json"],
        bin_acervo=bin_acervo,
        prazo=prazo,
    )
    if rc != 0 or dados is None:
        return None
    return _conceito_de_json(dados, passo=4)


def buscar_conceitos_por_nome(
    termo: str,
    *,
    bin_acervo: Path | None = None,
    prazo: float = _PRAZO_ACERVO,
) -> list[ConceitoDeclarado]:
    """Resolve `termo` por igualdade normalizada contra slug, rótulo ou variantes do tesauro."""
    limpo = (termo or "").strip()
    if not limpo:
        return []

    if limpo.lower().startswith(_PREFIXO_CONCEITO):
        achado = ler_conceito(limpo, bin_acervo=bin_acervo, prazo=prazo)
        return [achado] if achado is not None else []

    norm = normalizar_termo(limpo)
    if not norm:
        return []

    slug_norm = norm.replace(" ", "-")
    for cand_slug in dict.fromkeys(
        s for s in (limpo, slug_norm) if s and _RE_SLUG_OU_UUID.fullmatch(s)
    ):
        direto = ler_conceito(cand_slug, bin_acervo=bin_acervo, prazo=prazo)
        if direto is not None:
            passo = _passo_casamento(norm, direto) or 4
            return [replace(direto, passo=passo)]

    rc, dados = _rodar_acervo(
        ["listar", "biblioteca", "conceito", "--termo", limpo, "--json"],
        bin_acervo=bin_acervo,
        prazo=prazo,
    )
    if rc != 0 or dados is None:
        return []

    itens = dados.get("itens")
    if not isinstance(itens, list):
        return []

    casados: list[ConceitoDeclarado] = []
    vistos: set[str] = set()
    for it in itens:
        if not isinstance(it, Mapping):
            continue
        parcial = _conceito_de_json(it)
        if parcial is None or parcial.slug in vistos:
            continue
        passo = _passo_casamento(norm, parcial)
        if passo is None:
            continue
        vistos.add(parcial.slug)
        completo = ler_conceito(parcial.slug, bin_acervo=bin_acervo, prazo=prazo) or parcial
        casados.append(replace(completo, passo=passo))

    casados.sort(key=lambda c: (c.passo, c.slug))
    return casados


def montar_ficha_conceito(
    conceito: ConceitoDeclarado,
    *,
    ficha_casa: Mapping[str, Any] | None = None,
    com_ligacoes: bool = True,
) -> dict[str, Any]:
    """Monta a representação estruturada do conceito, combinando tesauro e ligações da casa."""
    corpo: dict[str, Any] = {
        "chave": conceito.chave,
        "classe": "conceito",
        "id": conceito.id,
        "slug": conceito.slug,
        "rotulo": conceito.rotulo,
        "definicao": conceito.definicao,
        "natureza": conceito.natureza,
        "estatuto": conceito.estatuto,
        "mais_amplo": conceito.mais_amplo,
        "mais_amplo_tipo": conceito.mais_amplo_tipo,
        "rotulos_alternativos": list(conceito.outros_rotulos),
        "obras_vivas": conceito.obras_vivas,
        "versao": conceito.versao,
    }
    if ficha_casa and ficha_casa.get("chave"):
        corpo["chave_casa"] = str(ficha_casa["chave"])
    if com_ligacoes:
        ligs = ficha_casa.get("ligacoes") if isinstance(ficha_casa, Mapping) else None
        if isinstance(ligs, Mapping):
            corpo["ligacoes"] = {
                "saida": dict(sorted((ligs.get("saida") or {}).items())),
                "chegada": dict(sorted((ligs.get("chegada") or {}).items())),
            }
        else:
            corpo["ligacoes"] = {"saida": {}, "chegada": {}}
    return corpo
