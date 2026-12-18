# Slack

## Authentication

1. Use [https://&lt;impulse_domain&gt;/auth/callback](https://<impulse_domain>/auth/callback) as ENV `AUTH_REDIRECT_URL`[↰](../../envs.md)
2. Go to [Slack Apps](https://api.slack.com/apps), select the IMPulse app ([create it](#create-a-bot) first)
3. In the **Basic Information** section:
    - use "Client ID" as ENV `AUTH_CLIENT_ID`[↰](../../envs.md)
    - use "Client Secret" as ENV `AUTH_CLIENT_SECRET`[↰](../../envs.md)
4. In the **OAuth & Permissions** section:
    - in the **Redirect URLs** subsection add the URL from `AUTH_REDIRECT_URL` [↰](../../envs.md) env (already there if you created the bot from the manifest)
    - click **Save URLs**

## Create a bot

1. Go to [Slack Apps](https://api.slack.com/apps) and click **Create New App**.
2. Select **From a manifest**, choose your workspace and click **Next**.
3. Open the **YAML** tab, replace its content with the manifest below (put your domain instead of `<impulse_domain>`), click **Next**, then **Create**:

    ```yaml
    display_information:
      name: IMPulse
    features:
      bot_user:
        display_name: IMPulse
        always_online: true
    oauth_config:
      redirect_urls:
        - https://<impulse_domain>/auth/callback
      scopes:
        bot:
          - chat:write
          - chat:write.public
          - usergroups:read
          - users:read
          - users:read.email
    settings:
      interactivity:
        is_enabled: true
        request_url: https://<impulse_domain>/app
      org_deploy_enabled: false
      socket_mode_enabled: false
      token_rotation_enabled: false
    ```

    The redirect URL is used only for [authentication](#authentication), you can remove it if you don't use it.

??? note "Configure the bot manually (From scratch)"

    If you select **From scratch** instead, set the **App Name** to "IMPulse", choose your workspace, click **Create App** and configure the app as the manifest does:

    1. In the **Interactivity & Shortcuts** section:
        - turn **Interactivity** on
        - set the **Request URL** to [https://&lt;impulse_domain&gt;/app](https://<impulse_domain>/app)
        - click **Save Changes**
    2. In the **OAuth & Permissions** section, **Scopes** subsection, add these **Bot Token Scopes** with **Add an OAuth Scope**:
        - `chat:write`: post and update incident messages
        - `chat:write.public`: post to public channels without inviting the bot
        - `usergroups:read`: read user groups for group mentions
        - `users:read`: read user names and time zones
        - `users:read.email`: read user emails

## Configure the bot

1. In the **OAuth & Permissions** section:
    - we highly recommend to add the IP address of your IMPulse server to **Allowed IP Address Ranges** in the **Restrict API Token Usage** subsection
    - in the **OAuth Tokens** subsection click **Install to &lt;your_workspace&gt;**, then **Allow**
    - use "Bot User OAuth Token" as ENV `SLACK_BOT_USER_OAUTH_TOKEN`[↰](../../envs.md) (used [here](../../installation.md#4-configure-impulse))
2. In the **Basic Information** section:
    - in the **App Credentials** subsection:
        - use "Signing Secret" as ENV `SLACK_SIGNING_SECRET`[↰](../../envs.md) (used [here](../../installation.md#4-configure-impulse))
        - "Verification Token" as ENV `SLACK_VERIFICATION_TOKEN`[↰](../../envs.md) is still supported but deprecated by Slack: it is used only when `SLACK_SIGNING_SECRET` is not set
    - in the **Display Information** subsection you can set [our logo](https://github.com/eslupmi/site/blob/main/static/logo.png?raw=true) as **App icon**, then click **Save Changes**

!!! info "Changing scopes"

    After you add scopes to an installed app, Slack asks to reinstall it: click **reinstall your app** in the banner at the top of the page.

## Configure channels

1. To use the IMPulse bot in private channels, you **must** manually invite it. Run this command in each required private channel:

    ```
    /invite @IMPulse
    ```

2. All users from `messenger.admin_users`[↰](../../config_file.md#messengeradmin_users) **must** be present in every channel listed in the `route`[↰](../../config_file.md#route) block.

3. Add users from `messenger.chains`[↰](../../config_file.md#messengerchains) to their respective channels.

4. We recommend configuring IMPulse channels for all `messenger.users`[↰](../../config_file.md#messengerusers) as follows:
    - right-click on the channel
    - select "Change notifications"
    - choose "Mentions" and check the option "Also include @channel and @here"
    - Click **Save Changes**.

## Get group ID

To copy group ID:

- In any thread mention group using `@`
- Click it to open
- Press **"..." (More actions)** button
- **Copy group ID** button

## Get user ID

[Instruction](https://www.workast.com/help/article/how-to-find-a-slack-user-id/)
