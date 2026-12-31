"""visual_telas — julgador visual determinístico de telas e exemplos da Taipa (card #5202).

Expõe o protocolo `ProvedorOrigemTela` (ponto de extensão para #5201 plugar o servidor das
telas e o adaptador do rastreador) e entrega servidores efêmeros somente leitura em loopback
para páginas de exemplo (`tela:hub` com `--recorte exemplo=...`), conduzindo um único Chromium
sequencial sob `trava_vaga_visual` e gravando `manifesto.json` v1 a cada captura concluída.
"""
from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from urllib.parse import unquote, urlsplit

from cliente_io.leitor import sanitizar_recebido
from cliente_io.recusa import Recusa

from ..coleta_visual import exigir_sujeito_visual
from ..emissao import compor_retrato_colhido, resolver_versao_servico_real
from ..servidor_visual import (
    TELAS_SERVIDOR_ASGI,
    ColetorTrilhaServidor,
    abrir_servidor_das_telas,
    abrir_servidor_rastreador,
    cabecalhos_para_caminho,
    validar_estado_aplicavel,
)
from ..tipos import (
    REGUA_CONFERIR_TELAS_BANCADA,
    ROTAS_SUBVISTA_CASA,
    ROTAS_SUBVISTA_LOUSA,
    AlvoVerificado,
    AmbienteVerificacao,
    Apontamento,
    ErroVerificacaoParcial,
    PacoteVisualColhido,
    RecorteVisual,
    ReguaCasada,
    VereditoItem,
)
from ..vistas_leitura import HORA_CONTRATUAL_VELHO
from .visual_suporte import (
    GravadorManifestoCapturas,
    preparar_pasta_capturas,
    trava_vaga_visual,
)

_REGRA_VISUAL_TELAS = "ato:verificar §Contra que régua e como ocorre o casamento?"
_SERVICO_VISUAL_PADRAO = "servico:verbos:visual"

LARGURA_CELULAR = 390
ALTURA_VIEWPORT = 900
# Escala simples (1x): o Chromium corta iframes de origem opaca (`pf-moldura` com
# `sandbox="allow-scripts"`) em 1/dpr na captura `full_page=True` quando `device_scale_factor > 1`.
ESCALA_MESA = 1
ESCALA_CELULAR = 1
# No celular a Casa oculta as tabelas e só mostra a região de resultados depois de uma busca
# pelo nome; o termo casa com a ficha do envelope contratual em `vistas_leitura`.
_TERMO_BUSCA_CELULAR = "lousa"
_ESTADOS_QUE_PEDEM_BUSCA_NO_CELULAR = frozenset({"vazio", "carregando", "velho"})
# Só Catálogo e Fichário ocultam a tabela no celular e abrem resultados por `?busca=`;
# o Início e as outras subvistas da Casa já aparecem inteiros em 390 px.
_SUBVISTAS_CASA_COM_BUSCA_NO_CELULAR = frozenset({"catalogo", "fichario"})
_MIN_PRAZO_S = 1.0
_MIN_TIMEOUT_MS = 100
_TETO_ESPERA_LEITURAS_S = 8.0
_QUIETUDE_LEITURAS_S = 0.25
# No celular o quadro do rastreador mostra uma coluna por vez, e as abas trocam a coluna.
_SELETOR_ABAS_DO_QUADRO = "pf-abas.abas-estado"
_PRAZO_TROCA_DE_ABA_MS = 3000

_TIPOS_CONTEUDO: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".xml": "application/xml; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}

# O navegador e o HTMX registram o mesmo 503 no console, cada um com a sua frase.
_RE_503_DO_HTMX = re.compile(r"Response Status Error Code 503 from (?P<rota>[^\s,]+)")
_RE_ADD_HEADER = re.compile(r'^\s*add_header\s+([A-Za-z0-9-]+)\s+"([^"]*)"\s*(?:always)?\s*;')

_JS_APLICAR_TEMA_INIT = """
(tema) => {
  const intervalos = [];
  const setIntervalOrig = window.setInterval.bind(window);
  window.__pfVisualIntervals = intervalos;
  window.setInterval = (...args) => {
    const id = setIntervalOrig(...args);
    intervalos.push(id);
    return id;
  };
  const aplicar = () => {
    const raiz = document.documentElement;
    if (!raiz) return;
    raiz.classList.remove('platafirma-tema-claro', 'platafirma-tema-escuro');
    raiz.classList.add(tema === 'escuro' ? 'platafirma-tema-escuro' : 'platafirma-tema-claro');
  };
  aplicar();
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', aplicar, { once: true });
  }
}
"""

_JS_PREPARAR_ESTADO = """
async (params) => {
  const { alvo, estado, horaPadrao, subvista } = params;
  // Neutraliza sondas periódicas (timers setInterval e hx-trigger every) após carga inicial.
  const ids = Array.isArray(window.__pfVisualIntervals) ? window.__pfVisualIntervals : [];
  for (const id of ids) {
    try { window.clearInterval(id); } catch {}
  }
  for (const el of Array.from(document.querySelectorAll('[hx-trigger]'))) {
    const trig = el.getAttribute('hx-trigger') || '';
    if (/\bevery\b/i.test(trig)) {
      el.removeAttribute('hx-trigger');
    }
  }

  const regioes = Array.from(document.querySelectorAll('pf-regiao'));
  if (regioes.length) {
    const prazo = new Promise((res) => setTimeout(() => res(false), 2000));
    await Promise.race([customElements.whenDefined('pf-regiao').then(() => true), prazo]);
  }

  // Região dentro de bloco oculto (a tabela no celular, a subvista fechada) não conta como visível.
  const aparece = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const temVisivelNoEstado = (est) => regioes.some((reg) => {
    const atual = reg.dataset?.estado || reg.getAttribute('estado') || '';
    if (atual !== est) return false;
    const bloco = reg.querySelector(`.pf-regiao-estado[data-tipo="${est}"]`);
    return aparece(bloco || reg);
  });

  const painelInicio = document.querySelector('[data-painel-da-vista="inicio"]');
  const emInicioSemRegiao = Boolean(
    painelInicio
    && aparece(painelInicio)
    && !Array.from(painelInicio.querySelectorAll('pf-regiao')).some(aparece)
  );
  const precisaInduzir = (
    regioes.length > 0
    && !emInicioSemRegiao
    && !temVisivelNoEstado(estado)
    && (estado === 'carregando' || estado === 'velho' || estado === 'vazio' || (alvo === 'tela:hub' && estado === 'erro'))
  );
  if (precisaInduzir) {
    let alvos = regioes.filter((reg) => {
      const est = reg.dataset?.estado || reg.getAttribute('estado') || '';
      return est !== 'erro';
    });
    if (estado === 'velho') {
      const comFilhos = alvos.filter((reg) => Array.from(reg.children).some(
        (f) => f instanceof HTMLElement && !f.classList.contains('pf-regiao-estado') && !f.hidden
      ));
      if (comFilhos.length) alvos = comFilhos;
    }
    if (!alvos.length && estado !== 'vazio') alvos = regioes;
    for (const reg of alvos) {
      if (estado === 'velho' && !(reg.getAttribute('hora') || '').trim()) {
        reg.setAttribute('hora', horaPadrao || '11:45');
      }
      reg.setAttribute('estado', estado);
    }
    if (alvos.length) {
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    }
  }

  return regioes.map((reg) => {
    const est = reg.dataset?.estado || reg.getAttribute('estado') || '';
    const bloco = est && est !== 'cheio'
      ? reg.querySelector(`.pf-regiao-estado[data-tipo="${est}"]`)
      : null;
    const filhosVisiveis = Array.from(reg.children).filter((f) => (
      f instanceof HTMLElement
      && !f.classList.contains('pf-regiao-estado')
      && !f.hidden
      && getComputedStyle(f).display !== 'none'
    )).length;
    return {
      id: reg.id || '',
      chave: reg.getAttribute('chave') || '',
      estado: est,
      tem_bloco_estado: Boolean(bloco && !bloco.hidden),
      filhos_visiveis: filhosVisiveis,
    };
  });
}
"""

_JS_AGUARDAR_ESTABILIDADE = """
async (params) => {
  const { tema, exemplo, estado } = params;
  const aplicar = () => {
    const raiz = document.documentElement;
    if (!raiz) return;
    raiz.classList.remove('platafirma-tema-claro', 'platafirma-tema-escuro');
    raiz.classList.add(tema === 'escuro' ? 'platafirma-tema-escuro' : 'platafirma-tema-claro');
  };
  aplicar();
  const casca = document.querySelector('pf-casca');
  if (casca) {
    const prazoCasca = new Promise((res) => setTimeout(() => res(false), 3000));
    await Promise.race([customElements.whenDefined('pf-casca').then(() => true), prazoCasca]);
    const inicio = performance.now();
    while (casca.hasAttribute('data-tema-pendente') && performance.now() - inicio < 2000) {
      await new Promise((r) => setTimeout(r, 40));
    }
    if (!casca.hasAttribute('sem-api')) {
      const inicioEspera = performance.now();
      while (performance.now() - inicioEspera < 2000) {
        const btnEspera = casca.querySelector('.pf-casca-espera');
        if (!btnEspera || btnEspera.dataset?.estado !== 'carregando') break;
        await new Promise((r) => setTimeout(r, 40));
      }
    }
  }
  if (estado && estado !== 'carregando') {
    const inicioReg = performance.now();
    while (performance.now() - inicioReg < 3000) {
      const emCarga = Array.from(document.querySelectorAll('pf-regiao'))
        .some((r) => (r.dataset?.estado || r.getAttribute('estado') || '') === 'carregando');
      if (!emCarga) break;
      await new Promise((r) => setTimeout(r, 50));
    }
  }
  const ehPf = typeof exemplo === 'string' && exemplo.startsWith('pf-');
  let definido = true;
  let montados = 1;
  let total = 1;
  if (ehPf) {
    const prazo = new Promise((res) => setTimeout(() => res(false), 3000));
    definido = await Promise.race([customElements.whenDefined(exemplo).then(() => true), prazo]);
    const els = Array.from(document.querySelectorAll(exemplo));
    total = els.length;
    montados = els.filter((el) => el.shadowRoot !== null || el.childNodes.length > 0).length;
  } else if (casca) {
    const prazo = new Promise((res) => setTimeout(() => res(false), 3000));
    definido = await Promise.race([customElements.whenDefined('pf-casca').then(() => true), prazo]);
    montados = casca.shadowRoot !== null || casca.childNodes.length > 0 ? 1 : 0;
  } else {
    const tags = Array.from(document.querySelectorAll('*'))
      .map((el) => el.tagName.toLowerCase())
      .filter((t) => t.startsWith('pf-'));
    const unicos = Array.from(new Set(tags));
    definido = unicos.length > 0;
    total = tags.length;
    montados = tags.length;
  }
  aplicar();
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  const raiz = document.documentElement;
  return {
    definido,
    total,
    montados,
    texto: (document.body?.innerText || '').trim().length,
    classe_tema: raiz ? (raiz.classList.contains('platafirma-tema-escuro') ? 'escuro' : (raiz.classList.contains('platafirma-tema-claro') ? 'claro' : 'nenhuma')) : 'nenhuma',
    color_scheme: raiz ? getComputedStyle(raiz).colorScheme : '',
  };
}
"""

