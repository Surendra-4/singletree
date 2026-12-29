"""Signing in through an identity provider: the flow, what is refused, and what a sign-in by
cookie may do. The provider is the one in idp.py."""

from __future__ import annotations

import contextlib
import io
import json
import logging
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest

from singletree import deletion
from singletree.config import AdminConfig, OidcConfig, ServerConfig
from singletree.logs import JsonFormatter
from singletree.protocols import SingletreeError
from singletree.server import stream as stream_module
from singletree.server.state import state_of
from singletree.store.memory import MemoryStore

from .harness import Harness, api_config, client_for, launch
from .idp import CLIENT_ID, CLIENT_SECRET, ISSUER, IdentityProvider, key_number
from .sse import open_stream
from .test_auth import routes_of, url_of

PUBLIC = "https://singletree.example.com"
ELSEWHERE = "https://evil.example.com"
SECRET_ENV = "TEST_OIDC_CLIENT_SECRET"
COOKIE = "__Host-singletree_session"
FLOW_COOKIE = "__Host-singletree_signin"
ADA = "ada@example.com"
OWN = {"Origin": PUBLIC}


class Clock:
    """The time of a store, which a test can move."""

    def __init__(self) -> None:
        self.ahead = timedelta()

    def now(self) -> datetime:
        return datetime.now(UTC) + self.ahead


@pytest.fixture(autouse=True)
def client_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SECRET_ENV, CLIENT_SECRET)


@pytest.fixture
def idp() -> IdentityProvider:
    return IdentityProvider()


def oidc_config(
    *,
    admins: tuple[str, ...] = (),
    cors_origins: tuple[str, ...] = (),
    **changes: Any,
) -> ServerConfig:
    fields: dict[str, Any] = {
        "issuer": ISSUER,
        "client_id": CLIENT_ID,
        "client_secret_env": SECRET_ENV,
        "provider_name": "Example",
        "public_url": PUBLIC,
    }
    return api_config(
        auth="oidc",
        oidc=OidcConfig(**(fields | changes)),
        admin=AdminConfig(emails=admins),
        cors_origins=cors_origins,
    )


@contextlib.asynccontextmanager
async def serving(
    idp: IdentityProvider, *, store: MemoryStore | None = None, **changes: Any
) -> AsyncIterator[Harness]:
    async with launch(
        config=oidc_config(**changes), store=store, idp_transport=idp.transport
    ) as harness:
        yield harness


def browser(harness: Harness, base_url: str = PUBLIC) -> httpx.AsyncClient:
    """A client that keeps cookies and sends no key, as a browser does."""
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=harness.app), base_url=base_url)


async def begin(client: httpx.AsyncClient, return_to: str | None = None) -> str:
    """Start a sign-in and return the address at the provider that the browser is sent to."""
    params = {} if return_to is None else {"return_to": return_to}
    response = await client.get("/v1/auth/login", params=params)
    assert response.status_code == 303, response.text
    return response.headers["location"]


async def sign_in(
    client: httpx.AsyncClient, idp: IdentityProvider, return_to: str | None = None
) -> httpx.Response:
    """The whole way there and back; what the callback answers."""
    return await client.get(idp.authorize(await begin(client, return_to)))


def reason(response: httpx.Response) -> str:
    """The reason code with which the interface is told that a sign-in did not work."""
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    address, _, code = location.partition("?signin_error=")
    assert address == f"{PUBLIC}/", location
    return code


def is_signed_in(client: httpx.AsyncClient) -> bool:
    return COOKIE in client.cookies


def change_config(harness: Harness, config: ServerConfig) -> None:
    """As a restart with another configuration would, for the routes that are there already."""
    state_of(harness.app).runtime = replace(harness.runtime, config=config)


# ---- the flow


async def test_how_to_sign_in_is_told_to_anyone(idp: IdentityProvider) -> None:
    async with serving(idp) as harness:
        response = await browser(harness).get("/v1/auth/config")

    assert response.status_code == 200
    assert response.json() == {"auth": "oidc", "provider": "Example"}
    assert idp.asked == {}  # nothing is asked of the provider until somebody signs in


async def test_a_person_signs_in_and_works_in_a_tenant_of_their_own(idp: IdentityProvider) -> None:
    async with serving(idp) as harness:
        person = browser(harness)
        assert (await person.get("/v1/auth/me")).status_code == 401

        start = await person.get("/v1/auth/login", params={"return_to": "/#/new"})
        asked = parse_qs(urlsplit(start.headers["location"]).query)
        back = await person.get(idp.authorize(start.headers["location"]))

        assert start.status_code == 303
        assert asked["redirect_uri"] == [f"{PUBLIC}/v1/auth/callback"]
        assert asked["state"][0].startswith("ststate_")
        assert len(asked["nonce"][0]) >= 32
        assert (back.status_code, back.headers["location"]) == (303, f"{PUBLIC}/#/new")
        assert back.headers["cache-control"] == "no-store"
        me = (await person.get("/v1/auth/me")).json()
        tenant = await harness.store.get_tenant(me["tenant_id"])
        assert tenant is not None
        assert (tenant.name, tenant.email) == ("Ada Lovelace", ADA)
        assert me == {
            "email": ADA,
            "name": "Ada Lovelace",
            "tenant_id": tenant.id,
            "expires_at": me["expires_at"],
        }
        lasts = datetime.fromisoformat(me["expires_at"]) - datetime.now(UTC)
        assert abs(lasts - timedelta(hours=12)) < timedelta(minutes=1)

        made = await person.post("/v1/sessions", headers=OWN)
        listed = (await person.get("/v1/sessions")).json()["sessions"]

        assert (made.status_code, made.json()["tenant_id"]) == (201, tenant.id)
        assert [session["id"] for session in listed] == [made.json()["id"]]
        assert (await person.get("/v1/meta")).json()["auth"] == "oidc"


