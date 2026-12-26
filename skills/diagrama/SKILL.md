---
name: diagrama
description: "Use SEMPRE ANTES de abrir, editar, criar ou refazer figura de arquitetura ou fluxograma, mesmo sem pedido explícito («desenha a arquitetura de…», «põe uma caixa no diagrama…», «mostra quem fala com quem», «faz o fluxo disso»). Abre o desenho por busca ler desenho:<id>, edita ou cria no formato do draw.io, publica por casa publicar --formato drawio e entrega o endereço permanente em https://casa.platafirma.org/figuras/<id>. NÃO dispare para gráfico de dado, figura gerada de dado (como a teia), ilustração de página nem desenho de tela."
---

# Diagrama

## Quando usar

Use esta skill antes de abrir, editar, criar ou refazer qualquer figura de arquitetura ou fluxograma, peça quem pedir. O mesmo formato serve à figura datada (recorte com o juízo de quem desenhou) e ao diagrama vivo de arquitetura. Quando o fluxo tem menos de três passos e nenhum ramo, escreva uma lista numerada.

Não use para gráfico de dado, figura que sai de um dado e se regenera sozinha, ilustração de página nem desenho de tela.

Todo diagrama novo nasce no formato do draw.io (`--formato drawio`). Endereços antigos em HTML seguem servidos até serem refeitos; o guia do HTML antigo fica no fim deste documento, fora do caminho principal.

## Regras do desenho no draw.io

- **Arranjo novo só quando o dono pede.** O arranjo das caixas é trabalho dele. Em desenho existente, altere apenas o que foi pedido e conserve identificador, posição e estilo das demais caixas. Só mova caixas já posicionadas quando o dono pedir para rearrumar o desenho.
- **Seta presa às caixas.** Toda seta (`edge="1"`) declara `source` e `target` com o identificador das caixas ligadas, porque o editor recalcula o trajeto quando o dono arrasta uma caixa. Nunca ancore ponta em coordenada solta; o comando grava a seta solta com aviso no recibo, e a cadeira deve corrigi-la antes de entregar.
- **Conferência depois de salvar.** O editor não desvia setas de caixas sozinho. Depois de cada gravação, leia a imagem redesenhada (`busca ler desenho:<id>!imagem`) e corrija qualquer seta que cruze caixa antes de entregar.
- **Só o nome na caixa.** Consulte no fichário as peças do recorte e escreva em cada caixa só o nome da ficha, sem negrito, em até duas linhas. O detalhe fica na ficha. Disponha a leitura da esquerda para a direita, de quem pede para quem entrega, com setas em ângulo reto.
- **Seta com a ligação da Olaria.** A seta entre duas peças leva o rótulo exato de um tipo de ligação, com espaço e acento (`apoia-se em`, `lê`), e aponta no sentido dela: `lê` sai de quem lê e chega ao que é lido. Ache a ligação gravada com `busca consultar <chave>` e o rótulo com `busca ler tipo-de-ligacao:<slug>`. Quando falta a ligação entre as duas fichas, grave-a na ficha de origem antes de desenhar; quando falta o tipo, declare-o pela `referencia:tipo-de-ligacao`. Só duas setas fogem disso: a que sai de losango leva a resposta da pergunta, e a que só marca a ordem entre passos fica sem rótulo.
- **Formas do modelo da casa.** Em desenho novo, copie o `style` inteiro das células de `modelo.drawio`, nesta pasta. O modelo não tem teto de formas: use cada uma só no significado dela.
   - `pessoa`: dono, cadeira ou gente de fora; `fora`: o que não é da casa, como web e provedor de modelo; `infra`: máquina, contêiner, rede ou agendamento. A infra que abriga outras caixas do desenho vira raia.
   - `servico`: o que roda, seja serviço, verbo, motor ou passo; `decisao`: pergunta, com cada saída rotulada; `fila`: fila, fluxo ou ciclo, com a ponta para onde a coisa anda (`flipH=1` a vira para a esquerda); `inicio`: começo e fim do caminho feliz; `recusa`: fim que não deu certo.
   - `leitura`: texto, laudo, ficha ou instrução; `banco`: banco, índice ou cache; `lista`: até cinco itens, só quando eles mudam a leitura.
   - `s1` a `s5`: seta do caminho principal; `s6`: seta tracejada, só para sub-fluxo, que sai do caminho principal e volta a ele; `nota` e `rodape`: texto solto.
   - Em desenho existente que ainda está no modelo antigo, siga o estilo das caixas que já estão no arquivo.
