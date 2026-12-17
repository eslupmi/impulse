"""Unit tests for thread template loader and Jinja context."""
import re
from types import SimpleNamespace

import pytest

from app.im import template
from app.jinja_template import JinjaTemplate


class TestThreadTemplates:
    def test_thread_templates_load_from_files(self):
        names = [
            'chain_step_user',
            'chain_step_user_group',
            'chain_step_group',
            'chain_step_webhook',
            'incident_notifications_assignment',
            'incident_notifications_status_update',
            'incident_notifications_new_firing',
            'incident_notifications_partial_resolved',
            'incident_notifications_freeze',
            'incident_notifications_unfreeze',
        ]
        for name in names:
            by_messenger = getattr(template, name)
            assert isinstance(by_messenger, dict)
            for messenger in ('slack', 'mattermost', 'telegram'):
                content = by_messenger[messenger]
                assert isinstance(content, str)
                assert content.strip()

    def test_assignment_template_uses_incident(self):
        text = JinjaTemplate(template.incident_notifications_assignment['slack']).form_notification(
            incident={'assigned_user_id': 'U1', 'assigned_user': 'bob', 'assigned_fullname': 'Bob'},
            users={},
            ui_user=None,
        )
        assert 'U1' in text
        assert 'assigned' in text
        assert ' by ' not in text

        text = JinjaTemplate(template.incident_notifications_assignment['slack']).form_notification(
            incident={'assigned_user_id': ''},
            users={},
            ui_user={'id': 'U2', 'username': 'alice'},
        )
        assert 'unassigned' in text
        assert 'by <@U2>' in text

        text = JinjaTemplate(template.incident_notifications_assignment['slack']).form_notification(
            incident={'assigned_user_id': 'U1'},
            users={},
            ui_user={'id': 'U1'},
        )
        assert ' by ' not in text

        text = JinjaTemplate(template.incident_notifications_assignment['slack']).form_notification(
            incident={'assigned_user_id': 'U1'},
            users={},
            ui_user={'id': 'U2'},
        )
        assert 'by <@U2>' in text

    def test_chain_step_user_template_uses_step_and_users(self):
        class Unit:
            exists = True
            id = 'U1'

        text = JinjaTemplate(template.chain_step_user['slack']).form_notification(
            step={'name': 'user', 'value': 'alice'},
            incident={},
            users={'alice': Unit()},
            user_groups={},
            groups={},
            webhooks={},
        )
        assert text == ':loudspeaker: user <@U1>'

    def test_mattermost_chain_step_user_mentions_without_config_key(self):
        class Unit:
            exists = True
            username = 'alice.smith'

        text = JinjaTemplate(template.chain_step_user['mattermost']).form_notification(
            step={'name': 'user', 'value': 'alice'},
            incident={},
            users={'alice': Unit()},
            user_groups={},
            groups={},
            webhooks={},
        )
        assert text == ':bell: user @alice.smith'

    @pytest.mark.parametrize('full_name,username,expected', [
        ('Alice Smith', 'alice.smith', 'Alice Smith'),
        (None, 'alice.smith', '@alice.smith'),
        (None, None, 'alice'),
    ])
    def test_telegram_chain_step_user_shows_messenger_name(self, full_name, username, expected):
        user = SimpleNamespace(exists=True, id=1, full_name=full_name, username=username, name='alice')

        text = JinjaTemplate(template.chain_step_user['telegram'], autoescape=True).form_notification(
            step={'name': 'user', 'value': 'alice'},
            incident={},
            users={'alice': user},
            user_groups={},
            groups={},
            webhooks={},
        )
        assert text == f'🔔 user <b><a href="tg://user?id=1">{expected}</a></b>'

    def test_telegram_user_group_and_admins_show_messenger_names(self):
        member = SimpleNamespace(exists=True, id=1, full_name='Alice Smith', username='alice.smith',
                                 name='alice', roles=[])
        admin = SimpleNamespace(exists=True, id=2, full_name='Bob Admin', username='bob', name='bob', roles=['admin'])

        text = JinjaTemplate(template.chain_step_user_group['telegram'], autoescape=True).form_notification(
            step={'name': 'user_group', 'value': 'ops'},
            incident={},
            users={'alice': member, 'bob': admin},
            user_groups={'ops': SimpleNamespace(users=['alice', 'ghost'])},
            groups={},
            webhooks={},
        )
        assert '<a href="tg://user?id=1">Alice Smith</a>' in text
        assert '<b>ghost</b>' in text
        assert '<a href="tg://user?id=2">Bob Admin</a>' in text
        assert '>alice<' not in text

    def test_chain_step_user_not_found_when_missing(self):
        class Admin:
            id = 'A1'
            roles = ['admin']

        text = JinjaTemplate(template.chain_step_user['slack']).form_notification(
            step={'name': 'user', 'value': 'missing'},
            incident={},
            users={'admin': Admin()},
            user_groups={},
            groups={},
            webhooks={},
        )
        assert '*missing*' in text
        assert 'NotFound' in text
        assert '<@A1>' in text

    @pytest.mark.parametrize('messenger,expected', [
        ('slack', ':loudspeaker: group <!subteam^S1>'),
        ('mattermost', ':bell: group @devops'),
        ('pachca', '🔔 group @devops'),
    ])
    def test_chain_step_group_mentions_without_config_key(self, messenger, expected):
        group = SimpleNamespace(exists=True, id='S1', name='devops')

        text = JinjaTemplate(template.chain_step_group[messenger]).form_notification(
            step={'name': 'group', 'value': 'ops_key'},
            incident={},
            users={},
            user_groups={},
            groups={'ops_key': group},
            webhooks={},
        )
        assert text == expected

    @pytest.mark.parametrize('messenger,key,admin', [
        ('slack', '*ops_key*', '<@A1>'),
        ('mattermost', '**ops_key**', '@admin'),
        ('pachca', '**ops_key**', '@admin'),
    ])
    def test_chain_step_group_not_found_keeps_config_key(self, messenger, key, admin):
        group = SimpleNamespace(exists=False, id='S1', name=None)
        admin_user = SimpleNamespace(id='A1', username='admin', roles=['admin'])

        text = JinjaTemplate(template.chain_step_group[messenger]).form_notification(
            step={'name': 'group', 'value': 'ops_key'},
            incident={},
            users={'admin': admin_user},
            user_groups={},
            groups={'ops_key': group},
            webhooks={},
        )
        assert key in text
        assert 'NotFound' in text
        assert admin in text

    def test_chain_context_matches_declared_vars(self):
        class Incident:
            def serialize(self):
                return {'uniq_id': 'inc-1'}

        class Users:
            def get(self, name):
                return None

        class Messenger:
            _users_config = {'alice': object()}
            users = Users()
            user_groups = {'ops': object()}
            groups = {'g': object()}
            webhooks = {'w': object()}
            admin_users = [object()]

        ctx = template.chain_template_context(
            Messenger(), Incident(), {'name': 'user', 'value': 'alice'},
        )
        assert set(ctx) == {'step', 'incident', 'users', 'user_groups', 'groups', 'webhooks'}
        assert 'admins' not in ctx

    def test_assignment_context_matches_declared_vars(self):
        class Incident:
            def serialize(self):
                return {'assigned_user_id': 'U1'}

        class Users:
            def get(self, name):
                return None

        class Messenger:
            _users_config = {}
            users = Users()

        ctx = template.assignment_template_context(Messenger(), Incident(), ui_user=None)
        assert set(ctx) == {'incident', 'users', 'ui_user'}

    def test_status_update_template_uses_incident_status(self):
        text = JinjaTemplate(template.incident_notifications_status_update['slack']).form_notification(
            payload={},
            previous_payload={},
            incident={'status': 'firing'},
            users={},
        )
        assert 'firing' in text

    def test_status_update_unknown_pings_admins(self):
        class Admin:
            id = 'A1'
            name = 'Admin'
            roles = ['admin']

        text = JinjaTemplate(template.incident_notifications_status_update['slack']).form_notification(
            payload={},
            previous_payload={},
            incident={'status': 'unknown'},
            users={'admin': Admin()},
        )
        assert 'unknown' in text
        assert '<@A1>' in text

    @staticmethod
    def _render_status_update(messenger, status, alerts):
        from datetime import UTC, datetime
        return JinjaTemplate(template.incident_notifications_status_update[messenger]).form_notification(
            payload={'alerts': alerts},
            previous_payload={},
            incident={'status': status, 'updated': datetime.now(UTC)},
            users={},
        )

    def test_status_update_resolved_shows_firing_duration(self):
        cases = [
            ('2026-12-01T10:00:00Z', '2026-12-01T10:00:45Z', '45s'),
            ('2026-12-01T10:00:00Z', '2026-12-01T10:12:30Z', '12m'),
            ('2026-12-01T10:00:00Z', '2026-12-01T11:00:00Z', '1h'),
            ('2026-12-01T10:00:00.123456789Z', '2026-12-01T11:23:59.987654321Z', '1h 23m'),
            ('2026-12-01T10:00:00Z', '2026-12-03T13:59:00Z', '2d 3h'),
            ('2026-12-01T10:00:00Z', '2026-12-02T10:59:00Z', '1d'),
        ]
        for messenger, close in (('slack', '*'), ('mattermost', '**'), ('telegram', '</b>')):
            for starts_at, ends_at, expected in cases:
                text = self._render_status_update(
                    messenger, 'resolved', [{'startsAt': starts_at, 'endsAt': ends_at}])
                assert text.startswith('update: ') and 'status' not in text, text
                assert text.endswith(f'resolved{close} [{expected}]'), (messenger, expected, text)

    def test_status_update_firing_duration_spans_all_alerts(self):
        alerts = [
            {'startsAt': '2026-12-01T10:05:00Z', 'endsAt': '2026-12-01T10:30:00Z'},
            {'startsAt': '2026-12-01T10:00:00Z', 'endsAt': '2026-12-01T10:12:00Z'},
        ]
        text = self._render_status_update('slack', 'resolved', alerts)
        assert text == 'update: *resolved* [30m]'

    def test_status_update_firing_duration_hidden(self):
        alerts = [{'startsAt': '2026-12-01T10:00:00Z', 'endsAt': '2026-12-01T11:00:00Z'}]
        for messenger in ('slack', 'mattermost', 'telegram'):
            for status in ('firing', 'unknown'):
                assert not re.search(r' \[\d', self._render_status_update(messenger, status, alerts))
            for broken in ([], [{'endsAt': '2026-12-01T11:00:00Z'}], [{'startsAt': '2026-12-01T10:00:00Z'}]):
                assert not re.search(r' \[\d', self._render_status_update(messenger, 'resolved', broken))

    def test_status_update_context_includes_users(self):
        class Incident:
            def serialize(self):
                return {'status': 'unknown'}

        class Users:
            def get(self, name):
                return None

        class Messenger:
            _users_config = {}
            users = Users()

        ctx = template.status_update_template_context(Messenger(), Incident(), {}, {})
        assert set(ctx) == {'payload', 'previous_payload', 'incident', 'users'}
        assert 'admins' not in ctx

    def test_related_incidents_helper(self):
        class Incidents:
            def __init__(self):
                self.uniq_ids = {'a': object(), 'b': object()}

        JinjaTemplate.set_incidents(Incidents())
        related = JinjaTemplate.related_incidents(['a', 'missing', 'b'], skip=('maintenance',))
        assert set(related) == {'a', 'b'}
        JinjaTemplate.set_incidents(None)
