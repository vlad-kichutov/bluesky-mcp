# syntax=docker/dockerfile:1
# bluesky-mcp over stdio:
#   docker run -i --rm -e BLUESKY_HANDLE -e BLUESKY_APP_PASSWORD ghcr.io/vlad-kichutov/bluesky-mcp
# Base images are pinned by digest (the tag is for reading); Dependabot updates both.

FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv

# --- build: resolve the locked dependencies into a virtualenv ------------------------
FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS build
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first: this layer is cached until uv.lock changes.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-default-groups --extra otel --no-install-project
COPY README.md LICENSE ./
COPY src ./src
RUN uv sync --locked --no-default-groups --extra otel --no-editable

# --- runtime: the virtualenv only, no uv, no build files, not root -------------------
FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
RUN apt-get update \
    && apt-get install -y --no-install-recommends tini \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
LABEL io.modelcontextprotocol.server.name="io.github.vlad-kichutov/bluesky-mcp" \
      org.opencontainers.image.title="bluesky-mcp" \
      org.opencontainers.image.description="Safe, Python-native MCP server for Bluesky (unofficial)" \
      org.opencontainers.image.source="https://github.com/vlad-kichutov/bluesky-mcp" \
      org.opencontainers.image.licenses="MIT"
USER 10001
# tini forwards signals and reaps zombies; the server speaks MCP on stdin/stdout.
ENTRYPOINT ["/usr/bin/tini", "--", "bluesky-mcp"]
