"""Exercise the public reload entry points using a loopback-only messenger."""
import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
import requests
import yaml
from fastapi import FastAPI
from pydantic import ValidationError

from app.config.config import UnifiedConfig
from app.config.environment import EnvironmentConfig
from app.config.validation import ImpulseConfig
from app.im.helpers import get_application
from app.im.user_store import UserStore, UserUpdateScheduler
from app.inhibition.manager import InhibitionManager
from app.s3_lock import S3Lock


def config():
    return {
        'messenger': {
            'type': 'mattermost', 'users': {'alice': {'id': 'a'}}, 'admin_users': ['alice'],
            'channels': {'ops': {'id': 'c'}}, 'chains': {'page': [{'wait': '1h'}, {'user': 'alice'}]},
        },
        'route': {'channel': 'ops', 'chain': 'page'},
    }


@pytest.mark.parametrize('change', [
    {'admin_users': ['missing']},
    {'user_groups': {'ops': {'users': ['missing']}}},
    {'chains': {}},
    {'chains': {'page': 'invalid'}},
    {'chains': {'page': {'type': 'schedule', 'timezone': 'Invalid/City', 'schedule': []}}},
    {'chains': {'page': {'type': 'schedule', 'schedule': [{'steps': [], 'matcher': {
        'start_day_expr': 'dow % 0', 'start_day_values': [1], 'start_time': '10:00', 'duration': '1h',
    }}]}}},
    {'chains': {'page': [{'user': 'missing'}]}},
    {'chains': {'page': [{'user_group': 'missing'}]}},
    {'chains': {'page': [{'group': 'missing'}]}},
    {'chains': {'page': [{'webhook': 'missing'}]}},
    {'chains': {'page': [{'chain': 'missing'}]}},
    {'chains': {'page': [{'chain': 'other'}], 'other': [{'chain': 'page'}]}},
    {'chains': {'page': {'type': 'schedule', 'schedule': [{'steps': [{'user': 'missing'}]}]}}},
    {'chains': {'page': {'type': 'cloud', 'provider': 'google', 'calendar_id': 'ops',
                         'default_steps': [{'webhook': 'missing'}]}}},
])
def test_local_reference_errors(monkeypatch, change):
    monkeypatch.setenv('MESSENGER_ADDRESS', 'http://localhost')
    monkeypatch.setenv('IMPULSE_ADDRESS', 'http://localhost')
    data = config()
    data['messenger'].update(change)
    with pytest.raises(ValidationError):
        ImpulseConfig.model_validate(data)


@pytest.mark.parametrize('bad', [
    {'ui': {'columns': [], 'sorting': [{'unknown': 'asc'}]}},
    {'ui': {'columns': [], 'colors': {'missing': {'value': 'red'}}}},
    {'route': {'channel': 'ops', 'routes': [{'channel': 'ops', 'matchers': ['bad']}]}},
    {'route': {'channel': 'ops', 'routes': [{'channel': 'bad'}]}},
    {'incident': {'timeouts': {'resolved': 'later'}}},
    {'general': {'timezone': 'Europe/Unknown'}},
    {'messenger': {'type': []}},
])
def test_invalid_local_settings(monkeypatch, bad):
    monkeypatch.setenv('MESSENGER_ADDRESS', 'http://localhost')
    monkeypatch.setenv('IMPULSE_ADDRESS', 'http://localhost')
    with pytest.raises(ValidationError):
        ImpulseConfig.model_validate(config() | bad)


