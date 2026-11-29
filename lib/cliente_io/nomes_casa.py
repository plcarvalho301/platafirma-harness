"""nomes_casa.py — leitura stdlib pura da seção Nomes das personas e tupla do turno (#4515.t3).

Permite que `expediente`, `agente`, `metrica abertura` e `harness_controle` resolvam slugs
de cadeiras e chapéus diretamente sobre `instancias/persona/*.md` da casa nova, sem importar
pacotes de `platafirma-porta`.
"""
from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

_RE_GERENCIA = re.compile(r"^-\s+\*\*([a-z0-9]+(?:-[a-z0-9]+)*)\*\*\s+[—\-–]")
_RE_NOME_CADEIRA = re.compile(
    r"^-\s+cadeira\s+\*\*([a-z0-9]+(?:-[a-z0-9]+)*)\*\*\s*:\s*(.+?)\s*$",
    re.IGNORECASE,
)
_RE_NOME_CHAPEU = re.compile(
    r"^-\s+chap[eé]u\s+\*\*([a-z0-9]+(?:-[a-z0-9]+)*)\*\*\s*:\s*(.+?)\s*$",
    re.IGNORECASE,
)
_RE_TUPLA = re.compile(r"^\(([^()]+)\)$")
_AVISO_CULTURA_FIXA = "cultura é fixa e não se troca nem se tira pela tupla: servindo cultura:da-casa"
_INDICE_CHAPEU_POSICIONAL = 2


def _sem_acento_espaco(texto: str) -> str:
    nfd = unicodedata.normalize("NFD", texto or "")
    limpo = "".join(c for c in nfd if unicodedata.category(c) != "Mn").casefold().strip()
    return re.sub(r"\s+", " ", limpo)


def _chave_slug(texto: str) -> str:
    return re.sub(r"[\s_]+", "-", _sem_acento_espaco(texto))


def _extrair_nomes(bruto: str) -> tuple[str, ...]:
    itens: list[str] = []
    for pedaco in (bruto or "").split(","):
        nome = pedaco.strip()
        if nome and _sem_acento_espaco(nome) != "nenhum":
            itens.append(nome)
    return tuple(itens)


@dataclass(frozen=True)
class CadeiraDeclarada:
    slug: str
    nomes: tuple[str, ...] = ()
    chapeus: dict[str, tuple[str, ...]] = field(default_factory=dict)
    apelidos_chapeu: dict[str, str] = field(default_factory=dict)

    def formatar_linha(self) -> str:
        nomes_cad = f" ({', '.join(self.nomes)})" if self.nomes else ""
        partes_ch = [
            f"{ch_slug} ({', '.join(ch_nomes)})" if ch_nomes else ch_slug
            for ch_slug, ch_nomes in self.chapeus.items()
        ]
        sufixo_ch = f": {', '.join(partes_ch)}" if partes_ch else ""
        return f"- {self.slug}{nomes_cad}{sufixo_ch}"

    def como_dict(self) -> dict[str, object]:
        return {
            "cadeira": self.slug,
            "nomes": list(self.nomes),
            "chapeus": [
                {"chapeu": ch_slug, "nomes": list(ch_nomes)}
                for ch_slug, ch_nomes in self.chapeus.items()
            ],
        }


def _registrar_linha_persona(
    s: str,
    gerencias_bloco: list[str],
    cadeira_atual: str | None,
    nomes_por_cad: dict[str, tuple[str, ...]],
    chapeus_por_cad: dict[str, dict[str, tuple[str, ...]]],
) -> str | None:
    m_ger = _RE_GERENCIA.match(s)
    if m_ger:
        ch_slug = m_ger.group(1)
        if cadeira_atual:
            chapeus_por_cad.setdefault(cadeira_atual, {}).setdefault(ch_slug, ())
        else:
            gerencias_bloco.append(ch_slug)
        return cadeira_atual
    m_cad = _RE_NOME_CADEIRA.match(s)
    if m_cad:
        nova_cad = m_cad.group(1)
        nomes_por_cad[nova_cad] = _extrair_nomes(m_cad.group(2))
        mapa_ch = chapeus_por_cad.setdefault(nova_cad, {})
        for g in gerencias_bloco:
            mapa_ch.setdefault(g, ())
        gerencias_bloco.clear()
        return nova_cad
    m_ch = _RE_NOME_CHAPEU.match(s)
    if m_ch and cadeira_atual:
        chapeus_por_cad.setdefault(cadeira_atual, {})[m_ch.group(1)] = _extrair_nomes(m_ch.group(2))
    return cadeira_atual


