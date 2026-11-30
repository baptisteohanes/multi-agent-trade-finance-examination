"""Default-deny route registry (interfaces section 4.3).

Each app declares its routes in one module as data. The middleware denies any method and path that is not registered (403), and
requires the token's roles to intersect the route's allow-list. The registry is exportable so can generate the auth-matrix test
(unauthenticated 401; wrong role or token type 403) for every route of every app.

Path templates: ``{name}`` matches exactly one non-empty segment; a trailing ``**`` matches one or more further segments. When several
templates match, the most specific wins (more literal segments, then more parameters, then no wildcard). Paths with empty, ``.`` or ``..``
segments never match, so a path that a downstream router would normalise to another route cannot borrow a looser route's allow-list.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Iterator

USER = "user"      # a human's token (carries ``scp``)
APP = "app"        # an application token (``idtyp=app``; roles ``Svc.*`` or ``Tools.*``)
PUBLIC = "public"  # anonymous: only ``GET /healthz``

TOKEN_TYPES = (USER, APP, PUBLIC)
APP_ROLE_PREFIXES = ("Svc.", "Tools.")
HEALTH_PATH = "/healthz"

_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})


class RouteConfigError(ValueError):
    """The registry was configured in a way that would weaken authorization. Raised at start-up, never at request time."""


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    token_type: str
    allowed_roles: frozenset[str] = frozenset()
    forwarded_user_roles: frozenset[str] = frozenset()
    step_up_seconds: int | None = None
    app: str = ""

    def export(self) -> dict[str, object]:
        return {
            "app": self.app,
            "method": self.method,
            "path": self.path,
            "token_type": self.token_type,
            "allowed_roles": sorted(self.allowed_roles),
            "forwarded_user_roles": sorted(self.forwarded_user_roles),
            "step_up_seconds": self.step_up_seconds,
        }


@dataclass(frozen=True)
class _Compiled:
    route: Route
    segments: tuple[str, ...]
    wildcard: bool

    @property
    def specificity(self) -> tuple[int, int, int]:
        literal = sum(1 for s in self.segments if not s.startswith("{"))
        params = len(self.segments) - literal
        return (literal, params, 0 if self.wildcard else 1)


def _split(path: str) -> list[str] | None:
    """Segments of a request path, or ``None`` when the path is not safe to match."""
    if not path.startswith("/") or "\x00" in path or "\\" in path:
        return None
    if path == "/":
        return []
    body = path[1:]
    if body.endswith("/"):
        body = body[:-1]
    segments = body.split("/")
    if any(s in ("", ".", "..") for s in segments):
        return None
    return segments


@dataclass
class RouteRegistry:
    """The routes of one app. ``GET /healthz`` is registered as the single public route unless ``with_health=False``."""

    app: str
    with_health: bool = True
    _routes: list[_Compiled] = field(default_factory=list, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.with_health:
            self.add("GET", HEALTH_PATH, token_type=PUBLIC)

    def add(
        self,
        method: str,
        path: str,
        *,
        token_type: str,
        roles: Iterable[str] = (),
        forwarded_user_roles: Iterable[str] = (),
        step_up_seconds: int | None = None,
    ) -> Route:
        method = method.upper()
        roles_set = frozenset(roles)
        forwarded = frozenset(forwarded_user_roles)
        if method not in _METHODS:
            raise RouteConfigError(f"unsupported method {method}")
        if token_type not in TOKEN_TYPES:
            raise RouteConfigError(f"unknown token type {token_type}")
        template = _split(path)
        if template is None:
            raise RouteConfigError(f"invalid path template {path!r}")
        wildcard = bool(template) and template[-1] == "**"
        if any(s == "**" for s in template[:-1]):
            raise RouteConfigError("'**' is only allowed as the last segment")
        if token_type == PUBLIC:
            if roles_set or forwarded or step_up_seconds:
                raise RouteConfigError("a public route has no roles, no forwarded user and no step-up")
            if (method, path) != ("GET", HEALTH_PATH):
                raise RouteConfigError("only GET /healthz may be public")
        else:
            if not roles_set:
                raise RouteConfigError(f"{method} {path}: a non-public route needs a non-empty role allow-list (default deny)")
            if token_type == USER and any(r.startswith(APP_ROLE_PREFIXES) for r in roles_set):
                raise RouteConfigError(f"{method} {path}: a user route cannot allow Svc.* or Tools.* roles")
            if token_type == APP and any(not r.startswith(APP_ROLE_PREFIXES) for r in roles_set):
                raise RouteConfigError(f"{method} {path}: an app route can only allow Svc.* or Tools.* roles")
            if forwarded and (token_type != APP or any(r.startswith(APP_ROLE_PREFIXES) for r in forwarded)):
                raise RouteConfigError(f"{method} {path}: forwarded roles are persona roles on an app route")
        if step_up_seconds is not None and not (0 < step_up_seconds <= 300):
            raise RouteConfigError("step_up_seconds must be between 1 and 300")
        route = Route(method, path, token_type, roles_set, forwarded, step_up_seconds, self.app)
        compiled = _Compiled(route, tuple(template[:-1] if wildcard else template), wildcard)
        for existing in self._routes:
            if existing.route.method == method and existing.route.path == path:
                raise RouteConfigError(f"duplicate route {method} {path}")
        self._routes.append(compiled)
        return route

    def match(self, method: str, path: str) -> Route | None:
        """The most specific registered route for ``method`` and ``path``, or ``None`` (the middleware then answers 403)."""
        request = _split(path)
        if request is None:
            return None
        method = method.upper()
        best: _Compiled | None = None
        for candidate in self._routes:
            if candidate.route.method != method:
                continue
            n = len(candidate.segments)
            if candidate.wildcard:
                if len(request) <= n:
                    continue
            elif len(request) != n:
                continue
            if all(t.startswith("{") or t == r for t, r in zip(candidate.segments, request)):
                if best is None or candidate.specificity > best.specificity:
                    best = candidate
        return best.route if best else None

    def routes(self) -> list[Route]:
        return [c.route for c in self._routes]

    def export(self) -> list[dict[str, object]]:
        """Machine-readable listing for the auth-matrix generator."""
        return [r.export() for r in self.routes()]

    def __iter__(self) -> Iterator[Route]:
        return iter(self.routes())

    def __len__(self) -> int:
        return len(self._routes)
