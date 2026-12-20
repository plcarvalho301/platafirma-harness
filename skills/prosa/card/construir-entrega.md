# Card em construir entrega

Como escrever o corpo da story (card de entrega) antes de gravar. Leia junto com `card.md` e `tarefas fluxo ler construir-entrega`. Quem lê precisa enxergar de imediato o que a cadeira dona contratou em linguagem comum e separá-lo do plano técnico que a executora desenhou.

## Os oito campos neste fluxo

| Campo | Bloco | O que entra na story |
|---|---|---|
| Problema | entrada | quem é afetado pelo papel, o que não consegue fazer hoje e, havendo pai, a regra ou a peça do pai que a story cumpre |
| Resultado esperado | entrada | situações e resultados observáveis no ar, uma linha cada |
| Premissas | entrada | o raio de ataque, as travas com o motivo, o ambiente (repositório, verbo e referência de partida), a entrega (caminho, fitas, homologação e promoção) e os cortes de escopo com destino |
| Diagnóstico | miolo | fatos, cards, levantamentos e o estado medido no código que embasam a execução |
| Propostas | miolo | regra nova, no formato «caso → resultado», até receber validação do dono, quando passa a compromisso |
| Riscos | miolo | o que pode derrubar a Avaliação e o corte ou medida que o trata |
| Compromissos | saída | as regras de negócio vigentes que a story cumpre e o plano (medido em, passos, peças e raio emendado) |
| Avaliação | saída | critérios observáveis no ar que fecham a story |

## Contrato separado do trabalho de quem executa

- **Língua comum no contrato.** Em Problema, Resultado esperado, Avaliação, travas e entrega das Premissas e regras vigentes dos Compromissos, diga tudo pelo nome comum, sem sigla, nome de arquivo, comando nem nome de componente. Leve detalhe técnico para o raio de ataque, o ambiente e o plano.
- **Resultado esperado em situação e efeito.** Escreva cada linha na forma «Quando acontece X → quem usa vê Y».
- **Travas com motivo.** Cada trava nas Premissas diz o que não se faz e o porquê na mesma linha, sem criar trabalho novo.
- **Entrega com lastro.** Mais de uma fita ou parada em homologação só entram nas Premissas citando a decisão do dono que autorizou.
- **Avaliação observável no ar.** Cada linha é algo que o dono ou quem usa vê ou faz no ar, respondível com sim ou não, sem comando nem script (a prova técnica mora no Confere da task).
- **Trabalho da executora.** Escreva plano, cortes nas Premissas e Riscos como escolha de quem executa, nunca como ordem do dono nem criando condição de entrega fora da Avaliação. Todo corte diz o que saiu, por quê e para onde foi.
- **Diagnóstico com endereço.** Ao lado de cada fato medido no código, aponte o arquivo, a linha ou a consulta que o mostrou.
- **Regras novas e insumos.** Regra nova nas Propostas vai no formato «caso → resultado» indicando se espera o dono ou a data de validação. Toda entrega fica nos Compromissos, e insumo em escrita se integra antes de virar compromisso.