_JS_LER_ABAS = """
(seletor) => {
  const barra = document.querySelector(seletor);
  if (!barra || !barra.getClientRects().length || getComputedStyle(barra).visibility === 'hidden') return [];
  const nomes = Array.from(barra.querySelectorAll('pf-aba[nome]'), (aba) => aba.getAttribute('nome'));
  const ativa = barra.getAttribute('ativa') || nomes[0];
  return [ativa, ...nomes.filter((nome) => nome !== ativa)];
}
"""

_JS_ESCOLHER_ABA = """
async ({ seletor, nome, prazoMs }) => {
  const barra = document.querySelector(seletor);
  const gatilho = Array.from(barra?.shadowRoot?.querySelectorAll('[slot="nav"]') || [])
    .find((aba) => aba.panel === nome);
  if (!gatilho) return false;
  barra.scrollIntoView({ block: 'center' });
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  gatilho.click();
  const inicio = performance.now();
  // A tela refaz a barra a cada troca: a que vale é a que está na página agora.
  while (document.querySelector(seletor)?.getAttribute('ativa') !== nome) {
    if (performance.now() - inicio >= prazoMs) return false;
    await new Promise((r) => setTimeout(r, 40));
  }
  window.scrollTo(0, 0);
  return true;
}
"""

_JS_MEDIR_TELA = r"""
(params) => {
  const { largura, tema, estado, exemplo, subvista } = params;
  const maxPorCriterio = 12;
  const vb2 = [];
  const vb3 = [];
  const vb4 = [];
  const vb5 = [];

  const paiAtravessandoShadow = (el) => {
    if (!el) return null;
    if (el.parentElement) return el.parentElement;
    const root = el.getRootNode && el.getRootNode();
    if (root && typeof ShadowRoot !== 'undefined' && root instanceof ShadowRoot) {
      return root.host || null;
    }
    return null;
  };

  const seletorCurto = (el) => {
    if (!el || el.nodeType !== 1) return 'documento';
    const partes = [];
    let cur = el;
    let profundidade = 0;
    while (cur && profundidade < 3) {
      let tag = cur.tagName.toLowerCase();
      if (cur.id) {
        partes.unshift(`${tag}#${cur.id}`);
        break;
      }
      const classes = Array.from(cur.classList || []).slice(0, 2);
      if (classes.length) tag += '.' + classes.join('.');
      partes.unshift(tag);
      const prox = paiAtravessandoShadow(cur);
      if (cur.parentElement === null && prox) {
        partes.unshift('>>');
      }
      cur = prox;
      profundidade++;
    }
    return partes.join(' ').replace(/\s+>>\s+/g, ' >> ').slice(0, 120);
  };

  const ehOcultoSrOnly = (cs, r) => {
    if (r.width <= 1.5 && r.height <= 1.5 && cs.overflow === 'hidden') return true;
    if (cs.clip === 'rect(0px, 0px, 0px, 0px)' || cs.clipPath === 'inset(50%)') return true;
    return false;
  };

  const ehVisivel = (el) => {
    if (!el || el.nodeType !== 1) return false;
    let cur = el;
    let anterior = null;
    while (cur && cur.nodeType === 1) {
      if (cur.hidden) return false;
      const tag = cur.tagName.toLowerCase();
      if (tag === 'dialog' && !cur.open) return false;
      if (tag === 'pf-dialogo' && !cur.hasAttribute('open') && !cur.open) return false;
      if (tag === 'details' && !cur.open && !cur.hasAttribute('open')) {
        if (anterior !== null) {
          const ehSummaryDireto = anterior.tagName && anterior.tagName.toLowerCase() === 'summary' && anterior.parentElement === cur;
          if (!ehSummaryDireto) return false;
        }
      }
      if (tag === 'script' || tag === 'style' || tag === 'noscript' || tag === 'template') return false;
      const cs = getComputedStyle(cur);
      if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse' || cs.contentVisibility === 'hidden') return false;
      if (parseFloat(cs.opacity || '1') <= 0.01) return false;
      const rc = cur.getBoundingClientRect();
      if (ehOcultoSrOnly(cs, rc)) return false;
      anterior = cur;
      cur = paiAtravessandoShadow(cur);
    }
    const r = el.getBoundingClientRect();
    if (r.width < 0.5 || r.height < 0.5) return false;
    if (r.right <= 0 || r.bottom <= 0) return false;
    return true;
  };

  const temAncestral = (el, pred) => {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (pred(cur)) return true;
      cur = paiAtravessandoShadow(cur);
    }
    return false;
  };

  const estaEmRolagemPropria = (el) => temAncestral(el, (cur) => {
    const tag = cur.tagName.toLowerCase();
    if (tag === 'pf-grid' || tag === 'table' || tag === 'pre' || tag === 'svg') return true;
    if (cur.classList && (cur.classList.contains('figura') || cur.hasAttribute('data-rolagem-propria'))) return true;
    const cs = getComputedStyle(cur);
    return (cs.overflowX === 'auto' || cs.overflowX === 'scroll') && cur.scrollWidth > cur.clientWidth + 1;
  });

  const estaEmCorteIntencional = (el) => temAncestral(el, (cur) => {
    if (cur === document.documentElement || cur === document.body) return false;
    const cs = getComputedStyle(cur);
    return cs.overflowX === 'hidden' || cs.overflowX === 'clip';
  });

  const todosElementos = [];
  const visitar = (raiz) => {
    const fila = [raiz];
    while (fila.length && todosElementos.length < 3500) {
      const no = fila.shift();
      if (!no) continue;
      if (no.nodeType === 1) {
        todosElementos.push(no);
        if (no.shadowRoot) fila.push(no.shadowRoot);
      }
      const filhos = no.children || [];
      for (let i = 0; i < filhos.length; i++) fila.push(filhos[i]);
    }
  };
  if (document.body) visitar(document.body);

  // --- VB2/VP2: Rolagem horizontal indevida ou elemento cortado ---
  const docEl = document.documentElement;
  const docScrollW = Math.ceil(docEl.scrollWidth);
  const docClientW = Math.ceil(docEl.clientWidth);
  if (docScrollW > docClientW + 1) {
    let piorEl = docEl;
    let piorRight = docScrollW;
    for (const el of todosElementos) {
      if (!ehVisivel(el) || estaEmRolagemPropria(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.right > docClientW + 1 && r.right >= piorRight - 1) {
        piorRight = r.right;
        piorEl = el;
      }
    }
    vb2.push({
      elemento: seletorCurto(piorEl),
      medida: `rolagem horizontal no documento: scrollWidth=${docScrollW}px > clientWidth=${docClientW}px em ${largura}px`,
      detalhe: `direita=${Math.round(piorRight)}px`,
    });
  } else {
    for (const el of todosElementos) {
      if (vb2.length >= maxPorCriterio) break;
      if (!ehVisivel(el) || estaEmRolagemPropria(el) || estaEmCorteIntencional(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.left < docClientW && r.right > docClientW + 2) {
        vb2.push({
          elemento: seletorCurto(el),
          medida: `caixa ultrapassa o palco em ${largura}px: direita=${Math.round(r.right)}px > ${docClientW}px`,
          detalhe: `largura=${Math.round(r.width)}px`,
        });
      }
    }
  }

  // --- VB3/VP3: Contraste WCAG 2.2 (1.4.3) com travessia de Shadow DOM e composição alfa ---
  const canvas = document.createElement('canvas');
  canvas.width = 1;
  canvas.height = 1;
  const ctx2d = canvas.getContext('2d', { willReadFrequently: true });
  const cacheCor = new Map();

  const parseCor = (css) => {
    if (!css || css === 'transparent') return [0, 0, 0, 0];
    if (cacheCor.has(css)) return cacheCor.get(css);
    const m = css.match(/^rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:\s*[,/]\s*([\d.]+%?))?\s*\)$/);
    let res = null;
    if (m) {
      let a = 1;
      if (m[4] !== undefined) {
        a = m[4].endsWith('%') ? parseFloat(m[4]) / 100 : parseFloat(m[4]);
      }
      res = [Math.round(parseFloat(m[1])), Math.round(parseFloat(m[2])), Math.round(parseFloat(m[3])), Math.max(0, Math.min(1, a))];
    } else if (ctx2d) {
      ctx2d.clearRect(0, 0, 1, 1);
      ctx2d.fillStyle = 'rgba(0, 0, 0, 0)';
      ctx2d.fillStyle = css;
      ctx2d.fillRect(0, 0, 1, 1);
      const px = ctx2d.getImageData(0, 0, 1, 1).data;
      res = [px[0], px[1], px[2], px[3] / 255];
    } else {
      res = [0, 0, 0, 1];
    }
    cacheCor.set(css, res);
    return res;
  };

  const compor = (cima, baixo) => {
    const a = cima[3];
    if (a >= 0.999) return [cima[0], cima[1], cima[2], 1];
    if (a <= 0.001) return baixo;
    const inv = 1 - a;
    return [
      cima[0] * a + baixo[0] * inv,
      cima[1] * a + baixo[1] * inv,
      cima[2] * a + baixo[2] * inv,
      1,
    ];
  };

  const luminancia = (rgb) => {
    const ch = [rgb[0], rgb[1], rgb[2]].map((v) => {
      const s = Math.max(0, Math.min(1, v / 255));
      return s <= 0.04045 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
  };

  const contraste = (c1, c2) => {
    const l1 = luminancia(c1);
    const l2 = luminancia(c2);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  };

  const hexDe = (rgb) => '#' + [rgb[0], rgb[1], rgb[2]].map((v) => Math.round(v).toString(16).padStart(2, '0')).join('');

  const fundoEfetivo = (el) => {
    const camadas = [];
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const cs = getComputedStyle(cur);
      const bg = parseCor(cs.backgroundColor);
      const op = Math.max(0, Math.min(1, parseFloat(cs.opacity || '1')));
      if (bg[3] > 0.001) {
        camadas.push([bg[0], bg[1], bg[2], bg[3] * op]);
      }
      cur = paiAtravessandoShadow(cur);
    }
    const base = tema === 'escuro' ? [18, 18, 18, 1] : [255, 255, 255, 1];
    let acc = base;
    for (let i = camadas.length - 1; i >= 0; i--) {
      acc = compor(camadas[i], acc);
    }
    return acc;
  };

  const temTextoProprio = (el) => {
    for (const no of el.childNodes) {
      if (no.nodeType === 3 && (no.textContent || '').trim().length > 0) return true;
    }
    return false;
  };

  const ehDesabilitado = (el) => temAncestral(el, (cur) => (
    cur.hasAttribute('disabled') || cur.getAttribute('aria-disabled') === 'true'
  ));

  const vistosContraste = new Set();
  for (const el of todosElementos) {
    if (vb3.length >= maxPorCriterio) break;
    const tag = el.tagName.toLowerCase();
    if (tag === 'option' || tag === 'svg' || tag === 'defs' || tag === 'title') continue;
    if (!temTextoProprio(el) || !ehVisivel(el) || ehDesabilitado(el)) continue;
    if (temAncestral(el, (c) => c.getAttribute('aria-hidden') === 'true')) continue;
    const cs = getComputedStyle(el);
    if (cs.backgroundImage && cs.backgroundImage.includes('url(')) continue;
    const fgRaw = parseCor(cs.color);
    const op = Math.max(0, Math.min(1, parseFloat(cs.opacity || '1')));
    const bg = fundoEfetivo(el);
    const fg = compor([fgRaw[0], fgRaw[1], fgRaw[2], fgRaw[3] * op], bg);
    const ratio = contraste(fg, bg);
    const fontSize = parseFloat(cs.fontSize || '16');
    const fontWeight = parseInt(cs.fontWeight || '400', 10) || 400;
    const grande = fontSize >= 24 || (fontSize >= 18.66 && fontWeight >= 700);
    const piso = grande ? 3.0 : 4.5;
    if (ratio < piso - 0.01) {
      const sel = seletorCurto(el);
      const chave = `${sel}|${hexDe(fg)}|${hexDe(bg)}`;
      if (vistosContraste.has(chave)) continue;
      vistosContraste.add(chave);
      const amostra = (el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 40);
      vb3.push({
        elemento: sel,
        medida: `contraste ${ratio.toFixed(2)}:1 abaixo do piso ${piso.toFixed(1)}:1 (texto ${hexDe(fg)} sobre fundo ${hexDe(bg)}, ${fontSize.toFixed(1)}px)`,
        detalhe: amostra,
      });
    }
  }

  // --- VB4/VP4: Alvo de ponteiro insuficiente ou foco encoberto ---
  const pisoAlvo = largura <= 600 ? 44 : 24;
  const ehLinkEmLinha = (el, cs) => {
    if (el.tagName.toLowerCase() !== 'a') return false;
    if (cs.display !== 'inline') return false;
    if (temAncestral(el, (c) => {
      const t = c.tagName.toLowerCase();
      return t === 'nav' || t === 'pf-casca' || c.getAttribute('role') === 'tablist' || c.classList?.contains('casa-portas');
    })) return false;
    return temAncestral(el, (c) => /^(p|li|dd|dt|td|th|blockquote|figcaption|article|main)$/.test(c.tagName.toLowerCase()));
  };

  const selInterativo = 'a[href], button, input:not([type="hidden"]), select, textarea, [role="button"], [role="link"], [role="tab"], [role="menuitem"], summary';
  const vistosAlvo = new Set();
  for (const el of todosElementos) {
    if (vb4.length >= maxPorCriterio) break;
    if (!el.matches || !el.matches(selInterativo)) continue;
    if (!ehVisivel(el) || ehDesabilitado(el)) continue;
    if (temAncestral(el, (c) => c.getAttribute('aria-hidden') === 'true')) continue;
    const cs = getComputedStyle(el);
    if (ehLinkEmLinha(el, cs)) continue;
    let r = el.getBoundingClientRect();
    if ((el.tagName.toLowerCase() === 'input') && (el.type === 'checkbox' || el.type === 'radio')) {
      const lbl = el.closest && el.closest('label');
      if (lbl) r = lbl.getBoundingClientRect();
    }
    if (r.width < pisoAlvo - 0.5 || r.height < pisoAlvo - 0.5) {
      const sel = seletorCurto(el);
      if (vistosAlvo.has(sel)) continue;
      vistosAlvo.add(sel);
      vb4.push({
        elemento: sel,
        medida: `alvo interativo ${Math.round(r.width)}x${Math.round(r.height)} CSS px abaixo do piso ${pisoAlvo}x${pisoAlvo} CSS px em ${largura}px`,
        detalhe: (el.textContent || el.getAttribute('aria-label') || '').trim().slice(0, 40),
      });
    }
  }

  // Foco encoberto por barra fixa (pf-casca / header fixo)
  const barrasFixas = todosElementos.filter((el) => {
    if (!ehVisivel(el)) return false;
    const cs = getComputedStyle(el);
    if (cs.position !== 'fixed' && cs.position !== 'sticky') return false;
    const r = el.getBoundingClientRect();
    return r.top <= 4 && r.height >= 16 && r.height < window.innerHeight * 0.45 && r.width >= largura * 0.5;
  });
  if (barrasFixas.length && vb4.length < maxPorCriterio) {
    const focaveis = [];
    for (const el of todosElementos) {
      if (focaveis.length >= 8) break;
      if (!el.matches || !el.matches(selInterativo)) continue;
      if (!ehVisivel(el) || ehDesabilitado(el)) continue;
      if (barrasFixas.some((b) => b === el || b.contains(el))) continue;
      if (!temAncestral(el, (c) => /^(main|article)$/.test(c.tagName.toLowerCase()) || c.getAttribute('role') === 'main')) continue;
      focaveis.push(el);
    }
    const scrollOriginalY = window.scrollY;
    for (const el of focaveis) {
      if (vb4.length >= maxPorCriterio) break;
      try {
        el.focus({ preventScroll: false });
      } catch {
        continue;
      }
      const r = el.getBoundingClientRect();
      if (r.width < 2 || r.height < 2) continue;
      const cx = Math.max(0, Math.min(window.innerWidth - 1, r.left + r.width / 2));
      const cy = Math.max(0, Math.min(window.innerHeight - 1, r.top + r.height / 2));
      const topo = document.elementFromPoint(cx, cy);
      if (topo && topo !== el && !el.contains(topo) && barrasFixas.some((b) => b === topo || b.contains(topo))) {
        vb4.push({
          elemento: seletorCurto(el),
          medida: `elemento em foco encoberto por barra fixa (${seletorCurto(topo)}) em y=${Math.round(r.top)}px`,
          detalhe: (el.textContent || el.getAttribute('aria-label') || '').trim().slice(0, 40),
        });
      }
    }
    if (document.activeElement && typeof document.activeElement.blur === 'function') {
      document.activeElement.blur();
    }
    window.scrollTo(0, scrollOriginalY);
  }

  // --- VB5/VP5: Estado declarado ausente ou sobreposição de caixas de texto ---
  const regiaoMostra = (reg, est) => {
    if ((reg.dataset?.estado || reg.getAttribute('estado') || '') !== est) return false;
    const bloco = reg.querySelector(`.pf-regiao-estado[data-tipo="${est}"]`) ||
      (reg.shadowRoot && reg.shadowRoot.querySelector(`.pf-regiao-estado[data-tipo="${est}"]`));
    return ehVisivel(bloco || reg);
  };
  if (estado !== 'cheio') {
    const regioes = todosElementos.filter((el) => el.tagName.toLowerCase() === 'pf-regiao');
    let achou = regioes.some((reg) => {
      if (!regiaoMostra(reg, estado)) return false;
      if (estado === 'velho') {
        const temConteudo = Array.from(reg.children).some(
          (f) => f instanceof HTMLElement && !f.classList.contains('pf-regiao-estado') && ehVisivel(f)
        );
        return temConteudo;
      }
      return true;
    });
    const inicio = document.querySelector('[data-painel-da-vista="inicio"]');
    const emInicio = Boolean(
      inicio
      && ehVisivel(inicio)
      && !Array.from(inicio.querySelectorAll('pf-regiao')).some(ehVisivel)
    );
    if (!achou && emInicio) {
      const aviso = inicio.querySelector('[data-vista-aviso="inicio"] pf-mudou');
      const listaVistas = inicio.querySelector('.fichario-vistas');
      if (estado === 'erro') {
        const temRecusa = Boolean(
          aviso
          && ehVisivel(aviso)
          && aviso.dataset?.resultado === 'recusado'
          && (aviso.textContent || '').trim().length > 0
        );
        const linkLogin = inicio.querySelector('a[href*="/login"]');
        achou = temRecusa || Boolean(linkLogin && ehVisivel(linkLogin));
      } else if (estado === 'vazio') {
        const salvas = inicio.querySelectorAll('[data-vista-salva]').length;
        achou = Boolean(listaVistas && ehVisivel(listaVistas) && salvas === 0);
      } else if (estado === 'velho') {
        const itens = Array.from(inicio.querySelectorAll('.fichario-vistas > li'));
        achou = itens.some((li) => ehVisivel(li));
      } else if (estado === 'carregando') {
        achou = Boolean(listaVistas && ehVisivel(listaVistas));
      }
    }
    if (!achou) {
      vb5.push({
        elemento: emInicio ? '[data-vista-aviso="inicio"]' : 'pf-regiao',
        medida: emInicio
          ? `estado '${estado}' sem aviso ou estado esperado no Início do Fichário`
          : `estado '${estado}' ausente, oculto ou sem conteúdo anterior preservado na renderização (${regioes.length} pf-regiao encontrada(s))`,
        detalhe: exemplo || subvista || 'tela',
      });
    }
  } else if (exemplo === 'pf-regiao') {
    const regioes = todosElementos.filter((el) => el.tagName.toLowerCase() === 'pf-regiao');
    const achouCheio = regioes.some((reg) => {
      const est = reg.dataset?.estado || reg.getAttribute('estado') || '';
      return est === 'cheio' && ehVisivel(reg) && (reg.innerText || '').trim().length > 0;
    });
    if (!achouCheio) {
      vb5.push({
        elemento: 'pf-regiao',
        medida: "estado 'cheio' sem conteúdo visível em pf-regiao",
        detalhe: exemplo,
      });
    }
  } else if ((document.body?.innerText || '').trim().length === 0) {
    vb5.push({
      elemento: 'body',
      medida: "estado 'cheio' sem texto renderizado visível",
      detalhe: exemplo || 'tela',
    });
  } else if (!exemplo) {
    // A página de exemplo mostra a região em carga de propósito; na tela, a carga que sobra não é o estado cheio.
    for (const el of todosElementos) {
      if (vb5.length >= maxPorCriterio) break;
      if (el.tagName.toLowerCase() !== 'pf-regiao' || !regiaoMostra(el, 'carregando')) continue;
      vb5.push({
        elemento: seletorCurto(el),
        medida: "estado 'cheio' com região ainda carregando depois da espera",
        detalhe: (el.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 60),
      });
    }
  }

  // Miolos que limitam o que se vê de `el`: ele e cada ancestral que rola ou corta. Posição
  // absoluta e fixa escapam do ancestral que não é o bloco de contenção delas. `body` e `html`
  // ficam de fora porque o corte deles passa para a janela.
  const cortesDe = (el) => {
    const cortes = [];
    let posicao = 'static';
    let cur = el;
    while (cur && cur.nodeType === 1 && cur !== document.body && cur !== document.documentElement) {
      const cs = getComputedStyle(cur);
      const contemFixo = cs.transform !== 'none' || cs.filter !== 'none' || cs.perspective !== 'none' ||
        /paint|layout|strict|content/.test(cs.contain || '');
      const contem = posicao === 'fixed'
        ? contemFixo
        : (posicao !== 'absolute' || contemFixo || cs.position !== 'static');
      if (contem) {
        const x = cs.overflowX !== 'visible';
        const y = cs.overflowY !== 'visible';
        const temMiolo = cur instanceof HTMLElement && cs.display !== 'inline' && cs.display !== 'contents';
        if (temMiolo && (x || y)) {
          const rc = cur.getBoundingClientRect();
          const left = rc.left + cur.clientLeft;
          const top = rc.top + cur.clientTop;
          cortes.push({ x, y, left, top, right: left + cur.clientWidth, bottom: top + cur.clientHeight });
        }
        posicao = cs.position;
      }
      cur = cur.assignedSlot || paiAtravessandoShadow(cur);
    }
    return cortes;
  };

  const parteVisivel = (r, cortes) => {
    let { left, top, right, bottom } = r;
    for (const c of cortes) {
      if (c.x) {
        left = Math.max(left, c.left);
        right = Math.min(right, c.right);
      }
      if (c.y) {
        top = Math.max(top, c.top);
        bottom = Math.min(bottom, c.bottom);
      }
    }
    return { left, top, right, bottom, width: right - left, height: bottom - top };
  };

  // Sobreposição real de linhas de texto (usando Range.getClientRects)
  const blocosTexto = [];
  for (const el of todosElementos) {
    if (blocosTexto.length >= 200) break;
    if (!temTextoProprio(el) || !ehVisivel(el)) continue;
    if (temAncestral(el, (c) => c.getAttribute('aria-hidden') === 'true')) continue;
    const csEl = getComputedStyle(el);
    if ((csEl.overflow === 'hidden' || csEl.overflowX === 'hidden') && parseFloat(csEl.textIndent || '0') < -50) continue;
    const cortes = cortesDe(el);
    for (const no of el.childNodes) {
      if (no.nodeType !== 3 || !(no.textContent || '').trim()) continue;
      try {
        const range = document.createRange();
        range.selectNodeContents(no);
        const rects = Array.from(range.getClientRects(), (r) => parteVisivel(r, cortes)).filter((r) => (
          r.width >= 4 && r.height >= 4 && r.right > 0 && r.left >= -2
        ));
        if (rects.length) {
          blocosTexto.push({ el, rects, texto: (no.textContent || '').trim().slice(0, 30) });
        }
      } catch {
        /* ignora range inválido */
      }
      if (blocosTexto.length >= 200) break;
    }
  }

  // Faixas presas (fixed ou sticky) de fundo opaco cobrem o texto que rola por baixo delas.
  // Esse texto não aparece na tela, e o encontro com ele não conta como sobreposição.
  const faixasPresas = todosElementos.filter((el) => {
    if (!ehVisivel(el)) return false;
    const cs = getComputedStyle(el);
    if (cs.position !== 'fixed' && cs.position !== 'sticky') return false;
    return parseCor(cs.backgroundColor)[3] >= 0.999 || cs.backgroundImage !== 'none';
  });
  const dentroDe = (el, faixa) => temAncestral(el, (c) => c === faixa);
  const topoEm = (x, y) => {
    let topo = document.elementFromPoint(x, y);
    while (topo && topo.shadowRoot) {
      const interno = topo.shadowRoot.elementFromPoint(x, y);
      if (!interno || interno === topo) break;
      topo = interno;
    }
    return topo;
  };
  const encobertoPorFaixa = (a, b, ra, rb) => {
    if (!faixasPresas.length) return false;
    const x = (Math.max(ra.left, rb.left) + Math.min(ra.right, rb.right)) / 2;
    const y = (Math.max(ra.top, rb.top) + Math.min(ra.bottom, rb.bottom)) / 2;
    if (x < 0 || y < 0 || x >= window.innerWidth || y >= window.innerHeight) return false;
    const topo = topoEm(x, y);
    if (!topo) return false;
    const faixa = faixasPresas.find((f) => dentroDe(topo, f));
    return Boolean(faixa) && !(dentroDe(a.el, faixa) && dentroDe(b.el, faixa));
  };

  const ancestralComum = (a, b) => a === b || a.contains(b) || b.contains(a);
  const mesmoGrupoInline = (a, b) => {
    const pa = a.parentElement;
    const pb = b.parentElement;
    if (!pa || !pb) return false;
    if (pa === pb) {
      const ca = getComputedStyle(a).display;
      const cb = getComputedStyle(b).display;
      return ca.startsWith('inline') && cb.startsWith('inline');
    }
    return false;
  };

  for (let i = 0; i < blocosTexto.length && vb5.length < maxPorCriterio; i++) {
    for (let j = i + 1; j < blocosTexto.length && vb5.length < maxPorCriterio; j++) {
      const a = blocosTexto[i];
      const b = blocosTexto[j];
      if (ancestralComum(a.el, b.el) || mesmoGrupoInline(a.el, b.el)) continue;
      let colidiu = false;
      for (const ra of a.rects) {
        for (const rb of b.rects) {
          const iw = Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left);
          const ih = Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top);
          if (iw > 4 && ih > 4) {
            if (encobertoPorFaixa(a, b, ra, rb)) continue;
            vb5.push({
              elemento: `${seletorCurto(a.el)} × ${seletorCurto(b.el)}`,
              medida: `sobreposição de caixas de texto (${Math.round(iw)}x${Math.round(ih)}px) entre "${a.texto}" e "${b.texto}"`,
              detalhe: `y=${Math.round(ra.top)}px`,
            });
            colidiu = true;
            break;
          }
        }
        if (colidiu) break;
      }
    }
  }

  return { vb2, vb3, vb4, vb5 };
}
"""


