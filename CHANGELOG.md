# Changelog

## v4.0.0 (unreleased)

### Upgrade instructions
- Move `messenger.address` to `MESSENGER_ADDRESS` for Mattermost and `messenger.impulse_address` to `IMPULSE_ADDRESS` for Mattermost, Telegram and Pachca. Remove both keys from `impulse.yml`. Run `python -m main --check` with the new image and environment.
- Stop all 3.x instances before starting 4.0.0. For rollback, restore the previous image with its matching YAML and environment. See the [migration and rollback procedure](docs/content/concepts/check.md#migrate-existing-addresses) ([#699](https://github.com/eslupmi/impulse/issues/699)).

## v3.9.0

### Features
- A single alert inside an incident can be [frozen](https://impulse.bot/docs/v3.9.0/concepts/freeze/#alert-freeze) from the UI and API ([#737](https://github.com/eslupmi/impulse/issues/737))
- An active maintenance window can be [ended early](https://impulse.bot/docs/v3.9.0/concepts/maintenance/#ending-a-period-early) with the **End now** button on its notification ([#729](https://github.com/eslupmi/impulse/issues/729))
- Incidents keep a `history` of status changes, assignments, freezes, tasks and escalation results, available in the API ([#635](https://github.com/eslupmi/impulse/issues/635))
- Incidents can be filtered by the built-in hidden columns `_uniq_id` and `_status`, e.g. `_status="firing"` ([#621](https://github.com/eslupmi/impulse/issues/621))
- **⭐ Enterprise:** Escalation chain steps can have a [condition](https://impulse.bot/docs/v3.9.0/config_file/#stepif), e.g. `if: severity = "critical"`: the step runs only for incidents whose labels match it

### Tasks
- Added `POST /api/incidents/{uniq_id}/` [endpoints](https://impulse.bot/docs/v3.9.0/concepts/api/) to freeze, unfreeze, assign, unassign and create tasks; the old endpoints are deprecated and will be removed in `v4.0.0` ([#614](https://github.com/eslupmi/impulse/issues/614))
- `--downgrade` now requires `VERSION` ([#685](https://github.com/eslupmi/impulse/issues/685))
- Environment variable validation errors are logged in JSON at startup ([#715](https://github.com/eslupmi/impulse/issues/715))
- Expired UI sessions are deleted ([#616](https://github.com/eslupmi/impulse/issues/616))
- UI shows an error, and the log explains the reason, when a user who is not in `messenger.users` tries to log in ([#704](https://github.com/eslupmi/impulse/issues/704))
- UI loads new JS and CSS after an IMPulse update without a manual refresh ([#615](https://github.com/eslupmi/impulse/issues/615))
- UI replaces the active maintenance popup with a [notification](https://impulse.bot/docs/v3.9.0/concepts/ui/#notifications) panel ([#728](https://github.com/eslupmi/impulse/issues/728))
- UI keeps the filters empty after a reload or in a shared link instead of applying the default ones again ([#655](https://github.com/eslupmi/impulse/issues/655))
- UI expands an incident on a click on its row, the expand button is removed ([#630](https://github.com/eslupmi/impulse/issues/630))
- UI shows the filter **+/-** icons only on hover over a cell value ([#659](https://github.com/eslupmi/impulse/issues/659))
- UI splits the incident status indicator by alerts (up to five segments) instead of showing an alert counter ([#631](https://github.com/eslupmi/impulse/issues/631))
- UI keeps the filter close buttons in place, so several filters can be closed without moving the mouse ([#634](https://github.com/eslupmi/impulse/issues/634))
- UI recalculates the number of incidents per page when the browser window is resized ([#742](https://github.com/eslupmi/impulse/issues/742))
- UI outlines the filter input and table edges, and hides the page switcher when there is only one page ([#740](https://github.com/eslupmi/impulse/issues/740))
- **⭐ Enterprise:** Every instance sends an anonymized [usage report](https://impulse.bot/docs/v3.9.0/editions/#usage-reports) to the license server at startup and then once a day

### Bugs
- The escalation chain resumes after maintenance ends, a firing incident is no longer left without notifications ([#791](https://github.com/eslupmi/impulse/issues/791))
- A deleted messenger message no longer breaks startup and status updates of the incident ([#733](https://github.com/eslupmi/impulse/issues/733))
- `/ws` rejects connections from other origins; the unused `CORS_ALLOWED_ORIGINS` variable is removed ([#667](https://github.com/eslupmi/impulse/issues/667))
- `--downgrade v3.6.0` no longer fails on maintenance windows after incidents are already downgraded ([#694](https://github.com/eslupmi/impulse/issues/694))
- A frozen incident shows the full name of the assignee from the messenger instead of the `impulse.yml` key ([#717](https://github.com/eslupmi/impulse/issues/717))
- UI Chains allows saving repeating shifts that do not overlap in any order ([#793](https://github.com/eslupmi/impulse/issues/793))
- UI Chains calendar shows shift repeats for any period, without the limit of 52 repeats ([#788](https://github.com/eslupmi/impulse/issues/788))
- UI no longer lags while editing a shift in UI Chains ([#804](https://github.com/eslupmi/impulse/issues/804))

## v3.8.1

### Bugs
- Closing or deleting an old incident no longer evicts the active incident with the same groupLabels, which caused duplicate incidents ([#638](https://github.com/eslupmi/impulse/issues/638))
- Repeated firing alerts no longer duplicate pending chain steps ([#668](https://github.com/eslupmi/impulse/issues/668))
- `POST /task` returns `502` instead of `200` when task creation fails ([#670](https://github.com/eslupmi/impulse/issues/670))
- Frozen incidents can no longer be assigned or get tasks ([#672](https://github.com/eslupmi/impulse/issues/672))
- [_Telegram_] Freeze actions are no longer available on incidents frozen by inhibition ([#673](https://github.com/eslupmi/impulse/issues/673))
- `--downgrade` works for releases without their own incident schema, e.g. `--downgrade v3.8.0` ([#689](https://github.com/eslupmi/impulse/issues/689))
- UI shows the correct `Frozen until` time ([#706](https://github.com/eslupmi/impulse/issues/706))

## v3.8.0

### Features
- Added [S3](https://impulse.bot/docs/v3.8.0/concepts/storage/#s3) support

### Tasks
- Extracted messenger code into separate [impulse-messengers](https://github.com/eslupmi/impulse-messengers) libraries
- Restored the missing [incident.notifications.unfreeze](https://impulse.bot/docs/v3.8.0/config_file/#incidentnotificationsunfreeze) option
- Removed automatic formatting of UI filters
- Python `3.12` is now the only supported version
- More detailed startup error logs

### Bugs
- Fixed a maintenance bug that showed an `owner_id is required` error
- Fixed [incorrect](https://github.com/eslupmi/impulse/issues/585) matcher behaviour in inhibit rules
- Fixed a [bug](https://github.com/eslupmi/impulse/issues/600) that prevented users not listed in `impulse.yml` from taking incidents
- Fixed a [bug](https://github.com/eslupmi/impulse/issues/644) where the UI stayed unavailable after adding `ui:` and reloading
- Fixed a [bug](https://github.com/eslupmi/impulse/issues/640) that hid incidents without a label when using a `!~` filter
- Fixed a [bug](https://github.com/eslupmi/impulse/issues/642) that caused an alert processing error when the optional `incident.timeouts` block is missing
- Fixed a [bug](https://github.com/eslupmi/impulse/issues/643) where the chain user was not notified when an incident returned to `firing` after being `resolved` and unassigned

## v3.7.1

### Changes
- Fix `--check` to exit after validating the configuration

## v3.7.0

### Changes
- Added templates for all [thread messages](https://impulse.bot/docs/v3.7.0/concepts/templates/#thread-messages)
- Added instance names to [new_firing](https://impulse.bot/docs/v3.7.0/config_file/#incidentnotificationsnew_firing) and [partial_resolved](https://impulse.bot/docs/v3.7.0/config_file/#incidentnotificationspartial_resolved) notifications
- Updated [assignment](https://impulse.bot/docs/v3.7.0/concepts/templates/#incident_notifications_assignment) template to show who assigned the incident
- Added [owner](https://impulse.bot/docs/v3.7.0/concepts/maintenance) field for maintenance windows
- Added `--downgrade` [option](https://impulse.bot/docs/v3.7.0/versioning/#downgrade-process) to roll back to the previous minor version
- Added [API](https://impulse.bot/docs/v3.7.0/concepts/api/) support
- Added support for standard `HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY` [environment variables](https://impulse.bot/docs/v3.7.0/envs/)
- Added support for `wait` as the first step of any chain
- **Archive** button state is now stored in the browser
- Switched logs and incident file names to `uniq_id` instead of `uuid`
- Deprecated special variable `incidents` in [body templates](https://impulse.bot/docs/v3.7.0/concepts/templates/#incident-messages), use `parents` / `childs` instead
- Removed **NotDefined** thread messages for chain objects not defined in the config; a WARNING log is emitted instead

## v3.6.3

### Changes
- Clean up orphaned parent/child incidents on startup and reload
- [_Telegram_] Fix links format in templates

## v3.6.2

### Changes
- Added webhook step to UI chains

## v3.6.1

### Changes
- Fix maintenance moving
- Fix style problems
- Fix links style problems

## v3.6.0

### Changes
- UI update
- Filters became editable
- Added browser timezone for UI Chains and Maintenance
- Added search for "assign to" field
- Current user on top of "assign to" field
- Removed "update: freeze" messages
- First day of week in calendars based on `general.week_start`
- Fix bug in reload

## v3.5.1

### Changes
- [_Mattermost_] Added workaround for links rendering bug on mobile

## v3.5.0

### Changes
- Added support for messenger [authentication](https://impulse.bot/docs/v3.5.0/guides/authentication/)
- Added standard incident action buttons to the UI
- Added support for [UI chains](https://impulse.bot/docs/v3.5.0/config_file/#ui-chains)
- Added the `/-/reload` endpoint for configuration reload
- [_Mattermost_] Updated header and body templates
- Removed buttons for closed incidents
- Fixed bugs

## v3.4.1

### Changes
- [_Slack_, _Mattermost_] Fixed assignment notification [bug](https://github.com/eslupmi/impulse/issues/428)

## v3.4.0

### Changes
- [Inhibition](https://impulse.bot/docs/v3.4.0/concepts/inhibition/) mechanism to suppress child Incidents
- [_Slack_, _Mattermost_] Added [support](https://impulse.bot/docs/v3.4.0/config_file/#messengergroups) for custom user groups

    ```bash
    # For Slack add `usergroups:read` permission
    ```

- [_Slack_, _Mattermost_] [Freeze](https://impulse.bot/docs/v3.4.0/concepts/buttons/#freeze) prefer User's timezone instead of [general](https://impulse.bot/docs/v3.4.0/config_file/#generaltimezone)
- [_Telegram_] Using new [colored buttons](https://t.me/telegram/427) feature for **Take It** button
- Added **Filter Out** button to UI
- Switch to **JSON** logs
- Added Jira task link to UI
- Moved Helm to [new repo](https://github.com/eslupmi-community/helm-charts) in community organization

    ```bash
    # Switch to community repo with commands:
    helm repo remove impulse
    helm repo add impulse https://eslupmi-community.github.io/helm-charts
    ```
- Fixed concurrent execution of multiple chain steps

## v3.3.0

### Changes
- Implemented [Freeze](https://impulse.bot/docs/v3.3.0/buttons/#freeze) mechanism ([silence](https://prometheus.io/docs/alerting/latest/alertmanager/#silences) analog)
- Added Prometheus [metrics](https://impulse.bot/docs/v3.3.0/api/#http-metrics-get)
- Removed log formatting
- Added [status_update](https://impulse.bot/docs/v3.3.0/config_file/#incidentnotificationsstatus_update) option
- Enabled "[some alerts resolved](https://impulse.bot/docs/v3.3.0/config_file/#incidentnotificationspartial_resolved)" notifications by default
- Removed [header](https://impulse.bot/docs/v3.3.0/concepts/incident/#__tabbed_1_3) from all Telegram thread messages

## v3.2.0

### Changes
- Added Jira support ([docs](https://impulse.bot/docs/v3.2.0/task_management/))
- Added historical data support ([docs](https://impulse.bot/docs/v3.2.0/config_file/#incidenttimeoutsclosed))
- Added support for `standby` IMPulse server ([docs](https://impulse.bot/docs/v3.2.0/ha/#two-instances))
- Fixed issue with extra logs in STDERR
- Fixed message header formatting ([issue](https://github.com/eslupmi/impulse/issues/335))
- Display "(empty)" instead of "-" in UI for users with empty names
- Removed Python 3.9 support

## v3.1.0

### Changes
- Added JSON support for webhooks ([docs](https://impulse.bot/docs/v3.1.0/config_file/#webhooksjson))
- Added Grafana as an alert source ([docs](https://impulse.bot/docs/v3.1.0/grafana/))
- IMPulse continue work on full (read-only) filesystem ([docs](https://impulse.bot/docs/v3.1.0/ha/))
- Switch to slim python docker image

### Thanks
- https://github.com/zorek187 for implementing read-only filesystem support

## v3.0.1

### Changes
- Fixed bug in scheduled chains

## v3.0.0

### Upgrade instructions
- Rename `application` with `messenger` in **impulse.yml**
- Check your configuration using `python -m main --check` before restart
- To use the **reload** functionality ([docs](https://impulse.bot/docs/v3.0.0/check/)), you need to change the startup command to `python -m main` for non-containerized installation
- Move `incident.alerts_firing_notifications` to `incident.notifications.new_firing` option in **impulse.yml**
- Move `incident.alerts_resolved_notifications` to `incident.notifications.partial_resolved` option in **impulse.yml**
- Rename `last_state` to `payload` in [ui.columns[].value](https://impulse.bot/docs/v3.0.0/config_file/#uicolumnsvalue) if you use it

### Changes
- Added config validation and `--check` option support ([docs](https://impulse.bot/docs/v3.0.0/check/))
- Added reloading configuration support using `HUP` signal
- Added Helm chart ([Artifactory Hub](https://artifacthub.io/packages/helm/impulse/impulse))
- `last_state` incident field renamed to `payload`
- `incident.notifications.new_firing` set to `True` by default
- Removed `experimental` features
- Added URL prefix support (`HTTP_PREFIX` [environment variable](https://impulse.bot/docs/v3.0.0/envs/))
- Experimental features removed
- Moved `incident.alerts_firing_notifications` to `incident.notifications.new_firing` option in **impulse.yml**
- Moved `incident.alerts_resolved_notifications` to `incident.notifications.partial_resolved` option in **impulse.yml**
- Renamed `last_state` field to `payload` in incident files
- Documentation now defaults to stable version instead of latest
- Updated documentation

### Thanks
- https://github.com/zorek187 for Helm chart realisation

## v2.8.0

### Changes
- Interface updated. Added incident details. Improved font readability
- Added assigned user's full name ([example](https://github.com/eslupmi/impulse/blob/183e75974167b403c3f46049a5e11ac35253b24b/examples/impulse.slack.advanced.yml#L92))
- Added notifications in thread about user assignment ([docs](https://impulse.bot/docs/v2.8.0/config_file/#incidentnotificationsassignment))
- Fixed template bugs

## v2.7.0

### Changes
- Added online / offline status indicator in the UI
- Added `application.type: none` support for running IMPulse without messenger integration ([docs](https://impulse.bot/docs/v2.7.0/config_file/#applicationtype))
- Removed update check functionality

## v2.6.0

### Changes
- [UI](https://impulse.bot/docs/v2.6.0/ui/) with multi-column sorting and value-based [highlighting](https://impulse.bot/docs/v2.6.0/config_file/#uicolors)
- Switched to `asyncio` for asynchronous processing
- Updated documentation and added table of contents

## v2.5.3

### Changes
- Refactor matcher logic to simplify condition checks and avoid applying regex to `None`

## v2.5.2

### Changes
- Fixed issue with parsing HTML description in Google Calendar events

## v2.5.1

### Changes
- Fixed incorrect warning about chain `None`
- Fixed a bug related to scheduled chains

## v2.5.0

### Changes
- Support for nested chains
- Documentation updated

## v2.4.0

### Changes
- Added Google Calendar support ([docs](https://impulse.bot/docs/v2.4.0/google/))
- Updated logic for **Take It** / **Release** button ([docs](https://impulse.bot/docs/v2.4.0/howto/#buttons))
- Added logging for button events
- [Telegram] Fixed incident link

## v2.3.1

### Changes
- [Telegram] Disabled **update available** functionality

## v2.3.0

### Changes
- Added [Telegram](https://telegram.org) support

## v2.2.0

### Changes
- Documentation moved to this repository

## v2.1.0

### Changes
- Added support for scheduled chains ([docs](https://impulse.bot/docs/stable/config_file/#schedule-chain))

## v2.0.0

### Upgrade instructions
- Modify `application.users`. Define users by their IDs instead of names ([docs](https://impulse.bot/docs/stable/config_file/#users))
- Add `application.channels` and define channels explicitly ([docs](https://impulse.bot/docs/stable/config_file/#channels))
- Replace Docker image `ghcr.io/ditsi/impulse` with `ghcr.io/eslupmi/impulse`
- Move `timeouts` under `incident` ([docs](https://impulse.bot/docs/stable/config_file/#all-options))
- [Mattermost] Rename `application.url` to `application.address` ([docs](https://impulse.bot/docs/stable/config_file/#all-options))
- [Mattermost] Move `url` under `application` and rename it to `impulse_address` ([docs](https://impulse.bot/docs/stable/config_file/#all-options))

### Changes
- Replaced **Chain** button with **Take It** / **Release**
- New behavior. The **Release** button restarts the chain from scratch
- Added `assigned to` field in templates with the user currently working on the incident
- Users and channels now defined by IDs only
- New **Channel** button state indicator
- Updated configuration file format

## v1.5.0

### Changes
- Added webhook timeout handling
- Fixed all known bugs

## v1.4.0

### Changes
- Major notifications format update
- Added notifications for new `firing` and some `resolved` alerts in existing incidents
- Added documentation links in notification messages
- Python 3.9 support
- Minor bug fixes

## v1.3.1

### Changes
- Fixed **update available** notification

## v1.3.0

### Changes
- Added support for private channels
- Switched [status_icons](https://github.com/eslupmi/impulse/blob/develop/templates/slack_status_icons.j2) to use `incident.status` instead of `payload.status`
- Use specific Slack workspace in incident links

## v1.2.0

### Changes
- Enabled use of incident object attributes in templates and webhooks
- Template refactoring
- Added runbook link to message templates
- Fixed user notifications for undefined users

## v1.1.0

### Changes
- Added webhook notifications to instant messengers
- Major refactoring
- Switched to WSGI for running the app
- Fixed `user` and `user_group` notifications for non-existent and undefined users
- Logging improvements

## v1.0.4

### Changes
- [Mattermost] Fixed @mention formatting

## v1.0.3

### Changes
- [Mattermost] Increased pagination limit for API requests

## v1.0.2

### Changes
- [Mattermost] Increased API limit from 60 to 1000 for `/api/v4/teams/<team_id>/channels`

## v1.0.1

### Changes
- [Slack] Increased API limit from 100 to 1000 for `api/conversations.list`

## v1.0.0

### Upgrade instructions
- Remove the `check_updates` option from **impulse.yml**
- Remove `application.message_template`, use `application.template_files` instead
- Rename `webhook.user` to `webhook.auth`

### Changes
- New incident message structure with `status_icons`, `header`, and `body`
- Added template files for incident message components
- Updated **impulse.yml** format
- [Mattermost] Fixed update payload
- Introduced new notification format
- [Mattermost] Fixed button state
- [Mattermost] Updated button payload
- Fixed `user_group` notifications

## v0.6.0

### Changes
- Added release notes to the **update available** message
- [Mattermost] Fixed update message functionality
- [Mattermost] Fixed user notification for users without a first name
- [Mattermost] Fixed bug where a declared user did not exist in the messenger

## v0.5.0

### Changes
- [Mattermost] Replaced button icons
- [Mattermost] Config now uses the displayed team name
- [Mattermost] Fixed error in **user not found** logic for `user_groups`
- [Mattermost] Fixed case-sensitivity issue with the team name in incident links
- Made the `user` field optional for Webhook