@pytest.mark.parametrize('key', ['MESSENGER_ADDRESS', 'IMPULSE_ADDRESS'])
@pytest.mark.parametrize('value', ['bad-address', 'ftp://localhost', 'http://localhost?x=1'])
def test_invalid_environment_addresses(monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises(ValidationError):
        EnvironmentConfig()


@pytest.mark.parametrize('key,variable', [('address', 'MESSENGER_ADDRESS'), ('impulse_address', 'IMPULSE_ADDRESS')])
@pytest.mark.parametrize('value', [None, '', 'https://same.example'])
def test_reject_yaml_addresses_even_with_environment(monkeypatch, key, variable, value):
    monkeypatch.setenv('MESSENGER_ADDRESS', 'https://same.example')
    monkeypatch.setenv('IMPULSE_ADDRESS', 'https://same.example')
    data = config()
    data['messenger'][key] = value
    with pytest.raises(ValidationError, match=rf'messenger\.{key}.*{variable}'):
        ImpulseConfig.model_validate(data)


@pytest.mark.parametrize('provider,missing', [
    ('mattermost', 'MESSENGER_ADDRESS'), ('mattermost', 'IMPULSE_ADDRESS'),
    ('telegram', 'IMPULSE_ADDRESS'), ('pachca', 'IMPULSE_ADDRESS'),
])
def test_required_provider_environment(monkeypatch, provider, missing):
    monkeypatch.setenv('MESSENGER_ADDRESS', 'https://chat.example')
    monkeypatch.setenv('IMPULSE_ADDRESS', 'https://example')
    monkeypatch.delenv(missing)
    data = config()
    data['messenger']['type'] = provider
    with pytest.raises(ValidationError, match=rf'{missing}.*{provider}'):
        ImpulseConfig.model_validate(data)


def test_addresses_use_cached_environment_and_leave_input_unchanged(monkeypatch):
    monkeypatch.setenv('MESSENGER_ADDRESS', 'https://chat.example/')
    monkeypatch.setenv('IMPULSE_ADDRESS', 'https://example/alerts/')
    data = config()
    messenger = ImpulseConfig.model_validate(data).messenger
    assert messenger.address == 'https://chat.example'
    assert messenger.impulse_address == 'https://example/alerts'
    assert 'address' not in data['messenger']
    assert 'impulse_address' not in data['messenger']
    monkeypatch.setenv('MESSENGER_ADDRESS', 'https://other.example')
    assert ImpulseConfig.model_validate(data).messenger.address == messenger.address


@pytest.mark.parametrize('team,expected', [
    (None, None),
    ('Sandbox', 'https://chat.example/sandbox/messages/@sample'),
])
def test_mattermost_links(monkeypatch, team, expected):
    monkeypatch.setenv('MATTERMOST_ACCESS_TOKEN', 'dummy')
    monkeypatch.setenv('MESSENGER_ADDRESS', 'https://chat.example')
    monkeypatch.setenv('IMPULSE_ADDRESS', 'https://alerts.example')
    data = config()
    if team:
        data['messenger']['team'] = team
    settings = ImpulseConfig.model_validate(data).messenger
    app = get_application(settings, {'ops': {'id': 'c'}}, 'ops')
    app.public_url = settings.address
    user = app.create_user('alice', {'id': 'a', 'exists': True, 'username': 'sample'})
    assert app.get_user_profile_url('a', user) == expected
    assert app.get_incident_link(app.type, 'c', 'post', app.public_url, team) == 'https://chat.example/_redirect/pl/post'
    user.username = None
    assert app.get_user_profile_url('a', user) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['valid', 'lease_lost', 'invalid_template'])
async def test_reload_is_local_and_commits_only_while_primary(monkeypatch, tmp_path, outcome):
    from app import lifespan

    monkeypatch.setenv('MATTERMOST_ACCESS_TOKEN', 'dummy')
    monkeypatch.setenv('MESSENGER_ADDRESS', 'http://localhost')
    monkeypatch.setenv('IMPULSE_ADDRESS', 'http://localhost/alerts')
    data = config()
    current = UnifiedConfig(ImpulseConfig.model_validate(data))
    monkeypatch.setattr(lifespan, 'get_config', lambda: current)
    publish = Mock()
    monkeypatch.setattr(lifespan, 'publish_config', publish)
    scan = Mock(side_effect=AssertionError('Reload must not scan S3'))
    reconcile = AsyncMock(side_effect=AssertionError('Reload must not reconcile orphans'))
    monkeypatch.setattr(UserStore, 'get_all_users_by_type', scan)
    monkeypatch.setattr(InhibitionManager, 'reconcile_orphans', reconcile)

    app = FastAPI()
    state = app.state
    state.reload_lock = asyncio.Lock()
    state.file_lock = Mock(spec=S3Lock)
    state.file_lock.check_owned.return_value = True
    state.auth_manager = Mock()
    state.incidents = Mock(active_map={})
    state.queue = AsyncMock()
    state.queue_manager = Mock()
    state.inhibition_manager = InhibitionManager([], state.incidents, Mock(), state.queue)
    state.route, state.messenger = lifespan._build_runtime(current)
    original = state.messenger
    original._user_scheduler = Mock(spec=UserUpdateScheduler)
    data['messenger']['users']['bob'] = {'id': 'b'}
    data['inhibit_rules'] = [{'source_matchers': ['source = "yes"'], 'target_matchers': []}]
    if outcome == 'invalid_template':
        template = tmp_path / 'bad.j2'
        template.write_text('{% broken %}')
        data['messenger']['template_files'] = {'body': str(template)}

    def prepare(exit_on_error):
        assert not exit_on_error
        if outcome == 'lease_lost':
            state.file_lock.check_owned.return_value = False
        return UnifiedConfig(ImpulseConfig.model_validate(data))

    monkeypatch.setattr(lifespan, 'load_unified_config', prepare)
    status = await lifespan.reload_config(app)
    scan.assert_not_called()
    reconcile.assert_not_awaited()
    if outcome == 'valid':
        assert status == 200
        publish.assert_called_once()
        assert len(state.inhibition_manager.rules) == 1
        assert state.messenger.provider is original.provider
        assert set(state.auth_manager.replace_users.call_args.args[0]) == {'a', 'b'}
        state.queue_manager.reload_runtime.assert_called_once()
    else:
        assert status == (503 if outcome == 'lease_lost' else 400)
        assert state.messenger is original
        assert not state.inhibition_manager.rules
        state.auth_manager.replace_users.assert_not_called()
        state.queue_manager.reload_runtime.assert_not_called()
        publish.assert_not_called()