@dataclass(frozen=True, slots=True)
class CombinacaoVisual:
    """Uma combinação concreta (alvo, largura, tema, estado, exemplo/subvista, rota) da rodada."""

    alvo: str
    largura: int
    tema: str
    estado: str
    rota: str = "/"
    exemplo: str | None = None
    subvista: str | None = None
    percorre_abas: bool = False
    aba: str | None = None

    @property
    def rotulo(self) -> str:
        base = self.exemplo or self.subvista or self.alvo
        if self.aba:
            base = f"{base}, aba {self.aba}"
        return f"{base} [{self.largura}px/{self.tema}/{self.estado}]"

    @property
    def recorte_str(self) -> str:
        partes = [
            f"largura={self.largura}",
            f"tema={self.tema}",
            f"estado={self.estado}",
        ]
        if self.exemplo:
            partes.append(f"exemplo={self.exemplo}")
        if self.subvista:
            partes.append(f"subvista={self.subvista}")
        if self.aba:
            partes.append(f"aba={self.aba}")
        return ";".join(partes)

    @property
    def nome_arquivo(self) -> str:
        partes = [self.alvo.replace(":", "-")]
        if self.exemplo:
            partes.append(self.exemplo)
        if self.subvista:
            partes.append(self.subvista)
        if self.aba:
            partes.append(self.aba)
        partes.extend((f"{self.largura}px", self.tema, self.estado))
        return "-".join(partes) + ".png"


