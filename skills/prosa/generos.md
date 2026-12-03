# Gêneros de prosa

Cada gênero nomeia um uso com documento próprio, aberto onde a pergunta central do leitor se inverte. A classe aponta o gênero como padrão; o estrato só organiza os gêneros que nascem nele.

Para cada gênero abaixo, o **mínimo** é o que todo texto daquele gênero precisa entregar quando a shape não declara seções próprias. Os **ganchos** entram só quando a classe ou o caso concreto pedem — não abra seção de gancho sem necessidade.

## Quando a shape ainda traz valor em transição

Se `busca ler shape:<classe>` devolver um valor legado de transição, ou vier sem gênero, entre pelo gênero novo abaixo:

| Valor antigo na shape | Gênero vigente |
|---|---|
| `formal` | `verbete`, `recorte`, `referencia-de-classe`, `travessia` ou `jornada` |
| `construcao` | `spec` |
| `compromisso` | `interface`, `integracao` ou `trabalho` |
| `norma` | `diretriz` ou `verificacao` |
| `comportamento` | `disposicao` |
| `gatilho` | em `gatilho` e `job`: sem gênero (siga `referencia:gatilho` e `funcoes/acionar.md`); em `gabarito`: `verificacao` |

## Formal

### `verbete`
*Conceito, ideia, identidade, fenômeno.* · Funções: `explicar` · Ocasião: de cima a baixo · Densidade: desenvolvida.
- **Pergunta do leitor:** o que é esta ideia, para que serve e como funciona?
- **Mínimo:** abertura que se basta (o que é, contexto, para que serve, limite e vizinha); mecanismo; exemplo concreto da casa.
- **Ganchos:** contraexemplo quando o limite confunde; posições rivais quando o campo diverge.

### `recorte`
*Capacidade, casa, conjunto de dados.* · Funções: `descrever`, `definir`, `conferir` · Ocasião: consulta de um ponto · Densidade: desenvolvida.
- **Pergunta do leitor:** o que cabe neste recorte, onde ele termina e quem decide sobre ele?
- **Mínimo:** o que é e resultado; fronteira e vizinha; quem decide ou responde; como se sabe que funciona.
- **Ganchos:** diferenciação e o que mudaria o recorte (capacidade); prazos de guarda, tabelas e eventos (conjunto de dados); arquitetura de topo (casa).

### `referencia-de-classe`
*Referência de `shape` e de `dicionario`.* · Funções: `explicar`, `definir`, `obrigar` · Ocasião: consulta de um ponto · Densidade: corrente.
- **Pergunta do leitor:** o que conta como esta classe, o que a separa da vizinha e que padrão toda instância cumpre?
- **Mínimo:** o que é a classe e para que serve; fronteira com a vizinha; regras duras e leves que as instâncias cumprem.
- **Ganchos:** padrão técnico específico da classe (como banco relacional em `substrato`); regras da lista fechada (dicionário); tabela de propriedades quando o leitor precisa consultar a ficha.

### `travessia`
*Fluxo de valor e ciclo.* · Funções: `descrever`, `definir` · Ocasião: consulta de um ponto · Densidade: corrente.
- **Pergunta do leitor:** como o valor atravessa os estágios, quem participa e que evento dispara cada passagem?
- **Mínimo:** proposta de valor; estágios (critério de entrada e saída, participantes, capacidades e item de valor); passagens com condição e evento.
- **Ganchos:** lugar mantido, declaração desejada e regra de unicidade (ciclo).

### `jornada`
*Jornada 100% humana (a do agente mora nos verbos, processos e ciclos).* · Funções: `descrever`, `explicar` · Ocasião: de cima a baixo na primeira leitura, consulta depois · Densidade: desenvolvida.
- **Pergunta do leitor:** que tarefa a pessoa tenta cumprir, por onde entra, onde quebra e que tela ou canal a atende?
- **Mínimo:** quem percorre e qual tarefa fecha; estágios do caminho com entrada e pontos de contato (telas e canais); pontos de quebra e dono de cada trecho.
- **Ganchos:** estágio pré-serviço e entrada transversal; wireframe do caminho ou teste de uso mais barato para validar hipótese aberta.

