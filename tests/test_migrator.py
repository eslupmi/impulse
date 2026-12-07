import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import yaml
from icalendar import Calendar

from app.cli import downgrade, parse_arguments
from app.config.config import UnifiedConfig
from app.incident.incident import Incident
from app.migrator import MaintenanceMigrator, resolve_downgrade_targets


def test_incident_and_maintenance_keep_independent_schema_versions():
    assert UnifiedConfig(Mock()).INCIDENT_ACTUAL_VERSION == 'v3.7.0'
    assert MaintenanceMigrator.ACTUAL_VERSION == 'v3.8.0'


@pytest.mark.parametrize(
    'release, expected',
    [
        ('v3.6.0', ('v3.6.0', 'v3.7.0')),
        ('v3.6.3', ('v3.6.0', 'v3.7.0')),
        ('v3.7.0', ('v3.7.0', 'v3.7.0')),
        ('v3.7.3', ('v3.7.0', 'v3.7.0')),
        ('v3.8.0', ('v3.7.0', 'v3.8.0')),
        ('v3.8.3', ('v3.7.0', 'v3.8.0')),
        ('v3.9.0', ('v3.7.0', 'v3.8.0')),
        ('v3.10.0', ('v3.7.0', 'v3.8.0')),
    ],
)
def test_downgrade_targets(release, expected):
    assert resolve_downgrade_targets(release) == expected


@pytest.mark.parametrize(
    'release, message',
    [
        ('v3.5.1', 'below supported floor'),
        ('v3.5.2', 'below supported floor'),
        ('v4.0.0', 'No schema version for release'),
        ('v03.7.0', 'Unknown version'),
        ('not-a-version', 'Unknown version'),
        ('', 'Unknown version'),
    ],
)
def test_rejects_unsupported_downgrade_release(release, message):
    with pytest.raises(ValueError, match=message):
        resolve_downgrade_targets(release)


def test_downgrade_requires_version(monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['main', '--downgrade'])
    with pytest.raises(SystemExit) as exc_info:
        parse_arguments()
    assert exc_info.value.code == 2


def test_downgrade_preflights_before_accessing_either_store(monkeypatch):
    monkeypatch.setattr(MaintenanceMigrator, 'ACTUAL_VERSION', 'invalid')
    with (
        patch('app.migrator.get_storage') as get_storage,
        patch('app.cli.get_maintenance_store') as get_maintenance_store,
        pytest.raises(SystemExit) as exc_info,
    ):
        downgrade('v3.6.0')
    assert exc_info.value.code == 1
    get_storage.assert_not_called()
    get_maintenance_store.assert_not_called()


@pytest.mark.parametrize(
    'release, incident_version, calendar_version, error',
    [
        ('v3.6.0', 'v3.6.0', 'v3.7.0', None),
        ('v3.8.1', 'v3.7.0', 'v3.8.0', None),
        ('v3.5.1', 'v3.7.0', 'v3.8.0', 'below supported floor'),
    ],
)
def test_downgrade_cli(tmp_path, release, incident_version, calendar_version, error):
    (tmp_path / 'impulse.yml').write_text('messenger:\n  type: none\n', encoding='utf-8')
    incidents = tmp_path / 'incidents'
    incidents.mkdir()
    group_labels = {'alertname': 'DowngradeTest'}
    incident_path = incidents / 'current-incident.yml'
    incident_before = yaml.safe_dump({
        'version': 'v3.7.0',
        'payload': {'groupLabels': group_labels},
        'chain_steps': [{'name': 'webhook', 'value': 'check', 'status': 'ok'}],
    }).encode('utf-8')
    incident_path.write_bytes(incident_before)

    maintenance = tmp_path / 'maintenance'
    maintenance.mkdir()
    calendar_path = maintenance / 'test-window.ics'
    calendar_before = (
        b'BEGIN:VCALENDAR\r\nVERSION:2.0\r\nX-IMPULSE-VERSION:v3.8.0\r\n'
        b'BEGIN:VEVENT\r\nUID:test-window\r\nDTSTART:20300101T000000Z\r\nDTEND:20300101T010000Z\r\n'
        b'X-MATCHER:alertname=DowngradeTest\r\nX-OWNER-ID:U123\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n'
    )
    calendar_path.write_bytes(calendar_before)

    result = subprocess.run(
        [sys.executable, '-B', '-m', 'main', '--downgrade', release],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, 'DATA_PATH': str(tmp_path), 'CONFIG_PATH': str(tmp_path), 'STORAGE_BACKEND': 'filesystem'},
        capture_output=True, text=True, timeout=30, check=False,
    )
    output = result.stdout + result.stderr
    assert result.returncode == (1 if error else 0), output
    if error:
        assert error in output

    if incident_version == 'v3.6.0':
        downgraded_path = incidents / f'{Incident.gen_uuid(group_labels)}.yml'
        assert list(incidents.iterdir()) == [downgraded_path]
        downgraded = yaml.safe_load(downgraded_path.read_bytes())
        assert downgraded['version'] == incident_version
        assert downgraded['chain'] == [{'type': 'webhook', 'identifier': 'check'}]
    else:
        assert list(incidents.iterdir()) == [incident_path]
        assert incident_path.read_bytes() == incident_before

    if calendar_version == 'v3.7.0':
        legacy_path = maintenance / 'windows.ics'
        assert list(maintenance.iterdir()) == [legacy_path]
        calendar = Calendar.from_ical(legacy_path.read_bytes())
        assert calendar['x-impulse-version'] == calendar_version
        event, = calendar.walk('VEVENT')
        assert event['uid'] == 'test-window'
        assert event['x-matcher'] == 'alertname=DowngradeTest'
        assert event['x-owner-id'] == 'U123'
    else:
        assert list(maintenance.iterdir()) == [calendar_path]
        assert calendar_path.read_bytes() == calendar_before
