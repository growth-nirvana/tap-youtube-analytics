"""HTTP for the three YouTube APIs: the Data API (metadata), the Reporting API (bulk daily
reports) and the Analytics API (audience retention), all signed with one Google refresh token.

Retries: connection errors, timeouts, 429, 5xx and Google's per-minute rate limits
(rateLimitExceeded, userRateLimitExceeded) back off and try again. A daily quota that is used up
(quotaExceeded, dailyLimitExceeded) is not retried: it lasts until midnight Pacific time.
Nothing here logs a token, a secret or a response body.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Mapping, Optional

import requests
from singer import get_logger

LOGGER = get_logger()

TOKEN_URL = "https://oauth2.googleapis.com/token"
DATA_API = "https://youtube.googleapis.com/youtube/v3"
REPORTING_API = "https://youtubereporting.googleapis.com/v1"
ANALYTICS_API = "https://youtubeanalytics.googleapis.com/v2"
DEFAULT_USER_AGENT = "tap-youtube-analytics"
REQUEST_TIMEOUT = 300
MAX_ATTEMPTS = 6
# Google's reasons for a per-minute limit (retried) and a daily quota (not retried).
RATE_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "backendError", "internalError"}
QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded"}
_SAFE_MESSAGE = re.compile(r"[^A-Za-z0-9 .,:;'()!?/_-]")


class ApiError(Exception):
    """A request the tap gave up on. status: the HTTP status (0: no answer); reason: Google's
    errors[0].reason when it gave one; message: Google's message, reduced to plain characters."""

    def __init__(self, status: int, reason: str = "", message: str = "", endpoint: str = "", attempts: int = 1) -> None:
        self.status = status
        self.reason = reason
        self.message = message
        self.endpoint = endpoint
        self.attempts = attempts
        super().__init__(f"HTTP {status} {reason or ''} on {endpoint}: {message}".strip())

    @property
    def transient(self) -> bool:
        return self.status == 0 or self.status == 429 or self.status >= 500 or self.reason in RATE_REASONS or self.reason in QUOTA_REASONS


def _google_error(response: requests.Response) -> tuple[str, str]:
    """(reason, message) from Google's error body, without anything but plain words."""
    try:
        body = response.json()
    except ValueError:
        return "", ""
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, str):
        # The token endpoint: {"error": "invalid_grant", "error_description": "..."}
        return error, _SAFE_MESSAGE.sub("", str(body.get("error_description") or ""))[:200]
    if not isinstance(error, dict):
        return "", ""
    reasons = [e.get("reason") for e in error.get("errors") or [] if isinstance(e, dict) and e.get("reason")]
    reason = str(reasons[0]) if reasons else str(error.get("status") or "")
    return reason, _SAFE_MESSAGE.sub("", str(error.get("message") or ""))[:200]


def _endpoint(url: str) -> str:
    path = requests.utils.urlparse(url).path or "/"
    # A report's download URL carries ids, not secrets; keep its shape only.
    return re.sub(r"[^A-Za-z0-9_./-]", "", path)[:160] or "/"