- **Semáforo só no papel do fluxo.** Verde é início e fim do caminho feliz, amarelo é decisão e vermelho é o fim que não deu certo. No desenho que mostra o estado de um serviço, não use essas cores para o papel, porque a mesma cor diria duas coisas.
- **Cor só pelo nome.** Escreva cada cor como está no modelo, `var(--platafirma-<nome>)`, no `style` da célula. O serviço grava no lugar o par claro e escuro da paleta, e o desenho se lê nos dois temas. Nunca escreva hexadecimal nem copie a cor já gravada em outro desenho.
- **Limite e higiene do arquivo.** A entrada tem teto de 1.048.576 bytes (1 MiB) e não leva declaração `<!DOCTYPE` nem recurso externo.
- **Raia por camada.** A cor da camada fica no título e no contorno da raia, que leva só o nome. Use até quatro famílias por figura, repetindo a família quando duas raias são da mesma camada, e troque o número dela nas três cores do `style` da raia: 1 persistência, 2 serviço e processo, 3 superfície, 4 porta e integração, 5 conhecimento, 6 infraestrutura, 7 mensageria, 8 identidade, política e externo. Escreva o identificador da raia no `parent` de cada caixa de dentro, com `x` e `y` contados a partir do canto da raia, porque assim a seção anda inteira quando o dono a arrasta.

## Como continuar um desenho existente

1. **Ler a última versão.** Rode `busca ler desenho:<id>` e guarde o número inteiro em `versao`, o campo `formato` e o XML em `conteudo`. O desenho `desenho:01a2a8e5-436d-7e13-a3cb-d3007d6a698b` traz um exemplo real do que o comando devolve.
2. **Enviar só as células que mudam.** Em desenho `drawio` de uma página, envie na entrada padrão apenas os elementos `mxCell`, `object` ou `UserObject` afetados, cada um com `id`:
   - Célula com `id` já presente no desenho é mesclada sobre a gravada: atributo e subelemento de `mxGeometry` omitidos ficam como estavam. Para trocar só o rótulo ou o estilo sem mover a caixa, omita `mxGeometry`.
   - Célula com `id` novo entra no desenho; se omitir `parent`, entra na camada padrão. Para caixa nova, escolha `x`, `y`, `width` e `height` em espaço livre perto das caixas ligadas, sem sobrepor nenhuma caixa existente.
   - Para remover caixa ou seta, passe `--tirar <id>` (repetível). O comando remove a célula, tudo o que está dentro dela (`parent`) e todas as setas presas a ela (`source` ou `target`). Quando a mudança for só remover, envie a entrada padrão vazia com `--tirar`.
   - Em desenho com mais de uma página ou ainda em HTML, células soltas e `--tirar` são recusados: envie o `<mxfile>` inteiro preservando o que não mudou.
3. **Salvar sobre a versão aberta.** Envie as células (ou o `<mxfile>` inteiro, ou a imagem `<svg>` do draw.io) na entrada padrão para `casa publicar --id <id> --formato drawio --versao <n> [--tirar <id>]... [--titulo "<título>"] [--pergunta "<pergunta>"] [--frase-leitura "<frase>"]`:
   - Ao mandar células soltas ou `<mxfile>`, `--titulo`, `--pergunta` e `--frase-leitura` omitidos ficam iguais aos gravados. Ao mandar `<svg>`, informe os campos que deseja manter.
   - Confira o recibo devolvido: ele mostra o endereço permanente, a nova versão, o que entrou, o que saiu, o que mudou de lugar e os avisos.
   - `aviso: a seta <id> tem ponta sem caixa` pede a ponta presa a uma caixa. `aviso: a cor <nome> não existe na paleta da casa e ficou sem troca` pede o nome certo, copiado de `modelo.drawio`. `aviso: a seta <id> («<rótulo>») não leva rótulo de ligação da Olaria` aponta seta que já estava assim na versão aberta. O desenho foi gravado nos três casos: corrija numa nova versão. A seta nova, ou a que mudou de rótulo, é recusada sem gravar.
   - Se `mudaram de lugar` listar uma caixa que o dono não pediu para mover, corrija numa nova versão antes de entregar.
