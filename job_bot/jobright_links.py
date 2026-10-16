"""Resolve Jobright listings to the employer's own application URL.

Jobright's public window links every role back to ``jobright.ai/jobs/info/<id>``.
The employer's real posting is served on the job's own detail route, but only to a
signed-in session. Configure ``JOBRIGHT_EMAIL`` and ``JOBRIGHT_PASSWORD`` to obtain
and renew that session automatically, or supply a fixed ``JOBRIGHT_SESSION_ID``.
Non-production processes use the corresponding ``_DEV`` variables.

Two properties keep this cheap and safe to run continuously:

* The authenticated job-detail API returns original employer links directly,
  without Next.js build IDs or its intermittent signed-out page responses.
* Every resolution is remembered for the life of the process. The public window holds
  the same thirty roles for hours, so a poll resolves only what it has never seen --
  a handful a day, not thirty a minute.

Missing employer links quietly retain the Jobright URL and retry after five minutes.
Other failed resolutions alert the operator. Login failures cool down for an hour;
repeated transport failures pause resolution for an hour and then retry automatically.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from dataclasses import dataclass, replace, field
from http.cookies import SimpleCookie
from typing import TYPE_CHECKING, Any, Callable, Mapping, Sequence
from urllib.parse import quote, urlsplit

from job_bot.feed_health import format_status
from job_bot.environment import environment_key
from job_bot.utils.feed_normalization import sanitize_application_url
from job_bot.utils.http import classify_jobright_failure, extract_http_status
from job_bot.utils.notify import Notifier
from job_bot.alert_details import render_operator_details

if TYPE_CHECKING:  # pragma: no cover - import cycle only matters for type checkers
    from job_bot.github_feeds import JobObservation
    from job_bot.utils.http import ImpersonatingHttpClient

JOBRIGHT_SESSION_ENV = "JOBRIGHT_SESSION_ID"
JOBRIGHT_EMAIL_ENV = "JOBRIGHT_EMAIL"
JOBRIGHT_PASSWORD_ENV = "JOBRIGHT_PASSWORD"
JOBRIGHT_ALERT_USER_ENV = "JOBRIGHT_ALERT_USER_ID"
LOGIN_URL = "https://swan-api.jobright.ai/swan/auth/login/pwd"
SESSION_CHECK_URL = "https://swan-api.jobright.ai/swan/auth/newinfo"
AUTH_RETRY_COOLDOWN_SECONDS = 3600
AUTH_MIN_INTERVAL_SECONDS = 60


def alert_mention(user_id: str) -> str:
    """Render a Discord user id as a mention, or nothing when unset."""
    user_id = (user_id or "").strip()
    return f"<@{user_id}>" if user_id.isdigit() else ""

DETAIL_API_BASE = "https://swan-api.jobright.ai/swan/share/job/"
JOB_RETRY_SECONDS = 300
SESSION_CHECK_CACHE_SECONDS = 10

# Space authenticated requests instead of bursting through a whole new window.
RESOLVE_CONCURRENCY = 1
DETAIL_REQUEST_INTERVAL_SECONDS = 1.0

# Remembering every resolution forever would grow without bound in a process that runs
# for weeks. Roles leave the window long before this, so the cap only ever trims ids
# that will not be asked for again.
LINK_CACHE_LIMIT = 20_000

# Persistent transport failures pause work rather than hammering an unavailable
# endpoint. The pause expires automatically; individual missing links stay local.
FAILURE_STREAK_LIMIT = 8

FAILURE_HEADLINES = {
    "session_rejected": "Jobright refused the session",
    "blocked": "Jobright refused the job-detail request",
    "throttled": "Jobright is rate-limiting requests",
    "proxy_error": "the configured proxy failed",
    "timeout": "our HTTP client timed out waiting for Jobright",
    "upstream_error": "Jobright returned a server error",
    "unreadable_payload": "Jobright returned malformed job data",
}


@dataclass(frozen=True)
class _Attempt:
    """What one resolution attempt produced, and what it proved about the failure.

    ``reason`` is empty exactly when the attempt worked. It is written in the same
    vocabulary the window's own health alerts use, so one Jobright outage reads the
    same way whether it hit the window or the links.
    """

    url: str = ""
    verdict: str = "unknown"  # authenticated | anonymous | unknown
    reason: str = ""
    detail: str = ""
    status: int | None = None
    metrics: dict = field(default_factory=dict)
    operation: str = "resolve Jobright employer URL"
    next_step: str = ""


def _detail_url(job_id: str) -> str:
    return DETAIL_API_BASE + quote(job_id, safe="")


def _extract_original_url(payload: object) -> tuple[str, str]:
    """Read the authenticated API envelope; malformed data is not an expired session."""
    if not isinstance(payload, Mapping) or payload.get("success") is not True:
        return "", "unknown"
    result = payload.get("result")
    if not isinstance(result, Mapping):
        return "", "unknown"
    if result.get("logined") is False:
        return "", "anonymous"
    if result.get("logined") is not True:
        return "", "unknown"
    detail = result.get("jobDetail")
    job = detail.get("jobResult") if isinstance(detail, Mapping) else None
    if not isinstance(job, Mapping):
        return "", "unknown"
    for key in ("originalUrl", "applyLink"):
        raw_url = job.get(key)
        if not isinstance(raw_url, str):
            continue
        candidate = sanitize_application_url(raw_url)
        if candidate.url and not (
            candidate.host == "jobright.ai" or candidate.host.endswith(".jobright.ai")
        ):
            return candidate.url, "authenticated"
    return "", "authenticated"


class JobrightLinkResolver:
    """Replace Jobright wrapper links with the employer's own posting."""

    def __init__(
        self,
        session_id: str,
        *,
        email: str = "",
        password: str = "",
        notifier: Notifier | None = None,
        request_kwargs: Callable[[], dict[str, Any]] | None = None,
        concurrency: int = RESOLVE_CONCURRENCY,
        request_interval_seconds: float = DETAIL_REQUEST_INTERVAL_SECONDS,
        alert_mention: str = "",
    ) -> None:
        self._session_id = (session_id or "").strip()
        self._email = email.strip()
        self._password = password
        self._auth_lock = asyncio.Lock()
        self._session_version = 0
        self._auth_retry_after = 0.0
        self._last_auth_attempt = float("-inf")
        self._notifier = notifier
        self._alert_mention = alert_mention.strip()
        # Resolution leaves through the same egress as the window it belongs to.
        self._request_kwargs = request_kwargs or (lambda: {})
        self._semaphore = asyncio.Semaphore(max(1, concurrency))
        self._request_lock = asyncio.Lock()
        self._request_interval = max(0.0, request_interval_seconds)
        self._last_detail_at = float("-inf")
        self._logger = logging.getLogger(self.__class__.__name__)
        self._batch_lock = asyncio.Lock()
        self._verification_lock = asyncio.Lock()
        self._checked_version = -1
        self._checked_at = float("-inf")
        self._job_retry_after: dict[str, float] = {}
        # Cache successful employer URLs; missing links get a timed per-job retry.
        self._links: dict[str, str] = {}
        self._failure_streak = 0
        # Why the failures happened, so the alert can name the real cause instead of
        # blaming the cookie for a host that cannot reach Jobright at all.
        self._failure_reasons: Counter[str] = Counter()
        self._last_failure: _Attempt | None = None
        self._retry_after = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self._session_id or self._email or self._password)

    @property
    def _can_login(self) -> bool:
        return bool(self._email and self._password)

    @property
    def cached_links(self) -> int:
        return len(self._links)

    @property
    def suspended(self) -> bool:
        return time.monotonic() < self._retry_after

    def _headers(self) -> dict[str, str]:
        return {
            "Cookie": f"SESSION_ID={self._session_id}",
            "Accept": "application/json",
            "Origin": "https://jobright.ai",
            "Referer": "https://jobright.ai/",
        }

    async def _renew_session(
        self, http_client: "ImpersonatingHttpClient", rejected_version: int
    ) -> bool:
        """Log in once for concurrent rejected requests; never log credentials.

        Authentication uses one request per stage, without redirects, automatic
        retries, or saving cookies into the shared anonymous feed client's jar.
        The replacement cookie remains in memory; .env is never rewritten.
        """
        async with self._auth_lock:
            if self._session_version != rejected_version:
                return True
            now = time.monotonic()
            if now < self._auth_retry_after:
                return False
            if now - self._last_auth_attempt < AUTH_MIN_INTERVAL_SECONDS:
                # Even a freshly verified login can be refused by the detail route.
                # Pause that failure instead of submitting the password every poll.
                self._auth_retry_after = now + AUTH_RETRY_COOLDOWN_SECONDS
                return False
            self._last_auth_attempt = now
            stage = "configuration"
            status = None
            started = time.monotonic()
            try:
                if not self._can_login:
                    raise ValueError(f"Set both {environment_key(JOBRIGHT_EMAIL_ENV)} and {environment_key(JOBRIGHT_PASSWORD_ENV)}")
                request_options = {
                    **self._request_kwargs(),
                    "retry": False,
                    "include_error_body": False,
                    "allow_redirects": False,
                    "discard_cookies": True,
                }
                headers = {
                    "Accept": "application/json",
                    "Origin": "https://jobright.ai",
                    "Referer": "https://jobright.ai/",
                    "Cookie": "",
                }
                stage = "login"
                response = await http_client.request(
                    "POST", LOGIN_URL, headers=headers,
                    json={"email": self._email, "password": self._password},
                    **request_options,
                )
                status = response.status_code
                payload = response.json()
                if not isinstance(payload, Mapping) or payload.get("success") is not True:
                    raise ValueError("Login rejected or response malformed")
                cookie_value = ""
                for header in response.headers.get_list("set-cookie"):
                    cookies = SimpleCookie()
                    cookies.load(header)
                    if "SESSION_ID" in cookies:
                        cookie_value = cookies["SESSION_ID"].value
                if not cookie_value or any(char in cookie_value for char in "\r\n;"):
                    raise ValueError("Login returned no usable SESSION_ID")
                stage = "session verification"
                status = None
                response = await http_client.request(
                    "GET", SESSION_CHECK_URL,
                    headers={**headers, "Cookie": f"SESSION_ID={cookie_value}"},
                    **request_options,
                )
                status = response.status_code
                payload = response.json()
                result = payload.get("result") if isinstance(payload, Mapping) else None
                if (not isinstance(result, Mapping) or payload.get("success") is not True
                        or result.get("logined") is not True):
                    raise ValueError("New session was not authenticated")
            except Exception as exc:
                delay = max(AUTH_RETRY_COOLDOWN_SECONDS, getattr(exc, "retry_after_seconds", 0))
                self._auth_retry_after = time.monotonic() + delay
                # Upstream bodies and exception messages can echo login secrets.
                # Keep the stage, exception type, and status, never their contents.
                failure_status = extract_http_status(exc) or status
                detail = f"{stage} failed ({type(exc).__name__}); retry in {delay:g}s."
                if stage == "configuration" or failure_status in (200, 401):
                    detail += (
                        f" Check {environment_key(JOBRIGHT_EMAIL_ENV)} and {environment_key(JOBRIGHT_PASSWORD_ENV)} and whether the account "
                        "can sign in with a password."
                    )
                self._logger.warning("jobright_auth_failed stage=%s type=%s status=%s retry_in=%s",
                                     stage, type(exc).__name__, failure_status, delay)
                await self._record_attempt(_Attempt(
                    reason="authentication_failed", detail=detail,
                    status=failure_status,
                    operation=f"Jobright {stage}",
                    metrics={**getattr(exc, "http_diagnostics", {}), "operation_elapsed_seconds": round(time.monotonic() - started, 3),
                             "cooldown_seconds": delay},
                    next_step=f"Authentication retries after {delay:g}s; check the selected environment's account configuration and password sign-in.",
                ))
                return False
            self._session_id = cookie_value
            self._session_version += 1
            self._auth_retry_after = 0.0
            self._failure_streak = 0
            self._failure_reasons.clear()
            self._logger.info("jobright_session_renewed")
            return True

    def _egress_label(self) -> str:
        """Name the address these requests leave through, for the alert.

        Credentials never reach here: the proxy URL carries none, and curl is handed
        the pair separately.
        """
        proxy = str(self._request_kwargs().get("proxy") or "")
        return urlsplit(proxy).netloc.rsplit("@", 1)[-1] or "direct"

    async def _check_and_recover_session(
        self, http_client: "ImpersonatingHttpClient", rejected_version: int
    ) -> bool:
        """Verify a rejected detail response before deciding to replace the session."""
        async with self._verification_lock:
            if rejected_version != self._session_version:
                return True
            now = time.monotonic()
            if now < self._auth_retry_after:
                return False
            if (self._checked_version == rejected_version
                    and now - self._checked_at < SESSION_CHECK_CACHE_SECONDS):
                return True
            started = time.monotonic()
            status = None
            try:
                response = await http_client.request(
                    "GET", SESSION_CHECK_URL, headers=self._headers(),
                    retry=False, include_error_body=False,
                    allow_redirects=False, discard_cookies=True,
                    **self._request_kwargs(),
                )
                status = response.status_code
                payload = response.json()
                result = payload.get("result") if isinstance(payload, Mapping) else None
                if (not isinstance(result, Mapping) or payload.get("success") is not True
                        or type(result.get("logined")) is not bool):
                    raise ValueError("Session check response is malformed")
                authenticated = result["logined"]
            except Exception as error:
                if extract_http_status(error) == 401:
                    authenticated = False
                else:
                    delay = max(AUTH_RETRY_COOLDOWN_SECONDS,
                                getattr(error, "retry_after_seconds", 0))
                    self._auth_retry_after = time.monotonic() + delay
                    await self._record_attempt(_Attempt(
                        reason="session_check_failed", status=extract_http_status(error) or status,
                        detail=f"Session verification failed ({type(error).__name__}); retry in {delay:g}s",
                        operation=f"verify Jobright session GET {SESSION_CHECK_URL}",
                        metrics={**getattr(error, "http_diagnostics", {}), "operation_elapsed_seconds": round(time.monotonic() - started, 3),
                                 "cooldown_seconds": delay},
                        next_step=f"Wait {delay:g}s before verification is retried; this failure alone does not prove session expiration.",
                    ))
                    return False
            if authenticated:
                self._checked_version = rejected_version
                self._checked_at = time.monotonic()
                self._logger.info("jobright_session_still_valid retrying_detail")
                return True
            if self._can_login:
                return await self._renew_session(http_client, rejected_version)
            return False

    async def _resolve_one(
        self, http_client: "ImpersonatingHttpClient", job_id: str
    ) -> _Attempt:
        started = time.monotonic()
        wait = 0.0
        try:
            async with self._request_lock:
                wait = self._request_interval - (time.monotonic() - self._last_detail_at)
                if wait > 0:
                    await asyncio.sleep(wait)
                self._last_detail_at = time.monotonic()
            payload, _, status = await http_client.get_json(
                _detail_url(job_id), headers=self._headers(),
                retry=False, include_error_body=False, allow_redirects=False, discard_cookies=True,
                **self._request_kwargs(),
            )
        except Exception as error:
            status = extract_http_status(error)
            reason = (
                "session_rejected" if status == 401 else
                "unreadable_payload" if isinstance(error, (ValueError, TypeError, KeyError)) else
                classify_jobright_failure(error)
            )
            if reason == "throttled":
                self._retry_after = time.monotonic() + max(
                    AUTH_RETRY_COOLDOWN_SECONDS, getattr(error, "retry_after_seconds", 0)
                )
            return _Attempt(reason=reason, status=status,
                            detail=f"Job {job_id}: {type(error).__name__} ({format_status(status)}). " + getattr(error, "scrape_explanation", ""),
                            operation=f"resolve employer URL GET {_detail_url(job_id)}",
                            metrics={**getattr(error, "http_diagnostics", {}), "operation_elapsed_seconds": round(time.monotonic() - started, 3),
                                     "pacing_wait_seconds": round(max(0, wait), 3)},
                            next_step="No additional retry in this batch; later polls retry unless a shared cooldown is active.")
        metrics = {"operation_elapsed_seconds": round(time.monotonic() - started, 3),
                   "pacing_wait_seconds": round(max(0, wait), 3), "status": status}
        url, verdict = _extract_original_url(payload)
        if verdict == "anonymous":
            return _Attempt(verdict=verdict, reason="session_rejected", status=status,
                            detail=f"Job-detail API reported logined=false for job {job_id}; verifying session", metrics=metrics,
                            next_step="Verify the session before renewing it; keep the Jobright URL until resolution succeeds.")
        if verdict == "unknown":
            return _Attempt(reason="unreadable_payload", status=status,
                            detail=f"Job {job_id}: malformed job-detail API response", metrics=metrics)
        if not url:
            return _Attempt(reason="missing_employer_url", status=status,
                            detail=f"Job {job_id}: authenticated response has no usable originalUrl or applyLink", metrics=metrics,
                            next_step=f"Retry this job after {JOB_RETRY_SECONDS}s; a missing URL does not invalidate the account session.")
        return _Attempt(url=url, verdict="authenticated")

    async def _record_attempt(self, attempt: _Attempt) -> None:
        """Keep missing-link fallbacks quiet; alert and account for other failures."""
        if attempt.reason == "missing_employer_url":
            # The job can still publish through Jobright. Do not notify or let
            # these per-job fallbacks contribute to the shared failure limit.
            return
        if attempt.verdict == "authenticated":
            self._failure_streak = 0
            self._failure_reasons.clear()
            self._last_failure = None
            return
        self._failure_streak += 1
        self._failure_reasons[attempt.reason or "unavailable"] += 1
        self._last_failure = attempt
        pauses = (self._failure_streak >= FAILURE_STREAK_LIMIT and not self.suspended
                  and attempt.reason not in {"authentication_failed", "detail_session_mismatch"}
                  and not (attempt.reason == "session_rejected" and self._can_login))
        next_step = (f"Pause unresolved-link requests for {AUTH_RETRY_COOLDOWN_SECONDS}s, then retry automatically."
                     if pauses else attempt.next_step or "No additional retry in this batch; later polls retry unless a cooldown is active.")
        details = render_operator_details(
            stage=attempt.operation, observed=attempt.detail,
            metrics={**attempt.metrics, "status": attempt.status if attempt.status is not None else "unavailable",
                     "consecutive_failures": self._failure_streak, "failure_limit": FAILURE_STREAK_LIMIT,
                     "cached_links": len(self._links)},
            expected="A verified account response containing a usable employer URL.",
            impact="Unresolved jobs keep their Jobright application links; cached employer links remain available.",
            next_step=next_step, limit=1400,
        )
        if self._notifier is not None:
            await self._notifier.send(
                f"🔴 {self._alert_mention} Jobright employer-link error — "
                f"{attempt.reason or 'unavailable'} via {self._egress_label()} "
                f"(attempt {self._failure_streak}, {format_status(attempt.status)})\n"
                f"{details}\nTechnical evidence: {attempt.detail}"
            )
        # Login failures recover on a timed retry instead of requiring a restart.
        if attempt.reason == "authentication_failed" or (
            attempt.reason == "session_rejected" and self._can_login
        ):
            return
        if attempt.reason == "detail_session_mismatch":
            return
        if self._failure_streak < FAILURE_STREAK_LIMIT or self.suspended:
            return
        self._retry_after = time.monotonic() + AUTH_RETRY_COOLDOWN_SECONDS

        reason, _ = self._failure_reasons.most_common(1)[0]
        breakdown = ", ".join(
            f"{name}={count}" for name, count in sorted(self._failure_reasons.items())
        )
        headline = FAILURE_HEADLINES.get(reason, f"employer links are failing ({reason})")
        egress = self._egress_label()
        status = format_status(attempt.status)
        self._logger.error(
            "jobright_links_paused reason=%s status=%s egress=%s "
            "consecutive_failures=%s breakdown=%s detail=%s",
            reason,
            attempt.status if attempt.status is not None else "none",
            egress,
            self._failure_streak,
            breakdown,
            attempt.detail,
            extra={"alert_metrics": {"consecutive_failures": self._failure_streak,
                                     "cooldown_seconds": AUTH_RETRY_COOLDOWN_SECONDS, "cached_links": len(self._links)}},
        )
        if self._notifier is None:
            return
        mention = f" {self._alert_mention}" if self._alert_mention else ""
        await self._notifier.send(
            f"🔴{mention} Jobright employer links paused for an hour — {headline} "
            f"({status}, egress {egress}) after {self._failure_streak} attempts. "
            f"Links have fallen back to Jobright links.\n"
            f"Reasons: {breakdown}\n{details}\nAutomatic retry follows the cooldown."
        )

    def _remember(self, job_id: str, url: str) -> None:
        if len(self._links) >= LINK_CACHE_LIMIT:
            # Oldest first: dicts preserve insertion order, and anything this old has
            # long since left the window.
            for stale in list(self._links)[: LINK_CACHE_LIMIT // 4]:
                self._links.pop(stale, None)
        self._links[job_id] = url
        self._job_retry_after.pop(job_id, None)

    async def resolve(
        self,
        http_client: "ImpersonatingHttpClient",
        observations: Sequence["JobObservation"],
    ) -> list["JobObservation"]:
        """Point observations at the employer, keeping Jobright as the fallback.

        Anything that cannot be resolved is returned untouched, so a dead session, a
        Jobright outage, or a role with no employer URL costs the link and nothing
        else.
        """
        if not self.enabled or not observations:
            return list(observations)
        # Both tracks share the same session and cache. Serialize batches while
        # allowing bounded concurrency within each batch and avoiding duplicate work.
        async with self._batch_lock:
            return await self._resolve_batch(http_client, observations)

    async def _resolve_batch(
        self, http_client: "ImpersonatingHttpClient", observations: Sequence["JobObservation"]
    ) -> list["JobObservation"]:
        now = time.monotonic()
        self._job_retry_after = {key: until for key, until in self._job_retry_after.items() if until > now}
        if len(self._job_retry_after) > LINK_CACHE_LIMIT:
            self._job_retry_after.clear()

        pending = sorted(
            {
                observation.external_id
                for observation in observations
                if observation.external_id and observation.external_id not in self._links
                and observation.external_id not in self._job_retry_after
            }
        )

        if pending:
            if self.suspended or time.monotonic() < self._auth_retry_after:
                pending = []
            elif not self._session_id:
                if not await self._renew_session(http_client, self._session_version):
                    pending = []

        if pending:
            async def worker(job_id: str) -> None:
                async with self._semaphore:
                    if self.suspended or time.monotonic() < self._auth_retry_after:
                        return
                    version = self._session_version
                    attempt = await self._resolve_one(http_client, job_id)
                    if attempt.reason in {"upstream_error", "timeout", "unavailable"}:
                        await self._record_attempt(replace(attempt, next_step="Retry this detail once after 5s unless the failure threshold pauses resolution."))
                        if self.suspended:
                            return
                        await asyncio.sleep(5)
                        attempt = await self._resolve_one(http_client, job_id)
                    if attempt.reason == "session_rejected":
                        await self._record_attempt(replace(attempt, next_step="Verify the session, renew only if needed, then retry this detail once."))
                        if not await self._check_and_recover_session(http_client, version):
                            self._job_retry_after[job_id] = time.monotonic() + JOB_RETRY_SECONDS
                            return
                        attempt = await self._resolve_one(http_client, job_id)
                        if attempt.reason == "session_rejected":
                            attempt = replace(attempt, reason="detail_session_mismatch",
                                              detail=f"Job {job_id}: detail stayed signed out after session verification; retrying this job later")
                    # Finish accounting before releasing the worker slot; notifying
                    # Discord can yield while the cooldown is being established.
                    await self._record_attempt(attempt)
                    if attempt.verdict == "authenticated":
                        # Only successful original URLs enter the cache. A missing link
                        # stays retryable, so a later API response can repair it.
                        self._remember(job_id, attempt.url)
                    elif attempt.reason in {"detail_session_mismatch", "missing_employer_url"}:
                        self._job_retry_after[job_id] = time.monotonic() + JOB_RETRY_SECONDS

            await asyncio.gather(*(worker(job_id) for job_id in pending))

        resolved: list["JobObservation"] = []
        hits = 0
        for observation in observations:
            employer_url = self._links.get(observation.external_id, "")
            if not employer_url or employer_url == observation.application_url:
                resolved.append(observation)
                continue
            hits += 1
            resolved.append(
                replace(
                    observation,
                    application_url=employer_url,
                    raw_data={
                        **observation.raw_data,
                        # The publisher renders "Apply directly" plus a "Jobright
                        # fallback" whenever this key is present, so a reader keeps a
                        # working link even if the employer's board moves the posting.
                        "jobright_fallback_url": observation.application_url,
                        "jobright_link_resolved": True,
                    },
                )
            )

        if pending:
            self._logger.info(
                "jobright_links_resolved requested=%s resolved=%s applied=%s cached=%s",
                len(pending),
                sum(1 for job_id in pending if self._links.get(job_id)),
                hits,
                len(self._links),
            )
        return resolved
