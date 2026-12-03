# Imagem única, dois serviços (agregador e tela) no mesmo compose — ver
# compose.yaml pro comando de cada um. Python 3.12 (decidido pelo card),
# venv por uv.
FROM ghcr.io/astral-sh/uv:0.12.1@sha256:cf4eedcaa81655197f625739489effcbe71b61ceb1506f332c3facae5deceded AS uv
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

RUN apt-get update && apt-get install -y --no-install-recommends \
      git \
      && rm -rf /var/lib/apt/lists/*
# git: monta-sessao/conferir chamam `git` de verdade.
#
# docker CLI NAO vem por apt: o docker.io do slim nao deixou binario nenhum e o
# build passou em silencio. Vem por bind mount do CLI do host (compose.yaml),
# junto com o socket — mesma versao que o daemon, por construcao.
#
# Os verbos da release tem shebang /opt/platafirma/current/venv/harness/bin/python
# (venv construido do lockfile na promocao, montado somente-leitura pelo compose),
# cujo interpretador e symlink para /usr/bin/python3. A imagem oficial instala em /usr/local/bin,
# entao sem este link todo verbo Python morre com "No such file or directory" —
# erro que aponta para o interpretador, nao para o script, e custa caro de ler.
RUN ln -sf /usr/local/bin/python3 /usr/bin/python3

COPY --from=uv /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY harness_controle ./harness_controle

# --- front da PlataFirma: copia em tempo de build de imagem ------------------
#
# O front entra na imagem em tempo de build, sem depender de bind mount do host
# nem de resolucao em runtime, deixando explicita a versao servida pela tela.
#
# Agora o front vem do release platafirma/ui, por COPY --from com tag semantica
# e digest @sha256: literais (sem ARG intermediario), e a imagem passa a ser
# autossuficiente: sem o mount do host a tela continua servindo CSS, JS, fontes
# e icones. pf-ui.css e pf-ui.js carregam fontes e icones por caminho relativo
# (./fontes/... e ./icones/...) — por isso ambos ficam irmaos do CSS.
#
# Mora dentro do pacote (harness_controle/estatico/pf-ui) de proposito: o
# modulo o encontra por __file__, sem variavel de ambiente e sem caminho
# absoluto, do mesmo jeito que ja encontra estatico/tela.css.
COPY --from=platafirma/ui:0.25.4@sha256:63a788d45671ebc11f5eefb28463625a6715de640cf60dc5df659c2a30c2bd9b /usr/share/nginx/html/pf-ui.js   ./harness_controle/estatico/pf-ui/
COPY --from=platafirma/ui:0.25.4@sha256:63a788d45671ebc11f5eefb28463625a6715de640cf60dc5df659c2a30c2bd9b /usr/share/nginx/html/pf-ui.css  ./harness_controle/estatico/pf-ui/
COPY --from=platafirma/ui:0.25.4@sha256:63a788d45671ebc11f5eefb28463625a6715de640cf60dc5df659c2a30c2bd9b /usr/share/nginx/html/fontes     ./harness_controle/estatico/pf-ui/fontes
COPY --from=platafirma/ui:0.25.4@sha256:63a788d45671ebc11f5eefb28463625a6715de640cf60dc5df659c2a30c2bd9b /usr/share/nginx/html/icones     ./harness_controle/estatico/pf-ui/icones
COPY --from=platafirma/ui:0.25.4@sha256:63a788d45671ebc11f5eefb28463625a6715de640cf60dc5df659c2a30c2bd9b /usr/share/nginx/html/versao.txt ./harness_controle/estatico/pf-ui/

# O derivado grava a versao. Mesma forma do carimbo da casa
# (platafirma-conhecimento/wiki/montar-wiki): origem, sha256, em. O sha256 e um
# manifesto ordenado de todos os ativos copiados (pf-ui.js, pf-ui.css,
# versao.txt, fontes e icones). Editar o copiado e erro; o proximo build
# sobrescreve sem avisar. Vai servido pela rota /estatico/pf-ui/origem.txt, para
# auditar de fora sem abrir a imagem.
RUN set -eu; cd harness_controle/estatico/pf-ui; \
    arquivos=$(find pf-ui.js pf-ui.css versao.txt fontes icones -type f); \
    test -n "$arquivos"; \
    manifesto=$(printf '%s\n' "$arquivos" | LC_ALL=C sort | xargs sha256sum | sha256sum | cut -d' ' -f1); \
    { \
      echo "origem: platafirma/ui:0.25.4@sha256:63a788d45671ebc11f5eefb28463625a6715de640cf60dc5df659c2a30c2bd9b"; \
      echo "sha256: ${manifesto}"; \
      echo "em: $(date -Iseconds)"; \
    } > origem.txt

RUN uv sync --frozen --no-dev

ENV PATH="/app/.venv/bin:${PATH}"
EXPOSE 8000
