"""Fail-closed token validation for every app (interfaces section 4).

``Authenticator.authenticate(method, path, headers)`` returns an :class:`AuthContext` or raises :class:`AuthError`.

Order of the decision (the first failing step decides; nothing is allowed by default):

1. a public route (``GET /healthz``) is the only request that needs no token;
2. no ``Authorization: Bearer`` header: 401;
3. signature (tenant JWKS, ``RS256`` only), ``iss`` (tenant v2 issuer), ``tid``, ``aud`` in the configured set, ``exp`` and ``nbf``
   (clock skew at most 5 minutes): any failure 401;
4. token type from the claims (``idtyp=app`` or no ``scp``: app token; ``scp`` present: user token); an unclassifiable token: 403;
5. the route must be registered for the method and path, otherwise 403;
6. the token type must match the route (an app token on a human route and a user token on a ``Svc.*`` or ``Tools.*`` route: 403);
7. the token's ``roles`` must intersect the route's allow-list, otherwise 403;
8. routes that need the human's identity behind an app call (interfaces section 4.2) also require ``X-TF-User-Assertion``: a user access
   token validated with the same rules against the workbench audience set; identity (``oid``, ``upn``, ``roles``, ``auth_time``) is taken
   only from it, never from the body or another header;
9. routes with ``step_up_seconds`` need ``auth_time`` at most that old (plus at most 60 s of skew), else 403 ``STALE_AUTH``.

``x-tf-agent`` and ``x-tf-agent-oid`` are honoured only when the caller holds ``Svc.Apim``. The raw token is never kept on the context
and never logged.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol

import jwt

from .routes import APP, PUBLIC, USER, Route, RouteRegistry

USER_ASSERTION_HEADER = "x-tf-user-assertion"
AGENT_HEADER = "x-tf-agent"
AGENT_OID_HEADER = "x-tf-agent-oid"
APIM_ROLE = "Svc.Apim"
MAX_SKEW_SECONDS = 300
ALLOWED_ALGORITHMS = ("RS256",)


class AuthError(Exception):
    """Authentication or authorization failure. ``code`` is a stable machine-readable reason; the message never holds token content."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(f"{status} {code}")
        self.status = status
        self.code = code


class SigningKeyProvider(Protocol):
    def get_signing_key(self, kid: str) -> Any:
        """Return the public key for ``kid`` or raise ``KeyError``."""


class JwksSigningKeyProvider:
    """Tenant JWKS, cached; refreshed on an unknown ``kid`` at most once a minute per ``kid`` (so random ``kid`` values cannot drive fetches)."""

    def __init__(self, tenant_id: str, *, lifespan_seconds: int = 3600, miss_ttl_seconds: int = 60, clock: Callable[[], float] = time.monotonic) -> None:
        self._client = jwt.PyJWKClient(
            f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys",
            cache_keys=True,
            cache_jwk_set=True,
            lifespan=lifespan_seconds,
            timeout=5,
        )
        self._misses: dict[str, float] = {}
        self._miss_ttl = miss_ttl_seconds
        self._clock = clock

    def get_signing_key(self, kid: str) -> Any:
        now = self._clock()
        if self._misses.get(kid, 0.0) > now:
            raise KeyError(kid)
        try:
            return self._client.get_signing_key(kid).key
        except Exception as exc:
            if len(self._misses) > 1000:
                self._misses.clear()
            self._misses[kid] = now + self._miss_ttl
            raise KeyError(kid) from exc


class StaticSigningKeyProvider:
    """Fixed ``kid`` to key map (unit tests)."""

    def __init__(self, keys: Mapping[str, Any]) -> None:
        self._keys = dict(keys)

    def get_signing_key(self, kid: str) -> Any:
        return self._keys[kid]


@dataclass(frozen=True)
class AuthConfig:
    tenant_id: str
    audiences: frozenset[str]
    forwarded_audiences: frozenset[str] = frozenset()
    clock_skew_seconds: int = 60
    step_up_skew_seconds: int = 60

    def __post_init__(self) -> None:
        if not self.tenant_id:
            raise ValueError("tenant_id is required")
        if not self.audiences:
            raise ValueError("audiences must not be empty: the validator would accept nothing")
        if not 0 <= self.clock_skew_seconds <= MAX_SKEW_SECONDS:
            raise ValueError("clock_skew_seconds must be between 0 and 300")

    @property
    def issuer(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant_id}/v2.0"


