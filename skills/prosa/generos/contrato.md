# Contrato

Fixar o que cada lado deve ao outro.

- **Voz:** impositiva · **Intento:** conferir · **Densidade:** corrente · **Língua:** especialista
- **Classes:** do nosso lado, chamada a chamada: interface de verbo, API, contrato da porta e arranque. Do outro lado, acordo continuado: integração externa, plano e pacto de serviço.
- **Pergunta do leitor:** o que quem chama envia e recebe, e o que volta quando falha? No acordo continuado: com que nível, limites e termos a casa conta?

O contrato pode ser descumprido por um dos lados, e mudá-lo quebra quem contava com ele. Por isso cada frase é algo que alguém de fora consegue conferir, e que, se mudar, faz outro acordo.

Três leitores chegam ao texto: quem chama, que não pode abrir o código do outro lado; quem presta, que vai mudar algo e precisa saber o que quebra; e o dono, que volta quando algo quebrou, para saber quem descumpriu o quê.

## O que entrega

1. O objeto e a fronteira: o que se troca, e o que parece fazer parte e não faz.
2. As obrigações de quem chama.
3. As operações, com entrada e saída.
4. A contrapartida.
5. Os erros e as recusas.

No acordo continuado, entra o nível prometido, com a medida e a janela em que vale.

## Ganchos

- O que trava o contrato.
- Regras de compatibilidade e evolução (expandir antes de contrair).
- Escopo e decisão de acesso na borda.
- Autenticação e credenciais (plano externo); como se mede e o efeito do descumprimento (pacto de serviço).

## Régua

- **O objeto pelo lado de quem chama,** em uma ou duas frases.
- **A obrigação de quem chama, conferível:** a credencial, a forma da entrada, o limite, o aviso; e o que acontece com quem não cumpre.
- **A promessa no presente, pelo lado de quem recebe:** «devolve», «responde em», «traz o campo». «Procura», «tenta» e «sempre que possível» não prometem nada.
- **Só o que se trataria como quebra.** O que pode mudar sem aviso não se promete, e quando quem chama tenderia a contar com isso, diga que não é prometido.
- **A resposta na falha também é contrapartida:** o que volta quando o erro é de quem presta, e quando o serviço ainda não está pronto.
- **Nível com número, medida e janela.** Promessa de nível sem número não se quebra, e por isso não promete.
- **Mudança que quebra é outro contrato.** O texto não se reescreve no lugar: nasce outro documento, ou expande antes de contrair.
- **Fica fora:** o mecanismo interno, que mora na especificação do serviço; onde o serviço responde e a versão em uso.

Exemplo:

- Ruim: «O serviço trata erros adequadamente e procura responder rápido.»
- Bom: «Falha interna devolve 502 só com o tipo do erro, sem trecho de consulta. Com o modelo ainda carregando, devolve 503 dizendo isso, e não 200 com resposta pior.»

## Antes de gravar

1. Quem chama, lendo só o objeto, sabe o que pode pedir e o que não faz parte?
2. Cada promessa é algo que quem chama consegue ver se recebeu?
3. O texto diz o que volta na falha?
4. Esta revisão quebra quem já conta com o contrato? Se quebra, é outro documento.
