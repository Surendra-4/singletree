"""Deployment configuration. Per-session settings live in `events.SessionConfig`."""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator

from singletree import urls
from singletree.emails import compared, is_email
from singletree.events import Frozen
from singletree.logs import LogFormat, LogLevel


class EndpointConfig(Frozen):
    """One OpenAI-compatible model server."""

    name: str  # what a session's `model` field refers to
    base_url: str  # e.g. http://127.0.0.1:8080/v1 (ignored by the scripted backend)
    model: str  # model id sent in requests
    api_key_env: str | None = (
        None  # name of an environment variable; the key itself is never stored
    )
    backend: Literal["auto", "llamacpp", "ollama", "vllm", "openai", "scripted"] = "auto"
    slots: int | None = None  # requests served at once; None asks the server, falling back to 4
    context_window: int | None = None  # None asks the server; set it when the server cannot say
    max_output_tokens: int = 1024
    request_timeout_s: float = 600
    # how long a call may take to its first token; None leaves it the whole request_timeout_s,
    # because a small machine can read a long prompt for minutes before it answers
    first_token_timeout_s: float | None = Field(default=None, gt=0)
    # how long calls that this server fails are made again before a run gives it up: longer
    # than the server takes to restart
    retry_window_s: float = Field(default=60, ge=0)
    fallback: str | None = None  # the endpoint a run then turns to; None ends the run

    @property
    def first_token_limit_s(self) -> float:
        """How long a call to a server that does not answer lasts."""
        return min(self.first_token_timeout_s or self.request_timeout_s, self.request_timeout_s)


class SandboxConfig(Frozen):
    driver: Literal["docker", "unsafe-process"] = "docker"
    root: Path = Path("data/workspaces")
    image: str = "singletree-sandbox:latest"
    network: Literal["none", "bridge"] = "none"
    memory_mb: int = 1024
    cpus: float = 1.0
    pids: int = 256
    idle_stop_s: int = 900
    max_running: int = Field(default=64, gt=0)  # sandboxes running at once, over all sessions
    snapshot_max_mb: int = 64  # larger workspaces are not snapshotted


class Limits(Frozen):
    max_sessions_per_tenant: int = Field(default=500, gt=0)  # kept at once, in any state
    max_streams_per_tenant: int = Field(default=64, gt=0)  # event streams open at once
    max_active_sessions_per_tenant: int = Field(default=8, gt=0)
    # model calls waiting for a slot before new ones are refused
    max_queue_per_endpoint: int = Field(default=256, gt=0)
    requests_per_minute: int = Field(default=300, gt=0)
    max_message_chars: int = Field(default=64_000, gt=0)
    # what one tenant may use per day (UTC) before its messages are refused; None is no limit
    max_daily_tokens_per_tenant: int | None = Field(default=None, gt=0)  # prompt + completion
    max_daily_runs_per_tenant: int | None = Field(default=None, gt=0)
    # events in one session's log before it takes no more messages: what a request or a
    # worker may have to read and fold for one session is bounded by this
    max_session_events: int = Field(default=20_000, gt=0)
    # The most a session's budgets and a message's checks may ask for, each about ten times
    # the default in `events.Budgets` and `events.Check`.
    max_steps: int = Field(default=400, gt=0)
    max_tokens: int = Field(default=4_000_000, gt=0)
    max_run_seconds: int = Field(default=18_000, gt=0)
    max_tool_timeout_s: float = Field(default=1200, gt=0)
    max_tool_output_chars: int = Field(default=120_000, gt=0)
    max_check_timeout_s: float = Field(default=1200, gt=0)
    max_subagent_steps: int = Field(default=150, gt=0)
    # completion checks one message may bring: each is a command the server runs, once per
    # round, whatever the model does
    max_checks_per_message: int = Field(default=8, gt=0)


def _addresses(emails: tuple[str, ...]) -> tuple[str, ...]:
    addresses = tuple(compared(email) for email in emails)
    wrong = [address for address in addresses if not is_email(address)]
    if wrong:
        raise ValueError(f"not an email address: {', '.join(map(repr, wrong))}")
    return addresses


class AdminConfig(Frozen):
    """Who may open the admin page at /admin. Without an address it is off."""

    emails: tuple[str, ...] = ()  # compared without regard to case and surrounding space
    session_hours: int = Field(default=12, ge=1, le=720)  # how long a sign-in lasts

    @field_validator("emails")
    @classmethod
    def _as_compared(cls, emails: tuple[str, ...]) -> tuple[str, ...]:
        return _addresses(emails)


