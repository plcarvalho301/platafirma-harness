# Card de épico

Como escrever o corpo do épico (a frente de trabalho) antes de circular e antes de ir ao dono. Leia junto com `card.md`. O teste do épico é simples: quem propuser uma funcionalidade amanhã precisa decidir, lendo só o épico, se ela cabe nele.

## Os oito campos no épico

| Campo | Bloco | Pergunta e o que entra no épico |
|---|---|---|
| Problema | entrada | o que dói hoje e com quem, dito em poucas linhas e sem a causa, que fica no Diagnóstico |
| Resultado esperado | entrada | o que se vê quando a frente acabou: o estado futuro, frase no presente sob a ótica de quem vive a mudança, e o sinal que aparece antes dela |
| Premissas | entrada | o que parece desta frente e não é, um item por linha com o destino, e toda restrição do tipo «não pode fazer X» |
| Diagnóstico | miolo | qual é o obstáculo: o caso atual em até três frases no presente, nomeando obstáculo observável e não desejo |
| Propostas | miolo | a primeira rodada de ação, como proposta da cadeira: os pedidos de solução ou de funcionalidade que abrem primeiro, cada um com o obstáculo que ataca |
| Riscos | miolo | o que faria a frente parar ou mudar de rumo |
| Compromissos | saída | o rumo e os princípios, entregas da frente; depois do sim do dono, também a decisão dele, com o rumo e a rodada aceitos, a alternativa descartada e a chave de cada referência que sustenta a frente |
| Avaliação | saída | o que se olha para dizer que a frente acabou; só se espera quando o épico vai à homologação |

Os quatro riscos de produto ficam fora do épico, porque ele não fixa solução.

## Como redigir cada campo

- **Diagnóstico.** Junte os sintomas numa causa observável só e diga por que ela não se resolve com uma única entrega.
- **Resultado esperado.** Escreva o mesmo caso do Diagnóstico sem o ponto em que trava, de modo que dê para julgar, lendo só a frase, se a frente já acabou.
- **Premissas.** Liste apenas o que alguém razoável esperaria achar no épico e diga para onde aquilo foi (ou que não se trata).
- **Propostas.** Escreva cada pedido da primeira rodada com o obstáculo do Diagnóstico que ele ataca, sem desenho, e tire da rodada o pedido que não cabe no rumo.
- **Compromissos — rumo.** Escreva uma frase que declare para que lado a casa puxa e o que esse rumo manda não fazer; sem descarte, volte ao Diagnóstico.
- **Compromissos — princípios.** Escreva de três a cinco regras em ordem de peso na forma «diante de X, puxo para Y, em vez de Z, porque W», onde Z é uma saída defensável que alguém razoável escolheria. Cada princípio passa em três testes: o oposto descartado é defensável por alguém razoável, a regra já decidiu um caso real ou teria destravado um caso parado, e ela carrega uma ideia só. Quando dois colidem, vence o de cima. A frente nova pode nascer com menos de três e ganhar os outros na correção de rumo.
- **Compromissos — decisão do dono.** Escreva o sim do dono com o rumo e a rodada que ele aceitou, a alternativa que descartou e a chave de cada referência onde a decisão passou a morar, e não em comentário, porque o comentário some quando o card fecha.
- **Valor acima de composição.** Escreva pelo valor e pelo que continua verdadeiro mesmo que a composição de features mude: nenhuma frase perde o sentido se todas as filhas forem trocadas por outras. Não nomeie peça interna, verbo, arquivo nem card, e não liste as filhas, porque o rastreador já as mostra junto do épico. O nome de produto ou de cadeira da casa entra quando define quem responde ou o que se oferece, e a chave da referência entra quando aponta onde a decisão do dono mora.
- **Corrente entre blocos.** Ligue o rumo e os princípios ao Diagnóstico que os motiva, faça o Resultado esperado decorrer dos Compromissos e escreva toda decisão do dono no campo que ela decide.
