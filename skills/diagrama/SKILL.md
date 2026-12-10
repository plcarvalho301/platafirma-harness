---
name: diagrama
description: "Use SEMPRE ANTES de desenhar ou refazer figura de arquitetura ou fluxograma, mesmo sem pedido de diagrama («desenha a arquitetura de…», «mostra quem fala com quem», «faz o fluxo disso», «onde isso roda»). Unifica o desenho em HTML autônomo sobre o molde da skill com conferência visual sob demanda pela porta (`casa verificar figura`), fora do Git e sem SVG. NÃO dispare para gráfico de dado, figura gerada de dado (como a teia), ilustração de página nem desenho de tela."
---

# Diagrama

## Quando usar

Use esta skill única antes de desenhar ou refazer qualquer figura de arquitetura ou fluxograma, peça ela quem pedir. O mesmo esquema serve tanto à figura datada (que registra um recorte com o juízo de quem desenhou) quanto ao diagrama de arquitetura: cada coluna é uma raia de zona de rede, máquina, camada, cadeira ou etapa. Quando o fluxo tem menos de três passos e nenhum ramo, escreva uma lista numerada.

Não use para gráfico de dado, figura que sai de um dado e se regenera sozinha, ilustração de página nem desenho de tela.

## A cara da figura

Toda figura parte de `modelo.html`, nesta pasta, para manter a mesma gramática visual em toda a casa.

- **Seções em coluna.** Cada seção é uma coluna de fundo claro no tema claro e escuro no tema escuro, com borda e canto arredondado. No alto, à esquerda, vai o nome em negrito na cor da família da seção e, logo abaixo, uma linha dizendo o que ela é. Lê-se da esquerda para a direita: de fora para dentro, de quem pede para quem entrega.
- **Níveis comuns a todas as colunas.** Cada caixa declara a coluna e o nível em que fica. Caixas ligadas ficam no mesmo nível sempre que der, para a seta sair reta.
- **Caixa branca.** Superfície neutra (`--platafirma-bg-surface`), fio escuro (`--platafirma-diagram-stroke`), canto pouco arredondado e texto centrado: título em negrito quando há e descrição embaixo. A cor de categoria fica na seção, nunca na caixa.
- **Uma forma para cada coisa.** Retângulo para peça, serviço ou passo; cilindro (`.caixa.banco`) para persistência; losango (`.caixa.decisao`) para decisão com a pergunta dentro e cada saída rotulada; pílula (`.caixa.ponta`) só no início e no fim do fluxo.
- **Seta em ângulo reto.** Sai do meio de um lado da caixa e chega no meio de outro, dobrando nos corredores entre seções ou na faixa livre acima delas. Leva uma ponta só; duas pontas entram apenas quando o dado anda nos dois sentidos. O rótulo é curto e fica junto da seta.
- **Tracejado.** Marca o que corre fora do caminho principal ou fora do canal de dados, com o sentido declarado na legenda do rodapé.
- **Nota, título e rodapé.** O título afirma numa frase o que a figura mostra. A nota fica em texto apagado no pé da seção a que pertence. O rodapé traz em negrito o que não atravessa a fronteira, quando houver, e a legenda das setas.
- **Cor e temas claro e escuro.** O bloco `:root` de `modelo.html` sai da exportação dos tokens da Taipa (`pf-ui.tokens.json`) por `lib/diagrama/molde.py` (`atualizar-molde`) com `color-scheme: light dark` e `light-dark(...)`, e não se edita à mão; nunca escreva cor crua fora de `:root`. Cada seção usa uma família (`family-1` a `family-8`), com no máximo quatro famílias por figura. Cores de estado e semáforo não pintam seção nem caixa.
- **Acessibilidade das ligações.** Quando `svg.setas` leva `aria-hidden="true"`, mantenha a alternativa textual acessível em `[data-alternativa-ligacoes] li` ou `#lista-ligacoes li` em sincronia com `#ligacoes`.

## Como desenhar e publicar

