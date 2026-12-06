# Visão

Fazer quem vai aderir a uma solução entender o modelo dela e reconhecer nele o próprio problema.

- **Voz:** expositiva · **Intento:** entender · **Densidade:** desenvolvida · **Língua:** especialista
- **Classes:** produto, no documento que a casa chama Problema e Direcionamento. Serve também à estratégia da organização. Quando a classe declara seções, a régua delas vence a deste arquivo.
- **Pergunta do leitor:** que problema é este, em que modelo ele acontece e para onde a solução vai em cada parte dele, seja qual for a forma de implementá-la?

Quem lê precisa sair convencido de que o modelo traduz o problema dele. No produto, é o arquiteto da organização que vai adotá-lo; na estratégia, é quem vai executá-la ou decidir sobre ela. Lê do começo ao fim, e cada seção prepara a seguinte.

## O que entrega

1. O problema: a frase do problema, quem o vive, quem precisa ser convencido e o que se usa hoje no lugar da solução.
2. As premissas: o que a solução afirma sobre o mundo e sobre o que dá para fazer, cada uma com o que a derrubaria.
3. O modelo: o caminho de quem tem o problema, da necessidade ao resultado, com um diagrama, fechando em como a coisa é feita hoje.
4. A quebra: os problemas em que o problema se divide, na ordem da jornada de quem o vive, e o custo deles somados.
5. O direcionamento: a ideia central da solução e o que ela faz a respeito de cada problema da quebra.
6. Os guard-rails: o que nenhuma forma de implementar pode fazer, cada um com a razão.
7. O FAQ: as perguntas de quem usa, de quem decide e de quem constrói, com a resposta.

## Régua

- **Vale para qualquer forma de implementar.** O teste é trocar a peça: no produto, um serviço ou um motor; na estratégia, um projeto ou uma iniciativa. Se a solução continua a mesma com outra peça no lugar, a peça só aparece de passagem, no fim do modelo, quando ele diz como a coisa é feita hoje. Se a solução vira outra, o que mudou é deste documento.
- **O leitor se convence por reconhecer o próprio problema,** e não por argumento de venda. O texto explica o que vale sempre, com o porquê, sem adjetivo de vitrine.
- **Língua de negócio, densa.** O vocabulário é o do problema e de quem o tem, sem nome de peça nem de tecnologia. O termo próprio da solução se explica na primeira vez em que aparece, na palavra de quem usa.
- **Prosa corrida no problema, no modelo, na quebra e no direcionamento.** Itens só nas premissas e nos guard-rails, e o FAQ em pergunta e resposta. Lido em sequência, o documento não pode parecer uma lista de conferência.
- **A quebra e o direcionamento andam juntos.** Os dois seguem a mesma ordem, e o problema sem direcionamento fica à vista, como lacuna.
- **Fica fora:** o pitch, que convence quem decide uma aposta e acaba com ela; a especificação de peça, que diz como um serviço, motor ou tela é por dentro; e a mudança proposta, como a feature, que se fecha na entrega.

Exemplo:

- Ruim: «O motor de busca combina recuperação vetorial e um juiz por modelo de linguagem para ranquear os trechos do acervo.»
- Bom: «Depois de cada volta, a busca julga se o que voltou basta. Se basta, ela para. Se não basta e ainda há paciência, o que a volta ensinou entra na pergunta, e a procura gira de novo.»

## Antes de gravar

1. Trocando qualquer peça que o texto cita, o documento continua verdadeiro fora do trecho sobre como a coisa é feita hoje?
2. O problema diz quem o vive, quem precisa ser convencido e o que essa pessoa usa hoje no lugar?
3. Cada premissa diz o que a derrubaria, e cada guard-rail é conferível por alguém de fora?
4. Cada problema da quebra tem o seu parágrafo no direcionamento, na mesma ordem, ou aparece como lacuna?
5. Lido em sequência, o texto corre como explicação, e não como lista de conferência?
