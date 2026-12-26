---
name: prosa
description: Use SEMPRE ANTES de gravar, commitar ou enviar texto da casa ou verbete de conceito no tesauro que uma pessoa ou um agente vai ler (documento em qualquer pasta do repositório da casa, verbete de conceito no banco do tesauro, política, rascunho de documento, insumo de card, corpo de card, comentário no rastreador, gatilho, descrição de tool ou de skill, mensagem de erro ou retorno de ato), mesmo que ninguém peça revisão. NÃO dispare para resposta de chat, nota sem destino, dado, código nem frontmatter.
---

# Prosa

Orientar a escrita pelo gênero, pela voz e pelo fluxo antes do primeiro rascunho e conferir o texto pronto no servidor pelo ato `verificar` antes de gravar.

O texto da casa, o ato normativo e o verbete de conceito existem para quem chega depois entender ou fazer o que descrevem sem falar com quem os escreveu. Os guias de escrita (gêneros, vozes, registro, redação normativa, deixa, insumo e fluxos de card) moram nesta pasta, leem-se antes de escrever e bastam para redigir. Fora desta pasta, a skill só aponta instrução (`busca ler instrucao:<slug>`), e é a instrução que diz o que mais abrir. A conferência é uma chamada ao servidor, como um lint: ele aplica os detectores mecânicos (marcas de máquina e verbete de conceito), sem juiz por modelo, e devolve os apontamentos com a cura. A cadeira corrige o que foi apontado e nada mais: não julga critério, não revisa a lista de `nao-julgados` e não abre gabarito. Ficam fora da prosa: resposta de chat, nota sem destino, dado, código e frontmatter.

## Roteador de guias e réguas

Ache o texto na tabela. Antes de escrever a primeira linha, abra nesta pasta os guias da segunda coluna e, quando a linha trouxer uma instrução, siga-a. Depois do rascunho, rode `casa verificar prosa` passando todas as `--regua` da terceira coluna numa única chamada com o rascunho na entrada padrão (ou troque `prosa` pela `<chave>` no documento já fichado).

Sem `--regua`, o servidor aplica apenas `gabarito:marcas-pt-br`; a conferência de registro (`gabarito:prosa-registro`) só entra quando pedida diretamente em `--regua`. Abra `registro.md` apenas quando o pedido trocar o registro padrão do gênero.

