"""Alert-freeze freshness, retention, and snapshot regressions."""
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.incident.freeze import FreezeSource
from app.incident.incident import Incident, remove_freeze_source
from app.queue.constants import QueueItemType
from app.queue.handlers.status_update_handler import StatusUpdateHandler

from . import test_alert_freeze as freeze_tests
from .test_alert_freeze import _alert, _handlers, _incident, _items, _payload

app = freeze_tests.app
config = freeze_tests.config
inhibition = freeze_tests.inhibition
maintenance = freeze_tests.maintenance
no_dump = freeze_tests.no_dump

pytestmark = pytest.mark.asyncio

FIRING_TIMEOUT = timedelta(hours=6)
RESOLVED_TIMEOUT = timedelta(hours=12)
UNKNOWN_TIMEOUT = timedelta(hours=6)


@pytest.fixture
def clock(monkeypatch):
    time = SimpleNamespace(now=datetime(2026, 12, 1, tzinfo=UTC))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return time.now.astimezone(tz) if tz is not None else time.now.replace(tzinfo=None)

    for module in (
        'app.incident.incident',
        'app.queue.handlers.alert_freeze_handler',
        'app.queue.handlers.alert_handler',
        'app.queue.handlers.status_update_handler',
        'app.queue.queue',
    ):
        monkeypatch.setattr(f'{module}.datetime', Clock)
    return time


@pytest.mark.parametrize('automatic', [False, True])
@pytest.mark.parametrize('hold_past_retention', [False, True])
async def test_first_stale_thaw_enters_unknown_and_preserves_retention(
    app, inhibition, maintenance, clock, automatic, hold_past_retention,
):
    payload = _payload(_alert('a'), _alert('b'))
    incident = _incident(payload)
    incident.updated = clock.now
    firing_deadline = clock.now + FIRING_TIMEOUT
    incident.status_update_datetime = firing_deadline
    queue, _, freeze = _handlers(incident, app, inhibition, maintenance)
    expiry = firing_deadline + timedelta(minutes=10)
    last_expiry = expiry + (UNKNOWN_TIMEOUT if hold_past_retention else timedelta()) + timedelta(minutes=1)
    await freeze.freeze(incident, 'b', last_expiry)
    await freeze.freeze(incident, 'a', expiry)
    assert incident.status == 'resolved'

    clock.now = expiry
    statuses = StatusUpdateHandler(queue, app, freeze.incidents, inhibition)
    await statuses.handle(incident.uniq_id)
    assert incident.status == 'resolved'
    app.update.reset_mock()

    if automatic:
        await freeze.handle(incident.uniq_id, 'a')
    else:
        await freeze.unfreeze(incident, 'a')
    assert incident.status == 'unknown'
    assert incident.frozen_fingerprints == {'b'}
    close_deadline = clock.now + UNKNOWN_TIMEOUT
    assert incident.status_update_datetime == close_deadline
    assert schedule(queue, QueueItemType.UPDATE_STATUS) == [close_deadline]
    app.update.assert_awaited_once()

    if hold_past_retention:
        clock.now = close_deadline
        await statuses.handle(incident.uniq_id)
        assert incident.status == 'unknown'
        assert incident.status_update_datetime == close_deadline

    clock.now = last_expiry
    if automatic:
        await freeze.handle(incident.uniq_id, 'b')
    else:
        await freeze.unfreeze(incident, 'b')
    assert incident.status == 'unknown'
    assert not incident.frozen_alerts
    assert not _items(queue, QueueItemType.CHAIN_STEP)
    assert schedule(queue, QueueItemType.UPDATE_STATUS) == [close_deadline]
    assert incident.status_update_datetime == close_deadline
    app.update.assert_awaited_once()

    if not hold_past_retention:
        # An item dequeued on the old firing deadline cannot close before the new retention date.
        await statuses.handle(incident.uniq_id)
        assert incident.status == 'unknown'
        clock.now = close_deadline
    await statuses.handle(incident.uniq_id)
    assert incident.status == 'closed'


