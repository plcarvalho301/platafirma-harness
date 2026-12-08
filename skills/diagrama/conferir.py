#!/usr/bin/env python3
"""Confere uma figura da casa antes da entrega.

uso: conferir.py <figura.html> [--saida <pasta>] [--tokens <caminho-tokens.css>] [--json]

Abre a figura num navegador sem tela, nos temas claro e escuro e nas larguras de mesa
(1440 px) e celular (390 px), mede o que se mede e grava as fotos para quem desenhou olhar.
Sai 0 sem erro, 1 com erro, 3 quando não conseguiu abrir a figura.

A figura segue o contrato da skill: caixa em `.caixa`, seção em `.secao`, cabeça em
`.cabeca`, nota em `.nota`, setas como `path[data-seta]` e rótulos como
`text.rotulo[data-seta]` dentro de `svg.setas`, além de alternativa acessível às
ligações (`[data-alternativa-ligacoes] li` ou `#lista-ligacoes li`).
"""
import json
import re
import sys
from pathlib import Path

LARGURA_MESA = 1440
LARGURA_CELULAR = 390
ALTURA_VIEWPORT = 900
ESCALA_MESA = 2
ESCALA_CELULAR = 3
TIMEOUT_DESENHO_MS = 5000

# Fallback das tintas que dizem estado (semáforo e aviso) em tokens.css (claro e escuro):
# usado apenas quando platafirma-ui/src/tokens.css não é encontrado no disco.
SEMAFORO_FALLBACK = frozenset({
    "#fadfd4", "#efc6b6", "#8f3312", "#fbeccb", "#ead5a6", "#6f4c00",
    "#f9d9de", "#eab9c1", "#8a1024", "#dc2626", "#fef2f2", "#d97706",
    "#fffbeb", "#16a34a", "#f0fdf4",
    "#4b281e", "#794636", "#ffbea9", "#422f0e", "#6c501f", "#f0cb91",
    "#4b2727", "#7a4344", "#ffbbba", "#450a0a", "#451a03", "#052e16",
})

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


def _normalizar_valor(valor: str) -> str:
    return re.sub(r"\s+", " ", valor.strip()).lower()


def _achar_tokens_css(tokens_arg: str | None = None) -> Path | None:
    if tokens_arg:
        p = Path(tokens_arg).resolve()
        return p if p.is_file() else None
    candidatos = [
        Path("/opt/platafirma/current/ui/src/tokens.css"),
        Path("/opt/platafirma/platafirma-ui/current/src/tokens.css"),
        Path(__file__).resolve().parents[3] / "platafirma-ui" / "src" / "tokens.css",
    ]
    for cand in candidatos:
        if cand.is_file():
            return cand
    return None


def carregar_tokens_canonicos(caminho: Path | None) -> tuple[dict[str, str] | None, frozenset[str]]:
    """Lê `platafirma-ui/src/tokens.css` e deriva mapa de valores canônicos e conjunto SEMAFORO."""
    if caminho is None or not caminho.is_file():
        return None, SEMAFORO_FALLBACK
    texto = _RE_COMENTARIO_CSS.sub("", caminho.read_text(encoding="utf-8"))
    mapa: dict[str, str] = {}
    semaforo: set[str] = set()
    for m in _RE_TOKEN_DECL.finditer(texto):
        nome = m.group(1)
        val = _normalizar_valor(m.group(2))
        mapa[nome] = val
        if nome.startswith(_PREFIXOS_SEMAFORO):
            for hx in _RE_HEX_COR.findall(val):
                semaforo.add(hx.lower())
    return mapa, frozenset(semaforo) if semaforo else SEMAFORO_FALLBACK


def estatica(fonte: str, tokens_canonicos: dict[str, str] | None = None):
    out = []
    m_root = re.search(r":root\s*\{(.*?)\n\}", fonte, flags=re.S)
    corpo = re.sub(r":root\s*\{.*?\n\}", "", fonte, count=1, flags=re.S)
    for m in re.finditer(r"(#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\()", corpo):
        linha = fonte.count("\n", 0, fonte.find(corpo[max(0, m.start() - 40):m.end()]) or 0) + 1
        out.append({"nivel": "erro", "regra": "cor-fora-do-token", "onde": m.group(0), "detalhe": f"perto da linha {linha}"})
    for m in re.finditer(r"(https?://|@import|<link\b|\bsrc=\"(?!data:))", fonte):
        if "w3.org/2000/svg" in fonte[m.start():m.start() + 40]:
            continue
        out.append({"nivel": "erro", "regra": "depende-de-fora", "onde": m.group(0), "detalhe": "a figura abre sozinha"})
    definidas = set(re.findall(r"(--[\w-]+)\s*:", fonte))
    for v in sorted(set(re.findall(r"var\((--[\w-]+)", fonte)) - definidas):
        out.append({"nivel": "erro", "regra": "token-ausente", "onde": v, "detalhe": "copie o token para o :root"})
    if not re.search(r"--platafirma-", fonte):
        out.append({"nivel": "erro", "regra": "sem-tokens", "onde": ":root", "detalhe": "copie os tokens do design system"})
    if m_root and tokens_canonicos is not None:
        bloco_root = _RE_COMENTARIO_CSS.sub("", m_root.group(1))
        for m in _RE_TOKEN_DECL.finditer(bloco_root):
            nome = m.group(1)
            val = _normalizar_valor(m.group(2))
            if nome not in tokens_canonicos:
                out.append({"nivel": "erro", "regra": "token-inexistente", "onde": nome, "detalhe": "ausente em src/tokens.css"})
            elif tokens_canonicos[nome] != val:
                out.append({
                    "nivel": "erro",
                    "regra": "token-divergente",
                    "onde": nome,
                    "detalhe": f"figura tem `{val}`; src/tokens.css declara `{tokens_canonicos[nome]}`",
                })
    return out


