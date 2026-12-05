---
name: diagrama
description: "Use antes de desenhar ou refazer figura de arquitetura (camadas, módulos, componentes, alocação ou fluxo): traduz o modelo da casa para a tela num HTML autoral. NÃO dispare para gráfico de dado, ilustração de página nem desenho de tela."
---

# Diagrama

## O que aciona

Use SEMPRE que o dono, uma story ou você mesmo for desenhar ou refazer uma figura de arquitetura. Siga ANTES de escrever a figura. NÃO dispare para gráfico de dado (série, barra), para figura que sai de um dado e se regenera sozinha, para ilustração de página nem para desenho de tela. Quando o fluxo tem menos de três passos e nenhum ramo, escreva uma lista numerada.

## O que dispara

Traduzir um modelo para a tela: o que a casa diz das coisas que a figura mostra vira um desenho que o dono abre no navegador e que o próximo agente lê e edita pelo código. A figura tem de cumprir duas coisas: ficar bonita para quem olha e legível para quem a edita.

1. **Ler o modelo.** Escreva numa frase a pergunta que a figura responde, com as palavras de quem pediu. Busque na casa as fichas e as ligações do que a figura vai mostrar e use os nomes do fichário.
2. **Ler o padrão.** Leia a referência da figura (`busca ler referencia:figura`): forma, cor, o que não se desenha e produção. É o padrão de diagrama do dono.
3. **Escrever a figura.** Escreva um arquivo HTML (ou SVG) só, composto por você: a posição, o agrupamento, o destaque e a legenda são decisão sua, e não de um motor de layout. O texto fica em texto, nunca convertido em traçado. Ponha interação (foco por grupo, clique para inspecionar) quando ela ajudar a ler. Tire a cor e a medida dos tokens do design system sempre que der.
4. **Olhar antes de entregar.** Onde a superfície mostra HTML, abra a figura e olhe: texto cortado, sobreposição, seta que diz o contrário do que devia. Corrija no arquivo.
5. **Gravar e entregar.** Grave o arquivo ao lado da ficha, em `instancias/figura/<AAAA-MM-DD>-<slug>.html` no platafirma-casa, e a ficha `.md` com a pergunta, o ponteiro para o arquivo e a leitura em prosa, sem bloco Mermaid. Leve à main e entregue ao dono o link do arquivo na main.

## O que você não faz

- **Não repita a figura em Mermaid, d2 ou outra fonte de layout automático.** O forge e a wiki renderizam o bloco sozinhos, e é essa versão, pior, que chega ao leitor.
- **Não publique PNG ou JPG como figura.** A imagem perde o texto que o próximo agente precisa ler.

## Os tipos de figura

| Tipo | Responde |
|---|---|
| `camada` | quem usa o quê, na ordem de baixo para cima |
| `modulo` | como o código se divide |
| `componente-e-conector` | o que roda e como conversa |
| `alocacao` | onde cada coisa roda, ou quem responde por cada parte |
| `fluxo` | como algo anda, passo a passo, com ramo e volta |

Uma figura responde uma pergunta só. O desenho que põe um fluxo em cima e, em faixas embaixo, o que o sustenta responde duas: faça duas figuras, ou uma com foco que separe as duas leituras.

Use até quatro categorias técnicas por figura, e a caixa de cadeira (ator) leva a cor de cadeira, em outra dimensão. Categoria é só de componente técnico: a caixa de negócio, como capacidade ou processo, sai neutra. Nenhuma caixa leva ícone ou glifo: o tipo vai escrito no rótulo.
