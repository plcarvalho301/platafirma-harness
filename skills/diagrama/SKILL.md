---
name: diagrama
description: "Use SEMPRE ANTES de desenhar ou refazer figura de arquitetura ou fluxograma, mesmo sem pedido de diagrama («desenha a arquitetura de…», «mostra quem fala com quem», «faz o fluxo disso», «onde isso roda»). A figura sai em HTML pelo modelo da skill e passa pelo conferidor antes de chegar ao dono. NÃO dispare para gráfico de dado, figura que se regenera de um dado (como a teia), ilustração de página nem desenho de tela."
---

# Diagrama

## Quando

Use antes de desenhar ou refazer qualquer figura de arquitetura ou fluxograma, peça ela quem pedir. O mesmo esquema serve aos dois: a coluna é a raia, e a raia pode ser uma zona de rede, uma máquina, uma cadeira ou uma etapa. Quando o fluxo tem menos de três passos e nenhum ramo, escreva uma lista numerada.

Não use para gráfico de dado, para figura que sai de um dado e se regenera sozinha, para ilustração de página nem para desenho de tela.

## A cara da figura

A figura tem a cara das figuras do dono. `modelo.html`, nesta pasta, é uma delas e é o ponto de partida de toda figura nova.

- **Seções em coluna.** Cada seção é uma coluna de fundo claro, com borda e canto arredondado. No alto, à esquerda, vai o nome em negrito, na cor da seção; embaixo, uma linha que diz o que ela é. Lê-se da esquerda para a direita: de fora para dentro, de quem pede para quem entrega.
- **Níveis comuns a todas as colunas.** Cada caixa diz a coluna e o nível em que fica. Caixas ligadas ficam no mesmo nível sempre que der, para a seta sair reta.
- **Caixa branca.** Fio escuro, canto pouco arredondado e texto centrado: o título em negrito quando há e a descrição embaixo. A cor fica na seção, nunca na caixa.
- **Uma forma para cada coisa.** Retângulo para coisa e para passo, cilindro para banco, losango para decisão (com a pergunta dentro e cada saída rotulada) e pílula para o início e o fim do fluxo.
- **Seta em ângulo reto.** Sai do meio de um lado da caixa e chega no meio de outro. Para dobrar, usa o vão entre as seções ou a faixa livre acima delas. Tem uma ponta só; as duas pontas, só quando o dado anda mesmo nos dois sentidos. O rótulo é curto e fica junto da seta.
- **Tracejado** marca o que corre fora do caminho principal, e a legenda diz o que ele significa.
- **Nota** é texto cinza no pé da seção a que pertence.
- **Título** é a frase que a figura afirma. **Rodapé** traz em negrito o que não atravessa a fronteira, quando há, e a legenda das setas.
- **Cor.** Só os tokens do design system (`platafirma-ui`, `src/tokens.css`), copiados para o bloco `:root` do arquivo; nunca hex escrito à mão. Cada seção tira uma família de figura. O vermelho, o amarelo e o verde de estado não pintam seção nem caixa, porque se leem como estado. O resto da régua de cor é a do design system, e muda com ele.

## Como desenhar

1. **Ler o modelo da casa.** Escreva numa frase a pergunta que a figura responde, com as palavras de quem pediu. Busque as fichas e as ligações do que ela vai mostrar, e use os nomes do fichário nas caixas e nas setas.
2. **Partir do `modelo.html`.** Troque as seções, as caixas e a lista de ligações; o estilo e o script que desenha as setas ficam como estão.
   - A posição da caixa é `grid-column` e `grid-row` (coluna e nível), e a seção dela vai em `data-secao`.
   - Cada seta é uma linha do bloco `ligacoes`: `de` e `para` (os ids das caixas), `sai` e `chega` (cima, baixo, esquerda ou direita) e, quando precisa, `rotulo`, `tracejada`, `ambos`, `sai_em` e `chega_em` (o ponto ao longo do lado, de 0 a 1) e `via`, que força o corredor (`{"x": "secao-a|secao-b"}` é o vão entre duas seções; `{"y": "raia"}` é a faixa de cima).
   - O arquivo continua a abrir sozinho: nada de biblioteca, fonte ou imagem de fora.
3. **Conferir.** Rode `python3 conferir.py <figura.html>`. A figura só segue com saída 0. Depois olhe as duas fotos que o conferidor grava, a de mesa e a de celular, porque ele mede o que se mede e o resto é olho.
4. **Gravar.** A figura nasce como rascunho no card (`vira: figura`). Integrada, vira o par `instancias/figura/<AAAA-MM-DD>-<slug>.html` e `.md` no `platafirma-casa`; o `.md` traz a pergunta e a frase de leitura. Quando a casa muda e a figura é refeita, nasce outra figura, que aponta a antiga como superada.
5. **Entregar ao dono** a pergunta, a frase de leitura e o link da figura em bloco de código. Onde a superfície mostra arquivo na conversa, mande também o HTML.

## O que o conferidor recusa

O conferidor abre a figura num navegador sem tela, a 1440 px e a 390 px, e recusa:

1. texto cortado dentro da caixa;
2. caixa sobre caixa, ou sobre título e nota;
3. caixa que escapa da sua seção;
4. letra abaixo de 14 px;
5. seta fora do ângulo reto, ou que atravessa caixa ou texto;
6. duas setas correndo no mesmo trilho;
7. rótulo longe da sua seta, riscado por ela, ou sobre caixa, outra seta ou outro rótulo;
8. contraste do texto abaixo de 4,5:1 contra o fundo que está de fato atrás dele;
9. cor de estado em seção ou caixa;
10. cor fora dos tokens, ou token usado e não copiado;
11. dependência de fora do arquivo;
12. figura que não cabe a 1440 px sem rolar. No celular ela rola de lado e não encolhe a letra.

Avisa, sem recusar, quando duas setas se cruzam ou quando o último trecho de uma seta fica curto demais para a ponta.

Sem o navegador, o conferidor faz só a leitura do arquivo e sai 3. Isso não libera a figura: confira onde houver navegador.
