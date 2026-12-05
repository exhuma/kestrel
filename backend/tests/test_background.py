"""Tests for the background helpers: a sweep outlives its failures, a
spawned task outlives a garbage collection."""
from __future__ import annotations

import asyncio
import gc
import logging

import pytest

from app.services import background
from app.services.background import periodic, spawn


def _stopping_sleep(waits: list[float], after: int):
    """An injected sleep that records its argument and cancels the loop
    after *after* waits, as shutdown does."""
    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) >= after:
            raise asyncio.CancelledError
    return sleep


async def test_a_sweep_that_raises_once_runs_again_on_the_next_tick(caplog):
    """
    Ensure one failed sweep is logged and the next tick still runs it.
    """
    calls: list[int] = []

    async def sweep() -> None:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database is down")

    waits: list[float] = []
    caplog.set_level(logging.ERROR, logger="app.services.background")

    with pytest.raises(asyncio.CancelledError):
        await periodic(
            sweep, 7.5, name="demo", sleep=_stopping_sleep(waits, 2)
        )

    assert calls == [1, 1]
    assert waits == [7.5, 7.5]
    [record] = caplog.records
    assert record.getMessage() == "demo sweep failed"
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], RuntimeError)


async def test_cancellation_stops_a_periodic_loop():
    """
    Ensure cancelling the loop ends it, even in the middle of a sweep.
    """
    started = asyncio.Event()

    async def sweep() -> None:
        started.set()
        await asyncio.sleep(3600)

    task = asyncio.create_task(periodic(sweep, 0.001, name="demo"))
    await started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.cancelled()


async def test_the_interval_can_be_read_again_before_every_wait():
    """
    Ensure an interval given as a function is asked for each wait.
    """
    intervals = iter([1.0, 2.0, 3.0])
    waits: list[float] = []

    async def sweep() -> None:
        return None

    with pytest.raises(asyncio.CancelledError):
        await periodic(
            sweep, lambda: next(intervals), name="demo",
            sleep=_stopping_sleep(waits, 3),
        )

    assert waits == [1.0, 2.0, 3.0]


async def test_a_spawned_task_survives_a_garbage_collection():
    """
    Ensure a task nobody else references is kept alive and completes.
    """
    release = asyncio.Event()
    done: list[str] = []

    async def work() -> None:
        await release.wait()
        done.append("finished")

    spawn(work(), name="demo")  # the caller keeps no reference
    await asyncio.sleep(0)
    gc.collect()
    assert len(background.running()) == 1

    release.set()
    await asyncio.gather(*background.running())

    assert done == ["finished"]
    assert background.running() == frozenset()


async def test_a_spawned_task_that_fails_is_logged(caplog):
    """
    Ensure a failure is logged once, naming the task and its attributes,
    and the task is forgotten.
    """
    async def work() -> None:
        raise RuntimeError("boom")

    caplog.set_level(logging.ERROR, logger="app.services.background")

    task = spawn(work(), name="demo", attributes={"workflow_id": "wf-1"})
    await asyncio.wait([task])
    await asyncio.sleep(0)  # let the done-callback run

    [record] = caplog.records
    assert record.getMessage() == "demo failed: workflow_id=wf-1"
    assert record.workflow_id == "wf-1"
    assert background.running() == frozenset()
