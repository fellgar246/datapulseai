# Image for the Python services of the workspace.
#
#   docker build -f infra/docker/python/Dockerfile --build-arg PACKAGE=datapulse-simulator .
#
# PACKAGE names the workspace member to install (with its dependencies only). The
# service command is set by docker-compose.yml.

FROM ghcr.io/astral-sh/uv:0.9.9 AS uv

FROM python:3.12-slim

COPY --from=uv /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1

WORKDIR /app

ARG PACKAGE
RUN test -n "$PACKAGE" || (echo "set --build-arg PACKAGE=<workspace member>" && exit 1)

COPY . .
RUN uv sync --frozen --no-dev --no-editable --package "$PACKAGE"

USER nobody