## Construção

### `spec`
*Serviço (inclusive `servico:harness:<verbo>` por baixo de um verbo), stack, componente, canal, experiência, tela, lousa, roteiro, motor, habilidade, pipeline, esteira, delegação, automação, repositório, host.* · Funções: `descrever`, `definir`, `conferir` · Ocasião: consulta de um ponto · Densidade: desenvolvida.
- **Pergunta do leitor:** o que esta peça construída faz no todo, de que é feita, como roda e como se confere no ar?
- **Mínimo:** lugar no todo (o que faz, o que para sem ela, por que é assim em até três frases, o que não faz de propósito); partes com responsabilidade e morada; faces e fronteiras (o que oferece e o que consome); como roda (armadilhas, alavancas, o que não volta, sinal de doença); como se confere no ar.
- **Ganchos:** como se promove e reverte (stack); passo a passo com guardas e recusa única (pipeline e esteira); teto de autonomia e o que não faz (delegação e automação); blocos, prazos e durabilidade (lousa e roteiro); composição de telas e pontos de entrada (canal e experiência).

## Compromisso

### `interface`
*Contrato do nosso lado, chamada a chamada: interface de verbo, API, contrato da porta, arranque.* · Funções: `prometer` · Ocasião: consulta de um ponto · Densidade: corrente.
- **Pergunta do leitor:** o que quem chama envia e recebe a cada chamada, e que erro volta quando falha?
- **Mínimo:** objeto e fronteira (o que fica fora do acordo); obrigações de quem chama; operações ou atos com entrada e saída; contrapartida; erros e recusas.
- **Ganchos:** o que trava o contrato; regras de compatibilidade e evolução (expandir antes de contrair); escopo e decisão de acesso na borda.

### `integracao`
*Acordo continuado com o outro lado: integração externa, plano, pacto de serviço.* · Funções: `prometer` · Ocasião: consulta de um ponto · Densidade: corrente.
- **Pergunta do leitor:** com que nível de serviço, limites e termos a casa conta ao depender deste fornecedor ou serviço ao longo do tempo?
- **Mínimo:** objeto e partes; nível prometido (com medida e janela); obrigações dos dois lados; termos e contrapartida.
- **Ganchos:** autenticação e credenciais (plano externo); como se mede e efeito do descumprimento (pacto de serviço).

### `trabalho`
*Corpo de épico, feature e story, inventário da feature e comentário ligado a card.* · Funções: `propor`, `obrigar`, `conferir`, `contestar`, `relatar` · Ocasião: consulta de um ponto · Densidade: corrente.
- **Pergunta do leitor:** que dor isto resolve, o que se promete entregar dentro do apetite e como se confere que entregou?
- **Mínimo:** siga `card.md` e confira por `gabaritos/card.md` (Problema com dor e custo; Solução como troca; Uso em cenas humanas; Sai quando conferível; regra de negócio em quatro partes no inventário; comentário com conclusão na primeira linha e metadados em campos estruturados).
- **Ganchos:** forma própria de story e task em `tarefas modelo` (na story, Aceite só com condições de negócio em linguagem comum, sem comando nem resultado de máquina).

## Norma

### `diretriz`
*Política, cultura, parada, controle de segurança, autenticação, configuração normativa, ajuste, design system.* · Funções: `obrigar`, `definir` · Ocasião: consulta de um ponto · Densidade: enxuta.
- **Pergunta do leitor:** o que vale como obrigação ou padrão permanente, quando se aplica e o que acontece se descumprir?
- **Mínimo:** alcance e condição de aplicação; dispositivos (uma regra por linha com condição e porquê, até seis por bloco); precedência quando regras podem brigar; efeito do descumprimento.
- **Ganchos:** ato normativo ou política (rode antes a skill `redacao-normativa`); norma técnica (formato literal com caso válido e inválido); parada (sinal, morada, disparo falso e disparo perdido); controle de segurança (ameaça, exigência e verificação); design system (planos, escala, componentes e regras de leitura).

