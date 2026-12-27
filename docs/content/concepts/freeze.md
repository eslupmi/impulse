# Freeze

Freeze puts a problem on hold for a while: IMPulse keeps tracking it but does not bother anyone about it. You can freeze a whole [incident](#incident-freeze) or a single [alert](#alert-freeze) inside it.

Freeze an incident when the whole problem can wait. Freeze an alert when only a part of the incident can wait and the rest still needs attention.

## Incident freeze

A frozen incident gets the [**frozen**](incident.md#frozen) pseudo-status. Until it is unfrozen, the escalation chain is stopped, updates are not posted, and no new incident is created for the same problem.

An incident can be frozen in three ways:

- **manually**, with the [Freeze](incident.md#freeze) button in the messenger or in the [UI](ui.md#columns). The incident is assigned to the person who froze it and is unfrozen when the selected time is over or when the button is clicked again
- **by [inhibition](inhibition.md)**, while a more important incident is active
- **by [maintenance](maintenance.md)**, during planned work

These ways can overlap: the incident stays frozen until the last of them ends.

After unfreezing, the incident shows its actual status and updates are posted again.

## Alert freeze

An incident often combines several alerts, for example the same problem on different servers. One of them may be already known, expected or not important right now, but it keeps the whole incident **firing** and hides what happens to the others. Freeze this alert, and the incident depends only on the remaining ones.

It works like a [silence](https://prometheus.io/docs/alerting/latest/alertmanager/#silences) in Alertmanager, but for one specific alert and right in IMPulse: there is no need to write matchers, and the alert stays visible in the incident, marked with ❄️.

To freeze an alert, expand the incident in the [UI](ui.md#columns) and click the snowflake button of the alert. The alert stays frozen until the selected time is over or until you click the button again, even if it resolves and fires again in the meantime.

While an alert is frozen:

- it does not affect the incident status. If no other alert is firing, the incident becomes **resolved** and the escalation chain stops
- if another alert starts firing, the incident becomes **firing** as usual
- the incident is not **closed**, so new alerts of the group keep coming to it

After unfreezing, the alert affects the incident status again. If it is still firing, the incident becomes **firing**, or [**unknown**](incident.md#unknown) if Alertmanager has not confirmed the alert for too long.
