"""Resilient HTTP client for communicating with the Overseer REST service."""

from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import re
import socket
import threading
import time
from typing import Optional
import urllib.error
import urllib.request
from common import config

# HTTP status codes and retry limits
HTTP_STATUS_OK = 200
HTTP_STATUS_REQUEST_TIMEOUT = 408
HTTP_STATUS_TOO_MANY_REQUESTS = 429
HTTP_SERVER_ERROR_MIN = 500
HTTP_SERVER_ERROR_MAX = 599
MAX_RETRY_WAIT_SEC = 15.0
HEALTH_CHECK_TIMEOUT_SEC = 5.0
MAX_CITIZEN_CHARS = 32
MAX_PETITION_CHARS = 1024

# Matches "petition 0" or "petition 1" (case-insensitive) as whole words
PETITION_LABEL_PATTERN = re.compile(r"\bpetition\s*([01])\b", re.IGNORECASE)


class OverseerError(Exception):
    """Raised when the Overseer cannot provide a valid verdict after retries."""


@dataclass(frozen=True)
class AdjudicationResult:
    """Structured verdict returned by the Overseer with timing and retry metrics."""

    winner: int
    rationale: str
    elapsed_sec: float
    errors_survived: int


def parse_retry_after(header_value: Optional[str]) -> Optional[float]:
    """Parse an HTTP Retry-After header (seconds or HTTP-date) into delay seconds."""
    if not header_value:
        return None
    cleaned = header_value.strip()
    if not cleaned:
        return None

    try:
        return max(0.0, float(cleaned))
    except ValueError:
        pass

    try:
        retry_dt = parsedate_to_datetime(cleaned)
        if retry_dt.tzinfo is None:
            retry_dt = retry_dt.replace(tzinfo=timezone.utc)
        delta = (retry_dt - datetime.now(timezone.utc)).total_seconds()
        return max(0.0, delta)
    except (TypeError, ValueError, OverflowError):
        return None


def replace_petition_labels(rationale: str, citizen0: str, citizen1: str) -> str:
    """Replace 'petition 0' and 'petition 1' references with actual citizen names."""
    name0 = citizen0.strip() or "Citizen 0"
    name1 = citizen1.strip() or "Citizen 1"

    def _substitute(match: re.Match) -> str:
        # Single-pass replacement prevents a citizen named 'petition 1' from being re-matched.
        return name0 if match.group(1) == "0" else name1

    return PETITION_LABEL_PATTERN.sub(_substitute, rationale)


def _interruptible_wait(delay_sec: float, stop_event: Optional[threading.Event]) -> None:
    """Sleep for delay_sec without busy-waiting, aborting early if stop_event is set."""
    if delay_sec <= 0:
        return
    if stop_event is not None:
        if stop_event.wait(delay_sec):
            raise OverseerError("Overseer request aborted due to Depot shutdown.")
    else:
        time.sleep(delay_sec)


