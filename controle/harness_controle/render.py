# render — HTML por bloco, fiel às classes CSS dos wireframes de produto,
# consumindo o release platafirma/ui (que traz os tokens e a casca dentro).
# capacidade: expediente
# dono: ti
"""Sem framework de front, sem build, sem bundler. Revalidação de 60s é
`<meta http-equiv="refresh">`, não fetch/poll; "Atualizar" é um link comum pro
próprio path. As duas ações (despachar recado, reiniciar) são
`<form method="post">` puros, POST-redirect-GET.

O único JavaScript da página é o `pf-ui.js` do release, que registra a casca
comum `pf-casca` (usada aqui em modo `sem-api`, sem chamadas `/api/*` e com
troca de tema apenas em memória da página). O conteúdo do painel segue em HTML
renderizado no servidor, estilizado em `tela.css` sob `@layer tela`.

Princípio que governa cada função de render: ausência de dado se
desenha como ausência, nunca como saúde. `0` e `—` nunca colapsam.
"""

from __future__ import annotations

import html
import re
import time
from typing import Any

from harness_controle.md_render import (
    contagem_mesa,
    md_seguro,
    render_mesa,
)

# Conteudo LIVRE (persona, mesa, caderno), escrito pela cadeira, nao passa por
# `_esc()` cru — despejava tudo grudado, a "linguica" da tela no celular. O parse
# (Markdown, item de mesa, indice e corpo de caderno) vem de `md_render`, que
# escapa TODO o texto antes de emitir qualquer tag. Rotulo de sistema (nome, chip,
# caminho, sha, numero) segue por `_esc()` cru.

# Camada 1 — o motor de front da PlataFirma (Taipa), entregue pelo servico
# unico em /taipa/ (stack:taipa) na propria origem. pf-ui.css ja traz os tokens
# inteiros, a casca e a ordem `@layer fornecedor, taipa, tela`, e carrega
# fontes e icones por caminho relativo (./fontes/... e ./icones/...).
PF_UI_BASE = "/taipa"
PF_UI_CSS_HREF = f"{PF_UI_BASE}/pf-ui.css"
PF_UI_JS_SRC = f"{PF_UI_BASE}/pf-ui.js"
# Camada 2: tela.css vem DEPOIS de pf-ui.css e encapsula todas as regras locais
# em `@layer tela`, respeitando a cascata e os controles da casca da Taipa.
TELA_HREF = "/estatico/tela.css"
# URL canonica do hub da casa (tela:rastreador) para o botao Inicio da casca.
HUB_INICIO_HREF = "https://tarefas.platafirma.org/"

# A borda que sustenta a tela: o servico do compose, nao o nome curto. O contêiner real
# se chama platafirma-core-cloudflared-1 ou platafirma-core-oauth2-proxy-casa-1; comparar
# por igualdade com «cloudflared»/«oauth2-proxy» deixava todos passarem (#3268).
_BORDA_DA_TELA = re.compile(r"(?:^|-)(?:cloudflared|oauth2-proxy)(?:-|$)")


def sustenta_a_tela(nome: str) -> bool:
    """True se `nome` (contêiner ou servico) e cloudflared ou algum oauth2-proxy."""
    return bool(_BORDA_DA_TELA.search((nome or "").strip().lower()))


def _esc(s: Any) -> str:
    return html.escape(str(s)) if s is not None else ""


def chip(texto: str, papel: str | None = None) -> str:
    cls = f"chip {papel}" if papel else "chip calmo"
    return f'<span class="{cls}" papel="metadado">{_esc(texto)}</span>'


def idade_fmt(segundos: float | None) -> str:
    """`—` é "sem leitura", nunca confundir com "0 s". Zero segundos genuíno
    (leitura literalmente agora) também aparece como valor, não como travessão."""
    if segundos is None:
        return "—"
    segundos = max(0, int(segundos))
    if segundos < 90:
        return f"{segundos} s"
    minutos = segundos // 60
    if minutos < 90:
        return f"{minutos} min"
    horas = minutos // 60
    return f"{horas} h"


def idade_desde(epoch: float | None, agora: float | None = None) -> str:
    if epoch is None:
        return "—"
    agora = time.time() if agora is None else agora
    return idade_fmt(agora - epoch)


def _num(valor: Any) -> str:
    """`0` e `—` nunca colapsam: None vira travessão, 0 vira "0" de verdade."""
    return "—" if valor is None else str(valor)


# --- pacote de cadeira: leitura do que `monta-sessao --json` serve -----------
# A sonda `cadeiras` guarda o pacote CRU de `monta-sessao <c> --json` — uma lista
# `pecas`, cada uma {peca, ref, sha, frescor, tokens, conteudo, motivo}. Nao ha
# "digest" com persona.presente/mesa.disponivel: quem quiser presenca deriva do
# `frescor` da peca. Ler um digest que ninguem produz foi o que pintou toda
# cadeira como ausente/sem-leitura na recepcao.


def _pecas_por_id(pecas: Any) -> dict:
    """Indexa as pecas do pacote por id-base (o trecho antes de `:`; o sufixo
    `:<chapeu>` das pecas de chapeu nao muda o id do documento). Primeira
    ocorrencia vence; peca sem id e ignorada."""
    idx: dict = {}
    for p in pecas or []:
        pid = (p.get("peca") or "").split(":", 1)[0]
        if pid and pid not in idx:
            idx[pid] = p
    return idx


def _fresco(peca: dict | None) -> bool:
    return bool(peca) and peca.get("frescor") == "fresco"


def _acha_peca(idx: dict, candidatos: tuple[str, ...]) -> dict | None:
    for cid in candidatos:
        if cid in idx:
            return idx[cid]
    return None