def _parsear_bloco_persona(
    bloco: str,
) -> tuple[dict[str, tuple[str, ...]], dict[str, dict[str, tuple[str, ...]]]]:
    gerencias_bloco: list[str] = []
    cadeira_atual: str | None = None
    nomes_por_cad: dict[str, tuple[str, ...]] = {}
    chapeus_por_cad: dict[str, dict[str, tuple[str, ...]]] = {}
    for linha in bloco.splitlines():
        s = linha.strip()
        if s:
            cadeira_atual = _registrar_linha_persona(
                s, gerencias_bloco, cadeira_atual, nomes_por_cad, chapeus_por_cad
            )
    return nomes_por_cad, chapeus_por_cad


def _extrair_apelidos_chapeu(ch_arq: Path, apelidos: dict[str, str]) -> None:
    linhas = ch_arq.read_text(encoding="utf-8").splitlines()
    primeira = linhas[0].strip() if linhas else ""
    m = re.search(r"\(([^()]+)\)\s*$", primeira)
    if not m:
        return
    ch_slug = ch_arq.parent.name
    for ap in m.group(1).split(","):
        chave = _chave_slug(ap)
        if chave:
            apelidos.setdefault(chave, ch_slug)


@dataclass(frozen=True)
class SecaoDasCadeiras:
    cadeiras: dict[str, CadeiraDeclarada] = field(default_factory=dict)

    def formatar_lista(self) -> str:
        return "\n".join(c.formatar_linha() for _, c in sorted(self.cadeiras.items()))

    def como_lista(self) -> list[dict[str, object]]:
        return [c.como_dict() for _, c in sorted(self.cadeiras.items())]

    @classmethod
    def de_texto(cls, texto: str) -> SecaoDasCadeiras:
        blocos = re.split(r"(?m)(?=^#\s+\S)", texto or "") or [texto or ""]
        cadeiras: dict[str, CadeiraDeclarada] = {}
        for bloco in blocos:
            nomes_por_cad, chapeus_por_cad = _parsear_bloco_persona(bloco)
            for cad_slug, nomes in nomes_por_cad.items():
                anterior = cadeiras.get(cad_slug)
                ch_merged = dict(anterior.chapeus) if anterior else {}
                for ch_s, ch_n in chapeus_por_cad.get(cad_slug, {}).items():
                    ch_merged[ch_s] = ch_n or ch_merged.get(ch_s, ())
                cadeiras[cad_slug] = CadeiraDeclarada(
                    slug=cad_slug,
                    nomes=nomes or (anterior.nomes if anterior else ()),
                    chapeus=ch_merged,
                    apelidos_chapeu=dict(anterior.apelidos_chapeu) if anterior else {},
                )
        return cls(cadeiras=cadeiras)

    @classmethod
    def de_pasta(cls, base: Path, abertura_dir: Path | None = None) -> SecaoDasCadeiras:
        pasta_personas = base / "instancias" / "persona"
        textos = [arq.read_text(encoding="utf-8") for arq in sorted(pasta_personas.glob("*.md"))]
        secao = cls.de_texto("\n\n".join(textos))
        return secao.com_abertura_dir(abertura_dir) if abertura_dir else secao

    def com_abertura_dir(self, abertura_dir: Path) -> SecaoDasCadeiras:
        raiz_ab = abertura_dir / "current" / "abertura"
        if not raiz_ab.is_dir():
            raiz_ab = abertura_dir / "abertura"
        if not raiz_ab.is_dir():
            return self
        novas = dict(self.cadeiras)
        for cad_dir in sorted(p for p in raiz_ab.iterdir() if p.is_dir()):
            atual = novas.get(cad_dir.name, CadeiraDeclarada(slug=cad_dir.name))
            chapeus = dict(atual.chapeus)
            apelidos = dict(atual.apelidos_chapeu)
            for ch_arq in sorted(cad_dir.glob("*/chapeu.md")):
                chapeus.setdefault(ch_arq.parent.name, ())
                _extrair_apelidos_chapeu(ch_arq, apelidos)
            novas[cad_dir.name] = CadeiraDeclarada(
                slug=cad_dir.name,
                nomes=atual.nomes,
                chapeus=chapeus,
                apelidos_chapeu=apelidos,
            )
        return SecaoDasCadeiras(cadeiras=novas)


