# UI [↰](../config_file.md/#ui)

The interface provides multi-level sorting, filtering, and data coloring capabilities. It includes a theme toggle and the ability to expand incidents to view their details and contained alerts.

The interface uses WebSocket for communication on the `/ws` path. If you use a reverse proxy, forward WebSocket traffic and preserve the public host and port in `Host` or `X-Forwarded-Host`. Configure the proxy to overwrite or strip any client-supplied `X-Forwarded-Host`.

![None](https://github.com/eslupmi/site/blob/main/static/preview-dark.png?raw=true)

## Elements

The UI consists of 3 parts:

- header
- table
- footer

### Header

The header shows current filters and a field for manually adding filters. More details [here](#filters).

### Table

Table of current incidents

### Footer

The footer can be divided into 3 parts:

- on the left is an "online" / "offline" indicator to help you understand how current the information you're viewing is.
- in the center is a page switcher, hidden while all incidents fit on one page.
- on the right are 6 buttons :

    - **maintenance** (visible when authenticated)
    - **ui chains** (UI escalation chains, visible when authenticated)
    - **theme switcher**
    - **archive** - for displaying historical data ([closed](incident.md#closed) incidents)
    - **login / logout** (see [Authentication](../guides/authentication.md))
    - **notifications counter** (red, visible while there are active notifications, e.g. an active [maintenance](maintenance.md) period)

#### Notifications

Clicking the notifications counter shows active notifications above the footer, stacked as separate cards. The top line of a card shows its type (for now only **Maintenance**) on the left and its creator on the right, the type-specific content is below. The counter shows the number of all active notifications.

Hover over a notification and click the round **−** button on its top-right corner to hide it.

For users who are not logged in, notifications open automatically.

## Features

### Columns

Each incident is represented as a row of selected fields. On the left there is an indicator of the current [status](incident.md#statuses-and-their-colors) split into one segment per alert (up to five); the exact count is shown in the expanded incident. On the right there are standard IMPulse buttons:
  - task management
  - freeze
  - user assignment selector

Click a row outside its buttons and **+/-** icons to expand the incident and see its alerts; click again to collapse it.

Each alert in the expanded incident has a freeze button (snowflake) that [freezes the alert](freeze.md#alert-freeze) with the same durations as the incident freeze. Use Tab to move between duration options, Enter to select one, and Escape to return to the snowflake. A frozen alert shows its unfreeze time on hover. Activate the button again to unfreeze it. Freezing alerts requires authentication.

Columns are selected through [ui.columns](../config_file.md#uicolumns)

### Sorting

Default values are set in the [ui.sorting](../config_file.md#uisorting).

To change the sort order, click the corresponding key in the column header. If you need to select sorting by multiple columns, select several by holding the **Ctrl** key.

### Filters

Alert labels and [ui.&lt;column&gt;.name](../config_file.md#columnname) can be used as filters. If a column name matches a label, the column name takes priority.

Two built-in hidden columns are always available for filtering: `_uniq_id` for the unique incident ID and `_status` for its underlying status. A frozen incident still matches its underlying status, such as `firing`. Both names are reserved for the built-in columns.

Default filters are set in the [ui.filters](../config_file.md#uifilters).

Filters can be added using the filter [input field](#input-field) in the header or with the **+/-** buttons. They appear when you hover over a value in a table cell: **+** shows only incidents with this value, **-** hides them.

#### Input field

The filter input field supports Alertmanager-like expressions, including regex.

Examples:

- `job = "node"`
- `severity != "critical"`
- `severity =~ "warning|critical"`
- `host !~ "elastic.*"`
- `_uniq_id = "0a2a79ee-f3ba-51db-a603-063dd16294d0"`
- `_status = "firing"`