async def test_one_person_is_one_tenant_from_any_browser(idp: IdentityProvider) -> None:
    async with serving(idp) as harness:
        first, second = browser(harness), browser(harness)
        await sign_in(first, idp)
        idp.person["email"] = " ADA@example.com "
        await sign_in(second, idp)

        ids = {(await client.get("/v1/auth/me")).json()["tenant_id"] for client in (first, second)}
        tenants = await harness.store.list_tenants()

    assert len(ids) == 1
    assert [tenant.email for tenant in tenants] == [None, ADA]


async def test_a_tenant_made_beforehand_with_the_address_is_the_persons(
    idp: IdentityProvider,
) -> None:
    async with serving(idp) as harness:
        made = await harness.store.create_tenant("analysts", email="Ada@Example.com")
        person = browser(harness)
        await sign_in(person, idp)

        me = (await person.get("/v1/auth/me")).json()

    assert (me["tenant_id"], me["name"]) == (made.id, "Ada Lovelace")


async def test_signing_in_again_ends_what_the_browser_was_signed_in_with(
    idp: IdentityProvider,
) -> None:
    async with serving(idp) as harness:
        person = browser(harness)
        await sign_in(person, idp)
        first = person.cookies[COOKIE]
        await sign_in(person, idp)

        assert person.cookies[COOKIE] != first
        assert await harness.store.get_browser_session(first) is None
        assert len(await harness.store.list_browser_sessions()) == 1


async def test_two_tabs_of_a_browser_can_both_sign_in(idp: IdentityProvider) -> None:
    async with serving(idp) as harness:
        person = browser(harness)
        first = idp.authorize(await begin(person))
        second = idp.authorize(await begin(person))

        answers = [await person.get(first), await person.get(second)]

    assert [answer.headers["location"] for answer in answers] == [f"{PUBLIC}/"] * 2


@pytest.mark.parametrize(
    ("name", "kept"),
    [
        ("Ada\n\tLovelace\x1b", "Ada Lovelace"),
        ("local", ADA),  # the tenant a server without keys works in is not for the taking
        ("", ADA),
        (None, ADA),
    ],
)
async def test_the_name_of_a_new_tenant_is_one_line_that_is_nobody_elses(
    idp: IdentityProvider, name: str | None, kept: str
) -> None:
    idp.person["name"] = name
    async with serving(idp) as harness:
        person = browser(harness)
        await sign_in(person, idp)

        tenant = await harness.store.get_tenant(
            (await person.get("/v1/auth/me")).json()["tenant_id"]
        )

    assert tenant is not None
    assert tenant.name == kept


@pytest.mark.parametrize(
    "return_to",
    [
        "https://evil.example.com/",
        "//evil.example.com",
        "/\\evil.example.com",
        "/\t/evil.example.com",
        "evil.example.com",
        "javascript:alert(1)",
        "/a b",
        "",
        "/" + "a" * 3000,
    ],
)
async def test_a_sign_in_never_leads_to_another_site(idp: IdentityProvider, return_to: str) -> None:
    async with serving(idp) as harness:
        back = await sign_in(browser(harness), idp, return_to)

    assert (back.status_code, back.headers["location"]) == (303, f"{PUBLIC}/")


@pytest.mark.parametrize("return_to", ["/admin", "/#/s/ses_1", "/?a=1#/new"])
async def test_a_sign_in_leads_back_to_where_it_began(
    idp: IdentityProvider, return_to: str
) -> None:
    async with serving(idp) as harness:
        back = await sign_in(browser(harness), idp, return_to)

    assert back.headers["location"] == f"{PUBLIC}{return_to}"


# ---- the host it begins at


async def test_a_sign_in_begun_under_another_name_is_moved_to_the_public_one(
    idp: IdentityProvider,
) -> None:
    async with serving(idp) as harness:
        person = browser(harness, "https://other.example.com")
        asked = {"return_to": "/#/s/ses_1", "choose": "1"}

        moved = await person.get("/v1/auth/login", params=asked)

        to = urlsplit(moved.headers["location"])
        assert (moved.status_code, f"{to.scheme}://{to.netloc}") == (303, PUBLIC)
        assert to.path == "/v1/auth/login"
        sent = {name: [value] for name, value in asked.items()}
        assert parse_qs(to.query) == sent | {"moved": ["1"]}
        # Nothing has begun yet, at the provider or here.
        assert "set-cookie" not in moved.headers
        assert idp.asked == {}
        assert not harness.store._pending_sign_ins

        start = await person.get(moved.headers["location"])
        back = await person.get(idp.authorize(start.headers["location"]))

    assert back.headers["location"] == f"{PUBLIC}/#/s/ses_1"
    assert is_signed_in(person)


async def test_a_sign_in_is_moved_once_at_most(idp: IdentityProvider) -> None:
    """A proxy that passes on a name of its own: every request seems to be for another host."""
    async with serving(idp) as harness:
        person = browser(harness)
        inner = {"Host": "127.0.0.1:8642"}

        first = await person.get("/v1/auth/login", headers=inner)
        second = await person.get(first.headers["location"], headers=inner)

    assert first.headers["location"] == f"{PUBLIC}/v1/auth/login?moved=1"
    assert second.headers["location"].startswith(f"{ISSUER}/authorize?")


