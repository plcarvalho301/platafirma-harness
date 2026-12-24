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
- **Nomes do fichário e clareza visual.** Consulte no fichário as peças do recorte e use nas caixas os nomes exatos das fichas. Disponha a leitura da esquerda para a direita (de quem pede para quem entrega), prefira setas em ângulo reto (`edgeStyle=orthogonalEdgeStyle;html=1;`), use duas pontas apenas quando o dado anda nos dois sentidos e reserve o tracejado para o que corre fora do caminho principal.
- **Formas e estilo coerentes.** Em desenho existente, siga o estilo visual das caixas que já estão no arquivo. Em desenho novo, use retângulo arredondado (`rounded=1;whiteSpace=wrap;html=1;`) para peça, serviço ou passo, cilindro (`shape=cylinder3;whiteSpace=wrap;html=1;boundedLbl=1;`) para persistência, losango (`rhombus;whiteSpace=wrap;html=1;`) para decisão e pílula (`rounded=1;arcSize=50;whiteSpace=wrap;html=1;`) apenas para início e fim de fluxo.
- **Limite e higiene do arquivo.** A entrada tem teto de 1.048.576 bytes (1 MiB) e não leva declaração `<!DOCTYPE` nem recurso externo.
- **Seção, nota e rodapé.** Para agrupar caixas, use um contêiner (`swimlane;html=1;whiteSpace=wrap;startSize=60;collapsible=0;`) e escreva o identificador dele no `parent` de cada caixa de dentro, com `x` e `y` contados a partir do canto do contêiner, porque assim a seção anda inteira quando o dono a arrasta. Nota e rodapé são texto sem borda (`text;html=1;whiteSpace=wrap;`).

## Como continuar um desenho existente

1. **Ler a última versão.** Rode `busca ler desenho:<id>` e guarde o número inteiro em `versao`, o campo `formato` e o XML em `conteudo`. O desenho `desenho:01a2a8e5-436d-7e13-a3cb-d3007d6a698b` traz um exemplo real do que o comando devolve.
2. **Enviar só as células que mudam.** Em desenho `drawio` de uma página, envie na entrada padrão apenas os elementos `mxCell`, `object` ou `UserObject` afetados, cada um com `id`:
   - Célula com `id` já presente no desenho é mesclada sobre a gravada: atributo e subelemento de `mxGeometry` omitidos ficam como estavam. Para trocar só o rótulo ou o estilo sem mover a caixa, omita `mxGeometry`.
   - Célula com `id` novo entra no desenho; se omitir `parent`, entra na camada padrão. Para caixa nova, escolha `x`, `y`, `width` e `height` em espaço livre perto das caixas ligadas, sem sobrepor nenhuma caixa existente.
   - Para remover caixa ou seta, passe `--tirar <id>` (repetível). O comando remove a célula, tudo o que está dentro dela (`parent`) e todas as setas presas a ela (`source` ou `target`). Quando a mudança for só remover, envie a entrada padrão vazia com `--tirar`.
   - Em desenho com mais de uma página ou ainda em HTML, células soltas e `--tirar` são recusados: envie o `<mxfile>` inteiro preservando o que não mudou.
3. **Salvar sobre a versão aberta.** Envie as células (ou o `<mxfile>` inteiro, ou a imagem `<svg>` do draw.io) na entrada padrão para `casa publicar --id <id> --formato drawio --versao <n> [--tirar <id>]... [--titulo "<título>"] [--pergunta "<pergunta>"] [--frase-leitura "<frase>"]`:
   - Ao mandar células soltas ou `<mxfile>`, `--titulo`, `--pergunta` e `--frase-leitura` omitidos ficam iguais aos gravados. Ao mandar `<svg>`, informe os campos que deseja manter.
   - Confira o recibo devolvido: ele mostra o endereço permanente, a nova versão, o que entrou, o que saiu, o que mudou de lugar e qualquer `aviso: a seta <id> tem ponta sem caixa`.
   - Se `mudaram de lugar` listar uma caixa que o dono não pediu para mover, ou se houver aviso de seta com ponta sem caixa, corrija numa nova versão antes de entregar.
4. **Olhar a imagem e corrigir cruzamentos.** Rode `busca ler desenho:<id>!imagem`. O comando devolve o SVG redesenhado pelo editor, com cada caixa em `<g data-cell-id="<id>">` e o caminho traçado de cada seta em `<path d="...">`.
   - O SVG vem numa linha só e, em desenho com muitas caixas, passa do que a tela mostra. Leia-o em partes, com `--offset <bytes> --max-bytes 25000`, até o fim. Desenho ainda em HTML não tem `!imagem`: ela nasce na primeira gravação em `drawio`.
   - Confira o texto pelos `<tspan>` de cada caixa, que trazem as linhas já quebradas e a altura (`y`) de cada uma: todas devem cair dentro da caixa.
   - Compare os segmentos de cada `<path>` com a área das caixas no próprio SVG (as coordenadas do SVG partem da origem do `viewBox`) para confirmar que nenhuma seta atravessa caixa que não é sua origem nem seu destino, e que nenhuma caixa nova cobre outra caixa ou rótulo.
   - Quando uma seta cruzar caixa, salve nova versão (sobre a `--versao` devolvida no passo 3) desviando o trajeto com pontos intermediários em coordenadas do `<mxfile>` (`<Array as="points"><mxPoint x="..." y="..."/></Array>` dentro de `<mxGeometry relative="1" as="geometry">`), ajustando os pontos de saída ou entrada (`exitX`, `exitY`, `entryX`, `entryY` no `style`) ou movendo apenas a caixa nova, sem mover caixas do dono.