def is_protected_url(url: str) -> bool:
    """An https address, or an http one of this machine, where nothing crosses a network."""
    try:
        parts = urlsplit(url)
        _ = parts.port  # raises for a port that is no number
    except ValueError:
        return False
    if parts.scheme == "http":
        return parts.hostname in ("localhost", "127.0.0.1", "::1")
    return parts.scheme == "https" and bool(parts.hostname)


def _origin(url: str) -> str | None:
    """`url` the way a browser writes an origin, or None when it is not the address of a site."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    host = parts.hostname
    if parts.scheme not in ("http", "https") or not host or parts.username is not None:
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return None
    host = f"[{host}]" if ":" in host else host
    usual = 443 if parts.scheme == "https" else 80
    return f"{parts.scheme}://{host}" + ("" if port in (None, usual) else f":{port}")


class OidcConfig(Frozen):
    """Sign-in through an identity provider (OpenID Connect), for `auth = "oidc"`."""

    issuer: str = ""  # as the provider names itself, such as https://accounts.google.com
    client_id: str = ""
    # name of an environment variable with the client secret; unset, a public client with PKCE
    client_secret_env: str | None = None
    provider_name: str = Field(default="single sign-on", min_length=1, max_length=100)
    public_url: str = ""  # where browsers reach this deployment: scheme, host and port
    allowed_domains: tuple[str, ...] = ()  # the part of an address after the @, compared whole
    allowed_emails: tuple[str, ...] = ()
    require_verified_email: bool = True
    session_hours: int = Field(default=12, ge=1, le=720)  # how long a sign-in lasts

    @field_validator("issuer")
    @classmethod
    def _protected(cls, issuer: str) -> str:
        if issuer and not is_protected_url(issuer):
            raise ValueError("an https address is needed; http only for this machine itself")
        return issuer

    @field_validator("public_url")
    @classmethod
    def _as_origin(cls, url: str) -> str:
        origin = _origin(url) if url else ""
        if origin is None:
            raise ValueError("an address such as https://singletree.example.com, without a path")
        return origin

    @field_validator("allowed_emails")
    @classmethod
    def _as_compared(cls, emails: tuple[str, ...]) -> tuple[str, ...]:
        return _addresses(emails)

    @field_validator("allowed_domains")
    @classmethod
    def _domains(cls, domains: tuple[str, ...]) -> tuple[str, ...]:
        names = tuple(compared(domain).removeprefix("@") for domain in domains)
        wrong = [name for name in names if not is_email(f"a@{name}")]
        if wrong:
            raise ValueError(f"not a domain: {', '.join(map(repr, wrong))}")
        return names

    @property
    def https(self) -> bool:
        return self.public_url.startswith("https://")

    def refusal(self, email: str, *, verified: bool) -> str | None:
        """Why this address, in the form `emails.compared` gives, may not be signed in, as the
        reason code the interface gets; None when it may."""
        if self.require_verified_email and not verified:
            return "email_not_verified"
        listed = self.allowed_emails or self.allowed_domains
        domain = email.rpartition("@")[2]
        if listed and email not in self.allowed_emails and domain not in self.allowed_domains:
            return "not_allowed"
        return None


_VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_HEADER = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+")


class McpServerConfig(Frozen):
    """One MCP server whose tools sessions may use. `command` makes it a program that Singletree
    starts and talks to over its standard input and output, `url` a streamable-HTTP server. Only
    the operator names servers: a command runs on the host, and the server makes the requests."""

    name: str = Field(pattern=r"^[A-Za-z0-9_-]+$", max_length=32)  # what `features.mcp` lists
    command: tuple[str, ...] = ()  # the program and its arguments
    url: str | None = None
    env: tuple[str, ...] = ()  # environment variables the command is given, by name
    # header name -> the environment variable that holds its value: no secret is written here
    headers: dict[str, str] = Field(default_factory=dict)
    tools: tuple[str, ...] | None = None  # by the server's names; None offers all it has
    max_tools: int = Field(default=8, gt=0)
    timeout_s: float = Field(default=60, gt=0)  # to connect, and for one call
    shared: bool = False  # one connection for all sessions, for a server without state
    max_running: int = Field(default=8, gt=0)  # connections of sessions open at once
    idle_stop_s: float = Field(default=300, gt=0)
    pin: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    ignore_annotations: bool = False  # take every tool to change things and be unsafe to repeat

    # These say what is wrong without the value: someone may have written a secret there.

    @field_validator("env")
    @classmethod
    def _names_of_variables(cls, names: tuple[str, ...]) -> tuple[str, ...]:
        if not all(_VARIABLE.fullmatch(name) for name in names):
            raise ValueError("lists the names of environment variables, not values")
        return names

    @field_validator("headers")
    @classmethod
    def _headers_from_variables(cls, headers: dict[str, str]) -> dict[str, str]:
        for header, variable in headers.items():
            if not _HEADER.fullmatch(header):
                raise ValueError(f"{header!r} is not a header name")
            if not _VARIABLE.fullmatch(variable):
                raise ValueError(
                    f"{header} names the environment variable that holds its value, "
                    "not the value itself"
                )
        return headers

    @field_validator("url")
    @classmethod
    def _an_address(cls, url: str | None) -> str | None:
        if url is None:
            return None
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
            raise ValueError("must be an http or https address without a user name or password")
        return url

    @model_validator(mode="after")
    def _one_transport(self) -> McpServerConfig:
        if bool(self.command) == (self.url is not None):
            raise ValueError(f"MCP server {self.name}: set either command or url")
        if self.env and not self.command:
            raise ValueError(f"MCP server {self.name}: env is for a command")
        if self.headers and self.url is None:
            raise ValueError(f"MCP server {self.name}: headers are for a url")
        return self


class MemoryConfig(Frozen):
    """Notes that a tenant's sessions keep across sessions. Off unless turned on."""

    enabled: bool = False
    max_notes_per_tenant: int = Field(default=200, gt=0)
    max_note_chars: int = Field(default=400, gt=0)
    # characters of notes, newest first, that a new session is shown; 0 shows none
    max_shown_chars: int = Field(default=1200, ge=0)


