#!/usr/bin/env python3
"""Confere uma figura da casa antes da entrega.

uso: conferir.py <figura.html> [--saida <pasta>]

Abre a figura num navegador sem tela, na largura de mesa (1440 px) e na do celular
(390 px), mede o que se mede e grava as duas fotos para quem desenhou olhar.
Sai 0 sem erro, 1 com erro, 3 quando não conseguiu abrir a figura.

A figura segue o contrato da skill: caixa em `.caixa`, seção em `.secao`, cabeça em
`.cabeca`, nota em `.nota`, setas como `path[data-seta]` e rótulos como
`text.rotulo[data-seta]` dentro de `svg.setas`.
"""
import json
import re
import sys
from pathlib import Path

# Tintas que dizem estado (semáforo e aviso) no tokens.css: seção e caixa não as usam.
SEMAFORO = {
    "#fadfd4", "#efc6b6", "#8f3312", "#fbeccb", "#ead5a6", "#6f4c00",
    "#f9d9de", "#eab9c1", "#8a1024", "#dc2626", "#fef2f2", "#d97706",
    "#fffbeb", "#16a34a", "#f0fdf4",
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
    vistos.add(el);
    if (el.closest('script,style,defs')) continue;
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
  // 7. contraste do texto contra o fundo de verdade (>= 4,5:1)
  const rgb = c => { const m = c.match(/[\d.]+/g); return m ? m.slice(0, 4).map(Number) : null; };
  const lum = ([r, g, b]) => { const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
  const fundoEm = (x, y, ignorar) => {
    for (const el of document.elementsFromPoint(x, y)) {
      if (ignorar && (el === ignorar || ignorar.contains(el) || el.closest('svg'))) continue;
      const c = rgb(getComputedStyle(el).backgroundColor); if (c && (c[3] === undefined || c[3] > 0.5)) return c;
    }
    return rgb(getComputedStyle(document.body).backgroundColor);
  };
  for (const el of [...vistos, ...rotulos]) {
    if (el.closest('script,style,defs')) continue;
    const r = el.getBoundingClientRect(); if (!r.width) continue;
    const cor = rgb(getComputedStyle(el).color === 'rgb(0, 0, 0)' && el.tagName === 'text' ? getComputedStyle(el).fill : getComputedStyle(el).color);
    const fundo = fundoEm(r.left + 2, r.top + r.height / 2, el);
    if (!cor || !fundo) continue;
    const [a, b] = [lum(cor), lum(fundo)].sort((p, q) => q - p);
    const razao = (a + 0.05) / (b + 0.05);
    if (razao < 4.5) add('erro', 'contraste', nome(el), `${razao.toFixed(2)}:1`);
  }
  // 8. cor de estado em seção ou caixa
  const hex = c => { const v = rgb(c); return v ? '#' + v.slice(0, 3).map(n => Math.round(n).toString(16).padStart(2, '0')).join('') : ''; };
  const cores = [...document.querySelectorAll('.secao, .caixa')].map(el => {
    const s = getComputedStyle(el); return {el, cores: [hex(s.backgroundColor), hex(s.borderTopColor)]};
  });
  // 9. a figura cabe ou rola: nunca encolhe
  const fig = document.querySelector('.figura');
  const rola = fig && fig.scrollWidth > fig.clientWidth + 1;
  return {defeitos: out, cores: cores.map(c => ({onde: nome(c.el), cores: c.cores})), rola,
          largura: Math.round(P.width), altura: Math.round(P.height)};
}
"""


def estatica(fonte: str):
    out = []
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
    return out


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(__doc__.strip())
        return 0 if len(argv) > 1 else 2
    alvo = Path(argv[1]).resolve()
    saida = Path(argv[argv.index("--saida") + 1]) if "--saida" in argv else alvo.parent
    saida.mkdir(parents=True, exist_ok=True)
    try:
        fonte = alvo.read_text(encoding="utf-8")
    except OSError as e:
        print(f"não consegui abrir: {e}")
        return 3
    defeitos = estatica(fonte)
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
        for largura, rotulo in ((1440, "mesa"), (390, "celular")):
            pag = nav.new_page(viewport={"width": largura, "height": 900}, device_scale_factor=2 if largura == 1440 else 3)
            pag.goto(alvo.as_uri())
            try:
                pag.wait_for_function("document.documentElement.dataset.desenhado === '1'", timeout=5000)
            except Exception:
                defeitos.append({"nivel": "erro", "regra": "setas-nao-desenhadas", "onde": rotulo, "detalhe": "o script das setas não terminou"})
            r = pag.evaluate(MEDIR)
            for d in r["defeitos"]:
                d["detalhe"] = f"{d['detalhe']} [{rotulo}]"
                defeitos.append(d)
            for c in r["cores"]:
                for h in c["cores"]:
                    if h in SEMAFORO:
                        defeitos.append({"nivel": "erro", "regra": "cor-de-estado", "onde": c["onde"], "detalhe": h})
            if rotulo == "mesa" and r["rola"]:
                defeitos.append({"nivel": "erro", "regra": "nao-cabe-na-mesa", "onde": "figura", "detalhe": f"palco de {r['largura']}px pede rolagem a 1440px"})
            if rotulo == "celular" and not r["rola"] and r["largura"] > 390:
                defeitos.append({"nivel": "erro", "regra": "celular-encolhe", "onde": "figura", "detalhe": "larga e sem rolagem"})
            foto = saida / f"{alvo.stem}.{rotulo}.png"
            pag.screenshot(path=str(foto), full_page=True)
            fotos.append(str(foto))
            pag.close()
        nav.close()
    unicos = []
    for d in defeitos:
        chave = (d["nivel"], d["regra"], d["onde"], d["detalhe"].split(" [")[0])
        if chave not in [(u["nivel"], u["regra"], u["onde"], u["detalhe"].split(" [")[0]) for u in unicos]:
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
