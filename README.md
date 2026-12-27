<h1><img alt="IMPulse" src="logo.svg" width="50"> IMPulse</h1>

[![Website](https://img.shields.io/badge/website-impulse.bot-blue)](https://impulse.bot) [![Documentation](https://img.shields.io/badge/docs-impulse.bot%2Fdocs-blue)](https://impulse.bot/docs) [![Container](https://img.shields.io/badge/docker-ghcr.io%2Feslupmi%2Fimpulse-blue?logo=docker)](https://ghcr.io/eslupmi/impulse) [![Community Helm](https://img.shields.io/badge/community-artifacthub.io-blue?style=flat&logo=helm)](https://artifacthub.io/packages/helm/impulse/impulse)

**IMPulse** is a ChatOps Incident Management Platform. 

It is open source, self-hosted, and IaC-ready. Designed with the KISS principle as a lightweight, single-component utility. IMPulse helps SRE, DevOps, and platform teams create and route incidents, track their status, and coordinate responders at the right time according to escalation chains.

Documentation here: https://impulse.bot/docs

![IMPulse incident management interface](https://github.com/eslupmi/site/blob/main/static/preview.png?raw=true)

## Features

- **ChatOps:** handle incidents in [Slack, Mattermost, Telegram or Pachca](https://impulse.bot/docs/stable/concepts/messengers/)
- **Snoozed incidents:** [freeze](https://impulse.bot/docs/stable/concepts/freeze/) whole incidents or single alerts to handle them later
- **Inhibition rules:** [suppress](https://impulse.bot/docs/stable/concepts/inhibition/#inhibition) child incidents when a parent incident is active
- **No chaos:** incidents have a [lifecycle](https://impulse.bot/docs/stable/concepts/incident/#lifecycle) that automatically prevents duplicate incidents and reduces noise
- **Maintenance:** mute incidents during [maintenance](https://impulse.bot/docs/stable/concepts/maintenance)
- **Single Sign-On:** no extra accounts - [sign in](https://impulse.bot/docs/stable/guides/authentication/) with your chat platform
- **Templating:** Jinja2 [templates](https://impulse.bot/docs/stable/concepts/templates/) for incidents, thread messages, and Jira tasks
- **Unlimited escalation policies:** create as many [escalation policies](https://impulse.bot/docs/stable/config_file/#messengerchains) as you need, including nested
- **External notifications:** connect anything via powerful [webhooks](https://impulse.bot/docs/stable/config_file/#webhooks)
- **High availability:** run multiple IMPulse instances for [reliability](https://impulse.bot/docs/stable/concepts/ha/)
- **S3 storage:** store incident data in [S3](https://impulse.bot/docs/stable/concepts/storage/#s3)
- **Minimal UI:** simple by design, customizable where it matters
- **⭐ Conditional escalation chains:** run a step only for incidents that match its [condition](https://impulse.bot/docs/stable/config_file/#stepif)

## Quick start

The following steps will start IMPulse using Docker Compose with the built-in web UI, without integrating a chat messenger.

```bash
# Create directory structure
mkdir -p impulse/{config,data} && cd impulse

# Get Docker compose file and configuration example
curl -fsSL -o docker-compose.yml https://raw.githubusercontent.com/eslupmi/impulse/develop/examples/docker-compose.none.yml
curl -fsSL -o config/impulse.yml https://raw.githubusercontent.com/eslupmi/impulse/develop/examples/impulse.none.yml

# Run IMPulse
docker compose up -d
```

Now IMPulse is available at [http://localhost:5000/](http://localhost:5000/).

### Test alert

You can try to send a test alert with:

```bash
curl -XPOST -H "Content-Type: application/json" http://localhost:5000/ -d '{"receiver":"webhook-alerts","status":"firing","alerts":[{"status":"firing","labels":{"alertname":"InstanceDown4","instance":"localhost:9100","job":"node","severity":"warning"},"annotations":{"summary":"Instanceunavailable"},"startsAt":"2024-07-28T19:26:43.604Z","endsAt":"0001-01-01T00:00:00Z","generatorURL":"http://eva:9090/graph?g0.expr=up+%3D%3D+0&g0.tab=1","fingerprint":"a7ddb1de342424cb"}],"groupLabels":{"alertname":"InstanceDown"},"commonLabels":{"alertname":"InstanceDown","instance":"localhost:9100","job":"node","severity":"warning"},"commonAnnotations":{"summary":"Instanceunavailable"},"externalURL":"http://eva:9093","version":"4","groupKey":"{}:{alertname=\"InstanceDown\"}","truncatedAlerts":0}'
```

The new `firing` incident appears in the UI.

Follow the [installation guide](https://impulse.bot/docs/stable/installation/) for production deployment.
