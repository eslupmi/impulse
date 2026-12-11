import {table} from "./table.js";
import {updateZoomIcons} from "./filters.js";
import {getBaseUrl} from "./utils.js";
import {SHOW_FULL_TABLE_KEY} from "./constants.js";
import {syncAuthElements} from "./auth.js";

function loadShowFullTablePreference() {
    return localStorage.getItem(SHOW_FULL_TABLE_KEY) === "true";
}

let socket;
let heartbeatInterval;
let heartbeatTimeout;
let showFullTable = loadShowFullTablePreference();
const HEARTBEAT_INTERVAL = 10000;
const HEARTBEAT_TIMEOUT = 5000;
const RECONNECT_DELAY = 3000;
const ROW_REFRESH_TIMEOUT = 5000;
const incidentRefreshes = new Map();
let nextRefreshId = 0;

function sendIncidentRowRequest(uniqId, refreshId) {
    if (socket?.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({event: "request_data", uniq_id: uniqId, refresh_id: refreshId}));
    }
}

function requestIncidentRow(uniqId) {
    clearTimeout(incidentRefreshes.get(uniqId)?.timer);
    const refresh = {id: ++nextRefreshId};
    refresh.timer = setTimeout(() => {
        refresh.timer = null;
        syncAuthElements();
    }, ROW_REFRESH_TIMEOUT);
    incidentRefreshes.set(uniqId, refresh);
    sendIncidentRowRequest(uniqId, refresh.id);
}

function getIncidentRefreshState(uniqId) {
    const refresh = incidentRefreshes.get(uniqId);
    if (!refresh) return null;
    return refresh.timer === null ? "retry" : "pending";
}

// Update online status indicator
function updateOnlineStatus(isOnline) {
    const indicator = document.querySelector(".online-status-indicator");
    if (isOnline) {
        indicator.textContent = "online";
        indicator.className = "online-status-indicator online";
    } else {
        indicator.textContent = "offline";
        indicator.className = "online-status-indicator offline";
    }
}

// Start heartbeat mechanism
function startHeartbeat() {
    stopHeartbeat();

    heartbeatInterval = setInterval(() => {
        if (socket && socket.readyState === WebSocket.OPEN) {
            socket.send(JSON.stringify({event: "ping"}));

            heartbeatTimeout = setTimeout(() => {
                console.log("Heartbeat timeout - no pong received, connection appears dead");
                updateOnlineStatus(false);
                socket.close();
            }, HEARTBEAT_TIMEOUT);
        }
    }, HEARTBEAT_INTERVAL);
}

// Stop heartbeat mechanism
function stopHeartbeat() {
    if (heartbeatInterval) {
        clearInterval(heartbeatInterval);
        heartbeatInterval = null;
    }
    if (heartbeatTimeout) {
        clearTimeout(heartbeatTimeout);
        heartbeatTimeout = null;
    }
}

// Handle pong response
function handlePong() {
    if (heartbeatTimeout) {
        clearTimeout(heartbeatTimeout);
        heartbeatTimeout = null;
    }
    updateOnlineStatus(true);
}

// Precise scroll position preservation for necessary table operations
function preserveScrollDuringOperation(operation) {
    const scrollElement = table.rowManager.element;
    const savedScrollTop = scrollElement.scrollTop;
    const savedScrollLeft = scrollElement.scrollLeft;
    
    const result = operation();

    const restoreScroll = () => {
        if (scrollElement.scrollTop !== savedScrollTop) {
            scrollElement.scrollTop = savedScrollTop;
        }
        if (scrollElement.scrollLeft !== savedScrollLeft) {
            scrollElement.scrollLeft = savedScrollLeft;
        }
    };
    
    restoreScroll();
    
    requestAnimationFrame(() => {
        restoreScroll();
    });
    
    return result;
}

const WEBSOCKET_DATA_HANDLERS = {
    ui_chains_data: "handleUiChainsData",
    active_maintenance: "handleActiveMaintenance",
    maintenance_data: "handleMaintenanceData",
};

const WEBSOCKET_SAVED_HANDLERS = {
    maintenance_saved: "handleMaintenanceSaved",
    ui_chains_saved: "handleUiChainsSaved",
};

const WEBSOCKET_MESSAGE_FIELD_HANDLERS = {
    ui_chains_error: ["handleUiChainsError", "detail"],
    maintenance_error: ["handleMaintenanceError", "detail"],
};