4. **Olhar a imagem e corrigir cruzamentos.** Rode `busca ler desenho:<id>!imagem`. O comando devolve o SVG redesenhado pelo editor, com cada caixa em `<g data-cell-id="<id>">` e o caminho traçado de cada seta em `<path d="...">`.
   - O SVG vem numa linha só e, em desenho com muitas caixas, passa do que a tela mostra. Leia-o em partes, com `--offset <bytes> --max-bytes 25000`, até o fim. Desenho ainda em HTML não tem `!imagem`: ela nasce na primeira gravação em `drawio`.
   - Confira o texto pelos `<tspan>` de cada caixa, que trazem as linhas já quebradas e a altura (`y`) de cada uma: todas devem cair dentro da caixa.
   - Compare os segmentos de cada `<path>` com a área das caixas no próprio SVG (as coordenadas do SVG partem da origem do `viewBox`) para confirmar que nenhuma seta atravessa caixa que não é sua origem nem seu destino, e que nenhuma caixa nova cobre outra caixa ou rótulo.
   - Quando uma seta cruzar caixa, salve nova versão (sobre a `--versao` devolvida no passo 3) desviando o trajeto com pontos intermediários em coordenadas do `<mxfile>` (`<Array as="points"><mxPoint x="..." y="..."/></Array>` dentro de `<mxGeometry relative="1" as="geometry">`), ajustando os pontos de saída ou entrada (`exitX`, `exitY`, `entryX`, `entryY` no `style`) ou movendo apenas a caixa nova, sem mover caixas do dono.
5. **Entregar ao dono.** Responda com a pergunta, a frase de leitura e o endereço permanente `https://casa.platafirma.org/figuras/<id>` em bloco de código. Nunca despeje XML nem SVG cru na conversa.

Exemplo de entrada com células soltas para acrescentar uma caixa e ligá-la a uma caixa existente:

```xml
<mxCell id="habilidade" value="Diagrama" style="rounded=1;whiteSpace=wrap;html=1;fontSize=14;fillColor=var(--platafirma-bg-surface);strokeColor=var(--platafirma-diagram-stroke);strokeWidth=1;fontColor=var(--platafirma-fg-body);" vertex="1">
  <mxGeometry x="20" y="190" width="160" height="60" as="geometry"/>
</mxCell>
<mxCell id="l3" value="usa" style="html=1;edgeStyle=orthogonalEdgeStyle;rounded=0;labelPadding=0 4;endArrow=classic;endFill=1;strokeColor=var(--platafirma-diagram-stroke);strokeWidth=1;fontColor=var(--platafirma-fg-body);fontSize=14;" edge="1" source="habilidade" target="casa">
  <mxGeometry relative="1" as="geometry"/>
</mxCell>
```

## Como pôr um diagrama antigo no tom de hoje

O desenho gravado conserva as cores com que foi salvo, mesmo depois que a paleta muda. Troque-as só quando o dono pedir:

1. Leia `busca ler desenho:<id>` e separe as células que têm cor no `style`.
2. Para cada uma, monte a célula solta com `id` e `style`, sem `mxGeometry`: copie o `style` gravado e troque só `fillColor`, `swimlaneFillColor`, `strokeColor` e `fontColor` pelos nomes que a célula equivalente usa em `modelo.drawio`.
3. Salve sobre a versão aberta. O recibo não pode listar caixa em `mudaram de lugar`, `entraram` nem `saíram`.

## Como criar um diagrama novo

