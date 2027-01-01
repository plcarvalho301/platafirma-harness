# Card

Como se escrevem o corpo do card em cada nível, o título, as peças, regras e documentos da feature e o comentário no rastreador. Este guia e o guia do nível bastam para redigir. Quando este guia e a classe brigarem, vale a classe.

O card tem dois leitores. O dono lê o corpo, aposta e valida as regras, e larga o card quando trava num termo que não conhece ou num mecanismo que não é dele. Quem constrói lê os Compromissos e o plano técnico e precisa de exatidão. O corpo se escreve para o dono, e só o plano, para quem constrói.

## Níveis do card

Abra só o guia do nível do card, antes do primeiro rascunho:

- `card/epico.md` — a frente de trabalho.
- `card/solucao.md` — o desenho que compara caminhos.
- `card/feature.md` — a solução desmontada em entregas (junto com `generos/proposta.md`).
- `card/story.md` — a entrega.

Todos correm no mesmo fluxo, e `tarefas ler fluxo:entregar-valor --json` diz em que estágio cada nível espera cada campo.

## O corpo em três blocos

O Pedido abre o card, em até três frases, com o que foi encomendado nas palavras de quem pediu. Depois vêm oito campos, iguais em todos os níveis:

| Bloco | Campos | O que guarda |
|---|---|---|
| Entrada | Problema, Resultado esperado e Premissas | o combinado com o dono: o ponto de partida e os limites |
| Miolo | Diagnóstico, Propostas e Riscos | o trabalho da cadeira: investigação, comparação e incerteza |
| Saída | Compromissos e Avaliação | o combinado com o dono: o que se entrega e como se confere |

- **O miolo é solto.** Escreva e reescreva nele sem perguntar.
- **A entrada e a saída são o combinado.** Elas valem como aprovadas pelo dono até ele reclamar. Antes de escrever ou mudar o texto delas, leve a mudança a ele como proposta pronta, com o que muda e por quê, e siga com o resto do trabalho.
- **Troque em vez de acrescentar.** O card é texto móvel: a informação nova substitui o texto que ela muda, porque o card que só cresce obriga quem chega a descobrir o que ainda vale.
- **A decisão do dono entra no campo que ela decide,** com a alternativa que ele descartou e, quando mudou um documento da casa, a chave da referência onde passou a morar. Ela não ganha seção nem marca própria e não fica em comentário, porque fechar o card apaga os comentários.
- **Cada coisa no seu campo.** A restrição do tipo «não pode fazer X» vai às Premissas, e a entrega fica só na Saída. Os rascunhos em escrita são as propostas do miolo, e o campo Propostas diz como eles se ligam e respondem ao Problema.
- **Só o que foi pedido.** Teste, lint, prova automática, portão e conferência a mais só entram no card quando o dono os pediu com todas as letras.

## Em todo o card

- **Cada seção se lê sozinha.** O dono lê uma seção sem as outras. O termo da casa leva o nome comum ao lado na primeira vez em cada seção, e o nome que só outra seção explica não entra.
- **Uma palavra para cada coisa.** O termo que nomeia duas coisas no mesmo card obriga quem lê a adivinhar qual é. Dê um nome a cada coisa e não o troque.
- **Sem ponteiro para o próprio card.** O texto não manda ler outra parte do card nem um rascunho dele, porque quem lê já tem o card na frente e o ponteiro só interrompe. Escreva ali o que importa para decidir e corte o resto.
  - Ruim: «O contrato de cada ato e o que muda em cada régua estão no rascunho 517.»
  - Bom: «Cada ato passa a fazer sempre a mesma coisa, e nenhum deles recusa por regra própria.»
- **A corrente pelo conteúdo.** O vínculo entre problema, proposta e compromisso aparece no que o texto diz: o compromisso repete em palavras o critério, o fato ou a alternativa de que saiu, sem remeter ao campo onde ele foi escrito.
- **O item pelo nome.** A peça, a regra ou o documento de que a frase trata aparece pelo nome, no corpo, no comentário e na story que cita regra do pai. A posição numa lista não serve em lugar nenhum, porque muda quando um item sai.
- **O que o rastreador guarda fica fora.** Ordem, estado, executor, bloqueio e data de decisão aparecem na tela do card, e o texto que os repete envelhece sem aviso.
- **Seções emprestadas.** A regra de negócio segue a régua da regra em `generos/diretriz.md`; a conferência de saída segue a régua dos itens em `generos/verificacao.md`; a falha que contesta proposta segue `generos/revisao-critica.md`.