5. **Entregar ao dono.** Responda com a pergunta, a frase de leitura e o endereço permanente `https://casa.platafirma.org/figuras/<id>` em bloco de código. Nunca despeje XML nem SVG cru na conversa.

Exemplo de entrada com células soltas para acrescentar uma caixa e ligá-la a uma caixa existente:

```xml
<mxCell id="cadeira" value="Cadeira da casa" style="rounded=1;whiteSpace=wrap;html=1;" vertex="1">
  <mxGeometry x="20" y="190" width="160" height="60" as="geometry"/>
</mxCell>
<mxCell id="l3" value="só o que muda" style="edgeStyle=orthogonalEdgeStyle;html=1;" edge="1" source="cadeira" target="olaria">
  <mxGeometry relative="1" as="geometry"/>
</mxCell>
```

## Como criar um diagrama novo

1. **Firmar o recorte.** Escreva numa frase a pergunta que o desenho responde, com as palavras de quem pediu. Consulte no fichário as fichas e ligações do recorte e use nas caixas os nomes exatos das fichas.
2. **Montar o `<mxfile>` inteiro.** Escreva o documento com `<mxfile host="casa.platafirma.org">`, uma página `<diagram id="p1" name="...">`, `<mxGraphModel>`, `<root>` e as duas células estruturais (`<mxCell id="0"/>` e `<mxCell id="1" parent="0"/>`). Escolha posições em grade de 10 px, com corredores livres para as setas e folga para os rótulos. Toda seta leva `source` e `target` com os identificadores das caixas.
3. **Publicar fora do Git.** Envie o `<mxfile>` inteiro (ou o `<svg>` exportado pelo draw.io) na entrada padrão:
   - Figura datada: `casa publicar --tipo figura --formato drawio --titulo "<título>" --pergunta "<pergunta>" --frase-leitura "<frase>"` (com `--ficha figura:<slug>` quando houver ficha canônica).
   - Diagrama vivo: `casa publicar --tipo diagrama --formato drawio --titulo "<título>" --pergunta "<pergunta>" --frase-leitura "<frase>"` (com `--ficha diagrama:<slug>` quando houver ficha canônica).
   - Nunca grave HTML, XML nem SVG do desenho no repositório Git de `platafirma-casa` nem abra card-depósito. Na ficha ou no documento Markdown da casa ficam apenas o recorte, as ligações e o endereço permanente.
4. **Conferir a imagem e entregar.** Confira o recibo (sem aviso de seta solta), rode `busca ler desenho:<id>!imagem` e corrija qualquer seta que cruze caixa salvando nova versão sobre `--id` e `--versao` devolvidos. Entregue ao dono a pergunta, a frase de leitura e o endereço permanente em bloco de código.

Estrutura mínima de um `<mxfile>` novo:

```xml
<mxfile host="casa.platafirma.org">
  <diagram id="p1" name="Fluxo">
    <mxGraphModel dx="1164" dy="646" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" page="1" pageScale="1" pageWidth="800" pageHeight="400" math="0" shadow="0">
      <root>
        <mxCell id="0"/>
        <mxCell id="1" parent="0"/>
        <mxCell id="a" value="Origem" style="rounded=1;whiteSpace=wrap;html=1;" vertex="1" parent="1">
          <mxGeometry x="20" y="40" width="160" height="60" as="geometry"/>
        </mxCell>
        <mxCell id="b" value="Destino" style="rounded=1;whiteSpace=wrap;html=1;" vertex="1" parent="1">
          <mxGeometry x="300" y="40" width="160" height="60" as="geometry"/>
        </mxCell>
        <mxCell id="s1" value="chamada" style="edgeStyle=orthogonalEdgeStyle;html=1;" edge="1" parent="1" source="a" target="b">
          <mxGeometry relative="1" as="geometry"/>
        </mxCell>
      </root>
    </mxGraphModel>
  </diagram>
</mxfile>
```

## Recusas de casa publicar e como agir

| Recusa | Causa | O que fazer |
|---|---|---|
| `versao-divergente` (saída 2) | O desenho mudou depois da leitura (o dono ou outro turno salvou nova versão). | Releia `busca ler desenho:<id>`. Se repetia após queda de resposta, confira se a mudança já entrou; senão, refaça a mudança sobre a versão atual. |
| `versao-ausente` (saída 2) | Faltou `--versao <n>` ao salvar em `drawio` sobre `--id` existente. | Leia `busca ler desenho:<id>` e repita com o número inteiro em `versao`. |
| `chave-invalida` (saída 2) | Entrada ou opção fora do contrato, com o motivo na resposta (desenho inexistente, XML inválido ou com `<!DOCTYPE`, `--tirar` inválido ou fora de células soltas, célula solta sem `--id`, em HTML ou em várias páginas, ou célula sem `id`). | Corrija o ponto indicado no motivo e repita. |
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
