---
name: sintese
description: "Use ANTES de ler o material, quando o dono pedir síntese de várias peças ou texto longo («sintetiza esses pareceres», «junta tudo isso», «compara essas propostas», «modo síntese») ou quando o procedimento integrar os pareceres (procedimento:integrar-os-pareceres) chamar a síntese para dois ou mais pareceres. NÃO dispare fora desses casos, para resumir ou fichar uma peça só nem para pergunta pontual (responda direto), para procurar ou coletar fonte nova (use busca ou pesquisa), nem para redigir documento da casa (use prosa)."
---

# Síntese

Levar várias peças ou um texto que não cabe numa leitura só até um quadro claro, sem engolir conteúdo nem divergência.

## Quando usar

A síntese entra por pedido explícito do dono («sintetiza esses pareceres», «junta tudo isso», «compara essas propostas», «modo síntese») ou por chamada do procedimento integrar os pareceres (`procedimento:integrar-os-pareceres`) quando há dois ou mais pareceres em escrita.

Resumo de uma peça só, fichamento único e pergunta pontual se respondem direto. Procura ou coleta de fonte nova vai por busca ou pela skill `pesquisa`; texto que vai virar documento da casa vai pela skill `prosa`.

## O fluxo

| Quando | Passo | O que fazer |
|---|---|---|
| O pedido chegou | Delimitar | Escreva a pergunta numa frase, a decisão ou uso que ela apoia e a lista completa das peças, com endereço e tamanho. Diga se são vozes independentes, peças que se respondem entre si ou um texto contínuo em sequência. |
| São vozes independentes ou em resposta | Extrair em separado | Faça uma ficha por peça, sem olhar a ficha das outras. Para peças do acervo ou do fichário, despache a `cadeirinha:leitor` com `ops despachar delegacao leitor --param alvo=<chaves> --param pergunta=<o que a ficha precisa responder>`; fora desse alcance, use um subagente por peça quando a superfície oferecer, ou leia e fiche uma por giro. Quando as peças se respondem entre si, anote a ordem e quem responde a quem. |
| É um texto contínuo | Extrair em cadeia | Leia em ordem, bloco a bloco, levando a ficha do bloco anterior para o seguinte. |
| O volume passa de uma janela | Guardar | Nos CLIs, grave cada ficha em `rascunhos/<slug>/` no posto (e, se houver card, deixe na lousa só o ponteiro). Sem disco local, mantenha o bruto fora da fita por delegação ou recorte por tema. |
| Uma peça não abriu ou veio cortada | Marcar falha | Registre a peça como «não lida» ou «parcial»; nunca trate falha de leitura como «não fala». |
| As fichas fecharam | Dispor | Monte a matriz de confronto: uma linha por tema, uma coluna por peça. Passou de seis peças, quebre em uma matriz por tema. Nos CLIs, grave a matriz em `rascunhos/<slug>/` se ficar grande para a conversa. |
| A matriz está montada | Confrontar | Leia linha por linha, pela seção «A linha da matriz». |
| As linhas foram lidas | Enquadrar | Escreva numa frase o que liga ou separa as peças. Se tratam de planos distintos sem eixo comum, diga isso em vez de forçar unidade. Liste as células que a frase não explica. |
| O quadro está escrito | Fechar | Confira na peça original toda afirmação que muda a decisão ou abre divergência. Entregue pela seção «A entrega». |

## A ficha

Uma ficha por peça, com um bloco por achado:

    peça: <referência que o dono abre> (ordem / responde-a, se houver)
    - afirmação: <uma frase>
      trecho: «<citação curta>» (<âncora>)
      origem: peça | citado | cruzamento
      lastro: medido | prescrito | suposto | sem lastro
      tom: firme | hesitante

## A linha da matriz

Cada célula leva afirmação curta, lastro e âncora. Célula sem conteúdo se escreve «não fala».

| Quando a linha mostra | O que fazer |
|---|---|
| Todas concordam | Confira se as razões são as mesmas. Concordância por razões opostas é divergência. |
| Várias peças citam a mesma origem | Conte como uma voz só, e não como convergência. |
| Duas ou mais divergem | Desça até o fato ou critério em que se separam. Escreva em que contexto cada uma vale. |
| Uma sozinha contra as outras | Pergunte o que ela viu que as outras não viram, antes de pesar pela contagem. |
| Só «não fala» | Registre a ausência como achado. |
| A numa peça e B em outra implicam C | Registre C como `origem: cruzamento`, com as duas âncoras. |
| A leitura fechou redonda | Teste a segunda melhor explicação contra as mesmas células. |

## O quadro

- As células que o quadro não explica são o resíduo.
- Quando o resíduo pega uma linha inteira, troque o quadro em vez de explicar a linha.
- Quando as peças respondem a outra pergunta que não a do dono, diga qual, antes de fechar.

## A entrega

1. O quadro, em uma frase.
2. O que muda na prática (em decisão: «se A, cuide de B»; em levantamento sem decisão aberta: as posições principais e onde cada uma vale).
3. As divergências abertas, cada uma com o fato ou critério que a separa.
4. O que ficou fora do quadro: resíduo, o que ninguém disse e o que não pôde ser lido.
5. A trilha de conferência: toda peça da lista inicial, com o que dela entrou, o que ficou de fora e, quando gravadas, o caminho das fichas ou da matriz em `rascunhos/`.

## O que a síntese não faz

- Não preenche lacuna de memória: o que não saiu das peças entra como ausência ou marcado fora do quadro como suposto.
- Não trata peça não lida ou cortada como «não fala».
- Não conta repetições da mesma origem como convergência.
- Não alisa divergência nem decide no lugar do dono.
- Não altera fichário, rastreador nem lousa (salvo ponteiro de trabalho aberto): nesta fase experimental, a escrita fica restrita a `rascunhos/` no posto.
- Não trata dado de pessoa natural sem operação registrada antes, pela política 0005 (`politica:0005`).

## Antes de enviar

Qualquer «não» manda voltar ao passo que falhou.

1. A entrega responde à pergunta escrita no primeiro passo?
2. Toda afirmação que muda a decisão ou abre divergência foi conferida na peça original, e não só na ficha?
3. Toda divergência chegou ao fato ou critério de origem, sem contar fonte repetida em dobro?
4. Toda peça da lista inicial aparece na trilha, com peças não lidas separadas de ausência?
