"""Who is signing in: the upstream identity providers.

distill is the OAuth server that agent platforms talk to; to learn *who* the person is, it
sends them to their identity provider (authorization code flow with PKCE) and reads back a
verified identity:

* **google**, **microsoft**, generic **oidc**: the ID token from the token endpoint. It comes
  straight from the provider over TLS, which OpenID Connect accepts in place of a signature
  check (Core 3.1.3.7); distill still checks issuer, audience and the nonce it sent.
* **github**: the verified primary email from the API.
* **local**: a one-click page for the person at this computer (loopback only) -- for
  individuals running their own factory, and for testing without a provider.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx

from ..config import SignInProvider
from ..errors import DistillError


class SignInError(DistillError):
    pass


@dataclass
class Identity:
    email: str
    name: str
    provider: str
    verified: bool
    domain: str
    org_verified_domain: str | None = None
    """The domain the provider vouches the account belongs to as an organization account
    (Google Workspace ``hd``); None when it only vouches for the address."""
    tenant: str | None = None
    """Microsoft tenant id (``tid``)."""
    extra: dict[str, Any] = field(default_factory=dict)


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _jwt_claims(token: str) -> dict[str, Any]:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        out: dict[str, Any] = json.loads(base64.urlsafe_b64decode(payload))
        return out
    except (IndexError, ValueError) as e:
        raise SignInError("the identity provider returned an unreadable ID token") from e


def _secret(p: SignInProvider) -> str:
    if not p.client_secret_env:
        raise SignInError(f"sign-in with {p.label}: set client_secret_env")
    v = os.environ.get(p.client_secret_env, "")
    if not v:
        raise SignInError(f"sign-in with {p.label}: the environment variable "
                          f"{p.client_secret_env} is empty")
    return v


@dataclass
class Endpoints:
    authorize: str
    token: str
    issuer: str | None
    scope: str


_DISCOVERY: dict[str, Endpoints] = {}


def endpoints(p: SignInProvider, http: httpx.Client | None = None) -> Endpoints:
    if p.type == "google":
        return Endpoints("https://accounts.google.com/o/oauth2/v2/auth",
                         "https://oauth2.googleapis.com/token", "https://accounts.google.com",
                         "openid email profile")
    if p.type == "microsoft":
        base = f"https://login.microsoftonline.com/{p.tenant}"
        return Endpoints(f"{base}/oauth2/v2.0/authorize", f"{base}/oauth2/v2.0/token", None,
                         "openid email profile")
    if p.type == "github":
        return Endpoints("https://github.com/login/oauth/authorize",
                         "https://github.com/login/oauth/access_token", None,
                         "read:user user:email")
    if p.type == "oidc":
        if not p.issuer:
            raise SignInError("an oidc sign-in provider needs issuer")
        if p.issuer not in _DISCOVERY:
            client = http or httpx.Client(timeout=15)
            d = client.get(p.issuer.rstrip("/") + "/.well-known/openid-configuration").json()
            _DISCOVERY[p.issuer] = Endpoints(d["authorization_endpoint"], d["token_endpoint"],
                                             d.get("issuer", p.issuer), "openid email profile")
        return _DISCOVERY[p.issuer]
    raise SignInError(f"no upstream endpoints for {p.type}")


def authorize_url(p: SignInProvider, redirect_uri: str, state: str, nonce: str,
                  challenge: str, http: httpx.Client | None = None) -> str:
    e = endpoints(p, http)
    q = {"client_id": p.client_id, "redirect_uri": redirect_uri, "response_type": "code",
         "scope": e.scope, "state": state, "code_challenge": challenge,
         "code_challenge_method": "S256"}
    if p.type != "github":
        q["nonce"] = nonce
    if p.type == "google":
        q["prompt"] = "select_account"
    return f"{e.authorize}?{urlencode(q)}"


def finish(p: SignInProvider, code: str, redirect_uri: str, verifier: str, nonce: str,
           http: httpx.Client | None = None) -> Identity:
    """Exchange the provider's code and return the verified identity."""
    client = http or httpx.Client(timeout=20)
    e = endpoints(p, client)
    r = client.post(e.token, headers={"Accept": "application/json"}, data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
        "client_id": p.client_id, "client_secret": _secret(p), "code_verifier": verifier})
    if r.status_code != 200:
        raise SignInError(f"{p.label} refused the sign-in ({r.status_code}): {r.text[:200]}")
    tok = r.json()
    if p.type == "github":
        return _github(client, tok.get("access_token", ""))
    claims = _jwt_claims(tok.get("id_token", ""))
    if claims.get("aud") != p.client_id and p.client_id not in (claims.get("aud") or []):
        raise SignInError("the ID token was not issued for this factory")
    if claims.get("nonce") != nonce:
        raise SignInError("the sign-in response does not match this request")
    if p.type == "microsoft":
        if not str(claims.get("iss", "")).startswith("https://login.microsoftonline.com/"):
            raise SignInError("unexpected ID token issuer")
    elif e.issuer and claims.get("iss") != e.issuer:
        raise SignInError("unexpected ID token issuer")
    email = str(claims.get("email") or claims.get("preferred_username") or "").lower()
    if "@" not in email:
        raise SignInError(f"{p.label} did not share an email address")
    verified = bool(claims.get("email_verified", p.type == "microsoft"))
    return Identity(
        email=email, name=str(claims.get("name") or email), provider=p.type, verified=verified,
        domain=email.rsplit("@", 1)[1],
        org_verified_domain=(str(claims["hd"]).lower() if claims.get("hd") else None),
        tenant=str(claims["tid"]) if claims.get("tid") else None,
        extra={"sub": claims.get("sub")})


def _github(client: httpx.Client, token: str) -> Identity:
    h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    user = client.get("https://api.github.com/user", headers=h).json()
    emails = client.get("https://api.github.com/user/emails", headers=h).json()
    primary = next((m for m in emails if m.get("primary") and m.get("verified")), None)
    if primary is None:
        raise SignInError("GitHub did not share a verified primary email")
    email = str(primary["email"]).lower()
    return Identity(email=email, name=str(user.get("name") or user.get("login") or email),
                    provider="github", verified=True, domain=email.rsplit("@", 1)[1],
                    extra={"login": user.get("login")})
