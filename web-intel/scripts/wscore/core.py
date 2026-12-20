"""wscore.core: config, state, HTTP, helpers, chain runner and output helpers shared by every provider module.

Provider modules do `from .core import *` (core defines __all__
with every public and private name, so helpers like _cap and _err_text come along).
"""

from __future__ import annotations

import argparse  # noqa: F401
import concurrent.futures as cf  # noqa: F401
import datetime as dt
import email.utils
import html
import json
import os
import pathlib
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

try:  # Windows consoles default to cp1252; web text needs UTF-8.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SKILL_DIR = pathlib.Path(__file__).resolve().parents[2]  # .../web-intel (holds .env and .state.json)

ENV_FILE = SKILL_DIR / ".env"

STATE_FILE = SKILL_DIR / ".state.json"

USER_AGENT = "web-intel-skill/1.0"

KEENABLE_APP_TITLE = "claude-code-web-intel-skill"

EXA = "https://api.exa.ai"

FC = "https://api.firecrawl.dev/v2"

CTX = "https://api.context.dev/v1"

TF_AGENT = "https://agent.tinyfish.ai/v1"

TF_SEARCH = "https://api.search.tinyfish.ai"

TF_FETCH = "https://api.fetch.tinyfish.ai"

KEEN = "https://api.keenable.ai/v1"

MONID = "https://api.monid.ai/v1"

PAR = "https://api.parallel.ai/v1"

BRV = "https://api.search.brave.com/res/v1"

TAV = "https://api.tavily.com"

PROVIDERS = ("exa", "parallel", "firecrawl", "context", "tinyfish", "brave", "tavily", "keenable", "monid")

KEY_VARS = {
    "exa": "EXA_API_KEY",
    "parallel": "PARALLEL_API_KEY",
    "firecrawl": "FIRECRAWL_API_KEY",
    "context": "CONTEXT_DEV_API_KEY",
    "tinyfish": "TINYFISH_API_KEY",
    "brave": "BRAVE_SEARCH_API_KEY",
    "tavily": "TAVILY_API_KEY",
    "keenable": "KEENABLE_API_KEY",
    "monid": "MONID_API_KEY",
}

DEFAULT_CHAINS = {
    "search":         ["exa", "parallel", "keenable", "firecrawl", "context", "brave", "tavily", "tinyfish"],
    "search_news":    ["exa", "firecrawl", "tinyfish", "brave", "parallel", "tavily", "context", "keenable"],
    "search_code":    ["exa", "firecrawl", "parallel", "tinyfish", "tavily", "keenable", "context", "brave"],
    "search_papers":  ["exa", "context", "tinyfish", "firecrawl", "parallel", "brave", "tavily", "keenable"],
    "search_as_of":   ["keenable", "exa", "parallel"],
    "search_images":  ["brave", "firecrawl", "parallel"],
    "search_podcasts": ["exa"],
    "search_law":     ["firecrawl", "exa"],
    "places":         ["brave", "parallel", "exa"],
    "shopping":       ["parallel"],
    "flights":        ["parallel"],
    "hotels":         ["parallel"],
    "rich":           ["brave"],
    "price":          ["context"],
    "interact":       ["firecrawl"],
    "search_people":  ["exa", "context", "firecrawl", "parallel", "brave", "tavily", "keenable"],
    "search_company": ["exa", "parallel", "context", "tavily", "firecrawl", "brave", "keenable"],
    "fetch":          ["context", "firecrawl", "tinyfish", "exa", "parallel", "tavily", "keenable"],
    "similar":        ["exa"],
    "answer":         ["exa", "parallel", "context", "brave", "tavily"],
    "map":            ["firecrawl", "context", "tavily"],
    "crawl":          ["firecrawl", "context", "tavily"],
    "agent":          ["tinyfish", "firecrawl"],
    "research":       ["exa", "parallel", "tinyfish", "firecrawl", "tavily", "context", "brave"],
}

TF_PRODUCT = {"search": "search", "fetch": "fetch", "agent": "agent", "extract": "agent", "research": "research"}

NOTES: list[str] = []

_STATE_LOCK = threading.Lock()

def _load_env() -> dict:
    vals: dict = {}
    try:
        lines = ENV_FILE.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return vals
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k.startswith("export "):
            k = k[7:].strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        else:
            v = re.split(r"\s+#", v, maxsplit=1)[0].strip()
        vals[k] = v
    return vals

ENV = _load_env()

