from __future__ import annotations

from pathlib import Path

import pytest

from singletree.config import (
    AdminConfig,
    EndpointConfig,
    Limits,
    MemoryConfig,
    SandboxConfig,
    ServerConfig,
    WebConfig,
)
from singletree.settings import ConfigError, load_config

EXAMPLE = Path(__file__).parents[2] / "deploy" / "singletree.example.toml"


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "singletree.toml"
    path.write_text(text)
    return path


def test_without_a_file_or_environment_the_defaults_apply() -> None:
    assert load_config(None) == ServerConfig()


def test_a_file_sets_options_sections_and_endpoints(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        database_url = "postgresql://st:pw@db/st"
        port = 9000
        role = "api"
        cors_origins = ["https://a.example"]

        [[endpoints]]
        name = "default"
        base_url = "http://llama:8080/v1"
        model = "qwen"
        slots = 4

        [[endpoints]]
        name = "fake"
        base_url = "http://unused"
        model = "scripted:200tps"
        backend = "scripted"

        [sandbox]
        driver = "unsafe-process"
        root = "/srv/work"

        [limits]
        requests_per_minute = 60
        """,
    )

    assert load_config(path) == ServerConfig(
        database_url="postgresql://st:pw@db/st",
        port=9000,
        role="api",
        cors_origins=("https://a.example",),
        endpoints=(
            EndpointConfig(name="default", base_url="http://llama:8080/v1", model="qwen", slots=4),
            EndpointConfig(
                name="fake", base_url="http://unused", model="scripted:200tps", backend="scripted"
            ),
        ),
        sandbox=SandboxConfig(driver="unsafe-process", root=Path("/srv/work")),
        limits=Limits(requests_per_minute=60),
    )


def test_the_environment_overrides_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write(
        tmp_path,
        """
        port = 9000
        auth = "none"
        [limits]
        requests_per_minute = 60
        max_message_chars = 500
        """,
    )
    monkeypatch.setenv("SINGLETREE_PORT", "9100")
    monkeypatch.setenv("SINGLETREE_LIMITS__REQUESTS_PER_MINUTE", "120")
    monkeypatch.setenv("SINGLETREE_SANDBOX__NETWORK", "bridge")
    monkeypatch.setenv("SINGLETREE_LEASE_S", "12.5")
    monkeypatch.setenv("SINGLETREE_PROFILES_DIR", "/etc/singletree/profiles")

    config = load_config(path)

    assert config.port == 9100
    assert config.auth == "none"
    assert config.limits == Limits(requests_per_minute=120, max_message_chars=500)
    assert config.sandbox.network == "bridge"
    assert config.lease_s == 12.5
    assert config.profiles_dir == Path("/etc/singletree/profiles")


def test_list_options_take_commas_or_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SINGLETREE_CORS_ORIGINS", "https://a.example, https://b.example")
    monkeypatch.setenv(
        "SINGLETREE_ENDPOINTS",
        '[{"name": "default", "base_url": "http://llama:8080/v1", "model": "qwen"}]',
    )

    config = load_config(None)

    assert config.cors_origins == ("https://a.example", "https://b.example")
    assert config.endpoints == (
        EndpointConfig(name="default", base_url="http://llama:8080/v1", model="qwen"),
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("singletree.example, 10.0.0.5", ("singletree.example", "10.0.0.5")), ("[]", ())],
)
def test_a_list_option_that_may_be_left_unset_takes_a_list_too(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: tuple[str, ...]
) -> None:
    assert load_config(None).allowed_hosts is None

    monkeypatch.setenv("SINGLETREE_ALLOWED_HOSTS", raw)

    assert load_config(None).allowed_hosts == expected


def test_empty_and_reserved_variables_are_not_options(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SINGLETREE_PORT", "")
    monkeypatch.setenv("SINGLETREE_CONFIG", "/etc/singletree.toml")

    assert load_config(None) == ServerConfig()


def test_the_example_file_documents_the_defaults() -> None:
    example_endpoint = EndpointConfig(
        name="default", base_url="http://127.0.0.1:8080/v1", model="default"
    )

    assert load_config(EXAMPLE) == ServerConfig(endpoints=(example_endpoint,))


def test_memory_is_off_until_a_file_or_the_environment_turns_it_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert load_config(None).memory == MemoryConfig(
        enabled=False, max_notes_per_tenant=200, max_note_chars=400, max_shown_chars=1200
    )
    path = write(tmp_path, "[memory]\nenabled = true\nmax_note_chars = 100\n")
    monkeypatch.setenv("SINGLETREE_MEMORY__MAX_SHOWN_CHARS", "0")

    assert load_config(path).memory == MemoryConfig(
        enabled=True, max_note_chars=100, max_shown_chars=0
    )


def test_the_admin_page_is_set_in_a_file_or_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert load_config(None).admin == AdminConfig(emails=(), session_hours=12)
    path = write(tmp_path, '[admin]\nemails = ["Ada@example.com"]\nsession_hours = 720\n')
    assert load_config(path).admin == AdminConfig(emails=("ada@example.com",), session_hours=720)

    monkeypatch.setenv("SINGLETREE_ADMIN__EMAILS", "bob@example.com, Cleo@Example.com ")
    monkeypatch.setenv("SINGLETREE_ADMIN__SESSION_HOURS", "1")

    admin = load_config(path).admin
    assert admin.emails == ("bob@example.com", "cleo@example.com")
    assert admin.session_hours == 1


@pytest.mark.parametrize(
    ("option", "says"),
    [
        ("session_hours = 0", "admin.session_hours: Input should be greater"),
        ("session_hours = 721", "admin.session_hours: Input should be less"),
        ('emails = ["ada"]', "admin.emails: .*not an email address: 'ada'"),
        ('emails = ["ada@example.com,bob@example.com"]', "admin.emails: .*not an email address"),
    ],
)
def test_a_bad_option_of_the_admin_page_is_named(tmp_path: Path, option: str, says: str) -> None:
    with pytest.raises(ConfigError, match=says):
        load_config(write(tmp_path, f"[admin]\n{option}\n"))


OIDC = """
auth = "oidc"

[oidc]
issuer = "https://accounts.example.com"
client_id = "singletree"
public_url = "HTTPS://Singletree.Example.com:443/"
"""


def test_sign_in_through_a_provider_is_set_in_a_file_or_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write(tmp_path, OIDC)
    oidc = load_config(path).oidc
    assert oidc.public_url == "https://singletree.example.com"
    assert (oidc.require_verified_email, oidc.session_hours) == (True, 12)
    assert (oidc.client_secret_env, oidc.allowed_domains, oidc.allowed_emails) == (None, (), ())

    monkeypatch.setenv("SINGLETREE_OIDC__ALLOWED_DOMAINS", "Example.com, @other.org")
    monkeypatch.setenv("SINGLETREE_OIDC__ALLOWED_EMAILS", "Ada@example.com")
    monkeypatch.setenv("SINGLETREE_OIDC__REQUIRE_VERIFIED_EMAIL", "false")
    monkeypatch.setenv("SINGLETREE_OIDC__PUBLIC_URL", "http://[::1]:8642")

    oidc = load_config(path).oidc

    assert oidc.allowed_domains == ("example.com", "other.org")
    assert oidc.allowed_emails == ("ada@example.com",)
    assert (oidc.require_verified_email, oidc.public_url) == (False, "http://[::1]:8642")


def test_an_identity_provider_has_to_be_named(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as raised:
        load_config(write(tmp_path, 'auth = "oidc"\n'))

    message = str(raised.value)
    for option in ("issuer", "client_id", "public_url"):
        assert f'oidc.{option}: required with auth = "oidc"' in message


@pytest.mark.parametrize(
    ("option", "says"),
    [
        ('issuer = "http://accounts.example.com"', "oidc.issuer: .*an https address"),
        ('issuer = "accounts.example.com"', "oidc.issuer: .*an https address"),
        ('public_url = "https://example.com/singletree"', "oidc.public_url: .*without a path"),
        ('public_url = "singletree.example.com"', "oidc.public_url: "),
        ('public_url = "https://example.com:http"', "oidc.public_url: "),
        ('allowed_emails = ["ada"]', "oidc.allowed_emails: .*not an email address: 'ada'"),
        ('allowed_domains = ["a b.example"]', "oidc.allowed_domains: .*not a domain"),
        ('provider_name = ""', "oidc.provider_name: "),
        ("session_hours = 721", "oidc.session_hours: Input should be less"),
        ('client_secret = "s"', "oidc.client_secret: there is no such option"),
    ],
)
def test_a_bad_option_of_the_identity_provider_is_named(
    tmp_path: Path, option: str, says: str
) -> None:
    with pytest.raises(ConfigError, match=says):
        load_config(write(tmp_path, f"[oidc]\n{option}\n"))


def test_a_missing_file_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"cannot read .*nowhere\.toml: No such file"):
        load_config(tmp_path / "nowhere.toml")


def test_invalid_toml_is_reported_with_its_position(tmp_path: Path) -> None:
    path = write(tmp_path, 'port = 9000\nhost = "unterminated\n')

    with pytest.raises(ConfigError, match=r"singletree\.toml is not valid TOML: .*line 2"):
        load_config(path)


def test_every_bad_option_in_a_file_is_named(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        port = "eighty"
        role = "both"
        workers = 4

        [[endpoints]]
        name = "default"

        [limits]
        requests_per_min = 5
        """,
    )

    with pytest.raises(ConfigError) as raised:
        load_config(path)

    message = str(raised.value)
    assert "port: Input should be a valid integer" in message
    assert "(got 'eighty')" in message
    assert "role: Input should be 'all', 'api' or 'worker' (got 'both')" in message
    assert "workers: there is no such option" in message
    assert "endpoints.0.base_url: required" in message
    assert "endpoints.0.model: required" in message
    assert "limits.requests_per_min: there is no such option" in message


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("SINGLETREE_PROT", "9000", "SINGLETREE_PROT: there is no option prot"),
        ("SINGLETREE_LIMITS__RPM", "5", "SINGLETREE_LIMITS__RPM: there is no option limits.rpm"),
        ("SINGLETREE_PORT__X", "1", "SINGLETREE_PORT__X: port has no options of its own"),
        ("SINGLETREE_PORT", "eighty", "port: Input should be a valid integer"),
        ("SINGLETREE_ENDPOINTS", "[{]", "SINGLETREE_ENDPOINTS: not a valid JSON array"),
        ("SINGLETREE_ENDPOINTS", '[{"name": "x"}]', "endpoints.0.base_url: required"),
        ("SINGLETREE_AUTH", "password", "auth: Input should be 'api_key', 'none' or 'oidc'"),
    ],
)
def test_a_bad_environment_override_is_reported(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, message: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError) as raised:
        load_config(None)

    assert message in str(raised.value)