@dataclass(frozen=True)
class RecusaDeNome:
    codigo: str
    mensagem: str
    cadeiras: list[dict[str, object]] = field(default_factory=list)

    def como_dict(self) -> dict[str, object]:
        return {
            "erro": self.mensagem,
            "codigo": self.codigo,
            "cadeiras": self.cadeiras,
        }


@dataclass(frozen=True)
class Resolucao:
    cadeira: str | None
    chapeu: str | None
    avisos: list[str] = field(default_factory=list)
    recusa: RecusaDeNome | None = None

    @property
    def ok(self) -> bool:
        return self.recusa is None and bool(self.cadeira)

    @property
    def erro(self) -> str | None:
        return self.recusa.mensagem if self.recusa else None

    @property
    def cadeiras(self) -> list[dict[str, object]]:
        return self.recusa.cadeiras if self.recusa else []


def raiz_casa_padrao() -> Path:
    if os.environ.get("PF_CASA_RAIZ"):
        return Path(os.environ["PF_CASA_RAIZ"])
    release = Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))
    return release / "casa"


def carregar_secao_das_cadeiras(
    base: Path | None = None, abertura_dir: Path | None = None
) -> SecaoDasCadeiras:
    fixture = os.environ.get("PF_NOMES_FIXTURE") or os.environ.get("PF_SECAO_CADEIRAS")
    if fixture:
        caminho = Path(fixture)
        for arq in caminho.parent.glob(caminho.name):
            secao = SecaoDasCadeiras.de_texto(arq.read_text(encoding="utf-8"))
            return secao.com_abertura_dir(abertura_dir) if abertura_dir else secao
    raiz = base or raiz_casa_padrao()
    return SecaoDasCadeiras.de_pasta(raiz, abertura_dir=abertura_dir)


def _resolver_cadeira(dado: str, secao: SecaoDasCadeiras) -> tuple[str | None, str | None]:
    bruto = (dado or "").strip()
    if not bruto:
        return None, None
    limpo = bruto
    for pref in ("claudinho-", "claudinha-"):
        if limpo.lower().startswith(pref):
            limpo = limpo[len(pref) :]
            break
    if limpo in secao.cadeiras:
        return limpo, None
    alvo_esp = _sem_acento_espaco(limpo)
    alvo_slug = _chave_slug(limpo)
    for slug, decl in secao.cadeiras.items():
        for nome_alt in decl.nomes:
            if alvo_esp == _sem_acento_espaco(nome_alt) or alvo_slug == _chave_slug(nome_alt):
                return slug, f"cadeira '{bruto}' resolvida para '{slug}'"
        if alvo_slug == slug:
            return slug, f"cadeira '{bruto}' resolvida para '{slug}'"
    return None, None


def _resolver_chapeu(
    cadeira: str,
    dado: str,
    decl: CadeiraDeclarada,
    secao: SecaoDasCadeiras,
) -> tuple[str | None, str | None, RecusaDeNome | None]:
    bruto = (dado or "").strip()
    alvo_slug = _chave_slug(bruto)
    alvo_esp = _sem_acento_espaco(bruto)
    if alvo_slug in decl.chapeus:
        return alvo_slug, None, None
    for ch_slug, nomes_alt in decl.chapeus.items():
        for nome_alt in nomes_alt:
            if alvo_esp == _sem_acento_espaco(nome_alt) or alvo_slug == _chave_slug(nome_alt):
                return ch_slug, f"chapéu '{bruto}' resolvido para '{ch_slug}'", None
    if alvo_slug in decl.apelidos_chapeu:
        ch_slug = decl.apelidos_chapeu[alvo_slug]
        return ch_slug, f"chapéu '{bruto}' resolvido para '{ch_slug}'", None
    casam = [c for c in decl.chapeus if alvo_slug and alvo_slug in c]
    if len(casam) == 1:
        return casam[0], f"chapéu '{bruto}' resolvido para '{casam[0]}'", None
    lista = secao.formatar_lista()
    if casam:
        msg = f"erro: chapéu '{bruto}' ambíguo na cadeira '{cadeira}' — casa com {', '.join(casam)}\n{lista}"
        return None, None, RecusaDeNome(codigo="chapeu-ambiguo", mensagem=msg, cadeiras=secao.como_lista())
    msg = f"erro: chapéu '{bruto}' fora do vocabulário da cadeira '{cadeira}' — cadeiras e chapéus válidos:\n{lista}"
    return None, None, RecusaDeNome(codigo="nome-nao-casa", mensagem=msg, cadeiras=secao.como_lista())


