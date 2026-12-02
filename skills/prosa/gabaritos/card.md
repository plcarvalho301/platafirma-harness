# Gabarito: o card que se lê sem quem o escreveu

Entidade: gabarito

Rode antes de pedir parecer sobre um épico ou uma feature, e antes de gravar um
comentário, sobre o que você escreveu ou reescreveu: seção a seção no corpo, item a item
no inventário (as listas de peças, regras de negócio e produtos documentais ligadas à
feature), a primeira linha e a justificativa no comentário. Ele responde uma pergunta só:
cada parte do card se entende na primeira leitura, por quem não a escreveu?

O lint do card confere a forma por máquina. Os itens daqui se conferem pela leitura, por
quem escreveu.

Na feature aberta que ainda traz Peças, Regras e Produtos documentais no corpo, C8 não
vale, e os itens do inventário valem para as linhas do corpo até a cadeira dona
reescrever a feature.

## Corpo do épico e da feature

| # | Parte | Passa quando | Se falha |
|---|---|---|---|
| C1 | Problema | todo termo da casa leva o nome comum ao lado | ponha o nome comum na primeira vez |
| C2 | Problema | nenhuma frase diz o que falta construir («não tem», «falta um comando que», «mora em X e não em Y») | reescreva pelo que a pessoa tenta e onde trava |
| C3 | Problema | o custo de quem sofre está dito | diga o custo; sem ele, pergunte à cadeira dona antes de pedir parecer |
| C4 | Solução | as frases dizem a ideia, sem «quando» | leve a frase com «quando» a Uso ou ao inventário |
| C5 | Uso | em cada cena, quem age é uma pessoa ou uma cadeira | leve a cena em que age um componente ao inventário, como regra |
| C6 | Sai quando | cada conferência tem a linha dela, com as três partes | parta a linha ou complete as partes |
| C7 | Feature apostada | o Apetite está escrito, em fitas e com o corte | escreva o que o dono apostou |
| C8 | Feature | o corpo não repete peça, regra nem produto documental do inventário | tire do corpo; vale o item |
| C9 | Épico | nenhuma linha fora de Features nomeia peça, verbo, arquivo ou card | troque pelo que muda para quem usa |
| C10 | Épico | cada linha do Resultado tem a dela na Medida | escreva a medida, ou corte o resultado |
| C11 | Épico | cada linha de Features diz o papel da feature, e não o que ela tem dentro | corte o conteúdo, que mora na feature |

## Inventário da feature

| # | Parte | Passa quando | Se falha |
|---|---|---|---|
| I1 | Regra | mudar a frase altera o que a casa faz, guarda ou cita | é mecanismo: leve-o ao mecanismo de uma regra ou à story |
| I2 | Regra | a frase diz a regra, e não um caso | escreva a regra numa oração; o caso desce para os casos |
| I3 | Regra | o porquê diz um motivo, e não a frase com outras palavras | escreva o motivo; sem ele, pergunte a quem pediu a regra |
| I4 | Peça | o item nomeia uma coisa que se aponta e diz o que ela faz para quem a usa | o comportamento de outra peça vira regra, o documento vira produto documental e a ação vira story |

## Comentário

| # | Parte | Passa quando | Se falha |
|---|---|---|---|
| M1 | Primeira linha | cabe em 256 caracteres, traz a conclusão primeiro pelo nome das coisas e não repete destinatário, caso nem substituição no texto livre | corte o prefixo redundante e leve o detalhe aos campos estruturados |
| M2 | Primeira linha | trata um tema só | parta em dois comentários |
| M3 | Comentário | cita item do inventário pela chave ou pelo nome, e nunca pela posição numa lista | troque pela chave |
| M4 | Justificativa | cabe num parágrafo | leve o resto a um insumo do card (`tarefas insumo criar`) e aponte em `apoio` |
| M5 | Justificativa | não cita obra de fora no texto livre | leve a obra a um insumo do card e aponte em `apoio`; fica o fato medido na casa |
| M6 | Buraco | leva ao menos uma evidência medida em `apoio` e a linha `Tamanho` diz se a falha derruba, restringe ou é custo a pesar | complete `apoio` e `Tamanho`, ou registre como pergunta |
| M7 | Decisão | a linha `Descartado` diz a alternativa descartada e o porquê | escreva a linha `Descartado` |
| M8 | Fecho e revisão | está ligada à anterior e diz em palavras o que mudou no corpo ou no inventário | troque o rótulo solto pelo que mudou |

Conforme, o texto segue. Divergente, volta ao texto, e o gabarito roda de novo até nenhum
item falhar.
