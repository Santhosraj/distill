"""distill as an OAuth authorization server for MCP clients (Claude Code, claude.ai, Codex ...).

The MCP SDK provides the protocol endpoints -- discovery (RFC 8414 / 9728), dynamic client
registration (RFC 7591), /authorize with PKCE, /token, /revoke. This module supplies what is
specific to distill:

* **storage** of clients, pending sign-ins, codes and tokens (in the index; secrets only as
  SHA-256 hashes);
* **sign-in** by sending the person to their identity provider (:mod:`.identity`);
* **access rules**: who may sign in and which groups they get (:func:`access_for`),
  re-evaluated whenever a token is refreshed, so removing someone takes effect within an
  access token's lifetime.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from dataclasses import dataclass
from typing import Any

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from ..app import App
from ..config import AuthConfig, SignInProvider
from ..model import ADMIN
from .identity import Identity

PENDING_TTL = 600
CODE_TTL = 300
SCOPE = "distill"


def h(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


@dataclass
class Access:
    groups: list[str]
    reviewer: bool


def access_for(cfg: AuthConfig, ident: Identity, reviewer_group: str) -> Access | None:
    """Whether this identity may use the factory, and with which groups (None: refused)."""
    email = ident.email.lower()
    owners = {e.lower() for e in cfg.owners}
    emails = {e.lower() for e in cfg.allow_emails} | owners
    if not ident.verified:
        return None
    if ident.provider == "microsoft" and not _microsoft_tenant_ok(cfg, ident):
        return None

    def domain_ok(d: str) -> bool:
        d = d.lower()
        if ident.domain != d:
            return False
        if ident.provider == "google":   # a Workspace account of that organization
            return ident.org_verified_domain == d
        if ident.provider == "microsoft":  # tenant already checked above
            return True
        return ident.provider in ("github", "oidc", "local")

    allowed = email in emails or any(domain_ok(d) for d in cfg.allow_domains)
    if not allowed:
        return None
    groups = set(cfg.default_groups)
    for rule in cfg.groups:
        if email in {e.lower() for e in rule.emails} or any(domain_ok(d) for d in rule.domains):
            groups.update(rule.groups)
    if email in owners:
        groups.update({reviewer_group, ADMIN})
    return Access(sorted(groups), reviewer_group in groups or ADMIN in groups)


def _microsoft_tenant_ok(cfg: AuthConfig, ident: Identity) -> bool:
    tenants = set(cfg.microsoft_tenants)
    ms = next((p for p in cfg.sign_in if p.type == "microsoft"), None)
    if ms is not None and ms.tenant not in ("common", "organizations", "consumers"):
        tenants.add(ms.tenant)
    # Microsoft's email claim is only trustworthy for accounts of tenants you name.
    return bool(tenants) and ident.tenant in tenants


class DistillOAuthProvider:
    """The SDK's ``OAuthAuthorizationServerProvider`` for distill."""

    def __init__(self, app: App, issuer: str) -> None:
        self.app = app
        self.cfg = app.cfg.auth
        self.issuer = issuer.rstrip("/")

    @property
    def idx(self) -> Any:
        return self.app.index

    # -- clients (dynamic registration) -----------------------------------------------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        data = self.idx.oauth_get("client", client_id)
        return OAuthClientInformationFull.model_validate(data) if data else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        self.idx.oauth_put("client", str(client_info.client_id),
                           client_info.model_dump(mode="json", exclude_none=True))

    # -- authorize: send the person to sign in ----------------------------------------------

    async def authorize(self, client: OAuthClientInformationFull,
                        params: AuthorizationParams) -> str:
        if not self.cfg.sign_in:
            raise AuthorizeError("unauthorized_client", "sign-in is not configured")
        state = secrets.token_urlsafe(24)
        self.idx.oauth_put("pending", h(state), {
            "client_id": client.client_id, "params": params.model_dump(mode="json"),
            "web": False}, time.time() + PENDING_TTL)
        if len(self.cfg.sign_in) == 1:
            return f"{self.issuer}/auth/start/0?req={state}"
        return f"{self.issuer}/auth/choose?req={state}"

    def start_web(self, next_path: str = "/") -> str:
        state = secrets.token_urlsafe(24)
        self.idx.oauth_put("pending", h(state), {"web": True, "next": next_path},
                           time.time() + PENDING_TTL)
        return state

    def pending(self, state: str) -> dict[str, Any] | None:
        return self.idx.oauth_get("pending", h(state), time.time())  # type: ignore[no-any-return]

    def provider(self, i: int) -> SignInProvider:
        if not 0 <= i < len(self.cfg.sign_in):
            raise AuthorizeError("invalid_request", "no such sign-in option")
        return self.cfg.sign_in[i]

    def complete(self, state: str, ident: Identity) -> tuple[str, Access | None, dict[str, Any]]:
        """After the person signed in: returns where to send their browser, their access (None
        if refused), and the pending request."""
        pend = self.pending(state)
        if pend is None:
            raise AuthorizeError("invalid_request", "this sign-in expired; start again")
        self.idx.oauth_delete("pending", h(state))
        access = access_for(self.cfg, ident, self.app.cfg.review.reviewer_group)
        if access is None or pend.get("web"):
            return "", access, pend
        params = pend["params"]
        code = secrets.token_urlsafe(32)
        self.idx.oauth_put("code", h(code), {
            "client_id": pend["client_id"], "code_challenge": params["code_challenge"],
            "redirect_uri": params["redirect_uri"],
            "redirect_uri_provided_explicitly": params["redirect_uri_provided_explicitly"],
            "scopes": params.get("scopes") or [SCOPE], "resource": params.get("resource"),
            "subject": ident.email, "identity": ident.__dict__,
            "expires_at": time.time() + CODE_TTL}, time.time() + CODE_TTL)
        return construct_redirect_uri(str(params["redirect_uri"]), code=code,
                                      state=params.get("state")), access, pend

    # -- codes and tokens -------------------------------------------------------------------

    async def load_authorization_code(self, client: OAuthClientInformationFull,
                                      authorization_code: str) -> AuthorizationCode | None:
        d = self.idx.oauth_get("code", h(authorization_code), time.time())
        if d is None or d["client_id"] != client.client_id:
            return None
        return AuthorizationCode(
            code=authorization_code, scopes=d["scopes"], expires_at=d["expires_at"],
            client_id=d["client_id"], code_challenge=d["code_challenge"],
            redirect_uri=d["redirect_uri"],
            redirect_uri_provided_explicitly=d["redirect_uri_provided_explicitly"],
            resource=d.get("resource"), subject=d["subject"])

    async def exchange_authorization_code(self, client: OAuthClientInformationFull,
                                          authorization_code: AuthorizationCode) -> OAuthToken:
        d = self.idx.oauth_get("code", h(authorization_code.code))
        self.idx.oauth_delete("code", h(authorization_code.code))   # single use
        if d is None:
            raise TokenError("invalid_grant", "authorization code already used")
        return self.issue(str(client.client_id), Identity(**d["identity"]),
                          authorization_code.scopes, authorization_code.resource)

    def issue(self, client_id: str, ident: Identity, scopes: list[str],
              resource: str | None, *, refresh: bool = True,
              ttl_s: int | None = None) -> OAuthToken:
        access = access_for(self.cfg, ident, self.app.cfg.review.reviewer_group)
        if access is None:
            raise TokenError("invalid_grant", f"{ident.email} may not use this factory")
        now = time.time()
        at = "dat_" + secrets.token_urlsafe(32)
        ttl = ttl_s or self.cfg.access_token_minutes * 60
        base = {"client_id": client_id, "subject": ident.email, "name": ident.name,
                "groups": access.groups, "reviewer": access.reviewer, "scopes": scopes,
                "resource": resource, "identity": ident.__dict__}
        self.idx.oauth_put("access", h(at), {**base, "expires_at": int(now + ttl)}, now + ttl)
        rt = None
        if refresh:
            rt = "drt_" + secrets.token_urlsafe(32)
            rttl = self.cfg.refresh_token_days * 86400
            self.idx.oauth_put("refresh", h(rt), {**base, "expires_at": int(now + rttl),
                                                  "access": h(at)}, now + rttl)
        self.idx.oauth_purge(now)
        return OAuthToken(access_token=at, expires_in=ttl, refresh_token=rt,
                          scope=" ".join(scopes))

    async def load_refresh_token(self, client: OAuthClientInformationFull,
                                 refresh_token: str) -> RefreshToken | None:
        d = self.idx.oauth_get("refresh", h(refresh_token), time.time())
        if d is None or d["client_id"] != client.client_id:
            return None
        return RefreshToken(token=refresh_token, client_id=d["client_id"], scopes=d["scopes"],
                            expires_at=d["expires_at"], resource=d.get("resource"),
                            subject=d["subject"])

    async def exchange_refresh_token(self, client: OAuthClientInformationFull,
                                     refresh_token: RefreshToken,
                                     scopes: list[str]) -> OAuthToken:
        d = self.idx.oauth_get("refresh", h(refresh_token.token))
        if d is None:
            raise TokenError("invalid_grant", "refresh token is no longer valid")
        self.idx.oauth_delete("refresh", h(refresh_token.token))   # rotate
        self.idx.oauth_delete("access", d.get("access", ""))
        # Access is re-checked against the current rules: removing someone takes effect here.
        return self.issue(str(client.client_id), Identity(**d["identity"]),
                          scopes or refresh_token.scopes, refresh_token.resource)

    async def load_access_token(self, token: str) -> AccessToken | None:
        d = self.lookup(token)
        if d is None:
            return None
        return AccessToken(token=token, client_id=d["client_id"], scopes=d["scopes"],
                           expires_at=d["expires_at"], resource=d.get("resource"),
                           subject=d["subject"],
                           claims={"iss": self.issuer, "email": d["subject"],
                                   "groups": d["groups"]})

    def lookup(self, token: str) -> dict[str, Any] | None:
        """The signed-in person behind an access token (None if unknown or expired)."""
        if not token.startswith("dat_"):
            return None
        return self.idx.oauth_get("access", h(token), time.time())  # type: ignore[no-any-return]

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        self.idx.oauth_delete("access", h(token.token))
        self.idx.oauth_delete("refresh", h(token.token))

    async def exchange_identity_assertion(self, client: OAuthClientInformationFull,
                                          params: Any) -> OAuthToken:
        """Enterprise identity assertions (SEP-990) are not supported yet."""
        raise TokenError("unsupported_grant_type", "identity assertions are not supported")

    def sign_out_everywhere(self, email: str) -> int:
        """Revoke every token of a person (e.g. when they leave)."""
        return sum(self.idx.oauth_delete_where(kind, "subject", email.lower())
                   for kind in ("access", "refresh"))