@pytest.mark.parametrize(
    "host",
    ["singletree.example.com:8443", "SINGLETREE.Example.COM", "singletree.example.com."],
    ids=["another port", "in capitals", "with a dot at its end"],
)
async def test_the_public_host_however_it_is_written_is_not_moved(
    idp: IdentityProvider, host: str
) -> None:
    async with serving(idp) as harness:
        response = await browser(harness).get("/v1/auth/login", headers={"Host": host})

    assert response.headers["location"].startswith(f"{ISSUER}/authorize?")


# ---- which account


@pytest.mark.parametrize(
    ("choose", "prompt"), [(None, None), ("1", ["select_account"]), ("0", None)]
)
async def test_the_provider_offers_its_accounts_when_the_sign_in_asks_for_that(
    idp: IdentityProvider, choose: str | None, prompt: list[str] | None
) -> None:
    params = {} if choose is None else {"choose": choose}
    async with serving(idp) as harness:
        response = await browser(harness).get("/v1/auth/login", params=params)

    assert parse_qs(urlsplit(response.headers["location"]).query).get("prompt") == prompt


# ---- where a failure is told


@pytest.mark.parametrize(
    ("return_to", "back"),
    [
        ("/admin", "/admin?signin_error=not_allowed"),
        ("/#/s/ses_1", "/?signin_error=not_allowed#/s/ses_1"),
        ("/?a=1#/new", "/?a=1&signin_error=not_allowed#/new"),
        ("/admin?signin_error=cancelled&a=1", "/admin?a=1&signin_error=not_allowed"),
        ("https://evil.example.com/", "/?signin_error=not_allowed"),
    ],
)
async def test_a_sign_in_that_fails_leads_back_to_where_it_began(
    idp: IdentityProvider, return_to: str, back: str
) -> None:
    async with serving(idp, allowed_domains=("other.org",)) as harness:
        response = await sign_in(browser(harness), idp, return_to)

    assert (response.status_code, response.headers["location"]) == (303, f"{PUBLIC}{back}")


async def test_a_sign_in_that_fails_before_the_provider_leads_back_too(
    idp: IdentityProvider,
) -> None:
    idp.down = True
    async with serving(idp) as harness:
        response = await browser(harness).get("/v1/auth/login", params={"return_to": "/admin"})

    assert response.headers["location"] == f"{PUBLIC}/admin?signin_error=provider_unavailable"


# ---- the state


async def test_a_state_works_once(idp: IdentityProvider) -> None:
    async with serving(idp) as harness:
        person = browser(harness)
        back = idp.authorize(await begin(person))
        assert (await person.get(back)).headers["location"] == f"{PUBLIC}/"

        again = await person.get(back)

    assert reason(again) == "invalid_state"


@pytest.mark.parametrize("query", ["", "code=x", "code=x&state=ststate_wrong", "state="])
async def test_a_callback_without_the_state_of_a_sign_in_signs_nobody_in(
    idp: IdentityProvider, query: str
) -> None:
    async with serving(idp) as harness:
        person = browser(harness)
        await begin(person)

        response = await person.get(f"/v1/auth/callback?{query}")

    assert reason(response) == "invalid_state"
    assert not is_signed_in(person)
    assert idp.token_requests == []


async def test_a_sign_in_ends_only_in_the_browser_that_began_it(idp: IdentityProvider) -> None:
    """Or one person could have another finish it, and work as them without knowing."""
    async with serving(idp) as harness:
        attacker, victim = browser(harness), browser(harness)
        back = idp.authorize(await begin(attacker))

        without_a_cookie = await victim.get(back)
        await begin(victim)
        with_their_own = await victim.get(back)
        by_the_one_who_began = await attacker.get(back)

    assert reason(without_a_cookie) == reason(with_their_own) == "invalid_state"
    assert not is_signed_in(victim)
    assert by_the_one_who_began.headers["location"] == f"{PUBLIC}/"


async def test_a_state_expires(idp: IdentityProvider) -> None:
    clock = Clock()
    async with serving(idp, store=MemoryStore(now=clock.now)) as harness:
        person = browser(harness)
        back = idp.authorize(await begin(person))
        clock.ahead = timedelta(seconds=601)

        response = await person.get(back)

    assert reason(response) == "invalid_state"


# ---- the ID token


def now_and(seconds: int) -> int:
    return int(time.time()) + seconds


@pytest.mark.parametrize(
    "claims",
    [
        lambda: {"nonce": "that of another sign-in"},
        lambda: {"nonce": None},
        lambda: {"aud": "another-client"},
        lambda: {"aud": [CLIENT_ID, "another-client"]},
        lambda: {"azp": "another-client"},
        lambda: {"iss": "https://other.example.com"},
        lambda: {"exp": now_and(-120), "iat": now_and(-600)},
        lambda: {"exp": None},
        lambda: {"sub": None},
    ],
    ids=[
        "another nonce",
        "no nonce",
        "another audience",
        "two audiences without azp",
        "another azp",
        "another issuer",
        "expired",
        "never expires",
        "no subject",
    ],
)
async def test_an_id_token_that_is_not_for_this_sign_in_is_refused(
    idp: IdentityProvider, claims: Any
) -> None:
    idp.claims = claims()
    async with serving(idp) as harness:
        person = browser(harness)

        response = await sign_in(person, idp)

        assert reason(response) == "invalid_token"
        assert not is_signed_in(person)
        assert len(await harness.store.list_tenants()) == 1  # and nobody got a tenant