class Client:
    def __init__(self, config: Mapping[str, Any], session: Optional[requests.Session] = None, sleep=time.sleep) -> None:
        self.config = config
        self.session = session or requests.Session()
        self.sleep = sleep
        self.user_agent = str(config.get("user_agent") or DEFAULT_USER_AGENT)
        self.timeout = float(config.get("request_timeout") or REQUEST_TIMEOUT)
        self._token: Optional[str] = None
        self._expires = datetime.min.replace(tzinfo=timezone.utc)
        self.requests_made = 0

    # -- auth --------------------------------------------------------------------------------
    def access_token(self) -> str:
        if self._token and self._expires > datetime.now(timezone.utc) + timedelta(seconds=60):
            return self._token
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = self.session.post(
                    TOKEN_URL,
                    data={
                        "grant_type": "refresh_token",
                        "client_id": self.config["client_id"],
                        "client_secret": self.config["client_secret"],
                        "refresh_token": self.config["refresh_token"],
                    },
                    headers={"User-Agent": self.user_agent},
                    timeout=60,
                )
            except (requests.ConnectionError, requests.Timeout):
                if attempt == MAX_ATTEMPTS:
                    raise ApiError(0, "", "no answer from Google's token endpoint", "/token", attempt)
                self.sleep(min(60, 2**attempt))
                continue
            if response.status_code >= 500 and attempt < MAX_ATTEMPTS:
                self.sleep(min(60, 2**attempt))
                continue
            if response.status_code != 200:
                reason, message = _google_error(response)
                # "invalid_grant" on stderr is how the runner knows the sign-in must be done again.
                LOGGER.error("Google token refresh refused: HTTP %s %s", response.status_code, reason or "")
                raise ApiError(response.status_code, reason, message, "/token", attempt)
            data = response.json()
            self._token = data["access_token"]
            self._expires = datetime.now(timezone.utc) + timedelta(seconds=int(data.get("expires_in") or 3600))
            return self._token
        raise ApiError(0, "", "no answer from Google's token endpoint", "/token", MAX_ATTEMPTS)

    # -- requests ----------------------------------------------------------------------------
    def request(self, method: str, url: str, *, params: Optional[Dict[str, Any]] = None, json_body: Any = None, stream: bool = False) -> requests.Response:
        endpoint = _endpoint(url)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            headers = {"Authorization": f"Bearer {self.access_token()}", "User-Agent": self.user_agent, "Accept": "application/json"}
            try:
                self.requests_made += 1
                response = self.session.request(method, url, params=params, json=json_body, headers=headers, timeout=self.timeout, stream=stream)
            except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError) as exc:
                if attempt == MAX_ATTEMPTS:
                    raise ApiError(0, "", type(exc).__name__, endpoint, attempt) from None
                self.sleep(min(120, 2**attempt))
                continue
            if response.status_code < 400:
                return response
            reason, message = _google_error(response)
            if response.status_code == 401 and attempt == 1:
                # An access token that expired early: refresh once.
                self._token = None
                continue
            retry = response.status_code == 429 or response.status_code >= 500 or reason in RATE_REASONS
            if retry and attempt < MAX_ATTEMPTS:
                wait = min(120, 2**attempt)
                LOGGER.info("HTTP %s %s on %s; trying again in %ss (attempt %s of %s)", response.status_code, reason, endpoint, wait, attempt, MAX_ATTEMPTS)
                self.sleep(wait)
                continue
            raise ApiError(response.status_code, reason, message, endpoint, attempt)
        raise ApiError(0, "", "gave up", endpoint, MAX_ATTEMPTS)

    def get_json(self, url: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self.request("GET", url, params=params).json()

    def post_json(self, url: str, body: Any) -> Dict[str, Any]:
        return self.request("POST", url, json_body=body).json()

    def pages(self, url: str, params: Dict[str, Any], items_key: str = "items"):
        """Every item of a paged list (pageToken / nextPageToken)."""
        token = None
        while True:
            query = {**params, **({"pageToken": token} if token else {})}
            body = self.get_json(url, query)
            for item in body.get(items_key) or []:
                if isinstance(item, dict):
                    yield item
            token = body.get("nextPageToken")
            if not token:
                return

    def download(self, url: str, target) -> int:
        """Write a report file to target (a binary file), trying the whole download again on a
        broken connection; returns its bytes."""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            target.seek(0)
            target.truncate()
            response = self.request("GET", url, stream=True)
            size = 0
            try:
                for chunk in response.iter_content(chunk_size=1 << 20):
                    if chunk:
                        target.write(chunk)
                        size += len(chunk)
                return size
            except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError) as exc:
                if attempt == MAX_ATTEMPTS:
                    raise ApiError(0, "", type(exc).__name__, _endpoint(url), attempt) from None
                self.sleep(min(120, 2**attempt))
            finally:
                response.close()
        raise ApiError(0, "", "gave up", _endpoint(url), MAX_ATTEMPTS)
