"""Run with python tests/alert_freeze_browser.py --chrome /path/to/chrome."""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

import httpx
import uvicorn
from websockets.sync.client import connect

PREFIX = "/fixture"
OPTIONS = ".freeze-popup-option"
ROW = ".tabulator-row"
ALERT_BUTTON = ".alert-freeze-btn"
INCIDENT_BUTTON = ".action-btn-freeze"


def wait_for(check, description, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            value = check()
        except (OSError, httpx.RequestError):
            value = None
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError(f"Timed out waiting for {description}")


class Browser:
    def __init__(self, connection):
        self.connection = connection
        self.next_id = 0
        self.freeze_requests = []

    def send(self, method, **params):
        self.next_id += 1
        self.connection.send(json.dumps({"id": self.next_id, "method": method, "params": params}))
        while True:
            reply = json.loads(self.connection.recv(timeout=10))
            if reply.get("method") == "Network.requestWillBeSent":
                request = reply["params"]["request"]
                if request["url"].endswith("/freeze"):
                    self.freeze_requests.append((request["url"], json.loads(request["postData"])))
            if reply.get("id") == self.next_id:
                assert "error" not in reply, reply
                return reply["result"]

    def evaluate(self, expression):
        reply = self.send("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
        assert "exceptionDetails" not in reply, reply
        return reply["result"].get("value")

    def click(self, selector):
        selected = f"document.querySelector({json.dumps(selector)})"
        center = self.evaluate(f"""(() => {{
            const target = {selected};
            if (!target) return null;
            target.scrollIntoView({{block: "nearest", inline: "nearest"}});
            const rect = target.getBoundingClientRect();
            const x = rect.left + rect.width / 2;
            const y = rect.top + rect.height / 2;
            return target.contains(document.elementFromPoint(x, y)) ? [x, y] : null;
        }})()""")
        assert center, f"{selector} cannot be clicked in the viewport"
        x, y = center
        for event in ("mousePressed", "mouseReleased"):
            self.send("Input.dispatchMouseEvent", type=event, x=x, y=y, button="left", clickCount=1)

    def key(self, name, code):
        params = {"key": name, "code": name, "windowsVirtualKeyCode": code, "nativeVirtualKeyCode": code}
        text = {"text": "\r"} if name == "Enter" else {}
        self.send("Input.dispatchKeyEvent", type="keyDown", **params, **text)
        self.send("Input.dispatchKeyEvent", type="keyUp", **params)

    def viewport(self, width, height):
        self.send("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)


def browser_workflow(browser, base, cookie, http, messenger):
    browser.send("Network.enable")
    assert browser.send("Network.setCookie", url=base + "/", name=cookie[0], value=cookie[1],
                        path=PREFIX, httpOnly=True)["success"]
    browser.viewport(390, 800)
    browser.send("Page.navigate", url=base + "/")
    wait_for(lambda: browser.evaluate(f"Boolean(document.querySelector('{ROW}[aria-expanded]'))"), "incident row")
    browser.evaluate(f"document.querySelector('{ROW}').focus()")
    browser.key("Enter", 13)
    wait_for(lambda: browser.evaluate(f"document.querySelector('{ROW}').getAttribute('aria-expanded') === 'true'"),
             "expanded row")
    wait_for(lambda: browser.evaluate(f"document.querySelector('{ALERT_BUTTON}')?.disabled === false"), "alert actions")

    # Still Monday, January 31 in the user's time zone.
    browser.evaluate("luxon.Settings.now = () => Date.parse('2084-02-01T03:30:00Z')")
    browser.click(ALERT_BUTTON)
    assert browser.evaluate(f"document.activeElement.matches('{OPTIONS}') && document.activeElement.tagName === 'BUTTON'")
    browser.key("Tab", 9)
    assert browser.evaluate("document.activeElement.textContent === 'Next Monday'")
    browser.key("Escape", 27)
    assert browser.evaluate(f"document.activeElement.matches('{ALERT_BUTTON}') && !document.querySelector('{OPTIONS}')")
    assert browser.evaluate("innerWidth === 390")
    browser.click(ALERT_BUTTON)
    browser.key("Enter", 13)
    wait_for(lambda: browser.evaluate(f"Boolean(document.querySelector('{ALERT_BUTTON}.active'))"),
             "keyboard activation of a freeze preset")
    alert_url, body = browser.freeze_requests[-1]
    assert alert_url.endswith("/alerts/a/freeze") and body == {"until": "2084-02-01T16:15:00.000Z"}
    browser.click(ALERT_BUTTON + ".active")
    wait_for(lambda: browser.evaluate(f"!document.querySelector('{ALERT_BUTTON}.active')"), "keyboard test cleanup")

    browser.click(ALERT_BUTTON)
    browser.click(OPTIONS)
    wait_for(lambda: browser.evaluate(f"document.querySelector('{ALERT_BUTTON}.active')?.title.startsWith('Alert frozen until')"),
             "frozen alert from WebSocket")
    print("390px: native preset buttons, Tab, Escape and Enter, pointer freeze and WebSocket expiry title")

    post_alert(http, ("b", "c"))
    wait_for(lambda: browser.evaluate("document.querySelectorAll('.alert-header .status-badge').length === 2"),
             "replacement payload")
    assert browser.evaluate(f"""(() => {{
        const saved = document.querySelector("{ALERT_BUTTON}.active")?.closest(".alert-info-block");
        return saved?.textContent.includes("instance-a") && saved.textContent.includes("west");
    }})()"""), "Saved frozen alert labels must survive a different current common label"
    browser.click(ALERT_BUTTON + ".active")
    wait_for(lambda: browser.evaluate(f"!document.querySelector('{ALERT_BUTTON}.active')"), "unfreeze of missing alert")
    assert browser.evaluate("!document.querySelector('.alerts-wrapper').textContent.includes('instance-a')")
    assert browser.evaluate(f"document.querySelector('{ROW}').getAttribute('aria-expanded') === 'true'")
    print("390px: disappearing alert retains saved label and can be unfrozen without collapsing the row")

    # The UI-only provider has no network effects, but the normal incident
    # freeze handler requires messaging and an assignable actor.
    user = messenger.create_user("tester", {"id": "fixture-tester", "username": "tester", "exists": True})
    messenger.users.add_user("fixture-tester", user)
    messenger.provider.descriptor = replace(messenger.provider.descriptor, messaging_enabled=True)
    browser.viewport(1280, 800)
    browser.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    wait_for(lambda: browser.evaluate(f"document.querySelector('{INCIDENT_BUTTON}')?.disabled === false"),
             "whole incident action")
    browser.click(INCIDENT_BUTTON)
    wait_for(lambda: browser.evaluate(f"Boolean(document.querySelector('{OPTIONS}'))"), "whole incident preset menu")
    browser.click(OPTIONS + ":nth-of-type(3)")
    wait_for(lambda: browser.evaluate(f"document.querySelector('{INCIDENT_BUTTON}')?.title.startsWith('Frozen until')"),
             "whole incident freeze")
    url, body = browser.freeze_requests[-1]
    assert url.startswith(base + "/api/incidents/") and url == alert_url.split("/alerts/")[0] + "/freeze"
    assert body == {"until": "2084-02-29T16:15:00.000Z"}
    browser.click(INCIDENT_BUTTON)
    wait_for(lambda: browser.evaluate(f"document.querySelector('{INCIDENT_BUTTON}')?.title === 'Freeze'"),
             "whole incident unfreeze")
    print("1280px: whole-incident freeze and unfreeze still use the shared preset picker")


def post_alert(http, fingerprints):
    names = {"alertname": "FreezeFixture"}
    zones = {"a": "west", "b": "east", "c": "east"}
    now = datetime.now(UTC).isoformat()
    payload = {
        "groupLabels": names,
        "commonLabels": {**names, **({"zone": "east"} if "a" not in fingerprints else {})},
        "commonAnnotations": {},
        "status": "firing",
        "alerts": [
            {"fingerprint": fingerprint, "status": "firing", "startsAt": now,
             "endsAt": "0001-01-01T00:00:00Z", "generatorURL": "https://example.test/",
             "labels": {**names, "instance": f"instance-{fingerprint}", "zone": zones[fingerprint]}}
            for fingerprint in fingerprints
        ],
    }
    http.post("/", json=payload).raise_for_status()


def exercise(lab, chrome):
    repo = Path(__file__).resolve().parents[1]
    for name in ("app", "community", "impulse_messenger_api", "static", "templates"):
        shutil.copytree(repo / name, lab / name, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(repo / "main.py", lab / "main.py")
    (lab / "impulse.yml").write_text("""general:
  workday_start: "08:15"
messenger:
  type: none
incident:
  notifications:
    new_firing: false
    partial_resolved: false
    status_update: false
    freeze: false
    unfreeze: false
ui:
  columns:
  - name: alertname
    header: Alertname
    value: payload.commonLabels.alertname
""", encoding="utf-8")
    os.chdir(lab)
    sys.path.insert(0, str(lab))
    sys.dont_write_bytecode = True
    os.environ.update(STORAGE_BACKEND="filesystem", DATA_PATH="./data", CONFIG_PATH="./",
                      DEV_EDITION="community", HTTP_PREFIX=PREFIX, AUTH_COOKIE_SECURE="false",
                      DEV_CUSTOM_FREEZE_TIME="")

    from app.ui.authentication.models.auth_session import AuthSession
    from app.ui.authentication.models.auth_user import AuthUser
    from main import app

    manager = app.state.auth_manager
    now = datetime.now(UTC)
    user_id = "fixture-tester"
    token = "2" * 64
    manager._configured_users[user_id] = AuthUser(id=user_id, username="tester", messenger="none",
                                                  timezone="America/Los_Angeles")
    manager.session_store.save_session(AuthSession(session_id=token, user_id=user_id, created_at=now,
                                                    expires_at=now + timedelta(hours=1)))
    profile = lab / "chrome"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        runner = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        runner.start()
        base = f"http://127.0.0.1:{port}{PREFIX}"
        try:
            with httpx.Client(base_url=base, timeout=3, trust_env=False) as http:
                wait_for(lambda: http.get("/readyz").status_code == 200, "isolated IMPulse")
                post_alert(http, ("a", "b", "c"))
                args = [chrome, "--headless", "--disable-gpu", "--disable-background-networking",
                        "--no-first-run", "--no-default-browser-check", "--no-proxy-server",
                        "--remote-debugging-port=0", f"--user-data-dir={profile}", "about:blank"]
                with (lab / "chrome.log").open("w", encoding="utf-8") as log:
                    browser_process = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT)
                    try:
                        devtools = wait_for(lambda: (profile / "DevToolsActivePort").read_text().splitlines()[0],
                                            "Chrome DevTools")
                        with httpx.Client(trust_env=False, timeout=3) as devtools_http:
                            page = devtools_http.get(f"http://127.0.0.1:{devtools}/json/list").json()[0]
                        with connect(page["webSocketDebuggerUrl"]) as ws:
                            browser_workflow(Browser(ws), base, (manager.session_cookie_name, token), http, app.state.messenger)
                    finally:
                        browser_process.terminate()
                        browser_process.wait(timeout=5)
        finally:
            server.should_exit = True
            runner.join(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", required=True, help="Path to a local Chrome or Chromium binary")
    args = parser.parse_args()
    chrome = str(Path(args.chrome).resolve(strict=True))
    initial_dir = Path.cwd()
    with TemporaryDirectory(prefix="impulse-alert-freeze-") as directory:
        try:
            exercise(Path(directory), chrome)
        finally:
            os.chdir(initial_dir)


if __name__ == "__main__":
    main()