def test_an_override_cannot_reach_into_a_value_the_file_made_scalar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write(tmp_path, 'limits = "none"\n')
    monkeypatch.setenv("SINGLETREE_LIMITS__REQUESTS_PER_MINUTE", "5")

    with pytest.raises(ConfigError, match="limits is not a section"):
        load_config(path)


def test_values_out_of_range_are_reported_together(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        port = 70000
        lease_s = 0
        worker_concurrency = -1

        [limits]
        requests_per_minute = 0
        """,
    )

    with pytest.raises(ConfigError) as raised:
        load_config(path)

    message = str(raised.value)
    assert "port: Input should be less than 65536 (got 70000)" in message
    assert "lease_s: Input should be greater than 0 (got 0)" in message
    assert "worker_concurrency: Input should be greater than 0 (got -1)" in message
    assert "limits.requests_per_minute: Input should be greater than 0 (got 0)" in message


@pytest.mark.parametrize(
    "option",
    [
        "port = 0",
        "lease_s = -1.5",
        "worker_concurrency = 0",
        "limits.max_active_sessions_per_tenant = 0",
        "limits.max_queue_per_endpoint = 0",
        "limits.max_message_chars = -1",
    ],
)
def test_every_count_and_duration_must_be_positive(tmp_path: Path, option: str) -> None:
    with pytest.raises(ConfigError, match=option.split(" = ")[0] + ": Input should be greater"):
        load_config(write(tmp_path, option + "\n"))


def test_two_endpoints_cannot_share_a_name(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        [[endpoints]]
        name = "a"
        base_url = "http://one"
        model = "m"

        [[endpoints]]
        name = "a"
        base_url = "http://two"
        model = "m"
        """,
    )

    with pytest.raises(ConfigError, match="endpoints: more than one is named a"):
        load_config(path)


