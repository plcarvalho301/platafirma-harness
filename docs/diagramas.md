# Diagramas

Toda figura viva do harness mora em `diagramas/`, na raiz, sem subpasta: recorte vai no nome do arquivo. A régua de contrato e traço está em `busca ler referencia:diagrama` e `busca ler referencia:figura` (nomes exatos do fichário, cores de `tokens.css` da Taipa, render gerado da fonte com o mesmo nome-base). O instrumento que otimiza e cruza diagramas mora em `tooling/diagramas/`, não em `diagramas/`.

## Nome e render

- Nome: `<assunto>[-<recorte>].<ext>`, em kebab-case, sem prefixo de repositório e sem data.
- Render leva o nome completo da fonte mais `.svg`: `<fonte>.mmd` rende `<fonte>.mmd.svg` e `<fonte>.d2` rende `<fonte>.d2.svg` (quando a fonte é HTML autônomo do modelo da skill de diagrama, o próprio HTML é a forma canônica).

Regenerar a partir de `diagramas/`:

```
d2 <fonte>.d2 <fonte>.d2.svg
npx -y @mermaid-js/mermaid-cli -i <fonte>.mmd -o <fonte>.mmd.svg
```

## Índice

Nenhum diagrama versionado em `diagramas/` no momento. Os diagramas fósseis (`topologia-camadas`, `topologia-estratos`, `posse-de-mensagem` e `motor-atos-sobre-trilho`) foram retirados porque descreviam arquitetura não servida.
