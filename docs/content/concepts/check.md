# Check and reload

Run `python -m main --check` with the same environment and `CONFIG_PATH` as the service. It checks the YAML schema and local references. It does not verify that a remote account exists or that the bot can reach it.

Replace `impulse.yml` on every instance, then use either command on the primary. Add `HTTP_PREFIX` before `/-/reload` when configured.

```sh
curl --fail -X POST http://localhost:5000/-/reload
kill -HUP "$IMPULSE_PID"
```

Both commands use the same serialized reload. IMPulse prepares the new configuration before switching traffic. Invalid YAML, broken references, recursive chains, invalid matchers and attempts to switch providers leave the previous configuration running. HTTP returns `400` and the log explains the rejection. Standby instances reject HTTP reload with `503` and ignore SIGHUP. A standby reads the latest file before taking over. Keep the same environment and file across [HA instances](ha.md).

A `200` means local settings are active. Open incidents and queued steps keep their state. New profiles appear as unresolved until the messenger responds. Missing users, rate limits and unavailable APIs produce warnings. Failed lookups retry after five minutes and existing profile data stays available. Normal profile refresh runs every twelve hours.

## What changes when

| Location | Settings | Effective |
| --- | --- | --- |
| [Environment](../envs.md) | Listener, HTTP prefix and proxies, paths, storage and HA credentials, logging, OAuth and cookies, messenger endpoints and secrets, Jira credentials, Google credentials and sync limits, development overrides | Restart |
| YAML `messenger.type` | Provider selection and callback registration | Restart |
| YAML `general` | `timezone`, `workday_start`, `week_start` | Next freeze calculation |
| YAML `incident.timeouts` | `firing`, `unknown`, `resolved`, `closed` | Next timer scheduled |
| YAML `incident.notifications` | `assignment`, `new_firing`, `partial_resolved`, `status_update`, `freeze`, `unfreeze` | Next notification decision |
| YAML `messenger` | `users.*.id`, `admin_users`, `user_groups.*.users`, `groups.*.id`, `channels.*.id`, optional `team` | Local names, permissions, groups and destinations on reload. Remote profiles refresh in the background |
| YAML `messenger.template_files` | `body`, `header`, `status_icons` | Next message rendered |
| YAML `messenger.chains` | `user`, `user_group`, `group`, `wait`, `webhook`, `chain` and edition-specific `if`. Schedule `timezone`, `schedule[].matcher` (`start_day_expr`, `start_day_values`, `start_time`, `duration`), `steps`. Cloud `provider`, `calendar_id`, `default_steps` and UI chain declarations | Next chain selection. Calendar sync runs in the background. UI shifts remain in storage |
| YAML `route` | `channel`, `chain`, `matchers`, nested `routes` | Next routing decision |
| YAML `inhibit_rules` | `source_matchers`, `target_matchers`, `equal` | Rebuild the index of active incidents on rule changes. Apply rules on subsequent events |
| YAML `webhooks` | `url`, `data` or `json`, `auth` | Next webhook invocation |
| YAML `task_management` | `type`, `project_key`, `template_files.summary`, `template_files.description` | Next task request with configured Jira credentials |
| YAML `ui` | `columns` (`name`, `header`, `value`, `type`, `visible`, `url`, `format`), `colors`, `filters`, `sorting` and custom `order` | Next UI configuration request. Refresh open browser tabs |

## Migrate existing addresses

**IMPulse 4.0.0 reads both URLs exclusively from the environment.** It rejects either YAML key, even if the value is empty or matches the environment. The upgrade requires a restart. In [HA](ha.md), plan for downtime because you cannot run 3.x and 4.0.0 together.

| Remove from `impulse.yml` | Set in the environment | Required for |
| --- | --- | --- |
| `messenger.address` | `MESSENGER_ADDRESS` | Mattermost |
| `messenger.impulse_address` | `IMPULSE_ADDRESS` | Mattermost, Telegram and Pachca |

Slack and `none` require neither variable. Include `HTTP_PREFIX` in `IMPULSE_ADDRESS` if configured. Omit the final `/app` that IMPulse appends. Telegram requires HTTPS.

For example, a Mattermost deployment behind the `/alerts` prefix uses these settings.

```sh
MESSENGER_ADDRESS=https://chat.example.org
HTTP_PREFIX=/alerts
IMPULSE_ADDRESS=https://example.org/alerts
```

### Upgrade

1. Save the current image tag, `impulse.yml` and environment together for rollback.
2. Prepare a separate 4.0.0 configuration. Move the URLs as shown above and remove both YAML keys. Run `python -m main --check` with the 4.0.0 image, new environment and `CONFIG_PATH` pointing to the new file's directory.
3. Stop the old instances, including all standbys, before starting any 4.0.0 instance. Start each instance with the new image, YAML and environment.
4. Check that `/livez` returns `200` on every instance. Route traffic only to the primary returning `200` on `/readyz`. Standbys return `503` on `/readyz`. Prepend `HTTP_PREFIX` to both paths if configured.

### Rollback

Stop all 4.0.0 instances. Use the 4.0.0 image and configuration to [downgrade stored incident files](../versioning.md#downgrade-process) if required. Restore **the previous image together with its saved YAML and environment** on every instance. The older image requires the URLs in YAML. Run `python -m main --check` with the restored version before restarting and repeat the health checks.
