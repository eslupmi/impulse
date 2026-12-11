import {getBaseUrl} from "./utils.js";

let isAuthenticated = false;
let currentUser = null;
const authListeners = [];
const authElementEvent = "impulse-auth-change";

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
    } else {
        username.textContent = "";
        wrapper.classList.remove("logged-in");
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
            setAuthState(false, null);
            return;
        }

        const payload = await response.json();
        setAuthState(Boolean(payload?.authenticated), payload?.user);
    } catch {
        setAuthState(false, null);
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
    setAuthState(false, null);
}

async function initAuthControls() {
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

function bindAuthElement(element, update) {
    element.dataset.authBound = "";
    element.addEventListener(authElementEvent, () => update(isAuthenticated));
    update(isAuthenticated);
}

function syncAuthElements(root = document) {
    root.querySelectorAll("[data-auth-bound]").forEach(element => element.dispatchEvent(new Event(authElementEvent)));
}

function setAuthState(authenticated, user) {
    isAuthenticated = authenticated;
    currentUser = authenticated ? user ?? null : null;
    setUiState(authenticated, user);
    authListeners.forEach(callback => callback(authenticated));
    syncAuthElements();
}

function getCurrentUser() {
    return currentUser;
}

export {initAuthControls, getIsAuthenticated, getCurrentUser, onAuthChange, bindAuthElement, syncAuthElements};
