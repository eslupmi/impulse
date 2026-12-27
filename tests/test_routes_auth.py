from contextlib import ExitStack
from unittest.mock import AsyncMock, Mock, patch

import pytest
import time
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.im.chain.ui_chains_store import UIChainsStore
from app.route.matcher import Matcher
from app.routes import create_router
from community.app.im.chain.conditions import validate_step as validate_community_step


SESSION_COOKIE = "impulse_auth_session"
AUTHENTICATED_USER = {"id": "U1", "username": "alice", "full_name": "Alice"}


def _mock_messenger(**overrides):
    messenger = Mock()
    messenger.type = "slack"
    for key, value in overrides.items():
        setattr(messenger, key, value)
    return messenger


def _mock_config(messenger):
    config = Mock()
    config.app = Mock()
    config.app.webhooks = {}
    config.app.general = Mock()
    config.app.general.week_start = "Mon"
    config.app.general.timezone = "UTC"
    config.messenger = messenger
    return config


def _mock_auth_manager(*, authenticated: bool):
    manager = Mock()
    manager.session_cookie_name = SESSION_COOKIE
    if authenticated:
        manager.get_current_user = Mock(return_value={
            "authenticated": True,
            "user": AUTHENTICATED_USER,
        })
    else:
        manager.get_current_user = Mock(return_value={"authenticated": False})
    return manager


MATCHER = 'alertname = "Test"'


def _maintenance_ws_window():
    start = datetime.now(timezone.utc).replace(microsecond=0)
    end = start + timedelta(hours=1)
    return {
        "id": "w1",
        "start": start.isoformat(),
        "end": end.isoformat(),
        "matchers": [MATCHER],
        "comment": "planned work",
        "owner_id": "U1",
    }


@pytest.fixture
def messenger():
    return _mock_messenger(
        users=Mock(),
        user_groups={},
        groups={},
        chains={"primary": {"type": "ui"}},
    )


@pytest.fixture
def config(messenger):
    messenger.users.get_assignable_users.return_value = [
        {"user_id": "U1", "full_name": "Alice", "config_name": "alice"},
    ]
    return _mock_config(messenger)


def _build_app(config, messenger, auth_manager):
    app = FastAPI()
    app.state.messenger = messenger
    app.state.incidents = Mock()
    app.state.is_standby = False
    app.state.maintenance_manager = Mock()
    app.state.maintenance_manager.apply_save_side_effects = AsyncMock()
    app.state.maintenance_manager.active_windows_payload = Mock(return_value=[])
    app.include_router(create_router("", auth_manager=auth_manager))
    return app


@pytest.fixture
def unauthenticated_client(config, messenger):
    app = _build_app(config, messenger, _mock_auth_manager(authenticated=False))
    with patch("app.routes.get_config", return_value=config):
        yield TestClient(app)


@pytest.fixture
def authenticated_client(config, messenger):
    app = _build_app(config, messenger, _mock_auth_manager(authenticated=True))
    with patch("app.routes.get_config", return_value=config):
        yield TestClient(app, cookies={SESSION_COOKIE: "valid-session"})


@pytest.mark.parametrize("headers", [
    {"host": "impulse.example:8443", "origin": "https://impulse.example:8443"},
    {"host": "backend:5000", "x-forwarded-host": "IMPULSE.EXAMPLE:443", "origin": "https://impulse.example"},
])
def test_websocket_accepts_matching_origin(authenticated_client, headers):
    with authenticated_client.websocket_connect("/ws", headers=headers) as websocket:
        assert websocket.receive_json() == {"event": "active_maintenance", "data": []}


@pytest.mark.parametrize("headers", [
    {"host": "impulse.example", "origin": "https://other.example"},
    {"host": "impulse.example:8443", "origin": "https://impulse.example"},
    {"host": "backend:5000", "x-forwarded-host": "impulse.example", "origin": "http://backend:5000"},
    {"host": "impulse.example", "origin": "null"},
    {"host": "impulse.example", "origin": "https://["},
])
def test_websocket_rejects_mismatched_origin(authenticated_client, headers):
    handshake = authenticated_client.websocket_connect("/ws", headers=headers)
    with ExitStack() as stack:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            stack.enter_context(handshake)

    assert exc_info.value.code == 1008


