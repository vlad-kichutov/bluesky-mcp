# bluesky-mcp

**Safe, Python-native MCP server for Bluesky (unofficial).**

[![CI](https://github.com/vlad-kichutov/bluesky-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/vlad-kichutov/bluesky-mcp/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

> **Status: alpha (0.1.0).** All tools work and are tested against the live network;
> the API may still change before 1.0. This is an unofficial project and is not
> affiliated with Bluesky Social PBC.

<!-- mcp-name: io.github.vlad-kichutov/bluesky-mcp -->

<!-- demo: a GIF of a reply-to-mentions session with the confirmation dialog goes here -->

## Why

- **Python-native.** Run it with `uvx bluesky-mcp`, or as a Docker image.
- **Safe writes by design.** Read-only by default. Writes go through *preview → commit*:
  the model can only publish exactly what was previewed.
- **Prompt-injection aware.** Content written by other people comes back in clearly
  marked untrusted fields, with invisible control characters removed.

## Quick start

1. Create an [app password](https://bsky.app/settings/app-passwords) for the account.
   Never give the server your main password: it refuses to start with one.
2. Add the server to your client. It starts read-only; set `BLUESKY_MODE` to `write`
   or `full` to allow writes (see [Tools](#tools)).

**Claude Code:**

```bash
claude mcp add bluesky -e BLUESKY_HANDLE=alice.bsky.social -e BLUESKY_APP_PASSWORD=xxxx-xxxx-xxxx-xxxx -- uvx bluesky-mcp
```

**Claude Desktop** (`claude_desktop_config.json`) and **Cursor** (`~/.cursor/mcp.json`)
use the same block:

```json
{
  "mcpServers": {
    "bluesky": {
      "command": "uvx",
      "args": ["bluesky-mcp"],
      "env": {
        "BLUESKY_HANDLE": "alice.bsky.social",
        "BLUESKY_APP_PASSWORD": "xxxx-xxxx-xxxx-xxxx",
        "BLUESKY_MODE": "read_only"
      }
    }
  }
}
```

**Docker** (non-root, amd64 and arm64): use `"command": "docker"` with
`"args": ["run", "-i", "--rm", "-e", "BLUESKY_HANDLE", "-e", "BLUESKY_APP_PASSWORD", "-e", "BLUESKY_MODE", "ghcr.io/vlad-kichutov/bluesky-mcp"]`
and the same `env` block.

Then ask, for example: *"What did I miss on Bluesky today?"*, *"Which mentions have I
not answered this week?"*, *"Draft a thread about our release and show it to me."*

**No account?** Leave out `BLUESKY_HANDLE` and `BLUESKY_APP_PASSWORD` to try it in
public mode: read-only, public data only (profiles, threads, followers, feeds, lists,
trending topics), straight from Bluesky's public AppView:

```bash
claude mcp add bluesky -e BLUESKY_TOOLSETS=all -- uvx bluesky-mcp
```

Notifications, your timeline, post search (Bluesky serves it only to signed-in
accounts) and your own stats need an account; in public mode those tools do not exist.

## Tools

Two settings decide which tools exist; a tool outside them is not registered at all,
so the model never sees it:

- **Mode** (`BLUESKY_MODE`): `read_only` (default) < `write` < `full`.
- **Toolsets** (`BLUESKY_TOOLSETS`): `core` is always on. Turn on more groups only when
  you need them, because every tool definition costs tokens on every request.
  `dm` (direct messages) is never turned on by `all`; name it to get it. It needs an
  app password created with "Allow access to your direct messages" turned on, and
  `send_message` works only in clients that can ask the user to confirm.

The tables are generated from the server (`uv run python -m scripts.tool_docs`).

<!-- tools:start -->
| Tool | Toolset | Lowest mode | Kind | What it does |
|---|---|---|---|---|
| `get_notifications` | `core` | `read_only` | read | List your notifications (mentions, replies, quotes, follows, likes, reposts), newest first. Does not mark them read. |
| `find_unanswered_mentions` | `core` | `read_only` | read | Find mentions, replies and quotes of you that you have not replied to yet. |
| `get_timeline` | `core` | `read_only` | read | Read your home timeline (posts and reposts from accounts you follow), newest first. |
| `search_posts` | `core` | `read_only` | read | Search public posts by text, with optional author, language, date and link-domain filters. |
| `get_thread` | `core` | `read_only` | read | Read a whole thread: the post, its parent chain and replies, as a compact tree. |
| `get_profile` | `core` | `read_only` | read | Get an account's profile, follow status in both directions and recent posts. |
| `catch_up` | `core` | `read_only` | read | Summarize what you missed: mentions to answer, new followers, reactions, top posts. |
| `prepare_post` | `core` | `write` | read | Prepare a post, thread, reply or quote and return a preview to show the user; publishes nothing. |
| `publish_post` | `core` | `write` | write | Publish exactly what prepare_post previewed, by its preview_id; asks the user to confirm where supported. |
| `like_post` | `core` | `write` | write | Like a post; does nothing if you already liked it. |
| `follow_user` | `core` | `write` | write | Follow an account; does nothing if you already follow it. |
| `unlike_post` | `core` | `full` | destructive | Remove your like from a post; does nothing if you have not liked it. |
| `unfollow_user` | `core` | `full` | destructive | Unfollow an account; does nothing if you do not follow it. |
| `delete_post` | `core` | `full` | destructive | Delete one of your own posts permanently; does nothing if it is already gone. |
| `get_followers` | `social` | `read_only` | read | List an account's followers, the accounts it follows, or followers you know. |
| `get_post_engagement` | `social` | `read_only` | read | List who liked or reposted a post, or the posts that quote it. |
| `search_users` | `social` | `read_only` | read | Search accounts by name, handle or bio. |
| `get_suggested_users` | `social` | `read_only` | read | Suggest accounts to follow, for you or similar to a given account. |
| `repost_post` | `social` | `write` | write | Repost a post to your followers; does nothing if you already reposted it. |
| `mute_user` | `social` | `write` | write | Mute an account: hide its posts from your feeds; it is not told. |
| `unmute_user` | `social` | `write` | write | Unmute an account; does nothing if it is not muted. |
| `mark_notifications_read` | `social` | `write` | write | Mark all your notifications as read, as opening them in the app does. |
| `unrepost_post` | `social` | `full` | destructive | Remove your repost of a post; does nothing if you have not reposted it. |
| `block_user` | `social` | `full` | destructive | Block an account (public): no replies, mentions or follows from it. |
| `unblock_user` | `social` | `full` | destructive | Unblock an account; does nothing if you have not blocked it. |
| `get_feed` | `feeds` | `read_only` | read | Read the posts of a custom feed, such as Discover or a topic feed. |
| `search_feeds` | `feeds` | `read_only` | read | Find custom feeds by topic; without a query, list popular feeds. |
| `get_saved_feeds` | `feeds` | `read_only` | read | List the custom feeds you saved or pinned in Bluesky. |
| `get_trending_topics` | `feeds` | `read_only` | read | List the topics trending on Bluesky right now. |
| `get_bookmarks` | `feeds` | `read_only` | read | List the posts you bookmarked (saved), newest first. |
| `bookmark_post` | `feeds` | `write` | write | Bookmark (save) a post privately; does nothing if it is already bookmarked. |
| `unbookmark_post` | `feeds` | `write` | write | Remove a post from your bookmarks; does nothing if it is not bookmarked. |
| `get_lists` | `lists` | `read_only` | read | List the lists of accounts that someone made (yours by default). |
| `get_list` | `lists` | `read_only` | read | Read a list of accounts: its name, purpose and members. |
| `get_starter_pack` | `lists` | `read_only` | read | Read a starter pack: the accounts and feeds it recommends. |
| `create_list` | `lists` | `write` | write | Create a public list of accounts; does nothing if you have one with this name. |
| `add_to_list` | `lists` | `write` | write | Add an account to one of your lists; does nothing if it is already there. |
| `remove_from_list` | `lists` | `full` | destructive | Remove an account from one of your lists; does nothing if it is not there. |
| `delete_list` | `lists` | `full` | destructive | Delete one of your lists permanently; does nothing if it is already gone. |
| `get_my_stats` | `analytics` | `read_only` | read | Summarize your posting and its engagement: totals, top posts, best hours. |
| `get_post_stats` | `analytics` | `read_only` | read | Show a post's likes, reposts, replies and quotes, and how it compares. |
| `list_conversations` | `dm` | `read_only` | read | List your direct-message conversations, most recent first. |
| `get_messages` | `dm` | `read_only` | read | Read the messages of one conversation, newest first. Does not mark them read. |
| `send_message` | `dm` | `write` | write | Send a direct message to an account; the user always confirms it first. |

| Prompt | Toolset | Lowest mode | What it does |
|---|---|---|---|
| `daily_digest(since)` | `core` | `read_only` | Summarize what happened on Bluesky: notifications and timeline for a period. |
| `study_account(actor)` | `core` | `read_only` | Find out who an account is, what it posts about and how you are connected. |
| `clean_up(days)` | `core` | `read_only` | Review your recent posts and find ones worth fixing or deleting. |
| `weekly_report(days)` | `analytics` | `read_only` | Report what worked in your posting over a period: totals, top posts, timing. |
| `draft_thread(notes)` | `core` | `write` | Turn your notes into a thread, preview it and publish it only when you approve. |
| `reply_to_mentions(since)` | `core` | `write` | Find mentions you have not answered, draft replies and publish the ones you approve. |
<!-- tools:end -->

`prepare_post` builds posts, threads (text over 300 characters is split), replies and quotes,
detects links, @mentions and #hashtags and counts graphemes, but publishes nothing. It can
also attach:

- **Images** (up to 4 per post) and **videos** from `BLUESKY_MEDIA_DIR`, with alt text
  (required unless `BLUESKY_REQUIRE_ALT=false`). Images are re-encoded: EXIF data and GPS
  location are removed, rotation is applied, and they are scaled and compressed to
  Bluesky's limits. The preview says what changed.
- **Link cards** with a title, description and optional thumbnail, shown exactly as given
  (the server never fetches the URL).
- **Quote with media**, **who can reply** (nobody, people you mention, follow, or your
  followers), **no quoting**, and **content warnings** (`sexual`, `nudity`, `porn`,
  `graphic-media`). Reply and quote settings are written in the same commit as the post.

How writes are kept safe (details in [SECURITY.md](SECURITY.md)):

- **Preview → commit.** A post can only be published from a `preview_id`, which is the
  SHA-256 of exactly what will be written (including the hash of every attached file),
  valid once and for 10 minutes.
- **Confirmation.** Where the client supports MCP elicitation, the server itself asks the
  user before publishing and before every destructive action, showing the exact text or
  target. `BLUESKY_REQUIRE_CONFIRMATION=true` asks before every write and refuses writes
  in clients that cannot ask.
- **Budget.** At most `BLUESKY_WRITE_BUDGET_PER_HOUR` records per hour (a thread of five
  posts is five).
- **Audit log.** Every write attempt is logged; set `BLUESKY_AUDIT_LOG` to also keep a
  JSONL file (mode 0600, no post text).

Every tool returns compact text for the model plus `structuredContent` with an output schema.
Third-party text (posts, names, bios, alt text, link cards) is cleaned of invisible characters
and wrapped as untrusted: `<untrusted>…</untrusted>` in text, `{"untrusted": "…"}` in JSON.

## Resources

Context a client can attach to a conversation. None of them contains a secret.

| Resource | Lowest mode | What it holds |
|---|---|---|
| `bluesky://me` | `read_only` | Your account and counts, the mode, toolsets, confirmation rule and write budget (JSON). |
| `bluesky://guide` | `read_only` | How to use the server safely: untrusted text, preview then publish, confirmation (Markdown). |
| `bluesky://budget` | `write` | Writes left this hour and when the next one frees up (JSON). |

## Configuration

All configuration comes from environment variables. Secrets are never tool arguments.

| Variable | Required | Default | Description |
|---|---|---|---|
| `BLUESKY_HANDLE` | for an account | | Your handle, e.g. `alice.bsky.social`. Unset together with the password: public read-only mode. |
| `BLUESKY_APP_PASSWORD` | for an account | | An [app password](https://bsky.app/settings/app-passwords) (`xxxx-xxxx-xxxx-xxxx`). The server refuses to start with anything else. |
| `BLUESKY_SERVICE` | no | `https://bsky.social` | Your PDS, if you host your own (`https://` only; `http://` for localhost). |
| `BLUESKY_MODE` | no | `read_only` | `read_only`, `write` or `full`. Tools outside the mode are not registered. |
| `BLUESKY_TOOLSETS` | no | `core` | Extra tool groups, comma-separated: `social`, `feeds`, `lists`, `analytics`, `dm`, or `all` (everything except `dm`). `core` is always on. |
| `BLUESKY_WRITE_BUDGET_PER_HOUR` | no | `30` | Maximum records written per hour (each post of a thread counts). `0` disables writes. |
| `BLUESKY_REQUIRE_CONFIRMATION` | no | `false` | Ask the user before every write; refuse writes if the client cannot ask (no elicitation support). |
| `BLUESKY_CONFIRM_PAGE` | no | `false` | stdio only. In clients without elicitation, open a one-time local page in your browser to confirm publishing, deleting, blocking and messages (and every write with `BLUESKY_REQUIRE_CONFIRMATION`). The call waits up to 2 minutes for your answer. |
| `BLUESKY_AUDIT_LOG` | no | | Path to an extra JSONL audit log of write attempts. Audit entries always go to the stderr log and, unless `BLUESKY_DATA_DIR=off`, to the state file. |
| `BLUESKY_DATA_DIR` | no | per platform | Folder for `state.db`, which keeps the write budget and audit trail across restarts (macOS `~/Library/Application Support/bluesky-mcp`, Linux `$XDG_STATE_HOME/bluesky-mcp` or `~/.local/state/bluesky-mcp`, Windows `%LOCALAPPDATA%\bluesky-mcp`). Created only when writes are on. `off`: keep them in memory. |
| `BLUESKY_LOG_LEVEL` | no | `INFO` | Logs are JSON lines on stderr. |
| `BLUESKY_MEDIA_DIR` | no | | Absolute path to the only folder images and videos may be attached from. Unset: attachments are off. |
| `BLUESKY_REQUIRE_ALT` | no | `true` | Refuse images and videos without alt text. |
| `BLUESKY_MAX_RESPONSE_KB` | no | `48` | Largest read result, 8 to 1024. A bigger one loses items from the end and says "showing N of M"; previews are never cut. |
| `BLUESKY_TRANSPORT` | no | `stdio` | `stdio`, or `http` for Streamable HTTP at `/mcp` (see below). |
| `BLUESKY_HTTP_HOST` | no | `127.0.0.1` | Address to listen on in `http` mode. Anything but localhost needs a token and allowed hosts. |
| `BLUESKY_HTTP_PORT` | no | `8000` | Port to listen on in `http` mode. |
| `BLUESKY_HTTP_TOKEN` | off localhost | | Bearer token every HTTP request must carry, 32 characters or more. |
| `BLUESKY_HTTP_ALLOWED_HOSTS` | off localhost | | `Host` values clients use, comma-separated, e.g. `mcp.example.com:443`. Blocks DNS rebinding. |
| `BLUESKY_HTTP_ALLOWED_ORIGINS` | no | | Browser origins allowed besides localhost, comma-separated. |

### Over HTTP

For clients that connect to a URL instead of starting a process:

```bash
export BLUESKY_HTTP_TOKEN=$(python -c "import secrets; print(secrets.token_urlsafe(32))")
BLUESKY_TRANSPORT=http uv run --env-file .env bluesky-mcp
```

Then point the client at `http://127.0.0.1:8000/mcp` with the header
`Authorization: Bearer <token>`. The token is optional on localhost, but without
it any program on the machine can use the server. The server speaks plain HTTP;
put a TLS proxy in front of it to reach it from elsewhere. See
[SECURITY.md](SECURITY.md#measures).

## Tool-selection eval

46 tasks check that Claude picks the right tool with the right arguments; 10 of
them are held out and never used to tune descriptions. Method and how to run it:
[evals/README.md](evals/README.md).

Results from 2026-12-09. Tool choice was already at 100% with the first
descriptions, so the "after" run targeted cost: publishing compact input schemas
(no auto-generated titles or `anyOf: [..., null]` wrappers) cut the tokens every
request pays by 20% with the same accuracy. The only argument miss: asked for the
"top 10 posts", models fetch 20-50 to rank them instead of passing `limit=10`.
The "media" run added six tasks for attachments, link cards, reply and quote
settings and content warnings: all passed, and the richer `prepare_post` costs
about 770 more tokens per request.

<!-- eval:start -->
| Run | Model | Tasks | Tool choice (held-out) | Tool choice (all) | Arguments (all) | Tool definitions |
|---|---|---|---|---|---|---|
| baseline | claude-sonnet-5-5 | 40 | 100% | 100% | 98% | 4,391 tokens |
| baseline | claude-haiku-5-5 | 40 | 100% | 100% | 98% | 4,391 tokens |
| compact-schemas | claude-sonnet-5-5 | 40 | 100% | 100% | 98% | 3,529 tokens |
| compact-schemas | claude-haiku-5-5 | 40 | 100% | 100% | 98% | 3,529 tokens |
| release | claude-sonnet-5-5 | 40 | 100% | 100% | 98% | 3,529 tokens |
| release | claude-haiku-5-5 | 40 | 100% | 100% | 98% | 3,529 tokens |
| media | claude-sonnet-5-5 | 46 | 100% | 100% | 98% | 4,295 tokens |
| media | claude-haiku-5-5 | 46 | 100% | 100% | 99% | 4,295 tokens |
| m6-core | claude-sonnet-5-5 | 46 | 100% | 100% | 98% | 4,300 tokens |
| m6-core | claude-haiku-5-5 | 46 | 100% | 100% | 100% | 4,300 tokens |
| m6-all | claude-sonnet-5-5 | 75 | 100% | 99% | 96% | 9,574 tokens |
| m7-core | claude-sonnet-5-5 | 50 | 100% | 100% | 98% | 4,427 tokens |
| m7-core | claude-haiku-5-5 | 50 | 100% | 100% | 99% | 4,427 tokens |
| m7-all | claude-sonnet-5-5 | 79 | 100% | 100% | 99% | 9,701 tokens |
| m7-all | claude-haiku-5-5 | 79 | 100% | 99% | 97% | 9,701 tokens |
| m8-public | claude-sonnet-5-5 | 22 | 100% | 95% | 95% | 3,419 tokens |
| m8-public | claude-haiku-5-5 | 22 | 100% | 95% | 95% | 3,419 tokens |

Each task runs 3 times; held-out = 10 tasks never used to tune descriptions. Arguments counts a trial only if the tool is also right.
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