@dataclass(frozen=True, slots=True)
class OrigemServida:
    """Origem HTTP efêmera aberta por um `ProvedorOrigemTela` para a rodada atual."""

    url_base: str
    cabecalhos_aplicados: tuple[str, ...] = ()
    atualizar_tema: Callable[[str], None] | None = None
    atualizar_estado: Callable[[str], None] | None = None
    trilha: ColetorTrilhaServidor | None = None
    rota_inicial: Callable[[str, str | None], str] | None = None


@runtime_checkable
class ProvedorOrigemTela(Protocol):
    """Ponto de extensão limpo para plugar origens efêmeras de telas (ex.: #5201)."""

    def suporta(self, alvo_chave: str, recorte: RecorteVisual) -> bool: ...

    def combinacoes(self, alvo_chave: str, recorte: RecorteVisual) -> tuple[CombinacaoVisual, ...]: ...

    def abrir(
        self,
        alvo: AlvoVerificado,
        pacote: PacoteVisualColhido,
        recorte: RecorteVisual,
    ) -> AbstractContextManager[OrigemServida]: ...


def parsear_cabecalhos_conf(caminho: Path | None) -> tuple[tuple[str, str], ...]:
    """Lê diretivas `add_header` de `cabecalhos.conf` sem executar nginx."""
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