def cfg(name: str, default: str = "") -> str:
    """A non-empty value in .env wins; otherwise the process environment; otherwise default."""
    return ENV.get(name) or os.environ.get(name) or default

def has_key(p: str) -> bool:
    return bool(cfg(KEY_VARS[p]))

def keyless_ok() -> bool:
    return cfg("WS_KEENABLE_KEYLESS", "1").strip() not in ("0", "false", "no", "off")

def chain_for(op: str) -> list:
    override = cfg("WS_CHAIN_" + op.upper())
    if override:
        chain = [p.strip().lower() for p in override.split(",") if p.strip()]
        bad = [p for p in chain if p not in PROVIDERS]
        if bad:
            die(f"WS_CHAIN_{op.upper()} has unknown provider(s): {', '.join(bad)}")
        return chain
    return list(DEFAULT_CHAINS[op])

def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)

def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}

def _save_state(st: dict) -> None:
    try:
        STATE_FILE.write_text(json.dumps(st, indent=2), encoding="utf-8")
    except Exception:
        pass

def paused(scope: str):
    """Return the pause record if `scope` (provider or provider:product) is paused for credits."""
    rec = _load_state().get("exhausted", {}).get(scope)
    if not rec:
        return None
    try:
        until = dt.datetime.fromisoformat(rec["until"])
    except Exception:
        return None
    return rec if until > now_utc() else None

def pause_scope(p: str, op: str) -> str:
    if p == "tinyfish":
        if op == "search" or op.startswith("search_"):
            return "tinyfish:search"
        if op in TF_PRODUCT:
            return f"tinyfish:{TF_PRODUCT[op]}"
        if op in ("leads", "dataset", "monitor", "enrich", "enrich_batch", "extract"):
            return "tinyfish:agent"  # wallet-billed professional ops
    if p == "brave" and op in ("answer", "research"):
        return "brave:answers"  # Brave sells Answers as its own plan, with its own monthly credit
    if p == "monid":
        if op in ("people", "people_enrich"):
            return "monid:people"
        if op == "social":
            return "monid:social"
    return p


def is_paused(p: str, op: str):
    return paused(p) or paused(pause_scope(p, op))

