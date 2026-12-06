# Verbete

Fazer entender um conceito do mundo, válido em qualquer organização que tenha as mesmas obras.

- **Registro padrão:** voz expositiva; intento entender na abertura e conferir nas seções; densidade desenvolvida; língua especialista.
- **Onde vale:** verbete de conceito gravado no banco novo do tesauro. Referência de classe da casa usa `generos/diretriz.md`, e especificação de peça ou recorte da casa usa `generos/especificacao.md`, nunca verbete.
- **Pergunta do leitor:** o que é este conceito, como age, o que parece com ele e não é e como aparece num caso real do campo?

O leitor é o especialista que conhece o campo e encontra este recorte pela primeira vez. O verbete pressupõe o vocabulário que os pares compartilham e não explica o básico do campo. A abertura serve para leitura corrida de cima a baixo; as seções servem para consulta direta por pergunta.

## O que entrega

1. A ficha em cima (com os dados que programas leem, incluindo a nota histórica) e o texto embaixo, começando onde a ficha para.
2. A abertura densa, sem título, que resume o artigo inteiro que o conceito teria.
3. Seções em forma de pergunta, com o mínimo obrigatório de «O que parece X e não é?» e «Um caso».

## Repertório de seções por família

As seções além do mínimo são sugestões conforme a família do conceito; nenhuma é obrigatória, e a seção que não muda o que o leitor entende sai.

| Família | Perguntas que costumam caber |
|---|---|
| teoria | Por que acontece? Quando pesa mais? O que explica? Como se mede? |
| método | Como se aplica? Quando usar e quando não? Funciona? |
| tecnologia | Para que serve? O que a substitui? |
| padrão | O que exige? Quem cobra? Como se cumpre? |
| princípio | O que manda preferir? Com que princípio colide? |
| prova | O que demonstra? Onde engana? |
| qualquer uma | Onde as fontes discordam? Como se reconhece num caso? Que variantes a categoria tem? |

## Régua

### A abertura

Sem título (`##`), em um a três parágrafos curtos e densos. O verbete não tem outro corpo além dela e das seções, e por isso ela carrega o essencial: o que o conceito é, como age, quando pesa mais, o que causa ou explica e onde importa.

- **Primeira frase autossuficiente:** diz o que o conceito é e o que o distingue, sem repetir o termo para defini-lo. Quem lê só ela sabe do que se trata, sem abrir obra, sem ler a ficha e sem seguir link.
- **Sem nada da casa:** o verbete vale igual em qualquer organização que tivesse as mesmas obras. Nunca cite cadeira, card, verbo, classe da casa, Olaria, shape, fita ou agente da casa.
- **Sem ficha, fonte nem garantia:** variantes, pai, ligações, atributos, garantia, obras e nota histórica moram na ficha; as obras aparecem no fim da página e não entram no meio da abertura.

### As seções

- **Títulos em forma de pergunta,** com uma exceção explícita: a seção «Um caso» vai sem ponto de interrogação.
- **Mínimo obrigatório:**
  - `## O que parece <X> e não é?`: o vizinho com que o conceito mais se confunde e o que separa os dois; com três vizinhos ou mais, tabela de vizinho e razão.
  - `## Um caso`: o melhor exemplo do conceito, contado como situação concreta do campo, sem nada da casa.
- **Seções planas, de um nível só,** na ordem em que o leitor precisa delas. O detalhe de outro conceito vai para o verbete dele, ligado por link quando esclarece uma distinção.
- **Lista versus tabela:** lista para enumeração simples de um só eixo (como passos de aplicação); tabela apenas para três itens paralelos ou mais com atributo associado (como vizinho e razão, ou efeito e mecanismo).
- **Sem repetir a ficha:** o texto não transcreve pai, lista seca de filhos, laterais, atributos, obras nem nota histórica.

### Verbete de topo

O conceito que exerce papel de topo (disciplina, ofício, campo ou competência) tem o texto mais denso do tesauro, porque cobre o sentido largo e encaminha quem desce.

- A abertura dá a definição ampla do campo ou da competência.
- Uma seção encaminhadora, como «Por onde o conceito se divide?», explica o que cada caminho abaixo ou ao lado muda no sentido, citando os outros conceitos por link.
- A lista dos filhos e das laterais continua só na ficha: o texto diz o que a lista seca não diz.

### Escrita em passadas cumulativas

Abaixo dos papéis de topo, várias cadeiras passam pelo mesmo verbete, e cada uma enriquece o texto que existe em vez de reescrevê-lo ou abrir outro conceito.

1. Leia a ficha e o texto inteiros antes de propor qualquer acréscimo.
2. Integre a contribuição na seção da ideia (ou abra uma pergunta nova que falte), sem colar bloco separado por cadeira no fim do texto.
3. Altere a abertura apenas se o acréscimo mudar o sentido largo ou o alcance do conceito.
4. Preserve as distinções feitas em passadas anteriores.
5. Pare a edição se a nova visão separar obras ou mudar a comunidade em que o sentido vale: nesse caso abre-se um segundo conceito ligado por disjunta, em vez de misturar dois sentidos num verbete só.

Exemplo de primeira frase:

- Ruim: «Viés de confirmação é o viés que confirma o que a pessoa pensa.»
- Bom: «Viés de confirmação é a tendência de buscar, interpretar, preferir e lembrar informações de um jeito que sustenta o que a pessoa já acredita, espera ou decidiu.»

## Antes de gravar

1. Lida sozinha, a primeira frase diz o que o conceito é sem circularidade e sem depender de ficha, obra ou link?
2. O texto vale inteiro em qualquer organização, sem citar nada da casa, sem repetir a ficha e sem fonte nem garantia na abertura?
3. Há abertura sem título, «O que parece X e não é?» e «Um caso», com os demais títulos em forma de pergunta e tabela só para três itens paralelos ou mais com atributo associado?
4. Em verbete de topo, o texto encaminha quem desce sem repetir a lista seca da ficha? Em passada cumulativa, o acréscimo entrou na seção da ideia preservando as distinções anteriores?
5. Passou por `casa verificar prosa --regua gabarito:marcas-pt-br` e pela conferência contra `busca ler gabarito:verbete-conceito`?
