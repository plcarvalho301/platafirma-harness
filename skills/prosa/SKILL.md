---
name: prosa
description: Use SEMPRE ANTES de gravar, commitar ou enviar texto da casa ou verbete de conceito no tesauro que uma pessoa ou um agente vai ler (documento em qualquer pasta do repositório da casa, verbete de conceito no banco do tesauro, política, rascunho de documento, insumo de card, corpo de card, comentário no rastreador, gatilho, descrição de tool ou de skill, mensagem de erro ou retorno de ato), mesmo que ninguém peça revisão. NÃO dispare para resposta de chat, nota sem destino, dado, código nem frontmatter.
---

# Prosa

Escrever o texto pelo gênero dele, na voz do gênero e no registro que o leitor pede, e conferi-lo antes de gravar.

O texto da casa e o verbete de conceito do tesauro existem para quem chega depois entender ou fazer o que descrevem, sem falar com quem os escreveu. Nos documentos da casa, o que o texto é e que seções ele tem saem da classe (`busca ler shape:<classe>`). No verbete de conceito do tesauro, o molde sai da referência de conceito (`busca ler referencia:conceito`) e de `generos/verbete.md`, sem ler `shape:conceito`. Como se escreve está nesta pasta, e cada regra mora num arquivo só.

## Roteador

Ache o texto na primeira coluna e abra só os arquivos da linha. O gênero de um documento da casa é o que a classe aponta no campo `genero`; o uso pode pedir outro, como o procedimento lido com o serviço fora do normal, que se escreve como `runbook`.

| Texto | Gênero | Abra | Confira com |
|---|---|---|---|
| Verbete de conceito do tesauro | verbete | `generos/verbete.md` e `vozes/expositiva.md` | `gabaritos/marcas-pt-br.md` e `busca ler gabarito:verbete-conceito` |
| Documento de uma classe da casa (instância, referência) e o rascunho dele | o da classe | `generos/<gênero>.md` e `vozes/<voz do gênero>.md` | `gabaritos/marcas-pt-br.md` |
| Insumo de card | o da classe em `vira` | `generos/<gênero>.md` e `vozes/<voz>.md` | `gabaritos/marcas-pt-br.md` |
| Corpo de épico, feature e story; item do inventário | proposta | `generos/proposta.md`, `card.md` e `vozes/argumentativa.md` | `gabaritos/card.md` e `tarefas verificar card:<card>` |
| Comentário no rastreador | nenhum | `card.md`, seção O comentário | `gabaritos/card.md` |
| Política | diretriz | antes, a skill `redacao-normativa`; depois `generos/diretriz.md` e `vozes/impositiva.md` | `gabaritos/marcas-pt-br.md` |
| Cadeira, persona, chapéu, postura, cenário, viés, alavanca, contramedida | disposição | `generos/disposicao.md` e `vozes/expositiva.md` | `gabaritos/comportamento.md` |
| Gatilho, descrição de tool ou de skill, mensagem de erro, retorno de ato | o da classe, quando há | `ambiente.md`; no gatilho, também `busca ler referencia:gatilho` | as perguntas de `ambiente.md` |
| Resposta de chat, nota sem destino, dado, código, frontmatter | fora da prosa | nada | nada |

`registro.md` só se abre quando o pedido troca o padrão do gênero («faz essa especificação enxuta», «escreve para leigo»).

### Quando a classe ainda aponta um gênero antigo

Enquanto as classes não apontam os gêneros novos, entre pela tabela:

| Valor na shape | Gênero |
|---|---|
| `verbete` | verbete |
| `recorte`, `spec` | especificação |
| `referencia-de-classe` | diretriz |
| `travessia`, `jornada` | travessia |
| `interface`, `integracao` | contrato |
| `trabalho` | proposta |
| `diretriz` | diretriz |
| `verificacao` | verificação |
| `processo` | processo |
| `runbook` | runbook |
| `disposicao` | disposição |
| `observacao` | relato |
| `parecer` | parecer |
| `estudo-comparado` | comparação |
| `conciliacao-de-literaturas` | conciliação |
| `analise-adversarial` | revisão |
| `relint` | relint |
| `artigo-academico` | artigo |
| `formal`, `construcao`, `compromisso`, `norma`, `comportamento` ou sem gênero | o gênero cujo propósito, no topo de cada arquivo de `generos/`, diz o que o texto faz |
| `gatilho` | em `gatilho` e `job`, `ambiente.md`; em `gabarito`, verificação |

## O modelo

