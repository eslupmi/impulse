import logging
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.lifespan import _initialize_primary_server, lifespan


def test_startup_warns_about_deprecated_cors_setting(monkeypatch, caplog):
    monkeypatch.setenv('CORS_ALLOWED_ORIGINS', '')
    message = 'CORS_ALLOWED_ORIGINS is deprecated and ignored, remove it from your environment'
    with (
        patch('app.lifespan.setup_sighup_handler'),
        patch('app.lifespan._start_server'),
        patch('app.lifespan._maintain_primary'),
        patch('app.lifespan.edition_lifespan'),
        TestClient(FastAPI(lifespan=lifespan)),
    ):
        assert ('main_logger', logging.WARNING, message) in caplog.record_tuples


class TestPrimaryServerInitializationLogging:
    @pytest.mark.asyncio
    async def test_logs_exception_with_traceback(self):
        fastapi_app = FastAPI()
        file_lock = Mock()
        file_lock.acquire_lock.return_value = True
        file_lock.release_lock = AsyncMock()

        with patch('app.lifespan.create_main_objects', new=AsyncMock(side_effect=RuntimeError('boom'))), \
                patch('app.lifespan.logger') as mock_logger, \
                patch('app.lifespan.STATUS'):
            success = await _initialize_primary_server(fastapi_app, file_lock)

        assert success is False
        mock_logger.exception.assert_called_once_with(
            'Primary server initialization failed', extra={'error': 'boom'},
        )
        mock_logger.error.assert_not_called()
        file_lock.release_lock.assert_awaited_once()
