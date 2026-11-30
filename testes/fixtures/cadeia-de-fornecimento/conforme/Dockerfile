FROM python:3.12-slim@sha256:1111111111111111111111111111111111111111111111111111111111111111 AS base
COPY --from=ghcr.io/astral-sh/uv:0.12.1@sha256:2222222222222222222222222222222222222222222222222222222222222222 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
FROM base AS final
CMD ["python", "-V"]
