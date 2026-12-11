"""Run message and WebSocket updates after incident state has been committed."""
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from functools import partial
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.queue.queue import AsyncQueue

_pending: ContextVar[list[Callable[[], Awaitable[None]]] | None] = ContextVar('pending_presentation', default=None)


@asynccontextmanager
async def incident_change(lock, queue: 'AsyncQueue | None' = None):
    effects: list[Callable[[], Awaitable[None]]] = []
    committed = False
    try:
        async with lock:
            token = _pending.set(effects)
            try:
                yield
                committed = True
            finally:
                _pending.reset(token)
                if committed and effects and queue is not None:
                    await queue.schedule_presentation(effects)
    finally:
        if committed and queue is None:
            await send_presentations(effects)


async def send_presentations(effects: list[Callable[[], Awaitable[None]]]):
    for effect in effects:
        await effect()


async def present[**P](effect: Callable[P, Awaitable[None]], *args: P.args, **kwargs: P.kwargs):
    effects = _pending.get()
    if effects is None:
        await effect(*args, **kwargs)
    else:
        effects.append(partial(effect, *args, **kwargs))
