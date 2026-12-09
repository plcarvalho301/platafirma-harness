---
name: delegar
description: Use SEMPRE ANTES de despachar uma delegação de agente ou especialista («manda para uma cadeirinha», «pede parecer em paralelo», «delega isso», «despacha um agente»), mesmo sem pedido de orientação. NÃO dispare para listar delegações, ler execução já aberta ou rodar pipeline determinístico (use ops direto), nem para mandar carta a outra cadeira (use fila).
---

# Delegar

Guia para escolher, instruir, disparar e conferir uma delegação de agente ou especialista na casa. Vale enquanto a cadeira prepara e acompanha o despacho; o trabalho que o delegado executa segue o perfil e a superfície da delegação escolhida.

## Como decidir no caminho

- **Tarefa que exige verbo fora da delegação:** faça na fita ou mande carta pela fila à cadeira dona, em vez de improvisar com a delegação mais parecida, porque um executor sem a ferramenta pula a exigência ou entrega sem conferência.
- **Trabalho grande com partes acopladas:** congele primeiro o núcleo comum antes de paralelizar especializações, em vez de disparar tudo ao mesmo tempo, porque fatias simultâneas decidem o comum de modos incompatíveis.
- **Tarefa curta que cabe na fita:** faça direto na fita, em vez de delegar, porque todo delegado nasce frio, paga de novo o custo de leitura e exige conferência na volta.
- **Entrega sem verificador mecânico:** confira o resultado contra o pedido e contra o servido antes de repassar ou gravar, em vez de confiar no desfecho concluído, porque o fim do turno não prova conformidade.

## 1. Escolher a delegação ou não delegar

Confira o alcance, o teto e o pré-voo da delegação antes de disparar com `ops ler fichario delegacao <slug>` (a listagem completa sai de `ops listar fichario delegacao`).

| Quero fazer | Delegação | Superfície e teto | Fronteira e pré-voo |
| --- | --- | --- | --- |
| Julgar texto ou ficha curta contra gabarito fechado | `auditor` | Sem ferramentas; 1 turno, 0 chamadas, 300 s (janela 12k) | Cola tudo na encomenda; não consulta a casa nem corrige |
| Julgar plano ou figura contra gabarito fechado | `auditor-de-plano` ou `critico-de-figura` | Sem ferramentas; 1 turno, 0 chamadas, 120 s | Cola tudo na encomenda; não consulta a casa nem corrige |
| Ler e triar volume na casa ou no acervo | `leitor` | `acervo`, `busca` (leitura); 25 turnos, 40 chamadas, 300 s | Não interpreta além do texto nem grava nada |
| Tirar dúvida técnica com outra cadeira em leitura | `consultor` (`cadeira=<slug>`) | `acervo`, `busca` (leitura); 20 turnos, 30 chamadas, 300 s | Não grava insumo, comentário nem ficha |
| Pedir parecer formal de outra cadeira em card em revisão | `parecerista` (`cadeira=<slug>`) | `acervo`, `busca`, `tarefas`; 20 turnos, 40 chamadas, 600 s | Injeta `procedimento:dar-parecer`; não alcança `casa` nem ensaia catálogo |
| Conferir entrega, código ou ficha contra régua | `verificador` | `busca`, `ops` (ler e verificar), `tarefas` (ler e verificar); 25 turnos, 40 chamadas, 420 s | Só devolve veredito; não edita nem conserta |
| Gravar na Olaria ou no tesauro mudança já decidida | `operador-do-fichario` | `acervo`, `busca`, `casa`; 20 turnos, 30 chamadas, 300 s | Não decide definição nem critério; não alcança `tarefas` |

Não delegue para agente quando a tarefa exigir `dev`, escrita em `ops`, combinação de especialista com `casa` (como modelar e ensaiar classes), decisão de negócio ainda aberta ou sequência fixa determinística (use pipeline em `ops despachar pipeline`, carta em `fila enviar` ou execução na própria fita).

## 2. Dimensionar orçamento e fatiamento

1. **Estime o gasto em chamadas atômicas.** Cada item dentro de `lote` debita uma unidade no contador do teto. Para caber com folga num teto de 40 chamadas, limite o recorte a cerca de 25 chamadas entre leitura e escrita; acima disso, reduza as leituras ou divida o trabalho.
2. **Separe trabalho independente de trabalho acoplado.**
   - **Independente:** peças que não dependem das escolhas uma da outra (pareceres de cadeiras distintas sobre o mesmo card congelado, leitura de obras diferentes) correm em paralelo.
   - **Acoplado:** peças que compartilham contratos, mães ou ligações correm em duas ondas. A onda 1 fixa e congela a base comum (na fita ou num único delegado). A onda 2 paraleliza as especializações recebendo a base da onda 1 congelada, com vedação de reabrir o comum. O fecho reúne tudo num pacote único e roda a conferência determinística.

## 3. Montar a encomenda nos quatro blocos

Escreva `--param tarefa=...` sempre com quatro blocos curtos, em vez de prosa aberta de conversa humana.

```text
1. ALVO E FRONTEIRA
- Entregar: <objeto concreto e fechado>
- Fica fora: <o que não tocar nem decidir>

2. BASE CONGELADA (LEIA SÓ ISTO)
- Chaves para ler: <lista exata de fichas, insumos ou referências>
- Decisões que vencem o servido atual: <deltas aprovados e fósseis que não devem ser copiados>
- Base já fixada (não reabrir nem reler): <contrato da onda 1 ou conteúdo colado>

3. ENTREGA E CONFERÊNCIA
- Destino: <retorno textual | insumo no card | ficha na Olaria>
- Formato exato: <seções, campos ou esquema esperado>
- Conferência obrigatória antes de fechar: <ato dentro da superfície da delegação>

4. QUANDO PARAR
- Encerre em `parou-por-decisao-de-negocio`, sem entregar pela metade, se:
  (a) faltar ferramenta, verbo ou ato necessário para cumprir qualquer item acima;
  (b) a base congelada conflitar com outra peça ou regra do card;
  (c) faltar decisão de negócio sem regra declarada.
```

Nas delegações sem ferramentas (`auditor`, `auditor-de-plano` e `critico-de-figura`), cole a entrega inteira e o gabarito inteiro no bloco 2. Quando a delegação rodar no Antigravity CLI (como `parecerista`), evite pedir lotes grandes numa só chamada para não provocar truncamento em arquivo local inacessível ao executor.

## 4. Disparar, acompanhar e conferir a volta

1. **Dispare pela borda única.** Use `ops despachar delegacao <slug> --param tarefa=...` (com `--param cadeira=<slug>` em `consultor` e `parecerista`). Em perfis com tempo máximo acima de 45 s, dispare em chamadas separadas em vez de agrupar vários `ops despachar delegacao` no mesmo lote, porque a espera síncrona de 45 s interrompe os itens seguintes.
2. **Acompanhe pelo desfecho.** Quando voltar em andamento, leia o resultado com `ops ler execucao <chave>` e confira primeiro o desfecho (`concluiu`, `parou-no-teto` ou `parou-por-decisao-de-negocio`). Não aproveite saída de `parou-no-teto` nem de `parou-por-decisao-de-negocio` como entrega fechada.
3. **Confira antes de seguir.** Verifique se o resultado cumpriu o formato pedido, se não copiou fósseis do catálogo atual e se passou pela conferência exigida. Em trabalho de duas ondas, consolide o pacote inteiro e valide tudo junto antes de entregar.
