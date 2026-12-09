# Maintenance

Maintenance rules allow freezing incidents during a specified time period if they match the given matchers.

You must be authenticated to set maintenance periods.

Maintenance periods are created in the calendar behind the **maintenance** button in the [UI footer](ui.md#footer).

## Active maintenance

While at least one maintenance period is active, a red counter with the number of active periods appears in the [UI footer](ui.md#footer). Clicking it opens a popup listing the active periods: time left, start and end, comment and owner.

## Ending a period early

An authenticated user can end any active period from this popup: hover over its row and click the round **×** button (**End now**). On touch devices the button is always visible.

The period is saved with its end set to the current moment, without confirmation. Incidents frozen by it are unfrozen unless another active period still covers them. The period disappears from the popup and stays in the calendar as a past, shortened period.
