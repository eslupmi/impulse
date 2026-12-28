import {getBaseUrl, parseWeekStart} from "./utils.js";
import {getCurrentUser, getIsAuthenticated, onAuthChange} from "./auth.js";

const PIN_ICON = `<svg width="12" height="12" viewBox="0 0 12 12" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M11.598 4.00156L7.74802 0.151562C7.64646 0.05 7.51365 0 7.38083 0C7.24802 0 7.11521 0.05 7.01365 0.151562L4.49646 2.67031C4.30583 2.64844 4.11365 2.63906 3.92146 2.63906C2.77771 2.63906 1.63396 3.01563 0.694896 3.76875C0.63803 3.81441 0.591421 3.87154 0.558105 3.93641C0.524789 4.00129 0.505513 4.07245 0.501533 4.14527C0.497553 4.21809 0.508958 4.29093 0.535005 4.35905C0.561053 4.42717 0.601158 4.48904 0.652709 4.54063L3.49177 7.37969L0.126146 10.7422C0.0849036 10.7832 0.05945 10.8374 0.0542713 10.8953L0.0011464 11.4766C-0.0129161 11.6234 0.104271 11.7484 0.249584 11.7484C0.257396 11.7484 0.265209 11.7484 0.273021 11.7469L0.854271 11.6938C0.912084 11.6891 0.966771 11.6625 1.0074 11.6219L4.37302 8.25625L7.21208 11.0953C7.31365 11.1969 7.44646 11.2469 7.57927 11.2469C7.73083 11.2469 7.88083 11.1813 7.98396 11.0531C8.86365 9.95469 9.22927 8.57969 9.08083 7.25L11.598 4.73281C11.7996 4.53281 11.7996 4.20469 11.598 4.00156ZM8.28396 6.45781L7.90115 6.84062L7.96052 7.37813C8.05363 8.20948 7.88774 9.0493 7.48552 9.78281L1.96833 4.2625C2.1699 4.15156 2.37927 4.05781 2.59802 3.98281C3.02302 3.83594 3.46833 3.7625 3.92146 3.7625C4.07146 3.7625 4.22302 3.77031 4.37302 3.7875L4.91052 3.84688L5.29333 3.46406L7.3824 1.375L10.3746 4.36719L8.28396 6.45781Z" fill="currentColor"/></svg>`;

const SNOWFLAKE_ICON = `<svg width="13" height="13" viewBox="0 0 13 13" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M2.71784 4.98616L5.49463 6.5985L2.99341 8.05081L0 7.24869V8.284L2.33897 8.91069L1.70881 11.2625L2.60537 11.7801L3.35031 8.99994L5.99038 7.467V10.226L3.76609 12.4503L4.66266 12.9679L6.55288 11.0777L8.40084 12.9257L9.29744 12.408L6.99038 10.101V7.467L9.58419 8.97309L10.3428 11.8045L11.2394 11.2868L10.6028 8.91069L12.9904 8.27094V7.23566L9.975 8.04362L7.48613 6.5985L10.2506 4.99331L12.9904 5.72744V4.69216L10.8137 4.10894L11.4146 1.86616L10.5181 1.3485L9.77775 4.1115L6.99038 5.72997V2.60616L9.07891 0.517625L8.18234 0L6.45822 1.72413L4.76113 0.0270624L3.86456 0.544687L5.99038 2.6705V5.72997L3.15678 4.08466L2.43016 1.37287L1.53356 1.8905L2.128 4.10894L0 4.67912V5.71441L2.71784 4.98616Z" fill="currentColor"/></svg>
`;

const FREEZE_OPTIONS = [
    {label: "Tomorrow", value: "tomorrow"},
    {label: "Next Monday", value: "next_monday"},
    {label: "In Month", value: "month"},
    {label: "In 6 months", value: "6months"},
];

let featureFlags = {};
let freezeConfig;
let activeFreezePopup = null;

function initActionButtons(uiConfig) {
    featureFlags = uiConfig.features || {};
    freezeConfig = uiConfig.freeze;
}