1. **Firmar o recorte.** Escreva numa frase a pergunta que o desenho responde, com as palavras de quem pediu. Consulte no fichário as fichas e ligações do recorte e use nas caixas os nomes exatos das fichas.
2. **Partir de `modelo.drawio`.** Copie o arquivo inteiro desta pasta (sem acesso a ela, leia-o por `ops ler arvore-da-release platafirma-harness skills/diagrama/modelo.drawio`) e troque o conteúdo pelo do recorte:
   - Escolha as raias pelas camadas que o recorte tem, da esquerda para a direita, de quem pede para quem entrega. Tire a raia que sobra e estreite `pageWidth`.
   - Ponha cada caixa na raia da camada dela, só com o nome da ficha. Dê a cada célula um `id` que diga o que ela é.
   - Trabalhe em grade de 10 px e guarde as medidas do modelo: raia de 200 px por coluna de caixas, caixa de 160 por 60 e banco em pé, de 100 por 130. Deixe 80 px entre raias, ou 120 quando o rótulo da seta passar de dez letras, e alinhe pelo centro as caixas ligadas, para a seta sair reta.
   - Toda seta leva `source` e `target` com os identificadores das caixas. Escreva no rodapé só a legenda que o desenho usa e retire a nota e as caixas de exemplo que não serviram.
3. **Publicar fora do Git.** Envie o `<mxfile>` inteiro (ou o `<svg>` exportado pelo draw.io) na entrada padrão:
   - Figura datada: `casa publicar --tipo figura --formato drawio --titulo "<título>" --pergunta "<pergunta>" --frase-leitura "<frase>"` (para a figura ganhar ficha e entrar na busca, acrescente `--ficha <chave do produto ou da capacidade que ela ilustra>` e `--tipo-de-desenho <tipo>`).
   - Diagrama vivo: `casa publicar --tipo diagrama --formato drawio --titulo "<título>" --pergunta "<pergunta>" --frase-leitura "<frase>"` (com `--ficha diagrama:<tipo>:<slug>` quando houver ficha canônica).
   - O tipo sai da pergunta do desenho e fica no meio da chave: `fluxo` para passos e decisões, `solucao` para peças e ligações, `sequencia` para quem chama quem na ordem do tempo, `teia` para conceitos ligados.
   - Nunca grave HTML, XML nem SVG do desenho no repositório Git de `platafirma-casa` nem abra card-depósito. Na ficha ou no documento Markdown da casa ficam apenas o recorte, as ligações e o endereço permanente.
4. **Conferir a imagem e entregar.** Confira o recibo (sem aviso), rode `busca ler desenho:<id>!imagem` e corrija qualquer seta que cruze caixa salvando nova versão sobre `--id` e `--versao` devolvidos. Entregue ao dono a pergunta, a frase de leitura e o endereço permanente em bloco de código.

## Recusas de casa publicar e como agir

| Recusa | Causa | O que fazer |
|---|---|---|
| `versao-divergente` (saída 2) | O desenho mudou depois da leitura (o dono ou outro turno salvou nova versão). | Releia `busca ler desenho:<id>`. Se repetia após queda de resposta, confira se a mudança já entrou; senão, refaça a mudança sobre a versão atual. |
| `versao-ausente` (saída 2) | Faltou `--versao <n>` ao salvar em `drawio` sobre `--id` existente. | Leia `busca ler desenho:<id>` e repita com o número inteiro em `versao`. |
| `chave-invalida` (saída 2) | Entrada ou opção fora do contrato, com o motivo na resposta (desenho inexistente, XML inválido ou com `<!DOCTYPE`, `--tirar` inválido ou fora de células soltas, célula solta sem `--id`, em HTML ou em várias páginas, célula sem `id` ou seta com rótulo fora da Olaria). | Corrija o ponto indicado no motivo e repita. |
| `desenho-nao-redesenhado` (saída 2) | O serviço de redesenho leu o desenho e não o aceitou; nada foi gravado. | Corrija o XML no ponto indicado pelo motivo e repita. |
| `redesenho-sem-resposta` (saída 3) | O serviço de redesenho não atendeu, falhou ou estourou o prazo; nada foi gravado e o endereço segue na versão anterior. | Confira `ops ler instancia stack:editor-de-diagramas`, relate a anomalia e pare sem contornar. |
| `tamanho-excedido` (saída 2) | A entrada passou de 1.048.576 bytes. | Divida o desenho ou retire imagens embutidas e repita. |