### `verificacao`
*Gabarito, bateria, teste, quesito.* · Funções: `conferir` · Ocasião: execução com a coisa na mão · Densidade: enxuta.
- **Pergunta do leitor:** dado um alvo pronto, o que faz cada item passar ou falhar sem julgar mérito, e o que fazer na falha?
- **Mínimo:** que entrega confere e antes de quê; quem roda e unidade de leitura; pergunta única; itens com mesma polaridade (sinal observável + destino na falha); fecho de aprovação e reprovação.
- **Ganchos:** quando a máquina (`lint` ou verificador) lê a lista, use tabela Markdown com as colunas reconhecidas (`#`, `critério`, `fonte`, `detector` — predicado literal ou `leitura`, `severidade` — `bloqueante` ou `aviso`, `cura` no imperativo), títulos fixos `## Critérios` e `## Contrapontos` (cada contraponto abrindo com o `#` em negrito) e `Rev:` no cabeçalho.

## Processo

### `processo`
*Procedimento, missão, exploração, instrução, laço.* · Funções: `instruir`, `conferir` · Ocasião: execução com a coisa na mão · Densidade: enxuta.
- **Pergunta do leitor:** como conduzir este trabalho da entrada ao resultado conferido?
- **Mínimo:** quando serve (e quando não serve); inclinação no topo quando o processo pede um jeito próprio de julgar; passos ou etapas (um ato por passo, comando literal, busca antes e conferência depois de escrita, falha no próprio passo); como se confere (conforme, divergente, «não consegui olhar»).
- **Ganchos:** ordem livre com critério de fecho por etapa (missão); por onde procurar, quando parar e destino do achado (exploração); etapa única de entrada e comando (instrução); circuito de trabalho com o que entra, o que faz voltar, o que conta como avanço e o que fecha (laço).

### `runbook`
*Procedimento sob pressão para incidente ou manobra crítica na produção.* · Funções: `instruir` · Ocasião: sob pressão · Densidade: enxuta.
- **Pergunta do leitor:** que sintoma confirma que é este o roteiro, como conter antes de reparar e qual sinal confirma a volta ao normal?
- **Mínimo:** sintoma observável (alarme ou erro, não causa raiz); pré-requisitos verificáveis (e o que não fazer se faltar um); passos literais e executáveis sem interpretar (conter antes de reparar, marcando o que é irreversível); sinal concreto de volta ao normal e rollback.
- **Ganchos:** árvore curta de diagnóstico quando o sintoma abre mais de uma causa.

## Comportamento

### `disposicao`
*Cadeira, persona, chapéu, postura, cenário, viés, alavanca, contramedida.* · Funções: `induzir` · Ocasião: pacote da sessão · Densidade: enxuta.
- **Pergunta do leitor:** quem age ou em que ramo/situação age, e para que lado inclina sem mandar nem repetir outra camada?
- **Mínimo:** só o que muda o ato em relação à camada de cima, sem repetir camada; até seis linhas por bloco; conferência frase a frase por `gabaritos/comportamento.md`.
- **Ganchos por classe:**
  - **cadeira:** Escopo (fronteira com quem faz), Perguntas de competência, Vocabulário canônico, Sinais de reconhecimento (até conceito e chapéu), Gerências e Nomes;
  - **persona:** só a figura (nome, voz, temperamento, jeito de decidir e postura preferencial);
  - **chapéu:** só Espaço de problema e Régua de resposta (rótulos e consulta dirigida moram em substrato durável);
  - **postura:** `[Eixo: Polo]` + «diante de X, prefiro Y em vez de W, porque Z»;
  - **cenário:** sinal observável de entrada, o que passa a valer e sinal de saída;
  - **viés / alavanca / contramedida:** padrão de erro na fita e casos, ou graus e volta.

*Gatilho não tem gênero próprio:* usa a régua curta de `busca ler referencia:gatilho` e `funcoes/acionar.md`.

## Observação

