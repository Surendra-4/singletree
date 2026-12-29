"""The identity provider of `auth = "oidc"` as this server deals with it: OpenID Connect's
authorization code flow with PKCE.

What the provider says about itself (discovery) and the keys it signs with are fetched when
they are first needed and kept for an hour. Nothing the provider sends is believed before the
ID token's signature, issuer, audience, expiry and nonce have been checked.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import time
from collections.abc import Callable
from typing import Any, NamedTuple
from urllib.parse import quote

import httpx
import jwt
from pydantic import BaseModel, ValidationError

from singletree.config import OidcConfig, is_protected_url
from singletree.emails import compared, is_email
from singletree.protocols import SingletreeError

logger = logging.getLogger(__name__)

CALLBACK_PATH = "/v1/auth/callback"
_SCOPE = "openid email profile"
# Signatures with a public key only: with one of a shared secret, or none, whoever knows the
# client secret, or anyone, could write a token.
_ALGORITHMS = (
    *("RS256", "RS384", "RS512"),
    *("PS256", "PS384", "PS512"),
    *("ES256", "ES384", "ES512"),
    "EdDSA",
)
_KEPT_S = 3600.0
_LEEWAY_S = 60  # how far the two clocks may differ
_TIMEOUT_S = 10.0
_NAME_CHARS = 200


class SignInFailed(Exception):
    """A sign-in that goes no further. `reason` is one of the codes the interface gets (see
    `metrics.SIGNIN_OUTCOMES`); `detail` is for the log, and holds no secret."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


class Identity(NamedTuple):
    email: str  # in the form `emails.compared` gives
    name: str  # as the provider has it, on one line; empty when it gives none
    verified: bool  # the provider says the address is this person's


class _Discovery(BaseModel):
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    userinfo_endpoint: str | None = None
    token_endpoint_auth_methods_supported: tuple[str, ...] = ("client_secret_basic",)


class _Keys(BaseModel):
    keys: tuple[dict[str, Any], ...]


class _Tokens(BaseModel):
    id_token: str
    access_token: str | None = None


def client_secret(config: OidcConfig) -> str | None:
    """The secret in the variable `client_secret_env` names, or None for a public client."""
    if config.client_secret_env is None:
        return None
    secret = os.environ.get(config.client_secret_env)
    if not secret:
        raise SingletreeError(
            f"oidc.client_secret_env names the environment variable {config.client_secret_env}, "
            "which is not set"
        )
    return secret


