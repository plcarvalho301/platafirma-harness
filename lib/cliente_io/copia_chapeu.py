"""copia_chapeu.py — montagem da cópia do chapéu vestido para o estado da sessão (#4637).

Monta `CopiaDoChapeu` a partir da ficha única `chapeu:<slug>` no leitor único
(`versao_ficha` e ligações `trata-de`), da seção `Recorte de domínio` do texto do chapéu
e dos rótulos dos conceitos no tesauro via verbo `acervo` (códigos `cNNNNN` no tesauro
novo e UUIDs/slugs no tesauro legado em transição).

Garantia tudo-ou-nada: sem leitor único, sem ficha do chapéu ou sem rótulo de algum
conceito no tesauro, devolve `(None, [aviso])` para não gravar cópia incompleta em
`sessao:{<id>}:chapeu`.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .leitor import ClienteLeitor, ContextoChamada, ErroClienteLeitor
from .lousa import CopiaDoChapeu
from .nomes_casa import (
    _alvos_ligacao,
    _parsear_yaml_fichas,
    _primeira_linha,
    _slug_de_chave,
)

_PRAZO_LEITOR_MS = 3_000
_PRAZO_TESAURO_TOTAL_S = 5.0
_LIMITE_DETALHE_ERRO = 160
_CAMPOS_MENSAGEM_ERRO = ("diagnostico", "cura", "mensagem", "motivo", "erro", "regra", "detalhe")
_RE_SECAO_H2 = re.compile(r"^##\s+(.+?)\s*$")
_RE_CODIGO_TESAURO = re.compile(r"^c\d+$")


def _sem_acento_espaco(texto: str) -> str:
    nfd = unicodedata.normalize("NFD", texto or "")
    limpo = "".join(c for c in nfd if unicodedata.category(c) != "Mn").casefold().strip()
    return re.sub(r"\s+", " ", limpo)


def _eh_codigo_tesauro(ident: str) -> bool:
    return bool(_RE_CODIGO_TESAURO.match((ident or "").strip()))


def _extrair_rotulo_conceito(dado: Mapping[str, Any]) -> str:
    rotulo = str(dado.get("rotulo") or "").strip()
    if rotulo:
        return rotulo
    ficha = dado.get("ficha")
    if isinstance(ficha, Mapping):
        return str(ficha.get("nome_preferido") or "").strip()
    return ""


def _caminho_acervo(bin_acervo: Path | None = None) -> Path:
    if bin_acervo is not None:
        return Path(bin_acervo)
    env = (os.environ.get("PF_ACERVO") or "").strip()
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2] / "bin" / "acervo"


def _contexto_leitor() -> ContextoChamada:
    return ContextoChamada(
        sujeito=(os.environ.get("PF_CADEIRA") or os.environ.get("PF_SUJEITO") or "expediente").strip(),
        sessao_id=(os.environ.get("PF_SESSAO") or os.environ.get("PF_SESSAO_ID") or "").strip() or None,
        ordem_id=(os.environ.get("PF_ORDEM_ID") or "").strip() or None,
        verbo="busca",
        origem_autenticada="copia-chapeu",
        origem_declarada="copia-chapeu",
        prazo_ms=_PRAZO_LEITOR_MS,
    )


def _ler_ficha_chapeu(slug: str, leitor: Any = None) -> tuple[dict[str, Any] | None, str | None]:
    cli = leitor if leitor is not None else ClienteLeitor()
    ctx = _contexto_leitor()
    try:
        if hasattr(cli, "ler_fichas_da_classe"):
            resp = cli.ler_fichas_da_classe(ctx, "chapeu")
        else:
            resp = cli.enviar_pedido(ctx, "ler_fichas_da_classe", {"classe": "chapeu"})
    except ErroClienteLeitor as exc:
        detalhe = exc.recusa.cura or exc.recusa.codigo or str(exc)
        return None, _primeira_linha(detalhe)
    except OSError as exc:
        return None, _primeira_linha(str(exc))

    if not isinstance(resp, Mapping):
        return None, "resposta ilegível do leitor único"
    if resp.get("ok") is False:
        rec = resp.get("recusa") if isinstance(resp.get("recusa"), Mapping) else {}
        return None, _primeira_linha(str(rec.get("cura") or rec.get("codigo") or "recusa"))

    corpo = resp.get("resultado") if isinstance(resp.get("resultado"), Mapping) else resp
    fichas, erro_yaml = _parsear_yaml_fichas(str(corpo.get("yaml") or ""))
    if erro_yaml is not None:
        return None, erro_yaml

    for ficha in fichas:
        chave = str(ficha.get("chave") or "").strip()
        if _slug_de_chave(chave, "chapeu") == slug:
            return ficha, None
    return None, f"ficha chapeu:{slug} ausente no fichário"


def _extrair_recorte_dominio(texto: str) -> tuple[str, ...]:
    em_recorte = False
    for linha in (texto or "").splitlines():
        s = linha.strip()
        if not s:
            continue
        m_sec = _RE_SECAO_H2.match(s)
        if m_sec:
            em_recorte = _sem_acento_espaco(m_sec.group(1)) == "recorte de dominio"
            continue
        if em_recorte:
            partes = [p.strip() for p in s.split("·") if p.strip()]
            return tuple(partes)
    return ()


def _ler_recorte_chapeu(slug: str, casa_raiz: Path | None) -> tuple[str, ...]:
    if casa_raiz is None:
        return ()
    arq = Path(casa_raiz) / "instancias" / "chapeu" / f"{slug}.md"
    try:
        texto = arq.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError, UnicodeDecodeError):
        return ()
    return _extrair_recorte_dominio(texto)


def _primeiro_texto_campos(obj: Mapping[str, Any]) -> str:
    for campo in _CAMPOS_MENSAGEM_ERRO:
        val = obj.get(campo)
        if isinstance(val, str) and val.strip():
            return _primeira_linha(val)
    return ""


def _resumir_objeto_erro_json(dado: Mapping[str, Any]) -> str | None:
    alvo: Mapping[str, Any] = dado
    erros = dado.get("erros")
    if isinstance(erros, list):
        primeiro = next((item for item in erros if isinstance(item, Mapping)), None)
        if primeiro is not None:
            alvo = primeiro
    elif isinstance(dado.get("erro"), Mapping):
        alvo = dado["erro"]
    elif isinstance(dado.get("recusa"), Mapping):
        alvo = dado["recusa"]

    codigo = str(alvo.get("codigo") or dado.get("codigo") or "").strip()
    mensagem = _primeiro_texto_campos(alvo) or (_primeiro_texto_campos(dado) if alvo is not dado else "")
    if codigo and mensagem:
        return mensagem if mensagem.startswith(codigo) else f"{codigo}: {mensagem}"
    return codigo or mensagem or None


def _extrair_detalhe_erro_acervo(stderr: str, stdout: str, returncode: int) -> str:
    for bruto in (stderr, stdout):
        texto = (bruto or "").strip()
        if not texto:
            continue
        if texto.startswith("{"):
            try:
                dado = json.loads(texto)
            except ValueError:
                return re.sub(r"\s+", " ", texto)[:_LIMITE_DETALHE_ERRO]
            if isinstance(dado, Mapping):
                resumo = _resumir_objeto_erro_json(dado)
                return resumo or re.sub(r"\s+", " ", json.dumps(dado, ensure_ascii=False))[:_LIMITE_DETALHE_ERRO]
        return _primeira_linha(texto)
    return f"exit {returncode}"


def _consultar_rotulo_conceito(
    ident: str,
    *,
    exe_acervo: Path,
    restante_s: float,
) -> tuple[str | None, str | None]:
    if restante_s <= 0:
        return None, "prazo esgotado ao consultar tesauro"
    if not exe_acervo.is_file():
        return None, "verbo acervo ausente"
    escopo = "tesauro" if _eh_codigo_tesauro(ident) else "biblioteca"
    try:
        proc = subprocess.run(
            [str(exe_acervo), "ler", escopo, "conceito", ident, "--json"],
            capture_output=True,
            text=True,
            timeout=restante_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, f"prazo esgotado ao consultar conceito '{ident}' no tesauro"
    except OSError as exc:
        return None, _primeira_linha(str(exc))

    if proc.returncode != 0:
        detalhe = _extrair_detalhe_erro_acervo(proc.stderr, proc.stdout, proc.returncode)
        return None, f"conceito '{ident}' indisponível no tesauro: {detalhe}"
    try:
        dado = json.loads(proc.stdout)
    except ValueError:
        return None, f"retorno inválido do tesauro para conceito '{ident}'"
    if not isinstance(dado, Mapping):
        return None, f"retorno inválido do tesauro para conceito '{ident}'"
    rotulo = _extrair_rotulo_conceito(dado)
    if not rotulo:
        return None, f"conceito '{ident}' sem rótulo no tesauro"
    return rotulo, None


def _consultar_mapa_conceitos(
    *,
    exe_acervo: Path,
    restante_s: float,
) -> dict[str, str] | None:
    if restante_s <= 0 or not exe_acervo.is_file():
        return None
    try:
        proc = subprocess.run(
            [str(exe_acervo), "listar", "biblioteca", "conceito", "--json"],
            capture_output=True,
            text=True,
            timeout=restante_s,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    try:
        itens = json.loads(proc.stdout)
    except ValueError:
        return None
    if not isinstance(itens, list):
        return None
    mapa: dict[str, str] = {}
    for item in itens:
        if not isinstance(item, Mapping):
            continue
        rotulo = _extrair_rotulo_conceito(item)
        if not rotulo:
            continue
        for chave_id in ("id", "slug"):
            ident = str(item.get(chave_id) or "").strip()
            if ident:
                mapa[ident] = rotulo
    return mapa or None


def _consultar_mapa_conceitos_tesauro(
    *,
    exe_acervo: Path,
    restante_s: float,
) -> dict[str, str] | None:
    if restante_s <= 0 or not exe_acervo.is_file():
        return None
    try:
        proc = subprocess.run(
            [str(exe_acervo), "listar", "tesauro", "conceito", "--json"],
            capture_output=True,
            text=True,
            timeout=restante_s,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    try:
        bruto = json.loads(proc.stdout)
    except ValueError:
        return None
    itens = bruto.get("itens") if isinstance(bruto, Mapping) else bruto
    if not isinstance(itens, list):
        return None
    mapa: dict[str, str] = {}
    for item in itens:
        if not isinstance(item, Mapping):
            continue
        codigo = str(item.get("codigo") or "").strip()
        rotulo = _extrair_rotulo_conceito(item)
        if codigo and rotulo:
            mapa[codigo] = rotulo
    return mapa or None


def _resolver_rotulos_conceitos(
    conceitos_chaves: list[str], *, bin_acervo: Path | None = None
) -> tuple[tuple[str, ...] | None, str | None]:
    if not conceitos_chaves:
        return (), None
    exe = _caminho_acervo(bin_acervo)
    deadline = time.monotonic() + _PRAZO_TESAURO_TOTAL_S
    mapa: dict[str, str] = {}
    novos = [ident for ident in conceitos_chaves if _eh_codigo_tesauro(ident)]
    antigos = [ident for ident in conceitos_chaves if not _eh_codigo_tesauro(ident)]
    if len(antigos) > 1:
        lote_antigo = _consultar_mapa_conceitos(
            exe_acervo=exe, restante_s=deadline - time.monotonic()
        )
        if lote_antigo:
            mapa.update(lote_antigo)
    if len(novos) > 1:
        lote_novo = _consultar_mapa_conceitos_tesauro(
            exe_acervo=exe, restante_s=deadline - time.monotonic()
        )
        if lote_novo:
            mapa.update(lote_novo)

    rotulos: list[str] = []
    for ident in conceitos_chaves:
        rotulo: str | None = mapa.get(ident)
        if rotulo is None:
            rotulo, erro = _consultar_rotulo_conceito(
                ident,
                exe_acervo=exe,
                restante_s=deadline - time.monotonic(),
            )
            if erro is not None or rotulo is None:
                return None, erro or f"conceito '{ident}' sem rótulo no tesauro"
        if rotulo not in rotulos:
            rotulos.append(rotulo)
    return tuple(rotulos), None


def montar_copia_chapeu(
    slug_chapeu: str,
    *,
    casa_raiz: Path | None = None,
    leitor: Any = None,
    bin_acervo: Path | None = None,
) -> tuple[CopiaDoChapeu | None, list[str]]:
    """Monta a cópia do chapéu vestido a partir do fichário, do texto e do tesauro (inteira ou nenhuma)."""
    slug = _slug_de_chave(slug_chapeu, "chapeu")
    if not slug:
        return None, ["peça chapéu indisponível: slug de chapéu vazio"]

    ficha, erro_ficha = _ler_ficha_chapeu(slug, leitor=leitor)
    if erro_ficha is not None or ficha is None:
        return None, [f"peça chapéu indisponível: {erro_ficha or 'ficha ausente'}"]

    versao_ficha = str(ficha.get("versao") or "").strip()
    conceitos_ids = _alvos_ligacao(ficha, "trata-de", classe_alvo="conceito")
    rotulos, erro_tesauro = _resolver_rotulos_conceitos(conceitos_ids, bin_acervo=bin_acervo)
    if erro_tesauro is not None or rotulos is None:
        return None, [f"peça chapéu indisponível: {erro_tesauro or 'tesauro indisponível'}"]

    recorte = _ler_recorte_chapeu(slug, casa_raiz)
    copia = CopiaDoChapeu(
        chapeu=slug,
        conceitos=rotulos,
        recorte_dominio=recorte,
        versao_ficha=versao_ficha,
    )
    return copia, []
