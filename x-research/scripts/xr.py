"""x-research: read-only X (Twitter) research through a logged-in dedicated browser.

Usage (any Python 3.9+; the browser side runs in ~/.x-research/venv):
  xr.py search "<query>" [--limit 20] [--days 30] [--latest] [--from USER]
                         [--exclude replies|retweets|media|links] [--top N]
  xr.py tweets <handle> [--limit 20] [--top N]
  xr.py thread <post id or URL> [--limit 50] [--top N]
  xr.py profile [<handle>]
  xr.py article <post id or URL>
  xr.py trending [--limit 20]
  xr.py status [--check]   runtime state; --check also confirms the X login
  xr.py stop               close the browser now (it also closes after 10 idle minutes)
  xr.py login              open a visible window so the USER can sign in to X

Prints one JSON object: {"ok": true, "items": [...]} or {"ok": false, "error": {code, message, hint}}.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import xr_common as c  # noqa: E402

HINTS = {
    "NEED_LOGIN": "X is not signed in. Tell the user; only if they ask, run `xr.py login` (the one command that "
                  "opens a window) and let THEM sign in, then `xr.py stop`. Never type credentials for them.",
    "RATE_LIMITED": "X rate-limited this account. Stop X lookups for this task; do not retry in a loop.",
    "BLOCKED": "X wants a verification or CAPTCHA. Stop; only the user can resolve it, through `xr.py login` "
               "if they ask for it.",
    "NOT_FOUND": "Nothing there: check the handle, post id or query.",
    "BAD_INPUT": "Fix the arguments (see `xr.py -h`) and retry once.",
    "NEED_SETUP": "A runtime piece is missing or the browser would not start; see reference/setup.md in this skill.",
    "BUSY": "Another x-research command held the browser for 2 minutes; retry later.",
    "TIMEOUT": "The command timed out once; retry at most once, then report the gap.",
    "FAILED": "X or OpenCLI failed in an unexpected way; report the gap rather than retrying in a loop.",
}


class XrError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def emit(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False))


def fail(code: str, message: str, **extra) -> int:
    emit({"ok": False, "error": {"code": code, "message": message[:600], "hint": HINTS.get(code, "")}, **extra})
    return 1


# ── browser lifecycle ────────────────────────────────────────────────────────

def spawn_owner(headed: bool = False, url: str = "about:blank") -> None:
    c.BROWSER_DIR.mkdir(parents=True, exist_ok=True)
    argv = [str(c.VENV_PY), str(Path(__file__).with_name("xr_browser.py"))]
    if headed:
        argv += ["--headed", "--url", url]
    env = {**os.environ, "CLOAKBROWSER_CACHE_DIR": str(c.CLOAK_DIR), "CLOAKBROWSER_AUTO_UPDATE": "false"}
    kwargs = {"cwd": str(c.BROWSER_DIR), "env": env, "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        # A hidden console (not DETACHED_PROCESS): the owner's own children (Playwright's
        # driver, the Bridge daemon) inherit it, so none of them can open a console window.
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | c.NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    log = open(c.LOG_FILE, "wb")
    subprocess.Popen(argv, stdout=log, stderr=log, close_fds=True, **kwargs)
    log.close()


def log_tail() -> str:
    try:
        lines = c.LOG_FILE.read_text("utf-8", "replace").strip().splitlines()
        return lines[-1][:300] if lines else ""
    except OSError:
        return ""


def wait_ready(deadline: float) -> str:
    started = time.monotonic()
    while time.monotonic() < deadline:
        st = c.read_state()
        ctx = st.get("context")
        if st.get("ready") and ctx and ctx in c.connected_contexts():
            return ctx
        # The owner takes its lock right away; a free lock after a grace period means it exited.
        if time.monotonic() - started > 3 and not c.owner_running():
            raise XrError("NEED_SETUP", "the x-research browser exited during startup: " + log_tail())
        time.sleep(0.5)
    raise XrError("NEED_SETUP", "the x-research browser did not become ready: " + log_tail())


def ensure_browser() -> str:
    missing = c.missing_pieces()
    if missing:
        raise XrError("NEED_SETUP", "missing: " + ", ".join(missing))
    if not c.owner_running():
        spawn_owner()
    elif c.read_state().get("headless") is False:
        # Research always runs without a window; the only visible browser is the user's sign-in.
        raise XrError("NEED_LOGIN", "the X sign-in window is still open; research waits until the user "
                      "finishes and `xr.py stop` closes it")
    return wait_ready(time.monotonic() + c.START_WAIT + 30)


def stop_browser(wait: float = 30.0) -> bool:
    if not c.owner_running():
        return True
    c.STOP_FILE.parent.mkdir(parents=True, exist_ok=True)
    c.STOP_FILE.write_text("stop", encoding="utf-8")
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if not c.owner_running():
            return True
        time.sleep(0.3)
    return False


# ── OpenCLI calls ────────────────────────────────────────────────────────────

def classify(text: str) -> XrError:
    m = re.search(r"(?m)^ok: false\s*$", text)
    block = text[m.start():] if m else text
    code_m = re.search(r"(?m)^\s+code:\s*['\"]?([A-Za-z_]+)", block)
    msg_m = re.search(r"(?m)^\s+message:\s*(.+)$", block)
    code = (code_m.group(1) if code_m else "").upper()
    message = (msg_m.group(1).strip().strip("'\"") if msg_m else block.strip()) or "OpenCLI failed"
    low = message.lower()
    if code in {"ACCOUNT_RISK", "CAPTCHA_REQUIRED"} or any(w in low for w in ("captcha", "verify you", "unusual activity", "account_risk")):
        return XrError("BLOCKED", message)
    if "RATE" in code or any(w in low for w in ("http 429", "too many requests", "rate limit")):
        return XrError("RATE_LIMITED", message)
    if "TIMEOUT" in code or "timed out" in low:
        return XrError("TIMEOUT", message)
    if "ARGUMENT" in code or "USAGE" in code:
        return XrError("BAD_INPUT", message)
    if not re.search(r"\bHTTP 404\b", message, re.I) and (
            "AUTH" in code or "LOGIN" in code or any(w in low for w in ("log in", "logged in", "login", "sign in", "http 401", "ct0"))):
        return XrError("NEED_LOGIN", message)
    if "EMPTY" in code or "NOT_FOUND" in code or any(w in low for w in ("not found", "no recent tweets", "does not exist")):
        return XrError("NOT_FOUND", message)
    return XrError("FAILED", message)


def opencli(args: list[str], context: str, timeout: float):
    node, main, _ = c.opencli_paths()
    env = {**os.environ, "OPENCLI_PROFILE": context, "OPENCLI_WINDOW": "background"}
    env.pop("OPENCLI_CDP_ENDPOINT", None)
    try:
        p = subprocess.run([node, str(main), "twitter", *args, "-f", "json"], capture_output=True,
                           timeout=timeout, env=env, stdin=subprocess.DEVNULL, creationflags=c.NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise XrError("TIMEOUT", f"OpenCLI did not answer within {timeout:.0f}s") from None
    out = p.stdout.decode("utf-8", "replace")
    err = p.stderr.decode("utf-8", "replace")
    try:
        data = json.loads(out)
    except ValueError:
        raise classify(out + "\n" + err) from None
    if p.returncode != 0 or (isinstance(data, dict) and data.get("ok") is False):
        raise classify(out + "\n" + err)
    if isinstance(data, dict):
        listed = next((data[k] for k in ("items", "data") if isinstance(data.get(k), list)), None)
        data = listed if listed is not None else [data]
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []


def as_int(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, str) and v.strip().replace(",", "").isdigit():
        return int(v.strip().replace(",", ""))
    return None


def iso(value):
    if not isinstance(value, str):
        return value
    try:
        return dt.datetime.strptime(value, "%a %b %d %H:%M:%S %z %Y").astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return value


def post(row: dict, raw: bool) -> dict:
    author = row.get("author")
    if isinstance(author, dict):
        author = author.get("screen_name") or author.get("username") or author.get("name")
    item = {
        "id": str(row["id"]) if row.get("id") is not None else None,
        "url": row.get("url"),
        "author": author,
        "created_at": iso(row.get("created_at")),
        "text": row.get("text"),
        "likes": as_int(row.get("likes")),
        "reposts": as_int(row.get("retweets", row.get("reposts"))),
        "replies": as_int(row.get("replies")),
        "quotes": as_int(row.get("quotes")),
        "views": as_int(row.get("views")),
    }
    if row.get("quoted_tweet"):
        item["quoted"] = row["quoted_tweet"]
    if raw:
        item["raw"] = row
    return item


def build_args(ns) -> list[str]:
    cmd = ns.cmd
    if cmd == "search":
        query = ns.query
        if ns.days and "since:" not in query:
            since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=ns.days)).strftime("%Y-%m-%d")
            query = f"{query} since:{since}"
        args = ["search", query, "--limit", str(ns.limit), "--product", "live" if ns.latest else "top"]
        if ns.from_user:
            args += ["--from", ns.from_user]
        if ns.exclude:
            args += ["--exclude", ns.exclude]
        if ns.top:
            args += ["--top-by-engagement", str(ns.top)]
        return args
    if cmd == "tweets":
        args = ["tweets", ns.handle.lstrip("@"), "--limit", str(ns.limit)]
        return args + (["--top-by-engagement", str(ns.top)] if ns.top else [])
    if cmd == "thread":
        args = ["thread", ns.target, "--limit", str(ns.limit)]
        return args + (["--top-by-engagement", str(ns.top)] if ns.top else [])
    if cmd == "profile":
        return ["profile"] + ([ns.handle.lstrip("@")] if ns.handle else [])
    if cmd == "article":
        return ["article", ns.target]
    if cmd == "trending":
        return ["trending", "--limit", str(ns.limit)]
    raise XrError("BAD_INPUT", f"unknown command {cmd}")


def run_read(ns) -> int:
    started = time.monotonic()
    lock = c.wait_lock(c.COMMAND_LOCK, 120)
    if lock is None:
        return fail("BUSY", "another x-research command is still running")
    try:
        context = ensure_browser()
        if ns.cmd == "search":
            try:
                gap = c.SEARCH_GAP - (time.time() - float(c.PACE_FILE.read_text("utf-8")))
            except (OSError, ValueError):
                gap = 0
            if gap > 0:
                time.sleep(gap)
        c.touch_last_used()
        try:
            rows = opencli(build_args(ns), context, ns.timeout)
        finally:
            c.touch_last_used()
            if ns.cmd == "search":
                c.PACE_FILE.write_text(str(time.time()), encoding="utf-8")
        tweetlike = ns.cmd in ("search", "tweets", "thread")
        items = [post(r, ns.raw) for r in rows] if tweetlike else rows
        emit({"ok": True, "command": ns.cmd, "count": len(items), "items": items,
              "meta": {"secs": round(time.monotonic() - started, 1)}})
        return 0
    except XrError as e:
        return fail(e.code, e.message)
    finally:
        c.unlock(lock)


# ── admin commands ───────────────────────────────────────────────────────────

def cmd_status(ns) -> int:
    st = c.read_state()
    running = c.owner_running()
    out = {"ok": True, "home": str(c.HOME), "missing": c.missing_pieces(), "running": running,
           "headless": st.get("headless") if running else None,
           "ready": bool(running and st.get("ready")),
           "idle_close_after_s": int(c.IDLE_HEADLESS),
           "last_stop_reason": None if running else st.get("reason")}
    if ns.check and not out["missing"]:
        ns.cmd, ns.handle, ns.raw = "profile", None, False
        lock = c.wait_lock(c.COMMAND_LOCK, 120)
        try:
            context = ensure_browser()
            rows = opencli(["profile"], context, ns.timeout)
            row = rows[0] if rows else {}
            out["logged_in_as"] = row.get("screen_name") or row.get("username") or row.get("name")
        except XrError as e:
            out["login_check"] = {"code": e.code, "message": e.message[:300], "hint": HINTS.get(e.code, "")}
        finally:
            c.unlock(lock)
            c.touch_last_used()
    emit(out)
    return 0


def cmd_stop(_ns) -> int:
    ok = stop_browser()
    emit({"ok": ok, "running": not ok})
    return 0 if ok else 1


def cmd_login(_ns) -> int:
    missing = c.missing_pieces()
    if missing:
        return fail("NEED_SETUP", "missing: " + ", ".join(missing))
    if c.owner_running() and not stop_browser():
        return fail("FAILED", "could not close the running headless browser first")
    spawn_owner(headed=True, url="https://x.com/i/flow/login")
    emit({"ok": True, "message": "A browser window is open at x.com. The USER signs in there (the agent never types "
          "credentials). When they say they are done, run `xr.py stop` so the login is saved; the next command "
          "reopens it headless. The window closes by itself after 30 idle minutes."})
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="xr.py", description="Read-only X research (search, timelines, threads).")
    ap.add_argument("--timeout", type=float, default=120.0, help="seconds per X command (default 120)")
    ap.add_argument("--raw", action="store_true", help="also include every upstream field per post")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search", help="search posts")
    s.add_argument("query")
    s.add_argument("--limit", type=int, default=20)
    s.add_argument("--days", type=int, default=0, help="only posts from the last N days (adds since:)")
    s.add_argument("--latest", action="store_true", help="Latest tab instead of Top")
    s.add_argument("--from", dest="from_user")
    s.add_argument("--exclude", choices=["replies", "retweets", "media", "links"])
    s.add_argument("--top", type=int, default=0, help="re-rank by engagement and keep the top N")
    t = sub.add_parser("tweets", help="a user's recent posts")
    t.add_argument("handle")
    t.add_argument("--limit", type=int, default=20)
    t.add_argument("--top", type=int, default=0)
    th = sub.add_parser("thread", help="a post with its replies")
    th.add_argument("target")
    th.add_argument("--limit", type=int, default=50)
    th.add_argument("--top", type=int, default=0)
    p = sub.add_parser("profile", help="a user's profile (default: the signed-in account)")
    p.add_argument("handle", nargs="?")
    a = sub.add_parser("article", help="an X article (long-form post)")
    a.add_argument("target")
    tr = sub.add_parser("trending", help="trending topics")
    tr.add_argument("--limit", type=int, default=20)
    st = sub.add_parser("status", help="runtime state")
    st.add_argument("--check", action="store_true", help="also confirm the X login (opens the browser)")
    sub.add_parser("stop", help="close the browser")
    sub.add_parser("login", help="open a visible window for the user to sign in")
    ns = ap.parse_args()
    if ns.cmd == "status":
        return cmd_status(ns)
    if ns.cmd == "stop":
        return cmd_stop(ns)
    if ns.cmd == "login":
        return cmd_login(ns)
    return run_read(ns)


if __name__ == "__main__":
    sys.exit(main())
