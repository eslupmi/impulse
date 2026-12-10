import {getIsAuthenticated, onAuthChange} from "./auth.js";

// Notification stack above the footer, one card per notification. Sources (e.g. maintenance) publish their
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
    document.body.appendChild(tooltip);
    // Centered above the target, shifted to stay inside the window (buttons sit at the right edge).
    const rect = target.getBoundingClientRect();
    const margin = 4;
    const width = tooltip.offsetWidth;
    const centered = rect.left + rect.width / 2 - width / 2;
    const left = Math.max(margin, Math.min(centered, document.documentElement.clientWidth - width - margin));
    tooltip.style.left = `${left}px`;
    tooltip.style.top = `${rect.top}px`;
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

    // Top line: type on the left, creator on the right.
    const header = document.createElement("div");
    header.className = "notification-header";
    const typeLabel = document.createElement("span");
    typeLabel.className = "notification-type";
    typeLabel.textContent = TYPE_LABELS[type] || type;
    header.append(typeLabel);
    const creator = item.creator ? item.creator() : null;
    if (creator) {
        creator.classList.add("notification-creator");
        header.append(creator);
    }
    row.append(header, ...item.cells());

    const actions = document.createElement("div");
    actions.className = "notification-actions";
    actions.append(...(item.actions ? item.actions() : []));

    // Corner minus, like the remove button of filter badges.
    const minimize = createMinimizeButton("notification-row-minimize", "Hide notification", () => {
        hiddenKeys.add(key);
        render();
        if (visibleNotifications().length === 0) {
            panelClosedThisSession = true;
            hidePanel();
        }
    });
    row.append(actions, minimize);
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
        list.replaceChildren(...visibleNotifications().map(renderRow));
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
 * Replace the notifications of one type.
 * Each item: {id, cells: () => Node[], creator?: () => Node, actions?: () => Node[]}.
 * creator goes to the right of the type in the top line; cells fill the two content columns
 * under it; actions sit on the bottom-right corner of the card.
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
            panelClosedThisSession = true;
            hidePanel();
        } else {
            openPanelWithAll();
        }
    });

    document.getElementById("notification-panel-list")?.addEventListener("scroll", hideTooltip);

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
