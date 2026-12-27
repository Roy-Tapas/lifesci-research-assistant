"""Visitor identity on the UI side: signed cookies, the network hash and the caller's context.

Three cookies, all HttpOnly, SameSite=Lax, Secure outside local mode, signed with the UI secret:

- ``ls_v``: the visitor id (random, 128 bits).
- ``ls_h``: a passed Turnstile check, valid 24 hours, tied to the visitor id.
- ``ls_l``: a recruiter link id, tied to the visitor id and to the link's own expiry.

A cookie that is missing, forged, from another visitor or expired is treated as absent. Nothing
here logs a cookie, an address or a key.
"""

import hashlib
import hmac
import ipaddress
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from core.visitor import (
    VISITOR_ID,
    derive_key,
    new_visitor_id,
    sign_token,
    verify_token,
)
from pydantic import BaseModel, ConfigDict

from ui.settings import UiSettings

VISITOR_COOKIE = "ls_v"
HUMAN_COOKIE = "ls_h"
LINK_COOKIE = "ls_l"
VISITOR_COOKIE_DAYS = 30
HUMAN_SECONDS = 24 * 3600
LINK_COOKIE_DAYS = 14
UNKNOWN_NETWORK = "unknown"


class _VisitorCookie(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vid: str
    iat: int


class _HumanCookie(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vid: str
    exp: int


class _LinkCookie(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vid: str
    link: uuid.UUID
    exp: int


@dataclass(frozen=True)
class Visitor:
    """Who is asking, as far as the UI has verified it."""

    visitor_id: str
    network_hash: str | None = None
    link_id: uuid.UUID | None = None
    human_until: int | None = None

    def passed_human_check(self, now: int) -> bool:
        return (self.human_until or 0) > now


@dataclass(frozen=True)
class CookieSpec:
    name: str
    value: str
    max_age: int


def truncated_network(ip: str | None) -> str:
    """The address cut to /24 (IPv4) or /48 (IPv6), as text. Anything unreadable is one shared
    bucket, so a missing address never escapes the network limit."""
    try:
        addr = ipaddress.ip_address((ip or "").strip())
    except ValueError:
        return UNKNOWN_NETWORK
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    prefix = 24 if addr.version == 4 else 48
    return str(ipaddress.ip_network(f"{addr}/{prefix}", strict=False))


def client_ip(peer: str | None, forwarded_for: str | None, hops: int) -> str | None:
    """The client address: the socket peer, or with `hops` proxies in front, the entry `hops`
    places from the right of X-Forwarded-For (the right-most entries are added by our own
    proxies; anything further left is client-supplied and not trusted)."""
    if hops <= 0 or not forwarded_for:
        return peer
    entries = [e.strip() for e in forwarded_for.split(",") if e.strip()]
    if len(entries) < hops:
        return peer
    return entries[-hops]


def network_hash(secret: str, ip: str | None, now: int) -> str:
    """HMAC-SHA256 with a key that changes every UTC day, over the truncated address. Hashes of
    one network cannot be linked across days. The raw address is never kept."""
    day = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d")
    key = hmac.new(
        derive_key(secret, "network"), day.encode("ascii"), hashlib.sha256
    ).digest()
    return hmac.new(
        key, truncated_network(ip).encode("ascii"), hashlib.sha256
    ).hexdigest()[:32]


class VisitorIdentity:
    def __init__(
        self, settings: UiSettings, clock: Callable[[], float] = time.time
    ) -> None:
        self.settings = settings
        self._secret = settings.cookie_key
        self._clock = clock

    def now(self) -> int:
        return int(self._clock())

    # Reading

    def read_visitor_id(self, cookies: Mapping[str, str]) -> str | None:
        raw = cookies.get(VISITOR_COOKIE)
        parsed = (
            verify_token(_VisitorCookie, raw, self._secret, "cookie-visitor")
            if raw
            else None
        )
        if parsed is None or not VISITOR_ID.match(parsed.vid):
            return None
        if parsed.iat > self.now() + 300:
            return None
        return parsed.vid

    def _human_until(self, visitor_id: str, cookies: Mapping[str, str]) -> int | None:
        raw = cookies.get(HUMAN_COOKIE)
        parsed = (
            verify_token(_HumanCookie, raw, self._secret, "cookie-human")
            if raw
            else None
        )
        if parsed is None or parsed.vid != visitor_id or parsed.exp <= self.now():
            return None
        return parsed.exp

    def _link_id(self, visitor_id: str, cookies: Mapping[str, str]) -> uuid.UUID | None:
        raw = cookies.get(LINK_COOKIE)
        parsed = (
            verify_token(_LinkCookie, raw, self._secret, "cookie-link") if raw else None
        )
        if parsed is None or parsed.vid != visitor_id or parsed.exp <= self.now():
            return None
        return parsed.link

    def visitor(
        self,
        cookies: Mapping[str, str],
        peer: str | None,
        forwarded_for: str | None,
    ) -> Visitor | None:
        """The verified visitor for a request, or None if there is no valid visitor cookie."""
        vid = self.read_visitor_id(cookies)
        if vid is None:
            return None
        link = self._link_id(vid, cookies)
        ip = client_ip(peer, forwarded_for, self.settings.trusted_proxy_hops)
        return Visitor(
            visitor_id=vid,
            network_hash=network_hash(self._secret, ip, self.now()),
            link_id=link,
            human_until=self._human_until(vid, cookies),
        )

    # Issuing

    def new_visitor_cookie(self) -> tuple[str, CookieSpec]:
        vid = new_visitor_id()
        token = sign_token(
            _VisitorCookie(vid=vid, iat=self.now()), self._secret, "cookie-visitor"
        )
        return vid, CookieSpec(VISITOR_COOKIE, token, VISITOR_COOKIE_DAYS * 86400)

    def human_cookie(self, visitor_id: str) -> CookieSpec:
        exp = self.now() + HUMAN_SECONDS
        token = sign_token(
            _HumanCookie(vid=visitor_id, exp=exp), self._secret, "cookie-human"
        )
        return CookieSpec(HUMAN_COOKIE, token, HUMAN_SECONDS)

    def link_cookie(self, visitor_id: str, link_id: uuid.UUID) -> CookieSpec:
        seconds = LINK_COOKIE_DAYS * 86400
        token = sign_token(
            _LinkCookie(vid=visitor_id, link=link_id, exp=self.now() + seconds),
            self._secret,
            "cookie-link",
        )
        return CookieSpec(LINK_COOKIE, token, seconds)

    def cookie_header(self, spec: CookieSpec) -> str:
        """A Set-Cookie header value: HttpOnly, SameSite=Lax, Secure outside local mode."""
        parts = [
            f"{spec.name}={spec.value}",
            "Path=/",
            f"Max-Age={spec.max_age}",
            "HttpOnly",
            "SameSite=Lax",
        ]
        if self.settings.cookie_secure:
            parts.append("Secure")
        return "; ".join(parts)


class RateLimiter:
    """A sliding window per key, in memory: at most `limit` events in `seconds`."""

    def __init__(
        self, limit: int, seconds: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.limit = limit
        self.seconds = seconds
        self._clock = clock
        self._events: dict[str, list[float]] = {}

    def allow(self, key: str) -> bool:
        now = self._clock()
        recent = [t for t in self._events.get(key, []) if t > now - self.seconds]
        if len(recent) >= self.limit:
            self._events[key] = recent
            return False
        recent.append(now)
        self._events[key] = recent
        if len(self._events) > 10_000:  # bound memory: drop keys with nothing recent
            self._events = {
                k: v
                for k, v in self._events.items()
                if v and v[-1] > now - self.seconds
            }
        return True
