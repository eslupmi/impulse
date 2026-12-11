"""Freezing single alerts inside an incident (#737)."""
import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.incident.incident import Incident, IncidentConfig
from app.incident.incidents import Incidents
from app.queue.constants import QueueItemType
from app.queue.handlers.alert_freeze_handler import AlertFreezeHandler
from app.queue.handlers.alert_handler import AlertHandler
from app.queue.handlers.status_update_handler import StatusUpdateHandler
from app.queue.queue import AsyncQueue
from app.routes import create_router
from app.time import unix_sleep_to_timedelta


def _alert(fingerprint, status='firing', instance=None):
    return {
        'status': status,
        'fingerprint': fingerprint,
        'labels': {'alertname': 'TestAlert', 'instance': instance or fingerprint},
        'annotations': {},
        'startsAt': '2026-12-01T10:00:00Z',
        'endsAt': '0001-01-01T00:00:00Z',
        'generatorURL': '',
    }


def _payload(*alerts):
    return {
        'status': 'firing' if any(a['status'] == 'firing' for a in alerts) else 'resolved',
        'groupLabels': {'alertname': 'TestAlert'},
        'commonLabels': {'alertname': 'TestAlert'},
        'commonAnnotations': {},
        'alerts': list(alerts),
    }


def _incident(payload, status=None, *, deadline=None):
    return Incident(
        payload=payload,
        status=status or payload['status'],
        channel_id='C1',
        config=IncidentConfig('slack', 'https://slack.test', 'team'),
        status_update_datetime=deadline or datetime.now(UTC) + timedelta(hours=1),
        assigned_user_id='',
        assigned_user='',
        assigned_fullname='',
        messenger_type='slack',
        chain_enabled=True,
    )


TIMEOUTS = {'firing': '6h', 'unknown': '6h', 'resolved': '12h', 'closed': '90d'}


@pytest.fixture(autouse=True)
def no_dump():
    with patch.object(Incident, 'dump'):
        yield


@pytest.fixture(autouse=True)
def config():
    config = Mock()
    config.incident.timeouts = TIMEOUTS
    config.incident.notifications.new_firing = False
    config.incident.notifications.partial_resolved = False
    with patch('app.incident.incident.get_config', return_value=config), \
            patch('app.queue.handlers.alert_handler.get_config', return_value=config):
        yield config


@pytest.fixture
def app():
    application = Mock()
    application.type = 'slack'
    application.chains = {}
    application.update = AsyncMock()
    application.update_incident_message = AsyncMock()
    return application


@pytest.fixture
def inhibition():
    manager = Mock()
    manager.handle_resolved = AsyncMock()
    manager.process_incident = AsyncMock()
    manager.handle_closed = AsyncMock()
    return manager


@pytest.fixture
def maintenance():
    manager = Mock()
    manager.process_incident = AsyncMock()
    return manager


def _handlers(incident, app, inhibition, maintenance):
    queue = AsyncQueue()
    incidents = Incidents([incident])
    route = Mock()
    route.get_route = Mock(return_value=('channel', None))
    alert_handler = AlertHandler(queue, app, incidents, route, inhibition, maintenance)
    return queue, alert_handler, AlertFreezeHandler(queue, app, incidents, alert_handler)


def _items(queue, type_):
    return [item for item in queue.items if item.type == type_]


def _freeze(incident, fingerprint, until=None):
    incident.freeze_alert(incident.get_alert(fingerprint), until or datetime.now(UTC) + timedelta(days=1))


class TestEffectiveStatus:
    def test_no_frozen_alerts_keeps_alertmanager_status(self):
        incident = _incident(_payload(_alert('f1')))
        assert incident.effective_status(incident.payload) == 'firing'

    def test_frozen_firing_alert_is_left_out(self):
        incident = _incident(_payload(_alert('f1'), _alert('f2')))
        _freeze(incident, 'f1')
        assert incident.effective_status(incident.payload) == 'firing'
        _freeze(incident, 'f2')
        assert incident.effective_status(incident.payload) == 'resolved'

    def test_alert_without_fingerprint_counts_as_firing(self):
        incident = _incident(_payload(_alert('f1'), _alert(None, instance='h2')))
        _freeze(incident, 'f1')
        assert incident.effective_status(incident.payload) == 'firing'

    def test_resolved_group_stays_resolved(self):
        incident = _incident(_payload(_alert('f1', 'resolved')))
        _freeze(incident, 'f1')
        assert incident.effective_status(incident.payload) == 'resolved'