1. **Ler o modelo da casa.** Escreva numa frase a pergunta que a figura responde, com as palavras de quem pediu. Consulte no fichário as fichas e ligações do recorte e use nas caixas os nomes exatos das fichas.
2. **Partir do `modelo.html`.** Troque as seções, as caixas e a lista de ligações; o estilo e o script inline que desenha as setas ficam como estão.
   - A posição da caixa é `grid-column` e `grid-row` (coluna e nível), com a seção indicada em `data-secao`.
   - Cada seta é um item de `#ligacoes`: `de` e `para` (ids das caixas), `sai` e `chega` (`cima`, `baixo`, `esquerda` ou `direita`) e, quando precisa, `rotulo`, `tracejada`, `ambos`, `sai_em`, `chega_em` e `via` (`{"x": "secao-a|secao-b"}` para o vão entre seções; `{"y": "raia"}` para a faixa de cima).
   - O arquivo abre sozinho: nenhuma biblioteca, fonte, folha de estilo nem imagem externa.
3. **Conferir pela porta (fluxo manual sob demanda).** Envie o HTML completo na entrada padrão para `casa verificar figura` (ou `casa verificar figura --json` para saída estruturada). Para chaves canônicas com artefato HTML local ou verbos donos que exponham telas ou diagramas, use `<verbo> verificar <chave> --regua gabarito:conferir-diagramas`.
   - A conferência abre o navegador sem tela no host a 1440 px e 390 px nos temas claro e escuro, sem depender de terminal local, devolve os apontamentos e grava as quatro capturas para revisão visual.
   - A conferência visual é sob demanda e não bloqueia esteira nem promoção; quando o navegador está indisponível (saída 3), a recusa não libera a peça.
4. **Publicar em HTML autônomo fora do Git.** Toda superfície que aceita HTML recebe o desenho em HTML autônomo a partir de `modelo.html`, sem subir arquivo HTML no repositório Git da casa enquanto o acervo documental não migra para o banco e a Taipa:
   - **Figura ligada a card:** grave o HTML como insumo de figura (`vira: figura`) daquele próprio card no rastreador; a figura fica servida em `https://tarefas.platafirma.org/api/figuras/<card>/<iid>`.
   - **Figura avulsa (sem card):** entregue o desenho direto em HTML na superfície da conversa, sem abrir card-depósito no backlog.
   - **Registro textual na casa:** quando houver documento Markdown na casa, registre nele apenas a pergunta, o recorte, a frase de leitura e o link servido quando houver.
   - **Formatos vedados:** não gere nem grave arquivo SVG solto, fonte intermediária de SVG (`.fonte.json`, `.plano.json` ou `.mmd` acompanhado de `.svg`) nem bloco `<svg>` embutido em Markdown.
5. **Entregar ao dono.** Apresente a pergunta, a frase de leitura e o link servido em bloco de código quando houver; onde a superfície aceita HTML na conversa, entregue o HTML autônomo diretamente.

## O que a conferência visual recusa

A conferência visual (`gabarito:conferir-diagramas`) avalia mesa (1440 px) e celular (390 px) nos temas claro e escuro e recusa:

1. texto cortado dentro da caixa, do cabeçalho, da nota ou do título;
2. caixa sobre caixa, ou sobre título e nota;
3. caixa fora da sua seção ou apontando seção inexistente;
4. letra visível abaixo de 14 px;
5. seta fora do ângulo reto, seta que atravessa caixa ou texto, ou script de desenho que não conclui no prazo;
6. duas setas correndo no mesmo trilho;
7. rótulo longe da sua seta, riscado por ela, ou sobre caixa, outra seta ou outro rótulo;
8. contraste de texto abaixo de 4,5:1 (WCAG 1.4.3) ou contraste não textual abaixo de 3:1 em bordas e setas (WCAG 1.4.11), no tema claro ou no escuro;
9. cor de estado ou semáforo em seção ou caixa;
10. cor fora dos tokens, token usado sem declaração em `:root`, ou token inexistente ou divergente de `platafirma-ui/src/tokens.css`;
11. dependência externa (`http://`, `https://`, `@import`, `<link>` ou `src=` de fora);
12. figura que pede rolagem horizontal a 1440 px, ou que encolhe sem rolar a 390 px;
13. ausência ou incompletude da alternativa acessível às ligações quando `svg.setas` traz `aria-hidden="true"`.

Avisa, sem recusar, quando duas setas se cruzam ou quando o último trecho de uma seta fica curto demais para a ponta.
