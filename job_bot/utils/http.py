from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import socket
import ssl
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, Mapping, Optional, Sequence
from urllib.parse import unquote, urlsplit, urlunsplit

import aiohttp
from bs4 import BeautifulSoup
from yarl import URL
from curl_cffi import CurlError
from curl_cffi.requests import AsyncSession, Response

if TYPE_CHECKING:
    from job_bot.utils.proxy_routing import SourceProxyRoute


DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS = 3600


def _no_address_for_host(error: BaseException | None, url: str) -> bool:
    """Keep target DNS negatives separate from proxy and temporary resolver errors."""
    if not isinstance(error, aiohttp.ClientConnectorError) or isinstance(error, aiohttp.ClientProxyConnectionError):
        return False
    cause = error.os_error
    return (isinstance(cause, socket.gaierror)
            and cause.errno in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME))
            and error.host == urlsplit(url).hostname)


def retry_after_seconds(value: str | None, *, now: datetime | None = None) -> float:
    """Read Retry-After delay-seconds or HTTP-date; use an hour if it is missing/invalid."""
    raw = (value or "").strip()
    if re.fullmatch(r"[0-9]{1,10}", raw):
        return float(int(raw))
    try:
        deadline = parsedate_to_datetime(raw)
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        return max(0.0, (deadline - (now or datetime.now(timezone.utc))).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return float(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS)


class RateLimitError(RuntimeError):
    """A 429 that must be deferred by the scheduler, not retried inside a poll."""

    def __init__(self, url: str, retry_after: float, *, method: str = "request",
                 elapsed: float | None = None, attempts: int | None = None,
                 timeout: float | None = None, cooldown_active: bool = False) -> None:
        self.retry_after_seconds = retry_after
        self.status = 429
        self.failure_reason = "throttled"
        self.http_diagnostics = {"status": 429, "retry_after_seconds": retry_after,
                                 "request": f"{method} {_diagnostic_url(url)}",
                                 "request_elapsed_seconds": round(elapsed, 3) if elapsed is not None else "unavailable",
                                 "attempts": attempts if attempts is not None else "unavailable",
                                 "timeout_total_seconds": timeout, "cooldown_active": cooldown_active}
        self.scrape_summary = "HTTP 429 rate limit; requests deferred."
        self.scrape_explanation = (("Existing cooldown from HTTP 429; no network attempt made. " if cooldown_active else "Service returned HTTP 429. ")
                                   + f"Cooldown={retry_after:g}s. "
                                   "No immediate retry is made on the deferred path; the owning scheduler retries when due. "
                                   "Check the recorded deadline before testing the endpoint again.")
        super().__init__(f"Request to {_diagnostic_url(url)} {'deferred after earlier HTTP 429' if cooldown_active else 'returned 429'}; retry after {retry_after:g} seconds")


def _diagnostic_url(url: str) -> str:
    parsed = urlsplit(url)
    return urlunsplit((parsed.scheme, parsed.netloc.rsplit("@", 1)[-1], parsed.path, "", ""))


def _cloudflare_challenge(headers: Mapping[str, str]) -> bool:
    return any(key.lower() == 'cf-mitigated' and value.strip().lower() == 'challenge'
               for key, value in headers.items())


class HttpTimeoutError(RuntimeError):
    """A local deadline, with safe timing evidence rather than exception text."""

    def __init__(self, method: str, url: str, *, phase: str, elapsed: float,
                 attempt_elapsed: float, timeout: aiohttp.ClientTimeout,
                 attempts: int, status: int | None = None, content_type: str = "unavailable",
                 next_step: str | None = None) -> None:
        # Never export credentials, query values, fragments, or transport messages.
        endpoint = _diagnostic_url(url)
        limits = ", ".join(f"{name}={value:g}s" for name in ("total", "connect", "sock_connect", "sock_read")
                           if (value := getattr(timeout, name)) is not None and value > 0) or "disabled"
        received = (("No HTTP response headers received" if phase == "waiting for response headers" else
                     "HTTP status unavailable; no complete response returned") if status is None else
                    f"HTTP {status} headers received; response body incomplete")
        next_step = next_step or ("No body-read retry is performed; this request failed." if phase == "reading response body" else
                                 f"Configured transport retries exhausted after {attempts} attempt(s).")
        self.next_step = next_step
        self.status = status
        self.scrape_summary = f"Our HTTP client timed out while {phase}."
        self.scrape_explanation = (
            f"Client-side timeout: request ran {elapsed:.2f}s; last attempt ran {attempt_elapsed:.2f}s. "
            f"Our per-attempt timeout limits: {limits} (total includes connection, headers and body). "
            f"Expected: complete HTTP response. Received: {received}. "
            "The timeout was raised by our client; any HTTP status above is separate evidence. The reason for the delay is unknown. "
            f"Next: {next_step} Compare the public endpoint's latency from the bot host with these limits."
        )
        self.http_diagnostics = {
            "request": f"{method} {endpoint}",
            "phase": phase, "request_elapsed_seconds": round(elapsed, 3),
            "attempt_elapsed_seconds": round(attempt_elapsed, 3), "attempts": attempts,
            "timeout_total_seconds": timeout.total if timeout.total is not None else "disabled", "timeout_connect_seconds": timeout.connect,
            "timeout_sock_connect_seconds": timeout.sock_connect, "timeout_sock_read_seconds": timeout.sock_read,
            "status": status if status is not None else "unavailable", "content_type": content_type,
            "body_kind": "incomplete" if status is not None else "unavailable", "body_chars": "unavailable",
        }
        super().__init__(f"HTTP request failed: {method} {endpoint}\n{self.scrape_explanation}\nHTTP/timing evidence: "
                         + json.dumps(self.http_diagnostics, sort_keys=True))


@dataclass
class _RequestTiming:
    attempts: int = 0
    retries: int = 0
    attempt_started: float = 0.0


class HttpResponseError(RuntimeError):
    """Safe evidence for HTTP, transport and payload failures in either client."""

    def __init__(self, method: str, url: str, *, phase: str, observed: str,
                 elapsed: float, attempts: int | None, timeout: float | None,
                 status: int | None = None, content_type: str = "", body: str | None = None,
                 next_step: str, egress_retryable: bool = False, failure_reason: str = "",
                 body_incomplete: bool = False, response_headers: Mapping[str, str] | None = None,
                 dns_no_address: bool = False) -> None:
        self.status, self.egress_retryable, self.failure_reason = status, egress_retryable, failure_reason
        self.verification_required = False
        self.verification_retry_after_seconds = 0.0
        self.next_step = next_step
        mime = content_type.split(";", 1)[0].strip().lower()
        self.http_diagnostics = {
            "request": f"{method} {_diagnostic_url(url)}",
            "phase": phase, "request_elapsed_seconds": round(elapsed, 3), "attempts": attempts if attempts is not None else "unavailable",
            "timeout_total_seconds": timeout, "status": status if status is not None else "unavailable",
            "content_type": mime if mime in {"application/json", "text/html", "text/plain"} else "other/missing",
            "body_chars": len(body) if body is not None else "unavailable",
            "body_kind": ("incomplete" if body_incomplete else "unavailable" if body is None else "empty" if not body.strip() else
                          "HTML" if body.lstrip().startswith("<") else "non-HTML"),
        }
        if dns_no_address:
            self.http_diagnostics["dns_result"] = "no_address"
            observed += " (DNS returned no address for the requested host)"
        if response_headers is not None:
            # Keep only normalized public protocol signals. Never include
            # cookies, challenge tokens or unvalidated header values.
            headers = {key.lower(): value for key, value in response_headers.items()
                       if key.lower() in {'allow', 'retry-after', 'x-amzn-waf-action'}}
            action = headers.get('x-amzn-waf-action', '').strip().lower()
            methods = [value.strip().upper() for value in headers.get('allow', '').split(',') if value.strip()]
            known_methods = {'GET', 'HEAD', 'POST', 'PUT', 'DELETE', 'PATCH', 'OPTIONS', 'TRACE', 'CONNECT'}
            retry = headers.get('retry-after', '').strip()
            self.http_diagnostics.update(
                waf_action=action if action in {'captcha', 'challenge'} else 'unrecognized' if action else 'absent',
                allow_methods=','.join(dict.fromkeys(methods)) if methods and set(methods) <= known_methods
                              else 'unrecognized' if methods else 'absent',
                retry_after_seconds=int(retry) if re.fullmatch(r'[0-9]{1,10}', retry)
                                    else 'present/non-numeric' if retry else 'absent',
            )
            if (status, action) in {(405, 'captcha'), (202, 'challenge')}:
                self.verification_required = True
                observed += f'; response header identifies AWS WAF {action.upper()}'
            if _cloudflare_challenge(response_headers):
                self.verification_required = True
                # Cloudflare's event reference lets the site owner investigate the
                # rule. The challenge response alone does not identify the rule.
                rays = [value for key, value in response_headers.items() if key.lower() == "cf-ray"]
                ray = rays[0] if len(rays) == 1 else ""
                self.http_diagnostics.update(
                    cf_mitigated="challenge",
                    cf_observed_utc=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                    cf_ray_id=ray if re.fullmatch(r"[0-9a-fA-F]{16}(?:-[A-Z]{3})?", ray) else "unavailable",
                )
                observed += '; response header identifies a Cloudflare verification challenge'
                next_step += (" Ask the site operator to check Cloudflare Security Events for this request "
                              "using UTC time and the Ray ID when available.")
            if self.verification_required:
                self.verification_retry_after_seconds = retry_after_seconds(retry)
                next_step += ' The service requires verification; this client does not solve its challenge.'
                self.next_step = next_step
        self.scrape_summary = observed
        origin = (f"Service returned HTTP {status}" if status is not None and status >= 400 else
                  "Response payload could not be validated" if status is not None else "Client transport failed")
        self.scrape_explanation = (
            f"{origin} during {phase}: {observed}. Expected: a complete accepted HTTP response and valid payload. "
            f"Request ran {elapsed:.2f}s; attempts={attempts if attempts is not None else 'unavailable'}; configured timeout={str(timeout) + 's' if timeout is not None else 'unavailable'} per attempt. "
            f"Impact: this request supplied no usable result. Cause: unknown beyond the observed evidence. Next: {next_step}"
        )
        status_text = f" returned {status}" if status is not None else " failed"
        super().__init__(f"HTTP request failed for {_diagnostic_url(url)}: {method}{status_text}\n"
                         + self.scrape_explanation + "\nHTTP/body evidence: "
                         + json.dumps(self.http_diagnostics, sort_keys=True))


class WorkdayUnavailableError(HttpResponseError):
    """Workday's explicit origin-unavailable page, never an inferred outage."""


class OracleUnavailableError(HttpResponseError):
    """Oracle's explicit outage notice on the public JPMC requisition API."""


def _oracle_outage(method: str, url: str, response, body: str) -> bool:
    root = "https://jpmc.fa.oraclecloud.com/hcmRestApi/resources/latest/"
    endpoints = {root + "recruitingCEJobRequisitions", root + "recruitingCEJobRequisitionDetails"}
    if (method != "GET" or url not in endpoints or str(getattr(response, "url", url)).split("?", 1)[0] != url
            or any(k.lower() in {"location", "x-amzn-waf-action"} for k in response.headers)
            or response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "text/html"
            or not 0 < len(body) <= 16384):
        return False
    page = BeautifulSoup(body, "html.parser")
    for element in page(["script", "style", "template"]):
        element.decompose()
    visible = " ".join(page.get_text(" ", strip=True).lower().split())
    return (page.title is not None and page.title.get_text(strip=True) == "Unplanned Outage"
            and "the oracle cloud fusion applications service you are trying to access is temporarily unavailable" in visible
            and not any(marker in visible for marker in ("access denied", "verify you are human", "captcha")))


def _workday_cxs_url(url: str) -> bool:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    return (parsed.scheme == "https"
            and any(host.endswith("." + domain) for domain in ("myworkdayjobs.com", "myworkdaysite.com"))
            and parsed.path.startswith("/wday/cxs/"))


@lru_cache(maxsize=1)
def _workday_ssl_context() -> ssl.SSLContext:
    """Use standard-library HTTPS TLS settings for public Workday APIs.

    November 2026 server A/B tests isolated post-handshake-auth advertisement:
    disabling it received a Cloudflare challenge; enabling it returned job JSON.
    This matches http.client/urllib, without changing identity or verification.
    Construct off the event loop because loading CA certificates can block.
    """
    context = ssl.create_default_context()
    context.set_alpn_protocols(["http/1.1"])
    context.post_handshake_auth = True
    return context


def _workday_origin_down(body: str) -> bool:
    # Challenge scripts can contain unrelated error text. Only inspect visible
    # page text, and retain none of the body (which includes IP/support IDs).
    page = BeautifulSoup(body, "html.parser")
    for element in page(["script", "style", "template"]):
        element.decompose()
    visible = " ".join(page.get_text(" ", strip=True).lower().split())
    return all(marker in visible for marker in (
        "please contact workday support", "web server is down",
        "the web server is not returning a connection", "error reference number: 521",
    )) and not any(marker in visible for marker in ("access denied", "verify you are human", "captcha"))


def workday_unavailability(error: BaseException) -> WorkdayUnavailableError | None:
    """Retain the verified signal through adapters that wrap HTTP failures."""
    for item in _exception_chain(error):
        if isinstance(item, WorkdayUnavailableError):
            return item
        # A distinct HTTP failure or explicitly suppressed context must not be
        # downgraded because an outage happened earlier in the same task.
        if isinstance(item, (HttpResponseError, HttpTimeoutError, RateLimitError)):
            break
        if item.__suppress_context__ and item.__cause__ is None:
            break
    return None


class DiagnosticClientResponse(aiohttp.ClientResponse):
    """Keep body-read evidence even for adapters using request() directly."""

    async def read(self) -> bytes:
        try:
            return await super().read()
        except (TimeoutError, aiohttp.ClientPayloadError) as error:
            context = getattr(self, "_job_bot_request_context", None)
            if context is None:
                raise
            method, url, started, timeout, timing = context
            if isinstance(error, TimeoutError):
                raise HttpTimeoutError(method, url, phase="reading response body",
                    elapsed=time.monotonic() - started, attempt_elapsed=time.monotonic() - timing.attempt_started,
                    timeout=timeout, attempts=timing.attempts, status=self.status,
                    content_type=self.headers.get("Content-Type", "").split(";", 1)[0]
                    if self.headers.get("Content-Type", "").split(";", 1)[0] in {"application/json", "text/html", "text/plain"}
                    else "other/missing") from None
            raise HttpResponseError(method, url, phase="reading response body", observed=type(error).__name__,
                elapsed=time.monotonic() - started, attempts=timing.attempts, timeout=timeout.total,
                status=self.status, content_type=self.headers.get("Content-Type", ""),
                next_step="No body-read retry; the caller controls the next scheduled attempt.") from None


@dataclass(frozen=True)
class ProxyEndpoint:
    """One egress address a request can leave through, such as an ISP proxy.

    Sources that throttle by source address see the proxy's address instead of the
    deployment's. Credentials are kept out of ``url`` so that no log line, error
    message, or repr can carry them.
    """

    url: str
    username: Optional[str] = None
    password: Optional[str] = None

    @property
    def label(self) -> str:
        """Host and port only -- safe to log."""
        split = urlsplit(self.url)
        if not split.hostname:
            return "proxy"
        return f"{split.hostname}:{split.port}" if split.port else split.hostname

    def request_kwargs(self) -> Dict[str, Any]:
        """Keyword arguments that route one request through this proxy.

        curl authenticates a proxy itself, from the pair handed to ``proxy_auth``,
        rather than from a header the caller assembles: for an HTTPS target the
        credentials belong on the ``CONNECT``, and only the client knows how to put
        them there. They stay out of ``url`` so no log line or repr can carry them.
        """
        kwargs: Dict[str, Any] = {"proxy": self.url}
        if self.username is not None:
            kwargs["proxy_auth"] = (self.username, self.password or "")
        return kwargs


def _normalize_proxy_url(raw: str) -> str:
    """Accept the shapes proxy providers actually hand out, not just full URLs.

    Recognized: ``scheme://user:pass@host:port``, ``user:pass@host:port``,
    ``host:port``, ``host:port:user:pass``, and ``user:pass:host:port``. The two
    four-field orders are told apart by which side carries the numeric port, which
    is the only thing that distinguishes them. A missing scheme becomes ``http``,
    the scheme a proxy speaks even when the target it tunnels to is HTTPS.
    """
    token = raw.strip()
    if "://" in token:
        return token
    if "@" in token:
        return f"http://{token}"
    fields = token.split(":")
    if len(fields) == 2:
        return f"http://{token}"
    if len(fields) == 4:
        if fields[1].isdigit():
            host, port, username, password = fields
        elif fields[3].isdigit():
            username, password, host, port = fields
        else:
            raise ValueError(f"invalid proxy entry: {raw!r}")
        return f"http://{username}:{password}@{host}:{port}"
    raise ValueError(f"invalid proxy entry: {raw!r}")


def parse_proxy_endpoint(
    raw_url: str,
    *,
    username: Optional[str] = None,
    password: Optional[str] = None,
) -> ProxyEndpoint:
    """Build an endpoint from a proxy entry, lifting any inline credentials out of it.

    Any shape ``_normalize_proxy_url`` accepts works here. Inline credentials win over
    the shared username/password pair, because they are the per-endpoint ones.
    """
    split = urlsplit(_normalize_proxy_url(raw_url))
    if not split.scheme or not split.hostname:
        raise ValueError(f"invalid proxy entry: {raw_url!r}")
    netloc = split.hostname if split.port is None else f"{split.hostname}:{split.port}"
    return ProxyEndpoint(
        url=urlunsplit((split.scheme, netloc, split.path, split.query, split.fragment)),
        username=unquote(split.username) if split.username else username,
        password=unquote(split.password) if split.password else password,
    )


def read_proxy_list(
    text: str,
    *,
    username: Optional[str] = None,
    password: Optional[str] = None,
    source: str = "proxy list",
) -> tuple[ProxyEndpoint, ...]:
    """Parse a proxy list separated by newlines, commas, or both.

    Provider exports are usually one entry per line, so blank lines and ``#``
    comments are ignored and a malformed entry is skipped with a warning rather than
    taking the runtime down over one typo. Duplicates collapse, since a repeated
    address would otherwise be tried twice while a distinct one went unused.
    """
    endpoints: list[ProxyEndpoint] = []
    seen: set[str] = set()
    for line in text.splitlines():
        entry = line.split("#", 1)[0]
        for candidate in entry.split(","):
            token = candidate.strip()
            if not token:
                continue
            try:
                endpoint = parse_proxy_endpoint(
                    token, username=username, password=password
                )
            except ValueError:
                logging.getLogger(__name__).warning(
                    "proxy_entry_ignored source=%s reason=unrecognized_format", source
                )
                continue
            key = f"{endpoint.url}|{endpoint.username}"
            if key in seen:
                continue
            seen.add(key)
            endpoints.append(endpoint)
    return tuple(endpoints)


def load_proxy_pool(
    urls_env: str,
    *,
    file_env: Optional[str] = None,
    username_env: Optional[str] = None,
    password_env: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> tuple[ProxyEndpoint, ...]:
    """Read a proxy pool from the environment, inline or from a file.

    ``file_env`` names a path to a provider's exported list -- the practical way to
    carry more than a handful of addresses, and one that keeps credentials out of the
    process environment. Entries from the file come first, then any named inline;
    duplicates across the two collapse. An unset or empty configuration yields an
    empty pool, which callers read as "leave through the deployment's own address".
    """
    env = os.environ if environ is None else environ
    username = env.get(username_env) if username_env else None
    password = env.get(password_env) if password_env else None
    logger = logging.getLogger(__name__)

    sources: list[tuple[str, str]] = []
    path = (env.get(file_env, "") if file_env else "").strip()
    if path:
        started = time.monotonic()
        try:
            sources.append((path, Path(path).expanduser().read_text(encoding="utf-8")))
        except OSError as exc:
            # A named-but-unreadable list is an operator error worth seeing, but it
            # must not stop the rest of the runtime from starting.
            logger.error("proxy_file_unreadable env=%s path=%s error=%s", file_env, path, exc, exc_info=True,
                         extra={"alert_metrics": {"operation_elapsed_seconds": round(time.monotonic() - started, 3),
                                                  "files_attempted": 1}})
    sources.append((urls_env, env.get(urls_env, "")))

    endpoints: list[ProxyEndpoint] = []
    seen: set[str] = set()
    for source, text in sources:
        for endpoint in read_proxy_list(
            text, username=username, password=password, source=source
        ):
            key = f"{endpoint.url}|{endpoint.username}"
            if key not in seen:
                seen.add(key)
                endpoints.append(endpoint)
    return tuple(endpoints)


def describe_proxy_pool(endpoints: Sequence[ProxyEndpoint]) -> str:
    """Render a pool for logs without exposing credentials."""
    return ",".join(endpoint.label for endpoint in endpoints) or "direct"


# Why a request failed, in the vocabulary the Jobright alerts and logs are written
# in. It lives here, beside the clients that raise these errors, so that every caller
# reads one failure the same way -- the feed fetcher and the link resolver included.
def classify_jobright_failure(error: BaseException) -> str:
    """Classify observed failures for routing, without claiming an IP ban/cause.

    Structured client evidence takes priority over legacy exception text. A 403
    is called blocked for routing purposes; it does not establish an IP ban.
    Timeouts alone prove neither throttling nor session expiration.
    """
    chain = _exception_chain(error)
    for item in chain:
        if getattr(item, "failure_reason", ""):
            return item.failure_reason
    # A received status and an actual client deadline are evidence; a timeout
    # setting printed in HttpResponseError is not. Body timeouts may carry HTTP
    # headers, so classify the deadline before inspecting those statuses.
    if any(isinstance(item, (HttpTimeoutError, TimeoutError)) for item in chain):
        return "timeout"
    for item in chain:
        status = extract_http_status(item)
        if status == 403:
            return "blocked"
        if status == 407:
            return "proxy_error"
        if status == 429:
            return "throttled"
        if status is not None and 500 <= status < 600:
            return "upstream_error"
        if status is not None and 400 <= status < 500:
            return "http_error"
    if any(isinstance(item, HttpResponseError) for item in chain):
        return "unavailable"
    text = " ".join(str(item) for item in chain).lower()
    if any(
        isinstance(item, (aiohttp.ClientProxyConnectionError, aiohttp.ClientHttpProxyError))
        for item in chain
    ) or "cannot connect to proxy" in text or "returned 407" in text:
        return "proxy_error"
    if (
        "timeout" in text
        or "timed out" in text
        or any(isinstance(item, TimeoutError) for item in chain)
    ):
        return "timeout"
    if "returned 403" in text or "43004" in text:
        return "blocked"
    if "returned 429" in text:
        return "throttled"
    if "returned 5" in text:
        return "upstream_error"
    if "invalid payload" in text:
        return "malformed"
    return "unavailable"


def _exception_chain(error: BaseException) -> list[BaseException]:
    """The error plus the causes it was raised from, without cycling."""
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append(current)
        current = current.__cause__ or current.__context__
    return chain


def extract_http_status(error: BaseException | str) -> int | None:
    """Retain observed headers on body failures; unavailable is never guessed."""
    if type(getattr(error, "status", None)) is int:
        return error.status
    status = getattr(error, "http_diagnostics", {}).get("status")
    if type(status) is int:
        return status
    match = re.search(r"returned (\d{3})\b", str(error))
    return int(match.group(1)) if match else None


class PublicWorkdayCookieJar(aiohttp.CookieJar):
    """Keep public Workday requests anonymous while retaining other site sessions."""

    def update_cookies(self, cookies, response_url=URL()):
        host = response_url.host or ""
        if any(host == domain or host.endswith("." + domain)
               for domain in ("myworkdayjobs.com", "myworkdaysite.com")):
            # Workday can issue a session cookie that its next CXS request rejects.
            return
        super().update_cookies(cookies, response_url)


class AsyncHttpClient:
    def __init__(
        self,
        timeout_seconds: int,
        retries: int,
        user_agent: str,
        proxy_route: SourceProxyRoute | None = None,
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._retries = retries
        self._user_agent = user_agent
        self._session: Optional[aiohttp.ClientSession] = None
        self._logger = logging.getLogger(self.__class__.__name__)
        self._proxy_route = proxy_route
        # Per-session counters: no URLs, headers, bodies, or credentials retained.
        self.request_count = 0
        self.request_attempts = 0
        self.retry_attempts = 0

    async def __aenter__(self) -> "AsyncHttpClient":
        timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
        self._session = aiohttp.ClientSession(
            timeout=timeout,
            headers={"User-Agent": self._user_agent},
            response_class=DiagnosticClientResponse,
            cookie_jar=PublicWorkdayCookieJar(),
        )
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._session:
            await self._session.close()

    @property
    def session(self) -> aiohttp.ClientSession:
        if not self._session:
            raise RuntimeError("HTTP client session is not initialized")
        return self._session

    async def request(
        self,
        method: str,
        url: str,
        *,
        expected_status: tuple[int, ...] = (200,),
        **kwargs: Any,
    ) -> aiohttp.ClientResponse:
        """Use read_body=True to include successful body transfer in the retry budget."""
        self.request_count += 1
        started, timing = time.monotonic(), _RequestTiming()
        try:
            if self._proxy_route is not None:
                response = await self._proxy_route.request(
                    self._request, method, url, expected_status=expected_status, _timing=timing, **kwargs
                )
            else:
                response = await self._request(method, url, expected_status=expected_status, _timing=timing, **kwargs)
            response._job_bot_request_context = (method, url, started, self._timeout_settings(kwargs), timing)
            return response
        except HttpTimeoutError as exc:
            # Include time/retries spent on earlier proxy routes as well.
            raise HttpTimeoutError(
                method, url, phase=exc.http_diagnostics["phase"], elapsed=time.monotonic() - started,
                attempt_elapsed=exc.http_diagnostics["attempt_elapsed_seconds"],
                timeout=self._timeout_settings(kwargs), attempts=timing.attempts,
                status=exc.http_diagnostics["status"] if isinstance(exc.http_diagnostics["status"], int) else None,
                content_type=exc.http_diagnostics["content_type"],
                next_step=exc.next_step if kwargs.get("read_body") else None,
            ) from None

    def _timeout_settings(self, kwargs: Mapping[str, Any]) -> aiohttp.ClientTimeout:
        value = kwargs.get("timeout")
        if value is None:
            return aiohttp.ClientTimeout(total=self._timeout_seconds)
        return value if isinstance(value, aiohttp.ClientTimeout) else aiohttp.ClientTimeout(total=value)

    async def _send_request(self, method: str, url: str, **kwargs: Any) -> aiohttp.ClientResponse:
        """One wire attempt. Alternative transports share validation and retry handling."""
        return await self.session.request(method, url, **kwargs)

    async def _request(
        self,
        method: str,
        url: str,
        *,
        expected_status: tuple[int, ...] = (200,),
        defer_rate_limits: bool = False,
        read_body: bool = False,
        outage_redirect: str | None = None,
        _timing: _RequestTiming | None = None,
        before_attempt: Callable[[], Awaitable[None]] | None = None,
        **kwargs: Any,
    ) -> aiohttp.ClientResponse:
        if outage_redirect:
            # Preserve the JSON endpoint's own response. Following an interim
            # site can mask it with an unrelated challenge or header error.
            kwargs["allow_redirects"] = False
        if _workday_cxs_url(url) and kwargs.get("ssl", True) is True:
            kwargs["ssl"] = await asyncio.to_thread(_workday_ssl_context)
        attempt = 0
        last_error: Optional[Exception] = None
        started = time.monotonic()
        timing = _timing if _timing is not None else _RequestTiming()
        while attempt <= self._retries:
            # Source-local pacing applies to retries as well as first attempts.
            # A cancelled/deferred waiter has made no network attempt.
            if before_attempt is not None:
                try:
                    await before_attempt()
                except RateLimitError as error:
                    error.http_diagnostics.update(attempts=timing.attempts,
                                                  request_elapsed_seconds=round(time.monotonic() - started, 3))
                    raise
            attempt_started = time.monotonic()
            timing.attempt_started = attempt_started
            timing.attempts += 1
            response = None
            try:
                self.request_attempts += 1
                self.retry_attempts += int(attempt > 0)
                timing.retries += int(attempt > 0)
                response = await self._send_request(method, url, **kwargs)
                if _cloudflare_challenge(getattr(response, 'headers', {})):
                    response.release()
                    error = HttpResponseError(
                        method, url, phase="HTTP response", observed=f"HTTP {response.status}",
                        elapsed=time.monotonic() - started, attempts=timing.attempts,
                        timeout=self._timeout_settings(kwargs).total, status=response.status,
                        content_type=response.headers.get("Content-Type", ""), response_headers=response.headers,
                        next_step="No immediate retry; inspect the site's verification requirements or approved API access.",
                    )
                    error.http_diagnostics['body_read'] = 'skipped: explicit verification challenge'
                    raise error
                if (response.status == 521 and _workday_cxs_url(url)
                        and _workday_cxs_url(str(getattr(response, "url", url)))
                        and response.headers.get("Server", "").lower() == "cloudflare"
                        and response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() == "text/html"):
                    # Classify before expected_status: some adapters inspect all
                    # HTTP statuses themselves. Unrecognized pages keep that path.
                    try:
                        outage_body = await response.text()
                    except BaseException:
                        response.release()
                        raise
                    if _workday_origin_down(outage_body):
                        response.release()
                        raise WorkdayUnavailableError(
                            method, url, phase="HTTP response",
                            observed="Workday reports its upstream web server is down (Cloudflare HTTP 521)",
                            elapsed=time.monotonic() - started, attempts=attempt + 1,
                            timeout=self._timeout_settings(kwargs).total, status=521,
                            content_type="text/html", body=outage_body,
                            next_step="No immediate retry; the source scheduler tries again when next due. "
                                      "Service-wide scope and restoration time are unknown.",
                        )
                if response.status in expected_status:
                    if read_body:
                        # Buffer once within this attempt's existing deadline.
                        # Parsing stays with the caller and is never retried.
                        await response.read()
                    response._job_bot_timing = timing
                    if attempt:
                        self._logger.warning(
                            "%s %s succeeded after %s retry attempt(s); previous error: %s",
                            method, _diagnostic_url(url), attempt,
                            last_error if isinstance(last_error, HttpResponseError) else type(last_error).__name__,
                            extra={"http_retry_recovered": True},
                        )
                    return response
                if response.status == 429 and defer_rate_limits:
                    value = response.headers.get("Retry-After")
                    delay = max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds(value))
                    response.release()
                    error = RateLimitError(url, delay, method=method, elapsed=time.monotonic() - started,
                                           attempts=timing.attempts, timeout=self._timeout_settings(kwargs).total)
                    mime = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                    error.http_diagnostics.update(
                        content_type=mime if mime in {"application/json", "text/html", "text/plain"} else "other/missing",
                        body_kind="unavailable", body_chars="unavailable",
                        body_read="skipped: defer immediately on HTTP 429", phase="HTTP response",
                    )
                    raise error
                if response.status in {429, 500, 502, 503, 504, 520}:
                    body, body_incomplete = None, False
                    # Preserve 520 evidence without leaking the upstream HTML.
                    # An unreadable error body must not bypass the retry budget.
                    try:
                        if response.status == 520:
                            body = await response.text()
                    except (aiohttp.ClientError, asyncio.TimeoutError, UnicodeError):
                        body_incomplete = True
                    finally:
                        response.release()
                    last_error = HttpResponseError(
                        method, url, phase="HTTP response", observed=f"HTTP {response.status}",
                        elapsed=time.monotonic() - started, attempts=attempt + 1, timeout=self._timeout_settings(kwargs).total,
                        status=response.status, content_type=getattr(response, "headers", {}).get("Content-Type", ""),
                        body=body, body_incomplete=body_incomplete,
                        next_step=("Configured HTTP retries exhausted; the caller controls the next scheduled attempt."
                                   if attempt >= self._retries else f"The shared client retries after {min(2 ** attempt, 8)}s."),
                    )
                    if attempt >= self._retries:
                        break
                    self._logger.warning("http_retry attempt=%s error=%s", attempt + 1, last_error)
                    await asyncio.sleep(min(2 ** attempt, 8))
                    attempt += 1
                    continue
                text = await response.text()
                response.release()
                if response.status == 302 and _oracle_outage(method, url, response, text):
                    raise OracleUnavailableError(
                        method, url, phase="HTTP response",
                        observed="Oracle Cloud Fusion reports an unplanned outage (HTTP 302 without Location)",
                        elapsed=time.monotonic() - started, attempts=timing.attempts,
                        timeout=self._timeout_settings(kwargs).total, status=302,
                        content_type="text/html", body=text, response_headers=response.headers,
                        next_step="No immediate retry. The next scheduled poll tries again. Restoration time is unknown.",
                    )
                notice = False
                if outage_redirect and response.status == 302:
                    # Docusign echoes the public search parameters. Accept only
                    # an exact configured destination or that same query string.
                    locations = [v for k, v in response.headers.items() if k.lower() == "location"]
                    notice = len(locations) == 1 and locations[0] in (
                        outage_redirect, str(URL(outage_redirect).with_query(kwargs.get("params"))))
                error = HttpResponseError(
                    method, url, phase="HTTP response",
                    observed="HTTP 302 to the known careers outage page" if notice else f"HTTP {response.status}",
                    elapsed=time.monotonic() - started, attempts=attempt + 1, timeout=self._timeout_settings(kwargs).total,
                    status=response.status, content_type=getattr(response, "headers", {}).get("Content-Type", ""), body=text,
                    response_headers=getattr(response, "headers", None),
                    next_step="No shared HTTP retry for this status; inspect the public endpoint and response contract.",
                )
                if notice:
                    error.http_diagnostics["careers_outage_redirect"] = "matched"
                raise error
            except asyncio.CancelledError:
                if response is not None:
                    response.release()
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                if response is not None:
                    response.release()
                if defer_rate_limits and getattr(exc, "status", None) == 429:
                    # HTTPS proxy CONNECT can return 429 before a target
                    # response exists; apply the same cooldown without failover.
                    headers = getattr(exc, "headers", None) or {}
                    delay = max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds(headers.get("Retry-After")))
                    raise RateLimitError(url, delay, method=method, elapsed=time.monotonic() - started,
                                         attempts=attempt + 1, timeout=self._timeout_settings(kwargs).total) from None
                last_error = exc
                if attempt >= self._retries:
                    break
                self._logger.warning("http_retry attempt=%s error_type=%s", attempt + 1, type(exc).__name__)
                await asyncio.sleep(min(2 ** attempt, 8))
                attempt += 1
        incomplete_body = read_body and response is not None and response.status in expected_status
        phase = ("reading response body" if incomplete_body else
                 "waiting for response headers" if response is None else "reading error response body")
        next_step = (f"Configured HTTP/transport/body retry budget exhausted after {attempt + 1} attempt(s) "
                     f"on the last route (limit={self._retries + 1}); the caller controls the next scheduled attempt.")
        mime = getattr(response, "headers", {}).get("Content-Type", "").split(";", 1)[0].strip().lower()
        if isinstance(last_error, TimeoutError):
            # Keep timeout identity available to proxy routing, without exposing
            # the original exception text (which can contain proxy credentials).
            raise HttpTimeoutError(
                method, url, phase=phase,
                elapsed=time.monotonic() - started,
                attempt_elapsed=time.monotonic() - attempt_started, timeout=self._timeout_settings(kwargs),
                attempts=attempt + 1,
                status=response.status if response is not None else None,
                content_type=mime if mime in {"application/json", "text/html", "text/plain"} else "unavailable",
                next_step=next_step if read_body else None,
            ) from TimeoutError()
        # Structured routing evidence replaces unsafe transport exception text.
        if isinstance(last_error, HttpResponseError):
            raise last_error from None
        dns_no_address = response is None and _no_address_for_host(last_error, url)
        raise HttpResponseError(
            method, url, phase="reading response body" if incomplete_body else "connection/response headers",
            observed=type(last_error).__name__, dns_no_address=dns_no_address,
            elapsed=time.monotonic() - started, attempts=attempt + 1, timeout=self._timeout_settings(kwargs).total,
            status=response.status if incomplete_body else getattr(last_error, "status", None),
            content_type=response.headers.get("Content-Type", "") if incomplete_body else "",
            body_incomplete=incomplete_body,
            egress_retryable=isinstance(last_error, aiohttp.ClientConnectionError) and not isinstance(last_error, aiohttp.ClientSSLError),
            next_step=next_step if read_body else "Configured transport retries exhausted; check host/proxy connectivity and the recorded timeout settings.",
        ) from None

    async def get_text(self, url: str, **kwargs: Any) -> tuple[str, Dict[str, str], int]:
        return await self._read_response("GET", url, as_json=False, expected_status=(200, 304), **kwargs)

    async def get_json(self, url: str, **kwargs: Any) -> tuple[Any, Dict[str, str], int]:
        return await self._read_response("GET", url, as_json=True, expected_status=(200, 304), **kwargs)

    async def post_json(self, url: str, **kwargs: Any) -> tuple[Any, Dict[str, str], int]:
        return await self._read_response("POST", url, as_json=True, expected_status=(200, 201, 304), **kwargs)

    async def _read_response(
        self, method: str, url: str, *, as_json: bool, expected_status: tuple[int, ...], **kwargs: Any,
    ) -> tuple[Any, Dict[str, str], int]:
        started = time.monotonic()
        response = await self.request(method, url, expected_status=expected_status, **kwargs)
        async with response:
            if method == "POST" and response.status == 304:
                return None, dict(response.headers), response.status
            try:
                data = await response.json(content_type=None) if as_json else await response.text()
            except TimeoutError:
                mime = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                timing = response._job_bot_timing
                raise HttpTimeoutError(
                    method, url, phase="reading response body", elapsed=time.monotonic() - started,
                    attempt_elapsed=time.monotonic() - timing.attempt_started,
                    timeout=self._timeout_settings(kwargs), attempts=timing.attempts,
                    status=response.status,
                    content_type=mime if mime in {"application/json", "text/html", "text/plain"} else "other/missing",
                ) from None
            except (ValueError, UnicodeError, aiohttp.ClientPayloadError) as exc:
                timing = response._job_bot_timing
                # json() has already buffered the body. Never include its contents.
                raw = getattr(response, "_body", None)
                body = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else None
                raise HttpResponseError(
                    method, url, phase="JSON decode" if as_json else "body read", observed=type(exc).__name__,
                    elapsed=time.monotonic() - started, attempts=timing.attempts, timeout=self._timeout_settings(kwargs).total,
                    status=response.status, content_type=response.headers.get("Content-Type", ""), body=body,
                    next_step="No body/parser retry; check the public endpoint and schema. The caller controls the next scheduled fetch.",
                ) from None
            return data, dict(response.headers), response.status


# Jobright's edge screens the TLS and HTTP/2 handshake before it reads a single
# header, so a request that only claims to be Chrome in its User-Agent is refused
# no matter which address it leaves through. curl_cffi replays Chrome's actual
# fingerprint.
#
# Pinned to a specific build rather than curl_cffi's unversioned ``chrome`` alias:
# the alias tracks the newest profile it ships, and that profile is currently newer
# than Jobright's edge has learned to recognize -- it answers it with a security
# interstitial while every named build from chrome110 through chrome142 is served the
# real page. Moving this forward is safe only against a live check.
CHROME_IMPERSONATION = "chrome142"

# curl reports a refused proxy exactly as it reports a refused host, so only the
# knowledge that the attempt used one tells them apart: unresolved proxy name,
# refused connection, dropped tunnel, and a proxy handshake that failed outright.
# The failure classifier reads these strings, so a proxy failure has to name itself.
_PROXY_TRANSPORT_CURL_CODES = frozenset({5, 7, 56, 97})


class ImpersonatingHttpClient:
    """An HTTP client that presents itself as Chrome, down to the TLS handshake.

    The surface matches :class:`AsyncHttpClient` -- the same ``get_text``,
    ``get_json``, ``post_json``, the same retry policy, and the same error strings --
    so a caller moved onto it reads its failures exactly as before. What differs is
    the wire: aiohttp's handshake is recognizably not a browser's, which is what a
    fingerprinting edge refuses before any header or address is considered.

    A proxy is passed per request rather than held on the session, because the pool
    rotates addresses between calls while the session lives for the whole process.
    """

    def __init__(
        self,
        timeout_seconds: int,
        retries: int,
        impersonate: str = CHROME_IMPERSONATION,
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._retries = retries
        self._impersonate = impersonate
        self._logger = logging.getLogger(self.__class__.__name__)
        self._session: Optional[AsyncSession] = None
        self._session_lock = asyncio.Lock()
        # Shared by listing and detail requests, including requests using another
        # proxy. Do not turn a rate limit into a burst through other routes/IPs.
        self._rate_limit_until: dict[str, float] = {}
        self.request_count = 0
        self.request_attempts = 0
        self.retry_attempts = 0

    @staticmethod
    def _rate_limit_host(url: str) -> str:
        host = urlsplit(url).hostname or ""
        # Jobright's login API and public windows use different subdomains.
        return "jobright.ai" if host.endswith(".jobright.ai") else host

    def seconds_until_retry(self, url: str) -> float:
        host = self._rate_limit_host(url)
        return max(0.0, self._rate_limit_until.get(host, 0.0) - time.monotonic())

    async def __aenter__(self) -> "ImpersonatingHttpClient":
        await self._ensure_session()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.aclose()

    async def _ensure_session(self) -> AsyncSession:
        """Open the shared session on first use.

        Callers that own this client for the life of the process never enter it as a
        context manager, so the session cannot be built in ``__aenter__`` alone.
        """
        async with self._session_lock:
            if self._session is None:
                self._session = AsyncSession(
                    impersonate=self._impersonate,
                    # Proxies come from the configured pool and nowhere else. curl
                    # would otherwise pick up ambient ``HTTPS_PROXY``, which aiohttp
                    # never did, and route this traffic somewhere unannounced.
                    trust_env=False,
                )
            return self._session

    async def aclose(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            await session.close()

    async def request(
        self,
        method: str,
        url: str,
        *,
        expected_status: tuple[int, ...] = (200,),
        retry: bool = True,
        include_error_body: bool = True,
        **kwargs: Any,
    ) -> Response:
        session = await self._ensure_session()
        started = time.monotonic()
        self.request_count += 1
        via_proxy = bool(kwargs.get("proxy") or kwargs.get("proxies"))
        attempt = 0
        retries = self._retries if retry else 0
        last_error: Optional[BaseException] = None
        while attempt <= retries:
            attempt_started = time.monotonic()
            remaining = self.seconds_until_retry(url)
            if remaining > 0:
                raise RateLimitError(url, remaining, method=method, elapsed=time.monotonic() - started,
                                     attempts=0, timeout=self._timeout_seconds, cooldown_active=True)
            try:
                self.request_attempts += 1
                self.retry_attempts += int(attempt > 0)
                response = await session.request(
                    method, url, timeout=self._timeout_seconds, **kwargs
                )
                if _cloudflare_challenge(getattr(response, 'headers', {})):
                    raise HttpResponseError(
                        method, url, phase="HTTP response", observed=f"HTTP {response.status_code}",
                        elapsed=time.monotonic() - started, attempts=attempt + 1,
                        timeout=self._timeout_seconds, status=response.status_code,
                        content_type=response.headers.get("Content-Type", ""), response_headers=response.headers,
                        next_step="No immediate retry; inspect the site's verification requirements or approved API access.",
                    )
                if response.status_code in expected_status:
                    response._job_bot_elapsed = time.monotonic() - started
                    response._job_bot_attempts = attempt + 1
                    if attempt:
                        self._logger.warning(
                            "%s %s succeeded after %s retry attempt(s); previous error: %s",
                            method, _diagnostic_url(url), attempt, type(last_error).__name__,
                            extra={"http_retry_recovered": True},
                        )
                    return response
                if response.status_code == 429:
                    value = next((str(value) for key, value in response.headers.items()
                                  if key.lower() == "retry-after"), None)
                    delay = max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds(value))
                    host = self._rate_limit_host(url)
                    self._rate_limit_until[host] = max(
                        self._rate_limit_until.get(host, 0.0), time.monotonic() + delay
                    )
                    raise RateLimitError(url, delay, method=method, elapsed=time.monotonic() - started,
                                         attempts=attempt + 1, timeout=self._timeout_seconds)
                if response.status_code in {500, 502, 503, 504}:
                    last_error = HttpResponseError(
                        method, url, phase="HTTP response", observed=f"HTTP {response.status_code}",
                        elapsed=time.monotonic() - started, attempts=attempt + 1, timeout=self._timeout_seconds,
                        status=response.status_code, content_type=getattr(response, "headers", {}).get("Content-Type", ""),
                        body=getattr(response, "text", None), failure_reason="upstream_error",
                        next_step=("Configured HTTP retries exhausted; the caller controls fallback/cooldown."
                                   if attempt >= retries else f"The shared client retries after {min(2 ** attempt, 8)}s."),
                    )
                    if attempt >= retries:
                        break
                    self._logger.warning("http_retry attempt=%s error=%s", attempt + 1, last_error)
                    await asyncio.sleep(min(2 ** attempt, 8))
                    attempt += 1
                    continue
                raise HttpResponseError(
                    method, url, phase="HTTP response", observed=f"HTTP {response.status_code}",
                    elapsed=time.monotonic() - started, attempts=attempt + 1, timeout=self._timeout_seconds,
                    status=response.status_code, content_type=getattr(response, "headers", {}).get("Content-Type", ""),
                    body=getattr(response, "text", None) if include_error_body else None,
                    response_headers=getattr(response, "headers", None),
                    next_step="No shared HTTP retry for this status; the caller decides fallback, authentication recovery or cooldown.",
                )
            except (CurlError, asyncio.TimeoutError) as exc:
                last_error = exc
                if attempt >= retries:
                    break
                self._logger.warning("http_retry attempt=%s error_type=%s", attempt + 1, type(last_error).__name__)
                await asyncio.sleep(min(2 ** attempt, 8))
                attempt += 1
        # Preserve proxy/host classification without exporting curl credentials.
        if isinstance(last_error, HttpResponseError):
            raise last_error from None
        if isinstance(last_error, TimeoutError) or getattr(last_error, "code", None) == 28:
            raise HttpTimeoutError(
                method, url, phase="waiting for a complete response", elapsed=time.monotonic() - started,
                attempt_elapsed=time.monotonic() - attempt_started,
                timeout=aiohttp.ClientTimeout(total=self._timeout_seconds), attempts=attempt + 1,
            ) from None
        proxy_failed = via_proxy and getattr(last_error, "code", None) in _PROXY_TRANSPORT_CURL_CODES
        raise HttpResponseError(
            method, url, phase="transport", observed=("cannot connect to proxy" if proxy_failed else type(last_error).__name__),
            elapsed=time.monotonic() - started, attempts=attempt + 1, timeout=self._timeout_seconds,
            failure_reason="proxy_error" if proxy_failed else "unavailable",
            next_step="Configured transport retries exhausted; check host/proxy connectivity. The caller controls fallback/cooldown.",
        ) from None

    async def get_text(self, url: str, **kwargs: Any) -> tuple[str, Dict[str, str], int]:
        response = await self.request("GET", url, expected_status=(200, 304), **kwargs)
        return response.text, dict(response.headers), response.status_code

    async def get_json(self, url: str, **kwargs: Any) -> tuple[Any, Dict[str, str], int]:
        response = await self.request("GET", url, expected_status=(200, 304), **kwargs)
        return self._json_payload("GET", url, response), dict(response.headers), response.status_code

    async def post_json(self, url: str, **kwargs: Any) -> tuple[Any, Dict[str, str], int]:
        response = await self.request("POST", url, expected_status=(200, 201, 304), **kwargs)
        if response.status_code == 304:
            return None, dict(response.headers), response.status_code
        return self._json_payload("POST", url, response), dict(response.headers), response.status_code

    def _json_payload(self, method: str, url: str, response: Response) -> Any:
        try:
            return response.json()
        except (ValueError, UnicodeError) as exc:
            raise HttpResponseError(
                method, url, phase="JSON decode", observed=type(exc).__name__,
                elapsed=response._job_bot_elapsed, attempts=response._job_bot_attempts, timeout=self._timeout_seconds,
                status=response.status_code, content_type=response.headers.get("Content-Type", ""), body=response.text,
                failure_reason="malformed", next_step="No parser retry; inspect the endpoint/body shape. The caller controls fallback/cooldown.",
            ) from None
