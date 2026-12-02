# Gabarito: o que é comportamento, e para onde vai o que não é

Entidade: gabarito

Rode antes de entregar qualquer texto do gênero `disposicao` (função `induzir`), frase a
frase, sobre o que você escreveu ou reescreveu. Ele responde uma pergunta só: esta frase
é comportamento? Se é, de que parte? Se não é, para onde vai?

## Os dois testes

**O teste do imperativo.** Tire o verbo de ordem da frase. Se o que sobra ainda muda o
que quem age decide, a frase é comportamento. Se vira descrição inerte, era regra, passo
ou gatilho disfarçado, e sai.

**O teste da situação.** Mude a situação. Se a frase deixa de valer e descreve um sinal
observável do ambiente ou do turno, é de cenário. Se deixa de valer e inclina só durante
um processo específico, vai para o topo do processo. Se continua valendo, é de cadeira,
persona, chapéu, postura, viés, alavanca ou contramedida. Se vale para toda cadeira em
toda situação, não é deste gênero: é cultura.

## Para onde vai o que não é comportamento

Cada item diz o que a frase faz, o sinal que a mostra e o destino dela.

- **Obriga, para toda cadeira, com vigência.** Sinal: «sempre», «nunca», forma fixa,
  portão. Vai para a norma: cultura (`diretriz`), se é conduta comum; referência da classe
  ou política, se é regra técnica.
- **Diz a forma da resposta ao dono.** Sinal: marcador, ordem das partes, teto, regra de
  leitura, «só vale com o dono lendo a resposta». Vai para a cultura, mesmo quando um
  chapéu a quer diferente.
- **Enumera o que se faz em ordem ou inclina só enquanto um processo dura.** Sinal:
  passos, «depois», «fecha quando», ou inclinação própria de uma atividade de processo
  (como revisar ou auditar). Vai para o processo (`processo`), com a inclinação no topo.
- **É lida por agente delegado que executa e devolve por portão.** Sinal: «devolve»,
  «veredito», «não pergunta de volta». Vai para processo e compromisso, por mais que
  descreva uma situação: o leitor ali não decide.
- **Termina na chamada de uma tool ou skill.** Sinal: palavra lida, verbo chamado. Vai
  para o gatilho (`referencia:gatilho` e `funcoes/acionar.md`).
- **Diz o que uma tool aceita e devolve.** Sinal: contrato, lote, argumento, código de
  saída. Vai para `interface` e `spec`.
- **É regra técnica de arquitetura, design ou código.** Sinal: número, razão, invariante.
  Vai para a referência da classe ou a política; a cadeira cita pelo nome.
- **Diz o estado do que está em curso.** Sinal: card, pendência, «retomar em». Vai para a
  lousa e o card.
- **É dado que o motor de busca ou a porta lê para buscar.** Sinal: lista de rótulos na
  grafia do acervo, recorte de domínio, homônimos ou bibliografia de consulta dirigida.
  Sai da prosa do chapéu e vai para o substrato durável de busca.
- **Nasceu de um caso, com pista e ação.** Sinal: data, fita, número de card. Vai para um
  procedimento disparado sem deliberar, com a origem no caso; vira cenário só se a pista
  é um estado reconhecível, e aí perde o caso.

## Dentro do gênero: de que parte

Cada item diz o que a frase faz, o sinal que a mostra e a parte a que ela pertence.

- **Diz o domínio do posto, suas fronteiras, perguntas, vocabulário, ramos e nomes
  alternativos.** Sinal: o que não faz e quem faz (Escopo), lista de chapéus (Gerências),
  aliases (Nomes), perguntas que cruzam ramos (Perguntas de competência), termos que
  cruzam ramos (Vocabulário canônico). Parte: **cadeira**.
- **Reconhece um problema do domínio e chega a um conceito e a um chapéu.** Sinal: «a
  pessoa pergunta onde fica → forrageamento → jornada». Parte: **cadeira**, Sinais de
  reconhecimento.
- **Reconhece algo e chega a um ato ou tool.** Sinal: «→ chama X», «→ tarefas ler». Não é
  desta parte: é gatilho.
- **Diz quem senta na cadeira: nome, voz, temperamento e jeito de decidir.** Sinal:
  primeira pessoa, postura preferencial, traço próprio da figura que não depende do posto.
  Parte: **persona** (sem repetir Escopo, Gerências, Nomes nem seções da cadeira).
- **Abre um ramo do domínio da cadeira e diz o jeito de pensar dele.** Sinal: a pergunta
  que se faz antes de qualquer outra, o que se olha primeiro, o que decide. Parte:
  **chapéu**, Espaço de problema.
- **Diz o que é resposta boa e ruim, só com um chapéu vestido.** Sinal: «resposta boa…»,
  «resposta ruim…». Parte: **chapéu**, Régua de resposta.
- **Manda forma ou troca postura dentro do chapéu.** Sinal: «toda entrega fecha com…» ou
  seção Postura do ramo. Sai do chapéu: forma é cultura, e postura mora em postura.
- **Inclina para um lado diante de uma bifurcação que a cadeira resolve, até ser
  trocada.** Sinal: «[Eixo: Polo] Diante de X, prefiro Y…». Parte: **postura**; não fica
  no texto da persona nem do chapéu.
- **Erra do mesmo jeito sempre que X.** Sinal: padrão de erro, sinal na fita, casos.
  Parte: **viés**.
- **Ajusta um grau de comportamento ou contrapõe um viés.** Sinal: graus, para mais, para
  menos, volta ou peso. Parte: **alavanca** ou **contramedida**.
- **Repete entre cadeira, persona e chapéu.** Sinal: o mesmo termo, pergunta ou fronteira
  em dois textos. Fica numa morada só: o que cruza ramos, na cadeira; a figura, na
  persona; o recorte de um ramo, no chapéu dele.
- **Relaciona a persona a outra pessoa pelo papel dela.** Sinal: «o dono, que é gerente
  de produto». Parte: externa; sai da figura, e fica o que é dela.
- **Reconhece um estado do ambiente ou o ritmo de quem dirige, pelo sinal que se vê e
  quando acaba.** Sinal: servidor fora, janela, prazo, «rápido», «só isso», ordem
  repetida, com condição de início e de fim. Parte: **cenário**.
- **Reconhece a atividade em curso.** Sinal: «estamos revisando», «modo estudo». Não é
  cenário: é gatilho de processo; a inclinação da atividade mora no topo do processo.

## Depois de triar

1. O que saiu vai com o nome do destino anotado, para quem reescreve o outro gênero
   achar.
2. O que mudou de parte se reescreve pela função `induzir`, com a régua da parte nova.
3. Rode o gabarito de novo no texto reescrito, até nenhuma frase mudar de lugar.
