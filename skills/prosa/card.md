# Card

Como se escrevem o corpo do card em cada fluxo, o título, os itens do inventário da feature e o comentário no rastreador. Este guia e o guia do fluxo bastam para redigir; as seções que o rastreador cobra em cada estágio saem de `tarefas fluxo ler <fluxo>`. Abra `busca ler referencia:card` só quando a dúvida for o que o card é: nível, fluxo, troca de caminho, quem responde ou onde ele espera o dono. Quando este guia e a classe brigarem, vale a classe.

O card tem dois leitores. O dono lê o corpo, aposta e valida as regras, e larga o card quando trava num termo que não conhece ou num mecanismo que não é dele. Quem constrói lê o inventário e o plano técnico e precisa de exatidão. O corpo se escreve para o dono, e o inventário, para quem constrói.

## Fluxos do card

Abra só o guia do fluxo em que o card corre, antes do primeiro rascunho:

- `card/criar-frente.md` — épico em criar frente.
- `card/desenhar-solucao.md` — feature em desenhar solução.
- `card/especificar-entregas.md` — feature em especificar entregas (junto com `generos/proposta.md`).
- `card/construir-entrega.md` — story em construir entrega.

## O corpo em três blocos

O Pedido abre o card, em até três frases, com o que foi encomendado nas palavras de quem pediu. Depois vêm oito campos, iguais em todos os fluxos:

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
- **O item pelo nome.** No corpo, a peça, a regra ou o produto documental de que a frase trata aparece pelo nome. A chave do item (`5000.r3`) serve ao comentário e à story que cita regra do pai. A posição numa lista não serve em lugar nenhum, porque muda quando um item sai.
- **O que o rastreador guarda fica fora.** Ordem, estado, executor, bloqueio e data de decisão aparecem na tela do card, e o texto que os repete envelhece sem aviso.
- **Seções emprestadas.** A regra de negócio segue a régua da regra em `generos/diretriz.md`; a conferência de saída segue a régua dos itens em `generos/verificacao.md`; a falha que contesta proposta segue `generos/revisao.md`.

## Título

O título é o rótulo do cartão no quadro e nomeia a mudança que o card traz, pelo nome comum. Quem lê só o título sabe o que o card quer fazer e até onde ele vai. Ele cabe em duas linhas; o que excede vai ao corpo.

- **No épico:** o paradigma novo, dito como o que passa a ser verdade e para quem («As cadeiras trabalham só na casa nova»).
- **Na feature:** a coisa que passa a existir ou a mudar, pelo nome que quem a usa daria a ela.
- **Na story:** o verbo da mudança e onde ela acontece («Remover a trava que impede esvaziar seção de card»), sem nome interno de arquivo, metáfora nem dois-pontos seguido de lista.
- **Na task:** o passo com verbo, o que muda e onde.
- **Na ideia:** o nome da mudança como ela se enxerga na captura; a explicação vai ao corpo livre.

O título nomeia a mudança, e não a solução que a cadeira escolheu: o nome de uma alternativa da comparação não vira o nome do card. Ele acompanha o escopo. Quem muda o Pedido, o Problema, as Propostas ou os Compromissos relê o título no mesmo ato e o troca com `tarefas editar <card> --titulo "<título>"` quando o escopo cresceu, encolheu ou mudou de lugar.

## Task, ideia e pequena entrega

- **Task:** diga o que muda naquele passo, em que arquivos, que referência abrir se travar e como se vê que deu certo. A task com plano de vários passos é story.
- **Ideia:** título e produto bastam, e o corpo é livre.
- **Pequena entrega:** o plano vai na tabela dos Compromissos, uma linha por conserto, e a Avaliação recebe o que se viu de cada um no ar.

## O inventário da feature

Cada item se lê sem o corpo, porque a aba do card e a leitura da story o servem sozinho. Classe, chave e ligações são campos do item, e o texto não os repete. A feature sai da lapidação com o inventário completo: ao menos uma peça ou um produto documental principal, cada peça com a classe e a regra dela ou a marca de sem regra, cada regra com frase, porquê e ao menos um caso, e cada produto documental com classe, ato, natureza e autoria.

### Peça

Escreva o nome da coisa como substantivo e o que ela faz para quem a usa, numa frase: «A aba Inventário, na tela do card aberto, que mostra ao dono as três listas, uma peça por vez.» Ação não é peça («criar o comando X» é tarefa de story). O comportamento da peça é regra dela, e documento é produto documental.

### Regra de negócio

A regra guarda quatro partes separadas, e cada uma tem um leitor:

- **A frase** diz a regra, e não um caso: o que a casa passa a fazer, guardar ou proibir, numa oração que o dono valida lendo só ela, pela régua da regra em `generos/diretriz.md`. Teste: mudar a frase muda o que a casa faz, guarda ou cita? Se só muda o jeito de a máquina chegar ao mesmo resultado, é mecanismo.
- **O porquê** diz o motivo numa oração, sem repetir a frase com outras palavras. É dele que quem constrói tira o caso vizinho.
- **Os casos**, de um a três, na forma «caso → resultado», na língua de quem usa. A seta liga a situação ao resultado, e não faz as vezes do verbo da regra.
- **O mecanismo** diz como o código cumpre a regra: campo, formato, prazo ou módulo. É de quem constrói, não vai ao dono e não carrega teste, lint, prova automática nem portão que o dono não pediu com todas as letras no card.

Exemplo:

```
frase:  todo arquivo que um programa lê é cópia gerada, e nunca fonte
porquê: a cópia escrita à mão diverge sem ninguém ver
casos:  arquivo do posto editado à mão → a geração seguinte o sobrescreve
        cópia diferente da gerada → a esteira do posto reprova
```

### Produto documental

Nomeie o documento que nasce, muda ou sai, sem repetir a classe, o ato, a natureza nem a autoria que já moram nos campos estruturados do item.

## O comentário

Para escrever comentário no rastreador, leia `busca ler referencia:comentario` (regras próprias da classe) junto com `generos/micropublicacao.md` e `vozes/argumentativa.md`.
