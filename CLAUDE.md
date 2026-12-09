# CLAUDE.md

Guidance for AI coding agents working on **bluesky-mcp**, a safe, Python-native MCP server for Bluesky (unofficial). `AGENTS.md` is a symlink to this file.

Code quality, safety and documentation matter as much as features.

## Commands

```bash
uv sync                                   # install (system python may be too old: always use uv)
uv run ruff check && uv run ruff format --check
uv run pyright                            # strict mode
uv run coverage run -m pytest && uv run coverage combine && uv run coverage report   # >= 85%
uv run pytest --run-live                  # also run live tests (needs a test account in env)
uv run --env-file .env bluesky-mcp        # run the server over stdio
uv run --env-file .env python -m evals.run --label NAME   # tool-selection eval (Claude API, costs money)
npx @modelcontextprotocol/inspector uv run --env-file .env bluesky-mcp
uv run python -m scripts.tool_docs        # regenerate README tool tables (a test checks them)
uv run python scripts/check_release.py v0.1.0   # all versions and registry markers agree
```

## Conventions

- Everything in the repo is in English: code, comments, docstrings, commits, docs.
- Conventional Commits.
- Every tool output is a pydantic model; every tool parameter is `Annotated[T, Field(...)]`.
- Tool names are `verb_noun` with a one-line description.
- Source files must stay ASCII-only for invisible characters: write `"\u200b"`, never the literal character (ruff PLE2515 enforces it).

## Stack

- Python 3.11+, managed by uv. `uv.lock` is committed.
- `mcp~=2.3` (official SDK), `pydantic` v2, `atproto==0.0.75`, `regex` (grapheme counting).
- Dev: ruff, pyright (strict), pytest, pytest-asyncio, coverage.

## MCP SDK 2.x: most tutorials online are outdated

- Import with `from mcp.server.mcpserver import MCPServer, Context`. The module `mcp.server.fastmcp` no longer exists. Do not use the standalone `fastmcp` package.
- Pass `MCPServer(name, instructions=...)` as a keyword argument (the second positional argument is `title`).
- `MCPServer.__init__` calls `logging.basicConfig`; configure our logging before constructing the server.
- Tools:
  - `@srv.tool(title=..., annotations=ToolAnnotations(...))`, with `from mcp.types import ToolAnnotations`;
  - type parameters with `Annotated[T, Field(...)]`;
  - return pydantic models (this produces `structuredContent` and `outputSchema`).
- For errors, `raise ToolError(...)` from `mcp.server.mcpserver.exceptions`.
- Register tools per mode with conditional registration or `add_tool`/`remove_tool`. The SDK has no tags.
- Elicitation:
  - use `Resolve(Elicit(...))`, never `ctx.elicit()` (it raises `NoBackChannelError` on protocol 2026-07-28);
  - always check `ctx.client_capabilities.elicitation` first, because without it the whole call fails;
  - accepted, declined and cancelled results arrive as separate classes; treat decline or cancel as "do nothing".
- Logging: use stdlib `logging` to stderr. `ctx.info`/`ctx.log` are deprecated. Never write to stdout in stdio mode.
- Tests:
  - use `from mcp import Client`, then `async with Client(srv, mode=...) as c`;
  - run protocol tests in both `mode="auto"` and `mode="legacy"`;
  - open the `Client` inside the test body, not in an async yield fixture: anyio cancel scopes must enter and exit in the same task.
- Tools that build their own text return `Annotated[CallToolResult, ResultModel]`: the SDK still publishes `outputSchema` and validates `structured_content`.
- Do not use `from __future__ import annotations` in tool modules: the SDK reads closure signatures at registration.
- When unsure, read the installed package source (`uv run python -c "import mcp, inspect; ..."`), not blog posts.

## atproto gotchas


- `send_post("plain string")` does not detect facets. Build them with `client_utils.TextBuilder`, or use `detect_facets` / `detect_mentions` and resolve mention handles to DIDs yourself. Offsets are in UTF-8 bytes.
- atproto does not count graphemes. Enforce 300 graphemes and 3000 bytes yourself.
- There is no bsky.app URL parser. Write one: `/profile/<handle|did>/post/<rkey>` → resolve → AT-URI.
- Log in once per process and rely on auto-refresh. createSession is limited to 30 per 5 minutes and 300 per day.
- Rate limiting: handle `RateLimitExceededError` and use `.reset_at` for backoff.

## Architecture rules

- Layout: `bluesky.py` (client layer, only atproto importer) → `models.py` (output models) → `tools/` (tools) → `render.py` (text output); `refs.py` and `params.py` normalize input; `untrusted.py` cleans and marks third-party text; `compose.py` counts graphemes and splits threads; `safety.py` holds the preview store, write budget and audit log.

- `src/bluesky_mcp/` layout. All atproto calls live behind a client interface (Protocol) in one module. Tools never import `atproto` directly. Unit tests use a fake client.
- Third-party text goes into explicitly marked untrusted fields, with zero-width and bidi control characters stripped.
- Config comes from `BLUESKY_*` env vars only (see README). Secrets are never tool arguments, never logged, and never written to disk.
- Enforce all write safety on the server side: modes, `preview_id` binding, write budget and audit log. Tool annotations are only hints to the client.
- Unit tests make no network calls. Live tests run only with `--run-live`.
- Write tools never trust the AppView index for the user's own posts right after a write: it lags a few seconds. Read own records from the repository (`get_own_post`).
- Elicitation resolvers run before the tool body and may run again on each round; keep them side-effect free and let the tool body re-check everything.
- Tool names, descriptions and parameter docs are tuned with the eval (`evals/`). Change them only with a before/after eval run; never tune them to the held-out (`split = "test"`) tasks.
- Before adding a dependency, ask the maintainer.