def endpoints(**fallbacks: str | None) -> str:
    """One table per name, each with that fallback."""
    return "".join(
        f'[[endpoints]]\nname = "{name}"\nbase_url = "http://{name}"\nmodel = "m"\n'
        + (f'fallback = "{fallback}"\n' if fallback else "")
        for name, fallback in fallbacks.items()
    )


def test_an_endpoint_can_name_another_as_its_fallback(tmp_path: Path) -> None:
    config = load_config(write(tmp_path, endpoints(a="b", b="c", c=None, d="b")))

    assert [each.fallback for each in config.endpoints] == ["b", "c", None, "b"]


def test_a_fallback_has_to_be_an_endpoint(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="the fallback of a is b, and no endpoint has that name"):
        load_config(write(tmp_path, endpoints(a="b")))


@pytest.mark.parametrize(
    ("fallbacks", "circle"),
    [
        ({"a": "a"}, "a -> a"),
        ({"b": "a", "a": "b"}, "a -> b -> a"),
        ({"x": "c", "c": "b", "b": "a", "a": "c"}, "a -> c -> b -> a"),
    ],
)
def test_fallbacks_that_go_in_a_circle_are_refused(
    tmp_path: Path, fallbacks: dict[str, str], circle: str
) -> None:
    with pytest.raises(ConfigError) as raised:
        load_config(write(tmp_path, endpoints(**fallbacks)))

    assert str(raised.value).count("circle") == 1
    assert f"endpoints: the fallbacks go in a circle: {circle}" in str(raised.value)