def _resolver_arquivo_estatico(raiz_real: Path, rel_limpo: str, *, tentar_index: bool) -> tuple[int, Path | None]:
    rel = rel_limpo.lstrip("/")
    if not rel:
        rel = "index.html"
    candidato = (raiz_real / rel).resolve(strict=False)
    try:
        candidato.relative_to(raiz_real)
    except ValueError:
        return 403, None
    if candidato.is_dir() and tentar_index:
        candidato = (candidato / "index.html").resolve(strict=False)
        try:
            candidato.relative_to(raiz_real)
        except ValueError:
            return 403, None
    if not candidato.is_file():
        return 404, None
    return 200, candidato


def _enviar_bytes_http(
    handler: BaseHTTPRequestHandler,
    corpo: bytes,
    tipo: str,
    cabecalhos: Sequence[tuple[str, str]],
    *,
    enviar_corpo: bool,
) -> None:
    handler.send_response(200)
    handler.send_header("Content-Type", tipo)
    handler.send_header("Content-Length", str(len(corpo)))
    handler.send_header("Cache-Control", "no-store")
    for nome, valor in cabecalhos:
        handler.send_header(nome, valor)
    handler.end_headers()
    if enviar_corpo:
        handler.wfile.write(corpo)


def _subir_servidor_http(
    handler_cls: type[BaseHTTPRequestHandler],
    alvo_chave: str,
) -> tuple[ThreadingHTTPServer, threading.Thread, str]:
    try:
        servidor = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    except OSError as exc:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="servidor-visual",
            recebido=sanitizar_recebido(alvo_chave),
            regra=_REGRA_VISUAL_TELAS,
            cura=f"falha ao iniciar servidor local efêmero em 127.0.0.1: {exc}",
        ) from exc
    porta = int(servidor.server_address[1])
    thread = threading.Thread(
        target=servidor.serve_forever,
        kwargs={"poll_interval": 0.1},
        daemon=True,
    )
    thread.start()
    return servidor, thread, f"http://127.0.0.1:{porta}"


def _encerrar_servidor_http(servidor: ThreadingHTTPServer, thread: threading.Thread) -> None:
    servidor.shutdown()
    servidor.server_close()
    thread.join(timeout=2.0)


_CAMINHO_DO_EDITOR = "/editor-de-diagramas/index.html"
_EXEMPLO_DO_EDITOR = "/pf-editor-diagrama.html"
# O editor real só aceita quadro da origem da casa, e a conferência roda noutra origem.
_PAGINA_NO_LUGAR_DO_EDITOR = (
    '<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">'
    '<meta name="color-scheme" content="light dark"><title>Editor de diagramas</title></head>'
    "<body><p>Aqui abre o editor de diagramas da casa. A conferência visual não o alcança.</p></body></html>"
).encode()


