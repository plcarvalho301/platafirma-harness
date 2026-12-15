---
name: diagrama
description: "Use SEMPRE ANTES de desenhar ou refazer figura de arquitetura ou fluxograma, mesmo sem pedido de diagrama («desenha a arquitetura de…», «mostra quem fala com quem», «faz o fluxo disso», «onde isso roda»). Produz corpo enxuto na gramática do design system da Taipa, confere por `casa verificar figura`, publica por `casa publicar` e entrega o endereço permanente em `https://casa.platafirma.org/figuras/<id>`, sem despejar HTML cru na conversa nem usar SVG. NÃO dispare para gráfico de dado, figura gerada de dado (como a teia), ilustração de página nem desenho de tela."
---

# Diagrama

## Quando usar

Use esta skill antes de desenhar ou refazer qualquer figura de arquitetura ou fluxograma, peça ela quem pedir. O mesmo esquema serve tanto à figura datada (que registra um recorte com o juízo de quem desenhou) quanto ao diagrama vivo de arquitetura: cada coluna é uma raia de zona de rede, máquina, camada, cadeira ou etapa. Quando o fluxo tem menos de três passos e nenhum ramo, escreva uma lista numerada.

Não use para gráfico de dado, figura que sai de um dado e se regenera sozinha, ilustração de página nem desenho de tela.

## A cara da figura

Toda figura parte do modelo de corpo enxuto em `modelo.html`, nesta pasta. O bloco `:root`, a folha comum da gramática visual e o script de desenho de setas entram pelo envelope vigente da Taipa, tanto na conferência visual quanto na exibição em `https://casa.platafirma.org/figuras/<id>`. Nunca copie bloco `:root`, folha comum, script de setas nem cor crua dentro do desenho.

- **Seções em coluna.** Cada seção (`.secao`) é uma coluna com fundo claro no tema claro e escuro no tema escuro, borda e canto arredondado. No alto, à esquerda, vai `.cabeca` com o título em negrito na cor da família da seção (`data-familia="1"` a `"8"`, ou `"fora"`) e uma linha abaixo dizendo o que ela é. Lê-se da esquerda para a direita: de fora para dentro, de quem pede para quem entrega.
- **Níveis comuns a todas as colunas.** Cada caixa declara `grid-column`, `grid-row` e `data-secao`. Caixas ligadas ficam no mesmo nível sempre que der, para a seta sair reta.
- **Caixa branca.** Superfície neutra (`--platafirma-bg-surface`), fio escuro (`--platafirma-diagram-stroke`), canto pouco arredondado e texto centrado: título em negrito (`<b>`) quando há e descrição embaixo. A cor de categoria fica na seção, nunca na caixa.
- **Uma forma para cada coisa.** Retângulo (`.caixa`) para peça, serviço ou passo; cilindro (`.caixa.banco`) para persistência; losango (`.caixa.decisao`) para decisão com a pergunta dentro e cada saída rotulada; pílula (`.caixa.ponta`) só no início e no fim do fluxo.
- **Seta em ângulo reto.** Sai do meio de um lado da caixa e chega no meio de outro, dobrando nos corredores entre seções ou na faixa livre acima delas. Leva uma ponta só; duas pontas (`"ambos": true`) entram apenas quando o dado anda nos dois sentidos. O rótulo é curto e fica junto da seta.
- **Tracejado.** Marca o que corre fora do caminho principal ou fora do canal de dados (`"tracejada": true`), com o sentido declarado na legenda do rodapé.
- **Nota, título e rodapé.** O título (`.titulo`) afirma numa frase o que a figura mostra. A nota (`.nota`) fica em texto apagado no pé da seção a que pertence. O rodapé (`.rodape`) traz em negrito o que não atravessa a fronteira, quando houver, e a legenda das setas.
- **Cor e temas claro e escuro.** O envelope da Taipa entrega todos os tokens `--platafirma-*` com `color-scheme: light dark` e `light-dark(...)`. Cada seção usa uma família (`1` a `8`, ou `fora`), com no máximo quatro famílias por figura. Nunca escreva cor crua (hex, `rgb`, `hsl`) nem cor de estado ou semáforo.
- **Estilos exclusivos do desenho.** Quando o desenho precisar de regras próprias (como `grid-template-columns` e `grid-template-rows` em `.palco`, ou `grid-row` em `.secao`), coloque apenas essas regras num bloco `<style>` no início do corpo enxuto, usando somente tokens `var(--platafirma-*)` para cores, espaços e tipografia.
- **Acessibilidade das ligações.** Mantenha `<svg class="setas" id="setas" aria-hidden="true"></svg>` acompanhado da alternativa textual acessível em `<section class="sr-only" data-alternativa-ligacoes>` (`#lista-ligacoes li`) em sincronia com `#ligacoes`.