@dataclass(frozen=True)
class UserIdentity:
    oid: str
    upn: str | None
    roles: frozenset[str]
    auth_time: int | None


@dataclass(frozen=True)
class AuthContext:
    """The authenticated request. ``route`` is ``None`` only for the public health route."""

    route: Route | None
    token_type: str
    oid: str | None = None
    app_id: str | None = None
    roles: frozenset[str] = frozenset()
    auth_time: int | None = None
    upn: str | None = None
    forwarded_user: UserIdentity | None = None
    agent: str | None = None
    agent_oid: str | None = None
    anonymous: bool = False

    @property
    def caller_id(self) -> str | None:
        """Identifier safe to log: oid for a user, app id for an application."""
        return self.oid if self.token_type == USER else (self.app_id or self.oid)

    @property
    def approver(self) -> UserIdentity | None:
        """The human behind the call: the validated user token itself (user route) or the forwarded user token (app route).

        Approver identity (oid, upn, roles, auth_time) comes from here and nowhere else."""
        if self.forwarded_user is not None:
            return self.forwarded_user
        if self.token_type == USER and self.oid:
            return UserIdentity(self.oid, self.upn, self.roles, self.auth_time)
        return None


@dataclass
class _Validated:
    claims: dict[str, Any]
    token_type: str
    roles: frozenset[str] = field(default_factory=frozenset)