@pytest.mark.parametrize(
    "claims",
    [
        lambda: {"exp": now_and(-30)},  # within what the clocks may differ by
        lambda: {"aud": [CLIENT_ID]},
        lambda: {"aud": [CLIENT_ID, "another-client"], "azp": CLIENT_ID},
    ],
    ids=["just expired", "a list of one audience", "two audiences, made for this one"],
)
async def test_an_id_token_within_the_rules_is_taken(idp: IdentityProvider, claims: Any) -> None:
    idp.claims = claims()
    async with serving(idp) as harness:
        person = browser(harness)
        await sign_in(person, idp)

    assert is_signed_in(person)


async def test_a_token_signed_by_another_key_is_refused(idp: IdentityProvider) -> None:
    idp.signing_key = key_number(1)  # under the id of the published one
    async with serving(idp) as harness:
        response = await sign_in(browser(harness), idp)

    assert reason(response) == "invalid_token"


@pytest.mark.parametrize(
    "forge",
    [
        lambda claims: jwt.encode(claims, None, algorithm="none"),
        lambda claims: jwt.encode(claims, "k" * 64, algorithm="HS256", headers={"kid": "key-0"}),
        lambda claims: "not a token",
    ],
    ids=["unsigned", "signed with a shared secret", "not a token"],
)
async def test_a_token_without_a_public_key_signature_is_refused(
    idp: IdentityProvider, forge: Any
) -> None:
    idp.sign = forge
    async with serving(idp) as harness:
        response = await sign_in(browser(harness), idp)

    assert reason(response) == "invalid_token"


async def test_a_new_key_of_the_provider_is_fetched_once(idp: IdentityProvider) -> None:
    async with serving(idp) as harness:
        await sign_in(browser(harness), idp)
        await sign_in(browser(harness), idp)
        assert (idp.asked["/.well-known/openid-configuration"], idp.asked["/keys"]) == (1, 1)

        idp.rotate()
        person = browser(harness)
        await sign_in(person, idp)

        assert is_signed_in(person)
        assert idp.asked["/keys"] == 2

        idp.header_kid = "nowhere"
        response = await sign_in(browser(harness), idp)

    assert reason(response) == "invalid_token"
    assert idp.asked["/keys"] == 3


# ---- who is let in


async def test_an_unverified_address_is_refused(idp: IdentityProvider) -> None:
    idp.person["email_verified"] = False
    async with serving(idp) as harness:
        response = await sign_in(browser(harness), idp)

        assert reason(response) == "email_not_verified"
        assert len(await harness.store.list_tenants()) == 1


@pytest.mark.parametrize("says", [False, None, "false"])
async def test_an_unverified_address_is_taken_where_the_operator_says_so(
    idp: IdentityProvider, says: object
) -> None:
    idp.person["email_verified"] = says
    async with serving(idp, require_verified_email=False) as harness:
        person = browser(harness)
        await sign_in(person, idp)

        assert (await person.get("/v1/auth/me")).json()["email"] == ADA


async def test_a_verified_mark_written_as_text_counts(idp: IdentityProvider) -> None:
    idp.person["email_verified"] = "true"
    async with serving(idp) as harness:
        person = browser(harness)
        await sign_in(person, idp)

    assert is_signed_in(person)


@pytest.mark.parametrize(
    ("domains", "emails", "address", "let_in"),
    [
        (("example.com",), (), ADA, True),
        (("@Example.COM",), (), ADA, True),
        (("other.org",), (), ADA, False),
        (("ample.com",), (), ADA, False),
        (("example.com",), (), "ada@sub.example.com", False),
        (("other.org",), (ADA,), ADA, True),
        ((), ("bob@example.com",), ADA, False),
        ((), ("Ada@Example.com",), ADA, True),
    ],
)
async def test_only_a_listed_address_or_domain_is_let_in(
    idp: IdentityProvider,
    domains: tuple[str, ...],
    emails: tuple[str, ...],
    address: str,
    let_in: bool,
) -> None:
    idp.person["email"] = address
    async with serving(idp, allowed_domains=domains, allowed_emails=emails) as harness:
        person = browser(harness)

        response = await sign_in(person, idp)

    assert is_signed_in(person) == let_in
    if not let_in:
        assert reason(response) == "not_allowed"


async def test_a_list_changed_after_a_sign_in_ends_it(idp: IdentityProvider) -> None:
    async with serving(idp) as harness:
        person = browser(harness)
        await sign_in(person, idp)

        change_config(harness, oidc_config(allowed_emails=("bob@example.com",)))

        assert (await person.get("/v1/auth/me")).status_code == 401
        assert (await person.get("/v1/sessions")).status_code == 401


async def test_a_sign_in_ended_by_a_changed_list_does_not_come_back(
    idp: IdentityProvider,
) -> None:
    store = MemoryStore()
    async with serving(idp, store=store) as harness:
        person = browser(harness)
        await sign_in(person, idp)
        token = person.cookies[COOKIE]
    async with serving(idp, store=store, allowed_domains=("other.org",)):
        pass

    async with serving(idp, store=store) as harness:
        response = await browser(harness).get(
            "/v1/auth/me", headers={"Cookie": f"{COOKIE}={token}"}
        )

    assert response.status_code == 401


@pytest.mark.parametrize(
    "email",
    [None, "", "not an address", 7, "ada\u017f@example.com", "ada@\u212aelvin.example"],
    ids=["none", "empty", "not one", "a number", "a long s", "a kelvin sign"],
)
async def test_a_provider_that_gives_no_usable_address_signs_nobody_in(
    idp: IdentityProvider, email: object
) -> None:
    idp.person["email"] = email
    async with serving(idp) as harness:
        response = await sign_in(browser(harness), idp)

    assert reason(response) == "no_email"