class TestIncidentModel:
    def test_freeze_and_unfreeze_alert(self):
        incident = _incident(_payload(_alert('f1')))
        until = datetime.now(UTC) + timedelta(days=1)
        incident.freeze_alert(incident.get_alert('f1'), until, 'Alice')

        assert incident.frozen_alerts == [{
            'fingerprint': 'f1', 'labels': {'alertname': 'TestAlert', 'instance': 'f1'},
            'frozen_until': until, 'frozen_by': 'Alice',
        }]
        assert incident.serialize()['frozen_alerts'] == incident.frozen_alerts
        assert incident.unfreeze_alert('f1') is True
        assert incident.unfreeze_alert('f1') is False
        assert incident.frozen_alerts == []

    def test_table_data_shows_frozen_alerts(self):
        incident = _incident(_payload(_alert('f1'), _alert('f2')))
        until = datetime.now(UTC) + timedelta(days=1)
        incident.freeze_alert(incident.get_alert('f1'), until)
        incident.frozen_alerts.append({
            'fingerprint': 'gone', 'labels': {'alertname': 'TestAlert', 'instance': 'old'},
            'frozen_until': until, 'frozen_by': '',
        })

        data = incident.get_table_data({})['_responsive_data']

        assert data['uniq_id'] == incident.uniq_id
        assert data['can_freeze_alerts'] is True
        alerts = {alert['fingerprint']: alert for alert in data['alerts']}
        assert alerts['f1']['frozen_until'] == until.timestamp()
        assert alerts['f2']['frozen_until'] is None
        assert alerts['gone']['frozen_until'] == until.timestamp()
        assert alerts['gone']['labels'] == {'instance': 'old'}

    def test_closed_incident_cannot_freeze_alerts(self):
        incident = _incident(_payload(_alert('f1', 'resolved')), status='closed')
        assert incident.get_table_data({})['_responsive_data']['can_freeze_alerts'] is False


@pytest.mark.asyncio
class TestAlertFreezeHandler:
    async def test_freezing_last_firing_alert_resolves_incident(self, app, inhibition, maintenance):
        incident = _incident(_payload(_alert('f1')))
        queue, _, handler = _handlers(incident, app, inhibition, maintenance)
        until = datetime.now(UTC) + timedelta(days=1)

        assert await handler.freeze(incident, 'f1', until) is True

        assert incident.status == 'resolved'
        inhibition.handle_resolved.assert_awaited_once_with(incident)
        app.update.assert_awaited_once()
        assert app.update.await_args.args[1] == 'resolved'
        unfreeze_items = _items(queue, QueueItemType.UNFREEZE_ALERT)
        assert [(item.datetime, item.uniq_id, item.data) for item in unfreeze_items] == [
            (until, incident.uniq_id, 'f1'),
        ]

    async def test_freezing_one_of_firing_alerts_keeps_firing(self, app, inhibition, maintenance):
        incident = _incident(_payload(_alert('f1'), _alert('f2')))
        _, _, handler = _handlers(incident, app, inhibition, maintenance)

        await handler.freeze(incident, 'f1', datetime.now(UTC) + timedelta(days=1))

        assert incident.status == 'firing'
        app.update.assert_not_awaited()
        app.update_incident_message.assert_awaited_once_with(incident)

    async def test_freeze_rejects_unknown_or_frozen_alert(self, app, inhibition, maintenance):
        incident = _incident(_payload(_alert('f1')))
        _, _, handler = _handlers(incident, app, inhibition, maintenance)
        until = datetime.now(UTC) + timedelta(days=1)

        assert await handler.freeze(incident, 'missing', until) is False
        assert await handler.freeze(incident, 'f1', until) is True
        assert await handler.freeze(incident, 'f1', until) is False

    async def test_unfreezing_firing_alert_fires_incident(self, app, inhibition, maintenance):
        incident = _incident(_payload(_alert('f1')))
        incident.chain_put(index=0, delay=60.0, name='user', value='alice')
        queue, _, handler = _handlers(incident, app, inhibition, maintenance)
        await handler.freeze(incident, 'f1', datetime.now(UTC) + timedelta(days=1))
        app.update.reset_mock()

        assert await handler.unfreeze(incident, 'f1') is True

        assert incident.status == 'firing'
        assert incident.frozen_alerts == []
        assert _items(queue, QueueItemType.UNFREEZE_ALERT) == []
        assert len(_items(queue, QueueItemType.CHAIN_STEP)) == 1
        status_items = _items(queue, QueueItemType.UPDATE_STATUS)
        assert [item.datetime for item in status_items] == [incident.status_update_datetime]
        inhibition.process_incident.assert_awaited_once_with(incident)
        maintenance.process_incident.assert_awaited_once_with(incident)
        assert app.update.await_args.args[1] == 'firing'

    async def test_unfreezing_resolved_alert_lets_incident_close(self, app, inhibition, maintenance):
        incident = _incident(_payload(_alert('f1', 'resolved')))
        queue, _, handler = _handlers(incident, app, inhibition, maintenance)
        await handler.freeze(incident, 'f1', datetime.now(UTC) + timedelta(days=1))

        await handler.unfreeze(incident, 'f1')

        assert incident.status == 'resolved'
        assert [item.datetime for item in _items(queue, QueueItemType.UPDATE_STATUS)] == [
            incident.status_update_datetime,
        ]

    async def test_unknown_incident(self, app, inhibition, maintenance):
        incident = _incident(_payload(_alert('f1')), status='unknown')
        _, _, handler = _handlers(incident, app, inhibition, maintenance)

        await handler.freeze(incident, 'f1', datetime.now(UTC) + timedelta(days=1))
        assert incident.status == 'resolved'

        await handler.unfreeze(incident, 'f1')
        assert incident.status == 'resolved'

    async def test_frozen_incident_gets_no_chain_steps(self, app, inhibition, maintenance):
        incident = _incident(_payload(_alert('f1')))
        incident.chain_put(index=0, delay=60.0, name='user', value='alice')
        queue, _, handler = _handlers(incident, app, inhibition, maintenance)
        await handler.freeze(incident, 'f1', datetime.now(UTC) + timedelta(days=1))
        incident.parents = ['source']

        await handler.unfreeze(incident, 'f1')

        assert incident.status == 'firing'
        assert _items(queue, QueueItemType.CHAIN_STEP) == []
        app.update_incident_message.assert_awaited_with(incident)

    async def test_expiry_unfreezes_alert(self, app, inhibition, maintenance):
        incident = _incident(_payload(_alert('f1')))
        _, _, handler = _handlers(incident, app, inhibition, maintenance)
        await handler.freeze(incident, 'f1', datetime.now(UTC) - timedelta(seconds=1))

        await handler.handle(incident.uniq_id, 'f1')

        assert incident.frozen_alerts == []
        assert incident.status == 'firing'

    async def test_stale_expiry_is_ignored(self, app, inhibition, maintenance):
        incident = _incident(_payload(_alert('f1')))
        _, _, handler = _handlers(incident, app, inhibition, maintenance)
        await handler.freeze(incident, 'f1', datetime.now(UTC) + timedelta(days=1))

        await handler.handle(incident.uniq_id, 'f1')
        await handler.handle(incident.uniq_id, 'other')
        await handler.handle('missing', 'f1')

        assert incident.get_frozen_alert('f1') is not None
        assert incident.status == 'resolved'


