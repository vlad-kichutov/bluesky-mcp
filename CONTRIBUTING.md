# Contributing

Thanks for helping. Bug reports, ideas and pull requests are welcome.
Report security problems privately, as described in [SECURITY.md](SECURITY.md),
not in a public issue.

## Setup

Requires [uv](https://docs.astral.sh/uv/); it also installs the right Python.

```bash
uv sync
cp .env.example .env   # only for live tests and running the server: use a test account
```

## Before you open a pull request

```bash
uv run ruff check && uv run ruff format --check
uv run pyright
uv run coverage run -m pytest && uv run coverage combine && uv run coverage report
```

CI runs the same checks on Python 3.11 to 3.13, plus a wheel and Docker smoke test.

- **Unit tests make no network calls.** They use the fake client in `tests/fakes.py`.
  Live tests (`uv run --env-file .env pytest --run-live`) talk to Bluesky and need a
  test account; never run them against an account you care about.
- **Tool names, descriptions and parameter docs** are what the model reads. Change
  them together with a before/after run of the [tool-selection eval](evals/README.md),
  and regenerate the README tables with `uv run python -m scripts.tool_docs`.
- **Safety stays on the server.** Write checks (modes, `preview_id`, budget,
  confirmation, audit log) must not depend on the client or the model behaving well.
- **New dependencies:** open an issue first.
- **Commits** follow [Conventional Commits](https://www.conventionalcommits.org/)
  (`feat:`, `fix:`, `docs:`, ...). Add a line under `## [Unreleased]` in
  [CHANGELOG.md](CHANGELOG.md) for user-visible changes.

[CLAUDE.md](CLAUDE.md) has the architecture rules and SDK notes in more detail.

## Releasing (maintainers)

1. Move the `Unreleased` notes to a new version section in `CHANGELOG.md`.
2. Set the version in `pyproject.toml` and `server.json` (three places), run `uv lock`.
3. `uv run python scripts/check_release.py vX.Y.Z` must pass; merge to `main`.
4. Push the tag `vX.Y.Z`. The release workflow checks, builds and smoke-tests, then
   waits for approval of the `release` environment before it publishes to PyPI, GHCR
   and the MCP Registry.