def _render_chapeu_doc(estado: dict, slug_l: str, chapeu: str) -> str:
    """Documento Chapeu: o texto do chapeu escolhido, lido pelo agregador de `persona ler
    <cadeira> --chapeu <slug>`. Sem leitura e indisponivel se declaram — nunca somem."""
    chave = f"{slug_l}/{chapeu}".lower()
    item = next((i for i in (estado.get("chapeus", {}).get("itens") or [])
                 if (i.get("chapeu") or "").lower() == chave), None)
    if item is None:
        return ('<div class="leitura"><p class="indisponivel" papel="metadado">Chapéu sem leitura — o agregador '
                'ainda não serve o texto deste chapéu.</p></div>')
    if item.get("estado") != "ok":
        return (f'<div class="leitura"><p class="indisponivel" papel="metadado">Chapéu indisponível: '
                f'{_esc(item.get("motivo") or "motivo desconhecido")}.</p></div>')
    carimbo = (
        '<div class="carimbo" papel="metadado">'
        f'<span><b>ref</b> <span class="mono">persona ler {_esc(slug_l)} --chapeu {_esc(chapeu)}</span></span>'
        f'<span><b>lido há</b> {idade_desde(item.get("lido_em"))}</span>'
        "</div>"
    )
    texto = (item.get("dados") or {}).get("texto")
    return f'<div class="leitura">{carimbo}<div class="corpo md" papel="prosa">{md_seguro(texto)}</div></div>'


def _render_caixa_doc(estado: dict, slug_l: str) -> str:
    """Documento Caixa: as cartas da caixa da cadeira, lidas a FRIO pelo agregador
    (`fila ler --tudo`), mais nova primeiro. Caixa vazia, sem leitura e
    indisponivel se declaram — nunca somem, nunca viram saude."""
    bloco = estado.get("caixa_conteudo", {})
    item = next((i for i in (bloco.get("itens") or [])
                 if (i.get("persona") or "").lower() == slug_l), None)
    if item is None:
        return ('<div class="leitura"><p class="indisponivel" papel="metadado">Caixa sem leitura — o '
                'agregador ainda nao serve o conteudo desta caixa.</p></div>')
    if item.get("estado") != "ok":
        return (f'<div class="leitura"><p class="indisponivel" papel="metadado">Caixa indisponível: '
                f'{_esc(item.get("motivo") or "motivo desconhecido")}.</p></div>')
    msgs = item.get("dados") or []
    if not msgs:
        return ('<div class="leitura"><p class="indisponivel" papel="metadado">Caixa vazia — nada nos '
                'últimos 7 dias.</p></div>')
    blocos = []
    for m in msgs:
        cab = (
            '<div class="carimbo" papel="metadado">'
            f'<span><b>de</b> {_esc(m.get("de") or "?")}</span>'
            f'<span><b>tipo</b> {_esc(m.get("tipo") or "?")}</span>'
            f'<span><b>há</b> {idade_fmt(m.get("idade_seg"))}</span>'
            + (f'<span><b>responde</b> <span class="mono">{_esc(m.get("responde"))}</span></span>'
               if m.get("responde") else "")
            + "</div>"
        )
        assunto = f'<h4 papel="texto">{_esc(m.get("assunto") or "(sem assunto)")}</h4>'
        corpo = f'<div class="corpo" papel="prosa">{_esc(m.get("corpo") or "")}</div>'
        blocos.append(f'<article class="msg">{cab}{assunto}{corpo}</article>')
    return f'<div class="leitura caixa-lida">{"".join(blocos)}</div>'


# Documentos que compoem a cadeira, na ordem do seletor da spec (§/cadeira):
# persona · GERAL · org · mesa · caixa. Cada entrada e (chave do ?doc=,
# rotulo, ids de peca que a servem — o CLI usa o id do catalogo (`conduta-dono`),
# a projecao da tool usa o nome curto; aceitam-se os dois).
# Oficio e cadernos sairam: a abertura real (expediente montar) nao serve mais essas pecas.
# `caixa` nao e peca de monta-sessao: vem do bloco `caixa_conteudo` (leitura fria
# `fila ler --tudo`), tratada a parte na leitura — candidatos vazios de proposito.
_DOCS_CADEIRA = [
    ("persona",  "Persona",  ("persona",)),
    # texto do chapeu escolhido (chapeu.md + ferramental.md); vem do bloco `chapeus`, a parte,
    # como a caixa, e so aparece como aba com um chapeu escolhido.
    ("chapeu",   "Chapéu",   ()),
    ("geral",    "GERAL",    ("conduta-dono", "conduta")),
    ("org",      "Org",      ("alias-cadeiras",)),
    ("mesa",     "Mesa",     ("mesa",)),
    ("caixa",    "Caixa",    ()),
]


# --- casca comum -------------------------------------------------------


def _subnav(ativo: str) -> str:
    itens = [("/", "Recepção", "recepcao"), ("/feito", "Feito", "feito")]
    partes = []
    for href, rotulo, chave in itens:
        aria = ' aria-current="page"' if chave == ativo else ""
        partes.append(f'<a href="{href}"{aria}>{rotulo}</a>')
    # "Cadeiras" não tem rota de listagem própria — aponta pro bloco 3 da
    # recepção, âncora simples, sem duplicar dado.
    aria_cadeiras = ' aria-current="page"' if ativo == "cadeira" else ""
    partes.insert(1, f'<a href="/#cadeiras"{aria_cadeiras}>Cadeiras</a>')
    return (
        '<nav class="subnav" slot="abas" aria-label="Navegação do harness">'
        f'<div class="subnav-links">{"".join(partes)}</div>'
        "</nav>"
    )