def mark_exhausted(scope: str, reason: str, window_seconds: int | None = None) -> str:
    t = now_utc()
    if scope in ("tinyfish:search", "tinyfish:fetch"):
        # TinyFish Hobby (free) plan: an exhausted search/fetch allowance returns 429 even when the wallet has
        # funds (paid search/fetch needs Builder or a FastPass). TinyFish's own pages disagree on the search
        # window (hourly on pricing, daily in limits.md), so use the window the API reports when present,
        # else hourly for search and daily for fetch: a short pause costs one refused call, a long one loses
        # a day. Only the free-allowance error (or a reported window) uses that short pause; every other
        # exhaustion keeps the previous behaviour (paused until 00:05 UTC). Wallet-billed products (agent,
        # research, ...) use the normal cooldown below.
        window = window_seconds
        if isinstance(window, bool):
            window = None
        txt = str(reason or "").lower()
        free_allowance = "free_allowance_exhausted" in txt or (window is not None and window > 0)
        if free_allowance:
            if window is None or window <= 0:
                if "00:00" in txt or "daily" in txt:
                    window = 86400
                elif "hour" in txt:
                    window = 3600
                else:
                    window = 3600 if scope == "tinyfish:search" else 86400
            if window == 3600:
                until = (t + dt.timedelta(hours=1)).replace(minute=5, second=0, microsecond=0)
            elif window >= 86400:
                until = (t + dt.timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
            else:
                until = t + dt.timedelta(seconds=window, minutes=5)
        else:
            until = (t + dt.timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    else:
        try:
            hours = float(cfg("WS_EXHAUSTED_COOLDOWN_HOURS", "12"))
        except ValueError:
            hours = 12.0
        until = t + dt.timedelta(hours=hours)
    with _STATE_LOCK:
        st = _load_state()
        st.setdefault("exhausted", {})[scope] = {
            "until": until.isoformat(timespec="minutes"),
            "since": t.isoformat(timespec="minutes"),
            "reason": reason[:300],
        }
        _save_state(st)
    return until.strftime("%Y-%m-%d %H:%MZ")

def clear_exhausted(which: str | None) -> list:
    with _STATE_LOCK:
        st = _load_state()
        ex = st.get("exhausted", {})
        if which in (None, "all"):
            cleared = list(ex)
            ex.clear()
        else:
            cleared = [k for k in list(ex) if k == which or k.startswith(which + ":")]
            for k in cleared:
                ex.pop(k, None)
        st["exhausted"] = ex
        _save_state(st)
    return cleared

class ProviderError(Exception):
    """kind: nokey | exhausted | auth | forbidden | rate | http | network | timeout | empty | blocked | unsupported"""

    def __init__(self, kind: str, msg: str, status: int | None = None, window_seconds: int | None = None,
                 keyless: bool = False):
        super().__init__(msg)
        self.kind, self.msg, self.status = kind, msg, status
        self.window_seconds = window_seconds
        self.keyless = keyless

class JobPending(Exception):
    def __init__(self, handle: str, status: str):
        super().__init__(handle)
        self.handle, self.status = handle, status

class DryRun(BaseException):
    """Raised after a request has been printed in dry-run mode (WS_DRY_RUN=1). BaseException so no adapter or
    chain runner swallows it; the command layer's main() turns it into a clean exit 0."""


class AllFailed(Exception):
    def __init__(self, attempts: list):
        super().__init__("all providers failed")
        self.attempts = attempts

CREDIT_RE = re.compile(
    r"credit|quota|insufficient|usage[_ ]exceeded|no_more_credits|budget[_ ]exceeded|allowance|"
    r"out of (?:credits|funds)|balance",
    re.I,
)

CREDIT_429_RE = re.compile(r"credit|insufficient|monthly|allowance|quota[_ ]limited", re.I)

DAILY_LIMIT_RE = re.compile(r"daily|per[_ -]?day|\ba\s+day\b|/\s*day\b|free[_ -]?lookups?", re.I)

def _err_text(raw: str) -> str:
    try:
        j = json.loads(raw)
    except Exception:
        return re.sub(r"\s+", " ", raw)[:300]
    parts = []

    def walk(o, depth=0):
        if depth > 3:
            return
        if isinstance(o, dict):
            for k in ("code", "error_code", "errorCode", "tag", "error", "message", "detail", "reason"):
                v = o.get(k)
                if isinstance(v, str) and v and v not in parts:
                    parts.append(v)
                elif isinstance(v, (dict, list)):
                    walk(v, depth + 1)
        elif isinstance(o, list):
            for x in o[:3]:
                walk(x, depth + 1)

    walk(j)
    return (" | ".join(parts) or raw)[:300]

def _json_error_docs(raw):
    """Every dict inside a JSON error body (bounded depth); nothing for a non-JSON string."""
    if not raw or not isinstance(raw, str):
        return
    try:
        j = json.loads(raw)
    except Exception:
        return

    def walk(o, depth=0):
        if depth > 4:
            return
        if isinstance(o, dict):
            yield o
            for v in o.values():
                if isinstance(v, (dict, list)):
                    yield from walk(v, depth + 1)
        elif isinstance(o, list):
            for v in o[:5]:
                if isinstance(v, (dict, list)):
                    yield from walk(v, depth + 1)

    yield from walk(j)


def _tinyfish_allowance_details(body: str):
    """(free_allowance_exhausted, window_seconds) from a TinyFish 429 error body.

    TinyFish's daily free allowance error on Hobby is 429 RATE_LIMIT_EXCEEDED with
    details.reason "free_allowance_exhausted" (and details.window_seconds); the per-minute limit is a 429
    with details.limit instead. See docs.tinyfish.ai/error-codes.md#rate_limit_exceeded."""
    exhausted, window = False, None
    if body and "free_allowance_exhausted" in body.lower():
        exhausted = True
    for d in _json_error_docs(body):
        if (str(d.get("reason") or "").lower() == "free_allowance_exhausted"
                or str(d.get("code") or "").upper() == "FREE_ALLOWANCE_EXHAUSTED"):
            exhausted = True
        window_seconds = d.get("window_seconds")
        if (window is None and window_seconds is not None
                and not isinstance(window_seconds, bool)):
            try:
                n = int(window_seconds)
                if n > 0:
                    window = n
            except (TypeError, ValueError):
                pass
    return exhausted, window


def _tinyfish_per_minute_limit(body: str) -> bool:
    """True when a TinyFish 429 body carries details.limit (the per-minute rate limit)."""
    if not body or not isinstance(body, str):
        return False
    for d in _json_error_docs(body):
        details = d.get("details")
        if isinstance(details, dict) and details.get("limit") is not None:
            return True
    return False


def _tinyfish_error_shape(body: str) -> bool:
    """True for TinyFish's 429 envelope {"error": {"code": "RATE_LIMIT_EXCEEDED", ...}} (when no provider is known)."""
    if not body or not isinstance(body, str):
        return False
    try:
        j = json.loads(body)
    except Exception:
        return False
    e = j.get("error") if isinstance(j, dict) else None
    return isinstance(e, dict) and str(e.get("code") or "").upper() == "RATE_LIMIT_EXCEEDED"


def _status_error(status: int, msg: str, raw: str | None = None, provider: str | None = None) -> ProviderError:
    """Map an HTTP error status to a ProviderError kind (shared by http_json and the SSE reader)."""
    body = raw
    if body is None and isinstance(msg, str) and msg.lstrip()[:1] in "{[":
        body = msg  # callers/tests may hand over the raw JSON body as the message
    is_tinyfish = provider == "tinyfish" or (provider is None and _tinyfish_error_shape(body or ""))
    tf_exhausted, tf_window = _tinyfish_allowance_details(body or "") if is_tinyfish else (False, None)
    if is_tinyfish and isinstance(msg, str) and "free_allowance_exhausted" in msg.lower():
        tf_exhausted = True
    if status in (402, 432, 433):  # 432/433: Tavily plan limit / pay-as-you-go limit exceeded
        return ProviderError("exhausted", msg, status, window_seconds=tf_window)
    if status in (401, 403) and CREDIT_RE.search(msg):
        return ProviderError("exhausted", msg, status, window_seconds=tf_window)
    if status == 401:
        return ProviderError("auth", msg, status)
    if status == 403:
        return ProviderError("forbidden", msg, status)
    if status == 434:  # Tavily: capacity limit (flex tier under load); retry later, not out of credits
        return ProviderError("rate", f"capacity limit (434): {msg}", status)
    if status == 429:
        # TinyFish on the free Hobby plan returns 429 when the hourly/daily free allowance is used up, even
        # if the wallet has funds; details.reason is "free_allowance_exhausted". A per-minute TinyFish 429
        # carries details.limit instead and stays a rate limit.
        if is_tinyfish and tf_exhausted:
            return ProviderError("exhausted", msg, status, window_seconds=tf_window)
        if is_tinyfish and _tinyfish_per_minute_limit(body or ""):
            return ProviderError("rate", msg, status)
        if CREDIT_429_RE.search(msg):
            return ProviderError("exhausted", msg, status, window_seconds=tf_window)
        return ProviderError("rate", msg, status)
    return ProviderError("http", f"HTTP {status}: {msg}", status)

def dry_run() -> bool:
    return cfg("WS_DRY_RUN", "0").strip().lower() in ("1", "true", "yes", "on")


def _dry_run_exit(method: str, url: str, headers: dict, body) -> None:
    """Dry-run mode: print the request that would be sent (secrets redacted) and stop. No network traffic."""
    shown = {k: ("<redacted>" if re.search(r"key|token|authorization|secret", k, re.I) else v) for k, v in headers.items()}
    print(f"# DRY-RUN {method} {url}")
    print(f"# headers: {json.dumps(shown, ensure_ascii=False)}")
    if body is not None:
        print("# body: " + json.dumps(body, ensure_ascii=False, indent=1, default=str))
    raise DryRun()


def http_json(method: str, url: str, *, headers=None, body=None, params=None, timeout: float = 60,
              provider: str | None = None):
    if params:
        clean = {k: v for k, v in params.items() if v is not None and v != "" and v != []}
        url = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode(clean, doseq=True)}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    h = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if data is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    if dry_run():
        _dry_run_exit(method, url, h, body)
    retried = False
    while True:
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        resp_headers = {}
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                status, raw = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, resp_headers = e.code, (e.headers or {})
            try:
                raw = e.read()
            except Exception:
                raw = b""
        except (socket.timeout, TimeoutError):
            raise ProviderError("timeout", f"no response within {timeout:.0f}s")
        except urllib.error.URLError as e:
            if isinstance(e.reason, (socket.timeout, TimeoutError)):
                raise ProviderError("timeout", f"no response within {timeout:.0f}s")
            raise ProviderError("network", str(e.reason))
        except OSError as e:
            raise ProviderError("network", str(e))

        text = raw.decode("utf-8", errors="replace")
        if 200 <= status < 300:
            if not text.strip():
                return {}
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"_text": text}

        msg = _err_text(text) or f"HTTP {status}"
        if status == 429:
            retry_after = resp_headers.get("Retry-After")
            if retry_after and "retry-after" not in msg.lower():
                msg = f"{msg} (Retry-After: {retry_after})"
        err = _status_error(status, msg, text, provider=provider)
        if err.kind == "rate" and not retried and not (status == 429 and DAILY_LIMIT_RE.search(text)):
            retried = True
            try:
                wait = float(resp_headers.get("Retry-After", "2"))
            except (TypeError, ValueError):
                wait = 2.0
            time.sleep(min(max(wait, 1.0), 8.0))
            continue
        if status >= 500 and not retried:
            retried = True
            time.sleep(2)
            continue
        raise err