function dispatchOptionalGlobalHandler(message) {
    const dataHandler = WEBSOCKET_DATA_HANDLERS[message.event];
    if (dataHandler) {
        globalThis[dataHandler](message.data);
        return true;
    }
    const savedHandler = WEBSOCKET_SAVED_HANDLERS[message.event];
    if (savedHandler) {
        globalThis[savedHandler](message.success, message.detail, message.data);
        return true;
    }
    const fieldHandler = WEBSOCKET_MESSAGE_FIELD_HANDLERS[message.event];
    if (fieldHandler) {
        const [handlerName, field] = fieldHandler;
        globalThis[handlerName](message[field]);
        return true;
    }
    return false;
}

function handleWebSocketMessage(message) {
    const eventType = message.event;
    const data = message.data;

    if (dispatchOptionalGlobalHandler(message)) {
        return;
    }

    if (message.refresh_id !== undefined) {
        const refresh = incidentRefreshes.get(data.uniq_id);
        if (refresh?.id !== message.refresh_id) return;
        clearTimeout(refresh.timer);
        incidentRefreshes.delete(data.uniq_id);
    }

    switch (eventType) {
        case "static_version":
            if (data !== document.documentElement.dataset.staticVersion) {
                window.location.reload();
            }
            break;

        case "add_row":
            preserveScrollDuringOperation(() => {
                if (showFullTable || (data.indicator !== "closed" && data.indicator !== "deleted")) {
                    table.addRow(data);
                    table.setSort(table.getSorters());
                    updateZoomIcons();
                }
            });
            break;

        case "update_row":
            preserveScrollDuringOperation(() => {
                if (showFullTable || (data.indicator !== "closed" && data.indicator !== "deleted")) {
                    table.updateOrAddData([data]);
                    table.setSort(table.getSorters());
                    table.refreshFilter();
                    updateZoomIcons();
                } else {
                    const rows = table.searchRows("uniq_id", "=", data.uniq_id);
                    rows.forEach(row => row.delete());
                    updateZoomIcons();
                }
            });
            break;

        case "remove_row":
            preserveScrollDuringOperation(() => {
                const rows = table.searchRows("uniq_id", "=", data.uniq_id);
                rows.forEach(row => row.delete());
                updateZoomIcons();
            });
            break;

        case "update_data":
            preserveScrollDuringOperation(() => {
                table.initialDataLoaded = true;
                let tableData = data;
                if (!showFullTable) {
                    tableData = data.filter(row => row.indicator !== "closed" && row.indicator !== "deleted");
                }
                table.replaceData(tableData);
                updateZoomIcons();
            });
            break;

        case "pong":
            handlePong();
            break;
    }
}

// Handle WebSocket Events
function setupWebSocketEvents() {
    // Create WebSocket connection
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const baseUrl = getBaseUrl();
    const wsUrl = `${protocol}//${window.location.host}${baseUrl}/ws`;
    
    socket = new WebSocket(wsUrl);

    socket.onopen = function(event) {
        console.log("WebSocket connected");
        updateOnlineStatus(true);
        startHeartbeat();
        table.initialDataLoaded = false;
        table.redraw();
        socket.send(JSON.stringify({event: "request_data", show_full_table: showFullTable}));
        incidentRefreshes.forEach((refresh, uniqId) => sendIncidentRowRequest(uniqId, refresh.id));
    };

    socket.onmessage = function(event) {
        try {
            handleWebSocketMessage(JSON.parse(event.data));
        } catch (error) {
            console.error("Error parsing WebSocket message:", error);
        }
    };

    socket.onclose = function(event) {
        console.log("WebSocket disconnected");
        updateOnlineStatus(false);
        stopHeartbeat();
        setTimeout(setupWebSocketEvents, RECONNECT_DELAY);
    };

    socket.onerror = function(error) {
        console.error("WebSocket error:", error);
        updateOnlineStatus(false);
        stopHeartbeat();
    };
}

function updateHistoryToggleButton() {
    const button = document.getElementById("history-toggle");
    if (showFullTable) {
        button.classList.add("active");
        button.title = "Hide archive";
    } else {
        button.classList.remove("active");
        button.title = "Show archive";
    }
}

function setShowFullTable(value) {
    showFullTable = value;
    localStorage.setItem(SHOW_FULL_TABLE_KEY, value ? "true" : "false");
    updateHistoryToggleButton();
}

function toggleHistoryView() {
    setShowFullTable(!showFullTable);

    if (socket?.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({event: "request_data", show_full_table: showFullTable}));
    }
}

function initHistoryToggle() {
    document.getElementById("history-toggle").addEventListener("click", toggleHistoryView);
    updateHistoryToggleButton();
}

function getSocket() {
    return socket;
}

export {setupWebSocketEvents, updateOnlineStatus, initHistoryToggle, getSocket, requestIncidentRow, getIncidentRefreshState};