@pytest.mark.parametrize('repeat_while_held', [False, True])
async def test_stale_unknown_thaw_and_refreeze_need_a_fresh_webhook(
    app, inhibition, maintenance, clock, repeat_while_held,
):
    payload = _payload(_alert('a'))
    incident = _incident(payload, status='unknown')
    incident.status_update_datetime = clock.now + timedelta(hours=3)
    incident.updated = clock.now
    queue, alerts, freeze = _handlers(incident, app, inhibition, maintenance)
    until = clock.now + timedelta(days=1)
    await freeze.freeze(incident, 'a', until)
    assert incident.status == 'resolved'
    assert incident.status_update_datetime == clock.now

    await freeze.unfreeze(incident, 'a')
    assert incident.status == 'unknown'
    assert incident.status_update_datetime == clock.now + UNKNOWN_TIMEOUT

    clock.now += timedelta(minutes=5)
    await freeze.freeze(incident, 'a', until)
    assert incident.status == 'resolved'
    assert incident.status_update_datetime == clock.now
    clock.now += timedelta(minutes=1)

    if repeat_while_held:
        old_updated = incident.updated
        await alerts.handle(deepcopy(payload))
        assert incident.status == 'resolved'
        assert incident.updated == old_updated
        preserved_firing_deadline = clock.now + FIRING_TIMEOUT
        assert schedule(queue, QueueItemType.UPDATE_STATUS) == [preserved_firing_deadline]
        clock.now += timedelta(minutes=1)
        await freeze.unfreeze(incident, 'a')
    else:
        await freeze.unfreeze(incident, 'a')
        assert incident.status == 'unknown'
        assert incident.status_update_datetime == clock.now + UNKNOWN_TIMEOUT
        clock.now += timedelta(minutes=1)
        await alerts.handle(deepcopy(payload))
        preserved_firing_deadline = clock.now + FIRING_TIMEOUT

    assert incident.status == 'firing'
    assert incident.status_update_datetime == preserved_firing_deadline
    assert schedule(queue, QueueItemType.UPDATE_STATUS) == [preserved_firing_deadline]

    clock.now = preserved_firing_deadline
    await StatusUpdateHandler(queue, app, freeze.incidents, inhibition).handle(incident.uniq_id)
    assert incident.status == 'unknown'


async def test_true_resolution_preserves_close_deadline_and_snapshot_is_coherent(app, inhibition, maintenance, clock):
    incident = _incident(_payload(_alert('a')))
    incident.status_update_datetime = clock.now + FIRING_TIMEOUT
    queue, alerts, freeze = _handlers(incident, app, inhibition, maintenance)
    snapshots = []

    def dump(current):
        snapshots.append(deepcopy(current.serialize()))

    with patch.object(Incident, 'dump', dump):
        await freeze.freeze(incident, 'a', clock.now + timedelta(days=1))
        assert len(snapshots) == 1
        assert snapshots[0]['status'] == 'resolved'
        assert frozen_fingerprints(snapshots[0]) == ['a']

        clock.now += timedelta(minutes=2)
        await alerts.handle(_payload(_alert('a', 'resolved')))
        assert len(snapshots) == 2
        close_deadline = clock.now + RESOLVED_TIMEOUT
        assert snapshots[1]['payload']['status'] == 'resolved'
        assert snapshots[1]['status_update_datetime'] == close_deadline

        clock.now += timedelta(minutes=1)
        await freeze.unfreeze(incident, 'a')
        assert len(snapshots) == 3
        assert snapshots[-1]['status'] == 'resolved'
        assert frozen_fingerprints(snapshots[-1]) == []
        assert snapshots[-1]['status_update_datetime'] == close_deadline
        assert schedule(queue, QueueItemType.UPDATE_STATUS) == [close_deadline]