## Como desenhar e publicar

1. **Firmar o recorte.** Escreva numa frase a pergunta que a figura responde, com as palavras de quem pediu. Consulte no fichário as fichas e ligações do recorte e use nas caixas os nomes exatos das fichas.
2. **Escrever o corpo enxuto.** Parta de `modelo.html` mantendo apenas o `<style>` exclusivo da grade, `<main class="figura">...</main>` e `<script type="application/json" id="ligacoes">[...]</script>`, com tamanho total até 48 KiB.
   - A posição de cada caixa é `grid-column` e `grid-row`, com a seção indicada em `data-secao`.
   - Cada seta é um item de `#ligacoes`: `de` e `para` (ids das caixas), `sai` e `chega` (`cima`, `baixo`, `esquerda` ou `direita`) e, quando precisa, `rotulo`, `tracejada`, `ambos`, `sai_em`, `chega_em` e `via` (`{"x": "secao-a|secao-b"}` para o vão entre seções; `{"y": "raia"}` para a faixa de cima).
   - Nenhuma biblioteca, fonte, folha de estilo nem imagem externa.
3. **Conferir pela porta.** Envie o corpo enxuto na entrada padrão para `casa verificar figura` (ou `casa verificar figura --json`).
   - O conferidor envolve o corpo enxuto com o envelope vigente da Taipa e abre o navegador sem tela a 1440 px e 390 px nos temas claro e escuro, devolvendo os apontamentos e gravando as quatro capturas para revisão.
   - A conferência visual é sob demanda e não bloqueia esteira nem promoção; quando o navegador está indisponível (saída 3), a recusa não libera a peça.
4. **Publicar na Casa fora do Git.** Publique o corpo enxuto validado pelo ato `casa publicar` (enviando o corpo na entrada padrão):
   - **Figura datada ou avulsa:** `casa publicar figura --titulo "<título>" --pergunta "<pergunta>" --frase-leitura "<frase>"` (com `--ficha figura:<slug>` quando houver ficha canônica).
   - **Diagrama vivo:** `casa publicar diagrama --titulo "<título>" --pergunta "<pergunta>" --frase-leitura "<frase>"` (com `--ficha diagrama:<slug>` quando houver ficha canônica).
   - **Retoque do mesmo desenho:** passe `--id <uuid>` do desenho existente; o servidor grava nova versão sob o mesmo endereço permanente.
   - O ato devolve o endereço permanente `https://casa.platafirma.org/figuras/<id>`. Nunca abra card-depósito no rastreador nem grave arquivo HTML ou SVG no repositório Git de `platafirma-casa`.
   - **Registro textual na casa:** na ficha ou documento Markdown da casa ficam apenas o recorte, as ligações e o link servido, sem duplicar pergunta nem frase de leitura.
   - **Formatos vedados:** não gere nem grave arquivo SVG solto, fonte intermediária de SVG (`.fonte.json`, `.plano.json` ou `.mmd` acompanhado de `.svg`) nem bloco `<svg>` embutido em Markdown.
5. **Entregar ao dono.** Responda com a pergunta, a frase de leitura e o link permanente `https://casa.platafirma.org/figuras/<id>` em bloco de código. Não despeje código HTML cru na conversa.

## O que a conferência visual recusa

A conferência visual (`gabarito:conferir-diagramas`) monta o envelope vigente da Taipa, avalia mesa (1440 px) e celular (390 px) nos temas claro e escuro e recusa:

1. texto cortado dentro da caixa, do cabeçalho, da nota ou do título;
2. caixa sobre caixa, ou sobre título e nota;
3. caixa fora da sua seção ou apontando seção inexistente;
4. letra visível abaixo de 14 px;
5. seta fora do ângulo reto, seta que atravessa caixa ou texto, ou script de desenho que não conclui no prazo;
6. duas setas correndo no mesmo trilho;
7. rótulo longe da sua seta, riscado por ela, ou sobre caixa, outra seta ou outro rótulo;
8. contraste de texto abaixo de 4,5:1 (WCAG 1.4.3) ou contraste não textual abaixo de 3:1 em bordas e setas (WCAG 1.4.11), no tema claro ou no escuro;
9. cor de estado ou semáforo em seção ou caixa;
10. cor fora dos tokens, token usado sem declaração no envelope da Taipa, ou token inexistente ou divergente de `platafirma-ui/src/tokens.css`;
11. dependência externa (`http://`, `https://`, `@import`, `<link>` ou `src=` de fora);
12. figura que pede rolagem horizontal a 1440 px, ou que encolhe sem rolar a 390 px;
13. ausência ou incompletude da alternativa acessível às ligações quando `svg.setas` traz `aria-hidden="true"`.

Avisa, sem recusar, quando duas setas se cruzam ou quando o último trecho de uma seta fica curto demais para a ponta.