@pytest.mark.asyncio
class TestAlertWebhooks:
    async def test_frozen_firing_alert_keeps_incident_resolved(self, app, inhibition, maintenance):
        incident = _incident(_payload(_alert('f1'), _alert('f2')))
        _, alert_handler, handler = _handlers(incident, app, inhibition, maintenance)
        await handler.freeze(incident, 'f1', datetime.now(UTC) + timedelta(days=1))

        await alert_handler.handle(_payload(_alert('f1'), _alert('f2', 'resolved')))

        assert incident.status == 'resolved'
        firing_timeout = unix_sleep_to_timedelta(TIMEOUTS['firing'])
        assert abs(incident.status_update_datetime - (datetime.now(UTC) + firing_timeout)) < timedelta(seconds=5)

    async def test_non_frozen_alert_fires_held_incident(self, app, inhibition, maintenance):
        incident = _incident(_payload(_alert('f1'), _alert('f2', 'resolved')))
        _, alert_handler, handler = _handlers(incident, app, inhibition, maintenance)
        await handler.freeze(incident, 'f1', datetime.now(UTC) + timedelta(days=1))
        assert incident.status == 'resolved'

        await alert_handler.handle(_payload(_alert('f1'), _alert('f2')))

        assert incident.status == 'firing'
        assert incident.get_frozen_alert('f1') is not None


@pytest.mark.asyncio
class TestClosingIsBlocked:
    @pytest.mark.parametrize('status', ['resolved', 'unknown'])
    async def test_frozen_alert_keeps_incident_open(self, app, inhibition, status):
        remaining_status = 'firing' if status == 'unknown' else 'resolved'
        payload = _payload(_alert('f1', 'resolved'), _alert('f2', remaining_status))
        incident = _incident(payload, status=status, deadline=datetime.now(UTC))
        _freeze(incident, 'f1')
        queue = AsyncQueue()
        handler = StatusUpdateHandler(queue, app, Incidents([incident]), inhibition)

        await handler.handle(incident.uniq_id)

        assert incident.status == status
        inhibition.handle_closed.assert_not_awaited()
        assert queue.items == []

    async def test_firing_still_turns_unknown(self, app, inhibition):
        incident = _incident(_payload(_alert('f1'), _alert('f2')), deadline=datetime.now(UTC))
        _freeze(incident, 'f1')
        handler = StatusUpdateHandler(AsyncQueue(), app, Incidents([incident]), inhibition)

        await handler.handle(incident.uniq_id)

        assert incident.status == 'unknown'