def sse_json(url: str, *, headers: dict, body: dict, timeout: float):
    """POST a JSON body and yield each parsed `data:` event of the Server-Sent-Events reply (used by Brave Answers)."""
    h = {"User-Agent": USER_AGENT, "Accept": "text/event-stream", "Content-Type": "application/json"}
    h.update(headers or {})
    if dry_run():
        _dry_run_exit("POST", url, h, body)
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=h, method="POST")
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        try:
            raw = e.read().decode("utf-8", errors="replace")
        except Exception:
            raw = ""
        raise _status_error(e.code, _err_text(raw) or f"HTTP {e.code}", raw)
    except (socket.timeout, TimeoutError):
        raise ProviderError("timeout", f"no response within {timeout:.0f}s")
    except urllib.error.URLError as e:
        if isinstance(e.reason, (socket.timeout, TimeoutError)):
            raise ProviderError("timeout", f"no response within {timeout:.0f}s")
        raise ProviderError("network", str(e.reason))
    except OSError as e:
        raise ProviderError("network", str(e))
    try:
        with resp:
            for raw in resp:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    return
                try:
                    yield json.loads(payload)
                except json.JSONDecodeError:
                    continue
    except (socket.timeout, TimeoutError):
        raise ProviderError("timeout", f"stream stalled for {timeout:.0f}s")
    except OSError as e:
        raise ProviderError("network", str(e))

