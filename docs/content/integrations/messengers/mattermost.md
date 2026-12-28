# Mattermost

Set [`MESSENGER_ADDRESS` and `IMPULSE_ADDRESS`](../../envs.md) before starting IMPulse.

```sh
MESSENGER_ADDRESS=https://chat.example.org
IMPULSE_ADDRESS=https://alerts.example.org
```

## Authentication

1. Use [https://&lt;impulse_domain&gt;/auth/callback](https://<impulse_domain>/auth/callback) as ENV `AUTH_REDIRECT_URL`[↰](../../envs.md)
2. Go to **menu (3×3 dots)** > **System Console** > **Integrations** > **OAuth 2.0 Applications**, click **Add OAuth 2.0 Application**:
    - set parameters:
        - set "Is Trusted" to **No**
        - set "Is Public Client" to **No**
        - set "Display Name" to **IMPulse OAuth**
        - set "Description" to **-**
        - set "Homepage" to the same as [`IMPULSE_ADDRESS`](../../envs.md)
        - set "Callback URLs" same as `AUTH_REDIRECT_URL`[↰](../../envs.md)
    - press **Save**
    - use "Client ID" as ENV `AUTH_CLIENT_ID`[↰](../../envs.md)
    - use "Client Secret" as ENV `AUTH_CLIENT_SECRET`[↰](../../envs.md)
    - press **Done**

## Create a bot

1. Go to **menu (3×3 dots)** > **System Console** > **Integrations** > **Bot Accounts**:
    - set **Enable Bot Account Creation** to `True` and press **Save**

2. Go to **menu (3×3 dots)** > **Integarations** > **Bot Accounts**:
    - click **Add Bot Account**
    - set **Username** to "impulse"
    - optionally set [our logo](https://github.com/eslupmi/site/blob/develop/static/logo.png?raw=true) as the **Bot Icon**
    - set **Display Name** to "IMPulse"
    - set **Role** to "System Admin"
    - click **Create Bot Account**
    - copy the "Token" and use it as the `MATTERMOST_ACCESS_TOKEN`[↰](../../envs.md) environment variable (see [step 2.3 here](../../installation.md#4-configure-impulse))
    - click **Done**

## Configure the bot

1. Go to **menu (3×3 dots)** > **System Console** > **User Management** > **Teams**:
    - press on your Team
    - press the button **Add Members**
    - type "impulse" in search, select it and press the button **Add**
    - press the button **Save**

## Configure channels

1. To use IMPulse bot in private channels you **must** add it manually. Run this command in all necessary private channels:

    ```
    /invite @impulse
    ```

2. Users listed in `messenger.admin_users`[↰](../../config_file.md#messengeradmin_users) **must** be present in all channels defined in `route`[↰](../../config_file.md#route).

3. Users mentioned in `messenger.chains`[↰](../../config_file.md#messengerchains) should be added to their respective channels.
    
4. We recommend configuring IMPulse channels for all `messenger.users`[↰](../../config_file.md#messengerusers) as follows:
    - select the channel in main list and press on it
    - click the **View Info** icon (i) in the top right, click **Notifications Preferences**
    - in the "Notify me about..." choose "Mentions, direct messages, and keywords only"
    - click **Save**.

## Get group ID

```bash
MATTERMOST_URL="<your_mattermost_address>"
MATTERMOST_ACCESS_TOKEN="<your_mattermost_bot_token>"
curl -s -H "Authorization: Bearer $MATTERMOST_ACCESS_TOKEN" "$MATTERMOST_URL/api/v4/groups"
```

## Get user ID

=== "System Console"
    [Instruction](https://docs.mattermost.com/administration-guide/configure/user-management-configuration-settings.html#identify-a-user-s-id)

=== "curl"

    ```bash
    MATTERMOST_URL="<your_mattermost_address>"
    MATTERMOST_ACCESS_TOKEN="<your_mattermost_bot_token>"
    curl -s -H "Authorization: Bearer $MATTERMOST_ACCESS_TOKEN" "$MATTERMOST_URL/api/v4/users/username/<username_without_@>" | jq .id
    ```
