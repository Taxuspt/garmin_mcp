"""Decide when a tool that makes many Garmin requests should stop early.

A loop that shrugs off every error keeps calling after a rate limit, which can
prolong it, and repeats a failure that no later request can avoid.
"""
import requests
from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

from garmin_mcp.write_errors import _upstream

# Garmin's gateway or service is unavailable. A plain 500 is left out: Garmin
# also answers it for a single bad item, so the next item may still work.
_OUTAGE_STATUSES = (502, 503, 504)


def is_stop_status(status: int | None) -> bool:
    """should_stop for an HTTP status: login or rate-limit refusal, or outage."""
    return status in (401, 429) or status in _OUTAGE_STATUSES


def should_stop(exc: BaseException) -> bool:
    """True if the remaining requests of a loop should not be sent.

    Covers refusals, outages, network failures and timeouts. Errors about one
    item (a 404, a rejected payload, a corrupt file) return False.
    """
    if isinstance(
        exc, (GarminConnectAuthenticationError, GarminConnectTooManyRequestsError)
    ):
        return True
    status, _ = _upstream(exc)
    if status is not None:
        return is_stop_status(status)
    if isinstance(exc, GarminConnectConnectionError):
        return True
    seen = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(
            current,
            (requests.exceptions.ConnectionError, requests.exceptions.Timeout, TimeoutError),
        ):
            return True
        seen.add(id(current))
        current = current.__cause__
    return False


NOT_ATTEMPTED = "Not attempted: an earlier item failed in a way that would affect this one too"


def batch_summary(results: list) -> dict:
    """Totals for a batch write; ``failed`` leaves out items never attempted."""
    succeeded = sum(1 for r in results if r["status"] == "success")
    skipped = sum(1 for r in results if r["status"] == "not_attempted")
    summary = {
        "total": len(results),
        "succeeded": succeeded,
        "failed": len(results) - succeeded - skipped,
    }
    if skipped:
        summary["not_attempted"] = skipped
    return {**summary, "results": results}