## Título

O título é o rótulo do cartão no quadro e nomeia a mudança que o card traz, pelo nome comum. Quem lê só o título sabe o que o card quer fazer e até onde ele vai. Ele cabe em duas linhas; o que excede vai ao corpo.

- **No épico:** o paradigma novo, dito como o que passa a ser verdade e para quem («As cadeiras trabalham só na casa nova»).
- **Na solução:** o que se vai desenhar, pelo nome comum, sem o nome da alternativa escolhida.
- **Na feature:** a coisa que passa a existir ou a mudar, pelo nome que quem a usa daria a ela.
- **Na story:** o verbo da mudança e onde ela acontece («Remover a trava que impede esvaziar seção de card»), sem nome interno de arquivo, metáfora nem dois-pontos seguido de lista.
- **Na tarefa:** o passo com verbo, o que muda e onde.
- **Na ideia:** o nome da mudança como ela se enxerga na captura; a explicação vai ao corpo livre.

O título nomeia a mudança, e não a solução que a cadeira escolheu: o nome de uma alternativa da comparação não vira o nome do card. Ele acompanha o escopo. Quem muda o Pedido, o Problema, as Propostas ou os Compromissos relê o título no mesmo ato e o troca com `tarefas trocar <card>`, com `titulo` nos dados, quando o escopo cresceu, encolheu ou mudou de lugar.

## Tarefa, ideia e pequena entrega

- **Tarefa:** diga o que muda naquele passo, em que arquivos, que referência abrir se travar e como se vê que deu certo. A tarefa com plano de vários passos é story.
- **Ideia:** o título basta, com o produto quando já se sabe qual é. O corpo é um texto só, sem os oito campos.
- **Pequena entrega:** o plano vai na tabela dos Compromissos, uma linha por conserto, e a Avaliação recebe o que se viu de cada um no ar.

## Peças, regras e documentos da feature

Eles vão nos Compromissos, cada grupo sob um subtítulo `###`. Cada item se entende sozinho, porque a story o cita sem trazer os outros. A feature vai à aposta com a lista completa: ao menos uma peça ou um documento, e cada regra com frase, porquê e ao menos um caso.

### Peça

Escreva o nome da coisa como substantivo e o que ela faz para quem a usa, numa frase: «A lista do que espera o dono, no quadro, que junta num lugar os cards que pedem decisão dele.» Ação não é peça («criar o comando X» é tarefa de story). O comportamento da peça é regra dela, e documento vai no grupo dos documentos.

### Regra de negócio

A regra leva três partes:

- **A frase** diz a regra, e não um caso: o que a casa passa a fazer, guardar ou proibir, numa oração que o dono valida lendo só ela, pela régua da regra em `generos/diretriz.md`. Teste: mudar a frase muda o que a casa faz, guarda ou cita? Se só muda o jeito de a máquina chegar ao mesmo resultado, é mecanismo.
- **O porquê** diz o motivo numa oração, sem repetir a frase com outras palavras. É dele que quem constrói tira o caso vizinho.
- **Os casos**, de um a três, na forma «caso → resultado», na língua de quem usa. A seta liga a situação ao resultado, e não faz as vezes do verbo da regra.

O mecanismo, que diz como o código cumpre a regra (campo, formato, prazo ou módulo), é de quem constrói: fica no plano da story, fora da feature, e não carrega teste, lint, prova automática nem portão que o dono não pediu com todas as letras no card.

Exemplo:

```
frase:  todo arquivo que um programa lê é cópia gerada, e nunca fonte
porquê: a cópia escrita à mão diverge sem ninguém ver
casos:  arquivo do posto editado à mão → a geração seguinte o sobrescreve
        cópia diferente da gerada → a esteira do posto reprova
```

### Documento

Nomeie o documento, com a chave dele ao lado, e diga se ele nasce, muda ou sai. O texto novo se escreve num insumo do card, e não nos Compromissos.

## O comentário

Para escrever comentário no rastreador, siga `generos/micropublicacao.md` e `vozes/argumentativa.md`.
