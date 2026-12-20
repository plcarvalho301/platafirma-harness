---
name: prosa
description: Use SEMPRE ANTES de gravar, commitar ou enviar texto da casa ou verbete de conceito no tesauro que uma pessoa ou um agente vai ler (documento em qualquer pasta do repositório da casa, verbete de conceito no banco do tesauro, política, rascunho de documento, insumo de card, corpo de card, comentário no rastreador, gatilho, descrição de tool ou de skill, mensagem de erro ou retorno de ato), mesmo que ninguém peça revisão. NÃO dispare para resposta de chat, nota sem destino, dado, código nem frontmatter.
---

# Prosa

Orientar a escrita pelo gênero, pela voz e pelo fluxo antes do primeiro rascunho e conferir o texto pronto no servidor pelo ato `verificar` antes de gravar.

O texto da casa, o ato normativo e o verbete de conceito existem para quem chega depois entender ou fazer o que descrevem sem falar com quem os escreveu. Os guias construtivos de escrita (gêneros, vozes, registro, redação normativa, deixa e fluxos de card) moram nesta pasta e se leem antes de escrever. Os gabaritos de prosa moram exclusivamente na casa e servem apenas para conferência pós-rascunho no servidor: o servidor aplica apenas os detectores mecânicos objetivos (marcas de máquina e verbete de conceito), sem juiz por modelo, devolvendo os apontamentos violados com a cura em aviso e listando os critérios de leitura em `nao-julgados` para revisão na redação. O diagrama vivo do fluxo completo está em `busca ler diagrama:fluxo-da-prosa`. Ficam fora da prosa: resposta de chat, nota sem destino, dado, código e frontmatter.

## Roteador de guias e réguas

Ache o texto na tabela. Antes de escrever a primeira linha, abra nesta pasta os guias da segunda coluna e leia a `shape` ou referência da classe quando ela trouxer orientação própria de escrita. Depois do rascunho, rode `casa verificar prosa` passando todas as `--regua` da terceira coluna numa única chamada com o rascunho na entrada padrão (ou troque `prosa` pela `<chave>` no documento já fichado).

Sem `--regua`, o servidor aplica apenas `gabarito:marcas-pt-br`; a conferência de registro (`gabarito:prosa-registro`) só entra quando pedida diretamente em `--regua`. As opções `--classe`, `--densidade`, `--intento` e `--lingua` seguem aceitas sem acionar modelo local e filtram os critérios de registro listados em `nao-julgados` segundo a precedência pedido (`--densidade`) > densidade declarada na classe (ficha alvo ou `--classe <slug>`) > densidade padrão do gênero > padrão da casa (corrente e língua praticante). Abra `registro.md` apenas quando o pedido trocar o registro padrão do gênero.

| Texto | Antes de redigir (guias desta pasta e classe) | Conferir no servidor |
|---|---|---|
| Texto de instância (golden, referência de instância, rascunho) | `generos/<gênero>.md` e `vozes/<voz>.md`; leia `busca ler shape:<classe>` e, quando houver, `busca ler referencia:<classe>` | `casa verificar prosa --classe <classe> --regua gabarito:marcas-pt-br --regua <gabarito-do-genero>` |
| Referência de classe (`referencias/classes/<classe>.md`) | `generos/<gênero>.md` e `vozes/<voz>.md`; leia `busca ler shape:<classe>` (`genero_referencia`, `densidade` e caminho) | `casa verificar prosa --classe <classe> --regua gabarito:marcas-pt-br --regua <gabarito-do-genero>` |
| Insumo de card | `generos/<gênero da classe em vira>.md` e `vozes/<voz>.md`; leia `busca ler referencia:insumo` e `busca ler shape:<classe>` (para `vira: figura`, use a skill `diagrama`) | `casa verificar prosa --classe <classe> --regua gabarito:marcas-pt-br --regua <gabarito-do-genero>` |
| Verbete de conceito do tesauro | `generos/verbete.md` e `vozes/expositiva.md`; leia `busca ler referencia:conceito` (não leia `shape:conceito`) | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:verbete-conceito` |
| Política interna ou ato normativo (portaria, resolução, IN, regimento, norma) | `redacao-normativa.md` (em política da casa, também `generos/diretriz.md` e `vozes/impositiva.md`); leia `busca ler shape:<classe>` quando houver | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:redacao-normativa` (em política da casa, acrescente `--regua gabarito:prosa-diretriz`) |
| Ideia em enquadrar problema | `card.md` e `card/enquadrar-problema.md`; leia `busca ler referencia:card` e `tarefas fluxo ler enquadrar-problema` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:card --regua gabarito:prosa-card-enquadrar-problema` e `tarefas verificar card:<n>` |
| Épico em criar frente | `card.md` e `card/criar-frente.md`; leia `busca ler referencia:card` e `tarefas fluxo ler criar-frente` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:card --regua gabarito:prosa-card-criar-frente` e `tarefas verificar card:<n>` |
| Feature em desenhar solução | `card.md` e `card/desenhar-solucao.md`; leia `busca ler referencia:card` e `tarefas fluxo ler desenhar-solucao` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:card --regua gabarito:prosa-card-desenhar-solucao` e `tarefas verificar card:<n>` |
| Feature em especificar entregas | `card.md`, `card/especificar-entregas.md`, `generos/proposta.md` e `vozes/argumentativa.md`; leia `busca ler referencia:card` e `tarefas fluxo ler especificar-entregas` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:card --regua gabarito:prosa-proposta --regua gabarito:prosa-card-especificar-entregas` e `tarefas verificar card:<n>` |
| Story em construir entrega | `card.md` e `card/construir-entrega.md`; leia `busca ler referencia:card` e `tarefas fluxo ler construir-entrega` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:card --regua gabarito:prosa-card-construir-entrega` e `tarefas verificar card:<n>` |
| Corpo de task ou de pequena entrega | `card.md`; leia `busca ler referencia:card` | `casa verificar prosa --regua gabarito:marcas-pt-br` e `tarefas verificar card:<n>` |
| Item do inventário da feature | `card.md` (seção O inventário da feature); em regra de negócio, também `generos/diretriz.md` e `vozes/impositiva.md`; leia `busca ler referencia:card` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:card` |
| Comentário no rastreador | `generos/micropublicacao.md` e `vozes/argumentativa.md`; leia `busca ler referencia:comentario` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:prosa-micropublicacao --regua gabarito:card` |
| Carta da fila, passagem de trabalho ou item de balde | `generos/micropublicacao.md` e `vozes/argumentativa.md`; em item de balde, leia `busca ler referencia:item-de-balde` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:prosa-micropublicacao` |
| Cadeira, persona, chapéu, postura, cenário, viés, alavanca, contramedida | `generos/disposicao.md` e `vozes/expositiva.md`; leia `busca ler shape:<classe>` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:comportamento` |
| Gatilho, descrição de ferramenta ou skill, mensagem de erro, retorno de ato | `ambiente.md` e `vozes/impositiva.md`; no gatilho, leia `busca ler referencia:gatilho` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:prosa-ambiente` |

