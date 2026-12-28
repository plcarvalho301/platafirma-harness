# Card de feature

Como escrever o corpo da feature, o card que desmonta uma solução conhecida em entregas apostáveis, antes de circular e antes da aposta. Leia junto com `card.md`, `generos/proposta.md` e `vozes/argumentativa.md`. O dono precisa conseguir apostar lendo só a feature.

## Os oito campos na feature

| Campo | Bloco | O que entra na feature |
|---|---|---|
| Problema | entrada | a dor de uso e o custo de quem sofre |
| Resultado esperado | entrada | o que alguém passa a fazer diferente, o sinal que mede e as cenas de uso no presente, com pessoa ou cadeira como sujeito |
| Premissas | entrada | o apetite (nasce na aposta após pareceres integrados e conta apenas fitas de entregas, incluindo os documentos que são entrega e excluindo a formalização e os documentos acessórios), o recorte de escopo com destino e toda restrição do tipo «não pode fazer X» |
| Diagnóstico | miolo | o que se mediu ou leu e muda a solução |
| Propostas | miolo | a troca central e como os rascunhos se ligam e respondem ao Problema, sem repetir o desenho de cada parte; proposta até a aposta e compromisso após a aposta |
| Riscos | miolo | os quatro riscos de produto que podem derrubar a solução e o corte ou medida que trata cada um |
| Compromissos | saída | as peças, as regras de negócio e os documentos que implementam a solução |
| Avaliação | saída | conferências em três partes que provam a entrega |

## Como redigir cada campo

- **Problema.** Nomeie quem sofre pelo papel e o custo concreto (tempo, retrabalho, erro ou decisão às cegas). Reescreva qualquer frase com cara de falta de solução («não tem comando», «mora em X e não em Y») pelo que a pessoa tenta fazer e onde trava.
  - Ruim: «A porta mora no repositório do harness, e não no core.»
  - Bom: «A mesma cadeira recebe instruções diferentes conforme o programa em que o dono a abre, porque o texto de arranque foi escrito à mão para cada programa. O dono descobre quando a cadeira erra.»
- **Resultado esperado.** Escreva o que a pessoa passa a fazer diferente e o sinal que mede isso (havendo épico, aponte o estado futuro dele nas palavras do épico). Escreva as cenas de uso uma por linha, no presente, com pessoa ou cadeira como sujeito; leve comportamento de componente para regra nos Compromissos.
- **Premissas.** Registre o apetite apostado pelo dono em fitas e o corte acordado (estimativa de quem constrói vai a comentário), mais toda restrição do tipo «não pode fazer X» e o destino do que saiu do escopo.
- **Propostas.** Abra a primeira frase pela troca central: o que passa a existir no lugar do quê. Depois diga como os rascunhos se ligam e respondem ao Problema, sem repetir o desenho de cada parte, porque a tela mostra os rascunhos logo acima do texto. Frases com «quando» são cena de uso ou regra e pertencem ao Resultado esperado ou aos Compromissos.
  - Ruim: «Quando a última story fecha, o rastreador põe a feature na lista do que espera o dono.»
  - Bom: «A carta de aviso sai, e no lugar dela o dono ganha uma lista só, com tudo o que espera decisão dele.»
- **Riscos — quatro riscos de produto.** Avalie a solução proposta sob os quatro riscos de produto: valor (quem usa não quer ou não adota), usabilidade (quem usa não entende ou não consegue operar), viabilidade técnica (a casa não consegue construir ou manter) e viabilidade de negócio (não cabe em norma, acesso, governança ou sustento da casa). Diga o que derrubaria cada ponto e o corte ou medida que o trata.
- **Compromissos.** Escreva as peças, as regras e os documentos seguindo `card.md`. Toda entrega fica na saída; integre insumos antes de citá-los como entrega.
- **Avaliação.** Coloque uma conferência por linha em três partes: o nome, a leitura ou ação exata e o resultado que aprova.
