import {getBaseUrl, showError} from "./utils.js";

let isAuthenticated = false;
let currentUser = null;
const authListeners = [];

function getElements() {
    return {
        wrapper: document.getElementById("auth-controls"),
        username: document.getElementById("auth-username"),
        loginBtn: document.getElementById("auth-login-btn"),
        logoutBtn: document.getElementById("auth-logout-btn"),
    };
}

function getNextPath() {
    return `${globalThis.location.pathname}${globalThis.location.search}`;
}

function setUiState(authenticated, userData) {
    const {wrapper, username} = getElements();
    if (!wrapper) {
        return;
    }

    if (authenticated && userData) {
        const displayName = userData.full_name || userData.username || userData.email || userData.id || "user";
        username.textContent = displayName;
        wrapper.classList.add("logged-in");
        currentUser = userData;
    } else {
        username.textContent = "";
        wrapper.classList.remove("logged-in");
        currentUser = null;
    }

}

async function refreshAuthState() {
    const baseUrl = getBaseUrl();
    try {
        const response = await fetch(`${baseUrl}/auth/me`, {
            method: "GET",
            credentials: "same-origin",
        });

        if (!response.ok) {
            isAuthenticated = false;
            currentUser = null;
            setUiState(false, null);
            return;
        }

        const payload = await response.json();
        isAuthenticated = Boolean(payload?.authenticated);
        setUiState(isAuthenticated, payload?.user);
        authListeners.forEach(cb => cb(isAuthenticated));
    } catch {
        isAuthenticated = false;
        currentUser = null;
        setUiState(false, null);
        authListeners.forEach(cb => cb(false));
    }
}

async function handleLogin() {
    const baseUrl = getBaseUrl();
    const loginUrl = `${baseUrl}/auth/login?next=${encodeURIComponent(getNextPath())}`;
    globalThis.location.assign(loginUrl);
}

async function handleLogout() {
    const baseUrl = getBaseUrl();
    await fetch(`${baseUrl}/auth/logout`, {
        method: "POST",
        credentials: "same-origin",
    });
    isAuthenticated = false;
    currentUser = null;
    setUiState(false, null);
    authListeners.forEach(cb => cb(false));
}

async function initAuthControls() {
    const url = new URL(globalThis.location.href);
    if (url.searchParams.get("auth_error") === "not_allowed") {
        showError("Access denied. Your account is not listed in messenger.users.");
        url.searchParams.delete("auth_error");
        globalThis.history.replaceState(globalThis.history.state, "", url);
    }

    const {loginBtn, logoutBtn} = getElements();
    if (!loginBtn || !logoutBtn) {
        return;
    }

    loginBtn.addEventListener("click", handleLogin);
    logoutBtn.addEventListener("click", handleLogout);

    await refreshAuthState();
}

function getIsAuthenticated() {
    return isAuthenticated;
}

function onAuthChange(callback) {
    authListeners.push(callback);
}

function getCurrentUser() {
    return currentUser;
}

export {initAuthControls, getIsAuthenticated, getCurrentUser, onAuthChange};