async def test_what_the_id_token_leaves_out_is_asked_of_the_userinfo_endpoint(
    idp: IdentityProvider,
) -> None:
    subject = idp.person["sub"]
    idp.person = {"sub": subject}
    idp.userinfo = {"sub": subject, "email": ADA, "email_verified": True, "name": "Ada"}
    async with serving(idp) as harness:
        person = browser(harness)
        await sign_in(person, idp)

        me = (await person.get("/v1/auth/me")).json()

    assert (me["email"], me["name"]) == (ADA, "Ada")


@pytest.mark.parametrize(
    ("userinfo", "says"),
    [
        ({"sub": "somebody else", "email": ADA, "email_verified": True}, "no_email"),
        (None, "no_email"),
    ],
    ids=["about somebody else", "not answering"],
)
async def test_a_userinfo_answer_that_cannot_be_used_adds_nothing(
    idp: IdentityProvider, userinfo: dict[str, Any] | None, says: str
) -> None:
    idp.person = {"sub": idp.person["sub"]}
    idp.userinfo = userinfo
    async with serving(idp) as harness:
        response = await sign_in(browser(harness), idp)

    assert reason(response) == says


async def test_userinfo_does_not_verify_another_address(idp: IdentityProvider) -> None:
    del idp.person["email_verified"]
    idp.userinfo = {"sub": idp.person["sub"], "email": "eve@example.com", "email_verified": True}
    async with serving(idp) as harness:
        response = await sign_in(browser(harness), idp)

    assert reason(response) == "email_not_verified"


# ---- the cookie


def cookie_set(response: httpx.Response, name: str) -> tuple[str, set[str]]:
    """The value and the attributes, in lower case, of the cookie this answer sets."""
    (header,) = [
        header
        for header in response.headers.get_list("set-cookie")
        if header.startswith(f"{name}=")
    ]
    value, *attributes = header.split(";")
    return value.partition("=")[2], {attribute.strip().lower() for attribute in attributes}


async def test_the_cookies_are_for_this_host_alone_and_hidden_from_scripts(
    idp: IdentityProvider,
) -> None:
    async with serving(idp) as harness:
        person = browser(harness)
        start = await person.get("/v1/auth/login")
        back = await person.get(idp.authorize(start.headers["location"]))

        flow, flow_attributes = cookie_set(start, FLOW_COOKIE)
        token, attributes = cookie_set(back, COOKIE)

        hidden = {"httponly", "path=/", "samesite=lax", "secure"}
        assert flow_attributes == hidden | {"max-age=600"}
        assert attributes == hidden | {"max-age=43200"}
        assert flow.startswith("stflow_")
        assert token.startswith("stsignin_")
        stored = repr(vars(harness.store))
        assert flow not in stored
        assert token not in stored


async def test_over_http_on_this_machine_the_cookie_is_not_marked_secure(
    idp: IdentityProvider,
) -> None:
    public = "http://127.0.0.1:8642"
    async with serving(idp, public_url=public) as harness:
        person = browser(harness, public)
        back = await sign_in(person, idp)

        _, attributes = cookie_set(back, "singletree_session")
        me = await person.get("/v1/auth/me")

    assert back.headers["location"] == f"{public}/"
    assert attributes == {"httponly", "path=/", "samesite=lax", "max-age=43200"}
    assert me.status_code == 200


# ---- what a sign-in by cookie may do


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Origin": ELSEWHERE},
        {"Origin": "null"},
        {"Origin": "http://singletree.example.com"},
        {"Origin": "https://singletree.example.com:8443"},
        {"Sec-Fetch-Site": "cross-site", "Origin": PUBLIC},
        {"Sec-Fetch-Site": "same-site"},
        {"Sec-Fetch-Site": "none"},
    ],
    ids=[
        "no header",
        "another site",
        "no origin to speak of",
        "another scheme",
        "another port",
        "cross-site",
        "a neighbouring host",
        "no page",
    ],
)
async def test_no_route_that_changes_something_takes_a_cookie_from_another_page(
    idp: IdentityProvider, headers: dict[str, str]
) -> None:
    async with serving(idp) as harness:
        person = browser(harness)
        await sign_in(person, idp)
        session_id = (await person.post("/v1/sessions", headers=OWN)).json()["id"]
        changing = {
            (method, path)
            for method, path in routes_of(harness.app)
            if method not in ("GET", "HEAD")
            and path.startswith("/v1/")
            and not path.startswith("/v1/admin/")  # these take no cookie but the sign-in's
        }
        assert ("POST", "/v1/auth/logout") in changing
        assert ("DELETE", "/v1/sessions/{session_id}") in changing

        answers = {}
        for method, path in changing:
            url = url_of(path.replace("{session_id}", session_id))
            answer = await person.request(method, url, headers=headers)
            answers[method, path] = (answer.status_code, answer.json()["error"]["kind"])

        assert answers == dict.fromkeys(changing, (403, "signin_cross_origin"))
        # Reading is as before: another site's page cannot see what is answered.
        read = await person.get("/v1/sessions", headers=headers)
        assert [session["id"] for session in read.json()["sessions"]] == [session_id]


@pytest.mark.parametrize(
    "headers",
    [{"Origin": PUBLIC}, {"Sec-Fetch-Site": "same-origin"}],
    ids=["by its origin", "by what the browser says"],
)
async def test_the_deployments_own_pages_may_change_things(
    idp: IdentityProvider, headers: dict[str, str]
) -> None:
    async with serving(idp) as harness:
        person = browser(harness)
        await sign_in(person, idp)

        made = await person.post("/v1/sessions", headers=headers)

    assert made.status_code == 201


