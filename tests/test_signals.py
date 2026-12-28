import asyncio
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
import pytest

from app.file_lock import FileLock
from app.s3_lock import S3Lock
from app.signals import setup_sighup_handler


@pytest.mark.asyncio
@pytest.mark.parametrize('lock_type', [FileLock, S3Lock])
@pytest.mark.parametrize('standby, owned', [(False, True), (False, False), (True, True)])
async def test_sighup_dispatches_on_the_serving_loop_only_if_primary(lock_type, standby, owned, monkeypatch):
    monkeypatch.setattr('app.signals.signal.SIGHUP', 1, raising=False)
    app = FastAPI()
    app.state.is_standby = standby
    app.state.file_lock = Mock(spec=lock_type, check_owned=lambda: owned)
    app.state.runtime_tasks = set()
    reload = AsyncMock()
    with patch('app.signals.signal.signal') as registered:
        setup_sighup_handler(app, reload)
        registered.call_args.args[1](1, None)
        reload.assert_not_awaited()
        await asyncio.sleep(0)
        pending = tuple(app.state.runtime_tasks)
        assert bool(pending) == (not standby and (owned or lock_type is FileLock))
        await asyncio.gather(*pending)
        await asyncio.sleep(0)
    if pending:
        reload.assert_awaited_once_with(app)
    assert not app.state.runtime_tasks
