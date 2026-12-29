"""A small identity provider for the tests: discovery, keys, the token and userinfo endpoints,
and what it does with a browser that was sent to it. Its tokens are signed with keys made here,
and nothing of it needs a network."""

from __future__ import annotations

import base64
import functools
import hashlib
import json
import secrets
import time
from collections import Counter
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

ISSUER = "https://id.example.com"
CLIENT_ID = "singletree"
CLIENT_SECRET = "a secret/with+signs=of~its:own"


@functools.cache
def key_number(number: int) -> rsa.RSAPrivateKey:
    """Making a key takes a moment, so the tests share a few."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _form(body: str) -> dict[str, str]:
    return {name: values[0] for name, values in parse_qs(body).items()}


class IdentityProvider:
    def __init__(self) -> None:
        self.person: dict[str, Any] = {
            "sub": "248289761001",
            "email": "Ada@Example.com",
            "email_verified": True,
            "name": "Ada Lovelace",
        }
        self.claims: dict[str, Any] = {}  # changes to the next ID tokens; None leaves one out
        self.userinfo: dict[str, Any] | None = None
        self.discovery: dict[str, Any] = {}  # changes to what discovery says
        self.client_secret: str | None = CLIENT_SECRET
        self.down = False
        self.asked: Counter[str] = Counter()  # requests, by path
        self.token_requests: list[dict[str, str]] = []
        self.sign: Callable[[dict[str, Any]], str] = self._signed
        self.signing_key = key_number(0)  # what tokens are signed with
        self.published_key = key_number(0)  # what the keys endpoint gives
        self.kid = "key-0"  # the id of the published key
        self.header_kid: str | None = None  # the id tokens name, when another
        self._codes: dict[str, dict[str, str]] = {}
        self.transport = httpx.MockTransport(self._handle)

    def rotate(self) -> None:
        """Take a new key into use."""
        self.signing_key = self.published_key = key_number(1)
        self.kid = "key-1"

    def authorize(self, url: str) -> str:
        """What the provider does with a browser sent to `url`, once the person at it has
        signed in: the address it sends the browser back to."""
        parts = urlsplit(url)
        assert f"{parts.scheme}://{parts.netloc}{parts.path}" == f"{ISSUER}/authorize"
        asked = _form(parts.query)
        assert asked["response_type"] == "code"
        assert asked["client_id"] == CLIENT_ID
        assert asked["scope"] == "openid email profile"
        assert asked["code_challenge_method"] == "S256"
        code = secrets.token_urlsafe(16)
        self._codes[code] = asked
        return f"{asked['redirect_uri']}?{urlencode({'code': code, 'state': asked['state']})}"

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("the provider is down", request=request)
        path = request.url.path
        self.asked[path] += 1
        if path == "/.well-known/openid-configuration":
            return httpx.Response(200, json=self._discovered())
        if path == "/keys":
            published = json.loads(RSAAlgorithm.to_jwk(self.published_key.public_key()))
            return httpx.Response(200, json={"keys": [published | {"kid": self.kid, "use": "sig"}]})
        if path == "/token":
            return self._token(request)
        if path == "/userinfo" and self.userinfo is not None:
            assert request.headers["authorization"] == "Bearer the-access-token"
            return httpx.Response(200, json=self.userinfo)
        return httpx.Response(404)

    def _discovered(self) -> dict[str, Any]:
        return {
            "issuer": ISSUER,
            "authorization_endpoint": f"{ISSUER}/authorize",
            "token_endpoint": f"{ISSUER}/token",
            "jwks_uri": f"{ISSUER}/keys",
            "userinfo_endpoint": f"{ISSUER}/userinfo",
        } | self.discovery

    def _token(self, request: httpx.Request) -> httpx.Response:
        form = _form(request.content.decode())
        self.token_requests.append(form)
        _, _, basic = request.headers.get("authorization", "").partition(" ")
        if basic:
            user, _, password = base64.b64decode(basic).decode().partition(":")
            shown = (unquote(user), unquote(password))
        else:
            shown = (form.get("client_id", ""), form.get("client_secret"))
        if shown != (CLIENT_ID, self.client_secret):
            return httpx.Response(401, json={"error": "invalid_client"})
        asked = self._codes.pop(form.get("code", ""), None)
        digest = hashlib.sha256(form.get("code_verifier", "").encode()).digest()
        if (
            asked is None
            or form.get("grant_type") != "authorization_code"
            or form.get("redirect_uri") != asked["redirect_uri"]
            or base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != asked["code_challenge"]
        ):
            return httpx.Response(400, json={"error": "invalid_grant"})
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": CLIENT_ID, "iat": now, "exp": now + 300}
        claims |= {"nonce": asked["nonce"], **self.person, **self.claims}
        kept = {name: value for name, value in claims.items() if value is not None}
        return httpx.Response(
            200,
            json={
                "access_token": "the-access-token",
                "token_type": "Bearer",
                "id_token": self.sign(kept),
            },
        )

    def _signed(self, claims: dict[str, Any]) -> str:
        kid = self.header_kid or self.kid
        return jwt.encode(claims, self.signing_key, algorithm="RS256", headers={"kid": kid})