function freezeUntil(option) {
    const {workday_start, week_start, timezone, custom_seconds} = freezeConfig;
    if (custom_seconds != null) {
        return new Date(Date.now() + custom_seconds * 1000).toISOString();
    }
    const now = luxon.DateTime.now().setZone(getCurrentUser()?.timezone || timezone);
    const [hour, minute] = workday_start.split(":").map(Number);
    const durations = {
        tomorrow: {days: 1},
        next_monday: {days: (parseWeekStart(week_start) - now.weekday + 7) % 7 || 7},
        month: {months: 1},
        "6months": {months: 6},
    };
    const target = now.plus(durations[option]).set({hour, minute, second: 0, millisecond: 0});
    // Like Python's zoneinfo, use the first occurrence when clocks move back.
    return target.getPossibleOffsets()[0].toUTC().toISO();
}

function closeFreezePopup({restoreFocus = false} = {}) {
    if (!activeFreezePopup) return;
    const {anchor, popup} = activeFreezePopup;
    activeFreezePopup = null;
    anchor.setAttribute("aria-expanded", "false");
    popup.remove();
    if (restoreFocus) anchor.focus({preventScroll: true});
}

function positionFreezePopup() {
    if (!activeFreezePopup) return;
    const {anchor, popup} = activeFreezePopup;
    if (!anchor.getClientRects().length) {
        closeFreezePopup();
        return;
    }

    const gap = 4;
    const rect = anchor.getBoundingClientRect();
    const width = popup.offsetWidth;
    const height = popup.offsetHeight;
    const left = Math.max(gap, Math.min(rect.right - width, window.innerWidth - width - gap));
    const below = rect.bottom + gap;
    const top = below + height <= window.innerHeight - gap ? below : Math.max(gap, rect.top - height - gap);
    popup.style.left = left + "px";
    popup.style.top = top + "px";
}

document.addEventListener("click", () => closeFreezePopup());
document.addEventListener("scroll", positionFreezePopup, true);
window.addEventListener("resize", positionFreezePopup);

onAuthChange(authenticated => {
    if (!authenticated) closeFreezePopup();
    document.querySelectorAll(".alert-freeze-btn").forEach(syncAlertFreezeButton);
});

function formatFrozenUntil(unixTimestamp) {
    if (!unixTimestamp) return "";
    // The backend sends Unix timestamps in seconds; Date expects milliseconds.
    const date = new Date(unixTimestamp * 1000);
    const now = new Date();
    const diffMs = date - now;
    const diffDays = diffMs / (1000 * 60 * 60 * 24);

    if (diffDays < 7) {
        const dayName = date.toLocaleDateString("en-US", {weekday: "short"});
        const time = date.toLocaleTimeString("en-US", {hour: "2-digit", minute: "2-digit", hour12: false});
        return `${dayName} ${time}`;
    }
    return date.toLocaleDateString("en-US", {month: "short", day: "numeric"});
}

function getInhibitedFreezeTitle(frozenByMaintenance, frozenByInhibition, frozenUntil) {
    if (frozenByMaintenance) {
        if (frozenUntil) {
            return `Maintenance until ${formatFrozenUntil(frozenUntil)}`;
        }
        return "Maintenance";
    }
    if (frozenByInhibition) {
        return "Inhibited";
    }
    return "Frozen";
}

function createTaskButton(uniqId, taskLink, isFrozen) {
    const pinBtn = createButton(PIN_ICON, "action-btn action-btn-pin");
    if (taskLink) {
        pinBtn.classList.add("active");
        pinBtn.disabled = true;
        pinBtn.title = "Task created";
        return pinBtn;
    }

    if (isFrozen) {
        pinBtn.classList.add("inhibited");
        pinBtn.disabled = true;
        pinBtn.title = "Incident is frozen";
        return pinBtn;
    }

    pinBtn.title = "Create task";
    pinBtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        closeFreezePopup();
        pinBtn.disabled = true;
        try {
            const response = await postAction("/task", {uniq_id: uniqId});
            if (response.ok) {
                pinBtn.classList.add("active");
            } else {
                pinBtn.disabled = false;
                logActionError("task", response.status);
            }
        } catch (err) {
            pinBtn.disabled = false;
            console.error("Task request failed:", err);
        }
    });
    return pinBtn;
}

