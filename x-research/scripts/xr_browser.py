"""Owner of the x-research browser. Started detached by xr.py; do not run by hand.

Runs under the x-research venv (CloakBrowser + Playwright). It starts the
OpenCLI Bridge daemon if none is running, opens CloakBrowser on the saved
profile with the OpenCLI extension, restores saved X cookies, records which
Bridge context is this browser, then keeps it alive until it is idle, asked to
stop, or closed. X cookies are saved to session.json while it runs.

No remote-debugging port is opened: Playwright talks to the browser over a pipe,
so no other local program can drive the logged-in session.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import xr_common as c  # noqa: E402

X_DOMAINS = ("x.com", "twitter.com")
COOKIE_KEYS = ("name", "value", "domain", "path", "expires", "httpOnly", "secure", "sameSite")


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def is_x_cookie(cookie: dict) -> bool:
    domain = str(cookie.get("domain", "")).lower().lstrip(".")
    return any(domain == d or domain.endswith("." + d) for d in X_DOMAINS)


def save_cookies(ctx) -> None:
    try:
        cookies = [ck for ck in ctx.cookies() if is_x_cookie(ck)]
    except Exception:
        return
    c.write_private(c.SESSION_FILE, json.dumps({"cookies": cookies}))


def restore_cookies(ctx) -> int:
    try:
        saved = json.loads(c.SESSION_FILE.read_text("utf-8")).get("cookies", [])
    except (OSError, ValueError):
        return 0
    have = {(ck["name"], ck["domain"], ck.get("path", "/")) for ck in ctx.cookies()}
    now = time.time()
    missing = []
    for row in saved:
        if not isinstance(row, dict) or not row.get("name") or not row.get("domain") or not is_x_cookie(row):
            continue
        if (row["name"], row["domain"], row.get("path", "/")) in have:
            continue
        expires = row.get("expires", -1)
        if isinstance(expires, (int, float)) and 0 < expires <= now:
            continue
        ck = {k: row[k] for k in COOKIE_KEYS if k in row}
        if not isinstance(ck.get("expires"), (int, float)) or ck["expires"] <= 0:
            ck.pop("expires", None)
        if ck.get("sameSite") not in ("Strict", "Lax", "None"):
            ck.pop("sameSite", None)
        missing.append(ck)
    if missing:
        ctx.add_cookies(missing)
    return len(missing)


def start_bridge():
    """Start OpenCLI's Bridge daemon unless one is already answering. Returns our child or None."""
    if c.bridge_status():
        return None
    node, _main, daemon = c.opencli_paths()
    proc = subprocess.Popen([node, str(daemon)], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=c.NO_WINDOW)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if c.bridge_status():
            return proc
        if proc.poll() is not None:
            break
        time.sleep(0.2)
    proc.terminate()
    raise RuntimeError("OpenCLI Bridge daemon did not start")


def wait_for_context(before: set, known) -> str | None:
    """The Bridge context that appears after launch is this browser's extension."""
    deadline = time.monotonic() + c.START_WAIT
    while time.monotonic() < deadline:
        now = c.connected_contexts()
        if known and known in now:
            return known
        new = [x for x in now if x not in before]
        if len(new) == 1:
            return new[0]
        time.sleep(0.5)
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--url", default="about:blank")
    ns = ap.parse_args()
    headless = not ns.headed

    lock = c.try_lock(c.OWNER_LOCK)
    if lock is None:
        log("another owner is running")
        return 1
    c.STOP_FILE.unlink(missing_ok=True)
    known = c.read_state().get("last_context")
    state = {"pid": os.getpid(), "headless": headless, "started": time.time(),
             "ready": False, "context": None, "last_context": known}
    c.write_state(state)
    c.touch_last_used()

    bridge = ctx = None
    reason = "unknown"
    try:
        bridge = start_bridge()
        before = set(c.connected_contexts())

        from cloakbrowser import launch_persistent_context

        ctx = launch_persistent_context(
            str(c.PROFILE_DIR), headless=headless, locale="en-US",
            extension_paths=[str(c.EXTENSION_DIR)],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        restored = restore_cookies(ctx)
        log(f"browser open (headless={headless}); restored {restored} X cookies")
        if ns.url != "about:blank":
            page.goto(ns.url, wait_until="domcontentloaded", timeout=30000)

        context = wait_for_context(before, known)
        if not context:
            reason = "OpenCLI extension did not connect"
            log(reason)
            return 1
        state.update(ready=True, context=context, last_context=context)
        c.write_state(state)
        log(f"ready, bridge context {context}")

        save_every = 3.0 if not headless else 30.0
        idle_limit = c.IDLE_HEADED if not headless else c.IDLE_HEADLESS
        last_save = time.monotonic()
        while True:
            if c.STOP_FILE.exists():
                reason = "stop requested"
                break
            if time.time() - c.last_used() > idle_limit:
                reason = "idle"
                break
            if bridge is not None and bridge.poll() is not None:
                reason = "bridge exited"
                break
            if time.monotonic() - last_save >= save_every:
                save_cookies(ctx)
                last_save = time.monotonic()
            try:
                ctx.wait_for_event("close", timeout=2000)
                reason = "browser closed"
                ctx = None
                break
            except Exception as exc:  # Playwright TimeoutError means it is still open
                if type(exc).__name__ != "TimeoutError":
                    reason = f"browser error: {exc}"
                    break
        return 0
    except Exception as exc:
        reason = f"failed: {exc}"
        log(reason)
        return 1
    finally:
        if ctx is not None:
            save_cookies(ctx)
            try:
                ctx.close()
            except Exception:
                pass
        if bridge is not None and bridge.poll() is None:
            bridge.terminate()
            try:
                bridge.wait(timeout=5)
            except subprocess.TimeoutExpired:
                bridge.kill()
        last = c.read_state().get("last_context")
        c.write_state({"ready": False, "last_context": last, "stopped": time.time(), "reason": reason})
        c.STOP_FILE.unlink(missing_ok=True)
        log(f"closed: {reason}")
        c.unlock(lock)


if __name__ == "__main__":
    sys.exit(main())
