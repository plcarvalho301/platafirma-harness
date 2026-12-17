---
name: prosa
description: Use SEMPRE ANTES de gravar, commitar, minutar, revisar ou enviar texto da casa, ato normativo ou verbete de conceito no tesauro que uma pessoa ou um agente vai ler (documento em qualquer pasta do repositório da casa, política interna, portaria, resolução, instrução normativa, regimento, norma complementar, verbete de conceito no banco do tesauro, rascunho de documento, insumo de card, corpo de card, comentário no rastreador, gatilho, descrição de tool ou de skill, mensagem de erro ou retorno de ato), mesmo sem pedido de revisão, inclusive em «quanto detalhe pôr aqui», «regra ou padrão», «isso é exequível?» e «o controle vai cobrar isso?». NÃO dispare para resposta de chat, nota sem destino, dado, código nem frontmatter.
---

# Prosa

Escrever o texto pelo gênero dele e conferi-lo no servidor pelo ato `verificar` antes de gravar.

O texto da casa, o ato normativo e o verbete de conceito existem para quem chega depois entender ou fazer o que descrevem sem falar com quem os escreveu. Todas as réguas de prosa moram como fichas `gabarito` na casa e rodam no servidor: o servidor aplica apenas os detectores mecânicos objetivos (marcas de máquina e verbete de conceito), sem juiz local por modelo, devolvendo os apontamentos violados com a cura em aviso e listando os critérios de leitura em `nao-julgados` para conferência na redação. Ficam fora da prosa: resposta de chat, nota sem destino, dado, código e frontmatter.

## Roteador de réguas

Ache o texto na tabela e rode `casa verificar prosa` passando todas as `--regua` do mesmo texto na mesma chamada com o rascunho na entrada padrão (ou troque `prosa` pela `<chave>` no documento já fichado). Sem `--regua`, o servidor aplica apenas `gabarito:marcas-pt-br`; a conferência de registro (`gabarito:prosa-registro`) não entra automaticamente e só roda quando pedida diretamente em `--regua`. As opções `--classe`, `--densidade`, `--intento` e `--lingua` seguem aceitas sem acionar modelo local e, quando `gabarito:prosa-registro` é pedida, filtram os critérios de registro listados em `nao-julgados` segundo a precedência pedido (`--densidade`) > densidade declarada na classe (ficha alvo ou `--classe <slug>`) > densidade padrão do gênero > padrão da casa (corrente e língua praticante).

| Texto | Antes de redigir | Comandos no servidor |
|---|---|---|
| Texto de instância (golden, referência de instância, rascunho) ou insumo de card | `busca ler shape:<classe>` (seções, `genero`, `densidade` e caminho; em insumo, da classe em `vira`) | `casa verificar prosa --classe <classe> --regua gabarito:marcas-pt-br --regua <gabarito-do-genero>` |
| Referência de classe (`referencias/classes/<classe>.md`) | `busca ler shape:<classe>` (`genero_referencia`, `densidade` e caminho) | `casa verificar prosa --classe <classe> --regua gabarito:marcas-pt-br --regua <gabarito-do-genero>` |
| Verbete de conceito do tesauro | `busca ler referencia:conceito` (não leia `shape:conceito`) | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:verbete-conceito` |
| Política interna ou ato normativo (portaria, resolução, IN, regimento, norma) | `busca ler shape:<classe>`, quando houver | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:redacao-normativa` (em política da casa, acrescente `--regua gabarito:prosa-diretriz`) |
| Ideia em enquadrar problema | `tarefas fluxo ler enquadrar-problema` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:card --regua gabarito:prosa-card-enquadrar-problema` e `tarefas verificar card:<n>` |
| Épico em criar frente | `tarefas fluxo ler criar-frente` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:card --regua gabarito:prosa-card-criar-frente` e `tarefas verificar card:<n>` |
| Feature em desenhar solução | `tarefas fluxo ler desenhar-solucao` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:card --regua gabarito:prosa-card-desenhar-solucao` e `tarefas verificar card:<n>` |
| Feature em especificar entregas | `tarefas fluxo ler especificar-entregas` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:card --regua gabarito:prosa-proposta --regua gabarito:prosa-card-especificar-entregas` e `tarefas verificar card:<n>` |
| Story em construir entrega | `tarefas fluxo ler construir-entrega` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:card --regua gabarito:prosa-card-construir-entrega` e `tarefas verificar card:<n>` |
| Corpo de task ou de pequena entrega | — | `casa verificar prosa --regua gabarito:marcas-pt-br` e `tarefas verificar card:<n>` |
| Item do inventário da feature | — | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:card` |
| Comentário no rastreador | — | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:prosa-micropublicacao --regua gabarito:card` |
| Cadeira, persona, chapéu, postura, cenário, viés, alavanca, contramedida | `busca ler shape:<classe>` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:comportamento` |
| Gatilho, descrição de tool ou skill, mensagem de erro, retorno de ato | no gatilho, `busca ler referencia:gatilho` | `casa verificar prosa --regua gabarito:marcas-pt-br --regua gabarito:prosa-ambiente` |

### Gabaritos de gênero disponíveis

Prefixe com `gabarito:` o slug em `<gabarito-do-genero>` (tirado de `genero` em texto de instância ou de `genero_referencia` em referência de classe): `prosa-artigo`, `prosa-comparacao`, `prosa-conciliacao`, `prosa-contrato`, `prosa-diretriz`, `prosa-especificacao`, `prosa-explicacao`, `prosa-micropublicacao`, `prosa-parecer`, `prosa-pitch`, `prosa-processo`, `prosa-proposta`, `prosa-relato`, `prosa-relint`, `prosa-revisao`, `prosa-runbook`, `prosa-travessia`, `prosa-verificacao` e `prosa-visao`. Para três gêneros o gabarito não segue o prefixo `prosa-`: `verbete` usa `gabarito:verbete-conceito`, `disposicao` usa `gabarito:comportamento` e `deixa` usa `gabarito:prosa-ambiente`.

### Como rodar o ciclo

1. Redija o texto seguindo as seções da classe (ou da referência de conceito) e a linha geral abaixo. Se a `shape` declara seções, siga a ordem dela: mínimo 1 entra sempre, mínimo 0 só se muda o que o leitor faz e escrita `derivado` não se escreve à mão.
2. Envie o rascunho ao servidor pelos comandos da tabela, passando todas as `--regua` daquele texto numa única chamada de `casa verificar prosa`. O servidor executa apenas os detectores mecânicos aplicáveis (marcas de máquina e verbete de conceito), sem juiz local por modelo nem injeção automática de `gabarito:prosa-registro`.
3. Reescreva os pontos devolvidos nos apontamentos mecânicos, seguindo a cura de cada um, revise na redação os critérios de leitura listados em `nao-julgados` e re-rode até estabilizar.
4. Se o servidor recusar com régua inexistente, corrija o slug da régua — nunca abra arquivo local de régua no lugar.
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
