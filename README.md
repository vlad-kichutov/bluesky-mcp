# bluesky-mcp

**Safe, Python-native MCP server for Bluesky (unofficial).**

[![CI](https://github.com/vlad-kichutov/bluesky-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/vlad-kichutov/bluesky-mcp/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

> **Status: pre-alpha.** Read and write tools work; packaging and release are in progress.
> This is an unofficial project and is not affiliated with Bluesky Social PBC.

## Why

- **Python-native.** Install and run with `uvx bluesky-mcp` (once published to PyPI).
- **Safe writes by design.** Read-only by default. Writes go through *preview → commit*:
  the model can only publish exactly what was previewed.
- **Prompt-injection aware.** Content written by other people comes back in clearly
  marked untrusted fields, with invisible control characters removed.

## Tools

### Read (every mode)

| Tool | What it does |
|---|---|
| `get_notifications` | Your notifications (mentions, replies, quotes, follows, likes, reposts); filters by time, type, unread. Never marks them read. |
| `find_unanswered_mentions` | Mentions, replies and quotes of you that you have not replied to yet. |
| `get_timeline` | Your home timeline, optionally since a time (`24h`, `7d` or ISO 8601). |
| `search_posts` | Search posts with author, language, date range, link-domain filters; sort by latest or top. |
| `get_thread` | A whole thread from a bsky.app URL or AT-URI: parents and a depth-limited reply tree. |
| `get_profile` | Profile, follow status in both directions and recent posts. Accepts handle, DID or URL. |

### Write (`BLUESKY_MODE=write` or `full`)

| Tool | Mode | What it does |
|---|---|---|
| `prepare_post` | write | Builds a post, thread, reply or quote and returns a preview with a `preview_id`. Publishes nothing. Detects links, @mentions and #hashtags, counts graphemes, splits text over 300 characters into a thread. |
| `publish_post` | write | Publishes exactly what `prepare_post` previewed, by its one-time `preview_id`. |
| `like_post` / `follow_user` | write | Like a post, follow an account. Idempotent. |
| `unlike_post` / `unfollow_user` | full | Undo a like or a follow. |
| `delete_post` | full | Delete one of **your own** posts. |

How writes are kept safe (details in [SECURITY.md](SECURITY.md)):

- **Preview → commit.** A post can only be published from a `preview_id`, which is the
  SHA-256 of exactly what will be written, valid once and for 10 minutes.
- **Confirmation.** Where the client supports MCP elicitation, the server itself asks the
  user before publishing and before every destructive action, showing the exact text or
  target. `BLUESKY_REQUIRE_CONFIRMATION=true` asks before every write and refuses writes
  in clients that cannot ask.
- **Budget.** At most `BLUESKY_WRITE_BUDGET_PER_HOUR` records per hour (a thread of five
  posts is five).
- **Audit log.** Every write attempt is logged; set `BLUESKY_AUDIT_LOG` to also keep a
  JSONL file (mode 0600, no post text).

### Prompts

| Prompt | Mode | What it does |
|---|---|---|
| `daily_digest(since="24h")` | all | Summarizes notifications and the timeline for a period. |
| `reply_to_mentions(since="24h")` | write, full | Finds unanswered mentions, drafts replies and publishes the ones you approve, one preview at a time. |

Every tool returns compact text for the model plus `structuredContent` with an output schema.
Third-party text (posts, names, bios, alt text, link cards) is cleaned of invisible characters
and wrapped as untrusted: `<untrusted>…</untrusted>` in text, `{"untrusted": "…"}` in JSON.

## Configuration

All configuration comes from environment variables. Secrets are never tool arguments.

| Variable | Required | Default | Description |
|---|---|---|---|
| `BLUESKY_HANDLE` | yes | | Your handle, e.g. `alice.bsky.social` |
| `BLUESKY_APP_PASSWORD` | yes | | An [app password](https://bsky.app/settings/app-passwords) (`xxxx-xxxx-xxxx-xxxx`). The server refuses to start with anything else. |
| `BLUESKY_MODE` | no | `read_only` | `read_only`, `write` or `full`. Tools outside the mode are not registered. |
| `BLUESKY_WRITE_BUDGET_PER_HOUR` | no | `30` | Maximum records written per hour (each post of a thread counts). `0` disables writes. |
| `BLUESKY_REQUIRE_CONFIRMATION` | no | `false` | Ask the user before every write; refuse writes if the client cannot ask (no elicitation support). |
| `BLUESKY_AUDIT_LOG` | no | | Path to a JSONL audit log of write attempts. Unset: audit entries go to the stderr log only. |
| `BLUESKY_LOG_LEVEL` | no | `INFO` | Logs are JSON lines on stderr. |

## Tool-selection eval

40 tasks check that Claude picks the right tool with the right arguments; 10 of
them are held out and never used to tune descriptions. Method and how to run it:
[evals/README.md](evals/README.md).

Results from 2026-12-09. Tool choice was already at 100% with the first
descriptions, so the "after" run targeted cost: publishing compact input schemas
(no auto-generated titles or `anyOf: [..., null]` wrappers) cut the tokens every
request pays by 20% with the same accuracy. The only argument miss: asked for the
"top 10 posts", models fetch 20-50 to rank them instead of passing `limit=10`.

<!-- eval:start -->
| Run | Model | Tool choice (held-out) | Tool choice (all) | Arguments (all) | Tool definitions |
|---|---|---|---|---|---|
| baseline | claude-sonnet-5-5 | 100% | 100% | 98% | 4,391 tokens |
| baseline | claude-haiku-5-5 | 100% | 100% | 98% | 4,391 tokens |
| compact-schemas | claude-sonnet-5-5 | 100% | 100% | 98% | 3,529 tokens |
| compact-schemas | claude-haiku-5-5 | 100% | 100% | 98% | 3,529 tokens |

120 trials per run (40 tasks x 3); held-out = 10 tasks never used to tune descriptions. Arguments counts a trial only if the tool is also right.
<!-- eval:end -->

## Tracing (optional)

Install the `otel` extra and point the standard OpenTelemetry variables at an
OTLP/HTTP collector:

```bash
uvx 'bluesky-mcp[otel]'   # with OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318
```

Every MCP request becomes a span (with OTel GenAI attributes such as
`gen_ai.tool.name`), and every Bluesky API call a child span with its attempts,
rate-limit waits and error type. Spans never contain post text, handles or
secrets. `OTEL_SERVICE_NAME` and `OTEL_RESOURCE_ATTRIBUTES` work as usual;
`OTEL_SDK_DISABLED=true` turns tracing off. For a quick local look,
[otel-tui](https://github.com/ymtdzzz/otel-tui) (`brew install otel-tui`)
listens on port 4318.

## Development

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env   # then fill in a test account
uv run --env-file .env bluesky-mcp
```

Checks:

```bash
uv run ruff check && uv run ruff format --check && uv run pyright
uv run coverage run -m pytest && uv run coverage combine && uv run coverage report
```

Inspect the server with the [MCP Inspector](https://github.com/modelcontextprotocol/inspector):

```bash
npx @modelcontextprotocol/inspector uv run --env-file .env bluesky-mcp
```

## License

[MIT](LICENSE)
