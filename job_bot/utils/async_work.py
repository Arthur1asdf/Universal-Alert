"""Run synchronous work without releasing its caller's locks on cancellation."""
from __future__ import annotations

import asyncio
import contextvars
from collections.abc import Callable
from functools import partial
from typing import ParamSpec, TypeVar

P = ParamSpec('P')
T = TypeVar('T')


async def run_sync(function: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Drain a submitted worker before propagating caller cancellation.

    Python cannot stop a running thread. In particular, a database connection
    must remain locked until its transaction has committed or rolled back.
    """
    # Use a Future, not a child Task: asyncio shutdown cancels all Tasks, which
    # would otherwise mark a still-running thread finished and release the lock.
    context = contextvars.copy_context()
    worker = asyncio.get_running_loop().run_in_executor(
        None, partial(context.run, function, *args, **kwargs),
    )
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        # Retrieve any worker exception; cancellation remains the caller's result.
        if not worker.cancelled():
            worker.exception()
        raise
