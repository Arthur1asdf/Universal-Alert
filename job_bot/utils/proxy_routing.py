"""Independent proxy selection and cooldowns for explicitly configured sources."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import aiohttp

from job_bot.utils.http import ProxyEndpoint, RateLimitError, extract_http_status, load_proxy_pool


class SourceProxyRoute:
    """Keep one source's selection across polls, without sharing mutable routing state."""

    def __init__(self, source_key: str, endpoints: tuple[ProxyEndpoint, ...]) -> None:
        if not endpoints:
            raise ValueError(f"Proxy pool for {source_key} is empty")
        self.source_key = source_key
        self.endpoints = endpoints
        self._index = 0
        self._retry_at = 0.0
        self._lock = asyncio.Lock()
        self._logger = logging.getLogger(self.__class__.__name__)
        self._logger.info(
            "source_proxy_pool_loaded source=%s count=%s egress=%s",
            source_key, len(endpoints), self.egress_label,
        )

    @classmethod
    def from_environment(
        cls, source_key: str, *, environ: Mapping[str, str] | None = None,
    ) -> SourceProxyRoute | None:
        env = os.environ if environ is None else environ
        prefix = re.sub(r"[^A-Z0-9_]", "_", source_key.upper())
        file_key, urls_key = f"{prefix}_PROXY_FILE", f"{prefix}_PROXY_URLS"
        if not (env.get(file_key, "").strip() or env.get(urls_key, "").strip()):
            return None
        endpoints = load_proxy_pool(
            urls_key, file_env=file_key, username_env=f"{prefix}_PROXY_USERNAME",
            password_env=f"{prefix}_PROXY_PASSWORD", environ=env,
        )
        # An explicitly configured but unusable pool must not silently go direct.
        return cls(source_key, endpoints)

    @property
    def egress_label(self) -> str:
        return self.endpoints[self._index].label

    @property
    def seconds_until_retry(self) -> float:
        return max(0.0, self._retry_at - time.monotonic())

    def defer_for(self, seconds: float) -> None:
        """Restore or extend this source's cooldown without changing its IP."""
        self._retry_at = max(self._retry_at, time.monotonic() + max(0.0, seconds))

    @staticmethod
    def _can_rotate(error: BaseException) -> bool:
        seen: set[int] = set()
        current: BaseException | None = error
        connection_failure = False
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if getattr(current, "verification_required", False):
                return False
            status = getattr(current, "status", None) or extract_http_status(current)
            if status is not None:
                # Auth/quota failures (407), 429, and server errors are not fixed
                # by trying the rest of the same account's proxy pool.
                return status == 403
            if isinstance(current, aiohttp.ClientSSLError):
                return False
            connection_failure |= bool(getattr(current, "egress_retryable", False))
            connection_failure |= isinstance(current, (aiohttp.ClientConnectionError, TimeoutError))
            current = current.__cause__ or current.__context__
        return connection_failure

    async def request(
        self, send: Callable[..., Awaitable[aiohttp.ClientResponse]],
        method: str, url: str, **kwargs: Any,
    ) -> aiohttp.ClientResponse:
        async with self._lock:
            if self.seconds_until_retry:
                raise RateLimitError(url, self.seconds_until_retry)
            initial_egress = self.egress_label
            for attempt in range(min(3, len(self.endpoints))):
                endpoint = self.endpoints[self._index]
                request_kwargs = dict(kwargs)
                request_kwargs["defer_rate_limits"] = True
                request_kwargs["proxy"] = endpoint.url
                request_kwargs["proxy_auth"] = (
                    aiohttp.BasicAuth(endpoint.username, endpoint.password or "")
                    if endpoint.username is not None else None
                )
                try:
                    response = await send(method, url, **request_kwargs)
                except RateLimitError as exc:
                    self.defer_for(exc.retry_after_seconds)
                    raise
                except Exception as exc:
                    if not self._can_rotate(exc) or attempt + 1 >= min(3, len(self.endpoints)):
                        raise
                    previous = self.egress_label
                    self._index = (self._index + 1) % len(self.endpoints)
                    self._logger.warning(
                        "source_proxy_rotated source=%s from=%s to=%s error_type=%s",
                        self.source_key, previous, self.egress_label, type(exc).__name__,
                    )
                    continue
                if attempt:
                    self._logger.warning(
                        "%s recovered after proxy failover from %s to %s",
                        self.source_key, initial_egress, self.egress_label,
                        extra={"http_retry_recovered": True},
                    )
                return response
        raise AssertionError("Nonempty source proxy pool exhausted without a result")