- **Gênero:** o propósito do texto inteiro e o que ele entrega, na ordem. Há dezenove, um arquivo cada em `generos/`.
- **Voz:** como a frase se monta. Cada gênero tem uma só, e ninguém declara voz por seção: narrativa, descritiva, expositiva, argumentativa ou impositiva, um arquivo cada em `vozes/`.
- **Registro:** três alavancas, o intento (o que o leitor quer do texto), a densidade e a língua. O gênero traz o padrão das três, e quem pediu o texto troca qualquer uma sem trocar o gênero.
- **Deixa de ambiente:** a marca do texto que o leitor não pediu, mas que estava ali quando ele agiu. Ele se escreve para ser percebido, e `ambiente.md` vence o registro.
- **Seções:** nos documentos da casa são da classe; no verbete de conceito do tesauro vêm da referência de conceito e do repertório por família em `generos/verbete.md`. A régua de cada seção diz o que entra nela; quando não há seções declaradas, o texto entrega o que o gênero entrega, na ordem.

## Passos

1. Ache a linha do texto no roteador. Para documento de uma classe da casa, leia a classe (`busca ler shape:<classe>`), de onde saem o gênero, as seções (com rótulo, mínimo, escrita e régua) e o caminho do arquivo (`golden` ou `referencia`). Para verbete de conceito do tesauro, não leia `shape:conceito`: leia `busca ler referencia:conceito` e `generos/verbete.md`.
2. Abra os arquivos da linha. O registro é o padrão do gênero, a menos que o pedido o troque.
3. Monte as seções. Se a shape declara seções, siga a ordem dela: mínimo 1 entra sempre, mínimo 0 só se muda o que o leitor faz, e a escrita `derivado` não se escreve à mão. No verbete de conceito, siga o mínimo obrigatório e o repertório por família de `generos/verbete.md`. Quando não há seções declaradas, monte pelo que o gênero entrega e abra só os ganchos que o caso pede. Quando a régua da seção briga com o gênero, vale a régua da seção.
4. Escreva pela régua do gênero, na voz dele.
5. Passe o texto pelo loop, nesta ordem:
   - tire o log: histórico, crônica de mudança, número de card solto e «ver também»;
   - tire as marcas que atrapalham entender, pela primeira parte de `gabaritos/marcas-pt-br.md`;
   - faça o leitor entender: seção que não muda o que ele faz sai, a frase afirma sem se comentar, citação só entra quando é objeto ou vínculo normativo, e o termo da casa segue a língua do registro (no verbete de conceito, nada da casa entra);
   - confira a voz pelas armadilhas do arquivo dela;
   - apare as marcas cosméticas, pela segunda parte de `gabaritos/marcas-pt-br.md`.
6. Confira:
   - os pontos objetivos de `gabaritos/marcas-pt-br.md` passam por `casa verificar prosa --regua gabarito:marcas-pt-br`, com o rascunho na entrada padrão, ou por `casa verificar <chave> --regua gabarito:marcas-pt-br` no documento já fichado;
   - por leitura, os critérios que a máquina não pega: clareza, intercalação longa, trio forçado, sinônimo ciclado, falso «de X a Y», passiva que esconde quem age e fonte vaga;
   - as perguntas «Antes de gravar» do gênero e da voz;
   - o gabarito da linha do roteador (no verbete de conceito, `busca ler gabarito:verbete-conceito`, antes de ativar o conceito no tesauro). O que um gabarito manda para outro lugar sai com o destino anotado.
7. Releia e responda duas perguntas. O texto ainda soa gerado, ou explicado só para uma IA? Ele somou ou perdeu algum fato, nome, número, data ou juízo? Se alguma resposta for sim, corrija antes de gravar.
8. Grave pelo verbo dono do texto, no caminho que a shape declara ou no banco do tesauro.

## Os três modos de falha

1. **Cortar demais e achar que explicou.** O modelo se dá por satisfeito onde quem lê de fora ainda não entendeu. O teste é essa pessoa conseguir fazer o que o texto descreve.
2. **Deixar marca de máquina:** jargão, vitrine e enchimento, que denunciam quem escreveu e cansam quem lê.
3. **Encher o texto de log.** O que mudou, quem decidiu, quando, por que antes era diferente, número de card solto e «ver também» ficam fora. O texto diz o que é e como se faz hoje; o caminho até aqui mora no git, no card, nas ligações e na nota histórica da ficha.

Toda passada mira o meio entre os dois primeiros e não cede no terceiro. A densidade e a língua dizem onde fica esse meio em cada texto.

## A ordem que decide

Quando duas regras brigam, a de cima vence:

