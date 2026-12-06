# Especificação

Dizer como a peça ou o recorte é hoje, de modo que se confira contra ela. Nome alternativo: spec.

- **Voz:** descritiva · **Intento:** conferir · **Densidade:** desenvolvida · **Língua:** especialista
- **Classes:** peças construídas (serviço, inclusive o que roda por baixo de um verbo, stack, host, motor, componente, canal, experiência, tela, lousa, roteiro, habilidade, pipeline, esteira, delegação, automação, repositório) e recortes (capacidade, casa, conjunto de dados).
- **Pergunta do leitor:** o que esta peça faz no todo, de que é feita, como roda e como se confere? No recorte: o que cabe aqui, onde termina e quem decide?

Três leitores chegam ao texto. O primeiro é de fora da técnica, o dono ou uma cadeira de outra matéria, e precisa saber onde a coisa está no todo e o que para se ela cair; para ele, o lugar no todo vai em língua praticante. O segundo vai mexer nela e precisa do que não está na declaração. O terceiro volta quando algo quebrou, para saber o que a coisa deveria ser.

A declaração da coisa (o compose, a unit, o executável, a shape) é o golden, e o texto é referência sobre ela. O teste de cada frase é apagá-la: se a declaração ou a medição a devolvem, ela sobra.

## O que entrega

Na peça:

1. O lugar no todo, e o que ela não faz de propósito.
2. As partes.
3. As faces.
4. Como roda.
5. Como se confere.

No recorte:

1. O que é e o resultado.
2. A fronteira e a vizinha.
3. Quem decide.
4. Como se sabe que funciona.

## Ganchos

- Como se promove e reverte (stack).
- Passo a passo com guardas e recusa única (pipeline e esteira).
- Teto de autonomia (delegação e automação).
- Blocos, prazos e durabilidade (lousa e roteiro).
- Composição de telas e pontos de entrada (canal e experiência).
- Diferenciação e o que mudaria o recorte (capacidade); prazos de guarda, tabelas e eventos (conjunto de dados); arquitetura de topo (casa).

## Régua

### O lugar no todo

- **Primeira frase: o trabalho que a peça faz pela casa,** em palavras comuns, já situada. Não é a definição da classe nem o nome da tecnologia.
- **De quem recebe e a quem serve,** pelo que passa por ela, e o que para se ela cair, só o efeito que mais pesa.
- **Por que é assim,** em até três frases: a força que dá à peça a forma que ela tem, uma alternativa vencida e o que se cede em troca. Quem mandou e em que card não é razão: é log.
- **O que não faz de propósito,** com a razão em uma linha. É a decisão que não deixa rastro, e por isso a que o próximo operador «conserta» sem saber.

Exemplos:

- Ruim: «O montador é um serviço Python da stack porta que roda em contêiner.»
- Bom: «O montador junta, a cada abertura de sessão, o pacote de contexto que a cadeira recebe antes de trabalhar: persona, conduta, rotinas e o que ficou na mesa.»

### As partes

- **Por parte, a responsabilidade e a morada.** O que ela faz numa frase e onde mora. O que, não como.
- **Lista quando são três ou mais,** um item por parte, aberto pelo nome dela. A prosa fica com como as partes se juntam.
- **A peça sem documento próprio mora aqui.** Componente, substrato, configuração e memória de um serviço se descrevem no documento dele.

### As faces

- **Uma linha por face,** nomeada pelo que o outro lado faz com ela («ler o catálogo», «tombar uma obra»). Operação, erro e nível prometido moram no contrato.
- **O que atravessa a fronteira sem contrato:** o arquivo que a peça grava para outra ler, o evento que emite. Ninguém o prometeu, e alguém conta com ele.
- **O que a peça consome,** e o que acontece se a fonte falta.

### Como roda

- **O que só quem construiu sabe:** a ordem obrigatória entre dois atos, o invariante que o código assume, a armadilha em que o operador cai.
- **As alavancas que a casa decide para esta peça:** o que cada uma decide, a faixa em que faz sentido e o que acontece para menos e para mais.
- **O que não volta com o código:** o volume, a migração de esquema, o arquivo que outra peça já leu.
- **Quando adoece:** o sinal e o primeiro lugar a olhar.

Exemplo:

- Ruim: «O serviço deve ser operado com cuidado para manter a consistência do índice.»
- Bom: «A geração nova do índice sobe em sombra e só vira depois de medida; virar sem medir apaga a geração que servia, e não há volta sem reindexar.»

### Como se confere

- **O ato que confere, como se chama,** pronto para copiar. Ele olha a coisa, e não a existência das peças que a fazem. Quando não há ato, o texto diz isso numa linha.
- **Três resultados:** conforme, divergente e «não consegui olhar», cada um com o que autoriza. Só o primeiro fecha.
- **A divergência esperada separada da que é alarme.**

## Antes de gravar

1. Quem não é técnico, lendo só o lugar no todo, sabe onde a peça está, para que serve e o que para sem ela?
2. O que a peça não faz de propósito está dito, com a razão?
3. Cada parte tem responsabilidade e morada, e aparece num lugar só?
4. A conferência separa conforme, divergente e «não consegui olhar»?
