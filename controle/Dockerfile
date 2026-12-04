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

# O motor de front da PlataFirma (Taipa: pf-ui.css, pf-ui.js, fontes e icones)
# vem do servico unico em /taipa/ (stack:taipa), roteado pela borda antes do
# portao. Esta imagem carrega apenas a aplicacao e estatico/tela.css.
RUN uv sync --frozen --no-dev

ENV PATH="/app/.venv/bin:${PATH}"
EXPOSE 8000