async def test_invalid_webhook_cannot_replace_payload_used_by_thaw(app, inhibition, maintenance, clock):
    original = _payload(_alert('a'))
    incident = _incident(original)
    incident.status_update_datetime = clock.now + FIRING_TIMEOUT
    _, alerts, freeze = _handlers(incident, app, inhibition, maintenance)
    await freeze.freeze(incident, 'a', clock.now + timedelta(seconds=10))
    snapshot = deepcopy(incident.serialize())

    with pytest.raises(TypeError):
        await alerts.handle({**original, 'status': 'invalid'})

    assert incident.serialize() == snapshot
    await freeze.unfreeze(incident, 'a')
    assert incident.status == 'firing'
    assert incident.status_update_datetime == snapshot['status_update_datetime']


async def test_disappeared_frozen_alert_retains_different_saved_label(app, inhibition, maintenance, clock):
    original = _alert('a')
    original['labels']['zone'] = 'west'
    incident = _incident(_payload(original))
    _, alerts, freeze = _handlers(incident, app, inhibition, maintenance)
    await freeze.freeze(incident, 'a', clock.now + timedelta(days=1))

    payload = _payload(_alert('b'), _alert('c'))
    payload['commonLabels']['zone'] = 'east'
    await alerts.handle(payload)

    data = incident.get_table_data({})['_responsive_data']
    gone = next(alert for alert in data['alerts'] if alert['fingerprint'] == 'a')
    assert data['common_labels']['zone'] == 'east'
    assert gone['labels'] == {'instance': 'a', 'zone': 'west'}


@pytest.mark.parametrize('whole_freeze', ['manual', 'inhibition'])
@pytest.mark.parametrize('raw_resolved', [False, True])
async def test_whole_freeze_after_alert_resolution_does_not_count_inactive_time(
    app, inhibition, maintenance, clock, whole_freeze, raw_resolved,
):
    incident = _incident(_payload(_alert('a')))
    incident.updated = clock.now - timedelta(seconds=20)
    incident.status_update_datetime = clock.now + FIRING_TIMEOUT
    _, alerts, freeze = _handlers(incident, app, inhibition, maintenance)

    await freeze.freeze(incident, 'a', clock.now + timedelta(days=1))
    assert incident.status == 'resolved'
    assert incident.chain_active_seconds == 20
    if raw_resolved:
        await alerts.handle(_payload(_alert('a', status='resolved')))
    clock.now += timedelta(seconds=30)

    if whole_freeze == 'manual':
        incident.freeze(clock.now + timedelta(hours=1), FreezeSource.TIME)
    else:
        incident.freeze_by_inhibition('source')

    assert incident.is_frozen
    assert incident.frozen_fingerprints == {'a'}
    assert incident.chain_active_seconds == 20


async def test_alert_freeze_after_inhibition_resume_keeps_remaining_chain_delay(app, inhibition, maintenance, clock):
    incident = _incident(_payload(_alert('a')))
    incident.updated = clock.now
    incident.status_update_datetime = clock.now + FIRING_TIMEOUT
    incident.chain_put(0, 60, 'user', 'alice')
    queue, _, freeze = _handlers(incident, app, inhibition, maintenance)
    start = clock.now
    await queue.recreate(incident.status, incident.uniq_id, incident.get_chain())

    clock.now = start + timedelta(seconds=10)
    incident.freeze_by_inhibition('source')
    await queue.delete_by_id(incident.uniq_id, delete_steps=True, delete_status=False)

    clock.now = start + timedelta(seconds=20)
    await remove_freeze_source(incident, queue, FreezeSource.PARENT, parent='source')
    assert schedule(queue, QueueItemType.CHAIN_STEP) == [start + timedelta(seconds=70)]
    assert incident.updated == start

    clock.now = start + timedelta(seconds=30)
    await freeze.freeze(incident, 'a', start + timedelta(hours=1))
    assert incident.chain_active_seconds == 20
    assert not schedule(queue, QueueItemType.CHAIN_STEP)

    clock.now = start + timedelta(seconds=40)
    await freeze.unfreeze(incident, 'a')
    assert incident.chain_active_seconds == 20
    assert schedule(queue, QueueItemType.CHAIN_STEP) == [start + timedelta(seconds=80)]


def schedule(queue, type_):
    return [item.datetime for item in _items(queue, type_)]


def frozen_fingerprints(snapshot):
    return [entry['fingerprint'] for entry in snapshot['frozen_alerts']]