class WebConfig(Frozen):
    """The web tools, which the server itself carries out. Off unless turned on here."""

    fetch: bool = False  # offer `web_fetch`: the server then requests addresses a model chose
    search_url: str | None = None  # a SearXNG instance; unset, there is no `web_search`
    timeout_s: float = Field(default=30, gt=0)  # one call, its redirects and reading included
    max_bytes: int = Field(default=2_000_000, gt=0)  # of one answer, after unpacking
    max_redirects: int = Field(default=5, ge=0)
    max_concurrent: int = Field(default=8, gt=0)  # calls at work at once, in one process
    ports: tuple[Annotated[int, Field(gt=0, lt=65536)], ...] = (80, 443)
    allow_hosts: tuple[str, ...] = ()  # unless empty, only these and their subdomains
    block_hosts: tuple[str, ...] = ()  # never these, their subdomains, or these IP addresses

    @field_validator("search_url")
    @classmethod
    def _an_address(cls, url: str | None) -> str | None:
        return None if url is None else urls.normalize(url)

    @field_validator("allow_hosts", "block_hosts")
    @classmethod
    def _as_compared(cls, hosts: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(_listed_host(host) for host in hosts)


def _listed_host(entry: str) -> str:
    """A host as the two lists name it: an IP address or a name, without brackets or a
    leading "*."."""
    entry = entry.strip().removeprefix("*").removeprefix(".")
    try:
        return ipaddress.ip_address(entry.removeprefix("[").removesuffix("]")).compressed
    except ValueError:
        return urls.host_name(entry)


class ServerConfig(Frozen):
    database_url: str = "sqlite:///data/singletree.db"
    host: str = "127.0.0.1"
    port: int = Field(default=8642, gt=0, lt=65536)
    role: Literal["all", "api", "worker"] = "all"
    endpoints: tuple[EndpointConfig, ...] = ()
    sandbox: SandboxConfig = SandboxConfig()
    limits: Limits = Limits()
    admin: AdminConfig = AdminConfig()
    mcp: tuple[McpServerConfig, ...] = ()
    web: WebConfig = WebConfig()
    memory: MemoryConfig = MemoryConfig()
    # "none" serves one local tenant without keys; "oidc" lets people sign in in a browser
    # through an identity provider, and programs still use keys
    auth: Literal["api_key", "none", "oidc"] = "api_key"
    oidc: OidcConfig = OidcConfig()
    # Host names a request may be addressed to. Unset, a server without keys answers to this
    # machine's own names and a server with keys to any; an empty list allows any name.
    allowed_hosts: tuple[str, ...] | None = None
    cors_origins: tuple[str, ...] = ()
    # serve the generated API reference at /docs, /redoc and /openapi.json, to anyone
    api_docs: bool = False
    log_level: LogLevel = "info"
    log_format: LogFormat = "text"
    # sessions one worker process drives at a time
    worker_concurrency: int = Field(default=64, gt=0)
    lease_s: float = Field(default=30, gt=0)
    # days without a new event after which a session is deleted with its files; None keeps all
    retention_days: int | None = Field(default=None, gt=0, le=36_500)
    profiles_dir: Path | None = None  # per-model feature profiles written by `singletree bench`
