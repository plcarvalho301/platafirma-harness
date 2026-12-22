"""nomes_casa.py — leitura das fichas de cadeira, personas sentadas e tupla do turno (#4515, #4637).

Resolve cadeiras e chapéus a partir de `instancias/cadeira/*.md` (seções Gerências e Nomes),
enriquecidos pelo leitor único (ligações `requer`, `senta-em` e `domina`) e pela seção
`Competências` da persona sentada em cada cadeira. Nunca lê Gerências nem Nomes do texto
da persona.
"""
from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_PRAZO_LEITOR_MS = 3_000
_INDENT_CAMPO_YAML = 2
_INDENT_LIGACAO_YAML = 4
_RE_SECAO_H2 = re.compile(r"^##\s+(.+?)\s*$")
_RE_GERENCIA_TRACO = re.compile(r"^(?:-\s+)?(?:\*\*)?([a-z0-9]+(?:-[a-z0-9]+)*)(?:\*\*)?\s+[—\-–]")
_RE_GERENCIA_MOLDE = re.compile(r"^(?:-\s+)?(?:\*\*)?([a-z0-9]+(?:-[a-z0-9]+)*)(?:\*\*)?\s*:")
_RE_NOME_CADEIRA = re.compile(
    r"^-\s+cadeira\s+(?:\*\*)?([a-z0-9]+(?:-[a-z0-9]+)*)(?:\*\*)?\s*:\s*(.+?)\s*$",
    re.IGNORECASE,
)
_RE_NOME_CHAPEU = re.compile(
    r"^-\s+chap[eé]u\s+(?:\*\*)?([a-z0-9]+(?:-[a-z0-9]+)*)(?:\*\*)?\s*:\s*(.+?)\s*$",
    re.IGNORECASE,
)
_RE_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_RE_TUPLA = re.compile(r"^\(([^()]+)\)$")
_AVISO_CULTURA_FIXA = "cultura é fixa e não se troca nem se tira pela tupla: servindo cultura:da-casa"
_INDICE_CHAPEU_POSICIONAL = 2


def _sem_acento_espaco(texto: str) -> str:
    nfd = unicodedata.normalize("NFD", texto or "")
    limpo = "".join(c for c in nfd if unicodedata.category(c) != "Mn").casefold().strip()
    return re.sub(r"\s+", " ", limpo)


def _chave_slug(texto: str) -> str:
    return re.sub(r"[\s_]+", "-", _sem_acento_espaco(texto))


def _primeira_linha(texto: str) -> str:
    for linha in (texto or "").splitlines():
        s = linha.strip()
        if s:
            return s
    return "sem detalhe"


def _extrair_nomes(bruto: str) -> tuple[str, ...]:
    itens: list[str] = []
    for pedaco in (bruto or "").split(","):
        nome = pedaco.strip()
        if nome and _sem_acento_espaco(nome) != "nenhum":
            itens.append(nome)
    return tuple(itens)


def _slug_de_chave(valor: str, classe: str) -> str:
    return (valor or "").strip().removeprefix(f"{classe}:")


def _lista_valores_ligacao(bruto: Any) -> list[str]:
    if isinstance(bruto, str):
        s = bruto.strip()
        return [s] if s else []
    if isinstance(bruto, Mapping):
        alvo = str(bruto.get("alvo") or bruto.get("chave") or "").strip()
        return [alvo] if alvo else []
    if isinstance(bruto, (list, tuple)):
        saida: list[str] = []
        for v in bruto:
            saida.extend(_lista_valores_ligacao(v))
        return saida
    return []


def _slug_alvo_classe(valor: str, classe_alvo: str) -> str:
    s = (valor or "").strip()
    if ":" not in s:
        return s
    prefixo, _, resto = s.partition(":")
    return resto.strip() if prefixo == classe_alvo else ""


def _alvos_ligacao(ficha: Mapping[str, Any], tipo: str, *, classe_alvo: str) -> list[str]:
    ligs = ficha.get("ligacoes")
    if not isinstance(ligs, Mapping):
        return []
    origem = ligs.get("saida") if isinstance(ligs.get("saida"), Mapping) else ligs
    vistos: list[str] = []
    for item in _lista_valores_ligacao(origem.get(tipo)):
        slug = _slug_alvo_classe(item, classe_alvo)
        if slug and slug not in vistos:
            vistos.append(slug)
    return vistos