## Desenho antigo em HTML (depreciado)

Esta seção vale apenas para manter endereços já publicados em HTML que ainda não foram refeitos no draw.io. Nunca crie desenho novo em HTML; `--formato html` emite aviso de forma depreciada apontando `--formato drawio`. Para migrar um endereço antigo para o draw.io, leia `busca ler desenho:<id>` e publique o `<mxfile>` inteiro sobre o mesmo `--id` com `--formato drawio` e a `--versao` atual.

### Corpo enxuto e grade manual

Parta do modelo em `modelo.html`, nesta pasta, mantendo apenas o `<style>` exclusivo da grade (usando somente tokens `var(--platafirma-*)`), `<main class="figura">...</main>` e `<script type="application/json" id="ligacoes">[...]</script>`, até 48 KiB. Nunca copie `:root`, folha comum, script de setas nem cor crua (hex, `rgb`, `hsl`), porque o envelope da Taipa injeta os tokens e o traçado.

- **Seções e grade:** cada `.secao` é uma coluna com `data-familia` (`1` a `8`, ou `fora`, até quatro famílias por figura) e `.cabeca` no topo; cada caixa declara `grid-column`, `grid-row` e `data-secao`.
- **Formas:** `.caixa` (peça ou passo), `.caixa.banco` (persistência), `.caixa.decisao` (decisão), `.caixa.ponta` (início e fim). A cor de categoria fica na seção, nunca na caixa.
- **Setas e acessibilidade:** cada seta é um item de `#ligacoes` (`de`, `para`, `sai`, `chega` e, quando preciso, `rotulo`, `tracejada`, `ambos`, `sai_em`, `chega_em` e `via`). Mantenha `<svg class="setas" id="setas" aria-hidden="true"></svg>` em sincronia com `<section class="sr-only" data-alternativa-ligacoes>` (`#lista-ligacoes li`).

### Conferência visual e publicação do HTML antigo

1. Envie o corpo enxuto na entrada padrão para `casa verificar figura` (ou `casa verificar figura --json`). O conferidor (`gabarito:conferir-diagramas`) avalia 1440 px e 390 px nos temas claro e escuro; saída 3 por ausência de navegador não libera a peça.
2. O conferidor recusa as treze falhas abaixo e avisa sem recusar quando duas setas se cruzam ou o último trecho fica curto demais para a ponta:
   1. texto cortado dentro da caixa, do cabeçalho, da nota ou do título;
   2. caixa sobre caixa, ou sobre título e nota;
   3. caixa fora da sua seção ou apontando seção inexistente;
   4. letra visível abaixo de 14 px;
   5. seta fora do ângulo reto, atravessando caixa ou texto, ou script que não conclui no prazo;
   6. duas setas correndo no mesmo trilho;
   7. rótulo longe da seta, riscado por ela ou sobre caixa, seta ou outro rótulo;
   8. contraste de texto abaixo de 4,5:1 ou não textual abaixo de 3:1 nos temas claro ou escuro;
   9. cor de estado ou semáforo em seção ou caixa;
   10. cor fora dos tokens, token não declarado ou divergente de `platafirma-ui/src/tokens.css`;
   11. dependência externa (`http://`, `https://`, `@import`, `<link>` ou `src=` de fora);
   12. rolagem horizontal a 1440 px, ou encolhimento sem rolagem a 390 px;
   13. ausência ou incompletude da alternativa acessível às ligações quando `svg.setas` leva `aria-hidden="true"`.
3. Publique o retoque sobre o endereço existente com `casa publicar --id <id> --formato html --titulo "<título>" --pergunta "<pergunta>" --frase-leitura "<frase>"`.
