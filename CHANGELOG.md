# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `prepare_post` attaches images (up to 4 per post) and videos from
  `BLUESKY_MEDIA_DIR` with alt text, link cards, and media to quote posts. Images
  are re-encoded without EXIF or GPS data and fitted to Bluesky's limits.
- `prepare_post` sets who can reply, turns off quoting, and adds content
  warnings. Gates are written in the same commit as the post.
- `BLUESKY_MEDIA_DIR` and `BLUESKY_REQUIRE_ALT` settings.
- Toolsets (`BLUESKY_TOOLSETS`): `core` is always on, other groups are opt-in.
- `social` toolset: `get_followers`, `get_post_engagement`, `search_users`,
  `get_suggested_users`, `repost_post`, `mute_user`, `unmute_user`,
  `mark_notifications_read`, and in `full` mode `unrepost_post`, `block_user`,
  `unblock_user` (both ask the user first).
- `feeds` toolset: `get_feed`, `search_feeds`, `get_saved_feeds`,
  `get_trending_topics`, `get_bookmarks`, `bookmark_post`, `unbookmark_post`.
- `lists` toolset: `get_lists`, `get_list`, `get_starter_pack`, `create_list`,
  `add_to_list`, and in `full` mode `remove_from_list` and `delete_list` (both
  ask the user first). Adding to a moderation list always asks.
- `analytics` toolset: `get_my_stats` (totals, top posts and posting hours over
  up to 90 days, reading at most 500 feed items) and `get_post_stats` (a post's
  engagement, compared with your recent posts when it is yours).
- `dm` toolset, off unless named: `list_conversations`, `get_messages`, and in
  write mode `send_message`, which always asks the user and refuses in clients
  without elicitation.
- Prompts `study_account`, `clean_up` (deletes only in `full` mode, after
  confirmation), `draft_thread` (write mode) and `weekly_report` (`analytics`
  toolset). A prompt is listed only when the tools it uses are.
- Resources `bluesky://me`, `bluesky://guide` and, with writes on,
  `bluesky://budget`.
- `catch_up` (core, read-only): one bounded "what did I miss" summary with
  mentions to answer, new followers, reactions to your posts and the most
  engaged timeline posts.
- Public mode: with no `BLUESKY_HANDLE` and `BLUESKY_APP_PASSWORD` the server
  reads public data through Bluesky's public AppView, read-only. Tools that need
  an account (notifications, timeline, post search, catch_up, saved feeds,
  bookmarks, your own stats) are not registered.
- `BLUESKY_SERVICE` points the server at a self-hosted PDS.
- A cap on the size of a whole read result (`BLUESKY_MAX_RESPONSE_KB`, 48 KB by
  default). A larger result loses items from the end of its longest list and
  says "showing N of M"; previews and write results are never cut.
- The write budget and audit trail persist across restarts in `state.db`
  (SQLite) in the user's data folder (`BLUESKY_DATA_DIR`, or `off`). Server
  processes of the same account share one budget. Previews stay in memory.
- Streamable HTTP transport (`BLUESKY_TRANSPORT=http`): localhost by default;
  a bearer token and allowed hosts are required on any other address; `Host`
  and `Origin` are checked against DNS rebinding.
- Confirmation for clients without elicitation: a one-time local page, linked
  through URL elicitation where the client supports it, or opened in the
  browser by the server with `BLUESKY_CONFIRM_PAGE=1` (stdio only).

### Changed

- Posts are written with `applyWrites`, so a post and its reply and quote
  settings land together. The write budget counts these settings as records.

### Fixed

- Each direct-message call opened a new connection pool and never closed it.
  The chat client is now made once per session and closed with it.

## [0.1.0] - 2026-12-09

First release.

### Added

- Read tools: `get_notifications`, `find_unanswered_mentions`, `get_timeline`,
  `search_posts`, `get_thread`, `get_profile`. They accept bsky.app URLs, AT-URIs,
  handles and DIDs, return compact text plus `structuredContent`, and mark all
  third-party text as untrusted.
- Write tools behind `BLUESKY_MODE`: `prepare_post` / `publish_post` (preview, then
  commit by a one-time `preview_id`), `like_post`, `follow_user`, and in `full` mode
  `unlike_post`, `unfollow_user`, `delete_post`.
- Write safety on the server: confirmation through MCP elicitation, an hourly write
  budget, a JSONL audit log without post text, app-password-only login.
- Prompts `daily_digest` and `reply_to_mentions`.
- Tool-selection eval (40 tasks, 10 held out), a live prompt-injection test with a
  real model, and a token budget test for tool definitions.
- Optional OpenTelemetry tracing (`bluesky-mcp[otel]`).
- PyPI package, Docker image on GHCR (amd64, arm64) and an MCP Registry entry.

[Unreleased]: https://github.com/vlad-kichutov/bluesky-mcp/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/vlad-kichutov/bluesky-mcp/releases/tag/v0.1.0
