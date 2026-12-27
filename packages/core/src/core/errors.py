"""Errors raised across port boundaries."""


class IdempotencyConflictError(Exception):
    """An idempotency key was reused with a different mode or content.

    The API maps this to 409 Conflict.
    """


class RefusedError(Exception):
    """A new question was refused by gate G3. Nothing was counted, reserved or stored.

    ``code`` is the error code the API returns (HTTP 429), one per reason.
    """

    code = "refused"


class KillSwitchEngagedError(RefusedError):
    """The kill switch is on, so no run may start (gate G3)."""

    code = "kill_switch"


class BusyError(RefusedError):
    """Every run slot is taken (in total, or for the public pool). Try again in a minute."""

    code = "busy"


class QuotaExceededError(RefusedError):
    """A daily question limit would be exceeded. Subclasses say which one."""

    code = "quota_exceeded"


class VisitorLimitError(QuotaExceededError):
    code = "visitor_limit"


class NetworkLimitError(QuotaExceededError):
    code = "network_limit"


class PoolLimitError(QuotaExceededError):
    """The pool's total for the day (public 25, links 30 by default) is used up."""

    code = "pool_limit"


class LinkLimitError(QuotaExceededError):
    """The link's own daily allowance is used up."""

    code = "link_limit"


class SpendCapError(RefusedError):
    """Reserving the run's maximum cost would pass the pool's daily spend cap."""

    code = "spend_cap"


class LinkUnavailableError(RefusedError):
    """The recruiter link is expired, revoked or unknown."""

    code = "link_unavailable"


class LinkExpiredError(LinkUnavailableError):
    code = "link_expired"


class LinkRevokedError(LinkUnavailableError):
    code = "link_revoked"


class LeaseLostError(Exception):
    """The caller no longer holds the lease on a run.

    The lease expired, another worker claimed the run or the run has finished.
    The caller must stop work and discard its result.
    """


class ScreeningUnavailableError(Exception):
    """Model Armor could not give a verdict. The gate fails closed."""
