# Lia image: the home's conversational assistant (API for Home Assistant on port 8000).
# Multi-stage, non-root, pinned digests (the same bases as Tempo's image).
#   docker build -t lia:dev lia
# Secrets come from Docker secrets (/run/secrets/lia_*), never from build args or layers.

FROM ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d AS uv

FROM python:3.13-slim-bookworm@sha256:a5a7017efc5969e00ae2b91c8eb0631049a569652aa4ffc4501769049ae45c72 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-default-groups --no-install-project
COPY src ./src
RUN uv sync --locked --no-default-groups --no-editable

FROM python:3.13-slim-bookworm@sha256:a5a7017efc5969e00ae2b91c8eb0631049a569652aa4ffc4501769049ae45c72
RUN useradd --system --uid 10003 --no-create-home --shell /usr/sbin/nologin lia
# The volume of Lia's SQLite database, owned by the runtime user.
RUN mkdir -p /data && chown lia:lia /data
COPY --from=build --chown=root:root /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER lia
WORKDIR /tmp
EXPOSE 8000
CMD ["python", "-m", "lia"]
