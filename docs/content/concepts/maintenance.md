# Maintenance

Maintenance rules allow [freezing](freeze.md) incidents during a specified time period if they match the given matchers.

You must be authenticated to set maintenance periods.

Maintenance periods are created in the calendar behind the **maintenance** button in the [UI footer](ui.md#footer).

## Active maintenance

Every active maintenance period is shown as a **Maintenance** notification among the [notifications](ui.md#notifications) above the footer: the owner in its top line, then time left, start and end, and the comment.

## Ending a period early

An authenticated user can end any active period from its notification: hover over the notification and click the round **■** button (**End now**) in its bottom-right corner. On touch devices the button is always visible.

The period is saved with its end set to the current moment, without confirmation. Incidents frozen by it are unfrozen unless another active period still covers them. The notification disappears from the panel and the period stays in the calendar as a past, shortened period.
