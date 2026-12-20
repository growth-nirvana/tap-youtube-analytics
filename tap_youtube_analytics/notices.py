"""Lines the Aria runner reads on stderr (aria-runner docs/connector-contract.md).

- `REQUEST FAILED {json}`: the request the tap gave up on, naming the channel (account_id), so a
  run over several channels can set the failing one aside and load the others.
- `YOUTUBE NOTICE {json}`: something a person should know that doesn't fail the run (a reporting
  job created today, report days YouTube no longer keeps, a channel the sign-in can't reach).
- `ARIA {json}`: progress (stream.progress while report days download).

Fields carry ids, counts, dates and HTTP statuses only: never a token or a record value.
"""

from __future__ import annotations

import json
from typing import Any, Dict

from singer import get_logger

from tap_youtube_analytics.client import QUOTA_REASONS, RATE_REASONS, ApiError

LOGGER = get_logger()
TAP = "tap-youtube-analytics"
NOTICE_MARKER = "YOUTUBE NOTICE"


def _cause(exc: ApiError) -> str | None:
    if exc.reason in QUOTA_REASONS or exc.reason in RATE_REASONS or exc.status == 429:
        return "quota"
    if exc.status == 0:
        return "timeout"
    if exc.status >= 500:
        return "server_error"
    if exc.status in (401, 403):
        return "permission_denied"
    if exc.status == 400:
        return "request_rejected"
    return None


def request_failed(exc: BaseException, stream: str, channel_id: str | None, **extra: Any) -> None:
    detail: Dict[str, Any] = {"tap": TAP, "stream": stream, "account_id": (channel_id or "")[:64] or None, "error": type(exc).__name__}
    if isinstance(exc, ApiError):
        detail.update(
            status=exc.status or None,
            reason=exc.reason or None,
            vendor_message=exc.message or None,
            endpoint=exc.endpoint or None,
            attempts=exc.attempts,
            cause=_cause(exc),
            transient=exc.transient,
        )
    detail.update(extra)
    try:
        exc.reported = True  # type: ignore[attr-defined]
    except AttributeError:
        pass
    LOGGER.error("REQUEST FAILED %s", json.dumps({k: v for k, v in detail.items() if v is not None}))


def notice(code: str, stream: str, channel_id: str | None, message: str, **extra: Any) -> None:
    detail = {"code": code, "stream": stream, "channel_id": channel_id, "message": message, **extra}
    LOGGER.warning("%s %s", NOTICE_MARKER, json.dumps({k: v for k, v in detail.items() if v is not None}))


def progress(stream: str, done: int, total: int | None = None, unit: str = "rows") -> None:
    event: Dict[str, Any] = {"v": 1, "kind": "stream.progress", "stream": stream, "done": done, "unit": unit}
    if total is not None:
        event["total"] = total
    LOGGER.info("ARIA %s", json.dumps(event))