class Provider:
    def __init__(
        self,
        config: OidcConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._secret = client_secret(config)
        self._http = httpx.AsyncClient(
            headers={"Accept": "application/json"}, timeout=_TIMEOUT_S, transport=transport
        )
        self._monotonic = monotonic
        self._discovery: tuple[_Discovery, float] | None = None  # and until when it is kept
        self._keys: tuple[_Keys, float] | None = None

    @property
    def redirect_uri(self) -> str:
        """Where the provider sends a browser back to: what is registered with it."""
        return f"{self._config.public_url}{CALLBACK_PATH}"

    async def close(self) -> None:
        await self._http.aclose()

    async def authorization_url(
        self, *, state: str, nonce: str, verifier: str, choose: bool
    ) -> str:
        """Where the browser goes to sign in. With `choose`, the provider is asked to have the
        person pick an account, not to take the one it knows; a provider may ignore that."""
        discovery = await self._discovered()
        digest = hashlib.sha256(verifier.encode()).digest()
        asked = {
            "response_type": "code",
            "client_id": self._config.client_id,
            "redirect_uri": self.redirect_uri,
            "scope": _SCOPE,
            "state": state,
            "nonce": nonce,
            "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
            "code_challenge_method": "S256",
        }
        if choose:
            asked["prompt"] = "select_account"
        return str(httpx.URL(discovery.authorization_endpoint).copy_merge_params(asked))

    async def identify(self, code: str, *, nonce: str, verifier: str) -> Identity:
        """Who signed in: the code is exchanged for an ID token, which is checked."""
        discovery = await self._discovered()
        tokens = await self._exchange(discovery, code, verifier)
        claims = await self._checked(discovery, tokens.id_token, nonce)
        return _identity(await self._completed(discovery, claims, tokens.access_token))

    async def _discovered(self) -> _Discovery:
        now = self._monotonic()
        if self._discovery is not None and now < self._discovery[1]:
            return self._discovery[0]
        url = f"{self._config.issuer.rstrip('/')}/.well-known/openid-configuration"
        try:
            found = _Discovery.model_validate(await self._fetch(url))
        except ValidationError as error:
            raise SignInFailed("provider_unavailable", f"{url}: {error}") from None
        if found.issuer != self._config.issuer:
            raise SignInFailed(
                "provider_unavailable",
                f"the provider calls itself {found.issuer!r} and oidc.issuer is "
                f"{self._config.issuer!r}: set it to what the provider says",
            )
        endpoints = (
            found.authorization_endpoint,
            found.token_endpoint,
            found.jwks_uri,
            found.userinfo_endpoint,
        )
        if not all(endpoint is None or is_protected_url(endpoint) for endpoint in endpoints):
            raise SignInFailed("provider_unavailable", f"{url} names an address without https")
        self._discovery = found, now + _KEPT_S
        return found

    async def _fetch(self, url: str, *, token: str | None = None) -> Any:
        headers = {} if token is None else {"Authorization": f"Bearer {token}"}
        try:
            response = await self._http.get(url, headers=headers)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise SignInFailed("provider_unavailable", f"{url}: {error}") from None

    async def _exchange(self, discovery: _Discovery, code: str, verifier: str) -> _Tokens:
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_uri,
            "code_verifier": verifier,
        }
        client_id, secret = self._config.client_id, self._secret
        auth: httpx.BasicAuth | None = None
        if secret is None:
            data["client_id"] = client_id
        elif "client_secret_basic" in discovery.token_endpoint_auth_methods_supported:
            auth = httpx.BasicAuth(quote(client_id, safe=""), quote(secret, safe=""))
        else:
            data |= {"client_id": client_id, "client_secret": secret}
        try:
            response = await self._http.post(
                discovery.token_endpoint, data=data, auth=auth or httpx.USE_CLIENT_DEFAULT
            )
        except httpx.HTTPError as error:
            raise SignInFailed("provider_unavailable", f"token endpoint: {error!r}") from None
        if response.status_code >= httpx.codes.INTERNAL_SERVER_ERROR:
            raise SignInFailed(
                "provider_unavailable", f"token endpoint answered {response.status_code}"
            )
        if response.status_code != httpx.codes.OK:
            raise SignInFailed(
                "provider_error",
                f"token endpoint answered {response.status_code} {_error_of(response)}",
            )
        try:
            return _Tokens.model_validate_json(response.content)
        except ValidationError:
            # The answer can hold tokens, so nothing of it goes to the log.
            raise SignInFailed("provider_error", "token endpoint gave no ID token") from None

    async def _key(self, discovery: _Discovery, kid: object) -> dict[str, Any]:
        """The provider's key of this id. An id that is not among the keys kept has them
        fetched once more: the provider may have taken a new key into use."""
        now = self._monotonic()
        if self._keys is not None and now < self._keys[1]:
            found = _pick(self._keys[0], kid)
            if found is not None:
                return found
        try:
            keys = _Keys.model_validate(await self._fetch(discovery.jwks_uri))
        except ValidationError as error:
            raise SignInFailed("provider_unavailable", f"{discovery.jwks_uri}: {error}") from None
        self._keys = keys, now + _KEPT_S
        found = _pick(keys, kid)
        if found is None:
            raise SignInFailed("invalid_token", f"the provider has no signing key {kid!r}")
        return found

    async def _checked(self, discovery: _Discovery, token: str, nonce: str) -> dict[str, Any]:
        """The claims of an ID token that the provider signed, for this client and this
        sign-in, and that has not expired."""
        client_id = self._config.client_id
        try:
            header = jwt.get_unverified_header(token)
            algorithm = header.get("alg")
            if algorithm not in _ALGORITHMS:
                raise SignInFailed("invalid_token", f"signed with {algorithm!r}")
            key = jwt.PyJWK(await self._key(discovery, header.get("kid")), algorithm=algorithm)
            claims: dict[str, Any] = jwt.decode(
                token,
                key.key,
                algorithms=[algorithm],
                audience=client_id,
                issuer=self._config.issuer,
                leeway=_LEEWAY_S,
                options={"require": ["iss", "sub", "aud", "exp", "iat"]},
            )
        except (jwt.PyJWTError, ValueError, TypeError) as error:
            raise SignInFailed("invalid_token", str(error)) from None
        # A token made for several clients has to say that this one is the one it is for.
        audiences = claims["aud"]
        shared = isinstance(audiences, list) and len(audiences) > 1
        if claims.get("azp", None if shared else client_id) != client_id:
            raise SignInFailed("invalid_token", "made for another client (azp)")
        if claims.get("nonce") != nonce:
            raise SignInFailed("invalid_token", "the nonce is not that of this sign-in")
        return claims

    async def _completed(
        self, discovery: _Discovery, claims: dict[str, Any], access_token: str | None
    ) -> dict[str, Any]:
        """The claims with what the ID token leaves out of who the person is: some providers
        give the email address, or whether it is verified, only at their userinfo endpoint."""
        if "email" in claims and "email_verified" in claims:
            return claims
        if discovery.userinfo_endpoint is None or access_token is None:
            return claims
        try:
            said = await self._fetch(discovery.userinfo_endpoint, token=access_token)
        except SignInFailed as failed:
            logger.warning("the userinfo endpoint did not answer", extra={"detail": failed.detail})
            return claims
        if not isinstance(said, dict) or said.get("sub") != claims["sub"]:
            logger.warning("the userinfo endpoint answered about somebody else")
            return claims
        added = {
            name: said[name]
            for name in ("email", "email_verified", "name", "preferred_username")
            if name in said
        }
        if "email" in claims and said.get("email") != claims["email"]:
            added.pop("email_verified", None)  # it speaks of another address
        return added | claims


def _pick(keys: _Keys, kid: object) -> dict[str, Any] | None:
    """The signing key of this id; a token that names none means the only one there is."""
    signing = [key for key in keys.keys if key.get("use", "sig") == "sig"]
    if kid is None:
        return signing[0] if len(signing) == 1 else None
    return next((key for key in signing if key.get("kid") == kid), None)


def _identity(claims: dict[str, Any]) -> Identity:
    address = claims.get("email")
    if not (isinstance(address, str) and is_email(compared(address))):
        raise SignInFailed("no_email", "the provider gave no email address")
    # Folding case turns some letters into ASCII ones (a long s into s), and the address of one
    # person would then be taken for that of another.
    if any(not letter.isascii() and letter.casefold().isascii() for letter in address):
        raise SignInFailed("no_email", f"{address!r} could be taken for another address")
    name = str(claims.get("name") or claims.get("preferred_username") or "")
    line = " ".join("".join(c if c.isprintable() else " " for c in name).split())
    return Identity(
        email=compared(address),
        name=line[:_NAME_CHARS],
        verified=claims.get("email_verified") in (True, "true"),
    )


def _error_of(response: httpx.Response) -> str:
    """The `error` code of an OAuth error answer, for the log."""
    try:
        said = response.json()
    except ValueError:
        return ""
    return repr(said.get("error"))[:100] if isinstance(said, dict) else ""