def api(p: str, method: str, url: str, **kw):
    key = cfg(KEY_VARS[p])
    if not key:
        raise ProviderError("nokey", f"{KEY_VARS[p]} is not set in .env")
    bearer = kw.pop("bearer", False)
    extra = kw.pop("headers", None)  # per-call extra headers (merged over the auth header)
    if p == "exa":
        auth = {"x-api-key": key}
    elif p == "parallel":
        # Every Parallel endpoint takes x-api-key except Responses (OpenAI-compatible: Bearer token).
        auth = {"Authorization": f"Bearer {key}"} if bearer else {"x-api-key": key}
    elif p in ("firecrawl", "context", "tavily", "monid"):
        auth = {"Authorization": f"Bearer {key}"}
    elif p == "brave":
        auth = {"X-Subscription-Token": key}
    else:
        auth = {"X-API-Key": key}
    return http_json(method, url, headers={**auth, **(extra or {})}, provider=p, **kw)

REL_RE = re.compile(r"^\s*(\d+)\s*([hdwmy])\s*$", re.I)

def parse_when(s: str | None):
    """'24h', '7d', '2w', '3m' (months), '1y', 'YYYY-MM-DD' or ISO-8601 -> aware UTC datetime."""
    if not s:
        return None
    m = REL_RE.match(s)
    if m:
        n, u = int(m.group(1)), m.group(2).lower()
        delta = {"h": dt.timedelta(hours=n), "d": dt.timedelta(days=n), "w": dt.timedelta(weeks=n),
                 "m": dt.timedelta(days=30 * n), "y": dt.timedelta(days=365 * n)}[u]
        return now_utc() - delta
    try:
        d = dt.datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    except ValueError:
        die(f"Can't parse date {s!r}. Use 24h / 7d / 2w / 3m / 1y or YYYY-MM-DD.")
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)

def iso_z(d: dt.datetime) -> str:
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

def iso_s(d: dt.datetime) -> str:
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def domains(s: str | None) -> list:
    out = []
    for d in (s or "").split(","):
        d = re.sub(r"^https?://", "", d.strip()).strip("/")
        if d:
            out.append(d[4:] if d.startswith("www.") else d)
    return out

def load_json_arg(s: str | None, what: str):
    if not s:
        return None
    try:
        if s.startswith("@"):
            return json.loads(pathlib.Path(s[1:]).read_text(encoding="utf-8-sig"))
        return json.loads(s)
    except (OSError, json.JSONDecodeError) as e:
        die(f"--{what}: not valid JSON ({e}). Pass inline JSON or @path/to/file.json")

