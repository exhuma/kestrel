"""Background work that outlives its failures.

Two small helpers every background job shares: :func:`periodic` runs a
sweep forever, and :func:`spawn` runs a one-off task in the background.
Neither lets an error go unlogged, and neither lets one end the work it
belongs to.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from typing import Any

_logger = logging.getLogger(__name__)

#: The event loop keeps only a weak reference to a task, so a task nobody
#: else references may be garbage-collected while it runs. Every spawned
#: task stays here until it is done.
_running: set[asyncio.Task[Any]] = set()

Attribute = str | int | float | bool
Interval = float | Callable[[], float]


async def periodic(
    sweep: Callable[[], Awaitable[object]],
    interval_seconds: Interval,
    *,
    name: str,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
) -> None:
    """Run *sweep*, wait, and run it again, until cancelled.

    A sweep that raises is logged and the next one still runs: the loop
    must outlive a cycle. Cancellation is never caught.

    :param sweep: One pass of the work.
    :param interval_seconds: The wait between passes, or a function that
        returns it (read again before every wait, so a changed setting
        takes effect).
    :param name: What the loop is, for the failure message.
    :param sleep: The wait itself; tests inject a fast one.
    """
    while True:
        try:
            await sweep()
        except Exception:  # the loop must outlive a cycle
            _logger.exception("%s sweep failed", name)
        await sleep(
            interval_seconds() if callable(interval_seconds)
            else interval_seconds
        )


def spawn(
    work: Coroutine[Any, Any, object],
    *,
    name: str,
    attributes: Mapping[str, Attribute] | None = None,
) -> asyncio.Task[Any]:
    """Run *work* in the background and keep it referenced until done.

    A failure is logged once, with *attributes* next to the task's name.
    Needs a running event loop.

    :param name: What the task is, for the failure message.
    :param attributes: Identifying values for the failure record, such as
        ``{"workflow_id": workflow_id}``. Named in the failure message and
        set on the record as ``extra``, so they must be underscore keys
        the log formats know.
    """
    task = asyncio.create_task(work)
    _running.add(task)
    context = dict(attributes or {})
    task.add_done_callback(lambda t: _finished(t, name, context))
    return task


def running() -> frozenset[asyncio.Task[Any]]:
    """The spawned tasks that have not finished yet."""
    return frozenset(_running)


def _finished(
    task: asyncio.Task[Any], name: str, context: dict[str, Attribute]
) -> None:
    _running.discard(task)
    if task.cancelled() or task.exception() is None:
        return
    detail = ", ".join(f"{key}={value}" for key, value in context.items())
    _logger.error(
        "%s failed: %s" if detail else "%s failed",
        *(name, detail) if detail else (name,),
        exc_info=task.exception(),
        extra=context,
    )