@pytest.mark.asyncio
async def test_recreate_queue_restores_alert_unfreeze_events():
    incident = _incident(_payload(_alert('f1')))
    until = datetime.now(UTC) + timedelta(days=1)
    _freeze(incident, 'f1', until)

    queue = await AsyncQueue.recreate_queue(Incidents([incident]))

    assert [(item.datetime, item.data) for item in _items(queue, QueueItemType.UNFREEZE_ALERT)] == [(until, 'f1')]


@pytest.mark.asyncio
class TestRoutes:
    @pytest.fixture
    def incident(self):
        return _incident(_payload(_alert('f1'), _alert('f2')))

    @pytest.fixture
    def api(self, incident):
        handler = Mock()
        handler.freeze = AsyncMock(return_value=True)
        handler.unfreeze = AsyncMock(return_value=True)
        messenger = Mock()
        messenger.resolve_freeze_time = Mock(return_value=datetime(2027, 1, 1, tzinfo=UTC))
        fastapi_app = FastAPI()
        fastapi_app.state.messenger = messenger
        fastapi_app.state.incidents = Incidents([incident])
        fastapi_app.state.queue_manager = Mock(alert_freeze_handler=handler, mutation_lock=asyncio.Lock())
        fastapi_app.include_router(create_router(''))
        return fastapi_app, handler, messenger

    @staticmethod
    async def _post(fastapi_app, path, body=None):
        async with AsyncClient(transport=ASGITransport(app=fastapi_app), base_url='http://test') as client:
            return await client.post(path, json=body or {})

    async def test_freeze_with_option(self, api, incident):
        fastapi_app, handler, messenger = api
        response = await self._post(
            fastapi_app, f'/api/incidents/{incident.uniq_id}/alerts/f1/freeze', {'freeze_option': 'tomorrow'},
        )

        assert response.status_code == 200
        messenger.resolve_freeze_time.assert_called_once_with('tomorrow', None)
        handler.freeze.assert_awaited_once_with(incident, 'f1', datetime(2027, 1, 1, tzinfo=UTC), '')

    async def test_freeze_with_until(self, api, incident):
        fastapi_app, handler, messenger = api
        response = await self._post(
            fastapi_app, f'/api/incidents/{incident.uniq_id}/alerts/f1/freeze', {'until': '2027-02-01T09:00:00Z'},
        )

        assert response.status_code == 200
        until = messenger.resolve_freeze_time.call_args.args[0]
        assert until == datetime(2027, 2, 1, 9, tzinfo=UTC)

    @pytest.mark.parametrize('fingerprint, body, status', [
        ('f1', {}, 422),
        ('f1', {'freeze_option': 'tomorrow', 'until': '2027-02-01T09:00:00Z'}, 422),
        ('f1', {'freeze_option': 'forever'}, 422),
        ('f1', {'until': '2027-02-01'}, 422),
        ('missing', {'freeze_option': 'tomorrow'}, 404),
    ])
    async def test_freeze_rejects_bad_requests(self, api, incident, fingerprint, body, status):
        fastapi_app, handler, _ = api
        response = await self._post(fastapi_app, f'/api/incidents/{incident.uniq_id}/alerts/{fingerprint}/freeze', body)

        assert response.status_code == status
        handler.freeze.assert_not_awaited()

    async def test_freeze_rejects_frozen_alert_and_closed_incident(self, api, incident):
        fastapi_app, handler, _ = api
        path = f'/api/incidents/{incident.uniq_id}/alerts/f1/freeze'
        _freeze(incident, 'f1')

        frozen = await self._post(fastapi_app, path, {'until': '2027-02-01T09:00:00Z'})
        incident.frozen_alerts = []
        incident.status = 'closed'
        closed = await self._post(fastapi_app, path, {'until': '2027-02-01T09:00:00Z'})

        assert frozen.status_code == 409
        assert frozen.json() == {'detail': 'Alert is already frozen'}
        assert closed.status_code == 409
        handler.freeze.assert_not_awaited()

    async def test_unfreeze(self, api, incident):
        fastapi_app, handler, _ = api
        not_frozen = await self._post(fastapi_app, f'/api/incidents/{incident.uniq_id}/alerts/f1/unfreeze')
        _freeze(incident, 'f1')
        unfrozen = await self._post(fastapi_app, f'/api/incidents/{incident.uniq_id}/alerts/f1/unfreeze')
        missing = await self._post(fastapi_app, '/api/incidents/nope/alerts/f1/unfreeze')

        assert not_frozen.status_code == 409
        assert unfrozen.status_code == 200
        handler.unfreeze.assert_awaited_once_with(incident, 'f1')
        assert missing.status_code == 404
