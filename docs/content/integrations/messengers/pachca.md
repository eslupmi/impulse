# Pachca

!!! warning "Limitations"
    See [Messenger Comparison](../../concepts/messengers.md) and [Pachca specifics](#pachca-specifics)

## Create a bot

1. In Pachca go to **Integrations** > **Bots** and create a bot:
    - set the name to "IMPulse"
    - optionally set [our logo](https://github.com/eslupmi/site/blob/main/static/logo.png?raw=true) as the avatar

2. On the **API** tab issue a token with the scopes:
    - `messages:create`, `messages:update`, `threads:create` - incident messages, buttons and thread notifications
    - `users:read` - user names, nicknames and timezones
    - `group_tags:read` - [groups](../../config_file.md#messengergroups)
    - `bot_self:webhook:write` - IMPulse registers its webhook on startup

    Use the token as the `PACHCA_BOT_TOKEN`[↰](../../envs.md) environment variable (see [step 4 here](../../installation.md#4-configure-impulse)).

    !!! note
        Without the `bot_self:webhook:write` scope IMPulse fails to start.

3. On the **Outgoing webhook** tab:
    - enable the **Button clicks** event
    - copy the **Signing secret** and use it as the `PACHCA_SIGNING_SECRET`[↰](../../envs.md) environment variable

    You don't need to enter the webhook URL: on startup IMPulse registers `<messenger.impulse_address>/app` itself, so [messenger.impulse_address](../../config_file.md#messengerimpulse_address) must be reachable from Pachca. Include `HTTP_PREFIX`[↰](../../envs.md) in it if set. Button clicks are accepted only with a valid signature and not older than 60 seconds, so keep the IMPulse server clock in sync.

## Authentication

Users log in to the IMPulse UI with their Pachca account. Only users listed in [messenger.users](../../config_file.md#messengerusers) are allowed in.

1. Use [https://&lt;impulse_domain&gt;/auth/callback](https://<impulse_domain>/auth/callback) as ENV `AUTH_REDIRECT_URL`[↰](../../envs.md). Include `HTTP_PREFIX`[↰](../../envs.md) if set
2. Open the IMPulse bot in **Integrations** > **Bots**, the **OAuth** tab:
    - enable OAuth and select the server application type (with a client secret)
    - add the same URL as in `AUTH_REDIRECT_URL`[↰](../../envs.md) as the redirect URL
    - in the bot's requested access settings select at least one permission (OAuth requires one; IMPulse needs none of them)
    - use "Client ID" as ENV `AUTH_CLIENT_ID`[↰](../../envs.md)
    - use "Client Secret" as ENV `AUTH_CLIENT_SECRET`[↰](../../envs.md)
3. By default only workspace administrators may authorize bots in Pachca. To let other users log in, allow all employees to create personal tokens in the workspace settings. Guests can't log in. See [OAuth setup](https://dev.pachca.com/guides/oauth/setup) and [consent restrictions](https://dev.pachca.com/guides/oauth/consent)

## Configure channels

1. Add the IMPulse bot to every chat listed in [messenger.channels](../../config_file.md#messengerchannels)

2. Users listed in `messenger.admin_users`[↰](../../config_file.md#messengeradmin_users) **must** be members of all chats defined in `route`[↰](../../config_file.md#route).

3. Users mentioned in `messenger.chains`[↰](../../config_file.md#messengerchains) should be added to their respective chats.

4. We recommend muting incident chats for everyone except mentions to reduce noise.

## Pachca specifics

- **Threads.** The incident message is posted to the chat; escalation notifications and status updates go to its thread.
- **Buttons.** **Take It** / **Release**, **Freeze** (with the period menu) / **Unfreeze** and 📌 (create a [task](../task_management/jira.md)) are message buttons. After a click IMPulse updates the incident message.
- **Users** are mentioned as `@nickname`. Users' timezones are used for the [Freeze](../../concepts/incident.md#freeze) delay.
- **Groups** are Pachca group tags, mentioned as `@<tag name>`. Use tag names without spaces: Pachca reads a mention only up to the first space, so a tag named `db team` is not mentioned, and if a tag named `db` exists, that tag and its members are notified instead.
- **Profile links.** Pachca documents no URL for a user's profile, so on the [Maintenance](../../concepts/maintenance.md) page the owner's name is shown as plain text, not as a link.
- **Rate limits.** IMPulse sends no more than 4 requests per second to Pachca. Pachca also limits messages per chat per day, see [API limits](https://dev.pachca.com/api/limits).

## Get channel ID

Open the chat in the Pachca web app. The chat ID is the number in the address: `https://app.pachca.com/chats/<chat_id>`.

## Get group ID

```bash
PACHCA_BOT_TOKEN="<your_pachca_bot_token>"
curl -s -H "Authorization: Bearer $PACHCA_BOT_TOKEN" "https://api.pachca.com/api/shared/v1/group_tags" | jq '.data[] | {id, name}'
```

## Get user ID

```bash
PACHCA_BOT_TOKEN="<your_pachca_bot_token>"
curl -s -H "Authorization: Bearer $PACHCA_BOT_TOKEN" "https://api.pachca.com/api/shared/v1/users?query=<name_or_email>" | jq '.data[] | {id, nickname, email}'
```

## Example

=== "impulse.yml"

    ```yaml
    messenger:
      type: pachca
      impulse_address: https://<impulse_domain>
      admin_users: ["Dmitry"]
      channels:
        incidents_default: {id: 334}
      users:
        Dmitry: {id: 12}
      groups:
        devops: {id: 9111}
    ```

=== ".env"

    ```sh
    PACHCA_BOT_TOKEN=<bot_token>
    PACHCA_SIGNING_SECRET=<outgoing_webhook_signing_secret>

    # Optional, for UI login:
    AUTH_CLIENT_ID=<oauth_client_id>
    AUTH_CLIENT_SECRET=<oauth_client_secret>
    AUTH_REDIRECT_URL=https://<impulse_domain>/auth/callback
    ```