function configureFreezeButton(freezeBtn, {isFrozen, canManualUnfreeze, frozenUntil, frozenByInhibition, frozenByMaintenance, uniqId}) {
    if (!isFrozen) {
        freezeBtn.title = "Freeze";
        freezeBtn.setAttribute("aria-expanded", "false");
        freezeBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            showFreezePopup(freezeBtn, async (until) => {
                freezeBtn.disabled = true;
                try {
                    const response = await postAction(`/api/incidents/${encodeURIComponent(uniqId)}/freeze`, {until});
                    if (response.ok) {
                        freezeBtn.classList.add("active");
                    } else {
                        logActionError("freeze", response.status);
                    }
                } catch (err) {
                    console.error("Freeze request failed:", err);
                } finally {
                    freezeBtn.disabled = false;
                }
            });
        });
        return;
    }

    freezeBtn.classList.add("active");
    if (canManualUnfreeze) {
        freezeBtn.title = `Frozen until ${formatFrozenUntil(frozenUntil)}`;
        freezeBtn.addEventListener("click", async (e) => {
            e.stopPropagation();
            closeFreezePopup();
            freezeBtn.disabled = true;
            try {
                const response = await postAction("/unfreeze", {uniq_id: uniqId});
                if (response.ok) {
                    freezeBtn.classList.remove("active");
                } else {
                    logActionError("unfreeze", response.status);
                }
            } catch (err) {
                console.error("Unfreeze request failed:", err);
            } finally {
                freezeBtn.disabled = false;
            }
        });
        return;
    }

    freezeBtn.classList.add("inhibited");
    freezeBtn.title = getInhibitedFreezeTitle(frozenByMaintenance, frozenByInhibition, frozenUntil);
    freezeBtn.disabled = true;
}

function applyAuthStateToButtons(buttons, authenticated) {
    buttons.forEach(btn => {
        if (!authenticated && !btn.disabled) {
            btn.disabled = true;
            btn.classList.add("auth-disabled");
        }
    });
}

function actionButtonsFormatter(cell) {
    const container = document.createElement("div");
    container.className = "action-buttons-container";

    const data = cell.getData();
    const indicator = data.indicator;

    if (indicator === "closed" || indicator === "deleted") {
        return container;
    }

    const info = data._responsive_data?.incident_info ?? {};
    const isFrozen = data._is_frozen;
    const taskLink = info.task_link;
    const frozenUntil = info.frozen_until;
    const frozenByInhibition = info.frozen_by_inhibition;
    const frozenByMaintenance = info.frozen_by_maintenance;
    const canManualUnfreeze = frozenUntil && !frozenByInhibition && !frozenByMaintenance;
    const uniqId = data.uniq_id;

    const buttons = [];

    if (featureFlags.task_management) {
        buttons.push(createTaskButton(uniqId, taskLink, isFrozen));
    }

    const freezeBtn = createButton(SNOWFLAKE_ICON, "action-btn action-btn-freeze");
    configureFreezeButton(freezeBtn, {
        isFrozen,
        canManualUnfreeze,
        frozenUntil,
        frozenByInhibition,
        frozenByMaintenance,
        uniqId,
    });
    buttons.push(freezeBtn);

    applyAuthStateToButtons(buttons, getIsAuthenticated());
    buttons.forEach(btn => container.appendChild(btn));

    onAuthChange((isAuth) => {
        buttons.forEach(btn => {
            if (isAuth && btn.classList.contains("auth-disabled")) {
                btn.disabled = false;
                btn.classList.remove("auth-disabled");
            } else if (!isAuth && !btn.classList.contains("active") && !btn.classList.contains("inhibited")) {
                btn.disabled = true;
                btn.classList.add("auth-disabled");
            }
        });
    });

    return container;
}

