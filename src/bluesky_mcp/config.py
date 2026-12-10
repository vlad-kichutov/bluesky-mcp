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
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_core import ErrorDetails

from bluesky_mcp.refs import is_handle

ENV_PREFIX = "BLUESKY_"

# Bluesky app passwords look like "abcd-efgh-ijkl-mnop".
_APP_PASSWORD_RE = re.compile(r"^[a-z0-9]{4}(?:-[a-z0-9]{4}){3}$")

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]

DEFAULT_SERVICE = "https://bsky.social"
"""Where the account lives (its PDS, or the entryway that finds it)."""
PUBLIC_APPVIEW = "https://public.api.bsky.app"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MIN_TOKEN_LENGTH = 32
"""Bluesky's public AppView: what public mode reads, with no account."""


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

    handle: Annotated[
        str | None, Field(description="Account handle, e.g. alice.bsky.social; none: public mode")
    ] = None
    app_password: Annotated[
        SecretStr | None, Field(description="App password, xxxx-xxxx-xxxx-xxxx")
    ] = None
    service: str = DEFAULT_SERVICE
    mode: Mode = Mode.READ_ONLY
    write_budget_per_hour: Annotated[int, Field(ge=0, le=1000)] = 30
    require_confirmation: bool = False
    audit_log: Path | None = None
    log_level: LogLevel = "INFO"
    media_dir: Path | None = None
    require_alt: bool = True
    toolsets: frozenset[Toolset] = frozenset({Toolset.CORE})
    max_response_kb: Annotated[int, Field(ge=8, le=1024)] = 48
    confirm_page: bool = False
    transport: Literal["stdio", "http"] = "stdio"
    http_host: str = "127.0.0.1"
    http_port: Annotated[int, Field(ge=1, le=65535)] = 8000
    http_token: SecretStr | None = None
    http_allowed_hosts: tuple[str, ...] = ()
    http_allowed_origins: tuple[str, ...] = ()
    data_dir: Path | Literal["off"] | None = None
    """Where the write budget and audit trail persist; None: the platform default."""

    @field_validator("handle", mode="before")
    @classmethod
    def _normalize_handle(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip().removeprefix("@").lower()
            if not is_handle(value):
                raise ValueError("must be a domain-style handle such as alice.bsky.social")
        return value

    @property
    def public(self) -> bool:
        """No account: read-only access to public data through the public AppView."""
        return self.handle is None

    @field_validator("service", mode="after")
    @classmethod
    def _check_service(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        url = urlsplit(value)
        local = url.scheme == "http" and (url.hostname or "") in {"localhost", "127.0.0.1", "::1"}
        if not (url.scheme == "https" or local) or not url.netloc or url.query or url.fragment:
            raise ValueError(
                "must be the https:// address of your PDS, such as https://pds.example.com "
                "(http:// only for localhost)"
            )
        return value

    @property
    def http_loopback(self) -> bool:
        return self.http_host in LOOPBACK_HOSTS

    @field_validator("transport", mode="before")
    @classmethod
    def _normalize_transport(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("http_allowed_hosts", "http_allowed_origins", mode="before")
    @classmethod
    def _split_list(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(item.strip() for item in value.split(",") if item.strip())
        return value

    @field_validator("http_token", mode="after")
    @classmethod
    def _check_token(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < MIN_TOKEN_LENGTH:
            raise ValueError(
                f"must be at least {MIN_TOKEN_LENGTH} characters; generate one with "
                'python -c "import secrets; print(secrets.token_urlsafe(32))"'
            )
        return value

    @model_validator(mode="after")
    def _check_http(self) -> Settings:
        if self.confirm_page and self.transport != "stdio":
            raise ValueError(
                "confirm_page: works only with stdio, where the server runs on the "
                "user's own machine and can open their browser"
            )
        if self.transport != "http" or self.http_loopback:
            return self
        if self.http_token is None:
            raise ValueError(
                f"http_token: listening on {self.http_host}, not localhost, needs a bearer "
                "token so that only your clients can connect"
            )
        if not self.http_allowed_hosts:
            raise ValueError(
                f"http_allowed_hosts: listening on {self.http_host} needs the host names "
                "clients use to reach the server (for example mcp.example.com:443), to "
                "block DNS rebinding"
            )
        return self

    @model_validator(mode="after")
    def _check_account(self) -> Settings:
        if self.public and self.mode is not Mode.READ_ONLY:
            raise ValueError(
                "mode: public mode (no BLUESKY_HANDLE) can only read; "
                "set an account to use write or full"
            )
        if self.public and Toolset.DM in self.toolsets:
            raise ValueError("toolsets: dm needs an account (BLUESKY_HANDLE)")
        return self

    @field_validator("app_password", mode="after")
    @classmethod
    def _check_app_password(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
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

    @field_validator("data_dir", mode="before")
    @classmethod
    def _check_data_dir(cls, value: object) -> object:
        if isinstance(value, str) and value.strip().lower() == "off":
            return "off"
        if isinstance(value, str | Path):
            path = Path(value).expanduser()
            if not path.is_absolute():
                raise ValueError('must be an absolute path to a folder, or "off"')
            return path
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
    "service": "SERVICE",
    "mode": "MODE",
    "write_budget_per_hour": "WRITE_BUDGET_PER_HOUR",
    "require_confirmation": "REQUIRE_CONFIRMATION",
    "audit_log": "AUDIT_LOG",
    "log_level": "LOG_LEVEL",
    "media_dir": "MEDIA_DIR",
    "require_alt": "REQUIRE_ALT",
    "toolsets": "TOOLSETS",
    "max_response_kb": "MAX_RESPONSE_KB",
    "data_dir": "DATA_DIR",
    "confirm_page": "CONFIRM_PAGE",
    "transport": "TRANSPORT",
    "http_host": "HTTP_HOST",
    "http_port": "HTTP_PORT",
    "http_token": "HTTP_TOKEN",
    "http_allowed_hosts": "HTTP_ALLOWED_HOSTS",
    "http_allowed_origins": "HTTP_ALLOWED_ORIGINS",
}

_ACCOUNT = ("handle", "app_password")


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

    given = [f for f in _ACCOUNT if f in raw]
    if len(given) == 1:  # both or neither: neither is public mode
        (missing,) = (ENV_PREFIX + _FIELDS[f] for f in _ACCOUNT if f not in raw)
        raise ConfigError(
            f"{missing} is not set: set both BLUESKY_HANDLE and BLUESKY_APP_PASSWORD, "
            "or neither for public read-only mode. See Configuration in the README: "
            "https://github.com/vlad-kichutov/bluesky-mcp#configuration"
        )

    try:
        return Settings.model_validate(raw)
    except ValidationError as exc:
        problems = [_problem(err) for err in exc.errors(include_input=False, include_url=False)]
        raise ConfigError("invalid configuration: " + "; ".join(problems)) from None


def _problem(err: ErrorDetails) -> str:
    message = err["msg"].removeprefix("Value error, ")
    if err["loc"]:
        return f"{ENV_PREFIX}{_FIELDS[str(err['loc'][0])]}: {message}"
    # A check across fields names its variable first ("mode: ...").
    field, _, rest = message.partition(": ")
    return f"{ENV_PREFIX}{_FIELDS[field]}: {rest}" if field in _FIELDS else message