async def test_a_request_with_an_api_key_is_not_asked_where_it_comes_from(
    idp: IdentityProvider,
) -> None:
    foreign = {"Origin": ELSEWHERE, "Sec-Fetch-Site": "cross-site"}
    async with serving(idp) as harness:
        made = await harness.client.post("/v1/sessions", headers=foreign)
        person = browser(harness)
        await sign_in(person, idp)
        key = {"Authorization": f"Bearer {harness.secret}"}
        keyed = await person.post("/v1/sessions", headers=key | foreign)
        wrong = await person.get("/v1/sessions", headers={"Authorization": "Bearer st_wrong"})

    assert (made.status_code, made.json()["tenant_id"]) == (201, harness.tenant_id)
    assert (keyed.status_code, keyed.json()["tenant_id"]) == (201, harness.tenant_id)
    assert wrong.status_code == 401  # a key that does not work is not passed over for the cookie


async def test_no_other_origin_is_allowed_to_send_credentials(idp: IdentityProvider) -> None:
    async with serving(idp, cors_origins=("*",)) as harness:
        person = browser(harness)
        await sign_in(person, idp)
        preflight = await person.options(
            "/v1/sessions",
            headers={"Origin": ELSEWHERE, "Access-Control-Request-Method": "POST"},
        )
        read = await person.get("/v1/sessions", headers={"Origin": ELSEWHERE})
        changed = await person.post("/v1/sessions", headers={"Origin": ELSEWHERE})

    for answer in (preflight, read, changed):
        assert "access-control-allow-credentials" not in answer.headers
    assert changed.status_code == 403


# ---- the end of a sign-in


async def test_signing_out_ends_the_session_and_takes_the_cookie_back(
    idp: IdentityProvider,
) -> None:
    async with serving(idp) as harness:
        person = browser(harness)
        await sign_in(person, idp)
        token = person.cookies[COOKIE]

        out = await person.post("/v1/auth/logout", headers=OWN)

        assert (out.status_code, out.content) == (204, b"")
        _, attributes = cookie_set(out, COOKIE)
        assert {"max-age=0", "secure", "path=/", "httponly"} <= attributes
        assert not is_signed_in(person)
        old = {"Cookie": f"{COOKIE}={token}"}
        assert (await browser(harness).get("/v1/auth/me", headers=old)).status_code == 401
        again = await browser(harness).post("/v1/auth/logout", headers=old | OWN)
        assert again.status_code == 401
        assert "set-cookie" not in again.headers  # or another site could sign a person out


async def test_a_sign_in_expires(idp: IdentityProvider) -> None:
    clock = Clock()
    async with serving(idp, store=MemoryStore(now=clock.now), session_hours=2) as harness:
        person = browser(harness)
        await sign_in(person, idp)
        clock.ahead = timedelta(hours=2, seconds=-30)
        before = await person.get("/v1/sessions")
        clock.ahead = timedelta(hours=2, seconds=1)
        after = await person.get("/v1/sessions")

    assert (before.status_code, after.status_code) == (200, 401)
    assert after.json()["error"] == {
        "kind": "unauthorized",
        "message": "sign in, or send a valid API key as 'Authorization: Bearer <key>'",
    }


async def test_deleting_a_tenant_ends_its_sign_ins(idp: IdentityProvider) -> None:
    async with serving(idp) as harness:
        person = browser(harness)
        await sign_in(person, idp)
        first = (await person.get("/v1/auth/me")).json()["tenant_id"]

        await deletion.delete_tenant(harness.store, harness.sandboxes, first)

        assert (await person.get("/v1/auth/me")).status_code == 401
        await sign_in(person, idp)
        assert (await person.get("/v1/auth/me")).json()["tenant_id"] != first


async def test_an_open_stream_ends_with_the_sign_in_that_opened_it(
    idp: IdentityProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stream_module, "PING_INTERVAL_S", 0.01)
    async with serving(idp) as harness:
        person = browser(harness)
        await sign_in(person, idp)
        token = person.cookies[COOKIE]
        session_id = (await person.post("/v1/sessions", headers=OWN)).json()["id"]
        url = f"/v1/sessions/{session_id}/stream?after=1"
        cookie = {"cookie": f"{COOKIE}={token}"}

        async with open_stream(harness.app, url, secret=None, headers=cookie) as stream:
            assert (await stream.frame()).comment == "ping"
            await harness.store.delete_browser_session(token)

            frame = await stream.frame()
            while frame.comment == "ping":
                frame = await stream.frame()

            assert frame.event == "error"
            assert frame.data["error"] == {
                "kind": "unauthorized",
                "message": "sign in, or send a valid API key as 'Authorization: Bearer <key>'",
            }
            assert await stream.ended()


# ---- the admin page


async def admin_login(client: httpx.AsyncClient, **headers: str) -> httpx.Response:
    return await client.post("/v1/admin/login", json={}, headers=headers or OWN)


