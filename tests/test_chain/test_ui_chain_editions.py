from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from app.im.chain.ui_chains_store import UIChainsStore
from community.app.im.chain.conditions import matches_step as matches_community_step
from community.app.im.chain.conditions import validate_step as validate_community_step


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr('app.im.chain.conditions.validate_step', validate_community_step)
    with patch('app.im.chain.ui_chains_store.get_environment_config') as environment, \
            patch('app.im.chain.ui_chains_store.get_config') as config:
        environment.return_value.data_path = environment.return_value.storage_root = str(tmp_path)
        config.return_value.incident.timeouts.get.return_value = '7d'
        yield UIChainsStore()


def _shift(steps, start='2026-11-06T00:00:00Z', end='2026-11-07T00:00:00Z'):
    return {'id': 'saved', 'start': start, 'end': end, 'steps': steps}


@pytest.mark.parametrize('steps', [
    [{'user': 'alice', 'wait': '5m'}],
    [{'wait': 'invalid'}],
    {'user': 'alice'},
])
def test_rejects_invalid_steps_before_creating_file(store, steps):
    success, saved = store.upsert_shift('main', _shift(steps))

    assert not success
    assert saved == []
    assert not Path(store._calendar_path('main')).exists()


@pytest.mark.parametrize('condition', ['severity = "never"', 'invalid'])
def test_saved_condition_runs_unconditionally_without_changing_storage(
    store, sample_incident, monkeypatch, caplog, condition
):
    now = datetime.now(UTC)
    steps = [{'user': 'alice', 'if': condition}]
    assert store._write_shifts('main', [_shift(
        steps, (now - timedelta(hours=1)).isoformat(), (now + timedelta(hours=1)).isoformat(),
    )])
    path = Path(store._calendar_path('main'))
    original = path.read_bytes()

    assert store.validate_persisted_steps() == ['main']
    assert store.get_steps_for_now('main', now) == steps

    monkeypatch.setattr('app.incident.incident.matches_step', matches_community_step)
    with patch('app.incident.incident.ui_chains_store', store), \
            patch('app.incident.incident.get_config') as config, \
            patch.object(sample_incident, 'dump'):
        config.return_value.messenger.chains = {'main': {'type': 'ui'}}
        sample_incident.generate_chain({}, 'main')

    assert [(step['name'], step['value']) for step in sample_incident.chain_steps] == [('user', 'alice')]
    assert path.read_bytes() == original
    assert any(record.levelname == 'WARNING' and 'Enterprise' in record.message
               and 'ignored' in record.message for record in caplog.records)


def test_community_prunes_only_expired_conditional_shifts(store):
    condition = 'severity = "critical"'
    steps = [{'user': 'alice', 'if': condition}]
    assert store._write_shifts('expired', [_shift(steps, '2020-01-01T00:00:00Z', '2020-01-02T00:00:00Z')])
    assert store._write_shifts('future', [_shift(steps, '2030-01-01T00:00:00Z', '2030-01-02T00:00:00Z')])
    future_path = Path(store._calendar_path('future'))
    original = future_path.read_bytes()

    assert store.prune_all(datetime(2026, 11, 6, tzinfo=UTC)) == 1
    assert store.load_shifts('expired') == []
    assert future_path.read_bytes() == original
    assert store.load_shifts('future')[0]['steps'] == steps


def test_community_can_update_and_delete_a_saved_conditional_shift(store):
    now = datetime.now(UTC)
    steps = [{'user': 'alice', 'if': 'severity = "critical"'}]
    shift = _shift(steps, now.isoformat(), (now + timedelta(hours=1)).isoformat())
    assert store._write_shifts('main', [shift])

    success, saved = store.upsert_shift('main', {**shift, 'end': (now + timedelta(hours=2)).isoformat()})
    assert success
    assert saved[0]['steps'] == steps
    success, saved = store.delete_shift('main', 'saved')
    assert success
    assert saved == []


def test_prune_all_preflights_inactive_shifts_before_removing_any_file(store):
    assert store._write_shifts('expired', [_shift(
        [{'user': 'alice'}], '2020-01-01T00:00:00Z', '2020-01-02T00:00:00Z',
    )])
    assert store._write_shifts('inactive', [_shift(
        [{'wait': 'invalid'}],
        '2030-01-01T00:00:00Z', '2030-01-02T00:00:00Z',
    )])
    originals = {Path(store._calendar_path(name)): Path(store._calendar_path(name)).read_bytes()
                 for name in ['expired', 'inactive']}
    now = datetime(2026, 11, 6, tzinfo=UTC)

    with pytest.raises(ValueError, match="Invalid saved UI chain 'inactive'"):
        store.prune_all(now)

    assert all(path.read_bytes() == content for path, content in originals.items())


@pytest.mark.asyncio
async def test_primary_initialization_preflights_before_creating_runtime_objects():
    from app.lifespan import create_main_objects

    app = Mock()
    with patch('app.lifespan.get_config'), \
            patch('app.lifespan.ui_chains_store.validate_persisted_steps', side_effect=ValueError('unsupported')), \
            patch('app.lifespan.generate_route') as generate_route, \
            patch('app.lifespan.get_application') as get_application, \
            pytest.raises(ValueError, match='unsupported'):
        await create_main_objects(app)

    generate_route.assert_not_called()
    get_application.assert_not_called()
