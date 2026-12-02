---
name: prosa
description: Use SEMPRE antes de escrever ou revisar texto da casa que uma pessoa ou um agente vai ler (documento em qualquer pasta do repositório da casa, política, rascunho de documento, insumo de card, corpo de card ou comentário no rastreador), mesmo que ninguém peça revisão. Siga ANTES de gravar, commitar ou enviar. NÃO dispare para resposta de chat, nota sem documento de destino, dado, código ou frontmatter.
---

# Prosa

Escrever cada seção pela função dela, no gênero, na ocasião e na densidade certos, e conferir o texto pelo loop e pelos gabaritos antes de gravar.

O texto da casa existe para quem chega depois ler e fazer o que ele descreve, sem falar com quem o escreveu. O que o texto é e que seções a classe declara saem do catálogo (`busca ler shape:<classe>`). Como escrevê-lo está nesta pasta: este passo a passo, o mínimo e os ganchos de cada gênero em `generos.md`, a régua de cada função em `funcoes/`, a de cada ocasião em `ocasioes.md`, a de cada densidade em `densidades.md`, a redação de cards em `card.md` e os gabaritos em `gabaritos/`.

## Onde vale

- **Documento de uma classe da casa** (instância, referência ou verbete): vale inteira.
- **Rascunho de documento tipado** (estudo antes do parecer, referência antes de gravada): vale inteira, pela régua do tipo que ele vai virar, decidido antes de começar.
- **Insumo de card:** vale inteira, pela régua da classe declarada em `vira` (parecer, levantamento ou referência), sem prefixos de comentário (`insumo:`, `Traz:`, `Onde:`).
- **Corpo de épico, feature e story, item do inventário e comentários:** gênero `trabalho` — valem a voz, o núcleo, `card.md` e `gabaritos/card.md`, com a forma das seções vinda da classe e de `tarefas modelo` e as ligações do comentário em dado estruturado.
- **Gatilho:** não usa gênero próprio — segue a régua curta da referência da classe gatilho (`busca ler referencia:gatilho`) e `funcoes/acionar.md`.
- **Política:** a forma sai da skill `redacao-normativa`, que roda antes; daqui vêm o gênero `diretriz`, a voz e `funcoes/obrigar.md`.
- **Resposta de chat, nota sem destino, dado, código e frontmatter:** não vale.

## Passos

1. Leia a classe do documento no catálogo: `busca ler shape:<classe>`.
   Dela saem o gênero (`genero`), o estrato (`estrato`), as seções (restrições de tipo `secao`, com rótulo, mínimo, escrita e régua) e o caminho do arquivo (`golden` ou `referencia`).
2. Fixe o gênero em `generos.md` (e confira a definição em `busca ler dicionario:genero-de-prosa`).
   Se a shape não declara gênero ou ainda traz um valor em transição (`formal`, `construcao`, `compromisso`, `norma`, `comportamento`, `gatilho`), escolha o gênero pela tabela do estrato em `generos.md`. O uso pode pedir outro gênero: procedimento lido sob pressão segue `runbook`.
3. Fixe a ocasião (`ocasioes.md`) e a densidade (`densidades.md`). As do gênero são o padrão; troque quando o caso pedir.
4. Monte as seções.
   Se a shape declara seções, siga a ordem dela (mínimo 1 entra sempre; mínimo 0, só se muda o que o leitor faz; escrita `derivado` não se escreve à mão). Se a shape não declara seções, monte pelo **mínimo** do gênero em `generos.md` e abra só os **ganchos de expansão** que a classe ou o caso pedem.
5. Dê a cada seção uma função só e escreva pela régua de `funcoes/<função>.md`. Quando a régua da seção (na shape ou na referência da classe) briga com a função, vale a régua da seção.
6. Passe o texto pelo loop, nesta ordem:
   - tire o log: histórico, crônica de mudança, número de card solto e «ver também»;
   - tire as marcas que atrapalham entender, pela primeira parte de `gabaritos/marcas-pt-br.md`;
   - faça o leitor entender: seção que não muda o que ele faz sai, a frase afirma sem se comentar, citação só entra quando é objeto ou vínculo normativo, termo da casa leva o nome comum ao lado na primeira vez;
   - ponha a voz da função de cada seção;
   - apare as marcas cosméticas, pela segunda parte de `gabaritos/marcas-pt-br.md`.
7. Rode os gabaritos por leitura (não existe detector mecânico de prosa; `lint prosa` sai 5 orientando leitura):
   - em todo texto, passe `gabaritos/marcas-pt-br.md` e confira estes seis pontos objetivos antes de fechar:
     a) sem palavras-tique nem decalques (`ademais`, `outrossim`, `crucial`, `fundamental`, `robusto`, `vale ressaltar`, `panorama`, `endereçar`, `performar`, `mandatório`);
     b) sem gerúndio encadeado no fim da frase fingindo consequência nem enchimento (`com o intuito de`, `devido ao fato de que`, `faz-se necessário`, `no que tange a`);
     c) sem «não só X, mas Y», falso «de X a Y», resumo no fecho («Em suma», «Portanto») nem frase se comentando («declarado, não medido», «tudo indica»);
     d) sem resto de máquina (`<nome>`, `[inserir]`, `utm_source=`) nem resto de conversa («segue abaixo», «espero que ajude»);
     e) sem travessão fora de enumeração, negrito solto no meio da frase, caixa de título em cabeçalho `##` nem emoji de enfeite;
     f) aspas da casa em `« »`, sem aspas curvas nem aspas de ênfase;
   - em toda seção que induz (`disposicao`), rode `gabaritos/comportamento.md` frase a frase;
   - no gênero `trabalho`, rode `gabaritos/card.md` (e `lint card <card>` antes de pedir parecer).
   O que um gabarito manda para outro lugar sai com o destino anotado, e o que muda de parte se reescreve pela régua nova.