async def test_an_admin_who_is_signed_in_gets_the_page_without_a_link(
    idp: IdentityProvider,
) -> None:
    async with serving(idp, admins=(ADA,)) as harness:
        person = browser(harness)
        await sign_in(person, idp)
        # The cookie itself opens nothing there.
        assert (await person.get("/v1/admin/overview")).status_code == 401

        answer = await admin_login(person)

        assert answer.status_code == 200
        body = answer.json()
        assert set(body) == {"token", "email", "expires_at"}
        assert body["email"] == ADA
        assert body["token"].startswith("stadmin_")
        admin = client_for(harness.app, body["token"], base_url=PUBLIC)
        assert (await admin.get("/v1/admin/me")).json()["email"] == ADA
        overview = (await admin.get("/v1/admin/overview")).json()
        assert overview["server"]["auth"] == "oidc"
        assert harness.store._admin_codes == {}  # no code is left behind
        metrics = (await admin.get("/metrics")).text.splitlines()
        assert 'singletree_admin_signins_total{outcome="ok"} 1.0' in metrics


async def test_a_person_who_is_not_an_admin_gets_no_admin_session(idp: IdentityProvider) -> None:
    async with serving(idp, admins=("bob@example.com",)) as harness:
        person = browser(harness)
        await sign_in(person, idp)

        answers = [await admin_login(person) for _ in range(31)]

        assert await harness.store.list_admin_sessions() == []
    assert answers[0].status_code == 403
    assert answers[0].json()["error"] == {
        "kind": "not_admin",
        "message": "this account may not open the admin page",
    }
    assert answers[-1].json()["error"]["kind"] == "auth_rate_limited"


async def test_an_unverified_address_opens_no_admin_page(idp: IdentityProvider) -> None:
    idp.person["email_verified"] = False
    async with serving(idp, admins=(ADA,), require_verified_email=False) as harness:
        person = browser(harness)
        await sign_in(person, idp)
        assert is_signed_in(person)

        answer = await admin_login(person)

    assert (answer.status_code, answer.json()["error"]["kind"]) == (403, "not_admin")


async def test_an_admin_taken_off_the_list_after_signing_in_is_out(idp: IdentityProvider) -> None:
    async with serving(idp, admins=(ADA,)) as harness:
        person = browser(harness)
        await sign_in(person, idp)
        token = (await admin_login(person)).json()["token"]

        change_config(harness, oidc_config(admins=("bob@example.com",)))

        admin = client_for(harness.app, token, base_url=PUBLIC)
        assert (await admin.get("/v1/admin/me")).status_code == 401
        assert (await admin_login(person)).status_code == 403


async def test_the_admin_sign_in_by_cookie_takes_it_from_the_own_pages_only(
    idp: IdentityProvider,
) -> None:
    async with serving(idp, admins=(ADA,)) as harness:
        person = browser(harness)
        await sign_in(person, idp)

        answer = await admin_login(person, Origin=ELSEWHERE)

        kind = answer.json()["error"]["kind"]
        assert (answer.status_code, kind) == (403, "signin_cross_origin")
        assert await harness.store.list_admin_sessions() == []


async def test_without_a_sign_in_or_a_link_there_is_no_admin_session(
    idp: IdentityProvider,
) -> None:
    async with serving(idp, admins=(ADA,)) as harness:
        anyone = await admin_login(browser(harness))
        with_a_key = await admin_login(harness.client)
        code, _ = await harness.store.create_admin_code(ADA, ttl_s=60)
        by_link = await browser(harness).post("/v1/admin/login", json={"code": code})

    for answer in (anyone, with_a_key):
        assert (answer.status_code, answer.json()["error"]["kind"]) == (401, "unauthorized")
    assert by_link.status_code == 200


# ---- without an identity provider


@pytest.mark.parametrize("auth", ["api_key", "none"])
async def test_without_a_provider_there_is_nothing_to_sign_in_to(auth: str) -> None:
    async with launch(config=api_config(auth=auth)) as harness:
        anyone = client_for(harness.app, None, base_url="http://127.0.0.1:8642")
        how = await anyone.get("/v1/auth/config")
        others = [
            await anyone.get("/v1/auth/login"),
            await anyone.get("/v1/auth/callback"),
            await anyone.get("/v1/auth/me"),
            await anyone.post("/v1/auth/logout"),
        ]

    assert how.json() == {"auth": auth, "provider": None}
    assert [answer.status_code for answer in others] == [404] * 4


async def test_a_sign_in_cookie_says_nothing_to_a_server_with_keys_only(
    idp: IdentityProvider,
) -> None:
    store = MemoryStore()
    async with serving(idp, store=store) as harness:
        person = browser(harness)
        await sign_in(person, idp)
        token = person.cookies[COOKIE]

    async with launch(store=store) as harness:
        response = await browser(harness).get(
            "/v1/sessions", headers={"Cookie": f"{COOKIE}={token}"}
        )

    assert response.status_code == 401
    assert response.json()["error"]["message"] == (
        "send a valid API key as 'Authorization: Bearer <key>'"
    )


async def test_the_admin_sign_in_still_needs_a_code_without_a_provider() -> None:
    async with launch(config=api_config(admin=AdminConfig(emails=(ADA,)))) as harness:
        response = await client_for(harness.app, None).post("/v1/admin/login", json={})

    assert response.status_code == 422
    assert response.json()["error"] == {
        "kind": "invalid_request",
        "message": "body.code: Field required",
    }


# ---- limits and faults


async def test_sign_ins_begun_too_often_from_one_address_are_refused(
    idp: IdentityProvider,
) -> None:
    async with serving(idp) as harness:
        person = browser(harness)
        for _ in range(30):
            await begin(person)

        response = await person.get("/v1/auth/login")

        assert reason(response) == "rate_limited"
        assert len(harness.store._pending_sign_ins) == 30


