# Editions

IMPulse comes in two editions:

- **Community** - open source and free under the [GNU GPL v3.0](https://github.com/eslupmi/impulse/blob/develop/LICENSE.md) license, available on [GitHub](https://github.com/eslupmi/impulse).
- **Enterprise** - everything from Community plus the features listed below, under a commercial license. Distributed as the `ghcr.io/eslupmi/impulse-ee` Docker image (see [installation](installation.md#3-get-impulse)).
    {: edition="enterprise" }

Enterprise features are marked with the **Enterprise** badge throughout the documentation.

## Enterprise features {: edition="enterprise" }

| Feature | Community | Enterprise |
|---|---|---|
| [Conditional escalation chain steps](config_file.md#stepif) | - | ✓ |

## Usage reports {: edition="enterprise" }

The Enterprise edition reports to the license server `https://license.impulse.bot`, so that a license is used as sold, e.g. the number of [High Availability](concepts/ha.md) instances. The Community edition sends nothing.

Every instance (primary and standby) sends a report at startup and then once a day. The report holds identifiers only: the machine identifier is a SHA-256 hash, the hostname is not sent. No IP addresses, configuration, incidents, channels or users are sent.

`POST https://license.impulse.bot/report`

```json
{
  "schema": 1,
  "instance": {
    "id": "0b7c4e1a-6f2d-4c39-9a8e-2d51f7b3c604",
    "started_at": "2026-12-15T08:00:00Z",
    "role": "primary"
  },
  "host": {
    "boot_id": "sha256:3a7b..."
  }
}
```

| Field | Value |
|---|---|
| `schema` | version of the report format |
| `instance.id` | random UUID generated at process start and kept only in memory, new after every restart |
| `instance.started_at` | time the process started, UTC |
| `instance.role` | `primary` or `standby` when the report is sent |
| `host.boot_id` | SHA-256 of `/proc/sys/kernel/random/boot_id`, changes on every host reboot |

The request uses the standard proxy variables (`HTTPS_PROXY`, `NO_PROXY`) and has a 10 s timeout. A failed report is not retried and changes nothing: IMPulse keeps working and logs nothing about it. Reporting cannot be disabled.
