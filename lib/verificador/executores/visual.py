"""visual — executor sob demanda de conferência visual de figuras e diagramas HTML (card #4899).

Carrega `playwright.sync_api` exclusivamente dentro da função de execução para que os demais
fluxos do verificador (ontologia, prosa, card, código e produção) nunca herdem essa dependência
nem custo de arranque.
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from diagrama.molde import ErroMolde, eh_html_completo, montar_html_com_envelope
from cliente_io.recusa import Recusa

from ..emissao import compor_retrato_colhido, resolver_versao_servico_real
from ..tipos import (
    REGUA_CONFERIR_TELAS_BANCADA,
    REGUAS_VISUAL_TELAS,
    AlvoColhido,
    AlvoVerificado,
    AmbienteVerificacao,
    Apontamento,
    ErroVerificacaoParcial,
    NaoJulgado,
    PacoteVisualColhido,
    QuesitoResolvido,
    RecorteVisual,
    ReguaCasada,
    ReguaFicha,
    ResultadoJulgamento,
    VereditoItem,
)
from .visual_suporte import trava_vaga_visual

_REGRA_VISUAL = "ato:verificar §Contra que régua e como ocorre o casamento?"
_SERVICO_VISUAL_PADRAO = "servico:harness:visual"

LARGURA_MESA = 1440
LARGURA_CELULAR = 390
ALTURA_VIEWPORT = 900
ESCALA_MESA = 2
ESCALA_CELULAR = 3
TIMEOUT_DESENHO_MS = 5000
_MIN_PRAZO_S = 1.0
_MIN_TIMEOUT_MS = 100
_COR_HEX_EXEMPLO_JANELA = 40

# Fallback das tintas que dizem estado (semáforo e aviso) em tokens.css (claro e escuro):
# usado apenas quando platafirma-ui/src/tokens.css não é encontrado no disco.
SEMAFORO_FALLBACK = frozenset(
    {
        "#fadfd4",
        "#efc6b6",
        "#8f3312",
        "#fbeccb",
        "#ead5a6",
        "#6f4c00",
        "#f9d9de",
        "#eab9c1",
        "#8a1024",
        "#dc2626",
        "#fef2f2",
        "#d97706",
        "#fffbeb",
        "#16a34a",
        "#f0fdf4",
        "#4b281e",
        "#794636",
        "#ffbea9",
        "#422f0e",
        "#6c501f",
        "#f0cb91",
        "#4b2727",
        "#7a4344",
        "#ffbbba",
        "#450a0a",
        "#451a03",
        "#052e16",
    }
)

_PREFIXOS_SEMAFORO = (
    "--platafirma-rust-",
    "--platafirma-dark-rust-",
    "--platafirma-amber-",
    "--platafirma-dark-amber-",
    "--platafirma-crimson-",
    "--platafirma-dark-crimson-",
    "--platafirma-estado-",
)

_RE_COMENTARIO_CSS = re.compile(r"/\*[\s\S]*?\*/")
_RE_TOKEN_DECL = re.compile(r"(--platafirma-[a-z0-9-]+)\s*:\s*([^;]+);")
_RE_HEX_COR = re.compile(r"#[0-9a-fA-F]{6}\b")
_RE_BLOCO_ROOT = re.compile(r":root\s*\{([^}]*)\}", flags=re.DOTALL)
_RE_COR_CRUA = re.compile(r"(#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\()")
_RE_DEP_EXTERNA = re.compile(r"(https?://|@import|<link\b|\bsrc=\"(?!data:))")
_RE_TOKEN_DEFINIDO = re.compile(r"(--[\w-]+)\s*:")
_RE_TOKEN_USADO = re.compile(r"var\((--[\w-]+)")
_RE_SLUG_ARQUIVO = re.compile(r"[^a-zA-Z0-9._-]+")
_RE_NUMEROS_VERSAO = re.compile(r"(\d+)")

_CURA_POR_REGRA: dict[str, str] = {
    "cor-fora-do-token": "substitua a cor crua por um token de `platafirma-ui/src/tokens.css` copiado para `:root`",
    "depende-de-fora": "remova a referência externa e mantenha o HTML totalmente autônomo",
    "token-ausente": "copie a declaração do token de `platafirma-ui/src/tokens.css` para o bloco `:root`",
    "sem-tokens": "copie os tokens `--platafirma-*` de `platafirma-ui/src/tokens.css` para `:root`",
    "token-inexistente": "troque o token por um nome existente em `platafirma-ui/src/tokens.css`",
    "token-divergente": "alinhe o valor do token em `:root` exatamente ao declarado em `platafirma-ui/src/tokens.css`",
    "texto-cortado": "amplie a caixa ou reduza o texto para caber sem corte",
    "caixa-sobre-caixa": "ajuste `grid-column`, `grid-row` ou espaçamento para eliminar sobreposição",
    "secao-inexistente": "aponte `data-secao` para um id de `.secao` existente no documento",
    "caixa-fora-da-secao": "reposicione a caixa dentro dos limites da sua `.secao`",
    "letra-pequena": "mantenha todo texto visível da figura com no mínimo 14px",
    "seta-torta": "ajuste saída, chegada ou `via` para que todo trecho da seta corra em ângulo reto",
    "seta-curta": "aumente o trecho final da seta para acomodar a ponta com folga",
    "seta-atravessa": "mude o corredor `via` ou os pontos `sai_em`/`chega_em` para contornar obstáculos",
    "setas-no-mesmo-trilho": "separe os corredores ou pontos de entrada/saída para que as setas não se fundam",
    "setas-se-cruzam": "reordene níveis ou corredores para reduzir cruzamentos entre setas",
    "rotulo-longe": "aproxime o rótulo da seta correspondente",
    "rotulo-sobre": "reposicione o rótulo fora de caixas, cabeçalhos e notas",
    "rotulo-riscado": "desloque o rótulo para que a própria seta não passe por cima do texto",
    "rotulo-sobre-seta": "reposicione o rótulo ou a seta vizinha para evitar sobreposição",
    "rotulo-sobre-rotulo": "separe os rótulos de setas próximas para garantir leitura limpa",
    "contraste": "use tokens de texto e fundo que atinjam contraste mínimo de 4,5:1 (WCAG 1.4.3)",
    "contraste-nao-textual": "use tokens de borda e traço que atinjam contraste mínimo de 3:1 (WCAG 1.4.11)",
    "cor-de-estado": "troque a cor de estado/semáforo por uma família do catálogo (`family-1..8`)",
    "nao-cabe-na-mesa": "reorganize colunas ou larguras para a figura caber sem rolagem horizontal a 1440px",
    "celular-encolhe": "permita rolagem horizontal em `.figura` a 390px sem encolher a tipografia",
    "ligacoes-sem-alternativa": "mantenha `[data-alternativa-ligacoes] li` ou `#lista-ligacoes li` em sincronia com `#ligacoes`",
    "setas-nao-desenhadas": "corrija o script inline de desenho para concluir e marcar `data-desenhado='1'` no prazo",
}

MEDIR = r"""
() => {
  const out = [];
  const add = (nivel, regra, onde, detalhe) => out.push({nivel, regra, onde, detalhe});
  const palco = document.querySelector('.palco') || document.body;
  const P = palco.getBoundingClientRect();
  const R = el => { const r = el.getBoundingClientRect(); return {x: r.left - P.left, y: r.top - P.top, r: r.right - P.left, b: r.bottom - P.top}; };
  const nome = el => el.id || (el.textContent || '').trim().slice(0, 40);
  const cruza = (a, b, f = 0) => a.x + f < b.r && b.x + f < a.r && a.y + f < b.b && b.y + f < a.b;
  const dentro = (a, b, f = 0.5) => a.x >= b.x - f && a.y >= b.y - f && a.r <= b.r + f && a.b <= b.b + f;

  const caixas = [...document.querySelectorAll('.caixa')];
  const textos = [...document.querySelectorAll('.cabeca, .nota')];
  const obstaculos = [...caixas, ...textos];

  // 1. texto cortado
  for (const el of [...caixas, ...textos, document.querySelector('.titulo')].filter(Boolean)) {
    if (el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1)
      add('erro', 'texto-cortado', nome(el), `${el.scrollWidth}x${el.scrollHeight} em ${el.clientWidth}x${el.clientHeight}`);
  }
  // 2. caixa sobre caixa, caixa sobre texto
  for (let i = 0; i < obstaculos.length; i++) for (let j = i + 1; j < obstaculos.length; j++) {
    const a = obstaculos[i], b = obstaculos[j];
    if (a.contains(b) || b.contains(a)) continue;
    if (cruza(R(a), R(b), 1)) add('erro', 'caixa-sobre-caixa', nome(a), nome(b));
  }
  // 3. caixa fora da sua seção
  for (const el of [...caixas, ...document.querySelectorAll('[data-secao]')]) {
    const s = document.getElementById(el.dataset.secao || '');
    if (!el.dataset.secao) continue;
    if (!s) { add('erro', 'secao-inexistente', nome(el), el.dataset.secao); continue; }
    if (!dentro(R(el), R(s))) add('erro', 'caixa-fora-da-secao', nome(el), s.id);
  }
  // 4. letra abaixo do piso de figura (14 px)
  const andar = document.createTreeWalker(document.querySelector('.figura') || document.body, NodeFilter.SHOW_TEXT);
  const vistos = new Set();
  while (andar.nextNode()) {
    const el = andar.currentNode.parentElement;
    if (!el || vistos.has(el) || !andar.currentNode.textContent.trim()) continue;
    if (el.closest('script,style,defs,.sr-only')) continue;
    vistos.add(el);
    const t = parseFloat(getComputedStyle(el).fontSize);
    if (t < 13.99) add('erro', 'letra-pequena', nome(el), `${t}px`);
  }
  // 5. setas: em ângulo reto, sem atravessar caixa nem texto, sem cruzar outra à toa
  const setas = [...document.querySelectorAll('svg.setas path[data-seta]')];
  const segs = setas.map(p => {
    const nums = (p.getAttribute('d').match(/-?[\d.]+/g) || []).map(Number);
    const pts = []; for (let i = 0; i + 1 < nums.length; i += 2) pts.push({x: nums[i], y: nums[i + 1]});
    const s = []; for (let i = 1; i < pts.length; i++) s.push([pts[i - 1], pts[i]]);
    return {p, s, nome: `${p.dataset.de}→${p.dataset.para}`};
  });
  const segRet = ([a, b], f = 0) => ({x: Math.min(a.x, b.x) - f, y: Math.min(a.y, b.y) - f, r: Math.max(a.x, b.x) + f, b: Math.max(a.y, b.y) + f});
  for (const {s, nome: n} of segs) {
    s.forEach(([a, b], i) => {
      if (Math.abs(a.x - b.x) > 0.6 && Math.abs(a.y - b.y) > 0.6) add('erro', 'seta-torta', n, `trecho ${i + 1}`);
      const comp = Math.abs(a.x - b.x) + Math.abs(a.y - b.y);
      if (i === s.length - 1 && comp < 14) add('aviso', 'seta-curta', n, `${comp.toFixed(0)}px até a ponta`);
      for (const o of obstaculos) {
        const k = R(o); const miolo = {x: k.x + 1.5, y: k.y + 1.5, r: k.r - 1.5, b: k.b - 1.5};
        if (cruza(segRet([a, b]), miolo)) add('erro', 'seta-atravessa', n, nome(o));
      }
    });
  }
  // setas de donos diferentes correndo no mesmo trilho viram uma linha só
  for (let i = 0; i < segs.length; i++) for (let j = i + 1; j < segs.length; j++) {
    for (const [a1, b1] of segs[i].s) for (const [a2, b2] of segs[j].s) {
      const h1 = Math.abs(a1.y - b1.y) < 0.6, h2 = Math.abs(a2.y - b2.y) < 0.6;
      if (h1 !== h2) continue;
      const mesmo = h1 ? Math.abs(a1.y - a2.y) < 3 : Math.abs(a1.x - a2.x) < 3;
      if (!mesmo) continue;
      const [p1, q1] = h1 ? [Math.min(a1.x, b1.x), Math.max(a1.x, b1.x)] : [Math.min(a1.y, b1.y), Math.max(a1.y, b1.y)];
      const [p2, q2] = h1 ? [Math.min(a2.x, b2.x), Math.max(a2.x, b2.x)] : [Math.min(a2.y, b2.y), Math.max(a2.y, b2.y)];
      const comum = Math.min(q1, q2) - Math.max(p1, p2);
      if (comum > 2) add('erro', 'setas-no-mesmo-trilho', segs[i].nome, `${segs[j].nome} (${comum.toFixed(0)}px juntas)`);
    }
  }
  for (let i = 0; i < segs.length; i++) for (let j = i + 1; j < segs.length; j++) {
    for (const s1 of segs[i].s) for (const s2 of segs[j].s) {
      const h1 = Math.abs(s1[0].y - s1[1].y) < 0.6, h2 = Math.abs(s2[0].y - s2[1].y) < 0.6;
      if (h1 === h2) continue;
      const [H, V] = h1 ? [s1, s2] : [s2, s1];
      const x = V[0].x, y = H[0].y;
      const noH = x > Math.min(H[0].x, H[1].x) + 1 && x < Math.max(H[0].x, H[1].x) - 1;
      const noV = y > Math.min(V[0].y, V[1].y) + 1 && y < Math.max(V[0].y, V[1].y) - 1;
      if (noH && noV) add('aviso', 'setas-se-cruzam', segs[i].nome, segs[j].nome);
    }
  }
  // 6. rótulo: perto da sua seta, sem cobrir caixa, texto, outra seta ou outro rótulo
  const rotulos = [...document.querySelectorAll('svg.setas text.rotulo')];
  rotulos.forEach((t, i) => {
    const k = R(t); const dono = segs.find(g => g.p.dataset.seta === t.dataset.seta);
    const n = `rótulo «${t.textContent.slice(0, 30)}»`;
    if (dono) {
      const d = Math.min(...dono.s.map(sg => { const q = segRet(sg);
        const dx = Math.max(q.x - k.r, k.x - q.r, 0), dy = Math.max(q.y - k.b, k.y - q.b, 0); return Math.hypot(dx, dy); }));
      if (d > 24) add('erro', 'rotulo-longe', n, `${d.toFixed(0)}px da seta`);
    }
    for (const o of obstaculos) if (cruza(k, R(o), 0.5)) add('erro', 'rotulo-sobre', n, nome(o));
    if (dono) for (const sg of dono.s) if (cruza(k, segRet(sg), 0.5)) add('erro', 'rotulo-riscado', n, 'a própria seta passa por cima');
    for (const g of segs) if (g !== dono) for (const sg of g.s) if (cruza(k, segRet(sg, 0.5))) add('erro', 'rotulo-sobre-seta', n, g.nome);
    rotulos.slice(i + 1).forEach(u => { if (cruza(k, R(u))) add('erro', 'rotulo-sobre-rotulo', n, u.textContent.slice(0, 30)); });
  });
  // 7. contraste do texto (>= 4,5:1, WCAG 1.4.3) e contraste não-textual (>= 3:1, WCAG 1.4.11)
  // Fórmula de luminância relativa sRGB da WCAG 2.2 (limiar 0.04045).
  const rgb = c => {
    if (!c) return null;
    const m = c.match(/[\d.]+/g);
    return m && m.length >= 3 ? m.slice(0, 4).map(Number) : null;
  };
  const compor = (fg, bg) => {
    const a = fg[3] === undefined ? 1 : fg[3];
    if (a >= 0.999 || !bg) return fg.slice(0, 3);
    return [0, 1, 2].map(i => fg[i] * a + bg[i] * (1 - a));
  };
  const lum = ([r, g, b]) => {
    const f = v => { v /= 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  };
  const razaoContraste = (c1, c2) => {
    const [a, b] = [lum(c1), lum(c2)].sort((p, q) => q - p);
    return (a + 0.05) / (b + 0.05);
  };
  const fundoEm = (x, y, ignorar) => {
    for (const el of document.elementsFromPoint(x, y)) {
      if (ignorar && (el === ignorar || ignorar.contains(el))) continue;
      if (el.closest('svg')) continue;
      const c = rgb(getComputedStyle(el).backgroundColor);
      if (c && (c[3] === undefined || c[3] > 0.5)) return c;
    }
    return rgb(getComputedStyle(document.body).backgroundColor);
  };
  for (const el of [...vistos, ...rotulos]) {
    if (el.closest('script,style,defs,.sr-only')) continue;
    const r = el.getBoundingClientRect(); if (!r.width) continue;
    const st = getComputedStyle(el);
    const cor = rgb(el.tagName === 'text' ? st.fill : st.color);
    const fundo = fundoEm(r.left + 2, r.top + r.height / 2, el);
    if (!cor || !fundo) continue;
    const razao = razaoContraste(compor(cor, fundo), fundo);
    if (razao < 4.5) add('erro', 'contraste', nome(el), `${razao.toFixed(2)}:1`);
  }
  // 7b. contraste não-textual (>= 3:1, WCAG 1.4.11): bordas de caixa e traços de setas
  for (const el of caixas) {
    const r = el.getBoundingClientRect(); if (!r.width || !r.height) continue;
    const ehDecisao = el.classList.contains('decisao');
    const st = getComputedStyle(el);
    const corBorda = ehDecisao ? rgb(getComputedStyle(el, '::before').backgroundColor) : rgb(st.borderTopColor);
    const corInterna = ehDecisao ? rgb(getComputedStyle(el, '::after').backgroundColor) : rgb(st.backgroundColor);
    const fundoExt = fundoEm(Math.max(1, r.left - 4), r.top + r.height / 2, el);
    if (corBorda && fundoExt) {
      const rExt = razaoContraste(compor(corBorda, fundoExt), fundoExt);
      if (rExt < 3.0) add('erro', 'contraste-nao-textual', nome(el), `borda/fundo ${rExt.toFixed(2)}:1 (< 3:1)`);
    }
    if (corBorda && corInterna && (corInterna[3] === undefined || corInterna[3] > 0.5)) {
      const rInt = razaoContraste(compor(corBorda, corInterna), corInterna);
      if (rInt < 3.0) add('erro', 'contraste-nao-textual', nome(el), `borda/caixa ${rInt.toFixed(2)}:1 (< 3:1)`);
    }
  }
  for (const {p, s, nome: n} of segs) {
    const corSeta = rgb(getComputedStyle(p).stroke);
    if (!corSeta) continue;
    let pior = Infinity;
    for (const [a, b] of s) {
      const mx = P.left + (a.x + b.x) / 2;
      const my = P.top + (a.y + b.y) / 2;
      const fundo = fundoEm(mx, my, null);
      if (!fundo) continue;
      const rSeta = razaoContraste(compor(corSeta, fundo), fundo);
      if (rSeta < pior) pior = rSeta;
    }
    if (pior < 3.0) add('erro', 'contraste-nao-textual', n, `seta ${pior.toFixed(2)}:1 (< 3:1)`);
  }
  // 8. cor de estado em seção ou caixa
  const hex = c => { const v = rgb(c); return v ? '#' + v.slice(0, 3).map(n => Math.round(n).toString(16).padStart(2, '0')).join('') : ''; };
  const cores = [...document.querySelectorAll('.secao, .caixa')].map(el => {
    const s = getComputedStyle(el); return {el, cores: [hex(s.backgroundColor), hex(s.borderTopColor)]};
  });
  // 9. a figura cabe ou rola: nunca encolhe
  const fig = document.querySelector('.figura');
  const rola = fig && fig.scrollWidth > fig.clientWidth + 1;
  // 10. alternativa acessível às ligações quando svg.setas está oculto (WCAG 1.1.1)
  const svgSetas = document.querySelector('svg.setas');
  const ligEl = document.getElementById('ligacoes');
  if (svgSetas && svgSetas.getAttribute('aria-hidden') === 'true' && ligEl) {
    let totalLig = 0;
    try {
      const parsed = JSON.parse(ligEl.textContent || '[]');
      totalLig = Array.isArray(parsed) ? parsed.length : 0;
    } catch {
      totalLig = 0;
    }
    if (totalLig > 0) {
      const itens = [...document.querySelectorAll('[data-alternativa-ligacoes] li, #lista-ligacoes li')]
        .filter(li => !li.closest('[aria-hidden="true"]') && (li.textContent || '').trim().length > 0);
      if (itens.length < totalLig) {
        add('erro', 'ligacoes-sem-alternativa', 'svg.setas',
            `${itens.length} de ${totalLig} ligações com alternativa acessível`);
      }
    }
  }
  return {defeitos: out, cores: cores.map(c => ({onde: nome(c.el), cores: c.cores})), rola,
          largura: Math.round(P.width), altura: Math.round(P.height)};
}
"""


@dataclass(frozen=True, slots=True)
class _DefeitoVisual:
    nivel: str
    regra: str
    onde: str
    detalhe: str


@dataclass(frozen=True, slots=True)
class _SpecViewport:
    esquema: str
    sufixo_tema: str
    largura: int
    rotulo: str
    escala: int


@dataclass(frozen=True, slots=True)
class _OpcoesNavegador:
    alvo_chave: str
    prefixo: str
    semaforo: frozenset[str]
    saida: Path
    prazo_s: float


@dataclass(frozen=True, slots=True)
class _ContextoInspecao:
    alvo_chave: str
    prefixo: str
    semaforo: frozenset[str]
    saida: Path
    limite_mono: float
    timeout_exc: type[BaseException]
    erro_pw_exc: type[BaseException]


def _normalizar_valor(valor: str) -> str:
    return re.sub(r"\s+", " ", valor.strip()).lower()


def _eh_executavel(caminho: Path) -> bool:
    return caminho.is_file() and os.access(caminho, os.X_OK)


def _chave_versao_natural(caminho: Path) -> tuple[tuple[int, int | str], ...]:
    partes = _RE_NUMEROS_VERSAO.split(str(caminho))
    return tuple((0, int(p)) if p.isdigit() else (1, p) for p in partes)


def _achar_chromium_no_cache(base: Path) -> Path | None:
    if not base.is_dir():
        return None
    candidatos = [p for p in base.glob("chromium-*/chrome-linux*/chrome") if _eh_executavel(p)]
    if not candidatos:
        return None
    candidatos.sort(key=_chave_versao_natural)
    return candidatos[-1]


def _chromium_por_override() -> Path | None:
    override = (os.environ.get("PLATAFIRMA_CHROMIUM") or "").strip()
    if not override:
        return None
    cand = Path(override)
    if cand.is_absolute() and _eh_executavel(cand):
        return cand
    raise Recusa(
        3,
        "dependencia-sem-resposta",
        onde="navegador",
        recebido=override,
        regra=_REGRA_VISUAL,
        cura="PLATAFIRMA_CHROMIUM não aponta para um binário executável em caminho absoluto",
    )


def _chromium_por_cache() -> Path | None:
    bases: list[Path] = []
    pw_path = (os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
    if pw_path:
        bases.append(Path(pw_path))
    home_dir = (os.environ.get("HOME") or "").strip()
    bases.append((Path(home_dir) if home_dir else Path.home()) / ".cache" / "ms-playwright")
    for base in bases:
        achado = _achar_chromium_no_cache(base)
        if achado is not None:
            return achado
    return None


def _chromium_por_sistema() -> Path | None:
    google_chrome = Path("/usr/bin/google-chrome")
    if _eh_executavel(google_chrome):
        return google_chrome
    for nome in ("chromium", "chromium-browser", "google-chrome"):
        via_path = shutil.which(nome)
        if via_path:
            cand = Path(via_path)
            if _eh_executavel(cand):
                return cand
    return None


def resolver_chromium() -> Path:
    """Localiza o binário Chromium seguindo a ordem oficial de `lib/venv.sh:resolver_chromium`."""
    achado = _chromium_por_override() or _chromium_por_cache() or _chromium_por_sistema()
    if achado is not None:
        return achado
    raise Recusa(
        3,
        "dependencia-sem-resposta",
        onde="navegador",
        recebido="chromium",
        regra=_REGRA_VISUAL,
        cura=(
            "Chromium não encontrado no host (procurado em PLATAFIRMA_CHROMIUM, "
            "PLAYWRIGHT_BROWSERS_PATH, ~/.cache/ms-playwright, /usr/bin/google-chrome e PATH)"
        ),
    )


def achar_tokens_css() -> Path | None:
    """Localiza `tokens.css` canônico da Taipa na árvore de release servida."""
    rel_raiz = Path(
        (
            os.environ.get("PF_RELEASE_RAIZ")
            or os.environ.get("PLATAFIRMA_RELEASE_RAIZ")
            or "/opt/platafirma"
        ).strip()
    )
    candidatos = [
        rel_raiz / "current" / "ui" / "src" / "tokens.css",
        rel_raiz / "platafirma-ui" / "current" / "src" / "tokens.css",
        Path("/opt/platafirma/current/ui/src/tokens.css"),
        Path("/opt/platafirma/platafirma-ui/current/src/tokens.css"),
    ]
    for cand in candidatos:
        if cand.is_file():
            return cand
    return None


def carregar_tokens_canonicos(
    caminho: Path | None,
) -> tuple[dict[str, str] | None, frozenset[str]]:
    """Lê `tokens.css` da Taipa e deriva o mapa de valores canônicos e o conjunto semáforo."""
    if caminho is None:
        return None, SEMAFORO_FALLBACK
    try:
        bruto = caminho.read_text(encoding="utf-8")
    except OSError:
        return None, SEMAFORO_FALLBACK
    texto = _RE_COMENTARIO_CSS.sub("", bruto)
    blocos_root = [m.group(1) for m in _RE_BLOCO_ROOT.finditer(texto)]
    trechos = blocos_root if blocos_root else [texto]
    mapa: dict[str, str] = {}
    semaforo: set[str] = set()
    for trecho in trechos:
        for match in _RE_TOKEN_DECL.finditer(trecho):
            nome = match.group(1)
            val = _normalizar_valor(match.group(2))
            mapa[nome] = val
            if nome.startswith(_PREFIXOS_SEMAFORO):
                for hx in _RE_HEX_COR.findall(val):
                    semaforo.add(hx.lower())
    return mapa, frozenset(semaforo) if semaforo else SEMAFORO_FALLBACK


def _conferir_tokens_root(
    bloco_root_bruto: str,
    tokens_canonicos: dict[str, str],
) -> list[_DefeitoVisual]:
    out: list[_DefeitoVisual] = []
    bloco_root = _RE_COMENTARIO_CSS.sub("", bloco_root_bruto)
    for match in _RE_TOKEN_DECL.finditer(bloco_root):
        nome = match.group(1)
        val = _normalizar_valor(match.group(2))
        if nome not in tokens_canonicos:
            out.append(_DefeitoVisual("erro", "token-inexistente", nome, "ausente em src/tokens.css"))
        elif tokens_canonicos[nome] != val:
            out.append(
                _DefeitoVisual(
                    "erro",
                    "token-divergente",
                    nome,
                    f"figura declara `{val}`; src/tokens.css declara `{tokens_canonicos[nome]}`",
                )
            )
    return out


def conferir_estatica(
    fonte: str,
    tokens_canonicos: dict[str, str] | None = None,
) -> list[_DefeitoVisual]:
    """Executa a conferência estática do HTML: cores cruas, rede externa e tokens da Taipa."""
    out: list[_DefeitoVisual] = []
    blocos_root = list(_RE_BLOCO_ROOT.finditer(fonte))
    corpo = _RE_BLOCO_ROOT.sub("", fonte)

    for match in _RE_COR_CRUA.finditer(corpo):
        trecho = corpo[max(0, match.start() - _COR_HEX_EXEMPLO_JANELA) : match.end()]
        pos = fonte.find(trecho)
        linha = fonte.count("\n", 0, max(pos, 0)) + 1
        out.append(_DefeitoVisual("erro", "cor-fora-do-token", match.group(0), f"perto da linha {linha}"))

    for match in _RE_DEP_EXTERNA.finditer(fonte):
        if "w3.org/2000/svg" in fonte[match.start() : match.start() + _COR_HEX_EXEMPLO_JANELA]:
            continue
        out.append(
            _DefeitoVisual(
                "erro",
                "depende-de-fora",
                match.group(0),
                "a figura deve abrir sozinha sem dependência externa",
            )
        )

    fonte_sem_com = _RE_COMENTARIO_CSS.sub("", fonte)
    definidas = set(_RE_TOKEN_DEFINIDO.findall(fonte_sem_com))
    for var_nome in sorted(set(_RE_TOKEN_USADO.findall(fonte_sem_com)) - definidas):
        out.append(_DefeitoVisual("erro", "token-ausente", var_nome, "token usado sem declaração em :root"))

    if "--platafirma-" not in fonte:
        out.append(
            _DefeitoVisual("erro", "sem-tokens", ":root", "ausência de tokens `--platafirma-*` do design system")
        )

    if blocos_root and tokens_canonicos is not None:
        for m_root in blocos_root:
            out.extend(_conferir_tokens_root(m_root.group(1), tokens_canonicos))
    return out


def _obter_html_alvo(alvo: AlvoVerificado) -> str:
    if alvo.texto is not None and alvo.texto.strip():
        return alvo.texto
    candidatos: list[Path] = []
    if alvo.raiz is not None and alvo.caminho:
        candidatos.append(alvo.raiz / alvo.caminho)
    if alvo.caminho:
        candidatos.append(Path(alvo.caminho))
    for cand in candidatos:
        try:
            conteudo = cand.read_text(encoding="utf-8")
        except OSError:
            continue
        if conteudo.strip():
            return conteudo
    raise Recusa(
        2,
        "texto-ausente",
        onde="alvo",
        recebido=alvo.chave,
        regra=_REGRA_VISUAL,
        cura=(
            f"o alvo '{alvo.chave}' não possui conteúdo HTML nem arquivo HTML legível; "
            "envie o HTML em stdin com `casa verificar figura`"
        ),
        proximo="casa verificar figura",
    )


def _preparar_pasta_capturas() -> Path:
    override = (os.environ.get("PF_SAIDA_CAPTURAS") or "").strip()
    if override:
        pasta = Path(override)
        pasta.mkdir(parents=True, exist_ok=True)
        return pasta
    instancia = (os.environ.get("PLATAFIRMA_INSTANCIA") or "").strip()
    if instancia:
        base_inst = Path(instancia) / "var" / "capturas-visuais"
        try:
            base_inst.mkdir(parents=True, exist_ok=True)
            return Path(tempfile.mkdtemp(prefix="visual-", dir=str(base_inst)))
        except OSError:
            pass
    return Path(tempfile.mkdtemp(prefix="pf-visual-"))


def _prefixo_captura(alvo: AlvoVerificado) -> str:
    bruto = alvo.slug or alvo.chave.replace(":", "-") or "figura"
    limpo = _RE_SLUG_ARQUIVO.sub("-", bruto).strip("-.")
    return limpo or "figura"


def _restante_ms(limite_mono: float, alvo_chave: str) -> int:
    restante = limite_mono - time.monotonic()
    if restante <= 0:
        raise Recusa(
            5,
            "tempo-esgotado",
            onde="navegador",
            recebido=alvo_chave,
            regra=_REGRA_VISUAL,
            cura="o navegador sem tela excedeu o prazo da conferência visual",
        )
    return max(_MIN_TIMEOUT_MS, int(restante * 1000))


def _bloquear_rede(rota: Any) -> None:
    url = str(rota.request.url or "")
    if url.startswith(("file://", "data:")):
        rota.continue_()
    else:
        rota.abort("blockedbyclient")


def _coletar_defeitos_medicao(
    medido: dict[str, Any],
    rotulo: str,
    tag: str,
    semaforo: frozenset[str],
) -> list[_DefeitoVisual]:
    defeitos: list[_DefeitoVisual] = [
        _DefeitoVisual(
            str(item["nivel"]),
            str(item["regra"]),
            str(item["onde"]),
            f"{item['detalhe']} [{tag}]",
        )
        for item in medido["defeitos"]
    ]
    for bloco_cor in medido["cores"]:
        for cor_hex in bloco_cor["cores"]:
            if cor_hex in semaforo:
                defeitos.append(
                    _DefeitoVisual("erro", "cor-de-estado", str(bloco_cor["onde"]), f"{cor_hex} [{tag}]")
                )
    if rotulo == "mesa" and medido["rola"]:
        defeitos.append(
            _DefeitoVisual(
                "erro",
                "nao-cabe-na-mesa",
                "figura",
                f"palco de {medido['largura']}px pede rolagem a 1440px [{tag}]",
            )
        )
    if rotulo == "celular" and not medido["rola"] and medido["largura"] > LARGURA_CELULAR:
        defeitos.append(
            _DefeitoVisual(
                "erro",
                "celular-encolhe",
                "figura",
                f"larga ({medido['largura']}px) sem rolagem horizontal [{tag}]",
            )
        )
    return defeitos


def _aguardar_desenho(pag: Any, tag: str, ctx: _ContextoInspecao) -> _DefeitoVisual | None:
    timeout_desenho = min(TIMEOUT_DESENHO_MS, _restante_ms(ctx.limite_mono, ctx.alvo_chave))
    try:
        pag.wait_for_function(
            "document.documentElement.dataset.desenhado === '1'",
            timeout=timeout_desenho,
        )
    except ctx.timeout_exc:
        if time.monotonic() >= ctx.limite_mono:
            raise
        return _DefeitoVisual(
            "erro",
            "setas-nao-desenhadas",
            tag,
            "o script de desenho das setas não concluiu no prazo",
        )
    except ctx.erro_pw_exc:
        return _DefeitoVisual(
            "erro",
            "setas-nao-desenhadas",
            tag,
            "o script de desenho das setas falhou ao concluir",
        )
    return None


def _avaliar_par_viewport(
    nav: Any,
    html_uri: str,
    spec: _SpecViewport,
    ctx: _ContextoInspecao,
) -> tuple[list[_DefeitoVisual], str]:
    tag = spec.rotulo if spec.esquema == "light" else f"{spec.rotulo}/escuro"
    defeitos: list[_DefeitoVisual] = []
    pag = nav.new_page(
        viewport={"width": spec.largura, "height": ALTURA_VIEWPORT},
        device_scale_factor=spec.escala,
        color_scheme=spec.esquema,
    )
    try:
        pag.route("**/*", _bloquear_rede)
        pag.goto(html_uri, timeout=_restante_ms(ctx.limite_mono, ctx.alvo_chave))
        falha_desenho = _aguardar_desenho(pag, tag, ctx)
        if falha_desenho is not None:
            defeitos.append(falha_desenho)
        _restante_ms(ctx.limite_mono, ctx.alvo_chave)
        medido = pag.evaluate(MEDIR)
        defeitos.extend(_coletar_defeitos_medicao(medido, spec.rotulo, tag, ctx.semaforo))
        foto = ctx.saida / f"{ctx.prefixo}.{spec.rotulo}{spec.sufixo_tema}.png"
        pag.screenshot(
            path=str(foto),
            full_page=True,
            timeout=_restante_ms(ctx.limite_mono, ctx.alvo_chave),
        )
        return defeitos, str(foto)
    finally:
        try:
            pag.close()
        except (ctx.erro_pw_exc, OSError):
            pass


def _inspecionar_no_navegador(
    fonte: str,
    opcoes: _OpcoesNavegador,
) -> tuple[list[_DefeitoVisual], list[str]]:
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="playwright",
            recebido=opcoes.alvo_chave,
            regra=_REGRA_VISUAL,
            cura="playwright não está disponível no ambiente do verificador",
        ) from exc

    chromium = resolver_chromium()
    ctx = _ContextoInspecao(
        alvo_chave=opcoes.alvo_chave,
        prefixo=opcoes.prefixo,
        semaforo=opcoes.semaforo,
        saida=opcoes.saida,
        limite_mono=time.monotonic() + max(_MIN_PRAZO_S, float(opcoes.prazo_s)),
        timeout_exc=PlaywrightTimeoutError,
        erro_pw_exc=PlaywrightError,
    )
    pares = (
        _SpecViewport("light", "", LARGURA_MESA, "mesa", ESCALA_MESA),
        _SpecViewport("light", "", LARGURA_CELULAR, "celular", ESCALA_CELULAR),
        _SpecViewport("dark", ".escuro", LARGURA_MESA, "mesa", ESCALA_MESA),
        _SpecViewport("dark", ".escuro", LARGURA_CELULAR, "celular", ESCALA_CELULAR),
    )
    defeitos: list[_DefeitoVisual] = []
    fotos: list[str] = []

    with tempfile.TemporaryDirectory(prefix="pf-visual-html-") as tmp_dir:
        arq_html = Path(tmp_dir) / f"{opcoes.prefixo}.html"
        arq_html.write_text(fonte, encoding="utf-8")
        html_uri = arq_html.as_uri()
        nav: Any = None
        try:
            with trava_vaga_visual(
                opcoes.alvo_chave,
                prazo_restante_s=max(0.0, ctx.limite_mono - time.monotonic()),
            ):
                try:
                    with sync_playwright() as pw:
                        nav = pw.chromium.launch(
                            executable_path=str(chromium),
                            timeout=_restante_ms(ctx.limite_mono, opcoes.alvo_chave),
                        )
                        for spec in pares:
                            achados_par, foto_par = _avaliar_par_viewport(nav, html_uri, spec, ctx)
                            defeitos.extend(achados_par)
                            fotos.append(foto_par)
                finally:
                    if nav is not None:
                        try:
                            nav.close()
                        except (PlaywrightError, OSError):
                            pass
        except Recusa:
            raise
        except PlaywrightTimeoutError as exc:
            raise Recusa(
                5,
                "tempo-esgotado",
                onde="navegador",
                recebido=opcoes.alvo_chave,
                regra=_REGRA_VISUAL,
                cura=f"o navegador sem tela excedeu o prazo da conferência visual ({exc})",
            ) from exc
        except (PlaywrightError, OSError, RuntimeError) as exc:
            raise Recusa(
                3,
                "dependencia-sem-resposta",
                onde="navegador",
                recebido=str(chromium),
                regra=_REGRA_VISUAL,
                cura=f"falha ao executar a conferência visual no Chromium: {exc}",
            ) from exc

    return defeitos, fotos


def _normalizar_apontamentos(
    alvo_chave: str,
    defeitos: Sequence[_DefeitoVisual],
) -> tuple[Apontamento, ...]:
    vistos: set[tuple[str, str, str, str, str]] = set()
    saida: list[Apontamento] = []
    for item in defeitos:
        severidade = "bloqueante" if item.nivel == "erro" else "aviso"
        regra = item.regra or "visual"
        onde = item.onde or alvo_chave
        detalhe = item.detalhe
        tema_chave = "escuro" if "/escuro]" in detalhe else "claro"
        chave = (severidade, regra, onde, detalhe.split(" [", 1)[0], tema_chave)
        if chave in vistos:
            continue
        vistos.add(chave)
        cura = _CURA_POR_REGRA.get(
            regra, f"ajuste o elemento '{onde}' conforme gabarito:conferir-diagramas"
        )
        saida.append(
            Apontamento(
                item=regra,
                alvo=alvo_chave,
                lugar=onde,
                exigencia=detalhe or regra,
                severidade=severidade,
                cura=cura,
            )
        )
    return tuple(saida)


_TIPOS_CONTEUDO_EXEMPLO: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".png": "image/png",
    ".txt": "text/plain; charset=utf-8",
}
_RE_ADD_HEADER = re.compile(r'^\s*add_header\s+([A-Za-z0-9-]+)\s+"([^"]*)"\s*(?:always)?\s*;')
_JS_CONFERIR_EXEMPLO = """
async (exemplo) => {
  const ehPf = typeof exemplo === 'string' && exemplo.startsWith('pf-');
  if (ehPf) {
    const prazo = new Promise((res) => setTimeout(() => res(false), 3000));
    const definido = await Promise.race([customElements.whenDefined(exemplo).then(() => true), prazo]);
    const els = Array.from(document.querySelectorAll(exemplo));
    const montados = els.filter((el) => el.shadowRoot !== null || el.childNodes.length > 0).length;
    return { definido, total: els.length, montados, texto: (document.body?.innerText || '').trim().length };
  }
  const tags = Array.from(document.querySelectorAll('*')).map((el) => el.tagName.toLowerCase()).filter((t) => t.startsWith('pf-'));
  const unicos = Array.from(new Set(tags));
  return { definido: unicos.length > 0, total: tags.length, montados: tags.length, tags: unicos, texto: (document.body?.innerText || '').trim().length };
}
"""


def _parsear_cabecalhos_conf(caminho: Path | None) -> tuple[tuple[str, str], ...]:
    if caminho is None or not caminho.is_file():
        return ()
    pares: list[tuple[str, str]] = []
    try:
        linhas = caminho.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ()
    for linha in linhas:
        m = _RE_ADD_HEADER.match(linha)
        if m:
            pares.append((m.group(1), m.group(2)))
    return tuple(pares)


def _criar_handler_somente_leitura(
    raiz_real: Path,
    cabecalhos: Sequence[tuple[str, str]],
) -> type[BaseHTTPRequestHandler]:
    class _HandlerSomenteLeitura(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            del format, args

        def _recusar_escrita(self) -> None:
            self.send_response(405)
            self.send_header("Allow", "GET, HEAD")
            self.end_headers()

        do_POST = _recusar_escrita
        do_PUT = _recusar_escrita
        do_PATCH = _recusar_escrita
        do_DELETE = _recusar_escrita

        def _servir(self, *, enviar_corpo: bool) -> None:
            rel = unquote(urlsplit(self.path).path).lstrip("/") or "index.html"
            alvo = (raiz_real / rel).resolve(strict=False)
            try:
                alvo.relative_to(raiz_real)
            except ValueError:
                self.send_response(403)
                self.end_headers()
                return
            if not alvo.is_file():
                self.send_response(404)
                self.end_headers()
                return
            corpo = alvo.read_bytes()
            tipo = _TIPOS_CONTEUDO_EXEMPLO.get(alvo.suffix.lower(), "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(len(corpo)))
            self.send_header("Cache-Control", "no-store")
            for nome, valor in cabecalhos:
                self.send_header(nome, valor)
            self.end_headers()
            if enviar_corpo:
                self.wfile.write(corpo)

        def do_GET(self) -> None:
            self._servir(enviar_corpo=True)

        def do_HEAD(self) -> None:
            self._servir(enviar_corpo=False)

    return _HandlerSomenteLeitura


@contextmanager
def _servidor_exemplo_local(
    raiz: Path,
    cabecalhos: Sequence[tuple[str, str]],
    alvo_chave: str,
) -> Iterator[str]:
    raiz_real = raiz.resolve()
    handler_cls = _criar_handler_somente_leitura(raiz_real, cabecalhos)
    try:
        servidor = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    except OSError as exc:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="servidor-visual",
            recebido=alvo_chave,
            regra=_REGRA_VISUAL,
            cura=f"falha ao iniciar servidor local efêmero em 127.0.0.1: {exc}",
        ) from exc
    porta = int(servidor.server_address[1])
    thread = threading.Thread(target=servidor.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{porta}"
    finally:
        servidor.shutdown()
        servidor.server_close()
        thread.join(timeout=2.0)


def _apontamento_vp1(prefixo: str, alvo_chave: str, lugar: str, exigencia: str) -> Apontamento:
    return Apontamento(
        item=f"{prefixo}1",
        alvo=alvo_chave,
        lugar=lugar,
        exigencia=exigencia,
        severidade="bloqueante",
        cura="corrija o recurso ou erro de execução no pacote da Taipa e reconfira",
    )


def _avaliar_combinacao_exemplo(  # noqa: PLR0913 -- agrupa parâmetros da combinação de viewport
    nav: Any,
    origem: str,
    exemplo: str,
    largura: int,
    tema: str,
    *,
    prefixo: str,
    alvo_chave: str,
    limite_mono: float,
) -> tuple[list[Apontamento], dict[str, Any]]:
    tag = f"{exemplo} [{largura}px/{tema}]"
    apontamentos: list[Apontamento] = []
    recursos_200: list[str] = []
    contexto = nav.new_context(
        viewport={"width": largura, "height": ALTURA_VIEWPORT},
        color_scheme="dark" if tema == "escuro" else "light",
        device_scale_factor=ESCALA_CELULAR if largura <= LARGURA_CELULAR else ESCALA_MESA,
    )
    try:
        def _filtrar_origem(rota: Any) -> None:
            url = str(rota.request.url or "")
            if url.startswith((f"{origem}/", "data:")):
                rota.continue_()
            else:
                apontamentos.append(_apontamento_vp1(prefixo, alvo_chave, tag, f"requisição bloqueada fora da origem local: {url}"))
                rota.abort("blockedbyclient")

        contexto.route("**/*", _filtrar_origem)
        pag = contexto.new_page()
        pag.on(
            "response",
            lambda resp: (
                recursos_200.append(urlsplit(resp.url).path)
                if resp.status == 200
                else apontamentos.append(_apontamento_vp1(prefixo, alvo_chave, tag, f"HTTP {resp.status} em {urlsplit(resp.url).path}"))
            ),
        )
        pag.on(
            "console",
            lambda msg: apontamentos.append(_apontamento_vp1(prefixo, alvo_chave, tag, f"erro de console: {msg.text}"))
            if msg.type == "error"
            else None,
        )
        pag.on("pageerror", lambda exc: apontamentos.append(_apontamento_vp1(prefixo, alvo_chave, tag, f"exceção de página: {exc}")))
        pag.on(
            "requestfailed",
            lambda req: apontamentos.append(_apontamento_vp1(prefixo, alvo_chave, tag, f"falha de recurso em {urlsplit(req.url).path}"))
            if str(req.url or "").startswith(f"{origem}/")
            else None,
        )
        pag.goto(f"{origem}/{exemplo}.html", wait_until="networkidle", timeout=_restante_ms(limite_mono, alvo_chave))
        info = pag.evaluate(_JS_CONFERIR_EXEMPLO, exemplo)
    finally:
        contexto.close()
    obrigatorios = (f"/{exemplo}.html", "/pf-ui.css", "/pf-ui.js")
    for req_path in obrigatorios:
        if req_path not in recursos_200 and f"/taipa{req_path}" not in recursos_200:
            apontamentos.append(_apontamento_vp1(prefixo, alvo_chave, tag, f"ativo obrigatório não carregou com HTTP 200: {req_path}"))
    if not info.get("definido") or int(info.get("montados") or 0) <= 0:
        apontamentos.append(_apontamento_vp1(prefixo, alvo_chave, tag, f"elemento '{exemplo}' não montou no DOM"))
    return apontamentos, {"combinacao": tag, "recursos_200": sorted(set(recursos_200)), "montagem": info}


def _renderizar_exemplos_no_chromium(
    alvo: AlvoVerificado,
    pacote: PacoteVisualColhido,
    recorte: RecorteVisual,
    *,
    prefixo: str,
    limite_mono: float,
) -> tuple[tuple[Apontamento, ...], dict[str, Any]]:
    if pacote.dir_exemplo is None or not pacote.dir_exemplo.is_dir():
        raise Recusa(3, "dependencia-sem-resposta", onde="coleta-visual", recebido=alvo.chave, regra=_REGRA_VISUAL, cura="pacote visual sem diretório de exemplo montado")
    chromium = resolver_chromium()
    try:
        from playwright.sync_api import (
            Error as PlaywrightError,
            TimeoutError as PlaywrightTimeoutError,
            sync_playwright,
        )
    except ImportError as exc:
        raise Recusa(3, "dependencia-sem-resposta", onde="navegador", recebido="playwright", regra=_REGRA_VISUAL, cura=f"playwright indisponível: {exc}") from exc
    cabecalhos = _parsear_cabecalhos_conf(pacote.cabecalhos_conf)
    apontamentos: list[Apontamento] = []
    combinacoes: list[dict[str, Any]] = []
    with _servidor_exemplo_local(pacote.dir_exemplo, cabecalhos, alvo.chave) as origem:
        nav: Any = None
        try:
            with sync_playwright() as pw:
                nav = pw.chromium.launch(executable_path=str(chromium), timeout=_restante_ms(limite_mono, alvo.chave))
                for exemplo in recorte.exemplos:
                    for largura in recorte.larguras:
                        for tema in recorte.temas:
                            aps, resumo = _avaliar_combinacao_exemplo(
                                nav, origem, exemplo, largura, tema,
                                prefixo=prefixo, alvo_chave=alvo.chave, limite_mono=limite_mono,
                            )
                            apontamentos.extend(aps)
                            combinacoes.append(resumo)
        except Recusa:
            raise
        except PlaywrightTimeoutError as exc:
            raise Recusa(5, "tempo-esgotado", onde="navegador", recebido=alvo.chave, regra=_REGRA_VISUAL, cura=f"prazo excedido ao renderizar exemplo no Chromium: {exc}") from exc
        except (PlaywrightError, OSError, RuntimeError) as exc:
            raise Recusa(3, "dependencia-sem-resposta", onde="navegador", recebido=str(chromium), regra=_REGRA_VISUAL, cura=f"falha ao renderizar exemplo no Chromium: {exc}") from exc
        finally:
            if nav is not None:
                try:
                    nav.close()
                except (PlaywrightError, OSError):
                    pass
    return tuple(apontamentos), {
        "navegador_aberto": True,
        "cabecalhos_aplicados": [nome for nome, _ in cabecalhos],
        "combinacoes": combinacoes,
    }


def executar_visual_telas(
    regua_casada: ReguaCasada,
    alvos: Sequence[AlvoVerificado],
    ambiente: AmbienteVerificacao,
) -> tuple[VereditoItem, ...]:
    """Consome `PacoteVisualColhido` nos dois planos e renderiza exemplos `pf-*` no Chromium."""
    quesito_str = ", ".join(regua_casada.chaves)
    motor = regua_casada.servico or _SERVICO_VISUAL_PADRAO
    versao_regua = regua_casada.reguas[0].versao if regua_casada.reguas else "1"
    versao_serv = resolver_versao_servico_real()
    prefixo = "VB" if REGUA_CONFERIR_TELAS_BANCADA in regua_casada.chaves else "VP"
    bloqueantes = tuple(f"{prefixo}{i}" for i in range(1, 6))
    pendentes_pos_vp1 = tuple(f"{prefixo}{i}" for i in range(2, 6))
    leitura = f"{prefixo}6"
    limite_mono = time.monotonic() + max(_MIN_PRAZO_S, float(ambiente.prazo_s))
    itens: list[VereditoItem] = []
    for alvo in alvos:
        pacote = alvo.pacote_visual
        retrato_colhido = (
            pacote.retrato_com_recorte(alvo.recorte)
            if pacote is not None
            else compor_retrato_colhido(alvo.sha or alvo.versao or "vigente", alvo.recorte)
        )
        recorte_txt = alvo.recorte.assinatura() if alvo.recorte is not None else "sem-recorte"
        if alvo.chave == "tela:hub" and alvo.recorte is not None and alvo.recorte.exemplos:
            if pacote is None:
                raise Recusa(3, "dependencia-sem-resposta", onde="coleta-visual", recebido=alvo.chave, regra=_REGRA_VISUAL, cura="pacote visual não foi colhido antes do julgamento")
            apontamentos, resumo_render = _renderizar_exemplos_no_chromium(alvo, pacote, alvo.recorte, prefixo=prefixo, limite_mono=limite_mono)
            tem_bloq = any(ap.severidade == "bloqueante" for ap in apontamentos)
            itens.append(
                VereditoItem(
                    alvo=alvo.chave,
                    resultado="nao" if tem_bloq else "nao-sei",
                    constatacao="divergente" if tem_bloq else "inconclusivo",
                    apontamentos=apontamentos,
                    modo="enquadrou",
                    quesito=quesito_str,
                    motor=motor,
                    versao_servico=versao_serv,
                    versao_regua=versao_regua,
                    nao_julgados=(*pendentes_pos_vp1, leitura),
                    contexto=f"exemplo renderizado no Chromium ({recorte_txt}); {prefixo}1 julgado, {prefixo}2..{prefixo}5 pendentes de #5202",
                    metodo="deterministico",
                    retrato_colhido=retrato_colhido,
                    servido={
                        "recorte": alvo.recorte.como_dict(),
                        "card": alvo.card or None,
                        "pacote": pacote.como_dict(),
                        "digests": dict(pacote.digests),
                        "criterios_julgados": [f"{prefixo}1"],
                        "abstencoes_bloqueantes": list(pendentes_pos_vp1),
                        "leitura_pendente": [leitura],
                        **resumo_render,
                    },
                )
            )
            continue
        itens.append(
            VereditoItem(
                alvo=alvo.chave,
                resultado="nao-sei",
                constatacao="inconclusivo",
                apontamentos=(),
                modo="enquadrou",
                quesito=quesito_str,
                motor=motor,
                versao_servico=versao_serv,
                versao_regua=versao_regua,
                nao_julgados=(*bloqueantes, leitura),
                contexto=f"pacote colhido ({recorte_txt}); renderização de tela composta e medições pendentes de #5201 e #5202",
                metodo="deterministico",
                retrato_colhido=retrato_colhido,
                servido={
                    "recorte": alvo.recorte.como_dict() if alvo.recorte is not None else None,
                    "card": alvo.card or None,
                    "pacote": pacote.como_dict() if pacote is not None else None,
                    "digests": dict(pacote.digests) if pacote is not None else {},
                    "abstencoes_bloqueantes": list(bloqueantes),
                    "leitura_pendente": [leitura],
                    "navegador_aberto": False,
                },
            )
        )
    return tuple(itens)


def executar_visual(
    regua_casada: ReguaCasada,
    alvos: Sequence[AlvoVerificado],
    ambiente: AmbienteVerificacao,
) -> tuple[VereditoItem, ...]:
    """Avalia figuras e diagramas HTML contra `gabarito:conferir-diagramas` em navegador sem tela."""
    if any(ch in REGUAS_VISUAL_TELAS for ch in regua_casada.chaves):
        return executar_visual_telas(regua_casada, alvos, ambiente)
    tokens_path = achar_tokens_css()
    tokens_canonicos, semaforo = carregar_tokens_canonicos(tokens_path)
    nao_julgados = () if tokens_canonicos is not None else ("tokens-canonicos",)
    pasta_capturas = _preparar_pasta_capturas()
    quesito_str = ", ".join(regua_casada.chaves)
    motor = regua_casada.servico or _SERVICO_VISUAL_PADRAO
    versao_regua = regua_casada.reguas[0].versao if regua_casada.reguas else "1"
    versao_serv = resolver_versao_servico_real()
    limite_mono = time.monotonic() + max(_MIN_PRAZO_S, float(ambiente.prazo_s))

    itens: list[VereditoItem] = []
    for alvo in alvos:
        restante = limite_mono - time.monotonic()
        if restante <= 0.0:
            recusa = Recusa(
                5,
                "tempo-esgotado",
                onde="navegador",
                recebido=alvo.chave,
                regra=_REGRA_VISUAL,
                cura="prazo monotônico esgotado antes de concluir a conferência visual",
            )
            if itens:
                raise ErroVerificacaoParcial(recusa, tuple(itens))
            raise recusa
        fonte_bruta = _obter_html_alvo(alvo)
        if eh_html_completo(fonte_bruta):
            fonte = fonte_bruta
        else:
            try:
                fonte = montar_html_com_envelope(fonte_bruta)
            except ErroMolde as exc:
                raise Recusa(
                    exc.codigo if exc.codigo in (2, 3, 5) else 3,
                    "dependencia-sem-resposta",
                    onde="envelope-diagrama",
                    recebido=alvo.chave,
                    regra=_REGRA_VISUAL,
                    cura=str(exc),
                ) from exc
        defeitos = conferir_estatica(fonte, tokens_canonicos=tokens_canonicos)
        try:
            defeitos_nav, fotos = _inspecionar_no_navegador(
                fonte,
                _OpcoesNavegador(
                    alvo_chave=alvo.chave,
                    prefixo=_prefixo_captura(alvo),
                    semaforo=semaforo,
                    saida=pasta_capturas,
                    prazo_s=restante,
                ),
            )
        except Recusa as exc:
            if exc.saida == 5 and itens:
                raise ErroVerificacaoParcial(exc, tuple(itens)) from exc
            raise
        defeitos.extend(defeitos_nav)
        apontamentos = _normalizar_apontamentos(alvo.chave, defeitos)
        tem_bloqueante = any(ap.severidade == "bloqueante" for ap in apontamentos)
        if tem_bloqueante:
            resultado = "nao"
            constatacao = "divergente"
        elif nao_julgados:
            resultado = "nao-sei"
            constatacao = "inconclusivo"
        else:
            resultado = "sim"
            constatacao = "conforme"
        itens.append(
            VereditoItem(
                alvo=alvo.chave,
                resultado=resultado,
                constatacao=constatacao,
                apontamentos=apontamentos,
                modo="enquadrou",
                quesito=quesito_str,
                motor=motor,
                versao_servico=versao_serv,
                versao_regua=versao_regua,
                nao_julgados=nao_julgados,
                contexto=f"capturas: {', '.join(fotos)}" if fotos else "",
                metodo="deterministico",
                servido={
                    "capturas": list(fotos),
                    "tokens_css": str(tokens_path) if tokens_path is not None else None,
                },
            )
        )
    return tuple(itens)


class JulgadorVisual:
    """Adaptador `JulgadorProtocol` para a conferência visual de figuras HTML."""

    def __init__(self, ambiente: AmbienteVerificacao) -> None:
        self._ambiente = ambiente

    def julgar(self, quesito: QuesitoResolvido, alvo: AlvoColhido) -> ResultadoJulgamento:
        alvo_v = (
            alvo.dados
            if isinstance(alvo.dados, AlvoVerificado)
            else AlvoVerificado(
                chave=alvo.chave_canonica,
                classe=alvo.classe,
                slug=alvo.chave_canonica.split(":", 1)[-1],
                versao=alvo.retrato_colhido,
                texto=alvo.dados if isinstance(alvo.dados, str) else None,
            )
        )
        regua = ReguaFicha(
            chave=quesito.chave,
            forma=quesito.forma,
            sobre=quesito.trata_de,
            contra_o_que=quesito.contra_o_que,
            garantido_por=quesito.apoia_se_em or _SERVICO_VISUAL_PADRAO,
            versao=quesito.versao,
            itens=quesito.itens,
        )
        rc = ReguaCasada(
            forma=quesito.forma,
            servico=quesito.apoia_se_em or _SERVICO_VISUAL_PADRAO,
            reguas=(regua,),
            contra_o_que=quesito.contra_o_que,
        )
        itens = executar_visual(rc, (alvo_v,), self._ambiente)
        primeiro = itens[0]
        abst_serv = (
            primeiro.servido.get("abstencoes_bloqueantes")
            if isinstance(primeiro.servido, dict)
            else None
        )
        if primeiro.resultado != "nao-sei":
            abstencoes: tuple[str, ...] = ()
        elif isinstance(abst_serv, list) and abst_serv:
            abstencoes = tuple(str(x) for x in abst_serv)
        else:
            abstencoes = tuple(primeiro.nao_julgados) or ("inconclusivo",)
        return ResultadoJulgamento(
            servico=primeiro.motor or _SERVICO_VISUAL_PADRAO,
            versao_servico=resolver_versao_servico_real(primeiro.versao_servico),
            apontamentos=primeiro.apontamentos,
            nao_julgados=tuple(NaoJulgado(item=nj) for nj in primeiro.nao_julgados),
            abstencoes_bloqueantes=abstencoes,
            modo="enquadrou",
            metodo="deterministico",
            contexto=primeiro.contexto,
            servido=primeiro.servido,
        )