def schema_to_template(s):
    """JSON Schema -> example-value template (context.dev's json_format style)."""
    if not isinstance(s, dict):
        return ""
    t = s.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), "string")
    if t == "object" or "properties" in s:
        return {k: schema_to_template(v) for k, v in (s.get("properties") or {}).items()}
    if t == "array":
        return [schema_to_template(s.get("items") or {"type": "string"})]
    return {"number": 0, "integer": 0, "boolean": False}.get(t, "")

def texts(v) -> list:
    """Flatten highlight/passage structures of any provider into a list of strings."""
    out = []
    if isinstance(v, str):
        if v.strip():
            out.append(v.strip())
    elif isinstance(v, list):
        for x in v:
            out.extend(texts(x))
    elif isinstance(v, dict):
        for k in ("text", "highlight", "content", "snippet", "highlights", "passages", "data"):
            if k in v:
                out.extend(texts(v[k]))
                break
    return out

def snip(*vals) -> str:
    for v in vals:
        t = texts(v)
        if t:
            return " … ".join(t)
    return ""

def collapse(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()

BLOCK_RE = re.compile(
    r"captcha|access denied|just a moment|enable javascript|are you (?:a )?(?:robot|human)|attention required|"
    r"verify you are (?:a )?human|request blocked|unusual traffic|checking your browser",
    re.I,
)

def check_content(text: str) -> None:
    t = (text or "").strip()
    if not t:
        raise ProviderError("empty", "no page content returned")
    if len(t) < 800 and BLOCK_RE.search(t):
        raise ProviderError("blocked", "got a bot wall / captcha page: " + collapse(t)[:100])

def norm_url(u: str) -> str:
    try:
        p = urllib.parse.urlsplit(u.strip())
        host = p.netloc.lower()
        host = host[4:] if host.startswith("www.") else host
        q = urllib.parse.urlencode([(k, v) for k, v in urllib.parse.parse_qsl(p.query) if not k.lower().startswith("utm_")])
        return f"{host}{p.path.rstrip('/') or '/'}{'?' + q if q else ''}"
    except Exception:
        return u

def poll(get, done, max_wait: float, interval: float, handle: str):
    start = time.time()
    last_note = start
    while True:
        st = get()
        if done(st):
            return st
        now = time.time()
        if now - start >= max_wait:
            raise JobPending(handle, str(st.get("status", "running")))
        if now - last_note >= 30:
            print(f"… {handle} still {st.get('status', 'running')} ({int(now - start)}s)", file=sys.stderr, flush=True)
            last_note = now
        time.sleep(min(interval, max(1.0, max_wait - (now - start))))

def die(msg: str, code: int = 1):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)

def build_order(op: str, prefer: str | None, only: bool) -> list:
    chain = chain_for(op)
    pref = [p.strip().lower() for p in (prefer or "").split(",") if p.strip()]
    bad = [p for p in pref if p not in PROVIDERS]
    if bad:
        die(f"unknown provider(s): {', '.join(bad)} (choose from {', '.join(PROVIDERS)})")
    if only:
        return pref or chain
    return pref + [p for p in chain if p not in pref]

def unavailable_reason(p: str, op: str):
    if p == "keenable":
        if not has_key(p) and not keyless_ok():
            return ("nokey", "KEENABLE_API_KEY not set and keyless disabled")
        if paused("keenable") and not keyless_ok():
            rec = paused("keenable")
            return ("exhausted", f"out of credits, paused until {rec['until']}")
        return None
    if not has_key(p):
        return ("nokey", f"{KEY_VARS[p]} not set")
    rec = is_paused(p, op)
    if rec:
        return ("exhausted", f"out of credits, paused until {rec['until']}")
    return None

KEYLESS_REGISTRY: dict = {}  # {op: {provider: adapter}}; filled by registry.py from each module's KEYLESS


SEARCH_TYPES = ("news", "code", "papers", "people", "company")


def _keyless_adapter(op: str, p: str):
    """The provider's anonymous adapter for `op`; typed searches (search_news, ...) use the base `search` adapter,
    which checks `a.type` itself and raises `unsupported` for types it cannot serve."""
    table = KEYLESS_REGISTRY.get(op)
    if table is None and op.startswith("search_") and op[7:] in SEARCH_TYPES:
        table = KEYLESS_REGISTRY.get("search")
    return (table or {}).get(p)


