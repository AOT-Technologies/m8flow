# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Abstract ``AuthProvider``: session/verify + directory read, plus typed capability accessors.

``ABC`` with ``@abstractmethod`` on every required method: a half-built
concrete provider fails at construction, not at first call. ``is_master_issuer``
is the one deliberate exception — a concrete default, not abstract; see its
own docstring.
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from m8flow_backend.integrations.auth.base.capabilities import (
    SupportsDirectoryAdmin,
    SupportsGroupAdmin,
    SupportsProvisioning,
    SupportsRoleAdmin,
    SupportsTenantAdmin,
    SupportsUserAdmin,
)
from m8flow_backend.integrations.auth.base.errors import CapabilityNotSupported
from m8flow_backend.integrations.auth.base.models import (
    IssuerRef,
    Membership,
    TenantRef,
    TokenSet,
    TrustDomain,
    User,
    VerifiedClaims,
)
from m8flow_backend.integrations.auth.core.switching import SwitchMode


class AuthProvider(ABC):
    """Provider-agnostic auth seam. The backend never sees a vendor vocabulary here."""

    @abstractmethod
    def build_login_url(
        self,
        *,
        redirect_uri: str,
        state: str,
        issuer: IssuerRef,
        nonce: str | None = None,
        prompt: str | None = None,
    ) -> str:
        raise NotImplementedError

    @abstractmethod
    def exchange_code(
        self,
        *,
        code: str,
        redirect_uri: str,
        issuer: IssuerRef,
    ) -> TokenSet:
        raise NotImplementedError

    @abstractmethod
    def refresh(self, *, refresh_token: str, issuer: IssuerRef) -> TokenSet:
        raise NotImplementedError

    @abstractmethod
    def build_logout_url(
        self,
        *,
        issuer: IssuerRef,
        redirect_uri: str | None = None,
        id_token_hint: str | None = None,
    ) -> str:
        raise NotImplementedError

    @abstractmethod
    def verify_token(self, token: str) -> VerifiedClaims:
        raise NotImplementedError

    @abstractmethod
    def get_user(self, *, username: str, issuer: IssuerRef) -> User:
        raise NotImplementedError

    def get_user_by_issuer_claim(self, *, username: str, issuer_claim: str) -> User:
        """Look up an account using the issuer stored from its verified token."""
        if issuer_claim != self.default_issuer_claim():
            raise CapabilityNotSupported("Directory lookup for this issuer is unavailable")
        return self.get_user(username=username, issuer=self.default_issuer())

    @abstractmethod
    def search_users(
        self,
        *,
        query: str,
        issuer: IssuerRef,
        limit: int = 50,
        offset: int = 0,
    ) -> list[User]:
        raise NotImplementedError

    @abstractmethod
    def list_memberships(self, *, username: str) -> list[Membership]:
        raise NotImplementedError

    @abstractmethod
    def set_active_tenant(self, *, username: str, tenant_id: str) -> None:
        """Record the user's single active tenant/org so the next minted token
        carries its claims. Paired with ``refresh`` to re-mint seamlessly on a
        tenant switch."""
        raise NotImplementedError

    @abstractmethod
    def clear_active_tenant(self, *, username: str) -> None:
        """Clear the active-tenant attribute ``set_active_tenant`` writes, so a
        full logout does not let the next sign-in silently resume the previous
        session's tenant."""
        raise NotImplementedError

    # Host code needs a default issuer before any tenant is known.

    @abstractmethod
    def default_issuer(self) -> IssuerRef:
        """The identifier session calls use before any tenant is known — the
        shared-realm login entry point is the default case, not an edge
        case (see IssuerRef's docstring)."""
        raise NotImplementedError

    @abstractmethod
    def default_tenant_ref(self) -> TenantRef:
        """The tenant this provider treats as the default/shared-realm
        tenant, for bootstrap reconciliation and as a last-resort tenant_id
        fallback when nothing else has resolved one."""
        raise NotImplementedError

    @abstractmethod
    def authorization_endpoint_url(self, issuer: IssuerRef) -> str:
        """Bare browser-facing authorization endpoint URL for ``issuer``, no
        query parameters. Distinct from ``build_login_url``, which always
        builds a complete login-flow redirect (state/redirect_uri/nonce/
        prompt) — some callers only want to know which URL a login for this
        issuer would start at, without building the redirect themselves."""
        raise NotImplementedError

    @abstractmethod
    def default_issuer_claim(self) -> str:
        """The ``iss`` claim value a verified token from the default/shared
        realm carries — the full issuer string, not the routing-only
        IssuerRef. For local bookkeeping that must match a real verified
        token's issuer (e.g. tracking a locally-synced user's identity
        provider origin) without a token in hand."""
        raise NotImplementedError

    def known_issuers(self) -> tuple[IssuerRef, ...]:
        """Issuers a client-held identifier (e.g. the ``authentication_identifier``
        cookie) may name; anything else is refused instead of echoed back.
        Concrete default: only ``default_issuer``."""
        return (self.default_issuer(),)

    def is_master_issuer(self, claims: VerifiedClaims) -> bool:
        """Whether ``claims`` came from this provider's platform/bootstrap
        realm, if it has one. Concrete default (not abstract, a deliberate
        exception to every other method on this class): providers without
        that concept get the safe answer, never true, with no
        CapabilityNotSupported ceremony for a plain yes/no question."""
        return False

    # --- authProvider-analysis redesign: topology facts ---------------------
    # Concrete defaults (never abstract), so every existing provider keeps
    # working unchanged. ``core.AuthService`` owns the flows that consume
    # these; a provider only states facts about its identity-provider setup.

    @property
    def switch_mode(self) -> SwitchMode:
        """How a session's token comes to carry a different tenant. Default
        ``REMINT`` (``set_active_tenant`` then ``refresh``) -- the contract
        every provider already implements via the abstract methods above."""
        return SwitchMode.REMINT

    def trust_domain(self, claims: VerifiedClaims) -> TrustDomain:
        """Classify the issuer of ``claims``. Default: ``PLATFORM`` for the
        master/bootstrap issuer (``is_master_issuer``), else ``SHARED``.
        Providers with tenant-bound issuers (realm-per-tenant) override."""
        return TrustDomain.PLATFORM if self.is_master_issuer(claims) else TrustDomain.SHARED

    @property
    def user_admin(self) -> SupportsUserAdmin:
        raise CapabilityNotSupported("user_admin")

    @property
    def tenant_admin(self) -> SupportsTenantAdmin:
        raise CapabilityNotSupported("tenant_admin")

    @property
    def group_admin(self) -> SupportsGroupAdmin:
        raise CapabilityNotSupported("group_admin")

    @property
    def role_admin(self) -> SupportsRoleAdmin:
        raise CapabilityNotSupported("role_admin")

    @property
    def directory_admin(self) -> SupportsDirectoryAdmin:
        raise CapabilityNotSupported("directory_admin")

    @property
    def provisioning(self) -> SupportsProvisioning:
        raise CapabilityNotSupported("provisioning")