class TestPrivilegedRoutesRequireAuth:
    def test_chains_config_returns_401_when_unauthenticated(self, unauthenticated_client):
        response = unauthenticated_client.get("/chains_config")
        assert response.status_code == 401

    def test_chains_config_returns_200_when_authenticated(self, authenticated_client):
        response = authenticated_client.get("/chains_config")
        assert response.status_code == 200
        assert response.json()["ui_chains"] == ["primary"]


def _wait_for_background_tasks():
    time.sleep(0.05)


class TestMaintenanceWebsocketAuth:
    def test_save_maintenance_rejected_when_unauthenticated(self, config, messenger):
        auth_manager = _mock_auth_manager(authenticated=False)
        app = _build_app(config, messenger, auth_manager)
        with patch("app.routes.get_config", return_value=config), \
                patch("app.routes.get_maintenance_store") as mock_store:
            with TestClient(app) as client:
                with client.websocket_connect("/ws") as ws:
                    ws.receive_json()
                    ws.send_json({
                        "event": "save_maintenance",
                        "data": _maintenance_ws_window(),
                    })
                    message = ws.receive_json()
            mock_store.return_value.upsert_window.assert_not_called()
        assert message == {
            "event": "maintenance_saved",
            "success": False,
            "detail": "Authentication required",
        }

    def test_request_maintenance_rejected_when_unauthenticated(self, config, messenger):
        auth_manager = _mock_auth_manager(authenticated=False)
        app = _build_app(config, messenger, auth_manager)
        with patch("app.routes.get_config", return_value=config), \
                patch("app.routes.get_maintenance_store") as mock_store:
            with TestClient(app) as client:
                with client.websocket_connect("/ws") as ws:
                    ws.receive_json()
                    ws.send_json({"event": "request_maintenance"})
                    message = ws.receive_json()
            mock_store.return_value.load_windows.assert_not_called()
        assert message == {
            "event": "maintenance_error",
            "detail": "Authentication required",
        }

    def test_save_maintenance_allowed_when_authenticated(self, config, messenger):
        auth_manager = _mock_auth_manager(authenticated=True)
        app = _build_app(config, messenger, auth_manager)
        window = _maintenance_ws_window()
        with patch("app.routes.get_config", return_value=config), \
                patch("app.routes.get_maintenance_store") as mock_store:
            mock_store.return_value.upsert_window.return_value = (True, [], [window])
            with TestClient(app, cookies={SESSION_COOKIE: "valid-session"}) as client:
                with client.websocket_connect("/ws") as ws:
                    ws.receive_json()
                    ws.send_json({
                        "event": "save_maintenance",
                        "data": window,
                    })
                    message = ws.receive_json()
            _wait_for_background_tasks()
            mock_store.return_value.upsert_window.assert_called_once()
            app.state.maintenance_manager.apply_save_side_effects.assert_awaited_once()
        assert message == {"event": "maintenance_saved", "success": True}

    def test_save_maintenance_rejects_list_payload(self, config, messenger):
        auth_manager = _mock_auth_manager(authenticated=True)
        app = _build_app(config, messenger, auth_manager)
        with patch("app.routes.get_config", return_value=config), \
                patch("app.routes.get_maintenance_store") as mock_store:
            mock_store.return_value.upsert_window.side_effect = HTTPException(
                status_code=400,
                detail="window must be an object",
            )
            with TestClient(app, cookies={SESSION_COOKIE: "valid-session"}) as client:
                with client.websocket_connect("/ws") as ws:
                    ws.receive_json()
                    ws.send_json({
                        "event": "save_maintenance",
                        "data": [_maintenance_ws_window()],
                    })
                    message = ws.receive_json()
            mock_store.return_value.upsert_window.assert_called_once()
        assert message == {
            "event": "maintenance_saved",
            "success": False,
            "detail": "window must be an object",
        }

    def test_delete_maintenance_rejected_when_unauthenticated(self, config, messenger):
        auth_manager = _mock_auth_manager(authenticated=False)
        app = _build_app(config, messenger, auth_manager)
        with patch("app.routes.get_config", return_value=config), \
                patch("app.routes.get_maintenance_store") as mock_store:
            with TestClient(app) as client:
                with client.websocket_connect("/ws") as ws:
                    ws.receive_json()
                    ws.send_json({
                        "event": "delete_maintenance",
                        "id": "w1",
                    })
                    message = ws.receive_json()
            mock_store.return_value.delete_window.assert_not_called()
        assert message == {
            "event": "maintenance_saved",
            "success": False,
            "detail": "Authentication required",
        }

    def test_delete_maintenance_reconciles_removed_window(self, config, messenger):
        auth_manager = _mock_auth_manager(authenticated=True)
        app = _build_app(config, messenger, auth_manager)
        existing = [_maintenance_ws_window()]
        with patch("app.routes.get_config", return_value=config), \
                patch("app.routes.get_maintenance_store") as mock_store:
            mock_store.return_value.delete_window.return_value = (True, existing, [], existing[0])
            with TestClient(app, cookies={SESSION_COOKIE: "valid-session"}) as client:
                with client.websocket_connect("/ws") as ws:
                    ws.receive_json()
                    ws.send_json({
                        "event": "delete_maintenance",
                        "id": "w1",
                    })
                    message = ws.receive_json()
            _wait_for_background_tasks()
            mock_store.return_value.delete_window.assert_called_once_with("w1")
            side_effects = app.state.maintenance_manager.apply_save_side_effects
            side_effects.assert_awaited_once()
            assert side_effects.await_args.args[2] == existing
        assert message == {"event": "maintenance_saved", "success": True}

    def test_request_maintenance_allowed_when_authenticated(self, config, messenger):
        auth_manager = _mock_auth_manager(authenticated=True)
        app = _build_app(config, messenger, auth_manager)
        payload = [_maintenance_ws_window()]
        with patch("app.routes.get_config", return_value=config), \
                patch("app.routes.get_maintenance_store") as mock_store:
            mock_store.return_value.load_windows.return_value = payload
            with TestClient(app, cookies={SESSION_COOKIE: "valid-session"}) as client:
                with client.websocket_connect("/ws") as ws:
                    ws.receive_json()
                    ws.send_json({"event": "request_maintenance"})
                    message = ws.receive_json()
            mock_store.return_value.prune_expired_windows.assert_called_once()
            mock_store.return_value.load_windows.assert_called_once()
        assert message == {"event": "maintenance_data", "data": payload}