### Os vinte e dois gêneros, guias, vozes e gabaritos

O gênero sai de `genero` (texto de instância) ou `genero_referencia` (referência de classe) na `shape`. Use o guia e a voz desta pasta antes de redigir, e passe o gabarito correspondente no servidor depois do rascunho:

| Gênero | Guia nesta pasta | Voz | Gabarito no servidor |
|---|---|---|---|
| `artigo` | `generos/artigo.md` | `vozes/argumentativa.md` | `gabarito:prosa-artigo` |
| `comparacao` | `generos/comparacao.md` | `vozes/expositiva.md` | `gabarito:prosa-comparacao` |
| `conciliacao` | `generos/conciliacao.md` | `vozes/expositiva.md` | `gabarito:prosa-conciliacao` |
| `contrato` | `generos/contrato.md` | `vozes/impositiva.md` | `gabarito:prosa-contrato` |
| `deixa` | `ambiente.md` | `vozes/impositiva.md` | `gabarito:prosa-ambiente` |
| `diretriz` | `generos/diretriz.md` | `vozes/impositiva.md` | `gabarito:prosa-diretriz` |
| `disposicao` | `generos/disposicao.md` | `vozes/expositiva.md` | `gabarito:comportamento` |
| `especificacao` | `generos/especificacao.md` | `vozes/descritiva.md` | `gabarito:prosa-especificacao` |
| `explicacao` | `generos/explicacao.md` | `vozes/expositiva.md` | `gabarito:prosa-explicacao` |
| `micropublicacao` | `generos/micropublicacao.md` | `vozes/argumentativa.md` | `gabarito:prosa-micropublicacao` |
| `parecer` | `generos/parecer.md` | `vozes/argumentativa.md` | `gabarito:prosa-parecer` |
| `pitch` | `generos/pitch.md` | `vozes/argumentativa.md` | `gabarito:prosa-pitch` |
| `processo` | `generos/processo.md` | `vozes/descritiva.md` | `gabarito:prosa-processo` |
| `proposta` | `generos/proposta.md` | `vozes/argumentativa.md` | `gabarito:prosa-proposta` |
| `relato` | `generos/relato.md` | `vozes/narrativa.md` | `gabarito:prosa-relato` |
| `relint` | `generos/relint.md` | `vozes/expositiva.md` | `gabarito:prosa-relint` |
| `revisao` | `generos/revisao.md` | `vozes/argumentativa.md` | `gabarito:prosa-revisao` |
| `runbook` | `generos/runbook.md` | `vozes/impositiva.md` | `gabarito:prosa-runbook` |
| `travessia` | `generos/travessia.md` | `vozes/descritiva.md` | `gabarito:prosa-travessia` |
| `verbete` | `generos/verbete.md` | `vozes/expositiva.md` | `gabarito:verbete-conceito` |
| `verificacao` | `generos/verificacao.md` | `vozes/impositiva.md` | `gabarito:prosa-verificacao` |
| `visao` | `generos/visao.md` | `vozes/expositiva.md` | `gabarito:prosa-visao` |