async def test_failed_sign_ins_are_limited_by_address_and_a_good_one_still_works(
    idp: IdentityProvider,
) -> None:
    async with serving(idp) as harness:
        person = browser(harness)
        back = idp.authorize(await begin(person))
        for _ in range(30):
            assert reason(await person.get("/v1/auth/callback")) == "invalid_state"

        limited = await person.get("/v1/auth/callback")
        good = await person.get(back)

    assert reason(limited) == "rate_limited"
    assert good.headers["location"] == f"{PUBLIC}/"
    assert is_signed_in(person)


async def test_a_provider_that_cannot_be_reached_is_said_to_be(idp: IdentityProvider) -> None:
    async with serving(idp) as harness:
        person = browser(harness)
        idp.down = True
        at_the_start = await person.get("/v1/auth/login")
        idp.down = False
        back = idp.authorize(await begin(person))
        idp.down = True
        on_the_way_back = await person.get(back)

    assert reason(at_the_start) == reason(on_the_way_back) == "provider_unavailable"


@pytest.mark.parametrize(
    "discovery",
    [
        {"issuer": "https://other.example.com"},
        {"token_endpoint": "http://id.example.com/token"},
        {"authorization_endpoint": "javascript:alert(1)"},
        {"jwks_uri": None},
    ],
    ids=["another issuer", "a token endpoint in the clear", "no web address", "no keys"],
)
async def test_a_discovery_document_that_cannot_be_trusted_is_refused(
    idp: IdentityProvider, discovery: dict[str, Any]
) -> None:
    idp.discovery = discovery
    async with serving(idp) as harness:
        response = await browser(harness).get("/v1/auth/login")

    assert reason(response) == "provider_unavailable"


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        ("error=access_denied", "cancelled"),
        ("error=server_error", "provider_error"),
        ("code=not-one", "provider_error"),
        ("", "provider_error"),
    ],
)
async def test_what_the_provider_refuses_is_passed_on(
    idp: IdentityProvider, answer: str, says: str
) -> None:
    async with serving(idp) as harness:
        person = browser(harness)
        sent_as = parse_qs(urlsplit(await begin(person)).query)["state"][0]

        response = await person.get(f"/v1/auth/callback?state={sent_as}&{answer}")

    assert reason(response) == says
    assert not is_signed_in(person)


async def test_a_public_client_proves_itself_with_pkce_alone(idp: IdentityProvider) -> None:
    idp.client_secret = None
    async with serving(idp, client_secret_env=None) as harness:
        person = browser(harness)
        await sign_in(person, idp)

    assert is_signed_in(person)
    (form,) = idp.token_requests
    assert form["client_id"] == CLIENT_ID
    assert "client_secret" not in form
    assert len(form["code_verifier"]) >= 43


async def test_the_secret_goes_in_the_body_to_a_provider_that_wants_it_there(
    idp: IdentityProvider,
) -> None:
    idp.discovery = {"token_endpoint_auth_methods_supported": ["client_secret_post"]}
    async with serving(idp) as harness:
        person = browser(harness)
        await sign_in(person, idp)

    assert is_signed_in(person)
    assert idp.token_requests[0]["client_secret"] == CLIENT_SECRET


async def test_a_server_whose_client_secret_is_not_set_does_not_start(
    idp: IdentityProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(SECRET_ENV)

    with pytest.raises(SingletreeError, match=f"{SECRET_ENV}, which is not set"):
        async with serving(idp):
            pass


# ---- what is said about it


@pytest.fixture
def log() -> Iterator[io.StringIO]:
    written = io.StringIO()
    handler = logging.StreamHandler(written)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("singletree")
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    yield written
    logger.setLevel(level)
    logger.removeHandler(handler)


async def test_sign_ins_are_counted_and_logged_and_no_secret_is_logged(
    idp: IdentityProvider, log: io.StringIO
) -> None:
    async with serving(idp) as harness:
        person = browser(harness)
        start = await begin(person)
        back = idp.authorize(start)
        await person.get(back)
        await person.get(back)
        idp.person["email_verified"] = False
        await sign_in(browser(harness), idp)

        metrics = (await harness.client.get("/metrics")).text.splitlines()

    lines = [json.loads(line) for line in log.getvalue().splitlines()]
    signins = [line for line in lines if line["message"] == "sign-in"]
    assert [(line.get("email"), line["outcome"]) for line in signins] == [
        (ADA, "ok"),
        (None, "invalid_state"),
        (None, "email_not_verified"),
    ]
    assert all(line["request_id"].startswith("req_") for line in signins)
    counted = {"ok": 1, "invalid_state": 1, "email_not_verified": 1, "not_allowed": 0}
    for name, count in counted.items():
        assert f'singletree_signins_total{{outcome="{name}"}} {count}.0' in metrics
    query = parse_qs(urlsplit(back).query)
    secrets = [person.cookies[COOKIE], person.cookies[FLOW_COOKIE], CLIENT_SECRET]
    secrets += [query["code"][0], query["state"][0], idp.token_requests[0]["code_verifier"]]
    for secret in secrets:
        assert secret not in log.getvalue()


async def test_a_server_that_lets_anyone_in_says_so_at_start(
    idp: IdentityProvider, log: io.StringIO
) -> None:
    async with serving(idp, require_verified_email=False, public_url="http://inside.example"):
        pass
    open_to_all = log.getvalue()
    log.seek(0)
    log.truncate()
    async with serving(idp, allowed_domains=("example.com",)):
        pass

    assert "anyone Example vouches for may sign in" in open_to_all
    assert "require_verified_email is false" in open_to_all
    assert "public_url is not https" in open_to_all
    assert "sign in" not in log.getvalue()