def _alvos_ligacao_chegada(ficha: Mapping[str, Any], tipo: str, *, classe_alvo: str) -> list[str]:
    ligs = ficha.get("ligacoes")
    if not isinstance(ligs, Mapping):
        return []
    chegada = ligs.get("chegada")
    if not isinstance(chegada, Mapping):
        return []
    vistos: list[str] = []
    for item in _lista_valores_ligacao(chegada.get(tipo)):
        slug = _slug_alvo_classe(item, classe_alvo)
        if slug and slug not in vistos:
            vistos.append(slug)
    return vistos


@dataclass
class _EstadoYaml:
    fichas: list[dict[str, Any]] = field(default_factory=list)
    atual: dict[str, Any] | None = None
    bloco: str = ""
    lig_atual: str = ""


def _aplicar_linha_ligacao_yaml(s: str, est: _EstadoYaml) -> None:
    if est.atual is None:
        return
    ligs = est.atual.setdefault("ligacoes", {})
    if s.startswith("- ") and est.lig_atual:
        val = s[2:].strip().strip("\"'")
        if val:
            ligs.setdefault(est.lig_atual, []).append(val)
    elif ":" in s:
        k, v = (p.strip() for p in s.split(":", 1))
        est.lig_atual = k
        ligs[k] = v.strip("\"'") if v else []


def _aplicar_linha_yaml(bruta: str, est: _EstadoYaml) -> None:
    indent = len(bruta) - len(bruta.lstrip(" "))
    s = bruta.strip()
    if indent == 0 and s.startswith("- "):
        est.atual = {}
        est.fichas.append(est.atual)
        est.bloco, est.lig_atual = "", ""
        resto = s[2:].strip()
        if ":" in resto:
            k, v = (p.strip() for p in resto.split(":", 1))
            est.atual[k] = v.strip("\"'")
        return
    if est.atual is None:
        return
    if indent == _INDENT_CAMPO_YAML and s.endswith(":"):
        est.bloco = s[:-1].strip()
        est.lig_atual = ""
        est.atual.setdefault(est.bloco, {})
    elif indent == _INDENT_CAMPO_YAML and ":" in s:
        k, v = (p.strip() for p in s.split(":", 1))
        est.atual[k] = v.strip("\"'")
        est.bloco, est.lig_atual = "", ""
    elif est.bloco == "ligacoes" and indent >= _INDENT_LIGACAO_YAML:
        _aplicar_linha_ligacao_yaml(s, est)


def _parsear_yaml_fichas_stdlib(yaml_txt: str) -> list[dict[str, Any]]:
    est = _EstadoYaml()
    for bruta in (yaml_txt or "").splitlines():
        if bruta.strip() and not bruta.lstrip().startswith("#"):
            _aplicar_linha_yaml(bruta, est)
    return est.fichas


def _parsear_yaml_fichas(yaml_txt: str) -> tuple[list[dict[str, Any]], str | None]:
    if not (yaml_txt or "").strip():
        return [], None
    try:
        import yaml
    except ImportError:
        return _parsear_yaml_fichas_stdlib(yaml_txt), None
    try:
        carregado = yaml.safe_load(yaml_txt) or []
    except yaml.YAMLError as exc:
        return [], _primeira_linha(str(exc))
    if isinstance(carregado, Mapping):
        carregado = carregado.get("fichas") or carregado.get("classes") or []
    if not isinstance(carregado, list):
        return [], "lote de fichas fora do formato de lista"
    return [dict(item) for item in carregado if isinstance(item, Mapping)], None


def _abrir_cliente_leitor() -> Any:
    from .leitor import ClienteLeitor

    return ClienteLeitor()


def _contexto_leitor() -> Any:
    from .leitor import ContextoChamada

    return ContextoChamada(
        sujeito=(os.environ.get("PF_CADEIRA") or os.environ.get("PF_SUJEITO") or "expediente").strip(),
        sessao_id=(os.environ.get("PF_SESSAO") or os.environ.get("PF_SESSAO_ID") or "").strip() or None,
        ordem_id=(os.environ.get("PF_ORDEM_ID") or "").strip() or None,
        verbo="busca",
        origem_autenticada="nomes-casa",
        origem_declarada="nomes-casa",
        prazo_ms=_PRAZO_LEITOR_MS,
    )


