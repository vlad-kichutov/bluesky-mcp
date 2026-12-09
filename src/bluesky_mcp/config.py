"""Server configuration, read from environment variables only.

Secrets never come from tool arguments, files or the command line. The app
password is kept as a ``SecretStr`` so it cannot leak through ``repr`` or logs.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

from bluesky_mcp.refs import is_handle

ENV_PREFIX = "BLUESKY_"

# Bluesky app passwords look like "abcd-efgh-ijkl-mnop".
_APP_PASSWORD_RE = re.compile(r"^[a-z0-9]{4}(?:-[a-z0-9]{4}){3}$")

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]


class Mode(StrEnum):
    """Which tools the server exposes. Unavailable tools are not registered at all."""

    READ_ONLY = "read_only"
    WRITE = "write"
    FULL = "full"


class Toolset(StrEnum):
    """Groups of tools. ``core`` is always on; the others are opt-in."""

    CORE = "core"
    SOCIAL = "social"
    FEEDS = "feeds"
    LISTS = "lists"
    ANALYTICS = "analytics"
    DM = "dm"


ALL_TOOLSETS = frozenset(Toolset) - {Toolset.DM}
"""What ``all`` turns on. Direct messages are private, so ``dm`` is never implied."""


class ConfigError(Exception):
    """Configuration is missing or invalid. The message never contains secret values."""


class Settings(BaseModel):
    """Validated server settings."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    handle: Annotated[str, Field(description="Account handle, e.g. alice.bsky.social")]
    app_password: Annotated[SecretStr, Field(description="App password, xxxx-xxxx-xxxx-xxxx")]
    mode: Mode = Mode.READ_ONLY
    write_budget_per_hour: Annotated[int, Field(ge=0, le=1000)] = 30
    require_confirmation: bool = False
    audit_log: Path | None = None
    log_level: LogLevel = "INFO"
    media_dir: Path | None = None
    require_alt: bool = True
    toolsets: frozenset[Toolset] = frozenset({Toolset.CORE})

    @field_validator("handle", mode="before")
    @classmethod
    def _normalize_handle(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip().removeprefix("@").lower()
            if not is_handle(value):
                raise ValueError("must be a domain-style handle such as alice.bsky.social")
        return value

    @field_validator("app_password", mode="after")
    @classmethod
    def _check_app_password(cls, value: SecretStr) -> SecretStr:
        if not _APP_PASSWORD_RE.fullmatch(value.get_secret_value()):
            raise ValueError(
                "must be an app password in the format xxxx-xxxx-xxxx-xxxx "
                "(create one in Bluesky: Settings > Privacy and Security > App Passwords); "
                "never use your main account password"
            )
        return value

    @field_validator("media_dir", mode="after")
    @classmethod
    def _check_media_dir(cls, value: Path | None) -> Path | None:
        if value is None:
            return None
        value = value.expanduser()
        if not value.is_absolute():
            raise ValueError("must be an absolute path to a folder")
        if not value.is_dir():
            raise ValueError("must be an existing folder")
        return value

    @field_validator("toolsets", mode="before")
    @classmethod
    def _parse_toolsets(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        names = {n.strip().lower() for n in value.split(",") if n.strip()}
        chosen: set[Toolset] = {Toolset.CORE}
        for name in names:
            if name == "all":
                chosen |= ALL_TOOLSETS
            elif name in Toolset._value2member_map_:
                chosen.add(Toolset(name))
            else:
                known = ", ".join(t.value for t in Toolset)
                raise ValueError(f"unknown toolset {name!r}; use all or any of: {known}")
        return frozenset(chosen)

    @field_validator("mode", mode="before")
    @classmethod
    def _normalize_mode(cls, value: object) -> object:
        return value.lower() if isinstance(value, str) else value


_FIELDS: dict[str, str] = {
    "handle": "HANDLE",
    "app_password": "APP_PASSWORD",
    "mode": "MODE",
    "write_budget_per_hour": "WRITE_BUDGET_PER_HOUR",
    "require_confirmation": "REQUIRE_CONFIRMATION",
    "audit_log": "AUDIT_LOG",
    "log_level": "LOG_LEVEL",
    "media_dir": "MEDIA_DIR",
    "require_alt": "REQUIRE_ALT",
    "toolsets": "TOOLSETS",
}

_REQUIRED = ("handle", "app_password")


def load_settings(environ: Mapping[str, str]) -> Settings:
    """Build settings from an environment mapping.

    Raises:
        ConfigError: with a human-readable list of problems. Input values are
            never echoed back, so a mistyped password cannot end up in logs.
    """
    raw: dict[str, str] = {}
    for field, suffix in _FIELDS.items():
        value = environ.get(ENV_PREFIX + suffix, "").strip()
        if value:
            raw[field] = value.upper() if field == "log_level" else value

    missing = [ENV_PREFIX + _FIELDS[f] for f in _REQUIRED if f not in raw]
    if missing:
        raise ConfigError(
            "missing required environment variable(s): "
            + ", ".join(missing)
            + ". See Configuration in the README: "
            "https://github.com/vlad-kichutov/bluesky-mcp#configuration"
        )

    try:
        return Settings.model_validate(raw)
    except ValidationError as exc:
        problems = [
            f"{ENV_PREFIX}{_FIELDS[str(err['loc'][0])]}: {err['msg'].removeprefix('Value error, ')}"
            for err in exc.errors(include_input=False, include_url=False)
        ]
        raise ConfigError("invalid configuration: " + "; ".join(problems)) from None