def eventually(predicate):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        try:
            result = predicate()
            if result:
                return result
        except requests.ConnectionError:
            pass
        time.sleep(0.05)
    pytest.fail(f'Timed out waiting for {predicate}')


@pytest.mark.skipif(not hasattr(signal, 'SIGHUP'), reason='requires POSIX signals')
def test_live_reload(tmp_path):
    blocked = threading.Event()
    release = threading.Event()
    lookup_finished = threading.Event()
    posts = []

    class Messenger(BaseHTTPRequestHandler):
        def reply(self, payload, status=200):
            self.send_response(status)
            if status == 429:
                self.send_header('Retry-After', '0.01')
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def do_GET(self):
            if '/users/b?' in self.path:
                blocked.set()
                release.wait(timeout=15)
                lookup_finished.set()
            if '/users/missing?' in self.path:
                return self.reply({}, 404)
            if '/users/limited?' in self.path:
                return self.reply({}, 429)
            self.reply({'username': 'test', 'first_name': 'Known'})

        def do_POST(self):
            posts.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            self.reply({'id': 'post' if len(posts) == 1 else f'post-{len(posts)}'})

    with ThreadingHTTPServer(('127.0.0.1', 0), Messenger) as server, socket.socket() as sock:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        sock.close()
        base = f'http://127.0.0.1:{port}/alerts'
        env = dict(os.environ, LISTEN_HOST='127.0.0.1', LISTEN_PORT=str(port), HTTP_PREFIX='/alerts',
                   CONFIG_PATH=str(tmp_path), DATA_PATH=str(tmp_path / 'state'), STORAGE_BACKEND='filesystem',
                   MATTERMOST_ACCESS_TOKEN='dummy', MESSENGER_ADDRESS=f'http://127.0.0.1:{server.server_port}',
                   IMPULSE_ADDRESS=base, NO_PROXY='127.0.0.1')
        path = tmp_path / 'impulse.yml'
        data = config()
        path.write_text(yaml.safe_dump(data))

        def get(endpoint):
            return requests.get(base + endpoint, timeout=2).json()

        def reload():
            start = time.monotonic()
            status = requests.post(base + '/-/reload', timeout=2).status_code
            elapsed = time.monotonic() - start
            print(f'reload {status} in {elapsed:.3f}s')
            assert elapsed < 0.5
            return status

        with (tmp_path / 'log').open('w') as log:
            process = subprocess.Popen([sys.executable, '-m', 'main'], cwd=Path(__file__).parents[1],
                                       env=env, stdout=log, stderr=log, start_new_session=True)
            try:
                eventually(lambda: requests.get(base + '/readyz', timeout=1).ok)
                eventually(lambda: get('/api/users/alice')['exists'])
                alert = {'groupLabels': {'job': 'one'}, 'status': 'firing', 'alerts': [],
                         'commonLabels': {}, 'commonAnnotations': {}}
                assert requests.post(base + '/', json=alert, timeout=2).ok
                incidents = eventually(lambda: get('/api/incidents'))
                incident, = incidents.values()
                assert incident['link'] == env['MESSENGER_ADDRESS'] + '/_redirect/pl/post'
                step, = [item for item in get('/queue') if item['type'] == 'chain_step']

                for invalid in ('[', 'messenger: {type: none}', 'messenger: false',
                                yaml.safe_dump(dict(data, messenger=dict(data['messenger'], address=env['MESSENGER_ADDRESS']))),
                                yaml.safe_dump(dict(data, messenger=dict(data['messenger'], impulse_address=base))),
                                yaml.safe_dump(dict(data, route={'channel': 'missing'})),
                                yaml.safe_dump(dict(data, inhibit_rules=[{'source_matchers': ['invalid'],
                                                                          'target_matchers': []}]))):
                    path.write_text(invalid)
                    assert reload() == 400
                    assert get('/api/incidents') == incidents
                    assert get('/api/users/alice')['roles'] == ['admin']

                data['messenger']['users']['bob'] = {'id': 'b'}
                data['messenger']['admin_users'] = ['bob']
                data['general'] = {'timezone': 'Europe/Paris'}
                data['messenger']['channels']['new'] = {'id': 'c2'}
                data['messenger']['chains']['immediate'] = [{'user': 'alice'}]
                data['route'] = {'channel': 'new', 'chain': 'immediate'}
                path.write_text(yaml.safe_dump(data))
                assert reload() == 200
                assert blocked.wait(timeout=4)
                assert get('/api/users/alice')['exists']
                assert not get('/api/users/alice')['roles']
                assert not get('/api/users/bob')['exists']
                assert get('/ui_config')['freeze']['timezone'] == 'Europe/Paris'
                data['messenger']['users']['renamed'] = data['messenger']['users'].pop('bob')
                data['messenger']['admin_users'] = ['renamed']
                path.write_text(yaml.safe_dump(data))
                process.send_signal(signal.SIGHUP)
                eventually(lambda: 'renamed' in get('/api/users'))
                with ThreadPoolExecutor(max_workers=4) as clients:
                    assert list(clients.map(lambda _: reload(), range(4))) == [200] * 4
                assert step in get('/queue')
                assert get('/api/incidents') == incidents
                # While b is blocked, the shared consumer must process both a fresh alert
                # and the immediate escalation it enqueues, using the new routing rules.
                second = dict(alert, groupLabels={'job': 'two'})
                assert requests.post(base + '/', json=second, timeout=2).ok
                eventually(lambda: len(posts) >= 3)
                assert not lookup_finished.is_set()
                assert posts[1]['channel_id'] == 'c2'
                assert posts[2]['root_id'] == 'post-2'
                assert len(get('/api/incidents')) == 2
                assert step in get('/queue')
                release.set()
                eventually(lambda: get('/api/users/renamed')['exists'])
                assert get('/api/users/renamed')['roles'] == ['admin']
                assert 'bob' not in get('/api/users')
                assert len([item for item in get('/queue') if item['identifier'] == 'b']) == 1
                failures = {'missing', 'limited'}
                data['messenger']['users'].update({name: {'id': name} for name in failures})
                path.write_text(yaml.safe_dump(data))
                assert reload() == 200

                def retries():
                    return {item['identifier'] for item in get('/queue')
                            if item['identifier'] in failures and
                            (datetime.fromisoformat(item['datetime']) - datetime.now(UTC)).total_seconds() > 270}

                eventually(lambda: retries() == failures)
                assert get('/api/users/alice')['exists']
                assert all(not get('/api/users/' + name)['exists'] for name in failures)
                output = (tmp_path / 'log').read_text()
                assert 'messenger.address -> MESSENGER_ADDRESS' in output
                assert 'messenger.impulse_address -> IMPULSE_ADDRESS' in output
                assert 'User not found' in output and 'Rate limit hit (429)' in output
                data['messenger']['users'].update({f'user{i}': {'id': f'u{i}'} for i in range(1000)})
                path.write_text(yaml.safe_dump(data))
                assert reload() == 200
                assert get('/api/users/user999')['id'] == 'u999'
                assert get('/api/users/alice')['exists']
            finally:
                release.set()
                process.terminate()
                process.wait(timeout=8)
                server.shutdown()
