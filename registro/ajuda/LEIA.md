# Artefatos compilados de ajuda (`registro/ajuda/`)

Os arquivos YAML deste diretório (`<verbo>.yaml` e `mapa.yaml`) são **gerados na promoção da release** por `lib/ajuda/gerar.py` a partir de três fontes:

1. **Fichário da Olaria**: fichas das classes `verbo`, `ato` e `gatilho` (ligações `aceita` e `alcanca`, frase de ação e objeto e procedência de fornada).
2. **Registro operacional do atendente no repositório**: `registro/verbos/<verbo>.yaml`, `registro/atos.yaml` e `registro/porta.yaml`, validados contra `registro/esquemas/atendente.schema.json` e contra o executável `bin/<verbo>`.
3. **Registro dos baldes**: `registros/baldes/*.yaml` em platafirma-core, de onde saem os campos que cada balde aceita. Sem ele, ou com um arquivo que não se lê, a compilação avisa e segue, e o balde fica só com a ajuda geral.

Os campos de uma classe não entram aqui: `lib/ajuda/classes.py` os lê do catálogo pelo leitor único quando alguém pede `casa --help <classe>`.

## Regras

- Nenhum artefato compilado (`*.yaml`) é editado à mão nem versionado no Git: eles existem apenas na árvore materializada de `/opt/platafirma/platafirma-harness/<sha>/registro/ajuda/` (somente-leitura).
- Na bancada antes da compilação, `lib/ajuda/servir.py` monta a ajuda do verbo e a do ato diretamente das fontes locais sem tocar rede nem banco, emitindo aviso de uma linha na saída de erro.
- Estouro de teto (`4096` bytes no verbo, `2048` bytes no ato) ou divergência contra o executável bloqueia a promoção com saída `4` e mantém `current` intacto.