def _liberar_quadro_do_editor(cabecalhos: Sequence[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    """Soma à política da página o quadro da própria origem, como a borda faz na tela que usa o editor."""
    return tuple(
        (nome, f"{valor.rstrip('; ')}; frame-src 'self'")
        if nome.lower() == "content-security-policy" and "frame-src" not in valor
        else (nome, valor)
        for nome, valor in cabecalhos
    )


class ProvedorExemplosTaipa:
    """Serve páginas de exemplo (`pf-*`, `layout`, `index`) sob `tela:hub` em modo somente leitura."""

    def suporta(self, alvo_chave: str, recorte: RecorteVisual) -> bool:
        return alvo_chave == "tela:hub" and bool(recorte.exemplos)

    def combinacoes(self, alvo_chave: str, recorte: RecorteVisual) -> tuple[CombinacaoVisual, ...]:
        itens: list[CombinacaoVisual] = []
        for exemplo in recorte.exemplos:
            for largura in recorte.larguras:
                for tema in recorte.temas:
                    for estado in recorte.estados:
                        itens.append(
                            CombinacaoVisual(
                                alvo=alvo_chave,
                                largura=largura,
                                tema=tema,
                                estado=estado,
                                rota=f"/{exemplo}.html",
                                exemplo=exemplo,
                            )
                        )
        return tuple(itens)

    @contextmanager
    def abrir(
        self,
        alvo: AlvoVerificado,
        pacote: PacoteVisualColhido,
        recorte: RecorteVisual,
    ) -> Iterator[OrigemServida]:
        for estado in recorte.estados:
            validar_estado_aplicavel(alvo.chave, estado, recorte.exemplos)
        if pacote.dir_exemplo is None or not pacote.dir_exemplo.is_dir():
            raise Recusa(
                3,
                "dependencia-sem-resposta",
                onde="coleta-visual",
                recebido=sanitizar_recebido(alvo.chave),
                regra=_REGRA_VISUAL_TELAS,
                cura="pacote visual sem diretório de exemplo montado",
            )
        raiz_real = pacote.dir_exemplo.resolve()
        cabecalhos = parsear_cabecalhos_conf(pacote.cabecalhos_conf)
        trilha = ColetorTrilhaServidor()

        class _HandlerExemplos(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                del format, args

            def _recusar_escrita(self) -> None:
                caminho = unquote(urlsplit(self.path).path)
                metodo = str(self.command or "POST").upper()
                trilha.registrar_escrita_bloqueada(
                    metodo, caminho, 405, f"método {metodo} recusado no servidor de exemplos"
                )
                self.send_response(405)
                self.send_header("Allow", "GET, HEAD")
                self.end_headers()

            do_POST = _recusar_escrita
            do_PUT = _recusar_escrita
            do_PATCH = _recusar_escrita
            do_DELETE = _recusar_escrita

            def _servir(self, *, enviar_corpo: bool) -> None:
                caminho = unquote(urlsplit(self.path).path)
                if caminho == _CAMINHO_DO_EDITOR:
                    trilha.registrar_requisicao("GET" if enviar_corpo else "HEAD", caminho, 200, "envelope")
                    _enviar_bytes_http(
                        self, _PAGINA_NO_LUGAR_DO_EDITOR, _TIPOS_CONTEUDO[".html"], (), enviar_corpo=enviar_corpo
                    )
                    return
                status, arq = _resolver_arquivo_estatico(raiz_real, caminho, tentar_index=False)
                trilha.registrar_requisicao("GET" if enviar_corpo else "HEAD", caminho, status, "estatico")
                if status != 200 or arq is None:
                    self.send_response(status)
                    self.end_headers()
                    return
                corpo = arq.read_bytes()
                tipo = _TIPOS_CONTEUDO.get(arq.suffix.lower(), "application/octet-stream")
                cabs_ef = cabecalhos_para_caminho(caminho, cabecalhos)
                if caminho == _EXEMPLO_DO_EDITOR:
                    cabs_ef = _liberar_quadro_do_editor(cabs_ef)
                _enviar_bytes_http(self, corpo, tipo, cabs_ef, enviar_corpo=enviar_corpo)

            def do_GET(self) -> None:
                self._servir(enviar_corpo=True)

            def do_HEAD(self) -> None:
                self._servir(enviar_corpo=False)

        servidor, thread, url_base = _subir_servidor_http(_HandlerExemplos, alvo.chave)
        try:
            yield OrigemServida(
                url_base=url_base,
                cabecalhos_aplicados=tuple(nome for nome, _ in cabecalhos),
                trilha=trilha,
            )
        finally:
            _encerrar_servidor_http(servidor, thread)


class ProvedorServidorDasTelas:
    """Serve as quatro telas do servidor das telas (`hub`, `lousa`, `casa`, `figuras`) em 127.0.0.1."""

    def suporta(self, alvo_chave: str, recorte: RecorteVisual) -> bool:
        if alvo_chave not in TELAS_SERVIDOR_ASGI:
            return False
        return not (alvo_chave == "tela:hub" and recorte.exemplos)

    def combinacoes(self, alvo_chave: str, recorte: RecorteVisual) -> tuple[CombinacaoVisual, ...]:
        subvistas: tuple[str | None, ...] = (
            tuple(recorte.subvistas)
            if alvo_chave in ("tela:lousa", "tela:casa", "tela:figuras") and recorte.subvistas
            else (None,)
        )
        itens: list[CombinacaoVisual] = []
        for subvista in subvistas:
            rota_base = {
                "tela:hub": "/",
                "tela:lousa": ROTAS_SUBVISTA_LOUSA.get(subvista or "cadeiras", "/lousa/"),
                "tela:casa": ROTAS_SUBVISTA_CASA.get(subvista or "catalogo", "/catalogo"),
                "tela:figuras": "/figuras/",
            }.get(alvo_chave, "/")
            for largura in recorte.larguras:
                for tema in recorte.temas:
                    for estado in recorte.estados:
                        itens.append(
                            CombinacaoVisual(
                                alvo=alvo_chave,
                                largura=largura,
                                tema=tema,
                                estado=estado,
                                rota=rota_base,
                                subvista=subvista,
                            )
                        )
        return tuple(itens)

    @contextmanager
    def abrir(
        self,
        alvo: AlvoVerificado,
        pacote: PacoteVisualColhido,
        recorte: RecorteVisual,
    ) -> Iterator[OrigemServida]:
        with abrir_servidor_das_telas(
            alvo_chave=alvo.chave,
            pacote=pacote,
            recorte=recorte,
        ) as srv:
            yield OrigemServida(
                url_base=srv.url_base,
                cabecalhos_aplicados=srv.cabecalhos_aplicados,
                atualizar_tema=srv.atualizar_tema,
                atualizar_estado=srv.atualizar_estado,
                trilha=srv.trilha,
                rota_inicial=srv.rota_inicial_sugerida,
            )


class ProvedorRastreador:
    """Serve `tela:rastreador` por sub-vista com proxy somente GET sobre os contratos de onde ela lê."""

    def suporta(self, alvo_chave: str, recorte: RecorteVisual) -> bool:
        del recorte
        return alvo_chave == "tela:rastreador"

    def combinacoes(self, alvo_chave: str, recorte: RecorteVisual) -> tuple[CombinacaoVisual, ...]:
        subvistas = recorte.subvistas or ("quadros",)
        itens: list[CombinacaoVisual] = []
        for subvista in subvistas:
            for largura in recorte.larguras:
                for tema in recorte.temas:
                    for estado in recorte.estados:
                        itens.append(
                            CombinacaoVisual(
                                alvo=alvo_chave,
                                largura=largura,
                                tema=tema,
                                estado=estado,
                                rota=f"/{subvista}",
                                subvista=subvista,
                                percorre_abas=subvista == "quadros" and largura <= LARGURA_CELULAR,
                            )
                        )
        return tuple(itens)

    @contextmanager
    def abrir(
        self,
        alvo: AlvoVerificado,
        pacote: PacoteVisualColhido,
        recorte: RecorteVisual,
    ) -> Iterator[OrigemServida]:
        del alvo
        with abrir_servidor_rastreador(
            pacote=pacote,
            recorte=recorte,
        ) as srv:
            yield OrigemServida(
                url_base=srv.url_base,
                cabecalhos_aplicados=srv.cabecalhos_aplicados,
                atualizar_tema=srv.atualizar_tema,
                atualizar_estado=srv.atualizar_estado,
                trilha=srv.trilha,
                rota_inicial=srv.rota_inicial_sugerida,
            )


PROVEDORES_ORIGEM_TELA: tuple[ProvedorOrigemTela, ...] = (
    ProvedorExemplosTaipa(),
    ProvedorServidorDasTelas(),
    ProvedorRastreador(),
)


def selecionar_provedor_tela(
    alvo_chave: str,
    recorte: RecorteVisual | None,
    provedores: Sequence[ProvedorOrigemTela] = PROVEDORES_ORIGEM_TELA,
) -> ProvedorOrigemTela | None:
    """Devolve o primeiro provedor habilitado para `(alvo_chave, recorte)`, ou `None`."""
    if recorte is None:
        return None
    for prov in provedores:
        if prov.suporta(alvo_chave, recorte):
            return prov
    return None


def _restante_ms(limite_mono: float, alvo_chave: str) -> int:
    restante = limite_mono - time.monotonic()
    if restante <= 0.0:
        raise Recusa(
            5,
            "tempo-esgotado",
            onde="navegador",
            recebido=sanitizar_recebido(alvo_chave),
            regra=_REGRA_VISUAL_TELAS,
            cura="o navegador sem tela excedeu o prazo da conferência visual",
        )
    return max(_MIN_TIMEOUT_MS, int(restante * 1000))


def _cura_criterio(prefixo: str, numero: int) -> str:
    eh_prod = prefixo == "VP"
    curas = {
        1: (
            "corrija o empacotamento em bancada e promova nova revisão, ou volte à revisão anterior"
            if eh_prod
            else "corrija o caminho, o ativo compilado ou o erro de execução na bancada e recompile"
        ),
        2: (
            "ajuste os tokens de espaço ou o layout na bancada e promova nova revisão"
            if eh_prod
            else "ajuste os tokens de espaço, o molde ou as regras de `@layer taipa` e `@layer tela`"
        ),
        3: (
            "corrija os tokens semânticos em `src/tokens.css` nos dois temas e promova nova revisão"
            if eh_prod
            else "ajuste os tokens semânticos em `src/tokens.css` nos dois temas e reconfira"
        ),
        4: (
            "amplie a área clicável ou ajuste o deslocamento sob `pf-casca` e promova nova revisão"
            if eh_prod
            else "amplie a área clicável ou ajuste o deslocamento sob `pf-casca`"
        ),
        5: (
            "restaure o estado em `pf-regiao` ou corrija o layout na bancada e promova nova revisão"
            if eh_prod
            else "restaure o estado em `pf-regiao` ou corrija o fluxo de layout da tela"
        ),
        6: (
            "inspecione as capturas da revisão publicada e confirme que correspondem ao aprovado na bancada"
            if eh_prod
            else "inspecione as capturas devolvidas nos temas claro e escuro e corrija desequilíbrio de espaço, peso ou alinhamento antes de promover"
        ),
    }
    return curas[numero]


def _apontamento_criterio(
    prefixo: str,
    numero: int,
    alvo_chave: str,
    lugar: str,
    exigencia: str,
    *,
    severidade: str = "bloqueante",
) -> Apontamento:
    return Apontamento(
        item=f"{prefixo}{numero}",
        alvo=alvo_chave,
        lugar=lugar,
        exigencia=exigencia,
        severidade="aviso" if severidade == "aviso" else "bloqueante",
        cura=_cura_criterio(prefixo, numero),
    )


def _converter_medicoes_em_apontamentos(
    medicoes: dict[str, Any],
    *,
    prefixo: str,
    alvo_chave: str,
    tag: str,
) -> list[Apontamento]:
    saida: list[Apontamento] = []
    mapa = (("vb2", 2), ("vb3", 3), ("vb4", 4), ("vb5", 5))
    for chave, numero in mapa:
        for achado in medicoes.get(chave) or ():
            elem = str(achado.get("elemento") or "pagina")
            medida = str(achado.get("medida") or "").strip()
            detalhe = str(achado.get("detalhe") or "").strip()
            texto = f"{medida} ({detalhe})" if detalhe else medida
            saida.append(
                _apontamento_criterio(
                    prefixo,
                    numero,
                    alvo_chave,
                    f"{tag} · {elem}",
                    texto or f"divergência detectada em {elem}",
                )
            )
    return saida


@dataclass(frozen=True, slots=True)
class _ContextoExecucaoTelas:
    prefixo: str
    quesito_str: str
    motor: str
    versao_serv: str
    versao_regua: str
    limite_mono: float


def _aguardar_leituras_iniciais(
    pag: Any,
    *,
    req_em_voo: set[Any],
    ultima_atividade: list[float],
    limite_mono: float,
) -> None:
    """Aguarda com teto curto a conclusão das leituras iniciais após `load`.

    Acompanha o evento `response` (que fecha na entrega dos cabeçalhos, mesmo quando a tela
    não drena o corpo de respostas 503) em vez de `networkidle`, evitando retenção prolongada.
    """
    agora = time.monotonic()
    restante_rodada = limite_mono - agora - _MIN_PRAZO_S
    if restante_rodada <= 0.0:
        return
    teto = agora + min(_TETO_ESPERA_LEITURAS_S, restante_rodada)
    while True:
        agora = time.monotonic()
        if not req_em_voo and (agora - ultima_atividade[0]) >= _QUIETUDE_LEITURAS_S:
            return
        if agora >= teto:
            return
        passo_ms = max(25, min(60, int((teto - agora) * 1000)))
        pag.wait_for_timeout(passo_ms)


def _eh_503_simulado_no_console(texto: str) -> bool:
    """Diz se o erro de console é o 503 que o servidor local devolve de propósito no estado de erro."""
    if "status of 503" in texto:
        return True
    achado = _RE_503_DO_HTMX.search(texto)
    return achado is not None and not urlsplit(achado["rota"]).path.startswith("/taipa/")


def _resolver_rota_combinacao(origem: OrigemServida, comb: CombinacaoVisual) -> str:
    rota = (
        origem.rota_inicial(comb.estado, comb.subvista)
        if origem.rota_inicial is not None
        else comb.rota
    )
    if (
        comb.alvo == "tela:casa"
        and (comb.subvista or "catalogo") in _SUBVISTAS_CASA_COM_BUSCA_NO_CELULAR
        and comb.largura <= LARGURA_CELULAR
        and comb.estado in _ESTADOS_QUE_PEDEM_BUSCA_NO_CELULAR
    ):
        return f"{rota}?busca={_TERMO_BUSCA_CELULAR}"
    return rota


def _so_o_que_e_novo(medicoes: dict[str, Any], ja_medidas: set[tuple[str, str, str]]) -> dict[str, Any]:
    """Tira o que outra aba da mesma página já acusou, porque o alto da tela é o mesmo em todas."""
    novas: dict[str, Any] = {}
    for criterio, achados in medicoes.items():
        novas[criterio] = []
        for achado in achados or ():
            marca = (criterio, str(achado.get("elemento")), str(achado.get("medida")))
            if marca not in ja_medidas:
                ja_medidas.add(marca)
                novas[criterio].append(achado)
    return novas


def _medir_e_fotografar(
    pag: Any,
    comb: CombinacaoVisual,
    gravador: GravadorManifestoCapturas,
    ctx: _ContextoExecucaoTelas,
    ja_medidas: set[tuple[str, str, str]],
) -> tuple[list[Apontamento], str | None]:
    """Mede a página como ela está e grava a foto; devolve os apontamentos novos e o nome do arquivo."""
    medicoes = pag.evaluate(
        _JS_MEDIR_TELA,
        {
            "largura": comb.largura,
            "tema": comb.tema,
            "estado": comb.estado,
            "exemplo": comb.exemplo or "",
            "subvista": comb.subvista or "",
        },
    )
    apontamentos = _converter_medicoes_em_apontamentos(
        _so_o_que_e_novo(medicoes, ja_medidas),
        prefixo=ctx.prefixo,
        alvo_chave=comb.alvo,
        tag=comb.rotulo,
    )
    png_bytes = pag.screenshot(
        full_page=True,
        type="png",
        timeout=_restante_ms(ctx.limite_mono, comb.alvo),
    )
    captura = gravador.registrar_bytes(
        comb.nome_arquivo,
        png_bytes,
        recorte_item=comb.recorte_str,
        rotulo=comb.rotulo,
    )
    return apontamentos, captura.arquivo if captura is not None else None


def _percorrer_abas(
    pag: Any,
    comb: CombinacaoVisual,
    gravador: GravadorManifestoCapturas,
    ctx: _ContextoExecucaoTelas,
    espera: dict[str, str],
) -> tuple[list[Apontamento], dict[str, str | None]]:
    """Mede e fotografa a aba aberta e depois cada uma das outras, na ordem da barra.

    Sem barra à vista, como nos estados em que a região esconde o quadro, devolve uma foto só.
    """
    abas = pag.evaluate(_JS_LER_ABAS, _SELETOR_ABAS_DO_QUADRO) if comb.percorre_abas else []
    ja_medidas: set[tuple[str, str, str]] = set()
    apontamentos: list[Apontamento] = []
    capturas: dict[str, str | None] = {}
    for posicao, aba in enumerate(abas or [None]):
        comb_aba = replace(comb, aba=aba)
        if posicao:
            abriu = pag.evaluate(
                _JS_ESCOLHER_ABA,
                {"seletor": _SELETOR_ABAS_DO_QUADRO, "nome": aba, "prazoMs": _PRAZO_TROCA_DE_ABA_MS},
            )
            if not abriu:
                apontamentos.append(
                    _apontamento_criterio(ctx.prefixo, 1, comb.alvo, comb_aba.rotulo, f"a aba '{aba}' não abriu")
                )
                continue
            pag.evaluate(_JS_AGUARDAR_ESTABILIDADE, espera)
        novos, arquivo = _medir_e_fotografar(pag, comb_aba, gravador, ctx, ja_medidas)
        apontamentos.extend(novos)
        capturas[aba or ""] = arquivo
    return apontamentos, capturas


def _avaliar_combinacao_tela(
    nav: Any,
    origem: OrigemServida,
    comb: CombinacaoVisual,
    gravador: GravadorManifestoCapturas,
    ctx: _ContextoExecucaoTelas,
) -> tuple[list[Apontamento], dict[str, Any]]:
    if origem.atualizar_tema is not None:
        origem.atualizar_tema(comb.tema)
    if origem.atualizar_estado is not None:
        origem.atualizar_estado(comb.estado)

    rota_efetiva = _resolver_rota_combinacao(origem, comb)
    tag = comb.rotulo
    prefixo = ctx.prefixo
    apontamentos: list[Apontamento] = []
    recursos_200: list[str] = []
    chamadas_bloqueadas: list[dict[str, str]] = []
    req_em_voo: set[Any] = set()
    ultima_atividade = [time.monotonic()]
    violacoes_antes = len(origem.trilha.violacoes_bloqueantes()) if origem.trilha is not None else 0

    contexto = nav.new_context(
        viewport={"width": comb.largura, "height": ALTURA_VIEWPORT},
        color_scheme="dark" if comb.tema == "escuro" else "light",
        device_scale_factor=ESCALA_CELULAR if comb.largura <= LARGURA_CELULAR else ESCALA_MESA,
    )
    try:
        contexto.add_init_script(f"({_JS_APLICAR_TEMA_INIT})({json.dumps(comb.tema)});")

        def _ao_iniciar_req(req: Any) -> None:
            url = str(req.url or "")
            if url == origem.url_base or url.startswith(f"{origem.url_base}/"):
                req_em_voo.add(req)
                ultima_atividade[0] = time.monotonic()

        def _filtrar_origem(rota: Any) -> None:
            url = str(rota.request.url or "")
            metodo = str(rota.request.method or "GET").upper()
            na_origem = url == origem.url_base or url.startswith((f"{origem.url_base}/", "data:"))
            if not na_origem:
                motivo = f"requisição bloqueada fora da origem local: {url}"
                chamadas_bloqueadas.append({"metodo": metodo, "url": url, "motivo": motivo})
                apontamentos.append(_apontamento_criterio(prefixo, 1, comb.alvo, tag, motivo))
                rota.abort("blockedbyclient")
                return
            if metodo not in ("GET", "HEAD"):
                motivo = f"método de escrita bloqueado no navegador: {metodo} {urlsplit(url).path}"
                chamadas_bloqueadas.append({"metodo": metodo, "url": url, "motivo": motivo})
                apontamentos.append(_apontamento_criterio(prefixo, 1, comb.alvo, tag, motivo))
                rota.abort("blockedbyclient")
                return
            rota.continue_()

        def _tratar_resposta(resp: Any) -> None:
            req_em_voo.discard(resp.request)
            ultima_atividade[0] = time.monotonic()
            caminho_resp = urlsplit(resp.url).path
            if 200 <= resp.status < 400:
                recursos_200.append(caminho_resp)
                return
            if comb.estado == "erro" and resp.status == 503 and not caminho_resp.startswith("/taipa/"):
                return
            apontamentos.append(
                _apontamento_criterio(
                    prefixo,
                    1,
                    comb.alvo,
                    tag,
                    f"HTTP {resp.status} em {caminho_resp}",
                )
            )

        def _tratar_console(msg: Any) -> None:
            if msg.type != "error":
                return
            texto_msg = str(msg.text or "")
            if comb.estado == "erro" and _eh_503_simulado_no_console(texto_msg):
                return
            apontamentos.append(
                _apontamento_criterio(prefixo, 1, comb.alvo, tag, f"erro de console: {texto_msg}")
            )

        def _tratar_falha_req(req: Any) -> None:
            req_em_voo.discard(req)
            ultima_atividade[0] = time.monotonic()
            url = str(req.url or "")
            if url.startswith(f"{origem.url_base}/") and not any(
                cb["url"] == url for cb in chamadas_bloqueadas
            ):
                apontamentos.append(
                    _apontamento_criterio(
                        prefixo, 1, comb.alvo, tag, f"falha de recurso em {urlsplit(url).path}"
                    )
                )

        contexto.route("**/*", _filtrar_origem)
        pag = contexto.new_page()
        pag.on("request", _ao_iniciar_req)
        pag.on("response", _tratar_resposta)
        pag.on("console", _tratar_console)
        pag.on(
            "pageerror",
            lambda exc: apontamentos.append(
                _apontamento_criterio(prefixo, 1, comb.alvo, tag, f"exceção de página: {exc}")
            ),
        )
        pag.on("requestfailed", _tratar_falha_req)

        url_alvo = f"{origem.url_base}{rota_efetiva}"
        pag.goto(url_alvo, wait_until="load", timeout=_restante_ms(ctx.limite_mono, comb.alvo))
        if origem.trilha is not None:
            origem.trilha.verificar_erro_fatal()
        _aguardar_leituras_iniciais(
            pag,
            req_em_voo=req_em_voo,
            ultima_atividade=ultima_atividade,
            limite_mono=ctx.limite_mono,
        )
        if origem.trilha is not None:
            origem.trilha.verificar_erro_fatal()
        espera = {"tema": comb.tema, "exemplo": comb.exemplo or "", "estado": comb.estado}
        info = pag.evaluate(_JS_AGUARDAR_ESTABILIDADE, espera)
        estados_regioes = pag.evaluate(
            _JS_PREPARAR_ESTADO,
            {
                "alvo": comb.alvo,
                "estado": comb.estado,
                "horaPadrao": HORA_CONTRATUAL_VELHO,
                "subvista": comb.subvista or "",
            },
        )
        medidos, capturas = _percorrer_abas(pag, comb, gravador, ctx, espera)
        apontamentos.extend(medidos)
    finally:
        contexto.close()

    if origem.trilha is not None:
        origem.trilha.verificar_erro_fatal()
        violacoes_atuais = origem.trilha.violacoes_bloqueantes()
        for viol_msg in violacoes_atuais[violacoes_antes:]:
            apontamentos.append(_apontamento_criterio(prefixo, 1, comb.alvo, tag, viol_msg))

    for req_path in ("/pf-ui.css", "/pf-ui.js"):
        if req_path not in recursos_200 and f"/taipa{req_path}" not in recursos_200:
            apontamentos.append(
                _apontamento_criterio(
                    prefixo,
                    1,
                    comb.alvo,
                    tag,
                    f"ativo obrigatório não carregou com HTTP 200: {req_path}",
                )
            )
    if not info.get("definido") or int(info.get("montados") or 0) <= 0:
        nome_el = comb.exemplo or "pf-casca"
        apontamentos.append(
            _apontamento_criterio(
                prefixo,
                1,
                comb.alvo,
                tag,
                f"elemento '{nome_el}' não montou no DOM",
            )
        )

    return apontamentos, {
        "combinacao": tag,
        "rota": rota_efetiva,
        "recursos_200": sorted(set(recursos_200)),
        "montagem": info,
        "estados_regioes": estados_regioes,
        "chamadas_bloqueadas": chamadas_bloqueadas,
        "captura": next(iter(capturas.values()), None),
        "capturas_por_aba": {aba: arquivo for aba, arquivo in capturas.items() if aba},
    }


def _montar_item_inconclusivo(
    alvo: AlvoVerificado,
    ctx: _ContextoExecucaoTelas,
    retrato_colhido: str,
    recorte_txt: str,
) -> VereditoItem:
    pacote = alvo.pacote_visual
    bloqueantes = tuple(f"{ctx.prefixo}{i}" for i in range(1, 6))
    leitura = f"{ctx.prefixo}6"
    return VereditoItem(
        alvo=alvo.chave,
        resultado="nao-sei",
        constatacao="inconclusivo",
        apontamentos=(),
        modo="enquadrou",
        quesito=ctx.quesito_str,
        motor=ctx.motor,
        versao_servico=ctx.versao_serv,
        versao_regua=ctx.versao_regua,
        nao_julgados=(*bloqueantes, leitura),
        contexto=(
            f"pacote colhido ({recorte_txt}); provedor de renderização local desta tela "
            "pendente de #5201"
        ),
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


def _julgar_alvo_no_navegador(
    nav: Any,
    alvo: AlvoVerificado,
    provedor: ProvedorOrigemTela,
    gravador: GravadorManifestoCapturas,
    ctx: _ContextoExecucaoTelas,
) -> VereditoItem:
    pacote = alvo.pacote_visual
    recorte = alvo.recorte
    if pacote is None or recorte is None:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="coleta-visual",
            recebido=sanitizar_recebido(alvo.chave),
            regra=_REGRA_VISUAL_TELAS,
            cura="pacote visual ou recorte ausente antes do julgamento",
        )
    bloqueantes = tuple(f"{ctx.prefixo}{i}" for i in range(1, 6))
    leitura = f"{ctx.prefixo}6"
    retrato_colhido = pacote.retrato_com_recorte(recorte)
    recorte_txt = recorte.assinatura()
    apontamentos: list[Apontamento] = []
    combinacoes_resumo: list[dict[str, Any]] = []
    trilha_resumo: dict[str, Any] = {}
    with provedor.abrir(alvo, pacote, recorte) as origem:
        for comb in provedor.combinacoes(alvo.chave, recorte):
            aps, resumo_comb = _avaliar_combinacao_tela(nav, origem, comb, gravador, ctx)
            apontamentos.extend(aps)
            combinacoes_resumo.append(resumo_comb)
        cabecalhos_aplicados = list(origem.cabecalhos_aplicados)
        if origem.trilha is not None:
            origem.trilha.verificar_erro_fatal()
            trilha_resumo = origem.trilha.resumo()
    chamadas_bloqueadas_total = [
        cb
        for item in combinacoes_resumo
        for cb in (item.get("chamadas_bloqueadas") or ())
    ]
    apontamentos.append(
        _apontamento_criterio(
            ctx.prefixo,
            6,
            alvo.chave,
            recorte_txt,
            "composição, hierarquia tipográfica e alinhamento aguardam leitura visual das capturas",
            severidade="aviso",
        )
    )
    tem_bloq = any(ap.severidade == "bloqueante" for ap in apontamentos)
    return VereditoItem(
        alvo=alvo.chave,
        resultado="nao" if tem_bloq else "sim",
        constatacao="divergente" if tem_bloq else "conforme",
        apontamentos=tuple(apontamentos),
        modo="enquadrou",
        quesito=ctx.quesito_str,
        motor=ctx.motor,
        versao_servico=ctx.versao_serv,
        versao_regua=ctx.versao_regua,
        nao_julgados=(leitura,),
        contexto=(
            f"julgado no Chromium ({recorte_txt}): "
            f"{'divergente em bloqueante' if tem_bloq else 'bloqueantes atendidos'}; "
            f"{leitura} para leitura"
        ),
        metodo="deterministico",
        retrato_colhido=retrato_colhido,
        servido={
            "recorte": recorte.como_dict(),
            "card": alvo.card or None,
            "sujeito": pacote.sujeito or None,
            "pacote": pacote.como_dict(),
            "digests": dict(pacote.digests),
            "criterios_julgados": list(bloqueantes),
            "abstencoes_bloqueantes": [],
            "leitura_pendente": [leitura],
            "navegador_aberto": True,
            "cabecalhos_aplicados": cabecalhos_aplicados,
            "trilha": trilha_resumo,
            "chamadas_bloqueadas": chamadas_bloqueadas_total,
            "combinacoes": combinacoes_resumo,
            **gravador.como_resumo(),
        },
    )


def _executar_alvos_no_navegador(
    pares_execucao: Sequence[tuple[AlvoVerificado, ProvedorOrigemTela]],
    gravador: GravadorManifestoCapturas,
    ctx: _ContextoExecucaoTelas,
    chromium: Path,
) -> dict[str, VereditoItem]:
    try:
        from playwright.sync_api import (
            Error as PlaywrightError,
            TimeoutError as PlaywrightTimeoutError,
            sync_playwright,
        )
    except ImportError as exc:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="navegador",
            recebido="playwright",
            regra=_REGRA_VISUAL_TELAS,
            cura=f"playwright indisponível no ambiente do verificador: {exc}",
        ) from exc

    alvo_ref = pares_execucao[0][0].chave
    resultados: dict[str, VereditoItem] = {}

    with trava_vaga_visual(
        alvo_ref,
        prazo_restante_s=max(0.0, ctx.limite_mono - time.monotonic()),
    ):
        nav: Any = None
        try:
            with sync_playwright() as pw:
                nav = pw.chromium.launch(
                    executable_path=str(chromium),
                    timeout=_restante_ms(ctx.limite_mono, alvo_ref),
                )
                for alvo, provedor in pares_execucao:
                    resultados[alvo.chave] = _julgar_alvo_no_navegador(
                        nav, alvo, provedor, gravador, ctx
                    )
        except Recusa as exc:
            if exc.saida == 5 and resultados:
                raise ErroVerificacaoParcial(exc, tuple(resultados.values())) from exc
            raise
        except PlaywrightTimeoutError as exc:
            recusa = Recusa(
                5,
                "tempo-esgotado",
                onde="navegador",
                recebido=sanitizar_recebido(alvo_ref),
                regra=_REGRA_VISUAL_TELAS,
                cura=f"prazo excedido ao julgar tela no Chromium: {exc}",
            )
            if resultados:
                raise ErroVerificacaoParcial(recusa, tuple(resultados.values())) from exc
            raise recusa from exc
        except (PlaywrightError, OSError, RuntimeError) as exc:
            raise Recusa(
                3,
                "dependencia-sem-resposta",
                onde="navegador",
                recebido=str(chromium),
                regra=_REGRA_VISUAL_TELAS,
                cura=f"falha ao executar conferência visual de tela no Chromium: {exc}",
            ) from exc
        finally:
            if nav is not None:
                try:
                    nav.close()
                except (PlaywrightError, OSError):
                    pass

    return resultados


def executar_visual_telas(
    regua_casada: ReguaCasada,
    alvos: Sequence[AlvoVerificado],
    ambiente: AmbienteVerificacao,
    *,
    resolver_chromium_fn: Callable[[], Path],
    provedores: Sequence[ProvedorOrigemTela] = PROVEDORES_ORIGEM_TELA,
) -> tuple[VereditoItem, ...]:
    """Julga telas e exemplos da Taipa em instância única de Chromium sob trava por host."""
    alvo_ref = alvos[0].chave if alvos else "tela"
    sujeitos_pacote = [
        a.pacote_visual.sujeito
        for a in alvos
        if a.pacote_visual is not None and a.pacote_visual.sujeito
    ]
    if sujeitos_pacote:
        exigir_sujeito_visual({"PF_SUJEITO": sujeitos_pacote[0]}, recebido=alvo_ref)
    else:
        exigir_sujeito_visual(None, recebido=alvo_ref)
    ctx = _ContextoExecucaoTelas(
        prefixo="VB" if REGUA_CONFERIR_TELAS_BANCADA in regua_casada.chaves else "VP",
        quesito_str=", ".join(regua_casada.chaves),
        motor=regua_casada.servico or _SERVICO_VISUAL_PADRAO,
        versao_serv=resolver_versao_servico_real(),
        versao_regua=regua_casada.reguas[0].versao if regua_casada.reguas else "1",
        limite_mono=time.monotonic() + max(_MIN_PRAZO_S, float(ambiente.prazo_s)),
    )

    pares_execucao: list[tuple[AlvoVerificado, ProvedorOrigemTela]] = []
    for alvo in alvos:
        prov = selecionar_provedor_tela(alvo.chave, alvo.recorte, provedores)
        if prov is not None:
            pares_execucao.append((alvo, prov))

    julgados_nav: dict[str, VereditoItem] = {}
    if pares_execucao:
        assinatura_rodada = ";".join(
            f"{a.chave}({a.recorte.assinatura() if a.recorte else 'padrao'})"
            for a, _ in pares_execucao
        )
        pasta_capturas = preparar_pasta_capturas()
        gravador = GravadorManifestoCapturas(pasta_capturas, assinatura_rodada)
        chromium = resolver_chromium_fn()
        julgados_nav = _executar_alvos_no_navegador(pares_execucao, gravador, ctx, chromium)

    itens: list[VereditoItem] = []
    for alvo in alvos:
        if alvo.chave in julgados_nav:
            itens.append(julgados_nav[alvo.chave])
            continue
        pacote = alvo.pacote_visual
        retrato_colhido = (
            pacote.retrato_com_recorte(alvo.recorte)
            if pacote is not None
            else compor_retrato_colhido(alvo.sha or alvo.versao or "vigente", alvo.recorte)
        )
        recorte_txt = alvo.recorte.assinatura() if alvo.recorte is not None else "sem-recorte"
        itens.append(_montar_item_inconclusivo(alvo, ctx, retrato_colhido, recorte_txt))
    return tuple(itens)