def resolver(
    cadeira: str,
    chapeu: str | None = None,
    secao: SecaoDasCadeiras | str | None = None,
) -> Resolucao:
    if isinstance(secao, str):
        secao_obj = SecaoDasCadeiras.de_texto(secao)
    elif secao is None:
        secao_obj = carregar_secao_das_cadeiras()
    else:
        secao_obj = secao

    avisos: list[str] = []
    cad_slug, aviso_cad = _resolver_cadeira(cadeira, secao_obj)
    if not cad_slug:
        lista = secao_obj.formatar_lista()
        msg = f"erro: cadeira '{cadeira}' fora do vocabulário — cadeiras e chapéus válidos:\n{lista}"
        return Resolucao(
            cadeira=None,
            chapeu=None,
            avisos=[],
            recusa=RecusaDeNome(codigo="nome-nao-casa", mensagem=msg, cadeiras=secao_obj.como_lista()),
        )
    if aviso_cad:
        avisos.append(aviso_cad)
    if not chapeu or not chapeu.strip():
        return Resolucao(cadeira=cad_slug, chapeu=None, avisos=avisos, recusa=None)
    ch_slug, aviso_ch, recusa_ch = _resolver_chapeu(cad_slug, chapeu, secao_obj.cadeiras[cad_slug], secao_obj)
    if recusa_ch is not None:
        return Resolucao(cadeira=cad_slug, chapeu=None, avisos=avisos, recusa=recusa_ch)
    if aviso_ch:
        avisos.append(aviso_ch)
    return Resolucao(cadeira=cad_slug, chapeu=ch_slug, avisos=avisos, recusa=None)


@dataclass(frozen=True)
class TuplaDaPrimeiraLinha:
    cadeira: str
    chapeu: str | None = None
    overrides: tuple[tuple[str, str], ...] = ()
    avisos: tuple[str, ...] = ()


def _classificar_elemento_tupla(
    elem: str,
    chapeu_atual: str | None,
    overrides: dict[str, str],
    avisos: list[str],
) -> str | None:
    if ":" not in elem:
        if _chave_slug(elem) == "cultura":
            avisos.append(_AVISO_CULTURA_FIXA)
        else:
            avisos.append(f"elemento da tupla ignorado (forma esperada classe:chave): '{elem}'")
        return chapeu_atual
    cls_bruta, chave_bruta = elem.split(":", 1)
    cls, chave = _chave_slug(cls_bruta), _chave_slug(chave_bruta)
    if cls == "cultura":
        avisos.append(_AVISO_CULTURA_FIXA)
        return chapeu_atual
    if not cls or not chave:
        avisos.append(f"elemento da tupla ignorado (forma esperada classe:chave): '{elem}'")
        return chapeu_atual
    if cls == "chapeu" and chapeu_atual is None:
        return chave
    overrides[cls] = chave
    return chapeu_atual


def extrair_tupla(turno: str) -> TuplaDaPrimeiraLinha | None:
    """Reconhece uma tupla sozinha na primeira linha do turno do dono."""
    linhas = turno.splitlines() if turno else []
    if not linhas:
        return None
    m = _RE_TUPLA.fullmatch(linhas[0].strip())
    if not m:
        return None
    brutos = [item.strip() for item in m.group(1).split(",")]
    if not brutos or any(not item for item in brutos):
        return None
    cadeira = brutos[0]
    chapeu: str | None = None
    resto_inicio = 1
    if len(brutos) >= _INDICE_CHAPEU_POSICIONAL and ":" not in brutos[1] and _chave_slug(brutos[1]) != "cultura":
        chapeu = brutos[1]
        resto_inicio = _INDICE_CHAPEU_POSICIONAL
    overrides: dict[str, str] = {}
    avisos: list[str] = []
    for elem in brutos[resto_inicio:]:
        chapeu = _classificar_elemento_tupla(elem, chapeu, overrides, avisos)
    return TuplaDaPrimeiraLinha(
        cadeira=cadeira,
        chapeu=chapeu,
        overrides=tuple(overrides.items()),
        avisos=tuple(avisos),
    )
