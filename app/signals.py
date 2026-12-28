import asyncio
import os
import signal

from fastapi import FastAPI

from app.logging import logger
from app.middleware import is_standby_mode


def setup_sighup_handler(fastapi_app: FastAPI, reload_config):
    if not hasattr(signal, 'SIGHUP'):
        logger.warning("SIGHUP signal not available on this platform")
        return
    loop = asyncio.get_running_loop()

    def schedule_reload():
        if is_standby_mode(fastapi_app.state):
            return
        task = loop.create_task(reload_config(fastapi_app))
        tasks = fastapi_app.state.runtime_tasks
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    signal.signal(signal.SIGHUP, lambda *_: loop.call_soon_threadsafe(schedule_reload))


def setup_sighup_forwarder():
    def forward_sighup(signum, frame):
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        try:
            pgid = os.getpgrp()
            os.killpg(pgid, signal.SIGHUP)
        finally:
            signal.signal(signal.SIGHUP, forward_sighup)

    if hasattr(signal, 'SIGHUP'):
        signal.signal(signal.SIGHUP, forward_sighup)
