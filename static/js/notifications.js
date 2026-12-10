import {getIsAuthenticated, onAuthChange} from "./auth.js";

// Notification panel above the footer. Sources (e.g. maintenance) publish their
// notifications per type; the panel lists them, the footer counter counts them.

const TYPE_LABELS = {
    maintenance: "Maintenance",
};

const sources = new Map();
const hiddenKeys = new Set();
let panelVisible = false;
let panelClosedThisSession = false;
let initialized = false;

function notificationKey(type, id) {
    return `${type}:${id}`;
}

function allNotifications() {
    const result = [];
    sources.forEach((items, type) => {
        items.forEach((item) => result.push({type, key: notificationKey(type, item.id), item}));
    });
    return result;
}

function visibleNotifications() {
    return allNotifications().filter((notification) => !hiddenKeys.has(notification.key));
}

function updateCounter(count) {
    const counter = document.getElementById("notification-counter");
    if (!counter) return;
    if (count > 0) {
        counter.textContent = String(count);
        counter.classList.remove("hidden");
        counter.setAttribute("aria-label", count === 1
            ? "1 active notification"
            : `${count} active notifications`);
    } else {
        counter.textContent = "";
        counter.classList.add("hidden");
        counter.setAttribute("aria-label", "Active notifications");
    }
}

let tooltip = null;

function hideTooltip() {
    tooltip?.remove();
    tooltip = null;
}

function showTooltip(target, text) {
    hideTooltip();
    // Lives in <body>: the panel box has overflow: hidden and would clip it.
    tooltip = document.createElement("div");
    tooltip.className = "notification-tooltip";
    tooltip.textContent = text;
    const rect = target.getBoundingClientRect();
    tooltip.style.left = `${rect.left + rect.width / 2}px`;
    tooltip.style.top = `${rect.top}px`;
    document.body.appendChild(tooltip);
}

/** Show a tooltip above the element while it is hovered. */
export function attachTooltip(element, text) {
    element.addEventListener("mouseenter", () => showTooltip(element, text));
    element.addEventListener("mouseleave", hideTooltip);
    element.addEventListener("click", hideTooltip);
}

function createMinimizeButton(className, label, onClick) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `round-btn minus-btn ${className}`;
    button.setAttribute("aria-label", label);
    button.addEventListener("click", onClick);
    return button;
}

function renderRow({type, key, item}) {
    const row = document.createElement("div");
    row.className = "notification-row";
    row.dataset.type = type;

    const typeCell = document.createElement("div");
    typeCell.className = "notification-type";
    typeCell.textContent = TYPE_LABELS[type] || type;
    row.append(typeCell, ...item.cells());

    const actions = document.createElement("div");
    actions.className = "notification-actions";
    actions.append(
        ...(item.actions ? item.actions() : []),
        createMinimizeButton("notification-row-minimize", "Hide notification", () => {
            hiddenKeys.add(key);
            render();
            if (visibleNotifications().length === 0) {
                panelClosedThisSession = true;
                hidePanel();
            }
        }),
    );
    row.append(actions);
    return row;
}

function render() {
    hideTooltip();
    const all = allNotifications();
    const present = new Set(all.map((notification) => notification.key));
    [...hiddenKeys].forEach((key) => {
        if (!present.has(key)) hiddenKeys.delete(key);
    });
    updateCounter(all.length);

    const list = document.getElementById("notification-panel-list");
    if (list) {
        const rows = [];
        visibleNotifications().forEach((notification, index) => {
            if (index > 0) {
                const divider = document.createElement("div");
                divider.className = "notification-row-divider";
                divider.setAttribute("aria-hidden", "true");
                rows.push(divider);
            }
            rows.push(renderRow(notification));
        });
        list.replaceChildren(...rows);
    }

    if (all.length === 0 || (panelVisible && visibleNotifications().length === 0)) {
        hidePanel();
    }
}

function showPanel() {
    const panel = document.getElementById("notification-panel");
    if (!panel || visibleNotifications().length === 0) return;
    panel.classList.remove("hidden");
    panelVisible = true;
}

function hidePanel() {
    hideTooltip();
    const panel = document.getElementById("notification-panel");
    if (!panel) return;
    panel.classList.add("hidden");
    panelVisible = false;
}

/** Open the panel with all active notifications, hidden ones included. */
function openPanelWithAll() {
    hiddenKeys.clear();
    render();
    showPanel();
}

function autoOpenAllowed() {
    return !getIsAuthenticated() && !panelClosedThisSession;
}

/**
 * Replace the notifications of one type. Each item: {id, cells: () => Node[], actions?: () => Node[]}.
 * cells fill the content columns after the Type column; actions go left of the row's minus button.
 */
export function setNotifications(type, items) {
    const prevCount = allNotifications().length;
    sources.set(type, Array.isArray(items) ? items : []);
    render();
    if (prevCount === 0 && allNotifications().length > 0 && autoOpenAllowed()) {
        showPanel();
    }
}

export function initNotificationPanel() {
    if (initialized) return;
    initialized = true;

    document.getElementById("notification-counter")?.addEventListener("click", () => {
        if (panelVisible) {
            hidePanel();
        } else {
            openPanelWithAll();
        }
    });

    document.getElementById("notification-panel-list")?.addEventListener("scroll", hideTooltip);

    document.getElementById("notification-panel-minimize")?.addEventListener("click", () => {
        panelClosedThisSession = true;
        hidePanel();
    });

    onAuthChange((authenticated) => {
        render();
        if (authenticated) {
            hidePanel();
            return;
        }
        if (allNotifications().length > 0 && autoOpenAllowed()) {
            showPanel();
        }
    });
}
