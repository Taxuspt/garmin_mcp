"""An overall time limit for one tool call.

``_GarminProxy`` limits each Garmin request, but a tool can make dozens of
them, and MCP clients give up on the whole call (after about 4 minutes in
Claude Desktop). The server sets a deadline when a call arrives; the proxy
gives each request only the time that is left and refuses to send any more
once it has passed. Tools that read day by day return what they have.
"""
import contextlib
import time
from contextvars import ContextVar
from typing import Any, Dict, Optional

_deadline: ContextVar[Optional[float]] = ContextVar("tool_deadline", default=None)


class ToolDeadlineExceeded(TimeoutError):
    """The tool call ran out of time.

    ``sent`` is False when the request was never sent, so a write certainly
    did not happen.
    """

    def __init__(self, message: str, sent: bool):
        super().__init__(message)
        self.sent = sent


@contextlib.contextmanager
def tool_deadline(seconds: float):
    """Limit the enclosed tool call; 0 means no limit."""
    token = _deadline.set(time.monotonic() + seconds if seconds else None)
    try:
        yield
    finally:
        _deadline.reset(token)


def remaining() -> Optional[float]:
    """Seconds left for this tool call (0 once passed), or None if unlimited."""
    deadline = _deadline.get()
    return None if deadline is None else max(0.0, deadline - time.monotonic())


def partial_range(next_date: str, end_date: str) -> Dict[str, Any]:
    """Fields that tell the caller a date range was only read in part."""
    return {
        "incomplete": True,
        "continue_from": next_date,
        "warning": (
            f"The time limit was reached before {next_date} to {end_date} could be "
            f"read. Call again with start_date={next_date} for the rest."
        ),
    }