def _ler_fichas_classe(leitor: Any, classe: str) -> tuple[list[dict[str, Any]], str | None]:
    from .leitor import ErroClienteLeitor

    ctx = _contexto_leitor()
    try:
        if hasattr(leitor, "ler_fichas_da_classe"):
            resp = leitor.ler_fichas_da_classe(ctx, classe)
        else:
            resp = leitor.enviar_pedido(ctx, "ler_fichas_da_classe", {"classe": classe})
    except ErroClienteLeitor as exc:
        detalhe = exc.recusa.cura or exc.recusa.codigo or str(exc)
        return [], _primeira_linha(detalhe)
    except OSError as exc:
        return [], _primeira_linha(str(exc))

    if not isinstance(resp, Mapping):
        return [], "resposta ilegível"
    if resp.get("ok") is False:
        rec = resp.get("recusa") if isinstance(resp.get("recusa"), Mapping) else {}
        detalhe = str(rec.get("cura") or rec.get("codigo") or "recusa")
        return [], _primeira_linha(detalhe)

    corpo = resp.get("resultado") if isinstance(resp.get("resultado"), Mapping) else resp
    return _parsear_yaml_fichas(str(corpo.get("yaml") or ""))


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


def _slug_gerencia(linha: str, *, na_secao_gerencias: bool) -> str | None:
    m_traco = _RE_GERENCIA_TRACO.match(linha)
    if m_traco:
        return m_traco.group(1)
    if na_secao_gerencias:
        m_molde = _RE_GERENCIA_MOLDE.match(linha)
        if m_molde:
            return m_molde.group(1)
    return None


def _classificar_secao(titulo: str) -> str:
    norm = _sem_acento_espaco(titulo)
    if norm == "gerencias":
        return "gerencias"
    if norm == "nomes":
        return "nomes"
    return "outra"


@dataclass
class _EstadoBlocoCadeira:
    cadeira_atual: str | None = None
    secao: str | None = None
    gerencias_bloco: list[str] = field(default_factory=list)
    nomes_por_cad: dict[str, tuple[str, ...]] = field(default_factory=dict)
    chapeus_por_cad: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)


def _registrar_linha_cadeira(s: str, est: _EstadoBlocoCadeira) -> None:
    if est.secao in ("gerencias", None):
        ch_slug = _slug_gerencia(s, na_secao_gerencias=(est.secao == "gerencias"))
        if ch_slug:
            if est.cadeira_atual:
                est.chapeus_por_cad.setdefault(est.cadeira_atual, {}).setdefault(ch_slug, ())
            else:
                est.gerencias_bloco.append(ch_slug)
            return
    if est.secao in ("nomes", None):
        m_cad = _RE_NOME_CADEIRA.match(s)
        if m_cad:
            nova_cad = m_cad.group(1)
            est.nomes_por_cad[nova_cad] = _extrair_nomes(m_cad.group(2))
            mapa_ch = est.chapeus_por_cad.setdefault(nova_cad, {})
            for g in est.gerencias_bloco:
                mapa_ch.setdefault(g, ())
            est.gerencias_bloco.clear()
            est.cadeira_atual = nova_cad
            return
        m_ch = _RE_NOME_CHAPEU.match(s)
        if m_ch and est.cadeira_atual:
            est.chapeus_por_cad.setdefault(est.cadeira_atual, {})[m_ch.group(1)] = _extrair_nomes(m_ch.group(2))


def _parsear_bloco_cadeira(
    bloco: str, *, slug_padrao: str | None = None
) -> tuple[dict[str, tuple[str, ...]], dict[str, dict[str, tuple[str, ...]]]]:
    est = _EstadoBlocoCadeira(cadeira_atual=slug_padrao)
    if slug_padrao:
        est.nomes_por_cad.setdefault(slug_padrao, ())
        est.chapeus_por_cad.setdefault(slug_padrao, {})
    for linha in bloco.splitlines():
        s = linha.strip()
        if not s:
            continue
        m_sec = _RE_SECAO_H2.match(s)
        if m_sec:
            est.secao = _classificar_secao(m_sec.group(1))
            continue
        _registrar_linha_cadeira(s, est)
    if slug_padrao and est.gerencias_bloco:
        mapa_ch = est.chapeus_por_cad.setdefault(slug_padrao, {})
        for g in est.gerencias_bloco:
            mapa_ch.setdefault(g, ())
    return est.nomes_por_cad, est.chapeus_por_cad


