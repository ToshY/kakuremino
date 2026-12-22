# uv's only version pin (Dependabot bumps it).
FROM ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 AS uv

# Builder and prod share this base, so /opt/venv links to the interpreter prod runs.
FROM gcr.io/distroless/python3-debian13:nonroot@sha256:ea9e345788506e3b546f48ac256f461ab4c98bd08360878ae27fb1ec500304f0 AS runtime

FROM runtime AS builder

COPY --from=uv /uv /uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/bin/python3.13 \
    UV_PROJECT_ENVIRONMENT=/opt/venv

# Root only to build /opt/venv; prod runs as nobody.
# hadolint ignore=DL3002
USER root
WORKDIR /build

# Exec form: distroless has no shell. The "build" group adds the locked build backend for the
# offline sync below, which removes it again.
COPY pyproject.toml uv.lock ./
RUN ["/uv", "sync", "--locked", "--no-dev", "--group", "build", "--no-install-project"]

COPY README.md LICENSE ./
COPY kakuremino ./kakuremino
# Offline, with the locked build backend: nothing unpinned gets in.
RUN --network=none ["/uv", "sync", "--locked", "--no-dev", "--no-editable", "--no-build-isolation", "--offline"]

# Pinned by digest so CI results change only with the repo (Dependabot bumps it).
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS dev

COPY --from=uv /uv /usr/local/bin/uv

# The source is mounted at /app, so the project isn't installed. UV_CACHE_DIR: writable for the
# non-root user running `uv lock`.
ENV PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_CACHE_DIR=/tmp/uv-cache \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

COPY pyproject.toml uv.lock ./

RUN uv sync --locked --no-install-project --no-cache

EXPOSE 8000

# Last, so a build without --target produces it.
FROM runtime AS prod

LABEL org.opencontainers.image.title="kakuremino" \
      org.opencontainers.image.description="Self-hosted anti-bot proxy for scrapers." \
      org.opencontainers.image.source="https://github.com/ToshY/kakuremino" \
      maintainer="ToshY (github.com/ToshY)"

ENV PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv

# nobody: the docs give this UID for ca_dir permissions.
USER 65534:65534

# 8080: the forward proxy, when enabled.
EXPOSE 8000 8080

ENTRYPOINT ["/opt/venv/bin/kakuremino"]
CMD ["serve"]
