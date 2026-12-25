# Card em especificar entregas

Como escrever o corpo da feature que desmonta uma solução conhecida em entregas apostáveis, antes de circular e antes da aposta. Leia junto com `card.md`, `generos/proposta.md`, `vozes/argumentativa.md` e `tarefas fluxo ler especificar-entregas`. O dono precisa conseguir apostar lendo só a feature.

## Os oito campos neste fluxo

| Campo | Bloco | O que entra na feature de especificação |
|---|---|---|
| Problema | entrada | a dor de uso e o custo de quem sofre |
| Resultado esperado | entrada | o que alguém passa a fazer diferente, o sinal que mede e as cenas de uso no presente, com pessoa ou cadeira como sujeito |
| Premissas | entrada | o apetite (nasce na aposta após pareceres integrados e conta apenas fitas de entregas, incluindo entregas documentais principais e excluindo formalização e produtos documentais acessórios), o recorte de escopo com destino e toda restrição do tipo «não pode fazer X» |
| Diagnóstico | miolo | o que se mediu ou leu e muda a solução |
| Propostas | miolo | a troca central e como os rascunhos se ligam e respondem ao Problema, sem repetir o desenho de cada parte; proposta até a aposta e compromisso após a aposta |
| Riscos | miolo | os quatro riscos de produto que podem derrubar a solução e o corte ou medida que trata cada um |
| Compromissos | saída | o inventário (peças, regras de negócio e produtos documentais), compromissos concretos que implementam a solução |
| Avaliação | saída | conferências em três partes que provam a entrega |

## Como redigir cada campo

- **Problema.** Nomeie quem sofre pelo papel e o custo concreto (tempo, retrabalho, erro ou decisão às cegas). Reescreva qualquer frase com cara de falta de solução («não tem comando», «mora em X e não em Y») pelo que a pessoa tenta fazer e onde trava.
  - Ruim: «A porta mora no repositório do harness, e não no core.»
  - Bom: «A mesma cadeira recebe instruções diferentes conforme o programa em que o dono a abre, porque o texto de arranque foi escrito à mão para cada programa. O dono descobre quando a cadeira erra.»
- **Resultado esperado.** Escreva o que a pessoa passa a fazer diferente e o sinal que mede isso (havendo épico, aponte o estado futuro dele nas palavras do épico). Escreva as cenas de uso uma por linha, no presente, com pessoa ou cadeira como sujeito; leve comportamento de componente para regra no inventário.
- **Premissas.** Registre o apetite apostado pelo dono em fitas e o corte acordado (estimativa de quem constrói vai a comentário), mais toda restrição do tipo «não pode fazer X» e o destino do que saiu do escopo.
- **Propostas.** Abra a primeira frase pela troca central: o que passa a existir no lugar do quê. Depois diga como os rascunhos se ligam e respondem ao Problema, sem repetir o desenho de cada parte, porque a tela mostra os rascunhos logo acima do texto. Frases com «quando» são cena de uso ou regra e pertencem ao Resultado esperado ou ao inventário.
  - Ruim: «Quando a cadeira lapida a feature, ela grava cada peça, regra e produto documental como item do inventário.»
  - Bom: «A lista sai do corpo do card e vira dado do rastreador, ligada à feature. O corpo fica com a aposta numa tela, e o rastreador entrega a lista em fatias conferindo ligações.»
- **Riscos — quatro riscos de produto.** Avalie a solução proposta sob os quatro riscos de produto: valor (quem usa não quer ou não adota), usabilidade (quem usa não entende ou não consegue operar), viabilidade técnica (a casa não consegue construir ou manter) e viabilidade de negócio (não cabe em norma, acesso, governança ou sustento da casa). Diga o que derrubaria cada ponto e o corte ou medida que o trata.
- **Compromissos.** Detalhe o inventário nas três listas do rastreador seguindo `card.md`. Toda entrega fica na saída; integre insumos antes de citá-los como entrega.
- **Avaliação.** Coloque uma conferência por linha em três partes: o nome, a leitura ou ação exata e o resultado que aprova.