def _extrair_competencias_persona(texto: str) -> tuple[str, ...]:
    em_comp = False
    achados: list[str] = []
    for linha in (texto or "").splitlines():
        s = linha.strip()
        if not s:
            continue
        m_sec = _RE_SECAO_H2.match(s)
        if m_sec:
            em_comp = _sem_acento_espaco(m_sec.group(1)) == "competencias"
            continue
        if not em_comp:
            continue
        cand = re.sub(r"^[-*]\s+", "", s).strip()
        cand = re.split(r"[\s—\-–:(]+", cand, maxsplit=1)[0].strip("*` ")
        cand = _slug_de_chave(cand, "chapeu")
        if cand and cand != "nenhum" and _RE_SLUG.match(cand) and cand not in achados:
            achados.append(cand)
    return tuple(achados)


def _ler_competencias_arquivo(base: Path, persona_slug: str, avisos: list[str]) -> tuple[str, ...]:
    arq = base / "instancias" / "persona" / f"{persona_slug}.md"
    try:
        texto = arq.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ()
    except (OSError, UnicodeDecodeError) as exc:
        avisos.append(f"arquivo de persona ilegível ({arq.name}): {_primeira_linha(str(exc))}")
        return ()
    return _extrair_competencias_persona(texto)


def _acrescentar_chapeus_cadeira(
    cadeiras: dict[str, CadeiraDeclarada], cad_slug: str, novos: list[str] | tuple[str, ...]
) -> None:
    if not novos or cad_slug not in cadeiras:
        return
    decl = cadeiras[cad_slug]
    chapeus = dict(decl.chapeus)
    for ch_slug in novos:
        chapeus.setdefault(ch_slug, ())
    cadeiras[cad_slug] = CadeiraDeclarada(
        slug=decl.slug, nomes=decl.nomes, chapeus=chapeus, apelidos_chapeu=dict(decl.apelidos_chapeu)
    )


def _aplicar_fichas_cadeira(
    fichas_cad: list[dict[str, Any]], cadeiras: dict[str, CadeiraDeclarada]
) -> dict[str, str]:
    chegada_persona: dict[str, str] = {}
    for ficha in fichas_cad:
        cad_slug = _slug_de_chave(str(ficha.get("chave") or ""), "cadeira")
        if cad_slug not in cadeiras:
            continue
        _acrescentar_chapeus_cadeira(cadeiras, cad_slug, _alvos_ligacao(ficha, "requer", classe_alvo="chapeu"))
        sentadas = _alvos_ligacao_chegada(ficha, "senta-em", classe_alvo="persona")
        if sentadas:
            chegada_persona[cad_slug] = sentadas[0]
    return chegada_persona


def _mapear_personas_sentadas(
    fichas_per: list[dict[str, Any]],
    cadeiras: Mapping[str, CadeiraDeclarada],
    chegada_persona: Mapping[str, str],
) -> dict[str, tuple[str, list[str]]]:
    persona_por_cadeira: dict[str, tuple[str, list[str]]] = {}
    for ficha in fichas_per:
        alvos_cad = _alvos_ligacao(ficha, "senta-em", classe_alvo="cadeira")
        if not alvos_cad:
            continue
        cad_slug = alvos_cad[0]
        if cad_slug not in cadeiras or cad_slug in persona_por_cadeira:
            continue
        per_slug = _slug_de_chave(str(ficha.get("chave") or ""), "persona")
        dominados = _alvos_ligacao(ficha, "domina", classe_alvo="chapeu")
        persona_por_cadeira[cad_slug] = (per_slug, dominados)
    for cad_slug, per_slug in chegada_persona.items():
        if cad_slug in cadeiras and cad_slug not in persona_por_cadeira:
            persona_por_cadeira[cad_slug] = (per_slug, [])
    return persona_por_cadeira