class Authenticator:
    def __init__(
        self,
        config: AuthConfig,
        registry: RouteRegistry,
        key_provider: SigningKeyProvider,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._config = config
        self._registry = registry
        self._keys = key_provider
        self._clock = clock

    @property
    def registry(self) -> RouteRegistry:
        return self._registry

    # ------------------------------------------------------------------ public API
    def authenticate(self, method: str, path: str, headers: Mapping[str, str]) -> AuthContext:
        h = {str(k).lower(): v for k, v in headers.items()}
        route = self._registry.match(method, path)
        if route is not None and route.token_type == PUBLIC:
            return AuthContext(route=route, token_type=PUBLIC, anonymous=True)

        token = self._bearer(h.get("authorization"))
        validated = self._validate(token, self._config.audiences)

        if route is None:
            raise AuthError(403, "ROUTE_NOT_REGISTERED")
        if validated.token_type != route.token_type:
            raise AuthError(403, "WRONG_TOKEN_TYPE")
        if not (validated.roles & route.allowed_roles):
            raise AuthError(403, "ROLE_NOT_ALLOWED")

        claims = validated.claims
        forwarded: UserIdentity | None = None
        if route.forwarded_user_roles:
            forwarded = self._forwarded_user(h.get(USER_ASSERTION_HEADER), route)

        auth_time_source = forwarded.auth_time if forwarded is not None else _int_or_none(claims.get("auth_time"))
        if route.step_up_seconds is not None:
            self._check_step_up(auth_time_source, route.step_up_seconds)

        is_apim = APIM_ROLE in validated.roles
        return AuthContext(
            route=route,
            token_type=validated.token_type,
            oid=_str_or_none(claims.get("oid")),
            app_id=_str_or_none(claims.get("azp") or claims.get("appid")),
            roles=validated.roles,
            auth_time=_int_or_none(claims.get("auth_time")),
            upn=_str_or_none(claims.get("preferred_username") or claims.get("upn")),
            forwarded_user=forwarded,
            agent=h.get(AGENT_HEADER) if is_apim else None,
            agent_oid=h.get(AGENT_OID_HEADER) if is_apim else None,
        )

    # ------------------------------------------------------------------ internals
    @staticmethod
    def _bearer(value: str | None) -> str:
        if not value:
            raise AuthError(401, "MISSING_TOKEN")
        parts = value.split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
            raise AuthError(401, "MISSING_TOKEN")
        return parts[1].strip()

    def _validate(self, token: str, audiences: frozenset[str]) -> _Validated:
        cfg = self._config
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise AuthError(401, "INVALID_TOKEN") from None
        alg, kid = header.get("alg"), header.get("kid")
        if alg not in ALLOWED_ALGORITHMS or not isinstance(kid, str) or not kid:
            raise AuthError(401, "INVALID_TOKEN")
        try:
            key = self._keys.get_signing_key(kid)
        except KeyError:
            raise AuthError(401, "INVALID_TOKEN") from None
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=list(ALLOWED_ALGORITHMS),
                options={
                    "require": ["exp", "iss", "aud"],
                    "verify_exp": False,
                    "verify_nbf": False,
                    "verify_iat": False,
                    "verify_aud": False,
                    "verify_iss": False,
                },
            )
        except jwt.PyJWTError:
            raise AuthError(401, "INVALID_TOKEN") from None

        if claims.get("iss") != cfg.issuer:
            raise AuthError(401, "INVALID_ISSUER")
        if claims.get("tid") != cfg.tenant_id:
            raise AuthError(401, "INVALID_TENANT")
        if "ver" in claims and claims["ver"] != "2.0":
            raise AuthError(401, "INVALID_TOKEN")
        aud = claims.get("aud")
        aud_values = [aud] if isinstance(aud, str) else (list(aud) if isinstance(aud, list) else [])
        if not any(isinstance(a, str) and a in audiences for a in aud_values):
            raise AuthError(401, "INVALID_AUDIENCE")
        now = self._clock()
        exp = _number(claims.get("exp"))
        if exp is None or now > exp + cfg.clock_skew_seconds:
            raise AuthError(401, "TOKEN_EXPIRED")
        nbf = _number(claims.get("nbf"))
        if nbf is not None and now + cfg.clock_skew_seconds < nbf:
            raise AuthError(401, "TOKEN_NOT_YET_VALID")

        token_type = _classify(claims)
        roles_claim = claims.get("roles")
        roles = frozenset(r for r in roles_claim if isinstance(r, str)) if isinstance(roles_claim, list) else frozenset()
        return _Validated(claims, token_type, roles)

    def _forwarded_user(self, assertion: str | None, route: Route) -> UserIdentity:
        if not assertion:
            raise AuthError(401, "MISSING_USER_ASSERTION")
        if not self._config.forwarded_audiences:
            raise AuthError(401, "INVALID_AUDIENCE")  # not configured for this app: fail closed
        validated = self._validate(assertion, self._config.forwarded_audiences)
        if validated.token_type != USER:
            raise AuthError(403, "WRONG_TOKEN_TYPE")
        if not (validated.roles & route.forwarded_user_roles):
            raise AuthError(403, "ROLE_NOT_ALLOWED")
        claims = validated.claims
        oid = _str_or_none(claims.get("oid"))
        if not oid:
            raise AuthError(401, "INVALID_TOKEN")
        return UserIdentity(
            oid=oid,
            upn=_str_or_none(claims.get("preferred_username") or claims.get("upn")),
            roles=validated.roles,
            auth_time=_int_or_none(claims.get("auth_time")),
        )

    def _check_step_up(self, auth_time: int | None, max_age: int) -> None:
        if auth_time is None:
            raise AuthError(403, "STALE_AUTH")
        age = self._clock() - auth_time
        skew = self._config.step_up_skew_seconds
        if age > max_age + skew or age < -skew:
            raise AuthError(403, "STALE_AUTH")


def _classify(claims: Mapping[str, Any]) -> str:
    """User token (carries ``scp``) or app token (``idtyp=app``, or no ``scp``). Conflicting or empty claims are not classifiable."""
    idtyp = claims.get("idtyp")
    has_scp = bool(claims.get("scp"))
    if idtyp == "app":
        if has_scp:
            raise AuthError(403, "WRONG_TOKEN_TYPE")
        return APP
    if has_scp:
        return USER
    if isinstance(claims.get("roles"), list) and claims["roles"]:
        return APP
    raise AuthError(403, "WRONG_TOKEN_TYPE")


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _int_or_none(value: Any) -> int | None:
    n = _number(value)
    return int(n) if n is not None else None


def _str_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None
