# Card

Como se escrevem o corpo do card em cada fluxo, os itens do inventário da feature e o comentário no rastreador. A estrutura dos três blocos (entrada, miolo e saída), os estágios e as guardas do rastreador moram em `busca ler referencia:card` e no molde do fluxo (`tarefas fluxo ler <fluxo>`); a redação específica de cada fluxo fica em `card/<fluxo>.md`. Quando este guia e a classe brigarem, vale a classe.

O card tem dois leitores. O dono lê o corpo, aposta e valida as regras, e larga o card quando trava num termo que não conhece ou num mecanismo que não é dele. Quem constrói lê o inventário e o plano técnico e precisa de exatidão. O corpo se escreve para o dono, e o inventário, para quem constrói.

## Fluxos do card

Abra o guia do fluxo antes de redigir o primeiro rascunho:

- `card/criar-frente.md` — épico em criar frente.
- `card/desenhar-solucao.md` — feature em desenhar solução.
- `card/especificar-entregas.md` — feature em especificar entregas (junto com `generos/proposta.md`).
- `card/construir-entrega.md` — story em construir entrega.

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

- **No épico:** o que passa a ser verdade, e para quem («As cadeiras trabalham só na casa nova»).
- **Na feature:** a coisa que vai existir, pelo nome que quem a usa daria a ela.
- **Na story:** a mudança entregue, sem nome interno de arquivo, metáfora nem dois-pontos seguido de lista.

## O inventário da feature

Cada item se lê sem o corpo, porque a aba do card e a leitura da story o servem sozinho. Classe, chave e ligações são campos do item, e o texto não os repete.

### Peça

Escreva o nome da coisa como substantivo e o que ela faz para quem a usa, numa frase: «A aba Inventário, na tela do card aberto, que mostra ao dono as três listas, uma peça por vez.» Ação não é peça («criar o comando X» é tarefa de story). O comportamento da peça é regra dela.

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