def _enriquecer_com_fichas_leitor(
    base: Path,
    cadeiras: dict[str, CadeiraDeclarada],
    avisos: list[str],
) -> None:
    leitor = _abrir_cliente_leitor()
    fichas_cad, erro_cad = _ler_fichas_classe(leitor, "cadeira")
    if erro_cad is not None:
        avisos.append(f"leitor único indisponível: {erro_cad}")
        return
    chegada_persona = _aplicar_fichas_cadeira(fichas_cad, cadeiras)

    fichas_per, erro_per = _ler_fichas_classe(leitor, "persona")
    if erro_per is not None:
        avisos.append(f"leitor único indisponível: {erro_per}")
        return

    persona_por_cadeira = _mapear_personas_sentadas(fichas_per, cadeiras, chegada_persona)
    for cad_slug, (per_slug, dominados) in persona_por_cadeira.items():
        _acrescentar_chapeus_cadeira(cadeiras, cad_slug, dominados)
        _acrescentar_chapeus_cadeira(cadeiras, cad_slug, _ler_competencias_arquivo(base, per_slug, avisos))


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


def _mesclar_cadeiras(
    destino: dict[str, CadeiraDeclarada],
    nomes_por_cad: Mapping[str, tuple[str, ...]],
    chapeus_por_cad: Mapping[str, Mapping[str, tuple[str, ...]]],
) -> None:
    for cad_slug, nomes in nomes_por_cad.items():
        anterior = destino.get(cad_slug)
        ch_merged = dict(anterior.chapeus) if anterior else {}
        for ch_s, ch_n in chapeus_por_cad.get(cad_slug, {}).items():
            ch_merged[ch_s] = ch_n or ch_merged.get(ch_s, ())
        destino[cad_slug] = CadeiraDeclarada(
            slug=cad_slug,
            nomes=nomes or (anterior.nomes if anterior else ()),
            chapeus=ch_merged,
            apelidos_chapeu=dict(anterior.apelidos_chapeu) if anterior else {},
        )


@dataclass(frozen=True)
class SecaoDasCadeiras:
    cadeiras: dict[str, CadeiraDeclarada] = field(default_factory=dict)
    avisos: tuple[str, ...] = ()

    def formatar_lista(self) -> str:
        return "\n".join(c.formatar_linha() for _, c in sorted(self.cadeiras.items()))

    def como_lista(self) -> list[dict[str, object]]:
        return [c.como_dict() for _, c in sorted(self.cadeiras.items())]

    @classmethod
    def de_texto(cls, texto: str) -> SecaoDasCadeiras:
        blocos = re.split(r"(?m)(?=^#\s+\S)", texto or "") or [texto or ""]
        cadeiras: dict[str, CadeiraDeclarada] = {}
        for bloco in blocos:
            nomes_por_cad, chapeus_por_cad = _parsear_bloco_cadeira(bloco)
            _mesclar_cadeiras(cadeiras, nomes_por_cad, chapeus_por_cad)
        return cls(cadeiras=cadeiras)

    @classmethod
    def de_pasta(cls, base: Path, abertura_dir: Path | None = None) -> SecaoDasCadeiras:
        pasta_cadeiras = base / "instancias" / "cadeira"
        if not pasta_cadeiras.is_dir():
            vazia = cls()
            return vazia.com_abertura_dir(abertura_dir) if abertura_dir else vazia
        cadeiras: dict[str, CadeiraDeclarada] = {}
        avisos: list[str] = []
        for arq in sorted(pasta_cadeiras.glob("*.md")):
            try:
                texto = arq.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                avisos.append(f"arquivo de cadeira ilegível ({arq.name}): {_primeira_linha(str(exc))}")
                continue
            nomes_por_cad, chapeus_por_cad = _parsear_bloco_cadeira(texto, slug_padrao=arq.stem)
            _mesclar_cadeiras(cadeiras, nomes_por_cad, chapeus_por_cad)
        if cadeiras:
            _enriquecer_com_fichas_leitor(base, cadeiras, avisos)
        secao = cls(cadeiras=cadeiras, avisos=tuple(avisos))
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
        return SecaoDasCadeiras(cadeiras=novas, avisos=self.avisos)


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