class OverseerClient:
    """Thread-safe HTTP client for the Overseer /health and /adjudicate endpoints."""

    def __init__(
        self,
        base_url: str = config.OVERSEER_BASE_URL,
        request_timeout_sec: float = config.OVERSEER_REQUEST_TIMEOUT_SEC,
        max_retries: int = config.OVERSEER_MAX_RETRIES,
        base_backoff_sec: float = config.OVERSEER_BASE_BACKOFF_SEC,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.request_timeout_sec = request_timeout_sec
        self.max_retries = max_retries
        self.base_backoff_sec = base_backoff_sec

    def _url(self, path: str) -> str:
        """Build a full endpoint URL from the configured base URL."""
        return f"{self.base_url}{path}"

    def check_health(self, timeout_sec: float = HEALTH_CHECK_TIMEOUT_SEC) -> bool:
        """Query GET /health and return True only if the Overseer reports online."""
        req = urllib.request.Request(
            self._url(config.OVERSEER_HEALTH_PATH),
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                if resp.status != HTTP_STATUS_OK:
                    return False
                payload = json.loads(resp.read().decode(config.TEXT_ENCODING))
                return isinstance(payload, dict) and payload.get("status") == "online"
        except (
            urllib.error.URLError,
            TimeoutError,
            socket.timeout,
            OSError,
            json.JSONDecodeError,
            UnicodeDecodeError,
        ):
            return False

    def adjudicate(
        self,
        citizen0: str,
        petition0: str,
        citizen1: str,
        petition1: str,
        stop_event: Optional[threading.Event] = None,
    ) -> AdjudicationResult:
        """Send a pair of petitions to POST /adjudicate with retries and backoff."""
        sanitized_c0 = (citizen0.strip() or "Citizen 0")[:MAX_CITIZEN_CHARS]
        sanitized_c1 = (citizen1.strip() or "Citizen 1")[:MAX_CITIZEN_CHARS]
        sanitized_p0 = petition0[:MAX_PETITION_CHARS]
        sanitized_p1 = petition1[:MAX_PETITION_CHARS]

        if not sanitized_p0 or not sanitized_p1:
            raise OverseerError("Cannot adjudicate empty petition text.")

        request_payload = json.dumps(
            {
                "petitions": [
                    {"citizen": sanitized_c0, "text": sanitized_p0},
                    {"citizen": sanitized_c1, "text": sanitized_p1},
                ]
            }
        ).encode(config.TEXT_ENCODING)

        max_attempts = self.max_retries + 1
        errors_survived = 0
        start_time = time.monotonic()

        for attempt in range(1, max_attempts + 1):
            if stop_event is not None and stop_event.is_set():
                raise OverseerError("Overseer request aborted due to Depot shutdown.")

            retry_after_sec: Optional[float] = None
            last_error_msg = "Unknown Overseer error"

            req = urllib.request.Request(
                self._url(config.OVERSEER_ADJUDICATE_PATH),
                data=request_payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )

            try:
                with urllib.request.urlopen(req, timeout=self.request_timeout_sec) as resp:
                    if resp.status != HTTP_STATUS_OK:
                        raise OverseerError(f"Unexpected HTTP status {resp.status}.")
                    raw_body = resp.read().decode(config.TEXT_ENCODING)
                    verdict = json.loads(raw_body)

                winner = verdict.get("winner") if isinstance(verdict, dict) else None
                rationale = verdict.get("rationale") if isinstance(verdict, dict) else None

                # Explicitly exclude bool because isinstance(True, int) is True in Python.
                if isinstance(winner, bool) or winner not in (0, 1):
                    raise ValueError(f"Invalid 'winner' field from Overseer: {winner!r}")
                if not isinstance(rationale, str):
                    raise ValueError("Missing or non-string 'rationale' from Overseer.")

                formatted_rationale = replace_petition_labels(
                    rationale, sanitized_c0, sanitized_c1
                )
                return AdjudicationResult(
                    winner=winner,
                    rationale=formatted_rationale,
                    elapsed_sec=time.monotonic() - start_time,
                    errors_survived=errors_survived,
                )

            except urllib.error.HTTPError as exc:
                status_code = exc.code
                retry_header = exc.headers.get("Retry-After") if exc.headers else None
                error_detail = self._extract_http_error_message(exc)
                last_error_msg = f"Overseer HTTP {status_code}: {error_detail}"

                is_retryable = (
                    status_code == HTTP_STATUS_TOO_MANY_REQUESTS
                    or status_code == HTTP_STATUS_REQUEST_TIMEOUT
                    or HTTP_SERVER_ERROR_MIN <= status_code <= HTTP_SERVER_ERROR_MAX
                )
                if not is_retryable:
                    raise OverseerError(last_error_msg) from exc

                retry_after_sec = parse_retry_after(retry_header)

            except (
                urllib.error.URLError,
                TimeoutError,
                socket.timeout,
                OSError,
                json.JSONDecodeError,
                UnicodeDecodeError,
                ValueError,
            ) as exc:
                last_error_msg = f"Overseer communication failure: {exc}"

            # Retry with Retry-After or exponential backoff if attempts remain.
            if attempt >= max_attempts:
                raise OverseerError(
                    f"Overseer unavailable after {max_attempts} attempts ({last_error_msg})."
                )

            errors_survived += 1
            if retry_after_sec is not None:
                wait_sec = min(retry_after_sec, MAX_RETRY_WAIT_SEC)
            else:
                backoff = self.base_backoff_sec * (2 ** (attempt - 1))
                wait_sec = min(backoff, MAX_RETRY_WAIT_SEC)
            _interruptible_wait(wait_sec, stop_event)

        raise OverseerError("Overseer failed to return a verdict.")

    @staticmethod
    def _extract_http_error_message(exc: urllib.error.HTTPError) -> str:
        """Safely read and close an HTTPError body to extract any JSON error text."""
        try:
            raw = exc.read().decode(config.TEXT_ENCODING, errors="replace")
        except OSError:
            return exc.reason if isinstance(exc.reason, str) else "HTTP error"
        finally:
            try:
                exc.close()
            except OSError:
                pass

        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and "error" in parsed:
                return str(parsed["error"])
        except json.JSONDecodeError:
            pass
        return raw.strip() or str(exc.reason)