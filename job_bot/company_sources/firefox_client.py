"""Workday transport via a disposable Firefox subprocess on the bot host."""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

from multidict import CIMultiDict

from job_bot.company_sources.firefox_worker import HEADERS, MAX_BYTES
from job_bot.utils.http import AsyncHttpClient, HttpResponseError, RateLimitError

IMAGE = "cs-job-poster-firefox:1.66.1"
WORKER = Path(__file__).with_name("firefox_worker.py")
STARTUP_TIMEOUT = 45
REQUEST_SPACING = 0.38
MAX_REPLY_BYTES = 2 * MAX_BYTES + 65536  # Escaped JSON body plus response metadata.
NEXT = ("No further browser requests in this run. No partial inventory is published. "
        "Check the local Firefox image and Docker service. The next scheduled poll can try again.")


class BrowserResponse:
    """Buffered subset used by the shared response checks and Workday adapters."""

    def __init__(self, url, result):
        self.url = url
        self.status = result["status"]
        self.headers = CIMultiDict((key, value) for key, value in result["headers"].items() if key in HEADERS)
        self._body = result["body"]
        if (type(self.status) is not int or not 100 <= self.status < 600 or
                not isinstance(self._body, str) or any(not isinstance(v, str) for v in self.headers.values())):
            raise ValueError("invalid browser response")

    async def read(self):
        return self._body.encode()

    async def text(self):
        return self._body

    def release(self):
        pass  # The worker already consumed the response.

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.release()


async def launch():
    # Supply only the public worker code. No host mounts, credentials, network
    # listeners or retained browser profiles. Disable Docker's stdout log too.
    return await asyncio.create_subprocess_exec(
        "/usr/bin/docker", "run", "--rm", "--init", "-i", "--pull=never",
        "--log-driver=none", "--user=pwuser", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--memory=610m", "--memory-swap=610m", "--cpus=0.85", "--pids-limit=260", "--shm-size=192m",
        IMAGE, WORKER.read_text(encoding="utf-8"),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )


async def read_reply(stream, received):
    """The client allows one request at a time. Reject unfinished or extra replies."""
    while len(received) < MAX_REPLY_BYTES:
        part = await stream.read(min(65536, MAX_REPLY_BYTES - len(received)))
        if not part:
            raise EOFError
        received.extend(part)
        if b"\n" in part:
            if not part.endswith(b"\n") or part.count(b"\n") != 1:
                raise ValueError("unexpected worker output")
            return json.loads(received)
    raise OverflowError


class FirefoxClient(AsyncHttpClient):
    """Keep request budgets, operator evidence and cooldowns in the normal HTTP client."""

    def __init__(self, *, endpoints, timeout_seconds, retries, user_agent):
        super().__init__(timeout_seconds, retries, user_agent)
        self.endpoints = tuple(endpoints)
        if not self.endpoints or not all(re.fullmatch(
            r"https://[\w-]+\.wd\d+\.myworkdayjobs\.com/wday/cxs/[\w-]+/[\w-]+", url,
        ) for url in self.endpoints):
            raise ValueError("Expected registered HTTPS Workday boards")
        self._process = None
        self._lock = asyncio.Lock()
        self._stopped = False
        self._next_start = 0.0

    async def __aenter__(self):
        # No Docker process for a source skipped due to a stored cooldown.
        return self

    async def __aexit__(self, *exc):
        self._stopped = True
        process = self._process
        if process is None:
            return
        process.stdin.close()
        try:
            await asyncio.wait_for(process.communicate(), 10)
        except TimeoutError:
            if process.returncode is None:
                process.terminate()
            await process.wait()

    def _validate(self, method, url, data):
        if method == "POST" and isinstance(data, dict) and any(url == base + "/jobs" for base in self.endpoints):
            if self._process is not None or data.get("offset") == 0:
                return
        if (method == "GET" and self._process is not None and data is None
                and any(url.startswith(base + "/job/") for base in self.endpoints)
                and not urlsplit(url).query and not urlsplit(url).fragment
                and not set(unquote(url).split("/")).intersection({".", ".."})
                and "\\" not in unquote(url)):
            return
        raise ValueError("Expected a public search or job detail on the registered Workday board")

    async def request(self, method, url, **kwargs):
        # A sibling must not write after a failed or cancelled exchange. Otherwise
        # it could consume the previous request's reply or run during a cooldown.
        async with self._lock:
            if self._stopped:
                raise RuntimeError("Firefox source already stopped")
            self._validate(method, url, kwargs.get("json"))
            if self._process is None:
                kwargs["timeout"] = max(STARTUP_TIMEOUT, self._timeout_seconds)
            kwargs["defer_rate_limits"] = True
            if "expected_status" in kwargs:
                kwargs["expected_status"] = tuple(s for s in kwargs["expected_status"] if s != 429)
            try:
                return await super().request(method, url, **kwargs)
            except HttpResponseError as error:
                if error.verification_required:
                    self._stopped = True
                raise
            except (RateLimitError, asyncio.CancelledError):
                self._stopped = True
                raise

    async def _send_request(self, method, url, **kwargs):
        await asyncio.sleep(max(0, self._next_start - time.monotonic()))
        start = time.monotonic()
        self._next_start = start + REQUEST_SPACING
        timeout = self._timeout_settings(kwargs).total
        phase = "Firefox startup and first listing" if self._process is None else "Firefox public API request"
        received = bytearray()
        operation = "starting the Firefox worker"
        try:
            async with asyncio.timeout(timeout):
                if self._process is None:
                    self._process = await launch()
                proc = self._process
                operation = "sending the request to Firefox"
                line = json.dumps({"url": url, "data": kwargs.get("json")}) + "\n"
                proc.stdin.write(line.encode())
                await proc.stdin.drain()
                operation = "waiting for a complete Firefox reply"
                result = await read_reply(proc.stdout, received)
                operation = "validating the Firefox reply"
                if "error" not in result:
                    return BrowserResponse(url, result)
                name = result["error"]
                operation = "running the browser operation"
                issue = name if name in {"TimeoutError", "ValueError", "Error", "TargetClosedError"} else "worker error"
        except Exception as error:
            # Subprocess/Playwright exceptions may contain private response data.
            issue = {
                TimeoutError: "Client timeout",
                EOFError: "Worker output ended early",
                OverflowError: "Worker reply exceeded the byte limit",
                json.JSONDecodeError: "Invalid worker JSON",
                UnicodeDecodeError: "Invalid worker encoding",
            }.get(type(error), type(error).__name__)
        self._stopped = True
        raise HttpResponseError(
            method, url, phase=phase,
            observed=(f"{issue} while {operation}. Received {len(received)} worker bytes "
                      f"(limit {MAX_REPLY_BYTES}), HTTP status unavailable"),
            elapsed=time.monotonic() - start, attempts=1, timeout=timeout, next_step=NEXT,
        ) from None