function createButton(iconHtml, className) {
    const btn = document.createElement("button");
    btn.className = className;
    btn.innerHTML = iconHtml;
    btn.type = "button";
    return btn;
}

function showFreezePopup(anchor, selectOption) {
    const wasOpen = activeFreezePopup?.anchor === anchor;
    closeFreezePopup();
    if (wasOpen) return;

    const popup = document.createElement("div");
    popup.className = "freeze-popup";

    FREEZE_OPTIONS.forEach((opt, index) => {
        if (index > 0) {
            const divider = document.createElement("div");
            divider.className = "freeze-popup-divider";
            popup.appendChild(divider);
        }
        const item = document.createElement("button");
        item.type = "button";
        item.className = "freeze-popup-option";
        item.textContent = opt.label;
        item.addEventListener("click", (event) => {
            event.stopPropagation();
            closeFreezePopup();
            void selectOption(freezeUntil(opt.value));
        });
        popup.appendChild(item);
    });

    document.body.appendChild(popup);
    activeFreezePopup = {anchor, popup};
    anchor.setAttribute("aria-expanded", "true");
    positionFreezePopup();

    popup.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
            event.preventDefault();
            closeFreezePopup({restoreFocus: true});
        }
    });
    popup.addEventListener("focusout", (event) => {
        if (event.relatedTarget !== anchor && !popup.contains(event.relatedTarget)) {
            closeFreezePopup();
        }
    });
    popup.querySelector("button").focus({preventScroll: true});
}

function alertPath(uniqId, fingerprint) {
    return `/api/incidents/${encodeURIComponent(uniqId)}/alerts/${encodeURIComponent(fingerprint)}`;
}

function syncAlertFreezeButton(button) {
    const authenticated = getIsAuthenticated();
    button.disabled = !authenticated || button.hasAttribute("aria-busy");
    button.classList.toggle("auth-disabled", !authenticated);
}

function showAlertFreezeError(action) {
    const notice = document.createElement("div");
    notice.className = "overlap-notification show";
    notice.setAttribute("role", "alert");
    notice.textContent = "Could not " + action + " the alert. Try again.";
    document.body.appendChild(notice);
    setTimeout(() => notice.remove(), 5000);
}

function createAlertFreezeButton({uniqId, fingerprint, frozenUntil, canFreeze}) {
    if (!fingerprint || (!frozenUntil && !canFreeze)) {
        return null;
    }

    const btn = createButton(SNOWFLAKE_ICON, "action-btn alert-freeze-btn");
    const path = alertPath(uniqId, fingerprint);
    const submit = async (action, body) => {
        btn.setAttribute("aria-busy", "true");
        syncAlertFreezeButton(btn);
        try {
            const response = await postAction(path + "/" + action, body);
            if (!response.ok) {
                logActionError("alert " + action, response.status);
                showAlertFreezeError(action);
            }
        } catch (err) {
            console.error("Alert " + action + " request failed:", err);
            showAlertFreezeError(action);
        } finally {
            btn.removeAttribute("aria-busy");
            syncAlertFreezeButton(btn);
        }
    };

    if (frozenUntil) {
        btn.classList.add("active");
        btn.title = "Alert frozen until " + formatFrozenUntil(frozenUntil);
        btn.setAttribute("aria-label", "Unfreeze alert");
        btn.addEventListener("click", (event) => {
            event.stopPropagation();
            closeFreezePopup();
            void submit("unfreeze", {});
        });
    } else {
        btn.title = "Freeze alert";
        btn.setAttribute("aria-expanded", "false");
        btn.addEventListener("click", (event) => {
            event.stopPropagation();
            showFreezePopup(btn, (until) => submit("freeze", {until}));
        });
    }

    syncAlertFreezeButton(btn);
    return btn;
}

async function postAction(endpoint, body) {
    const baseUrl = getBaseUrl();
    return fetch(`${baseUrl}${endpoint}`, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        credentials: "same-origin",
        body: JSON.stringify(body),
    });
}

function logActionError(action, status) {
    console.error(`${action} action failed:`, status);
}

export {initActionButtons, actionButtonsFormatter, createAlertFreezeButton};
