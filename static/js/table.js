import {getBaseUrl} from "./utils.js";
import {
    formatterMap,
    formatterParamsMap,
    formatterWrapper,
    responsiveLayoutCollapseFormatter,
    setColorMap,
} from "./formatters.js";
import {loadFiltersFromArrayToURL} from "./filters.js";
import {initializeSorting} from "./sorters.js";
import {initUserSelector, userSelectorFormatter} from "./user_selector.js";
import {initActionButtons, actionButtonsFormatter} from "./action_buttons.js";

const relativeFields = [];
const incidentDetailsSelector = ".tabulator-responsive-collapse";
const rowClickExclusions = `
    ${incidentDetailsSelector}, .cell-container, button, .user-selector-wrapper, .tabulator-col-resize-handle
`;

function toggleIncidentDetails(row) {
    const element = row.getElement();
    const details = element.querySelector(incidentDetailsSelector);
    if (!details?.firstElementChild) return;

    const expanded = details.style.display === "none";
    details.style.display = expanded ? "" : "none";
    element.setAttribute("aria-expanded", String(expanded));
    row.normalizeHeight();
}

// Rows that fit between the column header (32px) and the footer (30px); a row is 44px.
const TABLE_HEADER_HEIGHT = 32;
const TABLE_FOOTER_HEIGHT = 30;
const TABLE_ROW_HEIGHT = 44;

function pageSizeForTableHeight() {
    const available = document.getElementById("data-table").clientHeight - TABLE_HEADER_HEIGHT - TABLE_FOOTER_HEIGHT;
    return Math.max(1, Math.floor(available / TABLE_ROW_HEIGHT));
}

const tableOptions = {
    layout: "fitColumns",
    pagination: "local",
    paginationSize: pageSizeForTableHeight(),
    paginationAddRow: "table",
    index: "uniq_id",
    responsiveLayout: "collapse",
    responsiveLayoutCollapseStartOpen: false,
    responsiveLayoutCollapseFormatter: responsiveLayoutCollapseFormatter,
    responsiveLayoutCollapseUseFormatters: false,
    sortOrderReverse:true,
    placeholder: function() {
        return table.initialDataLoaded ? "No Incidents" : "Loading incidents...";
    },
    renderVertical: 'basic',
    rowFormatter: function(row) {
        const data = row.getData();
        const element = row.getElement();
        element.classList.toggle("frozen-row", Boolean(data._is_frozen));
        // The alert count can change without Tabulator reformatting the indicator cell.
        element.style.setProperty("--alert-segments", Math.min(5, Math.max(1, data._alerts_count ?? 1)));

        const details = element.querySelector(incidentDetailsSelector);
        if (!details?.firstElementChild) return;

        element.tabIndex = 0;
        element.setAttribute("aria-expanded", String(details.style.display !== "none"));
        element.onkeydown = (event) => {
            if (event.target === element && (event.key === "Enter" || event.key === " ")) {
                event.preventDefault();
                if (!event.repeat) toggleIncidentDetails(row);
            }
        };
    },
};

const table = new Tabulator("#data-table", tableOptions);
table.initialDataLoaded = false;
// Fit the page size to the window after a resize instead of only on page load.
let resizeTimer;
window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
        const size = pageSizeForTableHeight();
        if (size !== table.getPageSize()) {
            table.setPageSize(size);
        }
    }, 150);
});
// Hide the page selector while there is only one page; the footer keeps its
// height so the table does not jump when a second page appears.
table.on("renderComplete", () => {
    table.element.classList.toggle("single-page", table.getPageMax() <= 1);
});
table.on("rowClick", (event, row) => {
    if (!event.target.closest(rowClickExclusions) && window.getSelection()?.isCollapsed) {
        toggleIncidentDetails(row);
    }
});

// Custom sorters
const sorterMap = {
    "datetime": (a, b) => a - b,
    "link": "string",
    "indicator": undefined,
};

// Fetch table configuration and sorting, then initialize the table
async function initializeTable() {
    try {
        const baseUrl = getBaseUrl();
        const apiUrl = `${baseUrl}/ui_config`;
        
        const uiConfigResponse = await fetch(apiUrl).then(res => {
            if (!res.ok) {
                throw new Error(`HTTP error! status: ${res.status}`);
            }
            return res.json();
        });
        
        const configResponse = uiConfigResponse.table_config;
        const sortingResponse = uiConfigResponse.sorting;
        const colorsResponse = uiConfigResponse.colors;
        const filtersResponse = uiConfigResponse.filters;

        setColorMap(colorsResponse);
        loadFiltersFromArrayToURL(filtersResponse);
        initActionButtons(uiConfigResponse);

        await initUserSelector(baseUrl);

        const columns = [];

        // Add hidden column for responsive data
        columns.push({
            title: "Responsive Data",
            field: "_responsive_data",
            visible: true,
            responsive: 1,
            headerSort: false,
            minWidth: 5000, // Large width to force responsive mode
            width: 5000,
            cssClass: "dummy-column",
        });

        // Add the regular columns
        configResponse.forEach(column => {
            const columnType = column.type || "string";
            const columnSorter = columnType in sorterMap ? sorterMap[columnType] : "string"
            if (columnType === "datetime" && column.formatType === "relative") {
                relativeFields.push(column.field);
            }
            let cssClass = columnSorter === "string" ? "clickable-cell" : "unclickable-cell";
            cssClass += ` ${columnType || "regular"}-field`;

            const formatter = column.visible !== false
                ? formatterWrapper(formatterMap[columnType])
                : "plaintext";

            const columLayout = {
                title: column.title,
                field: column.field,
                visible: column.visible !== undefined ? column.visible : true,
                sorter: columnSorter,
                headerSort: column.headerSort !== undefined ? column.headerSort : true,
                formatter: formatter,
                formatterParams: columnType in formatterParamsMap ? formatterParamsMap[columnType](column) : undefined,
                cssClass: cssClass,
                vertAlign: "middle",
                responsive: 0, // Keep regular columns always visible
            }
            if (columnType === "indicator") {
                columLayout.minWidth = 37;
                columLayout.maxWidth = 37;
                columLayout.resizable = false;
            }
            columns.push(columLayout);
        });

        columns.push(
            {
                title: "",
                field: "_action_state",
                width: 90,
                minWidth: 80,
                hozAlign: "right",
                resizable: false,
                headerSort: false,
                responsive: 0,
                formatter: actionButtonsFormatter,
                cssClass: "unclickable-cell action-buttons-column",
            },
            {
                title: "",
                field: "_assigned_user_id",
                width: 140,
                minWidth: 120,
                hozAlign: "right",
                resizable: false,
                headerSort: false,
                responsive: 0,
                formatter: userSelectorFormatter,
                cssClass: "unclickable-cell user-selector-column",
            },
        );

        initializeSorting(columns, sortingResponse);
    } catch (error) {
        console.error("Error initializing table:", error);
    }
}

// Auto-update relative time fields every 10 seconds
function updateRelativeTimeFieldsInTable() {
    table.getRows().forEach(row => {
        row.getCells().forEach(cell => {
            if (relativeFields.includes(cell.getColumn().getField())) {
                cell.setValue(cell.getValue(), true);
            }
        });
    });
}

export {initializeTable, updateRelativeTimeFieldsInTable, table};