class TestUiChainsWebsocketAuth:
    def test_save_ui_chains_rejected_when_unauthenticated(self, config, messenger):
        auth_manager = _mock_auth_manager(authenticated=False)
        app = _build_app(config, messenger, auth_manager)
        with patch("app.routes.get_config", return_value=config), \
                patch("app.routes.ui_chains_store") as mock_store:
            with TestClient(app) as client:
                with client.websocket_connect("/ws") as ws:
                    ws.receive_json()
                    ws.send_json({
                        "event": "save_ui_chains",
                        "chain_name": "primary",
                        "data": {"id": "shift-1"},
                    })
                    message = ws.receive_json()
            mock_store.upsert_shift.assert_not_called()
        assert message == {
            "event": "ui_chains_saved",
            "success": False,
            "detail": "Authentication required",
        }

    def test_request_ui_chains_rejected_when_unauthenticated(self, config, messenger):
        auth_manager = _mock_auth_manager(authenticated=False)
        app = _build_app(config, messenger, auth_manager)
        with patch("app.routes.get_config", return_value=config), \
                patch("app.routes.ui_chains_store") as mock_store:
            with TestClient(app) as client:
                with client.websocket_connect("/ws") as ws:
                    ws.receive_json()
                    ws.send_json({
                        "event": "request_ui_chains",
                        "chain_name": "primary",
                    })
                    message = ws.receive_json()
            mock_store.load_shifts.assert_not_called()
        assert message == {
            "event": "ui_chains_error",
            "detail": "Authentication required",
        }

    def test_save_ui_chains_allowed_when_authenticated(self, config, messenger):
        auth_manager = _mock_auth_manager(authenticated=True)
        app = _build_app(config, messenger, auth_manager)
        shift = {
            "id": "shift-1",
            "start": "2026-06-10T10:00:00+00:00",
            "end": "2026-06-10T12:00:00+00:00",
        }
        saved = [{**shift, "priority": 2}]
        with patch("app.routes.get_config", return_value=config), \
                patch("app.routes.ui_chains_store") as mock_store:
            mock_store.upsert_shift.return_value = (True, saved)
            with TestClient(app, cookies={SESSION_COOKIE: "valid-session"}) as client:
                with client.websocket_connect("/ws") as ws:
                    ws.receive_json()
                    ws.send_json({
                        "event": "save_ui_chains",
                        "chain_name": "primary",
                        "data": shift,
                    })
                    message = ws.receive_json()
            mock_store.upsert_shift.assert_called_once_with("primary", shift, raise_on_invalid=True)
        assert message == {"event": "ui_chains_saved", "success": True, "data": saved}

    @pytest.mark.parametrize("edition, step, detail", [
        ("enterprise", {"user": "alice", "if": "severity == 'private'"},
         'Invalid Run if condition. Use a comparison such as severity != "warning".'),
        ("enterprise", {"user": "alice", "if": 'severity =~ "[private"'}, "Invalid regular expression in Run if."),
        ("community", {"wait": "private"}, "Invalid shift steps. Check each action and its value."),
    ])
    def test_invalid_steps_return_safe_detail_without_writing(
        self, authenticated_client, tmp_path, monkeypatch, edition, step, detail
    ):
        # Exercise the matcher contract without requiring Enterprise to be installed.
        validator = validate_community_step if edition == "community" else lambda item: Matcher(item.condition)
        monkeypatch.setattr("app.im.chain.conditions.validate_step", validator)
        with patch("app.im.chain.ui_chains_store.get_environment_config") as env:
            env.return_value.storage_root = str(tmp_path)
            store = UIChainsStore()
        with patch("app.routes.ui_chains_store", store), authenticated_client.websocket_connect("/ws") as ws:
            ws.receive_json()
            ws.send_json({"event": "save_ui_chains", "chain_name": "primary",
                          "data": {"id": "shift-1", "steps": [step]}})
            assert ws.receive_json() == {"event": "ui_chains_saved", "success": False, "detail": detail}
        assert not (tmp_path / "ui_chains" / "primary.ics").exists()

    def test_community_saves_opaque_condition_with_warning(
        self, authenticated_client, tmp_path, monkeypatch, caplog
    ):
        monkeypatch.setattr("app.im.chain.conditions.validate_step", validate_community_step)
        with patch("app.im.chain.ui_chains_store.get_environment_config") as env:
            env.return_value.storage_root = str(tmp_path)
            store = UIChainsStore()

        now = datetime.now(timezone.utc)
        steps = [{"user": "alice", "if": 'severity = "private"'}]
        shift = {"id": "shift-1", "start": now.isoformat(),
                 "end": (now + timedelta(hours=1)).isoformat(), "steps": steps}
        with patch("app.routes.ui_chains_store", store), \
                patch("app.im.chain.ui_chains_store.get_config") as config, \
                authenticated_client.websocket_connect("/ws") as ws:
            config.return_value.incident.timeouts.get.return_value = "7d"
            ws.receive_json()
            ws.send_json({"event": "save_ui_chains", "chain_name": "primary", "data": shift})
            result = ws.receive_json()

        assert result["success"] is True
        assert result["data"][0]["steps"] == steps
        assert store.load_shifts("primary")[0]["steps"] == steps
        assert any(record.levelname == "WARNING" and "ignored" in record.message for record in caplog.records)

    def test_save_failure_does_not_expose_stored_shifts(self, authenticated_client):
        with patch("app.routes.ui_chains_store") as store, authenticated_client.websocket_connect("/ws") as ws:
            store.upsert_shift.return_value = (False, [{"id": "private"}])
            ws.receive_json()
            ws.send_json({"event": "save_ui_chains", "chain_name": "primary", "data": {"id": "shift-1"}})
            assert ws.receive_json() == {"event": "ui_chains_saved", "success": False}

    def test_unexpected_save_error_is_not_sent_as_validation_detail(self, authenticated_client):
        with patch("app.routes.ui_chains_store") as store, authenticated_client.websocket_connect("/ws") as ws:
            store.upsert_shift.side_effect = ValueError("private storage error")
            ws.receive_json()
            ws.send_json({"event": "save_ui_chains", "chain_name": "primary", "data": {"id": "shift-1"}})
            ws.send_json({"event": "ping"})
            assert ws.receive_json() == {"event": "pong"}

    def test_save_ui_chains_rejects_list_payload(self, config, messenger):
        auth_manager = _mock_auth_manager(authenticated=True)
        app = _build_app(config, messenger, auth_manager)
        with patch("app.routes.get_config", return_value=config), \
                patch("app.routes.ui_chains_store") as mock_store:
            with TestClient(app, cookies={SESSION_COOKIE: "valid-session"}) as client:
                with client.websocket_connect("/ws") as ws:
                    ws.receive_json()
                    ws.send_json({
                        "event": "save_ui_chains",
                        "chain_name": "primary",
                        "data": [{"id": "shift-1"}],
                    })
                    message = ws.receive_json()
            mock_store.upsert_shift.assert_not_called()
        assert message == {
            "event": "ui_chains_saved",
            "success": False,
            "detail": "shift must be an object",
        }

    def test_delete_ui_chain_rejected_when_unauthenticated(self, config, messenger):
        auth_manager = _mock_auth_manager(authenticated=False)
        app = _build_app(config, messenger, auth_manager)
        with patch("app.routes.get_config", return_value=config), \
                patch("app.routes.ui_chains_store") as mock_store:
            with TestClient(app) as client:
                with client.websocket_connect("/ws") as ws:
                    ws.receive_json()
                    ws.send_json({
                        "event": "delete_ui_chain",
                        "chain_name": "primary",
                        "id": "shift-1",
                    })
                    message = ws.receive_json()
            mock_store.delete_shift.assert_not_called()
        assert message == {
            "event": "ui_chains_saved",
            "success": False,
            "detail": "Authentication required",
        }

    def test_delete_ui_chain_returns_remaining_shifts(self, config, messenger):
        auth_manager = _mock_auth_manager(authenticated=True)
        app = _build_app(config, messenger, auth_manager)
        remaining = [{"id": "shift-2", "priority": 2}]
        with patch("app.routes.get_config", return_value=config), \
                patch("app.routes.ui_chains_store") as mock_store:
            mock_store.delete_shift.return_value = (True, remaining)
            with TestClient(app, cookies={SESSION_COOKIE: "valid-session"}) as client:
                with client.websocket_connect("/ws") as ws:
                    ws.receive_json()
                    ws.send_json({
                        "event": "delete_ui_chain",
                        "chain_name": "primary",
                        "id": "shift-1",
                    })
                    message = ws.receive_json()
            mock_store.delete_shift.assert_called_once_with("primary", "shift-1")
        assert message == {"event": "ui_chains_saved", "success": True, "data": remaining}