| Texto | Antes de redigir (guias desta pasta e instrução) | Conferência (uma chamada, como lint) |
|---|---|---|
| Estudo que o dono pede (`doc`) | a linha do gênero em «Os estudos que o dono pede», o guia próprio quando houver e `vozes/<voz>.md`; para publicar, siga `busca ler instrucao:publicar-documento-da-casa` | `casa verificar prosa --classe doc --regua gabarito:marcas-pt-br` e, no gênero com guia próprio, `--regua gabarito:prosa-<gênero>` |
| Texto de instância (golden, referência de instância, rascunho) | `generos/<gênero>.md` e `vozes/<voz>.md`; para publicar, siga `busca ler instrucao:publicar-documento-da-casa` | `casa verificar prosa --classe <classe> --regua gabarito:marcas-pt-br --regua <gabarito-do-genero>` |
| Referência de classe (`referencias/classes/<classe>.md`) | `generos/<gênero>.md` e `vozes/<voz>.md`; para publicar, siga `busca ler instrucao:publicar-documento-da-casa` | `casa verificar prosa --classe <classe> --regua gabarito:marcas-pt-br --regua <gabarito-do-genero>` |
| Insumo de card | `insumo.md`, `generos/<gênero da classe em vira>.md` (para `vira: doc`, a linha do estudo) e `vozes/<voz>.md` (para `vira: figura`, use a skill `diagrama`) | `casa verificar prosa --classe <classe> --regua gabarito:marcas-pt-br --regua <gabarito-do-genero>` |
| Verbete de conceito do tesauro | `generos/verbete.md` e `vozes/expositiva.md` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:verbete-conceito` |
| Política interna ou ato normativo (portaria, resolução, IN, regimento, norma) | `redacao-normativa.md` (em política da casa, também `generos/diretriz.md` e `vozes/impositiva.md`) | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:redacao-normativa` (em política da casa, acrescente `--regua gabarito:prosa-diretriz`) |
| Épico em criar frente | `card.md` e `card/criar-frente.md` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:card --regua gabarito:prosa-card-criar-frente` e `tarefas verificar card:<n>` |
| Feature em desenhar solução | `card.md` e `card/desenhar-solucao.md` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:card --regua gabarito:prosa-card-desenhar-solucao` e `tarefas verificar card:<n>` |
| Feature em especificar entregas | `card.md`, `card/especificar-entregas.md`, `generos/proposta.md` e `vozes/argumentativa.md` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:card --regua gabarito:prosa-proposta --regua gabarito:prosa-card-especificar-entregas` e `tarefas verificar card:<n>` |
| Story em construir entrega | `card.md` e `card/construir-entrega.md` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:card --regua gabarito:prosa-card-construir-entrega` e `tarefas verificar card:<n>` |
| Corpo de task ou de pequena entrega | `card.md` | `casa verificar prosa --regua gabarito:marcas-pt-br` e `tarefas verificar card:<n>` |
| Item do inventário da feature | `card.md` (seção O inventário da feature); em regra de negócio, também `generos/diretriz.md` e `vozes/impositiva.md` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:card` |
| Comentário no rastreador | `generos/micropublicacao.md` e `vozes/argumentativa.md` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:prosa-micropublicacao --regua gabarito:card` |
| Carta da fila, passagem de trabalho ou item de balde | `generos/micropublicacao.md` e `vozes/argumentativa.md` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:prosa-micropublicacao` |
| Cadeira, persona, chapéu, postura, cenário, viés, alavanca, contramedida | `generos/disposicao.md` e `vozes/expositiva.md`; para publicar, siga `busca ler instrucao:publicar-documento-da-casa` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:comportamento` |
| Gatilho, descrição de ferramenta ou skill, mensagem de erro, retorno de ato | `ambiente.md` e `vozes/impositiva.md` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:prosa-ambiente` |

### Os estudos que o dono pede

O estudo é um `doc`, e o gênero dele fica na chave: `doc:<gênero>:<data>-<título>`. Quando o pedido não diz o gênero, ache na tabela a pergunta mais próxima, escreva nele e diga na resposta qual usou. A voz é o arquivo `vozes/<voz>.md` desta pasta, e o gabarito é `gabarito:prosa-<gênero>`:

| Gênero | Pergunta que responde | O que o texto entrega | Guia próprio e gabarito | Voz |
|---|---|---|---|---|
| `inventario` | o que existe e quanto? | o recorte e a data, a lista contada em tabela e o que ficou sem olhar | não tem | descritiva |
| `diagnostico` | como está funcionando e onde dói? | o estado de hoje, cada dor com o caso que a mostra e a causa provável | não tem | descritiva |
| `medicao` | quanto rende, por um método que se repete? | o método, a versão medida, o número e o que ele não alcança | não tem | descritiva |
| `prova` | funciona na prática? | o que se montou e tentou, o que funcionou, o que falhou e a condição em que vale | não tem | narrativa |
| `benchmark` | como estamos diante dos outros, critério a critério? | o que diz o guia | `generos/benchmark.md` | expositiva |
| `panorama` | o que se faz lá fora? | as práticas e soluções agrupadas pelo que resolvem, com a fonte de cada uma | não tem | expositiva |
| `estudo` | o que preciso entender para dominar este tema? | as ideias na ordem em que se aprendem, como se ligam e onde ainda há dúvida | não tem | expositiva |
| `revisao-de-literatura` | o que as obras sustentam, e onde discordam ou calam? | as obras lidas, em que concordam, onde discordam e o que nenhuma responde | não tem | expositiva |
| `fichamento` | o que esta obra diz? | a obra e a parte lida, a tese, os argumentos com o lugar deles e o que serve à casa | não tem | descritiva |
| `resenha` | o que é esta solução e o que ela nos serve? | o que a solução é, como funciona, o que a casa leva e o que deixa | não tem | argumentativa |
| `relint` | o que está acontecendo, e com que grau de certeza? | o que diz o guia | `generos/relint.md` | expositiva |
| `extrato` | o que foi dito, palavra por palavra? | a fonte e a data, as falas literais na ordem e o critério do recorte, com o comentário separado da fala | não tem | narrativa |
| `ideacao` | que caminhos existem, antes de escolher? | a questão, os caminhos bem diferentes entre si e o que cada um abre ou fecha, sem recomendar | não tem | expositiva |
| `sintese` | o que estas fontes têm em comum e onde se chocam? | o que diz o guia | `generos/sintese.md` | expositiva |
| `revisao-critica` | onde isto quebra? | o que diz o guia | `generos/revisao-critica.md` | argumentativa |
| `analise-de-risco` | o que pode dar errado, e com que tamanho? | o que se protege, cada risco com causa, chance e dano, e o que o reduz | não tem | descritiva |
| `pentest` | dá para entrar, por onde e até onde? | o alcance autorizado, cada caminho tentado com a evidência, até onde se chegou e como fechar | não tem | descritiva |
| `parecer` | o que a gente faz? | o que diz o guia | `generos/parecer.md` | argumentativa |
| `tutorial` | como aprendo a fazer, praticando? | o que diz o guia | `generos/tutorial.md` | expositiva |
| `visao` | que problema o produto resolve e para onde vai? | o que diz o guia | `generos/visao.md` | expositiva |

O gênero sem guia próprio também não tem gabarito: confira-o só com `gabarito:marcas-pt-br`, e escreva-o por estas regras, que valem para todo estudo:

- **A síntese primeiro,** em até três frases: o que quem decide precisa levar, mesmo que não leia o resto.
- **O recorte e o método à vista:** o que se olhou, como e o que ficou de fora.
- **A evidência pela chave e pela versão lida.** O documento pelo commit, a planilha pela revisão, a página pela data do acesso. Sem a versão, quem confere depois lê outra coisa e acha que o achado está errado.
- **O vazio em dois casos.** Procurar e não haver é um achado. Não ter conseguido olhar é outro, e não prova que a coisa não existe.
- **Fica fora a recomendação,** que é do parecer. A resenha diz o que a casa leva da solução, e a análise de risco diz o que reduz o risco.
- **O estudo vale para a data dele.** Quando o mundo muda, faz-se outro, e o primeiro não se reescreve.

### Os gêneros que a casa escreve

O gênero sai do campo `genero` (texto de instância) ou `genero_referencia` (referência de classe) do molde da classe (`shape`), que a instrução de publicar manda ler. Use o guia e a voz desta pasta antes de redigir, e passe o gabarito correspondente na conferência depois do rascunho. O texto que ensina o dono e a cadeira a fazer juntos usa `tutorial`, mesmo quando a classe aponta `processo`. Quando a classe aponta `parecer`, `relint`, `tutorial` ou `visao`, vale a linha dele na tabela dos estudos:

| Gênero | Guia nesta pasta | Voz | Gabarito no servidor |
|---|---|---|---|
| `artigo` | `generos/artigo.md` | `vozes/argumentativa.md` | `gabarito:prosa-artigo` |
| `contrato` | `generos/contrato.md` | `vozes/impositiva.md` | `gabarito:prosa-contrato` |
| `deixa` | `ambiente.md` | `vozes/impositiva.md` | `gabarito:prosa-ambiente` |
| `diretriz` | `generos/diretriz.md` | `vozes/impositiva.md` | `gabarito:prosa-diretriz` |
| `disposicao` | `generos/disposicao.md` | `vozes/expositiva.md` | `gabarito:comportamento` |
| `especificacao` | `generos/especificacao.md` | `vozes/descritiva.md` | `gabarito:prosa-especificacao` |
| `explicacao` | `generos/explicacao.md` | `vozes/expositiva.md` | `gabarito:prosa-explicacao` |
| `micropublicacao` | `generos/micropublicacao.md` | `vozes/argumentativa.md` | `gabarito:prosa-micropublicacao` |
| `pitch` | `generos/pitch.md` | `vozes/argumentativa.md` | `gabarito:prosa-pitch` |
| `processo` | `generos/processo.md` | `vozes/descritiva.md` | `gabarito:prosa-processo` |
| `proposta` | `generos/proposta.md` | `vozes/argumentativa.md` | `gabarito:prosa-proposta` |
| `relato` | `generos/relato.md` | `vozes/narrativa.md` | `gabarito:prosa-relato` |
| `runbook` | `generos/runbook.md` | `vozes/impositiva.md` | `gabarito:prosa-runbook` |
| `travessia` | `generos/travessia.md` | `vozes/descritiva.md` | `gabarito:prosa-travessia` |
| `verbete` | `generos/verbete.md` | `vozes/expositiva.md` | `gabarito:verbete-conceito` |
| `verificacao` | `generos/verificacao.md` | `vozes/impositiva.md` | `gabarito:prosa-verificacao` |

### Como rodar o ciclo

1. Ache o texto no roteador e abra nesta pasta os guias de gênero, voz, fluxo ou redação normativa antes de escrever a primeira linha (e `registro.md` quando o pedido trocar o registro padrão). Quando a linha do roteador trouxer uma instrução, siga-a; a skill não manda abrir referência de classe nem gabarito.
2. Redija o texto seguindo as seções da classe, os guias abertos e a linha geral abaixo. Se a `shape` declara seções, siga a ordem dela: mínimo 1 entra sempre, mínimo 0 só se muda o que o leitor faz e escrita `derivado` não se escreve à mão.
3. Envie o rascunho ao servidor pelos comandos da tabela, passando todas as `--regua` daquele texto numa única chamada de `casa verificar prosa`. É um lint: o servidor executa os detectores mecânicos aplicáveis (marcas de máquina e verbete de conceito) e devolve os apontamentos com a cura.
4. Corrija cada apontamento pela cura dele e rode de novo até não sobrar nenhum. A lista de `nao-julgados` não pede nada da cadeira: não a revise, não julgue critério e não abra gabarito. Se o servidor recusar com régua inexistente, corrija o slug da régua.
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