def pagina(
    titulo: str,
    ativo: str,
    direita_html: str,
    corpo_html: str,
    *,
    titulo_pagina: str = "",
    navegacao_html: str = "",
    lateral_html: str = "",
) -> str:
    titulo_cabeca = titulo_pagina or titulo
    acao_html = f'<div class="subnav-dir" slot="acao">{direita_html}</div>' if direita_html else ""
    return f"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="60">
<title>{_esc(titulo)}</title>
<link rel="stylesheet" href="{PF_UI_CSS_HREF}">
<link rel="stylesheet" href="{TELA_HREF}">
<script type="module" src="{PF_UI_JS_SRC}"></script>
</head>
<body data-pf-espaco="padrao" data-pf-hierarquia="foco-unico-espaco" data-pf-tipografia="editorial-enxuta" data-pf-cor="padrao-hub" data-pf-alinhamento="bancada-larga">
<pf-casca superficie="Harness" face="harness" rotulo="Harness" inicio="{HUB_INICIO_HREF}" sem-api>
<main>
<pf-pagina esqueleto="bancada-larga" titulo="{_esc(titulo_cabeca)}">
{acao_html}
{_subnav(ativo)}
{navegacao_html}
{corpo_html}
{lateral_html}
</pf-pagina>
</main>
</pf-casca>
</body>
</html>
"""


# --- bloco 1: Sinal ------------------------------------------------------


def _estado_container(estado_docker: str | None, saude_nativa: str | None) -> tuple[str, str, str]:
    """(rotulo, papel, caminho_exercitado) — três níveis: no ar (calmo) /
    degradado (caveat) / fora (alert), mais "sem sinal" (caveat) quando não
    há dado nenhum pra confiar.

    Dois sinais DISTINTOS, não um substituindo o outro:
    - `estado_docker` (docker inspect .State): "running" ou não — isto o
      Docker já garante HOJE, não depende de trilha C/#254. Container
      parado/morto é "fora", sempre, mesmo sem healthcheck configurado —
      é exatamente o que o aceite 2 do card verifica ("derrubando o
      rag-extractor-api").
    - `saude` (o healthcheck NATIVO do container, quando existe — parte do
      Status entre parênteses): só existe pra container com HEALTHCHECK
      declarado na imagem/compose. Refina "running" em healthy/unhealthy/
      starting; ausência dele não é "sem confiança nenhuma", é "sem
      diagnóstico de aplicação" — sonda externa por serviço é trilha C,
      ainda não construída, e É nesse caso (rodando, sem healthcheck
      próprio) que "sem sinal" se aplica de verdade.
    """
    estado_docker = (estado_docker or "").lower()
    if estado_docker and estado_docker != "running":
        return "fora", "alert", f"docker: {estado_docker}"
    if saude_nativa == "unhealthy":
        return "degradado", "caveat", "healthcheck: unhealthy"
    if saude_nativa == "healthy":
        return "no ar", "calmo", "healthcheck: healthy"
    if saude_nativa:
        return "degradado", "caveat", f"healthcheck: {saude_nativa}"
    if estado_docker == "running":
        return "sem sinal", "caveat", "sem sonda"
    return "sem sinal", "caveat", "sem sonda (estado do container indisponível)"


def bloco_sinal(bloco_estado: dict, bloco_saude: dict) -> str:
    idade = idade_desde(bloco_estado.get("lido_em"))
    linhas = []

    if bloco_estado.get("estado") != "ok" or bloco_saude.get("estado") != "ok":
        motivo = bloco_estado.get("motivo") or bloco_saude.get("motivo") or "sem leitura"
        corpo = f'<p class="indisponivel" papel="metadado">Sem leitura. {_esc(motivo)}. Isto não é "tudo no ar".</p>'
    else:
        dados = bloco_estado.get("dados") or {}
        saude = bloco_saude.get("dados") or {}

        for c in dados.get("conteineres", []):
            nome = c.get("nome") or "?"
            excluido = sustenta_a_tela(nome)
            estado_final, papel_final, caminho = _estado_container(c.get("estado_docker"), c.get("saude"))
            acao = (
                '<span class="motivo" papel="metadado">sustenta esta tela</span>' if excluido
                else f'<form method="post" action="/acoes/reiniciar" class="inline">'
                     f'<input type="hidden" name="alvo" value="{_esc(nome)}">'
                     f'<button class="acao" type="submit">Reiniciar {_esc(nome)}</button></form>'
            )
            linhas.append(
                f"<tr><td>{_esc(nome)}</td><td>{chip(estado_final, papel_final)}</td>"
                f"<td class='caminho' papel='metadado'>{_esc(caminho)}</td>"
                f"<td class='dir'>{_esc(c.get('desde') or '—')}</td><td>{acao}</td></tr>"
            )

        falhadas = {u["nome"] for u in saude.get("falhadas", []) if u.get("nome")}
        for u in dados.get("units", []):
            nome = u.get("nome") or "?"
            fora = nome in falhadas
            papel = "alert" if fora else "calmo"
            estado_txt = "fora" if fora else "no ar"
            linhas.append(
                f"<tr><td>{_esc(nome)}</td><td>{chip(estado_txt, papel)}</td>"
                f"<td class='caminho' papel='metadado'>unit --user</td><td class='dir'>—</td>"
                f"<td><span class='motivo' papel='metadado'>sem restart pela tela</span></td></tr>"
            )

        ops = saude.get("ops_health") or {}
        papel_ops = "calmo" if ops.get("ok") else "alert"
        linhas.append(
            f"<tr><td>ops-mcp /health</td><td>{chip('no ar' if ops.get('ok') else 'fora', papel_ops)}</td>"
            f"<td class='caminho' papel='metadado'>{_esc(ops.get('motivo') or '/health')}</td>"
            f"<td class='dir'>—</td><td>—</td></tr>"
        )

        corpo = (
            "<table><thead><tr><th papel='metadado'>Serviço</th><th papel='metadado'>Estado</th>"
            "<th papel='metadado'>Caminho exercitado</th>"
            "<th class='dir' papel='metadado'>Idade</th><th papel='metadado'>Ação</th></tr></thead><tbody>"
            + "".join(linhas)
            + "</tbody></table>"
        ) if linhas else '<p class="indisponivel" papel="metadado">Nenhum serviço encontrado.</p>'

    return (
        '<section class="cartao" id="sinal">'
        '<div class="cab-bloco"><h2 papel="bloco">Sinal</h2>'
        '<span class="pergunta" papel="metadado">Quebrou alguma coisa?</span>'
        f'<span class="idade num" papel="metadado">lido há {idade}</span></div>'
        f"{corpo}</section>"
    )


# --- bloco 2: Caixas -----------------------------------------------------


def bloco_caixas(bloco: dict, limiar_alert_seg: int = 3600) -> str:
    idade = idade_desde(bloco.get("lido_em"))
    # Sem JavaScript (mesma régua dos wireframes): nada de mostrar/esconder
    # formulário por clique — "Despachar recado" é âncora simples pro form,
    # que fica sempre no HTML, visível abaixo da tabela.
    cab = (
        '<div class="cab-bloco"><h2 papel="bloco">Caixas</h2>'
        '<span class="pergunta" papel="metadado">Tem mensagem parada?</span>'
        '<a class="acao primaria" href="#despachar">Despachar recado</a></div>'
    )
    if bloco.get("estado") != "ok":
        corpo = f'<p class="indisponivel" papel="metadado">Sem leitura. {_esc(bloco.get("motivo") or "motivo desconhecido")}.</p>'
    else:
        linhas = []
        for item in bloco.get("dados") or []:
            persona = item.get("persona") or "?"
            estado_caixa = item.get("estado") or "vazia"
            pendentes = item.get("pendentes")
            parada = estado_caixa == "parada" and (item.get("idade_mais_antiga_seg") or 0) > limiar_alert_seg
            if estado_caixa == "vazia":
                papel, rotulo = "calmo", "vazia"
            elif estado_caixa == "em_dia":
                papel, rotulo = "calmo", "em dia"
            elif parada:
                papel, rotulo = "alert", "parada"
            else:
                papel, rotulo = "caveat", "parada"
            linhas.append(
                f"<tr><td><a href='/cadeira/{_esc(persona)}?doc=caixa'>{_esc(persona)}</a></td>"
                f"<td class='dir'>{_num(pendentes)}</td>"
                f"<td class='dir'>{idade_fmt(item.get('idade_mais_antiga_seg'))}</td>"
                f"<td class='dir'>{idade_fmt(item.get('ultima_leitura_seg'))}</td>"
                f"<td>{chip(rotulo, papel)}</td></tr>"
            )
        corpo = (
            "<table><thead><tr><th papel='metadado'>Caixa</th><th class='dir' papel='metadado'>Pendentes</th>"
            "<th class='dir' papel='metadado'>Mensagem mais antiga</th><th class='dir' papel='metadado'>Última leitura</th>"
            "<th papel='metadado'>Estado</th></tr></thead><tbody>" + "".join(linhas) + "</tbody></table>"
        ) if linhas else '<p class="indisponivel" papel="metadado">Nenhuma caixa encontrada.</p>'

    # Seletor fechado, e a fonte e a mesma que o verbo le: as caixas que o
    # proprio bloco acabou de listar. Texto livre aqui daria a tela uma
    # superficie que "fila enviar" nao tem — e um destinatario que so existe na
    # tela nao existe em lugar nenhum. Foi assim que "Claudinho-TI" virou caixa.
    destinos = [i.get("persona") for i in (bloco.get("dados") or []) if i.get("persona")]
    if destinos:
        campo_destino = (
            '<label papel="metadado">Destinatário <select name="destinatario" papel="texto" required>'
            + "".join(f'<option value="{_esc(d)}">{_esc(d)}</option>' for d in destinos)
            + "</select></label>"
        )
    else:
        # Sem leitura de caixa nao ha lista, e sem lista nao se despacha: a acao
        # some declarada, nao vira campo aberto "por enquanto".
        campo_destino = ""

    form = "" if not destinos else (
        '<form method="post" action="/acoes/despachar-recado" id="despachar">'
        + campo_destino
        + '<label papel="metadado">Tipo <select name="tipo" papel="texto" required>'
        + "".join(f'<option value="{t}">{t}</option>' for t in
                   ("decisao", "resposta", "pedido", "duvida", "minuta", "demanda", "handoff", "recusa"))
        + "</select></label>"
        '<label papel="metadado">Assunto <input type="text" name="assunto" papel="texto" required></label>'
        '<label papel="metadado">Corpo <textarea name="corpo" papel="texto" required></textarea></label>'
        '<button class="acao primaria" type="submit">Enviar</button>'
        "</form>"
    )
    return (
        f'<section class="cartao" id="caixas">{cab}'
        f'<span class="idade num" papel="metadado">lido há {idade}</span>{corpo}{form}</section>'
    )


# --- bloco 3: Cadeiras -----------------------------------------------------


def bloco_cadeiras(bloco: dict) -> str:
    idade = idade_desde(bloco.get("lido_em"))
    cab = (
        '<div class="cab-bloco" id="cadeiras"><h2 papel="bloco">Cadeiras</h2>'
        '<span class="pergunta" papel="metadado">Meus agentes estão inteiros?</span>'
        f'<span class="idade num" papel="metadado">lido há {idade}</span></div>'
    )
    if bloco.get("estado") != "ok":
        corpo = f'<p class="indisponivel" papel="metadado">Sem leitura. {_esc(bloco.get("motivo") or "motivo desconhecido")}.</p>'
        return f'<section class="cartao">{cab}{corpo}</section>'

    # Coluna Fila SAIU (spec §bloco 2 nao a lista): a caixa e o bloco Caixas, mesma
    # fonte `fila status`. Duas leituras de fila que discordavam eram o defeito.
    # Presenca e derivada do `frescor` das pecas do pacote cru, nao de um digest
    # inexistente: persona servida na abertura e `fresco`; mesa lida idem. Coluna Manifesto
    # SAIU (#3472): media a peca `oficio`, que `expediente montar` nao serve mais (#3078 ja
    # tirou o Oficio da /cadeira); saía «ausente» em toda cadeira, medindo o que nao existe.
    linhas = []
    for item in bloco.get("itens") or []:
        cadeira = item.get("cadeira") or "?"
        if item.get("estado") != "ok":
            linhas.append(
                f"<tr><td>{_esc(cadeira)}</td><td colspan='2'>"
                f"{chip('indisponível', 'alert')} <span class='motivo' papel='metadado'>{_esc(item.get('motivo'))}</span>"
                f"</td><td class='dir'><a class='acao' href='/cadeira/{_esc(cadeira)}'>Abrir</a></td></tr>"
            )
            continue
        idx = _pecas_por_id((item.get("dados") or {}).get("pecas"))
        persona_ok = _fresco(idx.get("persona"))
        mesa_ok = _fresco(idx.get("mesa"))
        linhas.append(
            "<tr>"
            f"<td>{_esc(cadeira)}</td>"
            f"<td>{chip('presente' if persona_ok else 'ausente', 'calmo' if persona_ok else 'alert')}</td>"
            f"<td>{chip('lida' if mesa_ok else 'sem leitura', 'calmo' if mesa_ok else 'caveat')}</td>"
            f"<td class='dir'><a class='acao' href='/cadeira/{_esc(cadeira)}'>Abrir</a></td>"
            "</tr>"
        )
    corpo = (
        "<table><thead><tr><th papel='metadado'>Cadeira</th><th papel='metadado'>Persona</th>"
        "<th papel='metadado'>Mesa</th><th papel='metadado'></th></tr></thead><tbody>"
        + "".join(linhas) + "</tbody></table>"
    ) if linhas else '<p class="indisponivel" papel="metadado">Nenhuma cadeira encontrada.</p>'
    return f'<section class="cartao">{cab}{corpo}</section>'


# --- bloco 4: Procedência --------------------------------------------------


def _eh_divergente(obj: dict) -> bool:
    return obj.get("constatacao") == "divergente" or obj.get("resultado") == "nao"


def _eh_inconclusivo(obj: dict) -> bool:
    return obj.get("constatacao") == "inconclusivo" or obj.get("resultado") == "nao-sei"


def _veredito_skill(item: dict) -> dict | None:
    if item.get("estado") != "ok":
        return None
    veredito = (item.get("dados") or {}).get("veredito")
    return veredito if isinstance(veredito, dict) else None


def _predicado(nome_verbo: str, bloco: dict) -> str:
    if bloco.get("estado") != "ok":
        return (
            f'<div class="pred"><span class="verbo mono" papel="metadado">{_esc(nome_verbo)}</span>'
            f'<span class="valor mal" papel="pagina">—</span>{chip("sem leitura", "caveat")}</div>'
        )
    # Contrato v1 de ops verificar --json: {versao_contrato, veredito, itens: [{alvo,
    # resultado, constatacao, ...}]}, constatacao em conforme | divergente | inconclusivo
    # e resultado em sim | nao | nao-sei. Sem a lista `itens` o formato nao e o que esta
    # tela le: ausencia de leitura, nunca "sem divergencia".
    itens = (bloco.get("dados") or {}).get("itens")
    if not isinstance(itens, list):
        return (
            f'<div class="pred"><span class="verbo mono" papel="metadado">{_esc(nome_verbo)}</span>'
            f'<span class="valor mal" papel="pagina">—</span>{chip("sem leitura", "caveat")}</div>'
        )
    divergentes = sum(1 for i in itens if isinstance(i, dict) and _eh_divergente(i))
    indeterminados = sum(1 for i in itens if isinstance(i, dict) and _eh_inconclusivo(i))
    sem_leitura = chip(f"{indeterminados} sem leitura", "caveat") if indeterminados else ""
    if divergentes:
        return (
            f'<div class="pred"><span class="verbo mono" papel="metadado">{_esc(nome_verbo)}</span>'
            f'<span class="valor mal num" papel="pagina">{divergentes}</span>{chip("divergem", "alert")}{sem_leitura}</div>'
        )
    if indeterminados:
        return (
            f'<div class="pred"><span class="verbo mono" papel="metadado">{_esc(nome_verbo)}</span>'
            f'<span class="valor num" papel="pagina">{indeterminados}</span>{sem_leitura}</div>'
        )
    return (
        f'<div class="pred"><span class="verbo mono" papel="metadado">{_esc(nome_verbo)}</span>'
        f'<span class="valor num" papel="pagina">0</span>{chip("sem divergência", "calmo")}</div>'
    )


def _predicado_skills(bloco_skills: dict) -> str:
    if bloco_skills.get("estado") != "ok":
        return (
            '<div class="pred"><span class="verbo mono" papel="metadado">ops verificar skill</span>'
            f'<span class="valor mal" papel="pagina">—</span>{chip("sem leitura", "caveat")}</div>'
        )
    itens = bloco_skills.get("itens") or []
    vereditos = [v for i in itens if (v := _veredito_skill(i)) is not None]
    if itens and not vereditos:
        return (
            '<div class="pred"><span class="verbo mono" papel="metadado">ops verificar skill</span>'
            f'<span class="valor mal" papel="pagina">—</span>{chip("sem leitura", "caveat")}</div>'
        )
    indeterminadas = sum(1 for v in vereditos if _eh_inconclusivo(v))
    divergentes = sum(1 for v in vereditos if _eh_divergente(v))
    if divergentes:
        return (
            '<div class="pred"><span class="verbo mono" papel="metadado">ops verificar skill</span>'
            f'<span class="valor mal num" papel="pagina">{divergentes}</span>{chip("divergem", "alert")}</div>'
        )
    if indeterminadas:
        return (
            '<div class="pred"><span class="verbo mono" papel="metadado">ops verificar skill</span>'
            f'<span class="valor num" papel="pagina">{indeterminadas}</span>'
            f'{chip(f"{indeterminadas} indeterminada(s) — sem --servido", "caveat")}</div>'
        )
    return (
        '<div class="pred"><span class="verbo mono" papel="metadado">ops verificar skill</span>'
        '<span class="valor num" papel="pagina">0</span>' + chip("sem divergência", "calmo") + "</div>"
    )


def bloco_procedencia(servico: dict, verbo: dict, skills: dict, repo: dict) -> str:
    idade = idade_desde(min(
        (b.get("lido_em") for b in (servico, verbo, skills, repo) if b.get("lido_em") is not None),
        default=None,
    ))
    predicados = (
        _predicado("ops verificar servico", servico)
        + _predicado("ops verificar verbo", verbo)
        + _predicado_skills(skills)
        + _predicado("ops verificar procedencia", repo)
    )
    return (
        '<section class="cartao">'
        '<div class="cab-bloco"><h2 papel="bloco">Procedência</h2>'
        '<span class="pergunta" papel="metadado">O módulo está externalizado?</span>'
        f'<span class="idade num" papel="metadado">lido há {idade}</span></div>'
        f'<div class="predicados">{predicados}</div>'
        "</section>"
    )


# --- saídas e recepção ------------------------------------------------------


def saidas_bloco() -> str:
    saidas = [
        ("Wiki", "O que vale hoje?", "https://wiki.platafirma.org"),
        ("Git do harness", "Como chegou a ser?", "https://github.com/plcarvalho301/platafirma-harness"),
        ("Rastreador", "O que está prometido?", "https://tarefas.platafirma.org"),
    ]
    itens = "".join(
        f'<a class="saida" href="{href}"><b papel="denso">{nome}</b>'
        f'<span class="pergunta" papel="metadado">{pergunta}</span><span class="url" papel="metadado">{href}</span></a>'
        for nome, pergunta, href in saidas
    )
    return f'<div class="saidas">{itens}</div>'


def render_recepcao(estado: dict) -> str:
    direita = '<a href="/">Atualizar</a>'
    corpo = (
        # Ordem invertida por decisão do dono (10/08): saídas, procedência e
        # cadeiras primeiro. Sinal é lista longa de leitura sob demanda e desce
        # para o fim. Reorganização de fato fica para depois do engine (F5).
        '<div class="folha">'
        + saidas_bloco()
        + bloco_procedencia(
            estado.get("conferir_servico", {}), estado.get("conferir_verbo", {}),
            estado.get("skills", {}), estado.get("conferir_repo", {}),
        )
        + bloco_cadeiras(estado.get("cadeiras", {}))
        + bloco_caixas(estado.get("fila_status", {}))
        + bloco_sinal(estado.get("infra_estado", {}), estado.get("infra_saude", {}))
        + "</div>"
    )
    return pagina("harness.platafirma.org — recepção", "recepcao", direita, corpo, titulo_pagina="Recepção")


# --- /cadeira/<slug> ---------------------------------------------------


def _painel_vivo(estado: dict, slug_l: str, idx: dict) -> str:
    """Coluna direita: estado vivo (caixa, mesa) + integridade por componente.
    A caixa sai da MESMA fonte do bloco Caixas da recepcao (`fila status`),
    casada pelo slug — fila e caixa deixam de ser duas leituras que discordam."""
    bloco_fila = estado.get("fila_status", {})
    if bloco_fila.get("estado") != "ok":
        caixa = '<div class="par" papel="metadado"><dt>Caixa</dt><dd>sem leitura</dd></div>'
    else:
        item_fila = next((i for i in (bloco_fila.get("dados") or [])
                          if (i.get("persona") or "").lower() == slug_l), None)
        if not item_fila:
            caixa = '<div class="par" papel="metadado"><dt>Caixa</dt><dd>vazia</dd></div>'
        else:
            caixa = (
                f'<div class="par" papel="metadado"><dt>Pendentes</dt><dd class="num">{_num(item_fila.get("pendentes"))}</dd></div>'
                f'<div class="par" papel="metadado"><dt>Mais antiga</dt><dd class="num">{idade_fmt(item_fila.get("idade_mais_antiga_seg"))}</dd></div>'
                f'<div class="par" papel="metadado"><dt>Última leitura</dt><dd class="num">{idade_fmt(item_fila.get("ultima_leitura_seg"))}</dd></div>'
            )
    mesa_ok = _fresco(idx.get("mesa"))
    mesa = f'<div class="par" papel="metadado"><dt>Mesa</dt><dd>{"lida" if mesa_ok else "sem leitura"}</dd></div>'

    def _int(rotulo: str, ok: bool) -> str:
        return (f'<div class="par" papel="metadado"><dt>{rotulo}</dt>'
                f'<dd>{chip("OK" if ok else "ausente", "calmo" if ok else "alert")}</dd></div>')

    integridade = (
        _int("Persona", _fresco(idx.get("persona")))
        + _int("Org", _fresco(_acha_peca(idx, ("alias-cadeiras",))))
    )
    return (
        '<aside class="cartao painel-vivo" slot="lateral"><h2 papel="bloco">Estado vivo</h2>'
        f'<dl>{caixa}{mesa}</dl>'
        '<h3 papel="bloco">Integridade</h3>'
        f'<dl>{integridade}</dl></aside>'
    )


def render_cadeira(estado: dict, slug: str | None = None, doc: str | None = None,
                   chapeu: str | None = None) -> str:
    """É "o que este agente e, e o que ele tem na mao agora" (spec §/cadeira): tres
    colunas — as cadeiras, o documento escolhido por seletor (persona · GERAL ·
    org · mesa · cadernos) com um seletor de chapeu que filtra a mesa, e o estado
    vivo. Le o pacote CRU que a sonda `cadeiras` guarda (`monta-sessao --json`),
    nunca um digest. So leitura."""
    bloco = estado.get("cadeiras", {})
    itens = bloco.get("itens") or []
    por_slug: dict = {}
    rotulo_de: dict = {}
    for i in itens:
        c = i.get("cadeira")
        if c:
            por_slug.setdefault(c.lower(), i)
            rotulo_de.setdefault(c.lower(), c)
    todas = sorted(por_slug)
    slug_l = (slug or "").lower()
    if not slug_l and todas:
        slug_l = todas[0]
    slug_disp = rotulo_de.get(slug_l, slug or "")
    item = por_slug.get(slug_l)

    # coluna 1 — as cadeiras, marcada a atual; indisponivel se declara, nao some.
    lis = []
    for c in todas:
        it = por_slug[c]
        aria = ' aria-current="page"' if c == slug_l else ""
        est = "" if it.get("estado") == "ok" else '<span class="est" papel="metadado">indisp.</span>'
        lis.append(f'<li><a href="/cadeira/{_esc(rotulo_de[c])}"{aria}>{_esc(rotulo_de[c])}{est}</a></li>')
    col_esq = ('<aside class="cartao" slot="navegacao"><h2 papel="bloco">Cadeiras</h2>'
               f'<ul class="cadeiras">{"".join(lis) or "<li>—</li>"}</ul></aside>')

    revalida = '<span class="revalida num" papel="metadado">revalida em até 60 s</span>'

    def _pagina(centro: str, direita: str = "", titulo_pagina: str = "") -> str:
        return pagina(
            f"cadeira: {slug_disp or '—'}",
            "cadeira",
            revalida,
            centro,
            titulo_pagina=titulo_pagina or slug_disp or "Cadeiras",
            navegacao_html=col_esq,
            lateral_html=direita,
        )

    if not slug_l:
        return _pagina('<section class="cartao"><p class="indisponivel" papel="metadado">Nenhuma cadeira selecionada.</p></section>')
    if not item:
        return _pagina(f'<section class="cartao"><p class="indisponivel" papel="metadado">Cadeira {_esc(slug_disp)} não encontrada nas leituras.</p></section>')
    if item.get("estado") != "ok":
        return _pagina(f'<section class="cartao"><p class="indisponivel" papel="metadado">Sonda indisponível: {_esc(item.get("motivo"))}</p></section>')

    dados = item.get("dados") or {}
    idx = _pecas_por_id(dados.get("pecas"))
    nome = dados.get("nome_canonico") or slug_disp

    # cabecalho: nome + procedencia da morada (carimbo ao lado do texto, spec §3)
    morada = dados.get("morada") or {}
    proc = ""
    if morada:
        idade_h = morada.get("idade_h")
        proc = (
            '<div class="proc" papel="metadado">'
            f'<span><b>morada</b> {_esc(morada.get("frescor") or "—")}</span>'
            f'<span><b>sha</b> <span class="mono">{_esc(morada.get("sha") or "—")}</span></span>'
            + (f'<span><b>publicada há</b> {_esc(idade_h)} h</span>' if idade_h is not None else "")
            + "</div>"
        )
    cab = f'<div class="cab">{proc}</div>' if proc else ""

    # chapeus da cadeira: lista COMPLETA vinda do pacote (montador), nao so os que
    # tem mesa/caderno — a mesa sozinha traz so os chapeus com item. Sem a chave
    # (agregador em codigo velho, antes do restart) o seletor some, nao mente.
    chapeus = [c for c in (dados.get("chapeus") or []) if c]
    chapeu_sel = chapeu if chapeu in chapeus else None
    # A aba Chapeu sem chapeu escolhido abre o primeiro da cadeira; chapeu nomeado que a
    # cadeira nao tem NAO cai em outro (mostrar o chapeu errado seria mentir): vai a persona.
    if doc == "chapeu" and not chapeu and chapeus:
        chapeu_sel = chapeus[0]

    # seletor de documento — abas por link (sem JS): ?doc=<chave>. Com chapeu
    # escolhido, o doc que faz sentido e o texto dele; senao, default persona. A aba
    # Chapeu esta sempre la quando a cadeira tem chapeu, e o chapeu escolhido segue nas
    # abas que se dividem por ele (chapeu, mesa, cadernos).
    docs_validos = {k for k, _r, _c in _DOCS_CADEIRA}
    doc_sel = doc if doc in docs_validos else ("chapeu" if chapeu_sel else _DOCS_CADEIRA[0][0])
    if doc_sel == "chapeu" and not chapeu_sel:
        doc_sel = _DOCS_CADEIRA[0][0]
    tabs = []
    for chave, rotulo, _cands in _DOCS_CADEIRA:
        if chave == "chapeu" and not chapeus:
            continue
        aria = ' aria-current="page"' if chave == doc_sel else ""
        com_chapeu = f"&amp;chapeu={_esc(chapeu_sel)}" if chapeu_sel and chave in ("chapeu", "mesa") else ""
        tabs.append(f'<a href="/cadeira/{_esc(slug_disp)}?doc={chave}{com_chapeu}"{aria}>{_esc(rotulo)}</a>')
    docs_html = f'<div class="docs">{"".join(tabs)}</div>'

    # seletor de chapeu — filtra a mesa. Sempre visivel quando a cadeira tem chapeu;
    # o link fica no doc em que o leitor esta (chapeu ou mesa) e, nos demais, leva ao chapeu.
    chapeus_html = ""
    if chapeus:
        doc_alvo = doc_sel if doc_sel in ("chapeu", "mesa") else "chapeu"
        doc_todos = doc_sel if doc_sel == "mesa" else _DOCS_CADEIRA[0][0]
        n_mesa = contagem_mesa((idx.get("mesa") or {}).get("conteudo"))
        aria_todos = ' aria-current="page"' if not chapeu_sel else ""
        links = ['<span class="rotulo" papel="metadado">Chapéu:</span>',
                 f'<a href="/cadeira/{_esc(slug_disp)}?doc={doc_todos}"{aria_todos}>Todos</a>']
        for c in chapeus:
            aria = ' aria-current="page"' if c == chapeu_sel else ""
            n = n_mesa.get(c, 0)
            titulo = f'{n} item(ns) na mesa' if n else 'nenhum item na mesa'
            links.append(
                f'<a href="/cadeira/{_esc(slug_disp)}?doc={doc_alvo}&amp;chapeu={_esc(c)}"{aria}'
                f' title="{titulo}">{_esc(c)} <span class="n num">{n}</span></a>')
        chapeus_html = f'<nav class="docs chapeus" aria-label="Chapéu">{"".join(links)}</nav>'

    # leitura do documento selecionado, com carimbo de procedencia no topo.
    # A caixa nao e peca de monta-sessao: vem do bloco `caixa_conteudo`, a parte.
    if doc_sel == "caixa":
        leitura = _render_caixa_doc(estado, slug_l)
    elif doc_sel == "chapeu":
        leitura = _render_chapeu_doc(estado, slug_l, chapeu_sel)
    else:
        cands = next(c for k, _r, c in _DOCS_CADEIRA if k == doc_sel)
        peca = _acha_peca(idx, cands)
        if peca is None:
            leitura = ('<div class="leitura"><p class="indisponivel" papel="metadado">Documento não servido '
                       'nesta abertura (a sonda abre a cadeira sem chapéu).</p></div>')
        elif peca.get("conteudo"):
            conteudo = peca.get("conteudo")
            if doc_sel == "mesa":
                corpo_html = render_mesa(conteudo, chapeu_sel)
            else:
                corpo_html = md_seguro(conteudo)
            carimbo = (
                '<div class="carimbo" papel="metadado">'
                f'<span><b>ref</b> <span class="mono">{_esc(peca.get("ref") or "—")}</span></span>'
                f'<span><b>blob</b> <span class="mono">{_esc(peca.get("sha") or "—")}</span></span>'
                f'<span><b>frescor</b> {_esc(peca.get("frescor") or "—")}</span>'
                + (f'<span><b>chapéu</b> {_esc(chapeu_sel)}</span>'
                   if doc_sel == "mesa" and chapeu_sel
                   else f'<span class="num"><b>tokens</b> {_num(peca.get("tokens"))}</span>')
                + "</div>"
            )
            leitura = f'<div class="leitura">{carimbo}<div class="corpo md" papel="prosa">{corpo_html}</div></div>'
        else:
            leitura = ('<div class="leitura"><p class="indisponivel" papel="metadado">'
                       f'Indisponível: {_esc(peca.get("motivo") or "sem conteúdo")}.</p></div>')

    centro = f'<section class="cartao">{cab}{docs_html}{chapeus_html}{leitura}</section>'
    direita = _painel_vivo(estado, slug_l, idx)
    return _pagina(centro, direita, titulo_pagina=nome)


# --- /feito --------------------------------------------------------------


def render_feito(dias: list[dict]) -> str:
    """`dias`: [{"data": "2026-08-10",
    "cards": [{"id","titulo","commits": [{"sha","mensagem"}, ...]}],
    "commits": [{"sha","mensagem"}, ...]}] — o segundo "commits" é só os
    ÓRFÃOS (sem card associado); o commit ligado a um card aparece aninhado
    nele, não duas vezes. Mais recente primeiro — leitura derivada, sem
    estado próprio (spec)."""
    if not dias:
        corpo = '<div class="folha"><p class="indisponivel" papel="metadado">Nada a mostrar ainda.</p></div>'
        return pagina("harness.platafirma.org — feito", "feito", "", corpo, titulo_pagina="Feito")

    def _commit_li(cm: dict) -> str:
        return f"<li><code>{_esc(cm.get('sha'))}</code> {_esc(cm.get('mensagem'))}</li>"

    blocos = []
    for dia in dias:
        itens_card = []
        for c in dia.get("cards", []):
            ligados = c.get("commits") or []
            sub = "".join(_commit_li(cm) for cm in ligados) or "<li class='motivo' papel='metadado'>sem commit associado</li>"
            itens_card.append(f"<li>#{_esc(c.get('id'))} {_esc(c.get('titulo'))}<ul>{sub}</ul></li>")
        cards_html = "".join(itens_card) or "<li>—</li>"
        orfaos = dia.get("commits") or []
        orfaos_html = "".join(_commit_li(cm) for cm in orfaos) or "<li>—</li>"
        blocos.append(
            f'<section class="cartao"><h2 papel="bloco">{_esc(dia.get("data"))}</h2>'
            f'<h3 papel="bloco">Cards fechados</h3><ul>{cards_html}</ul>'
            f'<h3 papel="bloco">Commits sem card associado</h3><ul>{orfaos_html}</ul></section>'
        )
    corpo = '<div class="folha">' + "".join(blocos) + "</div>"
    return pagina("harness.platafirma.org — feito", "feito", "", corpo, titulo_pagina="Feito")