@pytest.mark.parametrize("role", ["api", "worker"])
@pytest.mark.parametrize("database_url", ["sqlite:///data/singletree.db", "memory://", None])
def test_half_a_server_is_refused_on_a_store_that_serves_one_process(
    tmp_path: Path, role: str, database_url: str | None
) -> None:
    store = f'database_url = "{database_url}"\n' if database_url else ""  # SQLite is the default

    with pytest.raises(ConfigError) as raised:
        load_config(write(tmp_path, f'role = "{role}"\n{store}'))

    message = str(raised.value)
    assert f'role: "{role}" runs half of the server' in message
    assert 'use role "all", or a postgresql:// database_url' in message


def test_a_role_set_from_the_environment_is_checked_against_the_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SINGLETREE_ROLE", "worker")

    with pytest.raises(ConfigError, match='role: "worker" runs half of the server'):
        load_config(None)


@pytest.mark.parametrize("role", ["all", "api", "worker"])
@pytest.mark.parametrize("scheme", ["postgresql", "postgres"])
def test_postgresql_serves_every_role(tmp_path: Path, role: str, scheme: str) -> None:
    path = write(tmp_path, f'role = "{role}"\ndatabase_url = "{scheme}://st:pw@db/st"\n')

    assert load_config(path).role == role


@pytest.mark.parametrize("database_url", ["sqlite:///data/singletree.db", "memory://"])
def test_a_whole_server_runs_on_any_store(tmp_path: Path, database_url: str) -> None:
    path = write(tmp_path, f'role = "all"\ndatabase_url = "{database_url}"\n')

    assert load_config(path).database_url == database_url


def test_problems_between_options_are_reported_together(tmp_path: Path) -> None:
    endpoint = '[[endpoints]]\nname = "a"\nbase_url = "http://one"\nmodel = "m"\n'

    with pytest.raises(ConfigError) as raised:
        load_config(write(tmp_path, f'role = "api"\n{endpoint}{endpoint}'))

    assert "endpoints: more than one is named a" in str(raised.value)
    assert 'role: "api" runs half of the server' in str(raised.value)


def test_a_database_password_is_never_echoed(tmp_path: Path) -> None:
    path = write(tmp_path, 'database_url = ["postgresql://st:hunter2@db/st"]\n')

    with pytest.raises(ConfigError) as raised:
        load_config(path)

    assert "database_url" in str(raised.value)
    assert "hunter2" not in str(raised.value)


def test_the_web_tools_are_set_in_a_file_or_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert load_config(None).web == WebConfig()
    path = write(
        tmp_path,
        """
        [web]
        fetch = true
        search_url = "HTTP://SearXNG:8080"
        allow_hosts = ["*.Example.com.", "bücher.example"]
        block_hosts = [".example.org", "[2606:4700:0:0:0:0:0:1111]", "203.0.113.7"]
        """,
    )

    web = load_config(path).web

    assert (web.fetch, web.search_url) == (True, "http://searxng:8080/")
    assert web.allow_hosts == ("example.com", "xn--bcher-kva.example")
    assert web.block_hosts == ("example.org", "2606:4700::1111", "203.0.113.7")

    monkeypatch.setenv("SINGLETREE_WEB__FETCH", "false")
    monkeypatch.setenv("SINGLETREE_WEB__PORTS", "80,8080")

    web = load_config(path).web
    assert (web.fetch, web.ports) == (False, (80, 8080))


@pytest.mark.parametrize(
    ("option", "says"),
    [
        ('search_url = "ftp://x"', "web.search_url: .*Only http and https"),
        ("ports = [0]", "web.ports.0: Input should be greater"),
        ('block_hosts = ["not a host"]', "web.block_hosts: .*not a name or an IP address"),
        ('allow_hosts = ["127.1"]', "web.allow_hosts: .*a number written in an unusual way"),
        ("timeout_s = 0", "web.timeout_s: Input should be greater"),
        ("max_bytes = 0", "web.max_bytes: Input should be greater"),
        ("max_concurrent = 0", "web.max_concurrent: Input should be greater"),
    ],
)
def test_a_bad_option_of_the_web_tools_is_named(tmp_path: Path, option: str, says: str) -> None:
    with pytest.raises(ConfigError, match=says):
        load_config(write(tmp_path, f"[web]\n{option}\n"))


def test_a_refused_search_address_is_not_printed_with_its_password(tmp_path: Path) -> None:
    path = write(tmp_path, '[web]\nsearch_url = "http://me:hunter2@search.example/"\n')

    with pytest.raises(ConfigError, match="user name or password") as refused:
        load_config(path)

    assert "hunter2" not in str(refused.value)