def run_chain(op: str, order: list, adapters: dict, call):
    """Try providers in `order`. A provider with no usable key (missing, or paused for credits) still runs when its
    module declares a KEYLESS adapter for this op (anonymous endpoint, separate limits); otherwise it is skipped.
    A failure of the anonymous adapter never pauses the provider's keyed scope."""
    attempts = []
    for p in order:
        fn = adapters.get(p)
        why = unavailable_reason(p, op) if fn else None
        keyless_fn = _keyless_adapter(op, p)
        using_keyless = False
        if keyless_fn and p != "keenable" and (why or fn is None):
            if fn is None or why[0] in ("nokey", "exhausted"):
                NOTES.append(f"{p}: {why[1] if why else 'no keyed adapter'}; using its keyless endpoint")
                fn, why, using_keyless = keyless_fn, None, True
        if fn is None:
            attempts.append((p, "unsupported", f"{p} has no '{op}' capability"))
            continue
        if why:
            attempts.append((p, why[0], why[1]))
            continue
        t0 = time.time()
        try:
            res = call(p, fn)
            return p, res, attempts, time.time() - t0
        except JobPending:
            raise
        except ProviderError as e:
            msg = e.msg
            if e.kind == "exhausted" and p != "keenable" and not using_keyless and not getattr(e, "keyless", False):
                until = mark_exhausted(pause_scope(p, op), e.msg, getattr(e, "window_seconds", None))
                msg = f"out of credits ({e.msg[:120]}); paused until {until}"
            attempts.append((p, e.kind, msg))
        except Exception as e:  # unexpected response shape etc.
            attempts.append((p, "error", f"{type(e).__name__}: {e}"))
    raise AllFailed(attempts)


def attempts_line(attempts: list) -> str:
    return "; ".join(f"{p} ({kind}: {msg[:140]})" for p, kind, msg in attempts)

def print_header(op: str, provider: str, secs: float, attempts: list, extra: str = ""):
    print(f"# {op} via {provider}{' · ' + extra if extra else ''} · {secs:.1f}s")
    if attempts:
        print(f"# tried first: {attempts_line(attempts)}")
    for n in dict.fromkeys(NOTES):
        print(f"# note: {n}")
    NOTES.clear()

def print_all_failed(op: str, attempts: list, as_json: bool):
    if as_json:
        print(json.dumps({"op": op, "ok": False, "attempts": [
            {"provider": p, "kind": k, "message": m} for p, k, m in attempts]}, ensure_ascii=False, indent=1))
    else:
        print(f"# ALL PROVIDERS FAILED for {op}")
        for p, kind, msg in attempts:
            print(f"#   {p}: {kind} - {msg[:200]}")
        for n in dict.fromkeys(NOTES):
            print(f"# note: {n}")
        print("# -> fall back to the native WebSearch / WebFetch tools (or fix keys: wi.py status)")
    sys.exit(2)

def print_pending(e: JobPending, as_json: bool):
    if as_json:
        print(json.dumps({"ok": False, "pending": True, "job": e.handle, "status": e.status}))
    else:
        print(f"# job still {e.status}: {e.handle}")
        print(f"# check again later with:  python3 wi.py job {e.handle}")
    sys.exit(3)

def emit_json(op: str, provider: str, attempts: list, data):
    print(json.dumps({"op": op, "ok": True, "provider": provider,
                      "attempts": [{"provider": p, "kind": k, "message": m} for p, k, m in attempts],
                      "notes": list(dict.fromkeys(NOTES)), "data": data}, ensure_ascii=False, indent=1, default=str))

def _cap(results: list, n: int) -> list:
    seen, out = set(), []
    for r in results:
        k = norm_url(r.get("url") or "")
        if r.get("url") and k not in seen:
            seen.add(k)
            out.append(r)
    return out[:n]

TAG_RE = re.compile(r"</?(?:strong|b|em|i)>", re.I)

ISO_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")

def _plain(s) -> str:
    """Brave wraps matched words in <strong> and HTML-escapes the rest; give back plain text."""
    return html.unescape(TAG_RE.sub("", s or ""))

def _date10(s) -> str:
    """Best-effort YYYY-MM-DD from an ISO or RFC 2822 date string ('' when unknown)."""
    s = (s or "").strip()
    if ISO_DAY_RE.match(s):
        return s[:10]
    try:
        return email.utils.parsedate_to_datetime(s).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return ""