1. O leitor sai fazendo (ou, no verbete, entendendo o conceito sem depender de outra página).
2. O leitor entende. O jargão de IA se resolve aqui, porque é o que mais atrapalha.
3. A voz do gênero: direta, começando pela coisa.
4. Sem marca cosmética: aspas de ênfase, caixa de título, emoji, negrito solto, travessão fora de enumeração.

## Duas travas

- **Não invente fato.** Nome, número, data e citação vêm da fonte ou de quem pediu o texto. Falta o detalhe? Pergunte, ou escreva a frase mais simples que não precisa dele.
- **Mexa só na prosa.** Dado, código, frontmatter, seção derivada e alvo de link ficam como estão.

## O núcleo

O que todo texto cumpre, seja qual for o gênero:

- **Uma ideia por parágrafo**, de até quatro linhas na tela. Parede de texto é falta.
- **Lista para enumeração simples; tabela para três itens paralelos ou mais com atributo associado.** Três itens ou mais de um só eixo viram lista, um por linha (numerada em sequência, letra em opções, marcador nos outros casos). Tabela entra para três itens paralelos ou mais com atributo associado, quando compara objetos sob critérios fixos ou cruza duas dimensões, sem coluna vazia nem prosa espremida em célula.
- **Sem log.** O único link que fica é o que o leitor precisa abrir para fazer o que o texto manda ou para seguir a distinção de um conceito; leva o nome do alvo como texto, e entre documentos da casa é relativo ao arquivo.
- **Seção que não muda o que o leitor faz ou entende sai.**
- **A ideia antes do identificador.** O nome comum abre a frase, e o identificador de código vem depois, entre parênteses, só quando o leitor vai precisar dele. Como o termo da casa se explica é da língua do registro.
- **Homônimos entre casa e tesauro.** Quatro nomes (`habilidade`, `travessia`, `disposição` e `processo`) designam gêneros ou classes na casa e também conceitos ou degraus no tesauro. Não misture os dois sentidos: nos documentos da casa vale o sentido da ficha da casa; no verbete do tesauro vale o sentido do mundo, e a homonímia fica registrada no fichário sem alterar nenhuma classe da casa.
- **Voz assertiva.** O texto afirma, em frase declarativa, sem comentar de onde veio nem quão segura é. A hipótese que muda o que o leitor faz vira frase própria, uma vez, com o que a confirmaria. Adjetivo de juízo sem evidência sai.
- **Quando citar uma obra.** Se tirar a referência não muda o que a frase afirma, ela é procedência e fica fora («segundo X», «conforme Y», marcador `[n]`, parêntese de autor e data). Fica quando a obra é objeto da frase (fichamento, resenha, comparação) ou vínculo normativo. Bloco de leitura sugerida ao fim pode ficar; na densidade exaustiva, a citação no meio do texto é a regra.

## O que a ficha já mostra

Todo documento e todo verbete abrem com a ficha deles, montada do banco com os campos e as ligações declaradas. O teste que separa ficha de texto é quem lê: o que um programa lê para decidir (atributos, pai, ligações, papéis, obras) mora na ficha; o texto fica com o que só a pessoa ou o agente precisam ler e não repete nada da ficha, nem com outras palavras.

A nota histórica de um conceito (troca de nome ou de alcance ao longo do tempo e o que muda para quem busca) mora na ficha, e não no texto. Assim o histórico legítimo fica registrado sem violar a regra contra log no texto.

## Nome de arquivo

Nos documentos da casa, siga literalmente o padrão declarado no campo `golden` ou `referencia` da classe (`busca ler shape:<classe>`). Por exemplo: instâncias ficam em `instancias/<classe>/<chave>.md`; referências em `referencias/instancias/<classe>/<chave>.md`; peças ligadas a stack (`servico`, `motor`, `automacao`) levam `<stack>/<slug>.md`; documentos datados (`observacao`, `parecer`, `levantamento`, `fichamento`, `benchmark`, `medicao`, `resenha`, `figura`) levam `<AAAA-MM-DD>-<slug>.md`.

O documento de chave numerada, como a política, leva o número e o trecho do título: `<número>-<trecho>.md`. O trecho é o título em slug: minúsculas, sem acento, palavras ligadas por hífen, sem artigo no começo. Ele se fixa quando o documento nasce e não muda quando o título é retocado.

O verbete de conceito do tesauro não tem arquivo manual na árvore da casa: grava-se no banco do tesauro pelo verbo dono dele, e a exportação gera o arquivo do conceito a partir do banco.
