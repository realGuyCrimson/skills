"""Paths, state, locks and OpenCLI Bridge helpers shared by xr.py and xr_browser.py (stdlib only)."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HOME = Path(os.environ.get("X_RESEARCH_HOME") or Path.home() / ".x-research")
BROWSER_DIR = HOME / "browser"
PROFILE_DIR = BROWSER_DIR / "profile"
EXTENSION_DIR = BROWSER_DIR / "extension"
SESSION_FILE = BROWSER_DIR / "session.json"
STATE_FILE = BROWSER_DIR / "state.json"
LAST_USED_FILE = BROWSER_DIR / "last_used"
STOP_FILE = BROWSER_DIR / "stop.request"
OWNER_LOCK = BROWSER_DIR / "owner.lock"
COMMAND_LOCK = BROWSER_DIR / "command.lock"
LOG_FILE = BROWSER_DIR / "browser.log"
PACE_FILE = BROWSER_DIR / "last_search"
CLOAK_DIR = HOME / "cloak-binaries"
VENV_PY = HOME / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
OPENCLI_PKG = HOME / "opencli" / "node_modules" / "@jackwener" / "opencli"

BRIDGE_URL = "http://127.0.0.1:19825"
START_WAIT = 90.0          # cold start to "extension connected"
IDLE_HEADLESS = 600.0      # close after 10 minutes without a command
IDLE_HEADED = 1800.0       # a login window stays up to 30 minutes
SEARCH_GAP = 10.0          # seconds between two searches, to keep X's risk checks calm
# Windows: start console children (python, node) with no console window. 0 elsewhere.
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def missing_pieces() -> list[str]:
    need = {
        "browser profile": PROFILE_DIR,
        "OpenCLI extension": EXTENSION_DIR / "manifest.json",
        "CloakBrowser binaries": CLOAK_DIR,
        "Python env (CloakBrowser + Playwright)": VENV_PY,
        "OpenCLI package": OPENCLI_PKG / "dist" / "src" / "main.js",
    }
    out = [name for name, path in need.items() if not path.exists()]
    if not (os.environ.get("X_RESEARCH_NODE") or shutil.which("node")):
        out.append("Node.js (node on PATH)")
    return out


def opencli_paths() -> tuple[str, Path, Path]:
    node = os.environ.get("X_RESEARCH_NODE") or shutil.which("node") or "node"
    return node, OPENCLI_PKG / "dist" / "src" / "main.js", OPENCLI_PKG / "dist" / "src" / "daemon.js"


def write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix="." + path.name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    if os.name != "nt":
        os.chmod(path, 0o600)


def read_state() -> dict:
    try:
        value = json.loads(STATE_FILE.read_text("utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(state: dict) -> None:
    write_private(STATE_FILE, json.dumps(state))


def touch_last_used() -> None:
    LAST_USED_FILE.parent.mkdir(parents=True, exist_ok=True)
    LAST_USED_FILE.write_text(str(time.time()), encoding="utf-8")


def last_used() -> float:
    try:
        return float(LAST_USED_FILE.read_text("utf-8").strip() or 0)
    except (OSError, ValueError):
        return 0.0


# One OS-level byte lock per file. Released automatically if the process dies.
def try_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+b")
    if fh.tell() == 0:
        fh.write(b"0")
        fh.flush()
    fh.seek(0)
    try:
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def unlock(fh) -> None:
    if fh is None:
        return
    try:
        fh.seek(0)
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()


def wait_lock(path: Path, seconds: float):
    deadline = time.monotonic() + seconds
    while True:
        fh = try_lock(path)
        if fh is not None or time.monotonic() >= deadline:
            return fh
        time.sleep(0.2)


def owner_running() -> bool:
    fh = try_lock(OWNER_LOCK)
    if fh is None:
        return True
    unlock(fh)
    return False


def bridge_status() -> dict:
    req = urllib.request.Request(BRIDGE_URL + "/status", headers={"X-OpenCLI": "1"})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=1) as resp:
            value = json.loads(resp.read(256 * 1024))
        return value if isinstance(value, dict) and value.get("ok") else {}
    except (OSError, ValueError):
        return {}


def connected_contexts() -> list[str]:
    return [p.get("contextId") for p in bridge_status().get("profiles", [])
            if p.get("extensionConnected") and p.get("contextId")]