def _valor_opcao(argv: list[str], flag: str) -> str | None:
    if flag in argv:
        idx = argv.index(flag)
        if idx + 1 < len(argv):
            return argv[idx + 1]
    return None


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(__doc__.strip())
        return 0 if len(argv) > 1 else 2
    alvo = Path(argv[1]).resolve()
    saida_arg = _valor_opcao(argv, "--saida")
    saida = Path(saida_arg) if saida_arg else alvo.parent
    saida.mkdir(parents=True, exist_ok=True)
    tokens_path = _achar_tokens_css(_valor_opcao(argv, "--tokens"))
    tokens_canonicos, semaforo = carregar_tokens_canonicos(tokens_path)
    try:
        fonte = alvo.read_text(encoding="utf-8")
    except OSError as e:
        print(f"não consegui abrir: {e}")
        return 3
    defeitos = estatica(fonte, tokens_canonicos=tokens_canonicos)
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("não consegui olhar: playwright ausente; só a conferência do texto rodou")
        for d in defeitos:
            print(f"{d['nivel']}: {d['regra']} · {d['onde']} · {d['detalhe']}")
        return 3
    fotos = []
    with sync_playwright() as pw:
        nav = pw.chromium.launch(channel="chrome") if Path("/usr/bin/google-chrome").exists() else pw.chromium.launch()
        for esquema, sufixo_tema in (("light", ""), ("dark", ".escuro")):
            for largura, rotulo in ((LARGURA_MESA, "mesa"), (LARGURA_CELULAR, "celular")):
                escala = ESCALA_MESA if largura == LARGURA_MESA else ESCALA_CELULAR
                tag = rotulo if esquema == "light" else f"{rotulo}/escuro"
                pag = nav.new_page(
                    viewport={"width": largura, "height": ALTURA_VIEWPORT},
                    device_scale_factor=escala,
                    color_scheme=esquema,
                )
                pag.goto(alvo.as_uri())
                try:
                    pag.wait_for_function("document.documentElement.dataset.desenhado === '1'", timeout=TIMEOUT_DESENHO_MS)
                except Exception:
                    defeitos.append({"nivel": "erro", "regra": "setas-nao-desenhadas", "onde": tag, "detalhe": "o script das setas não terminou"})
                r = pag.evaluate(MEDIR)
                for d in r["defeitos"]:
                    d["detalhe"] = f"{d['detalhe']} [{tag}]"
                    defeitos.append(d)
                for c in r["cores"]:
                    for h in c["cores"]:
                        if h in semaforo:
                            defeitos.append({"nivel": "erro", "regra": "cor-de-estado", "onde": c["onde"], "detalhe": f"{h} [{tag}]"})
                if rotulo == "mesa" and r["rola"]:
                    defeitos.append({"nivel": "erro", "regra": "nao-cabe-na-mesa", "onde": "figura", "detalhe": f"palco de {r['largura']}px pede rolagem a 1440px [{tag}]"})
                if rotulo == "celular" and not r["rola"] and r["largura"] > LARGURA_CELULAR:
                    defeitos.append({"nivel": "erro", "regra": "celular-encolhe", "onde": "figura", "detalhe": f"larga e sem rolagem [{tag}]"})
                foto = saida / f"{alvo.stem}.{rotulo}{sufixo_tema}.png"
                pag.screenshot(path=str(foto), full_page=True)
                fotos.append(str(foto))
                pag.close()
        nav.close()
    unicos = []
    vistos_chaves = set()
    for d in defeitos:
        tema_chave = "escuro" if "/escuro]" in d["detalhe"] else "claro"
        chave = (d["nivel"], d["regra"], d["onde"], d["detalhe"].split(" [")[0], tema_chave)
        if chave not in vistos_chaves:
            vistos_chaves.add(chave)
            unicos.append(d)
    erros = [d for d in unicos if d["nivel"] == "erro"]
    for d in unicos:
        print(f"{d['nivel']}: {d['regra']} · {d['onde']} · {d['detalhe']}")
    print(f"{len(erros)} erro(s), {len(unicos) - len(erros)} aviso(s)")
    print("fotos para olhar: " + " ".join(fotos))
    if "--json" in argv:
        print(json.dumps(unicos, ensure_ascii=False))
    return 1 if erros else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