def _host(url: str) -> str:
    h = urllib.parse.urlsplit(url or "").netloc.lower().split(":")[0]
    return h[4:] if h.startswith("www.") else h

def _host_ok(url: str, include, exclude) -> bool:
    """Client-side domain filter (the include/exclude domains are bare hosts, or host/path prefixes)."""
    h = _host(url)

    def on(d):
        d = d.split("/")[0]
        return h == d or h.endswith("." + d)

    if exclude and any(on(d) for d in exclude):
        return False
    return not include or any(on(d) for d in include)

def _goal_with_schema(goal, schema):
    if not schema:
        return goal
    return f"{goal}\nReturn ONLY JSON that matches this JSON Schema: {json.dumps(schema, ensure_ascii=False)}"

def _domain(s):
    u = urllib.parse.urlsplit(s if "://" in s else "https://" + s)
    return (u.hostname or s).removeprefix("www.")

def prune(o, n=300):
    if isinstance(o, str):
        return o if len(o) <= n else o[:n] + f"…(+{len(o) - n} chars)"
    if isinstance(o, list):
        return [prune(x, n) for x in o[:50]]
    if isinstance(o, dict):
        return {k: prune(v, n) for k, v in o.items()}
    return o

def clip(s: str, n: int) -> str:
    if n and n > 0 and len(s) > n:
        return s[:n] + f"\n\n[... truncated: {len(s) - n:,} more chars. Use --max-chars 0 or --save DIR for the full text]"
    return s

def print_results(results: list, a, show_found_by=False):
    long_mode = getattr(a, "content", "") == "text"
    for i, r in enumerate(results, 1):
        print(f"[{i}] {collapse(r.get('title')) or '(untitled)'}")
        print(f"    {r.get('url')}")
        meta = [str(r.get("date") or "")[:10], r.get("author") or "", r.get("extra") or ""]
        if show_found_by:
            meta.append("found by " + ", ".join(r.get("found_by", [])))
        meta = " · ".join(str(m) for m in meta if m)
        if meta:
            print(f"    {meta}")
        s = r.get("snippet") or ""
        if s:
            if long_mode:
                s = re.sub(r"\n{3,}", "\n\n", s.strip())
                s = s if len(s) <= a.snippet_chars else s[:a.snippet_chars] + " …"
                print("    " + s.replace("\n", "\n    "))
            else:
                s = collapse(s)
                print("    " + (s if len(s) <= a.snippet_chars else s[:a.snippet_chars] + " …"))
        print()

def slug(url: str) -> str:
    u = urllib.parse.urlsplit(url)
    s = re.sub(r"[^A-Za-z0-9]+", "-", f"{u.netloc}{u.path}").strip("-")
    return (s[:90] or "page").lower()

def save_page(dirpath: str, url: str, title: str, provider: str, content: str) -> str:
    d = pathlib.Path(dirpath)
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{slug(url)}.md"
    f.write_text(f"<!-- source: {url} | title: {title} | via: {provider} | fetched: {now_utc().isoformat(timespec='seconds')} -->\n\n{content}",
                 encoding="utf-8")
    return str(f)

def output_pages(op, target, p, pages, attempts, secs, a):
    if a.json:
        return emit_json(op, p, attempts, pages)
    print_header(f"{op} {target}", p, secs, attempts, f"{len(pages)} pages")
    total = 0
    for pg in pages:
        content = pg.get("content") or ""
        total += len(content)
        if a.save:
            path = save_page(a.save, pg["url"], pg.get("title") or "", p, content)
            print(f"- {pg['url']}  ({len(content):,} chars) -> {path}")
        else:
            print(f"\n{'=' * 80}\n## {collapse(pg.get('title')) or pg['url']}\n# {pg['url']}\n")
            print(clip(content, a.max_chars))
    if a.save:
        print(f"\n# {len(pages)} pages, {total:,} chars saved under {a.save}")

def print_research(p, res, attempts, secs, a, label):
    if a.json:
        return emit_json("research", p, attempts, res)
    print_header(label, p, secs, attempts, "partial" if res.get("partial") else (res.get("stop") or ""))
    print()
    if res.get("text"):
        print(res["text"].strip())
    if res.get("structured") is not None:
        print("\n## Structured output\n" + json.dumps(res["structured"], ensure_ascii=False, indent=1))
    g = res.get("grounding")
    if g:
        print("\n## Sources / grounding\n" + json.dumps(prune(g, 400), ensure_ascii=False, indent=1)[:20000])



__all__ = [n for n in list(globals()) if not n.startswith('__')]

