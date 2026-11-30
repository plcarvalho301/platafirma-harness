# Imagem da borda das faces do cubo de controle. Um serviço, uma imagem, um processo.
#
# Python 3.12 (versão alvo da casa) com base e uv pinados por digest e instalação a partir da trava
# com hash (`borda/uv.lock`). Nada de front aqui: a tela de cada face é serviço próprio da
# platafirma-ui, e a borda não serve rota de tela.
FROM ghcr.io/astral-sh/uv:0.12.1@sha256:cf4eedcaa81655197f625739489effcbe71b61ceb1506f332c3facae5deceded AS uv
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

COPY --from=uv /uv /usr/local/bin/uv

WORKDIR /app

# Camada de dependência antes do código: mexer na borda não reinstala o uvicorn.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Arquivo nomeado, nunca `COPY . .`: módulo novo entra AQUI também, ou o processo morre em
# ModuleNotFoundError na subida.
COPY borda.py ./

ENV PATH="/app/.venv/bin:${PATH}"
EXPOSE 8000
# `0.0.0.0` é a interface do CONTÊINER; a garantia de loopback é o prefixo `127.0.0.1:` do compose.
CMD ["uvicorn", "borda:app", "--host", "0.0.0.0", "--port", "8000"]