8. Releia antes de gravar e responda duas perguntas. O texto ainda soa gerado, ou explicado só para uma IA? Ele somou ou perdeu algum fato, nome, número, data ou juízo? Se alguma resposta for sim, corrija antes de gravar.
9. Grave pelo verbo dono do texto, no caminho declarado pela shape (seção Nome de arquivo).

## Os três modos de falha

1. **Cortar demais e achar que explicou.** O modelo se dá por satisfeito onde quem lê de fora ainda não entendeu. O teste é essa pessoa conseguir fazer o que o texto descreve.
2. **Deixar marca de máquina:** jargão, vitrine e enchimento, que denunciam quem escreveu e cansam quem lê.
3. **Encher o texto de log.** Histórico (o que mudou, quem decidiu, quando, por que antes era diferente), número de card solto e «ver também» ficam fora. O texto diz o que é e como se faz hoje; o caminho até aqui mora no git, no card e nas ligações da ficha.

Toda passada mira o meio entre os dois primeiros e não cede no terceiro. A densidade diz onde fica esse meio em cada texto.

## A ordem que decide

Quando duas regras brigam, a de cima vence:

1. O leitor sai fazendo.
2. O leitor entende. O jargão de IA se resolve aqui, porque é o que mais atrapalha.
3. A voz da função: direta, começando pela coisa.
4. Sem marca cosmética: aspas de ênfase, caixa de título, emoji, negrito solto, travessão fora de enumeração.

## Duas travas

- **Não invente fato.** Nome, número, data e citação vêm da fonte ou de quem pediu o texto. Falta o detalhe? Pergunte, ou escreva a frase mais simples que não precisa dele.
- **Mexa só na prosa.** Dado, código, frontmatter, seção derivada e alvo de link ficam como estão.

## O núcleo

O que todo texto da casa cumpre, seja qual for o gênero:

- **Uma ideia por parágrafo**, de até quatro linhas na tela. Parede de texto é falta.
- **Lista para enumeração simples; tabela quando cruza duas dimensões.** Três itens ou mais de um só eixo viram lista, um por linha (numerada em sequência, letra em opções, marcador nos outros casos). Tabela entra quando compara objetos sob critérios fixos (como no estudo comparado) ou cruza duas dimensões (como papel × responsável × decisão), sem coluna vazia nem prosa espremida em célula.
- **Sem log.** Nem histórico, nem crônica de mudança, nem ponteiro solto. O único link que fica é o que o leitor precisa abrir para fazer o que o texto manda; leva o nome do alvo como texto, e entre documentos da casa é relativo ao arquivo.
- **Seção que não muda o que o leitor faz sai.**
- **Termo da casa com o nome comum ao lado** na primeira vez em que aparece. A ideia vem antes do identificador de código, que fica entre parênteses só quando o leitor vai precisar dele.
- **Voz assertiva.** O texto afirma, no presente ou no passado, em frase declarativa, sem comentar de onde veio nem quão segura é. A hipótese que muda o que o leitor faz vira frase própria, uma vez, com o que a confirmaria. Adjetivo de juízo sem evidência sai.
- **Quando citar uma obra.** Se tirar a referência não muda o que a frase afirma, ela é procedência e fica fora («segundo X», «conforme Y», marcador `[n]`, parêntese de autor e data). Fica quando a obra é objeto da frase (fichamento, resenha, comparação) ou vínculo normativo. Bloco de leitura sugerida ao fim pode ficar; na densidade exaustiva, a citação no meio do texto é a regra.

## O que a ficha já mostra

Todo documento abre com a ficha dele, que o site monta do banco com os campos e as ligações declaradas na shape. O texto não repete nada da ficha, nem com outras palavras: começa onde ela para.

## Nome de arquivo

Siga literalmente o padrão declarado no campo `golden` ou `referencia` da classe (`busca ler shape:<classe>`). Por exemplo: instâncias ficam em `instancias/<classe>/<chave>.md`; referências em `referencias/instancias/<classe>/<chave>.md`; peças ligadas a stack (`servico`, `motor`, `automacao`) levam `<stack>/<slug>.md`; documentos datados (`observacao`, `parecer`, `levantamento`, `fichamento`, `benchmark`, `medicao`, `resenha`, `figura`) levam `<AAAA-MM-DD>-<slug>.md`.

O documento de chave numerada, como a política, leva o número e o trecho do título: `<número>-<trecho>.md`. O trecho é o título em slug: minúsculas, sem acento, palavras ligadas por hífen, sem artigo no começo. Ele se fixa quando o documento nasce e não muda quando o título é retocado.
