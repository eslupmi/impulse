# Migration fixtures

Snapshots of `DATA_PATH` used by the `migrations` CI job ([`_migration.yml`](https://github.com/eslupmi/ci-templates/blob/develop/.github/workflows/_migration.yml)) instead of a real server.

Layout: `<release>/<messenger>/incidents/*.yml`, optionally `<release>/<messenger>/maintenance/*.ics`.

`<release>` is the IMPulse release that wrote the files. For every snapshot the job starts the image under test on a copy of it with `messenger.type: none` (upgrade on startup), runs `python -m main --downgrade <release>` and fails if the result differs from the snapshot.

## Adding a snapshot

After a release that changes the incident or maintenance schema:

1. Copy `incidents` (and `maintenance`) from a server running that release into `<release>/<messenger>/`.
2. Anonymize the data: user names, logins and IDs, channel IDs, messenger links and hostnames. The repository is public.
3. Keep the files byte for byte otherwise: do not reformat YAML.