### `observacao`
*Observação, levantamento, fichamento, resenha, medição.* · Funções: `relatar` · Ocasião: de cima a baixo · Densidade: desenvolvida.
- **Pergunta do leitor:** o que se viu, leu ou mediu numa data, dentro de qual recorte e com quais lacunas?
- **Mínimo:** recorte e método; achados no passado ou no presente da data; o que não existe separado do que não se conseguiu olhar; evidências com chave e versão lida.
- **Ganchos:** inventário tabular quando há muitos objetos sob os mesmos campos (levantamento); tese e estrutura da obra (fichamento e resenha).

### `parecer`
*Parecer de uma persona sobre um assunto ou proposta.* · Funções: `relatar`, `argumentar` ou `contestar` · Ocasião: de cima a baixo · Densidade: desenvolvida.
- **Pergunta do leitor:** qual é o juízo desta cadeira e o que ela recomenda decidir?
- **Mínimo:** matéria e pergunta; posição e recomendação claras; análise com evidência e objeção respondida (ou casos de quebra); fontes consultadas com versão.
- **Ganchos:** alternativas descartadas com o porquê; impacto em apetite ou risco aceito.

### `estudo-comparado`
*Estudo comparado e benchmark.* · Funções: `relatar`, `comparar` · Ocasião: de cima a baixo · Densidade: desenvolvida.
- **Pergunta do leitor:** postos sob método declarado e os mesmos critérios, qual objeto vence e sob que condição?
- **Mínimo:** objeto, pergunta de escolha e candidatos nomeados; método/setup reproduzível com vieses declarados; tabela comparativa (candidatos × critérios na mesma unidade, fato cru sem adjetivo de juízo); veredito condicional ao método e o que viraria o resultado.
- **Ganchos:** notas de medição abaixo da tabela para ressalvas que não cabem em célula.

### `conciliacao-de-literaturas`
*Conciliação de fontes e de-para conceitual.* · Funções: `relatar`, `conciliar` · Ocasião: de cima a baixo, consulta depois · Densidade: desenvolvida.
- **Pergunta do leitor:** o que casa entre as fontes, o que choca e sob qual condição cada posição vale?
- **Mínimo:** vocabulário comum (lista ou tabela de-para); análise por ideia (nunca fila de resumos) classificando cada ponto em casa, choca ou sem par; leitura única ao fim com o que fica aberto.
- **Ganchos:** citação no texto só se a densidade subir para exaustiva.

### `analise-adversarial`
*Teste de estresse de uma posição.* · Funções: `descrever`, `contestar` · Ocasião: de cima a baixo · Densidade: desenvolvida.
- **Pergunta do leitor:** onde esta posição quebra de fato, qual o tamanho de cada falha e o que sobra de pé?
- **Mínimo:** posição na forma mais forte; falhas com caso concreto e tamanho (derruba, restringe ou custo a pesar); o que sobra de pé.
- **Ganchos:** contraproposta em seção separada, pela função `propor`.

### `relint`
*Relatório de inteligência.* · Funções: `argumentar`, `relatar` · Ocasião: de cima a baixo, conclusão primeiro · Densidade: corrente.
- **Pergunta do leitor:** qual é o conhecimento integrado, com que grau de certeza e o que muda na decisão (sem recomendar)?
- **Mínimo:** pergunta e recorte (aspectos essenciais); conclusão primeiro (uma frase por aspecto com grau da escala `grau-de-certeza` — certeza no indicativo, probabilidade com «é provável que», possibilidade fora do produto — e implicação para a decisão, sem recomendar); sustentação por aspecto (frações, fonte originária separada do canal e hipóteses concorrentes derrubadas); lacunas (não existe separado de não se conseguiu olhar).
- **Ganchos:** registro separado fora do produto para hipóteses que não passam de possibilidade.

### `artigo-academico`
*Texto acadêmico e científico.* · Funções: `argumentar`, `conciliar`, `relatar` · Ocasião: de cima a baixo · Densidade: exaustiva.
- **Pergunta do leitor:** qual tese o trabalho prova, com qual método, evidência citada no texto e objeções respondidas?
- **Mínimo:** tese e pergunta; revisão da literatura conciliada; método reproduzível; resultados e discussão com objeções e limites; citações no meio do texto e bibliografia completa.
- **Ganchos:** resumo enxuto na abertura.
