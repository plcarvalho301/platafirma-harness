---
name: diagrama
description: "Use SEMPRE antes de desenhar ou refazer figura de arquitetura (camadas, módulos, o que roda e como conversa, onde roda, fluxo com ramo). A figura sai em HTML composto à mão e se grava direto. NÃO dispare para gráfico de dado, figura que se regenera de um dado, ilustração de página nem desenho de tela."
---

# Diagrama

## O que aciona

Use SEMPRE que o dono, uma story ou você mesmo for desenhar ou refazer uma figura de arquitetura. Siga ANTES de escrever a figura. NÃO dispare para gráfico de dado (série, barra), para figura que sai de um dado e se regenera sozinha, para ilustração de página nem para desenho de tela. Quando o fluxo tem menos de três passos e nenhum ramo, escreva uma lista numerada.

## O que dispara

Desenhar a figura em HTML composto à mão e gravar o HTML. Você decide onde cada caixa fica, o que se agrupa, o que se destaca e o que a legenda diz. A régua de forma e de cor da casa (o que cada forma significa, as famílias de cor, o que não se desenha) está na referência da figura, `busca ler referencia:figura`, e vale inteira aqui.

1. **Ler o modelo.** Escreva numa frase a pergunta que a figura responde, com as palavras de quem pediu. Busque na casa as fichas e as ligações do que a figura vai mostrar, e use os nomes do fichário em cada caixa e em cada seta.
2. **Escrever o HTML.** Um arquivo só, que abre sozinho no navegador: o estilo e o script ficam dentro dele, sem biblioteca de fora. A cor, o tamanho do texto e o fio saem das variáveis do `tokens.css` do design system (`platafirma-ui`, em `src/tokens.css`), copiadas para um bloco `:root` no próprio arquivo; nunca de hex inventado. O desenho é SVG em linha ou HTML com CSS, e o texto fica em texto, para quem vier depois ler e editar. Desenhe para 760 px de largura e confira que ainda se lê na tela do celular. Ponha interação (foco por grupo, clique que mostra o detalhe) só quando ela ajuda a ler.
3. **Olhar antes de entregar.** Abra o HTML onde a superfície mostra página e olhe: texto cortado, caixa sobre caixa, seta que cruza outra sem precisar, rótulo longe da sua seta, seta que diz o contrário do modelo. Corrija no arquivo e olhe de novo.
4. **Gravar.** Grave o HTML no platafirma-casa, em `instancias/figura/<AAAA-MM-DD>-<slug>.html`, ao lado do texto da figura, `<AAAA-MM-DD>-<slug>.md`, que diz a pergunta que ela responde e a frase de leitura. Leve os dois à main.
5. **Entregar ao dono.** Entregue a pergunta, a frase de leitura e o link do HTML na main, em bloco de código. Onde a superfície mostra arquivo na conversa, mande também o HTML. A correção do dono se faz no mesmo arquivo. Quando a casa muda e a figura é refeita, nasce outra figura, que aponta a antiga como superada.

O HTML é a figura. Não se grava PNG nem SVG ao lado dele, e a figura não passa pela peça diagrama, por Mermaid, d2, PlantUML ou Graphviz.

## Os tipos de figura

| Tipo | Responde |
|---|---|
| camada | quem usa o quê, na ordem de baixo para cima |
| módulo | como o código se divide |
| componente e conector | o que roda e como conversa |
| alocação | onde cada coisa roda, ou quem responde por cada parte |
| fluxo | como algo anda, passo a passo, com ramo e volta |

Uma figura responde uma pergunta só. Duas perguntas são duas figuras, ou um HTML com foco que separa as duas leituras.

A figura usa até quatro categorias técnicas, e a caixa de cadeira (ator) leva a cor de cadeira, em outra dimensão. Categoria é só de componente técnico: a caixa de negócio, como capacidade ou processo, vai sem categoria e sai neutra. Nenhuma caixa leva ícone ou glifo: o tipo vai escrito no rótulo.
