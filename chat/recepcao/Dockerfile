FROM ghcr.io/astral-sh/uv:0.12.1@sha256:cf4eedcaa81655197f625739489effcbe71b61ceb1506f332c3facae5deceded AS uv
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

COPY --from=uv /uv /usr/local/bin/uv

RUN useradd -u 10001 -m -s /bin/bash recepcao

# O contexto de build e chat/, e nao chat/recepcao/, por causa de comum/: `journal.py`
# e a fronteira com o worker do host e nao pode ter duas copias (esquema com duas
# verdades e corrida esperando data), e `cadeiras.py` e o modulo de costura de
# claudinho-TI, que traduz slug do org, sufixo do harness e MXID — importado, nunca
# reimplementado (comentario 311 do card 458). O COPY do diretorio leva os dois.
WORKDIR /opt/chat

# Corpo da recepcao — o lado Matrix do giro. mautrix-python e a lib escolhida (decisao
# 7): tem caminho de cripto vivo, que e a condicao do arquiteto para nao fechar a porta
# do E2EE de v1. Versao pinada em recepcao/pyproject.toml e travada com hash em
# recepcao/uv.lock (Markdown entra no card 458, criterio 4).
COPY recepcao/pyproject.toml recepcao/uv.lock /opt/chat/
RUN uv sync --frozen --no-dev --no-install-project

COPY --chown=recepcao:recepcao comum/ /opt/chat/comum/
COPY --chown=recepcao:recepcao recepcao/recepcao.py recepcao/formata.py recepcao/anexo.py \
     recepcao/rotacao.py recepcao/comandos.py /opt/chat/

ENV PATH="/opt/chat/.venv/bin:${PATH}"
USER recepcao
EXPOSE 8080
ENTRYPOINT ["python", "-u", "/opt/chat/recepcao.py"]