### Como rodar o ciclo

1. Ache o texto no roteador e abra nesta pasta os guias de gênero, voz, fluxo ou redação normativa antes de escrever a primeira linha (e `registro.md` quando o pedido trocar o registro padrão). Leia também `busca ler shape:<classe>` e `busca ler referencia:<classe>` quando a classe trouxer orientação própria de escrita.
2. Redija o texto seguindo as seções da classe (ou da referência de conceito), os guias abertos e a linha geral abaixo. Se a `shape` declara seções, siga a ordem dela: mínimo 1 entra sempre, mínimo 0 só se muda o que o leitor faz e escrita `derivado` não se escreve à mão.
3. Envie o rascunho ao servidor pelos comandos da tabela, passando todas as `--regua` daquele texto numa única chamada de `casa verificar prosa`. O servidor executa apenas os detectores mecânicos aplicáveis (marcas de máquina e verbete de conceito), sem juiz por modelo nem injeção automática de `gabarito:prosa-registro`.
4. Reescreva os pontos devolvidos nos apontamentos mecânicos seguindo a cura de cada um, revise na redação os critérios de leitura listados em `nao-julgados` e re-rode até estabilizar. Se o servidor recusar com régua inexistente, corrija o slug da régua; nunca use gabarito como manual prévio de escrita.
5. Grave pelo verbo dono do texto, no caminho declarado pela `shape` ou no banco do tesauro.

## Linha geral

### O núcleo

- **Uma ideia por parágrafo**, de até quatro linhas na tela.
- **Forma pelo que o leitor faz (prosa, lista, numerada ou tabela).** Use prosa quando os trechos só fazem sentido ligados por porque, então ou mas; lista sem número quando trocar a ordem dos itens não muda o sentido; lista numerada quando a ordem importa; tabela a partir de três itens paralelos com atributos fixos ou duas dimensões, sem coluna vazia nem prosa espremida. Seção que mistura argumento e itens abre com uma frase de prosa e segue em lista; nunca quebre raciocínio dependente em lista.
- **Sem log.** Histórico, crônica de mudança, número de card solto e «ver também» ficam fora. O único link que fica é o que o leitor precisa abrir para agir ou seguir uma distinção, levando o nome do alvo como texto.
- **Seção que não muda o que o leitor faz ou entende sai.**
- **A ideia antes do identificador.** O nome comum abre a frase; o identificador de código vem depois, entre parênteses, só quando o leitor precisa dele.
- **Voz assertiva.** Afirme em frase declarativa, sem comentar de onde o texto veio nem quão seguro está. Hipótese relevante vira frase própria com o que a confirmaria; adjetivo de juízo sem evidência sai.
- **Quando citar uma obra.** Se tirar a referência não muda o que a frase afirma, é procedência e fica fora; entra quando a obra é objeto da frase ou vínculo normativo.

### A ordem que decide

Quando duas regras brigam, a de cima vence:

1. O leitor sai fazendo (ou, no verbete, entendendo o conceito sem abrir outra página).
2. O leitor entende, sem jargão de máquina.
3. A voz direta do gênero, começando pela coisa.
4. Ausência de marca cosmética (aspas de ênfase, caixa de título, emoji, negrito solto, travessão fora de enumeração).

### Duas travas

- **Não invente fato.** Nome, número, data e citação vêm da fonte ou de quem pediu o texto; sem o detalhe, pergunte ou simplifique a frase.
- **Mexa só na prosa.** Dado, código, frontmatter, seção derivada e alvo de link ficam intactos.

### Homônimos entre casa e tesauro

Quatro nomes (`habilidade`, `travessia`, `disposição` e `processo`) nomeiam gêneros ou classes na casa e conceitos ou degraus no tesauro. Nos documentos da casa vale o sentido da ficha da casa; no verbete do tesauro vale o sentido do mundo, sem misturar os dois sentidos.

### O que a ficha já mostra

Todo documento e todo verbete abrem com a ficha montada do banco. O que um programa lê para decidir (atributos, pai, ligações, papéis, obras e a nota histórica de troca de nome ou alcance) mora na ficha; o texto não repete nada dela.

### Nome de arquivo

Nos documentos da casa, siga literalmente o padrão em `golden` ou `referencia` da `shape` (`instancias/<classe>/<chave>.md`, `referencias/instancias/<classe>/<chave>.md`, `<stack>/<slug>.md` em peças de stack, `<AAAA-MM-DD>-<slug>.md` em documentos datados). Documento de chave numerada leva `<número>-<trecho>.md` (slug minúsculo sem acento nem artigo inicial, fixado na criação). Verbete de conceito do tesauro grava-se no banco pelo verbo dono dele, sem arquivo manual na árvore.
