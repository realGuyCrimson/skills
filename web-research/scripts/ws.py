#!/usr/bin/env python3
"""
ws.py - one CLI over Exa, Parallel, Firecrawl, context.dev, TinyFish, Brave, Tavily and Keenable.

Every command has a scenario-specific provider order (see DEFAULT_CHAINS). The
first available provider is tried; on a missing key, an out-of-credits reply,
an auth/HTTP/network error, a bot wall or an empty result, the next provider is
tried automatically. Out-of-credits providers are paused for a cooldown that is
remembered in ../.state.json.

Standard library only. Keys come from ../.env (next to SKILL.md), falling back
to process environment variables.

    python ws.py -h
    python ws.py <command> -h
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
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

SKILL_DIR = pathlib.Path(__file__).resolve().parent.parent
ENV_FILE = SKILL_DIR / ".env"
STATE_FILE = SKILL_DIR / ".state.json"
USER_AGENT = "web-research-skill/1.0"
KEENABLE_APP_TITLE = "claude-code-web-research-skill"

EXA = "https://api.exa.ai"
FC = "https://api.firecrawl.dev/v2"
CTX = "https://api.context.dev/v1"
TF_AGENT = "https://agent.tinyfish.ai/v1"
TF_SEARCH = "https://api.search.tinyfish.ai"
TF_FETCH = "https://api.fetch.tinyfish.ai"
KEEN = "https://api.keenable.ai/v1"
PAR = "https://api.parallel.ai/v1"
BRV = "https://api.search.brave.com/res/v1"
TAV = "https://api.tavily.com"

PROVIDERS = ("exa", "parallel", "firecrawl", "context", "tinyfish", "brave", "tavily", "keenable")
KEY_VARS = {
    "exa": "EXA_API_KEY",
    "parallel": "PARALLEL_API_KEY",
    "firecrawl": "FIRECRAWL_API_KEY",
    "context": "CONTEXT_DEV_API_KEY",
    "tinyfish": "TINYFISH_API_KEY",
    "brave": "BRAVE_SEARCH_API_KEY",
    "tavily": "TAVILY_API_KEY",
    "keenable": "KEENABLE_API_KEY",
}

# Scenario -> provider priority. Rationale and benchmark evidence: reference/providers.md
DEFAULT_CHAINS = {
    "search":         ["exa", "parallel", "keenable", "firecrawl", "context", "brave", "tavily", "tinyfish"],
    "search_news":    ["exa", "firecrawl", "tinyfish", "brave", "parallel", "tavily", "context", "keenable"],
    "search_code":    ["exa", "firecrawl", "parallel", "tinyfish", "tavily", "keenable", "context", "brave"],
    "search_papers":  ["exa", "tinyfish", "firecrawl", "context", "parallel", "brave", "tavily", "keenable"],
    "search_people":  ["exa", "context", "firecrawl", "parallel", "brave", "tavily", "keenable"],
    "search_company": ["exa", "parallel", "context", "tavily", "firecrawl", "brave", "keenable"],
    "fetch":          ["context", "firecrawl", "tinyfish", "exa", "parallel", "tavily", "keenable"],
    "similar":        ["exa"],
    "answer":         ["exa", "parallel", "context", "brave", "tavily"],
    "map":            ["firecrawl", "context", "tavily"],
    "crawl":          ["firecrawl", "context", "tavily"],
    "extract":        ["firecrawl", "context", "tinyfish"],
    "agent":          ["tinyfish", "firecrawl"],
    "research":       ["exa", "parallel", "tinyfish", "firecrawl", "tavily", "context", "brave"],
    "brand":          ["context", "firecrawl"],
}
# TinyFish meters products separately (daily free allowances), so it is paused per product.
TF_PRODUCT = {"search": "search", "fetch": "fetch", "agent": "agent", "extract": "agent", "research": "research"}

NOTES: list[str] = []
_STATE_LOCK = threading.Lock()


# --------------------------------------------------------------------------- config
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


# --------------------------------------------------------------------------- state (credit exhaustion)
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
    if p == "tinyfish" and op in TF_PRODUCT:
        return f"tinyfish:{TF_PRODUCT[op]}"
    if p == "brave" and op in ("answer", "research"):
        return "brave:answers"  # Brave sells Answers as its own plan, with its own monthly credit
    return p


def is_paused(p: str, op: str):
    return paused(p) or paused(pause_scope(p, op))


def mark_exhausted(scope: str, reason: str) -> str:
    t = now_utc()
    if scope.startswith("tinyfish"):
        # TinyFish free allowances reset at 00:00 UTC.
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


# --------------------------------------------------------------------------- errors / http
class ProviderError(Exception):
    """kind: nokey | exhausted | auth | forbidden | rate | http | network | timeout | empty | blocked | unsupported"""

    def __init__(self, kind: str, msg: str, status: int | None = None):
        super().__init__(msg)
        self.kind, self.msg, self.status = kind, msg, status


class JobPending(Exception):
    def __init__(self, handle: str, status: str):
        super().__init__(handle)
        self.handle, self.status = handle, status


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
            for k in ("code", "error_code", "tag", "error", "message", "detail", "reason"):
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


def _status_error(status: int, msg: str) -> ProviderError:
    """Map an HTTP error status to a ProviderError kind (shared by http_json and the SSE reader)."""
    if status in (402, 432, 433):  # 432/433: Tavily plan limit / pay-as-you-go limit exceeded
        return ProviderError("exhausted", msg, status)
    if status in (401, 403) and CREDIT_RE.search(msg):
        return ProviderError("exhausted", msg, status)
    if status == 401:
        return ProviderError("auth", msg, status)
    if status == 403:
        return ProviderError("forbidden", msg, status)
    if status == 429:
        return ProviderError("exhausted" if CREDIT_429_RE.search(msg) else "rate", msg, status)
    return ProviderError("http", f"HTTP {status}: {msg}", status)


def http_json(method: str, url: str, *, headers=None, body=None, params=None, timeout: float = 60):
    if params:
        clean = {k: v for k, v in params.items() if v is not None and v != "" and v != []}
        url = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode(clean, doseq=True)}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    h = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if data is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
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
        err = _status_error(status, msg)
        if err.kind == "rate" and not retried:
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
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=h, method="POST")
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        try:
            raw = e.read().decode("utf-8", errors="replace")
        except Exception:
            raw = ""
        raise _status_error(e.code, _err_text(raw) or f"HTTP {e.code}")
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
    if p == "exa":
        auth = {"x-api-key": key}
    elif p == "parallel":
        # Every Parallel endpoint takes x-api-key except Responses (OpenAI-compatible: Bearer token).
        auth = {"Authorization": f"Bearer {key}"} if bearer else {"x-api-key": key}
    elif p in ("firecrawl", "context", "tavily"):
        auth = {"Authorization": f"Bearer {key}"}
    elif p == "brave":
        auth = {"X-Subscription-Token": key}
    else:
        auth = {"X-API-Key": key}
    return http_json(method, url, headers=auth, **kw)


def keenable_call(method: str, path: str, **kw):
    """Keyed endpoint when a working key exists; otherwise Keenable's keyless /public endpoint."""
    key = cfg("KEENABLE_API_KEY")
    if key and not paused("keenable"):
        try:
            return http_json(method, KEEN + path, headers={"X-API-Key": key}, **kw)
        except ProviderError as e:
            if e.kind == "exhausted":
                until = mark_exhausted("keenable", e.msg)
                NOTES.append(f"keenable key is out of credits (paused until {until}); using the keyless endpoint")
            elif e.kind == "auth":
                NOTES.append("keenable key was rejected; using the keyless endpoint")
            else:
                raise
            if not keyless_ok():
                raise
    if not keyless_ok():
        raise ProviderError("nokey", "KEENABLE_API_KEY is not set and WS_KEENABLE_KEYLESS=0")
    try:
        return http_json(method, KEEN + path + "/public", headers={"X-Keenable-Title": KEENABLE_APP_TITLE}, **kw)
    except ProviderError as e:
        if e.kind == "rate":
            e.msg += " (keyless limit: 1,000 req/hour per IP; add KEENABLE_API_KEY to lift it)"
        raise


# --------------------------------------------------------------------------- helpers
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


# --------------------------------------------------------------------------- chain runner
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


def run_chain(op: str, order: list, adapters: dict, call):
    attempts = []
    for p in order:
        if p not in adapters:
            attempts.append((p, "unsupported", f"{p} has no '{op}' capability"))
            continue
        why = unavailable_reason(p, op)
        if why:
            attempts.append((p, why[0], why[1]))
            continue
        t0 = time.time()
        try:
            res = call(p, adapters[p])
            return p, res, attempts, time.time() - t0
        except JobPending:
            raise
        except ProviderError as e:
            msg = e.msg
            if e.kind == "exhausted" and p != "keenable":
                until = mark_exhausted(pause_scope(p, op), e.msg)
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
        print("# -> fall back to the native WebSearch / WebFetch tools (or fix keys: ws.py status / ws.py test)")
    sys.exit(2)


def print_pending(e: JobPending, as_json: bool):
    if as_json:
        print(json.dumps({"ok": False, "pending": True, "job": e.handle, "status": e.status}))
    else:
        print(f"# job still {e.status}: {e.handle}")
        print(f"# check again later with:  python ws.py job {e.handle}")
    sys.exit(3)


def emit_json(op: str, provider: str, attempts: list, data):
    print(json.dumps({"op": op, "ok": True, "provider": provider,
                      "attempts": [{"provider": p, "kind": k, "message": m} for p, k, m in attempts],
                      "notes": list(dict.fromkeys(NOTES)), "data": data}, ensure_ascii=False, indent=1, default=str))


# --------------------------------------------------------------------------- search adapters
def _cap(results: list, n: int) -> list:
    seen, out = set(), []
    for r in results:
        k = norm_url(r.get("url") or "")
        if r.get("url") and k not in seen:
            seen.add(k)
            out.append(r)
    return out[:n]


def exa_search(a):
    cat = {"news": "news", "papers": "publication", "people": "people", "company": "company"}.get(a.type)
    body = {"query": a.query, "numResults": a.num, "type": "lite" if a.fast else ("deep" if a.deep else "auto")}
    if a.content == "text":
        body["contents"] = {"text": {"maxCharacters": max(a.snippet_chars, 2000)}}
    elif a.content == "highlights":
        body["contents"] = {"highlights": True}
    if cat:
        body["category"] = cat
    if a.include:
        body["includeDomains"] = a.include
    if a.exclude and cat != "people":
        body["excludeDomains"] = a.exclude
    if cat not in ("people", "company"):
        if a.since:
            body["startPublishedDate"] = iso_z(a.since)
        if a.until:
            body["endPublishedDate"] = iso_z(a.until)
    if a.country:
        body["userLocation"] = a.country.upper()
    if a.objective:
        body["objective"] = a.objective[:4096]
    r = api("exa", "POST", f"{EXA}/search", body=body, timeout=a.timeout or (120 if a.deep else 30))
    results = [{"title": x.get("title") or "", "url": x.get("url") or "", "date": x.get("publishedDate") or "",
                "author": x.get("author") or "", "snippet": snip(x.get("highlights"), x.get("text"), x.get("summary"))}
               for x in r.get("results") or []]
    out = r.get("output")
    synth = None
    if isinstance(out, dict):
        synth = out.get("content") or out.get("text") or (json.dumps(out, ensure_ascii=False) if out else None)
    elif isinstance(out, str):
        synth = out
    results = _cap(results, a.num)
    if not results and not synth:
        raise ProviderError("empty", "0 results")
    return {"results": results, "synthesis": synth, "mode": body["type"] + (f"/{cat}" if cat else "")}


def _fc_tbs(a):
    if not a.since and not a.until:
        return None
    if a.since and a.since_rel and not a.until:
        age = now_utc() - a.since
        if age <= dt.timedelta(hours=1, minutes=1):
            return "qdr:h"
        if age <= dt.timedelta(days=1, minutes=1):
            return "qdr:d"
    lo = (a.since or dt.datetime(1990, 1, 1, tzinfo=dt.timezone.utc)).strftime("%m/%d/%Y")
    hi = (a.until or now_utc()).strftime("%m/%d/%Y")
    return f"cdr:1,cd_min:{lo},cd_max:{hi}"


def firecrawl_search(a):
    if a.type == "code":
        r = api("firecrawl", "GET", f"{FC}/search/developer",
                params={"query": a.query, "k": a.num, "passages": 2}, timeout=a.timeout or 45)
        results = [{"title": x.get("title") or x.get("url") or "", "url": x.get("url") or "",
                    "snippet": snip([p.get("text") for p in (x.get("passages") or []) if isinstance(p, dict)]),
                    "extra": (x.get("id") or "").split(":")[0]} for x in r.get("results") or []]
        results = _cap(results, a.num)
        if not results:
            raise ProviderError("empty", "0 results in developer index")
        return {"results": results, "mode": "developer-index"}
    body = {"query": a.query, "limit": a.num}
    if a.type == "news":
        body["sources"] = ["news", "web"]
    if a.type == "papers":
        body["categories"] = ["research"]
    if a.include:
        body["includeDomains"] = a.include
    elif a.exclude:
        body["excludeDomains"] = a.exclude
    tbs = _fc_tbs(a)
    if tbs:
        body["tbs"] = tbs
    if a.country:
        body["country"] = a.country.upper()
    if a.content == "text":
        body["scrapeOptions"] = {"formats": ["markdown"], "onlyMainContent": True}
    r = api("firecrawl", "POST", f"{FC}/search", body=body, timeout=a.timeout or (120 if a.content == "text" else 45))
    d = r.get("data") or {}
    if isinstance(d, list):
        items = d
    elif a.type == "news":
        items = (d.get("news") or []) + (d.get("web") or [])
    else:
        items = d.get("web") or []
    results = []
    for x in items:
        meta = x.get("metadata") or {}
        url = x.get("url") or meta.get("sourceURL") or meta.get("url")
        if not url:
            continue
        body_text = x.get("markdown") if a.content == "text" else None
        results.append({"title": x.get("title") or meta.get("title") or "", "url": url,
                        "date": x.get("date") or meta.get("publishedTime") or "",
                        "snippet": body_text or snip(x.get("highlights"), x.get("description"), x.get("snippet"))})
    results = _cap(results, a.num)
    if not results:
        raise ProviderError("empty", "0 results")
    return {"results": results, "mode": "+".join(body.get("sources", ["web"])) + (f" {tbs}" if tbs else "")}


def _freshness(since):
    age = now_utc() - since
    if age <= dt.timedelta(days=1, minutes=1):
        return "last_24_hours"
    if age <= dt.timedelta(days=7, minutes=1):
        return "last_week"
    if age <= dt.timedelta(days=31):
        return "last_month"
    return "last_year"


def context_search(a):
    body = {"query": a.query, "numResults": a.num}
    if a.include:
        body["includeDomains"] = a.include
    if a.exclude:
        body["excludeDomains"] = a.exclude
    if a.since:
        body["freshness"] = _freshness(a.since)
    if a.country:
        body["country"] = a.country.upper()
    if a.content == "text":
        body["markdownOptions"] = {"enabled": True, "useMainContentOnly": True}
    elif a.content == "highlights" and not a.fast:
        body["highlightsOptions"] = {"enabled": True, "maxCharacters": 1500}
    r = api("context", "POST", f"{CTX}/web/search", body=body, timeout=a.timeout or 75)
    results = []
    for x in r.get("results") or []:
        hl = x.get("highlights") if isinstance(x.get("highlights"), dict) else {}
        md = x.get("markdown") if isinstance(x.get("markdown"), dict) else {}
        page = ""
        if a.content == "text" and md.get("code", "SUCCESS") == "SUCCESS":
            page = next((md[k] for k in ("data", "markdown", "content", "text") if isinstance(md.get(k), str)), "")
        results.append({"title": x.get("title") or "", "url": x.get("url") or "",
                        "date": x.get("published_at") or x.get("publishedDate") or x.get("date") or "",
                        "extra": x.get("relevance") or "",
                        "snippet": page or snip(hl.get("highlights"), x.get("description"))})
    results = _cap(results, a.num)
    if not results:
        raise ProviderError("empty", "0 results")
    return {"results": results, "mode": "highlights" if "highlightsOptions" in body else a.content}


def tinyfish_search(a):
    dtype = {"news": "news", "papers": "research_paper"}.get(a.type, "web")
    params = {"query": a.query, "domain_type": dtype}
    if a.include:
        params["include_domains"] = ",".join(a.include)
    if a.exclude:
        params["exclude_domains"] = ",".join(a.exclude)
    if a.country:
        params["location"] = a.country.upper()
    if a.objective:
        params["purpose"] = a.objective[:2000]
    if dtype == "research_paper":
        if a.since:
            params["pub_year_min"] = a.since.year
        if a.until:
            params["pub_year_max"] = a.until.year
    elif a.since and a.since_rel and not a.until:
        params["recency_minutes"] = max(1, min(5256000, int((now_utc() - a.since).total_seconds() // 60)))
    else:
        if a.since:
            params["after_date"] = a.since.strftime("%Y-%m-%d")
        if a.until:
            params["before_date"] = a.until.strftime("%Y-%m-%d")
    results, page = [], 0
    while len(results) < a.num and page <= 2:
        if page:
            params["page"] = page
        r = api("tinyfish", "GET", TF_SEARCH, params=params, timeout=a.timeout or 20)
        batch = r.get("results") or []
        for x in batch:
            extra = ""
            if dtype == "research_paper":
                bits = [", ".join((x.get("authors") or [])[:3]), x.get("venue") or "", str(x.get("year") or ""),
                        f"cited {x['cited_by_count']}" if x.get("cited_by_count") is not None else "",
                        f"pdf {x['pdf_url']}" if x.get("pdf_url") else ""]
                extra = " · ".join(b for b in bits if b)
            elif x.get("publisher"):
                extra = x["publisher"]
            results.append({"title": x.get("title") or "", "url": x.get("url") or "", "date": x.get("date") or "",
                            "snippet": x.get("snippet") or "", "extra": extra})
        if len(batch) < 5:
            break
        page += 1
    results = _cap(results, a.num)
    if not results:
        raise ProviderError("empty", "0 results")
    return {"results": results, "mode": dtype}


def keenable_search(a):
    body = {"query": a.query, "max_results": max(1, min(50, a.num + (5 if a.exclude else 0))),
            "mode": "realtime" if a.fast else "pro",
            "snippet_max_length": {"text": 4000, "none": 180}.get(a.content, 700)}
    if a.include:
        body["site"] = a.include[0]
        if len(a.include) > 1:
            NOTES.append(f"keenable takes one site filter; used {a.include[0]}")
    if a.since:
        body["published_after"] = iso_s(a.since)
    if a.until:
        body["published_before"] = iso_s(a.until)
    if a.as_of:
        body["query_time"] = iso_s(a.as_of)
    r = keenable_call("POST", "/search", body=body, timeout=a.timeout or 30)
    ex = tuple(a.exclude or ())
    results = []
    for x in r.get("results") or []:
        host = urllib.parse.urlsplit(x.get("url") or "").netloc.lower()
        if ex and any(host == d or host.endswith("." + d) for d in ex):
            continue
        results.append({"title": x.get("title") or "", "url": x.get("url") or "",
                        "date": x.get("published_at") or "", "snippet": x.get("snippet") or ""})
    if r.get("warning"):
        NOTES.append(f"keenable: {r['warning']}")
    results = _cap(results, a.num)
    if not results:
        raise ProviderError("empty", "0 results")
    return {"results": results, "mode": body["mode"] + ("" if has_key("keenable") and not paused("keenable") else ", keyless")}


def parallel_search(a):
    """Parallel Search (POST /v1/search). Mode: --fast turbo, --deep advanced, else WS_PARALLEL_SEARCH_MODE (basic)."""
    mode = (cfg("WS_PARALLEL_SEARCH_MODE") or "basic").strip().lower()
    if mode not in ("turbo", "fast", "basic", "advanced"):
        mode = "basic"
    if a.fast:
        mode = "turbo"
    elif a.deep:
        mode = "advanced"
    # search_queries is required (1-3 short keyword queries); objective carries the full goal.
    queries = [a.query] + [q.strip() for q in (getattr(a, "alt_query", None) or []) if q and q.strip()]
    body = {"search_queries": queries[:3], "mode": mode, "objective": (a.objective or a.query)[:4096]}
    adv: dict = {"max_results": a.num}
    policy: dict = {}
    if a.include:
        policy["include_domains"] = a.include
    if a.exclude:
        policy["exclude_domains"] = a.exclude
    if a.since:
        policy["after_date"] = a.since.strftime("%Y-%m-%d")
        if now_utc() - a.since < dt.timedelta(days=2):
            NOTES.append("parallel's date filter is day-granular (after_date), so a --since under 2 days is approximate")
    if policy:
        adv["source_policy"] = policy
    if a.country:
        adv["location"] = a.country.lower()
    body["advanced_settings"] = adv
    if a.content == "text":
        body["max_chars_total"] = min(150000, a.num * max(a.snippet_chars, 4000))
    r = api("parallel", "POST", f"{PAR}/search", body=body, timeout=a.timeout or (60 if mode == "advanced" else 30))
    results = []
    for x in r.get("results") or []:
        pub = x.get("publish_date") or ""
        if a.until and pub:  # Parallel has no before-date filter
            try:
                if dt.date.fromisoformat(pub[:10]) > a.until.date():
                    continue
            except ValueError:
                pass
        results.append({"title": x.get("title") or "", "url": x.get("url") or "", "date": pub,
                        "snippet": "" if a.content == "none" else snip(x.get("excerpts"))})
    if a.until:
        NOTES.append("parallel has no before-date filter; results were filtered client-side by publish date")
    for w in r.get("warnings") or []:
        NOTES.append(f"parallel: {w.get('message')}")
    results = _cap(results, a.num)
    if not results:
        raise ProviderError("empty", "0 results")
    return {"results": results, "mode": mode}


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


def _brave_query(a, words: int, chars: int) -> str:
    """Query plus Brave search operators for the domain filters (site:a OR site:b, -site:c)."""
    ops = ""
    if a.include:
        sites = [f"site:{d}" for d in a.include]
        ops += " " + (sites[0] if len(sites) == 1 else "(" + " OR ".join(sites) + ")")
    for d in a.exclude or []:
        ops += f" -site:{d}"
    room_w, room_c = max(5, words - len(ops.split())), max(50, chars - len(ops))
    return " ".join(a.query.split()[:room_w])[:room_c] + ops


def _brave_freshness(a):
    """pd (24 h) for windows up to a day; otherwise an exact day range YYYY-MM-DDtoYYYY-MM-DD."""
    if not a.since and not a.until:
        return None
    if a.since and not a.until and now_utc() - a.since <= dt.timedelta(days=1, minutes=1):
        return "pd"
    start = a.since or dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc)
    end = a.until or now_utc()
    if a.since and now_utc() - a.since < dt.timedelta(days=3):
        NOTES.append("brave's date filter is day-granular, so a --since under 3 days is approximate")
    return f"{start:%Y-%m-%d}to{end:%Y-%m-%d}"


def _brave_age_date(src) -> str:
    """LLM Context sources carry age as [long date, YYYY-MM-DD, '380 days ago', ISO timestamp]."""
    age = (src or {}).get("age") or []
    return (age[1] if len(age) > 1 and age[1] else age[3][:10] if len(age) > 3 and age[3] else "")


def _brave_llm_context(a, fresh):
    """Brave LLM Context (GET /llm/context): query-ranked page chunks. Settings follow the AIMultiple benchmark
    configuration: 50 candidate URLs, lenient relevance threshold, 8,192-token budget, 4,096 tokens per URL."""
    inc, exc = a.include or [], a.exclude or []
    thr = (cfg("WS_BRAVE_THRESHOLD") or "lenient").strip().lower()
    params = {"q": _brave_query(a, 75, 600), "count": 50, "maximum_number_of_urls": max(1, min(50, a.num + (3 if exc else 0))),
              "maximum_number_of_tokens": 8192, "operators_fallback": "false", "freshness": fresh,
              "country": a.country.lower() if a.country else None}
    if thr in ("strict", "balanced", "lenient", "disabled"):
        params["context_threshold_mode"] = thr
    if a.content == "text":
        params["maximum_number_of_tokens"] = min(32768, max(8192, a.num * 3000))
        params["maximum_number_of_tokens_per_url"] = 8192
    r = api("brave", "GET", f"{BRV}/llm/context", params=params, timeout=a.timeout or 30)
    sources = r.get("sources") or {}
    results, dropped = [], 0
    for g in (r.get("grounding") or {}).get("generic") or []:
        url = g.get("url") or ""
        if not url:
            continue
        if not _host_ok(url, inc, exc):
            dropped += 1
            continue
        s = sources.get(url) or {}
        results.append({"title": _plain(g.get("title") or s.get("title")), "url": url, "date": _brave_age_date(s),
                        "snippet": snip(g.get("snippets"))})
    if dropped:
        NOTES.append(f"brave: {dropped} result(s) outside the --include/--exclude domains were dropped client-side")
    results = _cap(results, a.num)
    if not results:
        raise ProviderError("empty", "0 results")
    return {"results": results, "mode": f"llm-context, {thr}" if thr in ("strict", "balanced", "lenient", "disabled") else "llm-context"}


def _brave_results_page(a, fresh, news: bool):
    """Brave Web Search / News Search: titles, URLs and one description each (no page chunks)."""
    inc, exc = a.include or [], a.exclude or []
    cap = 50 if news else 20
    params = {"q": _brave_query(a, 50, 400), "count": min(cap, a.num + (5 if exc else 0)), "freshness": fresh,
              "spellcheck": "false", "safesearch": "moderate", "operators_fallback": "false",
              "country": a.country.upper() if a.country else None}
    if not news:
        params.update(result_filter="web", text_decorations="false")
    if a.num > cap:
        NOTES.append(f"brave returns at most {cap} results per request")
    r = api("brave", "GET", f"{BRV}/{'news' if news else 'web'}/search", params=params, timeout=a.timeout or 30)
    items = r.get("results") if news else (r.get("web") or {}).get("results")
    results, dropped = [], 0
    for x in items or []:
        url = x.get("url") or ""
        if not url:
            continue
        if not _host_ok(url, inc, exc):
            dropped += 1
            continue
        date = _date10(x.get("page_age"))
        extra = (x.get("profile") or {}).get("name") or ""
        if not date and x.get("age"):
            extra = " · ".join(b for b in (x["age"], extra) if b)
        snippet = ""
        if a.content != "none":
            snippet = " … ".join(_plain(t) for t in [x.get("description")] + list(x.get("extra_snippets") or []) if t)
        results.append({"title": _plain(x.get("title")), "url": url, "date": date, "extra": extra, "snippet": snippet})
    if dropped:
        NOTES.append(f"brave: {dropped} result(s) outside the --include/--exclude domains were dropped client-side")
    results = _cap(results, a.num)
    if not results:
        raise ProviderError("empty", "0 results")
    return {"results": results, "mode": "news" if news else "web"}


def brave_search(a):
    """Brave: -t news -> News Search; --content none -> Web Search; everything else -> LLM Context (the endpoint
    the independent boards measured as Brave's best)."""
    fresh = _brave_freshness(a)
    if getattr(a, "type", "web") == "news":
        return _brave_results_page(a, fresh, news=True)
    if a.content == "none":
        return _brave_results_page(a, fresh, news=False)
    return _brave_llm_context(a, fresh)


TAVILY_COUNTRIES = {
    "US": "united states", "GB": "united kingdom", "UK": "united kingdom", "CA": "canada", "AU": "australia",
    "NZ": "new zealand", "IE": "ireland", "DE": "germany", "FR": "france", "IT": "italy", "ES": "spain",
    "PT": "portugal", "NL": "netherlands", "BE": "belgium", "CH": "switzerland", "AT": "austria", "SE": "sweden",
    "NO": "norway", "DK": "denmark", "FI": "finland", "IS": "iceland", "PL": "poland", "CZ": "czech republic",
    "HU": "hungary", "RO": "romania", "BG": "bulgaria", "GR": "greece", "TR": "turkey", "UA": "ukraine",
    "RU": "russia", "IL": "israel", "SA": "saudi arabia", "AE": "united arab emirates", "EG": "egypt",
    "ZA": "south africa", "NG": "nigeria", "KE": "kenya", "MA": "morocco", "IN": "india", "PK": "pakistan",
    "BD": "bangladesh", "LK": "sri lanka", "CN": "china", "JP": "japan", "KR": "south korea", "TW": "taiwan",
    "SG": "singapore", "MY": "malaysia", "ID": "indonesia", "PH": "philippines", "TH": "thailand",
    "VN": "vietnam", "BR": "brazil", "AR": "argentina", "CL": "chile", "CO": "colombia", "MX": "mexico",
    "PE": "peru", "VE": "venezuela",
}


def tavily_search(a):
    """Tavily Search (POST /search). Depth: --fast fast, --deep advanced, else WS_TAVILY_SEARCH_DEPTH (basic).
    advanced costs 2 credits and measured about 5 points better than basic on the independent boards."""
    depth = (cfg("WS_TAVILY_SEARCH_DEPTH") or "basic").strip().lower()
    if depth not in ("basic", "advanced", "fast", "ultra-fast"):
        depth = "basic"
    if a.fast:
        depth = "fast"
    elif a.deep:
        depth = "advanced"
    news = getattr(a, "type", "web") == "news"
    body = {"query": a.query, "search_depth": depth, "max_results": max(1, min(20, a.num)),
            "topic": "news" if news else "general", "include_published_date": True, "include_usage": True}
    if a.num > 20:
        NOTES.append("tavily returns at most 20 results per search")
    if a.include:
        body["include_domains"] = a.include[:300]
    if a.exclude:
        body["exclude_domains"] = a.exclude[:150]
    if a.since or a.until:
        if a.since and not a.until and now_utc() - a.since <= dt.timedelta(days=1, minutes=1):
            body["time_range"] = "day"
        else:
            if a.since:
                body["start_date"] = a.since.strftime("%Y-%m-%d")
            if a.until:
                body["end_date"] = a.until.strftime("%Y-%m-%d")
        body["filter_by_published_date"] = True
        NOTES.append("tavily: date filters are day-granular and drop results with no detectable publish date")
    if a.country:
        name = TAVILY_COUNTRIES.get(a.country.upper())
        if news:
            NOTES.append("tavily: --country only applies to general (non-news) searches")
        elif name:
            body["country"] = name
        else:
            NOTES.append(f"tavily: no country boost for {a.country.upper()} (not in its supported list)")
    if a.content == "text":
        body["include_raw_content"] = "markdown"
    def run():
        r = api("tavily", "POST", f"{TAV}/search", body=body, timeout=a.timeout or (60 if depth == "advanced" else 30))
        out = []
        for x in r.get("results") or []:
            score = x.get("score")
            text = (x.get("raw_content") if a.content == "text" and x.get("raw_content") else x.get("content")) or ""
            out.append({"title": x.get("title") or "", "url": x.get("url") or "", "date": _date10(x.get("published_date")),
                        "extra": f"score {score:.2f}" if isinstance(score, (int, float)) else "",
                        "snippet": "" if a.content == "none" else text})
        return r, _cap(out, a.num)

    r, results = run()
    if not results and body.get("country"):  # the country boost combined with domain filters sometimes returns nothing
        body.pop("country")
        NOTES.append("tavily returned nothing with the country boost, so it was retried without --country")
        r, results = run()
    if not results:
        raise ProviderError("empty", "0 results")
    credits = (r.get("usage") or {}).get("credits")
    return {"results": results, "mode": depth + (f", {credits} credit{'s' if credits != 1 else ''}" if credits is not None else "")}


SEARCH = {"exa": exa_search, "parallel": parallel_search, "firecrawl": firecrawl_search,
          "context": context_search, "tinyfish": tinyfish_search, "brave": brave_search,
          "tavily": tavily_search, "keenable": keenable_search}


# --------------------------------------------------------------------------- fetch adapters
def context_fetch(url, a):
    body = {"url": url, "formats": {"markdown": True}, "sharedParams": {"mainContentOnly": not a.full_page}}
    if a.question:
        body["formats"]["highlights"] = True
        body["highlightsParams"] = {"query": a.question[:2000], "maxCharacters": 6000}
    if a.fresh:
        body["maxAgeMs"] = 0
    if a.wait:
        body["sharedParams"]["waitFor"] = a.wait
    r = api("context", "POST", f"{CTX}/web/scrape", body=body, timeout=a.timeout or 100)
    md = r.get("markdown") or {}
    passages = []
    if a.question:
        hl = r.get("highlights") or {}
        if hl.get("success"):
            passages = texts(hl.get("data"))
    content = md.get("data") if md.get("success") and isinstance(md.get("data"), str) else ""
    if not content and not passages:
        code = md.get("error_code") or "no markdown"
        raise ProviderError("blocked" if code == "WEBSITE_BLOCKED" else "empty", f"{code}: {md.get('message') or ''}".strip(": "))
    if content and not passages:
        check_content(content)
    return {"url": r.get("url") or url, "title": (r.get("metadata") or {}).get("title") or "",
            "content": content, "passages": passages}


def firecrawl_fetch(url, a):
    formats = ["markdown"]
    if a.question:
        formats += [{"type": "question", "question": a.question}, {"type": "highlights", "query": a.question}]
    client_timeout = a.timeout or 100
    body = {"url": url, "formats": formats, "onlyMainContent": not a.full_page,
            "timeout": int(max(10, min(300, client_timeout - 5)) * 1000)}
    if a.fresh:
        body["maxAge"] = 0
    if a.wait:
        body["waitFor"] = a.wait
    if a.stealth:
        body["proxy"] = "enhanced"
    r = api("firecrawl", "POST", f"{FC}/scrape", body=body, timeout=client_timeout)
    d = r.get("data") or {}
    meta = d.get("metadata") or {}
    content = d.get("markdown") or ""
    code = meta.get("statusCode")
    if isinstance(code, int) and code >= 400 and len(content.strip()) < 1500:
        raise ProviderError("http", f"target page returned HTTP {code}" + (f" ({meta['error']})" if meta.get("error") else ""))
    answer = d.get("answer") if a.question else None
    passages = texts(d.get("highlights")) if a.question else []
    if not answer and not passages:
        check_content(content)
    return {"url": meta.get("url") or meta.get("sourceURL") or url, "title": meta.get("title") or "",
            "content": content, "answer": answer, "passages": passages}


def tinyfish_fetch(url, a):
    body = {"urls": [url], "format": "markdown"}
    if a.fresh:
        body["ttl"] = 0
    if a.question:
        body["purpose"] = a.question[:2000]
    r = api("tinyfish", "POST", TF_FETCH, body=body, timeout=a.timeout or 150)
    res = r.get("results") or []
    if not res:
        e = (r.get("errors") or [{}])[0]
        code = e.get("error") or "no result"
        raise ProviderError("blocked" if code in ("bot_blocked", "login_required") else "empty",
                            code + (f" (HTTP {e['status']})" if e.get("status") else ""))
    x = res[0]
    content = x.get("text") or ""
    if not isinstance(content, str):
        content = json.dumps(content, ensure_ascii=False)
    check_content(content)
    return {"url": x.get("final_url") or url, "title": x.get("title") or "", "content": content}


def exa_fetch(url, a):
    body = {"urls": [url], "text": True}
    if a.question:
        body["highlights"] = {"query": a.question}
    if a.fresh:
        body["maxAgeHours"] = 0
    r = api("exa", "POST", f"{EXA}/contents", body=body, timeout=a.timeout or 60)
    res = r.get("results") or []
    if not res:
        st = (r.get("statuses") or [{}])[0]
        err = st.get("error") or {}
        raise ProviderError("empty", f"{err.get('tag') or st.get('status') or 'no result'}"
                            + (f" (HTTP {err['httpStatusCode']})" if err.get("httpStatusCode") else ""))
    x = res[0]
    content = x.get("text") or ""
    passages = texts(x.get("highlights")) if a.question else []
    if not passages:
        check_content(content)
    return {"url": x.get("url") or url, "title": x.get("title") or "", "content": content, "passages": passages}


def keenable_fetch(url, a):
    params = {"url": url, "max_chars": 200000}
    if a.fresh:
        params["live"] = "true"
    if a.question:
        params["prompt"] = a.question[:2000]
    r = keenable_call("GET", "/fetch", params=params, timeout=a.timeout or 60)
    content = r.get("content") or ""
    if a.question:
        if not content.strip():
            raise ProviderError("empty", "no answer extracted")
        return {"url": r.get("url") or url, "title": r.get("title") or "", "content": "", "answer": content}
    check_content(content)
    return {"url": r.get("url") or url, "title": r.get("title") or "", "content": content}


def parallel_fetch(url, a):
    """Parallel Extract (POST /v1/extract): full markdown, or excerpts focused on --question."""
    body = {"urls": [url]}
    adv: dict = {}
    if a.question:
        body["objective"] = a.question[:2000]
    else:
        adv["full_content"] = True
    if a.fresh:  # 600 s is the API minimum: anything cached longer ago than that is re-fetched live
        adv["fetch_policy"] = {"max_age_seconds": 600, "timeout_seconds": a.timeout or 60}
    if adv:
        body["advanced_settings"] = adv
    r = api("parallel", "POST", f"{PAR}/extract", body=body, timeout=a.timeout or 100)
    res = r.get("results") or []
    if not res:
        e = (r.get("errors") or [{}])[0]
        code = e.get("http_status_code")
        raise ProviderError("blocked" if code in (401, 403, 429) else "empty",
                            f"{e.get('error_type') or 'no result'}" + (f" (HTTP {code})" if code else ""))
    x = res[0]
    content = x.get("full_content") or ""
    passages = [p.strip() for p in (x.get("excerpts") or []) if p and p.strip()] if a.question else []
    if a.question and not passages:
        raise ProviderError("empty", "no excerpts matched the question")
    if not a.question:
        check_content(content)
    return {"url": x.get("url") or url, "title": x.get("title") or "", "content": content, "passages": passages}


def tavily_fetch(url, a):
    """Tavily Extract (POST /extract): full markdown, or the best chunks for --question (split on its '[...]' joins)."""
    depth = (cfg("WS_TAVILY_EXTRACT_DEPTH") or "advanced").strip().lower()
    if depth not in ("basic", "advanced"):
        depth = "advanced"
    body = {"urls": [url], "extract_depth": depth, "format": "markdown"}
    if a.question:
        body["query"] = a.question[:1000]
        body["chunks_per_source"] = 5
    if a.timeout:
        body["timeout"] = min(60.0, max(1.0, float(a.timeout)))
    r = api("tavily", "POST", f"{TAV}/extract", body=body, timeout=(a.timeout or 90) + 10)
    res = r.get("results") or []
    if not res:
        f = (r.get("failed_results") or [{}])[0]
        err = str(f.get("error") or "no content returned")
        raise ProviderError("blocked" if re.search(r"block|forbid|denied|captcha|robot|\b40[13]\b", err, re.I) else "empty", err[:160])
    x = res[0]
    raw = x.get("raw_content") or ""
    if a.question:
        passages = [p.strip() for p in raw.split("[...]") if p.strip()]
        if not passages:
            raise ProviderError("empty", "no passages matched the question")
        return {"url": x.get("url") or url, "title": "", "content": "", "passages": passages}
    check_content(raw)
    if "`" in raw:  # verified 2026-11-17 on docs.python.org: spaces and newlines inside code blocks are lost
        NOTES.append("tavily extract flattens code blocks (spaces/newlines lost); for code pages use context, firecrawl or parallel")
    m = re.match(r"\s*#\s+(.+)", raw)
    return {"url": x.get("url") or url, "title": m.group(1).strip() if m else "", "content": raw}


FETCH = {"context": context_fetch, "firecrawl": firecrawl_fetch, "tinyfish": tinyfish_fetch,
         "exa": exa_fetch, "parallel": parallel_fetch, "tavily": tavily_fetch, "keenable": keenable_fetch}


# --------------------------------------------------------------------------- other adapters
def exa_similar(a):
    body = {"url": a.url, "numResults": a.num, "excludeSourceDomain": True, "contents": {"highlights": True}}
    if a.include:
        body["includeDomains"] = a.include
    if a.exclude:
        body["excludeDomains"] = a.exclude
    if a.since:
        body["startPublishedDate"] = iso_z(a.since)
    r = api("exa", "POST", f"{EXA}/findSimilar", body=body, timeout=a.timeout or 30)
    results = _cap([{"title": x.get("title") or "", "url": x.get("url") or "", "date": x.get("publishedDate") or "",
                     "snippet": snip(x.get("highlights"), x.get("text"))} for x in r.get("results") or []], a.num)
    if not results:
        raise ProviderError("empty", "0 results")
    return {"results": results, "mode": "findSimilar"}


def exa_answer(a):
    body = {"query": a.question, "text": False, "model": "exa-pro" if a.deep else "exa"}
    if a.schema:
        body["outputSchema"] = a.schema
    r = api("exa", "POST", f"{EXA}/answer", body=body, timeout=a.timeout or 120)
    ans = r.get("answer")
    if not ans:
        raise ProviderError("empty", "no answer")
    return {"answer": ans, "citations": [{"title": c.get("title") or "", "url": c.get("url") or ""}
                                         for c in r.get("citations") or []]}


def context_answer(a):
    tmpl = schema_to_template(a.schema) if a.schema else {"answer": "", "key_facts": [""]}
    budget = 50000 if a.deep else 30000
    body = {"task": a.question, "mode": "ultra" if a.deep else "fast", "json_format": tmpl,
            "timeoutOpts": {"milliseconds": budget, "behavior": "return-partial"}}
    r = api("context", "POST", f"{CTX}/web/answers", body=body, timeout=a.timeout or budget / 1000 + 30)
    jc = r.get("json_content")
    if not jc:
        raise ProviderError("empty", "no answer")
    ans = jc
    if not a.schema and isinstance(jc, dict):
        facts = [f for f in (jc.get("key_facts") or []) if f]
        ans = (jc.get("answer") or "") + ("\n\nKey facts:\n" + "\n".join(f"- {f}" for f in facts) if facts else "")
    return {"answer": ans, "citations": [{"title": "", "url": s} for s in r.get("sources") or []],
            "partial": bool(r.get("partial"))}


def parallel_answer(a):
    """Parallel Responses (POST /v1/responses, OpenAI-compatible, Bearer auth): low effort, --deep = medium."""
    body = {"model": "parallel", "input": a.question, "reasoning": {"effort": "medium" if a.deep else "low"}}
    if a.schema:
        body["text"] = {"format": {"type": "json_schema", "name": "answer", "schema": a.schema}}
    r = api("parallel", "POST", f"{PAR}/responses", body=body, bearer=True, timeout=a.timeout or (150 if a.deep else 90))
    if r.get("error"):
        raise ProviderError("http", f"responses error: {_err_text(json.dumps(r['error']))}")
    if r.get("status") not in (None, "completed"):
        raise ProviderError("http", f"response status {r.get('status')}")
    parts, cites, seen = [], [], set()
    for item in r.get("output") or []:
        if item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if part.get("type") != "output_text":
                continue
            parts.append(part.get("text") or "")
            for an in part.get("annotations") or []:
                if an.get("type") == "url_citation" and an.get("url") and an["url"] not in seen:
                    seen.add(an["url"])
                    cites.append({"title": an.get("title") or "", "url": an["url"]})
    ans = r.get("output_text") or "".join(parts)
    if not ans.strip():
        raise ProviderError("empty", "no answer")
    if a.schema:
        try:
            ans = json.loads(ans)
        except json.JSONDecodeError:
            pass
    return {"answer": ans, "citations": cites}


CITE_RE = re.compile(r"<citation>(.*?)</citation>", re.S)
USAGE_RE = re.compile(r"<usage>(.*?)</usage>", re.S)


def _brave_stream(body: dict, timeout: float):
    """Run a streaming Brave Answers request -> (text with inline [n] markers, numbered citations, usage dict)."""
    key = cfg(KEY_VARS["brave"])
    if not key:
        raise ProviderError("nokey", f"{KEY_VARS['brave']} is not set in .env")
    parts = []
    try:
        for ev in sse_json(f"{BRV}/chat/completions", headers={"X-Subscription-Token": key}, body=body, timeout=timeout):
            if ev.get("error"):
                raise ProviderError("http", f"answers error: {_err_text(json.dumps(ev['error']))}")
            for ch in ev.get("choices") or []:
                c = (ch.get("delta") or {}).get("content")
                if c:
                    parts.append(c)
    except ProviderError as e:
        if "OPTION_NOT_IN_PLAN" in e.msg:  # Answers is a separate Brave plan; a Search-plan key gets this 400
            raise ProviderError("forbidden", "this Brave key's plan has no Answers access (Answers and research mode "
                                             "need the separate Answers plan)", e.status)
        raise
    raw = "".join(parts)
    by_num: dict = {}

    def cite(m):
        try:
            j = json.loads(m.group(1))
        except json.JSONDecodeError:
            return ""
        n = j.get("number") or (max(by_num) + 1 if by_num else 1)
        if j.get("url"):
            by_num.setdefault(n, {"title": "", "url": j["url"]})
        return f" [{n}]"

    text = CITE_RE.sub(cite, raw)
    usage = {}
    um = USAGE_RE.search(text)
    if um:
        try:
            usage = json.loads(um.group(1))
        except json.JSONDecodeError:
            pass
    text = USAGE_RE.sub("", text).strip()
    return text, [by_num[n] for n in sorted(by_num)], usage


def _brave_cost_note(what: str, usage: dict):
    cost = usage.get("X-Request-Total-Cost")
    if isinstance(cost, (int, float)):
        NOTES.append(f"brave {what} cost ${cost:.4f} ({usage.get('X-Request-Queries', '?')} searches, "
                     f"{usage.get('X-Request-Tokens-In', '?')} tokens in)")


def brave_answer(a):
    """Brave Answers (POST /chat/completions, streamed): a cited answer. --deep = high search context size."""
    if a.schema:
        raise ProviderError("unsupported", "brave Answers has no structured output (use exa, parallel or context for --schema)")
    body = {"messages": [{"role": "user", "content": a.question[:4000]}], "stream": True, "enable_citations": True,
            "max_completion_tokens": 2000}
    if a.deep:
        body["web_search_options"] = {"search_context_size": "high"}
    text, cites, usage = _brave_stream(body, a.timeout or (120 if a.deep else 75))
    if not text:
        raise ProviderError("empty", "no answer")
    _brave_cost_note("answer", usage)
    return {"answer": text, "citations": cites}


def tavily_answer(a):
    """Tavily Search with include_answer: a short LLM answer written from the top results (cites the results)."""
    if a.schema:
        raise ProviderError("unsupported", "tavily has no structured answers (use exa, parallel or context for --schema)")
    d = "advanced" if a.deep else "basic"
    body = {"query": a.question, "search_depth": d, "include_answer": d, "max_results": 8, "include_usage": True}
    r = api("tavily", "POST", f"{TAV}/search", body=body, timeout=a.timeout or (90 if a.deep else 45))
    ans = (r.get("answer") or "").strip()
    if not ans:
        raise ProviderError("empty", "no answer")
    cites = [{"title": x.get("title") or "", "url": x["url"]} for x in r.get("results") or [] if x.get("url")]
    NOTES.append("tavily's answer is written from the top search results; the sources listed are those results, not per-claim citations")
    return {"answer": ans, "citations": cites}


def firecrawl_map(a):
    body = {"url": a.url, "limit": a.limit, "includeSubdomains": a.subdomains}
    if a.search:
        body["search"] = a.search
    r = api("firecrawl", "POST", f"{FC}/map", body=body, timeout=a.timeout or 120)
    out = [{"url": x, "title": ""} if isinstance(x, str) else {"url": x.get("url"), "title": x.get("title") or ""}
           for x in r.get("links") or []]
    out = [x for x in out if x.get("url")]
    if not out:
        raise ProviderError("empty", "0 urls")
    return out


def context_map(a):
    u = urllib.parse.urlsplit(a.url if "://" in a.url else "https://" + a.url)
    params = {"domain": u.hostname, "maxLinks": a.limit, "includeSubdomains": str(a.subdomains).lower()}
    if a.search:
        params["search"] = a.search
    if u.path and u.path.strip("/"):
        params["urlRegex"] = "^https?://" + re.escape(u.hostname or "") + re.escape(u.path.rstrip("/"))
    r = api("context", "GET", f"{CTX}/web/urls", params=params, timeout=a.timeout or 75)
    out = [{"url": x, "title": ""} if isinstance(x, str) else {"url": x.get("url"), "title": x.get("title") or ""}
           for x in r.get("urls") or []]
    out = [x for x in out if x.get("url")]
    if not out:
        raise ProviderError("empty", "0 urls")
    return out


def finish_firecrawl_crawl(job, max_wait):
    st = poll(lambda: api("firecrawl", "GET", f"{FC}/crawl/{job}", timeout=60),
              lambda s: s.get("status") in ("completed", "failed", "cancelled"), max_wait, 4, f"firecrawl-crawl:{job}")
    pages = list(st.get("data") or [])
    nxt, guard = st.get("next"), 0
    while nxt and guard < 50:
        more = api("firecrawl", "GET", nxt, timeout=60)
        pages += more.get("data") or []
        nxt, guard = more.get("next"), guard + 1
    if st.get("status") != "completed" and not pages:
        raise ProviderError("http", f"crawl {st.get('status')}")
    out = []
    for p in pages:
        m = p.get("metadata") or {}
        out.append({"url": m.get("sourceURL") or m.get("url") or "", "title": m.get("title") or "",
                    "content": p.get("markdown") or ""})
    if not out:
        raise ProviderError("empty", "0 pages")
    return out


def firecrawl_crawl(a):
    body = {"url": a.url, "limit": a.limit, "scrapeOptions": {"formats": ["markdown"], "onlyMainContent": True}}
    if a.include_paths:
        body["includePaths"] = a.include_paths
    if a.exclude_paths:
        body["excludePaths"] = a.exclude_paths
    if a.depth is not None:
        body["maxDiscoveryDepth"] = a.depth
    r = api("firecrawl", "POST", f"{FC}/crawl", body=body, timeout=60)
    if not r.get("id"):
        raise ProviderError("http", f"no crawl id returned: {str(r)[:150]}")
    return finish_firecrawl_crawl(r["id"], a.max_wait)


def context_crawl(a):
    body = {"url": a.url, "maxPages": min(500, a.limit), "useMainContentOnly": True}
    if a.depth is not None:
        body["maxDepth"] = a.depth
    if a.include_paths:
        body["urlRegex"] = ".*(?:" + "|".join(a.include_paths) + ").*"
    if a.exclude_paths:
        body["excludeUrlRegex"] = ".*(?:" + "|".join(a.exclude_paths) + ").*"
    r = api("context", "POST", f"{CTX}/web/crawl", body=body, timeout=a.timeout or 150)
    out = []
    for p in r.get("results") or []:
        m = p.get("metadata") or {}
        if m.get("success") is False and not p.get("markdown"):
            continue
        out.append({"url": m.get("finalUrl") or m.get("url") or "", "title": m.get("title") or "",
                    "content": p.get("markdown") or ""})
    if not out:
        raise ProviderError("empty", "0 pages")
    return out


def _tav_path_regex(p: str) -> str:
    """Tavily matches select/exclude patterns against the URL path, which starts with '/'."""
    p = p.strip()
    return p if p.startswith(("/", "^", ".*")) else "/" + p


def _tav_scope(url: str) -> list:
    """Default path scope, like firecrawl's: pages under the start URL's path. For a file-like URL
    (/3/library/asyncio.html) that is its folder (/3/library/), because Tavily only follows links that match the
    pattern and a pattern as narrow as 'asyncio.*' found nothing beyond the start page (tested 2026-11-17)."""
    path = urllib.parse.urlsplit(url if "://" in url else "https://" + url).path.rstrip("/")
    if not path:
        return []
    head, _, last = path.rpartition("/")
    if "." in last:
        return [re.escape(head) + "/.*"] if head else []
    return [re.escape(path) + ".*"]


def tavily_map(a):
    """Tavily Map (POST /map): a graph-traversal site map; --search becomes natural-language instructions (2x credits)."""
    body = {"url": a.url, "limit": a.limit, "max_depth": 3, "max_breadth": 100, "allow_external": False, "timeout": 120}
    scope = _tav_scope(a.url)
    if scope:
        body["select_paths"] = scope
    if a.search:
        body["instructions"] = f"Find pages about: {a.search}"
    r = api("tavily", "POST", f"{TAV}/map", body=body, timeout=a.timeout or 150)
    out = [{"url": x if isinstance(x, str) else x.get("url"), "title": ""} for x in r.get("results") or []]
    out = [x for x in out if x.get("url")]
    if not out:
        raise ProviderError("empty", "0 urls")
    return out


def tavily_crawl(a):
    """Tavily Crawl (POST /crawl): map + extract in one synchronous call (150 s server limit)."""
    body = {"url": a.url, "limit": a.limit, "max_depth": a.depth or 2, "max_breadth": 100, "allow_external": False,
            "format": "markdown", "extract_depth": "basic", "timeout": 150}
    if a.include_paths:
        body["select_paths"] = [_tav_path_regex(p) for p in a.include_paths]
    elif _tav_scope(a.url):
        body["select_paths"] = _tav_scope(a.url)
    if a.exclude_paths:
        body["exclude_paths"] = [_tav_path_regex(p) for p in a.exclude_paths]
    r = api("tavily", "POST", f"{TAV}/crawl", body=body, timeout=a.timeout or 170)
    out = []
    for p in r.get("results") or []:
        content = p.get("raw_content") or ""
        m = re.match(r"\s*#\s+(.+)", content)
        out.append({"url": p.get("url") or "", "title": m.group(1).strip() if m else "", "content": content})
    out = [x for x in out if x["url"]]
    if not out:
        raise ProviderError("empty", "0 pages")
    return out


def finish_tinyfish_agent(rid, max_wait):
    st = poll(lambda: api("tinyfish", "GET", f"{TF_AGENT}/runs/{rid}", timeout=60),
              lambda s: str(s.get("status", "")).upper() in ("COMPLETED", "FAILED", "CANCELLED"),
              max_wait, 5, f"tinyfish-agent:{rid}")
    status = str(st.get("status", "")).upper()
    if status != "COMPLETED":
        raise ProviderError("http", f"run {status}: {_err_text(json.dumps(st.get('error') or {}))}")
    res = st.get("result")
    if isinstance(res, dict) and str(res.get("status", "")).lower() in ("failure", "failed", "error"):
        raise ProviderError("empty", f"agent reported failure: {res.get('reason') or res.get('error') or res}")
    if res in (None, "", {}, []):
        raise ProviderError("empty", "agent returned no result")
    return {"result": res, "run": rid, "recording": st.get("video_url")}


def tinyfish_agent_run(url, goal, a):
    body = {"url": url, "goal": goal}
    if getattr(a, "stealth", False):
        body["browser_profile"] = "stealth"
    if getattr(a, "proxy", None):
        body["proxy_config"] = {"enabled": True, "country_code": a.proxy.upper()}
    r = api("tinyfish", "POST", f"{TF_AGENT}/automation/run-async", body=body, timeout=60)
    if r.get("error") or not r.get("run_id"):
        raise ProviderError("http", f"could not start run: {_err_text(json.dumps(r.get('error') or r))}")
    return finish_tinyfish_agent(r["run_id"], a.max_wait)


def finish_firecrawl_agent(jid, max_wait):
    st = poll(lambda: api("firecrawl", "GET", f"{FC}/agent/{jid}", timeout=60),
              lambda s: s.get("status") in ("completed", "failed"), max_wait, 5, f"firecrawl-agent:{jid}")
    if st.get("status") == "completed" and st.get("data") not in (None, {}, []):
        return {"result": st.get("data"), "run": jid}
    if st.get("partial"):
        return {"result": st["partial"], "run": jid, "partial": True}
    raise ProviderError("http", f"agent {st.get('status')}: {st.get('error') or st.get('stopReason') or 'no data'}")


def firecrawl_agent_run(prompt, urls, schema, effort, max_wait):
    body = {"prompt": prompt}
    if urls:
        body["urls"] = urls
    if schema:
        body["schema"] = schema
    eff = {"minimal": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "high",
           "ultra": "high", "max": "high"}.get((effort or "").lower())
    if eff:
        body["effort"] = eff
    r = api("firecrawl", "POST", f"{FC}/agent", body=body, timeout=60)
    if not r.get("id"):
        raise ProviderError("http", f"could not start agent: {str(r)[:150]}")
    return finish_firecrawl_agent(r["id"], max_wait)


def _goal_with_schema(goal, schema):
    if not schema:
        return goal
    return f"{goal}\nReturn ONLY JSON that matches this JSON Schema: {json.dumps(schema, ensure_ascii=False)}"


def firecrawl_extract(url, a):
    fmt = {"type": "json"}
    if a.schema:
        fmt["schema"] = a.schema
    if a.prompt:
        fmt["prompt"] = a.prompt
    r = api("firecrawl", "POST", f"{FC}/scrape", body={"url": url, "formats": [fmt], "onlyMainContent": False},
            timeout=a.timeout or 150)
    data = (r.get("data") or {}).get("json")
    if data in (None, {}, []):
        raise ProviderError("empty", "nothing extracted")
    return data


def context_extract(url, a):
    if not a.schema:
        raise ProviderError("unsupported", "context.dev extraction needs --schema")
    body = {"url": url, "formats": {"json": True}, "jsonParams": {"schema": a.schema}}
    if a.prompt:
        body["jsonParams"]["instructions"] = a.prompt[:2000]
    r = api("context", "POST", f"{CTX}/web/scrape", body=body, timeout=a.timeout or 120)
    j = r.get("json") or {}
    if not j.get("success") or j.get("data") in (None, {}, []):
        raise ProviderError("empty", f"{j.get('error_code') or 'nothing extracted'}: {j.get('message') or ''}".strip(": "))
    return j.get("data")


def tinyfish_extract(url, a):
    goal = _goal_with_schema(a.prompt or "Extract the data described by the schema from this page.", a.schema)
    if not a.schema:
        goal += "\nReturn the result as JSON."
    return tinyfish_agent_run(url, goal, a)["result"]


EXTRACT = {"firecrawl": firecrawl_extract, "context": context_extract, "tinyfish": tinyfish_extract}


def finish_exa_research(rid, max_wait):
    st = poll(lambda: api("exa", "GET", f"{EXA}/agent/runs/{rid}", timeout=60),
              lambda s: s.get("status") in ("completed", "failed", "cancelled"), max_wait, 6, f"exa-research:{rid}")
    if st.get("status") != "completed":
        raise ProviderError("http", f"run {st.get('status')}: {_err_text(json.dumps(st.get('error') or {}))}")
    out = st.get("output") or {}
    return {"text": out.get("text"), "structured": out.get("structured"), "grounding": out.get("grounding"),
            "run": rid, "stop": st.get("stopReason")}


def exa_research(a):
    body = {"query": a.query, "effort": a.effort or "auto"}
    if a.schema:
        body["outputSchema"] = a.schema
    r = api("exa", "POST", f"{EXA}/agent/runs", body=body, timeout=60)
    if not r.get("id"):
        raise ProviderError("http", f"could not start run: {str(r)[:150]}")
    if r.get("status") == "completed":
        return finish_exa_research(r["id"], 0)
    return finish_exa_research(r["id"], a.max_wait)


def finish_tinyfish_research(rid, max_wait):
    st = poll(lambda: api("tinyfish", "GET", f"{TF_AGENT}/research-run/{rid}", timeout=60),
              lambda s: str(s.get("status", "")).upper() in ("COMPLETED", "FAILED", "CANCELLED", "TIMED_OUT"),
              max_wait, 10, f"tinyfish-research:{rid}")
    if str(st.get("status")).upper() != "COMPLETED":
        raise ProviderError("http", f"research {st.get('status')}: {_err_text(json.dumps(st.get('error') or {}))}")
    dr = st.get("deep_result") or {}
    rep = dr.get("result") if isinstance(dr, dict) else dr
    return {"text": rep if isinstance(rep, str) else None, "structured": None if isinstance(rep, str) else rep,
            "grounding": dr.get("citations") if isinstance(dr, dict) else None, "run": rid}


def tinyfish_research(a):
    mode = "max" if (a.effort or "").lower() in ("high", "xhigh", "ultra", "max") else "deep"
    r = api("tinyfish", "POST", f"{TF_AGENT}/automation/run-research-async",
            body={"query": a.query[:10000], "mode": mode}, timeout=60)
    rid = r.get("research_run_id") or r.get("id")
    if r.get("error") or not rid:
        raise ProviderError("http", f"could not start research: {_err_text(json.dumps(r.get('error') or r))}")
    return finish_tinyfish_research(rid, a.max_wait)


def firecrawl_research(a):
    res = firecrawl_agent_run(a.query, None, a.schema, a.effort, a.max_wait)
    return {"text": None, "structured": res["result"], "run": res["run"], "partial": res.get("partial")}


def context_research(a):
    tmpl = schema_to_template(a.schema) if a.schema else {"report": "", "key_findings": [""], "open_questions": [""]}
    body = {"task": a.query, "mode": "ultra", "json_format": tmpl,
            "timeoutOpts": {"milliseconds": 50000, "behavior": "return-partial"}}
    r = api("context", "POST", f"{CTX}/web/answers", body=body, timeout=90)
    if not r.get("json_content"):
        raise ProviderError("empty", "no answer")
    return {"text": None, "structured": r["json_content"], "grounding": r.get("sources"), "partial": r.get("partial")}


# Parallel Task processors for `research`, capped at pro (about $0.10 a run). The ultra tiers cost $0.30-$2.40 a
# run, so they are only reachable when the user sets WS_PARALLEL_RESEARCH_PROCESSOR in .env on purpose.
PARALLEL_PROCESSORS = {"minimal": "base", "low": "base", "medium": "core", "auto": "pro",
                       "high": "pro", "xhigh": "pro", "max": "pro", "ultra": "pro"}


def finish_parallel_research(rid, max_wait):
    st = poll(lambda: api("parallel", "GET", f"{PAR}/tasks/runs/{rid}", timeout=60),
              lambda s: s.get("status") in ("completed", "failed", "cancelled"), max_wait, 10, f"parallel-research:{rid}")
    if st.get("status") != "completed":
        err = st.get("error") or {}
        raise ProviderError("http", f"run {st.get('status')}: {err.get('message') or _err_text(json.dumps(err))}")
    r = api("parallel", "GET", f"{PAR}/tasks/runs/{rid}/result", params={"timeout": 60}, timeout=90)
    out = r.get("output") or {}
    content = out.get("content")
    if content in (None, "", {}, []):
        raise ProviderError("empty", "run completed with no output")
    return {"text": content if isinstance(content, str) else None,
            "structured": None if isinstance(content, str) else content,
            "grounding": out.get("basis"), "run": rid, "stop": f"processor {st.get('processor') or '?'}"}


def parallel_research(a):
    proc = (cfg("WS_PARALLEL_RESEARCH_PROCESSOR") or PARALLEL_PROCESSORS.get((a.effort or "auto").lower(), "pro")).strip()
    if a.schema:
        out_schema = {"type": "json", "json_schema": a.schema}
    else:
        out_schema = {"type": "text", "description": "A thorough, well-organized markdown research report that "
                                                     "answers the query, with inline citations."}
    body = {"input": a.query[:15000], "processor": proc, "task_spec": {"output_schema": out_schema}}
    r = api("parallel", "POST", f"{PAR}/tasks/runs", body=body, timeout=60)
    if not r.get("run_id"):
        raise ProviderError("http", f"could not start run: {str(r)[:150]}")
    return finish_parallel_research(r["run_id"], a.max_wait)


def _tav_prop(name: str, s) -> dict:
    """One JSON-Schema node -> Tavily's output_schema node: only object/string/integer/number/array, each with a description."""
    s = s if isinstance(s, dict) else {}
    t = s.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), "string")
    if t == "object" or "properties" in s:
        t = "object"
    elif t not in ("array", "integer", "number", "string"):
        t = "string"
    desc = (s.get("description") or name.replace("_", " "))[:300]
    out = {"type": t, "description": desc + (" (true or false)" if s.get("type") == "boolean" else "")}
    if t == "object":
        props = {k: _tav_prop(k, v) for k, v in (s.get("properties") or {}).items()}
        out["properties"] = props or {"value": {"type": "string", "description": "value"}}
    elif t == "array":
        out["items"] = _tav_prop(name + " item", s.get("items") or {"type": "string"})
    return out


def _tavily_schema(s) -> dict:
    props = {k: _tav_prop(k, v) for k, v in ((s or {}).get("properties") or {}).items()}
    if not props:
        raise ProviderError("unsupported", "tavily research needs a --schema with a top-level 'properties' object")
    req = [k for k in (s.get("required") or []) if k in props] or list(props)[:1]
    return {"properties": props, "required": req}


def finish_tavily_research(rid, max_wait):
    st = poll(lambda: api("tavily", "GET", f"{TAV}/research/{rid}", timeout=60),
              lambda s: s.get("status") in ("completed", "failed"), max_wait, 8, f"tavily-research:{rid}")
    if st.get("status") != "completed":
        raise ProviderError("http", f"research {st.get('status')}: {_err_text(json.dumps(st))}")
    content = st.get("content")
    if content in (None, "", {}, []):
        raise ProviderError("empty", "research completed with no content")
    credits = (st.get("usage") or {}).get("credits")  # the GET reply carries no usage today; kept in case it appears
    rt = st.get("response_time")
    return {"text": content if isinstance(content, str) else None,
            "structured": None if isinstance(content, str) else content,
            "grounding": st.get("sources"), "run": rid,
            "stop": f"{credits} credits" if credits is not None else (f"ran {rt:.0f}s" if isinstance(rt, (int, float)) else "")}


def tavily_research(a):
    """Tavily Research (POST /research, async). `mini` (4-110 credits) unless WS_TAVILY_RESEARCH_MODEL says otherwise:
    `pro`/`auto` can spend up to 250 credits (about $2) on one run, so they are never picked by --effort."""
    model = (cfg("WS_TAVILY_RESEARCH_MODEL") or "mini").strip().lower()
    if model not in ("mini", "pro", "auto"):
        model = "mini"
    body = {"input": a.query[:15000], "model": model, "citation_format": "numbered"}
    if a.schema:
        body["output_schema"] = _tavily_schema(a.schema)
    r = api("tavily", "POST", f"{TAV}/research", body=body, timeout=60)
    if not r.get("request_id"):
        raise ProviderError("http", f"could not start research: {str(r)[:150]}")
    return finish_tavily_research(r["request_id"], a.max_wait)


def brave_research(a):
    """Brave Answers in research mode: one streamed request that runs up to N searches (no citations, no schema).
    Synchronous: there is no job handle, so --max-wait caps the time budget (Brave allows 1-300 s)."""
    if a.schema:
        raise ProviderError("unsupported", "brave research mode has no structured output")
    secs = int(max(30, min(180, a.max_wait)))
    try:
        queries = max(1, min(50, int(cfg("WS_BRAVE_RESEARCH_QUERIES") or 12)))
    except ValueError:
        queries = 12
    body = {"messages": [{"role": "user", "content": a.query[:4000]}], "stream": True, "enable_research": True,
            "research_maximum_number_of_seconds": secs, "research_maximum_number_of_queries": queries,
            "research_maximum_number_of_tokens_per_query": 4096, "max_completion_tokens": 4000}
    text, _cites, usage = _brave_stream(body, secs + 90)
    if not text:
        raise ProviderError("empty", "no research output")
    _brave_cost_note("research", usage)
    NOTES.append("brave research mode returns prose with no citations; verify claims before relying on them")
    return {"text": text, "structured": None, "grounding": None, "stop": f"up to {queries} searches in {secs}s"}


RESEARCH = {"exa": exa_research, "parallel": parallel_research, "tinyfish": tinyfish_research,
            "firecrawl": firecrawl_research, "tavily": tavily_research, "context": context_research,
            "brave": brave_research}


def _domain(s):
    u = urllib.parse.urlsplit(s if "://" in s else "https://" + s)
    return (u.hostname or s).removeprefix("www.")


def context_brand(a):
    body = {"type": "by_domain", "domain": _domain(a.domain),
            "timeoutOpts": {"milliseconds": 60000, "behavior": "return-partial"}}
    r = api("context", "POST", f"{CTX}/brand/retrieve", body=body, timeout=90)
    b = r.get("brand") or {k: v for k, v in r.items() if k not in ("status", "code", "request_id", "key_metadata")}
    if not b:
        raise ProviderError("empty", "no brand data")
    return b


def firecrawl_brand(a):
    r = api("firecrawl", "POST", f"{FC}/scrape", body={"url": "https://" + _domain(a.domain), "formats": ["branding"]},
            timeout=120)
    b = (r.get("data") or {}).get("branding")
    if not b:
        raise ProviderError("empty", "no branding data")
    return b


def prune(o, n=300):
    if isinstance(o, str):
        return o if len(o) <= n else o[:n] + f"…(+{len(o) - n} chars)"
    if isinstance(o, list):
        return [prune(x, n) for x in o[:50]]
    if isinstance(o, dict):
        return {k: prune(v, n) for k, v in o.items()}
    return o


# --------------------------------------------------------------------------- printing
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
        meta = " · ".join(m for m in meta if m)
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


# --------------------------------------------------------------------------- commands
def cmd_search(a):
    a.query = " ".join(a.query).strip()
    if not a.query:
        die("empty query")
    a.since_raw, a.since, a.until = a.since, parse_when(a.since), parse_when(a.until)
    a.since_rel = bool(a.since_raw and REL_RE.match(a.since_raw))
    a.as_of = parse_when(a.as_of)
    a.include, a.exclude = domains(a.include), domains(a.exclude)
    if a.snippet_chars is None:
        a.snippet_chars = 4000 if a.content == "text" else 600
    op = "search" if a.type == "web" else f"search_{a.type}"
    if a.as_of:
        order = ["keenable"]
        NOTES.append("--as-of (point-in-time) is only supported by keenable")
    else:
        order = build_order(op, a.provider, a.only)

    if a.multi:
        return multi_search(a, op, order)

    def call(p, fn):
        return fn(a)

    try:
        p, res, attempts, secs = run_chain(op, order, SEARCH, call)
    except AllFailed as e:
        print_all_failed(op, e.attempts, a.json)
    if a.json:
        return emit_json(op, p, attempts, res)
    print_header(f'{op} "{a.query}"', p, secs, attempts, f"{res.get('mode', '')} · {len(res['results'])} results")
    if res.get("synthesis"):
        print("\n## Synthesis\n" + str(res["synthesis"]).strip() + "\n\n## Sources")
    print()
    print_results(res["results"], a)


def multi_search(a, op, order):
    avail = [p for p in order if p in SEARCH and not unavailable_reason(p, op)]
    if not avail:
        print_all_failed(op, [(p, *(unavailable_reason(p, op) or ("unsupported", "-"))) for p in order], a.json)
    per, attempts = {}, []
    t0 = time.time()
    with cf.ThreadPoolExecutor(max_workers=len(avail)) as ex:
        futs = {ex.submit(SEARCH[p], a): p for p in avail}
        for f in cf.as_completed(futs):
            p = futs[f]
            try:
                per[p] = f.result()["results"]
            except ProviderError as e:
                msg = e.msg
                if e.kind == "exhausted" and p != "keenable":
                    msg = f"out of credits; paused until {mark_exhausted(pause_scope(p, op), e.msg)}"
                attempts.append((p, e.kind, msg))
            except Exception as e:
                attempts.append((p, "error", f"{type(e).__name__}: {e}"))
    if not per:
        print_all_failed(op, attempts, a.json)
    scores, items = {}, {}
    for p, results in per.items():
        for rank, r in enumerate(results, 1):
            k = norm_url(r["url"])
            scores[k] = scores.get(k, 0.0) + 1.0 / (60 + rank)
            if k not in items:
                items[k] = dict(r, found_by=[p])
            else:
                items[k]["found_by"].append(p)
                if len(r.get("snippet") or "") > len(items[k].get("snippet") or ""):
                    items[k]["snippet"] = r["snippet"]
    merged = [items[k] for k in sorted(scores, key=lambda k: -scores[k])][: max(a.num * 2, 10)]
    if a.json:
        return emit_json(op, "+".join(per), attempts, {"results": merged})
    print_header(f'{op} "{a.query}" (multi)', "+".join(per), time.time() - t0, attempts,
                 f"{len(merged)} merged results")
    print()
    print_results(merged, a, show_found_by=True)


def cmd_fetch(a):
    order = build_order("fetch", a.provider, a.only)

    def one(url):
        if not re.match(r"^https?://", url, re.I):
            url = "https://" + url
        try:
            p, res, attempts, secs = run_chain("fetch", order, FETCH, lambda p, fn: fn(url, a))
            return url, p, res, attempts, secs, None
        except AllFailed as e:
            return url, None, None, e.attempts, 0.0, "failed"

    with cf.ThreadPoolExecutor(max_workers=min(4, len(a.urls))) as ex:
        outs = list(ex.map(one, a.urls))

    if a.json:
        print(json.dumps([{"url": u, "ok": p is not None, "provider": p,
                           "attempts": [{"provider": x, "kind": k, "message": m} for x, k, m in att],
                           "data": res} for u, p, res, att, _, _ in outs], ensure_ascii=False, indent=1))
        sys.exit(0 if any(o[1] for o in outs) else 2)

    any_ok = False
    for i, (url, p, res, attempts, secs, err) in enumerate(outs):
        if i:
            print("\n" + "=" * 80 + "\n")
        if err:
            print(f"# fetch FAILED for {url}")
            for x, kind, msg in attempts:
                print(f"#   {x}: {kind} - {msg[:200]}")
            print("# -> try the native WebFetch tool, `--stealth`/`--wait 3000`, or `ws.py agent` for interactive pages")
            continue
        any_ok = True
        print_header(f"fetch {res.get('url') or url}", p, secs, attempts)
        if res.get("title"):
            print(f"# title: {collapse(res['title'])}")
        content = res.get("content") or ""
        if a.save and content:
            path = save_page(a.save, res.get("url") or url, res.get("title") or "", p, content)
            print(f"# saved full page ({len(content):,} chars) -> {path}")
        print()
        if res.get("answer"):
            ans = res["answer"] if isinstance(res["answer"], str) else json.dumps(res["answer"], ensure_ascii=False, indent=1)
            print(f"## Answer (generated by {p} from the page)\n{ans.strip()}\n")
        if res.get("passages"):
            print("## Relevant passages (verbatim)")
            for ps in res["passages"]:
                print("- " + ps.strip().replace("\n", "\n  "))
            print()
        if a.question and (res.get("answer") or res.get("passages")):
            print("(full page omitted; rerun without --question to read it)")
        elif a.save:
            print(clip(content, min(a.max_chars or 1500, 1500)))
        else:
            print(clip(content, a.max_chars))
    for n in dict.fromkeys(NOTES):
        print(f"# note: {n}")
    sys.exit(0 if any_ok else 2)


def cmd_similar(a):
    a.include, a.exclude = domains(a.include), domains(a.exclude)
    a.since = parse_when(a.since)
    a.content, a.snippet_chars = "highlights", 600
    try:
        p, res, attempts, secs = run_chain("similar", build_order("similar", a.provider, a.only),
                                           {"exa": exa_similar}, lambda p, fn: fn(a))
    except AllFailed as e:
        print_all_failed("similar", e.attempts, a.json)
    if a.json:
        return emit_json("similar", p, attempts, res)
    print_header(f"similar {a.url}", p, secs, attempts, f"{len(res['results'])} results")
    print()
    print_results(res["results"], a)


def cmd_answer(a):
    a.question = " ".join(a.question).strip()
    a.schema = load_json_arg(a.schema, "schema")
    try:
        p, res, attempts, secs = run_chain("answer", build_order("answer", a.provider, a.only),
                                           {"exa": exa_answer, "parallel": parallel_answer, "context": context_answer,
                                            "brave": brave_answer, "tavily": tavily_answer},
                                           lambda p, fn: fn(a))
    except AllFailed as e:
        print_all_failed("answer", e.attempts, a.json)
    if a.json:
        return emit_json("answer", p, attempts, res)
    print_header(f'answer "{a.question}"', p, secs, attempts, "partial" if res.get("partial") else "")
    ans = res["answer"]
    print()
    print(ans.strip() if isinstance(ans, str) else json.dumps(ans, ensure_ascii=False, indent=1))
    if res.get("citations"):
        print("\n## Sources")
        for i, c in enumerate(res["citations"], 1):
            print(f"[{i}] {collapse(c.get('title')) + ' - ' if c.get('title') else ''}{c.get('url')}")


def cmd_map(a):
    try:
        p, res, attempts, secs = run_chain("map", build_order("map", a.provider, a.only),
                                           {"firecrawl": firecrawl_map, "context": context_map, "tavily": tavily_map},
                                           lambda p, fn: fn(a))
    except AllFailed as e:
        print_all_failed("map", e.attempts, a.json)
    if a.json:
        return emit_json("map", p, attempts, res)
    print_header(f"map {a.url}", p, secs, attempts, f"{len(res)} urls")
    print()
    for x in res:
        print(x["url"] + (f"  — {collapse(x['title'])}" if x.get("title") else ""))


def cmd_crawl(a):
    a.include_paths = [s for s in (a.include_paths or "").split(",") if s.strip()]
    a.exclude_paths = [s for s in (a.exclude_paths or "").split(",") if s.strip()]
    try:
        p, pages, attempts, secs = run_chain("crawl", build_order("crawl", a.provider, a.only),
                                             {"firecrawl": firecrawl_crawl, "context": context_crawl, "tavily": tavily_crawl},
                                             lambda p, fn: fn(a))
    except AllFailed as e:
        print_all_failed("crawl", e.attempts, a.json)
    except JobPending as e:
        print_pending(e, a.json)
    output_pages("crawl", a.url, p, pages, attempts, secs, a)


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


def cmd_extract(a):
    a.schema = load_json_arg(a.schema, "schema")
    if not a.schema and not a.prompt:
        die("extract needs --schema and/or --prompt")
    order = build_order("extract", a.provider, a.only)
    results, code = [], 0
    for url in a.urls:
        try:
            p, data, attempts, secs = run_chain("extract", order, EXTRACT, lambda p, fn: fn(url, a))
            results.append({"url": url, "ok": True, "provider": p, "data": data,
                            "attempts": [{"provider": x, "kind": k, "message": m} for x, k, m in attempts]})
        except AllFailed as e:
            code = 2
            results.append({"url": url, "ok": False,
                            "attempts": [{"provider": x, "kind": k, "message": m} for x, k, m in e.attempts]})
        except JobPending as e:
            code = 3
            results.append({"url": url, "ok": False, "pending": e.handle})
    print(json.dumps(results if len(results) > 1 else results[0], ensure_ascii=False, indent=1))
    if NOTES:
        print("\n".join(f"# note: {n}" for n in dict.fromkeys(NOTES)), file=sys.stderr)
    sys.exit(code)


def cmd_agent(a):
    a.schema = load_json_arg(a.schema, "schema")
    goal = _goal_with_schema(a.goal, a.schema)
    url = a.url if re.match(r"^https?://", a.url, re.I) else "https://" + a.url
    adapters = {
        "tinyfish": lambda: tinyfish_agent_run(url, goal, a),
        "firecrawl": lambda: firecrawl_agent_run(a.goal, [url], a.schema, None, a.max_wait),
    }
    try:
        p, res, attempts, secs = run_chain("agent", build_order("agent", a.provider, a.only), adapters,
                                           lambda p, fn: fn())
    except AllFailed as e:
        print_all_failed("agent", e.attempts, a.json)
    except JobPending as e:
        print_pending(e, a.json)
    if a.json:
        return emit_json("agent", p, attempts, res)
    print_header(f"agent {url}", p, secs, attempts, "partial" if res.get("partial") else "")
    if res.get("recording"):
        print(f"# recording: {res['recording']}")
    print()
    r = res["result"]
    print(r if isinstance(r, str) else json.dumps(r, ensure_ascii=False, indent=1))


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


def cmd_research(a):
    a.query = " ".join(a.query).strip()
    a.schema = load_json_arg(a.schema, "schema")
    try:
        p, res, attempts, secs = run_chain("research", build_order("research", a.provider, a.only), RESEARCH,
                                           lambda p, fn: fn(a))
    except AllFailed as e:
        print_all_failed("research", e.attempts, a.json)
    except JobPending as e:
        print_pending(e, a.json)
    print_research(p, res, attempts, secs, a, f'research "{a.query[:80]}"')


def cmd_job(a):
    kind, _, jid = a.handle.partition(":")
    finishers = {
        "exa-research": ("research", finish_exa_research),
        "parallel-research": ("research", finish_parallel_research),
        "tavily-research": ("research", finish_tavily_research),
        "tinyfish-research": ("research", finish_tinyfish_research),
        "firecrawl-agent": ("agent", finish_firecrawl_agent),
        "tinyfish-agent": ("agent", finish_tinyfish_agent),
        "firecrawl-crawl": ("crawl", finish_firecrawl_crawl),
    }
    if kind not in finishers or not jid:
        die(f"unknown job handle {a.handle!r}; expected one of: {', '.join(k + ':<id>' for k in finishers)}")
    op, fin = finishers[kind]
    p = kind.split("-")[0]
    t0 = time.time()
    try:
        res = fin(jid, a.max_wait)
    except JobPending as e:
        print_pending(e, a.json)
    except ProviderError as e:
        die(f"{a.handle}: {e.kind} - {e.msg}", 2)
    if op == "research":
        print_research(p, res, [], time.time() - t0, a, f"job {a.handle}")
    elif op == "crawl":
        a.save, a.max_chars = getattr(a, "save", None), getattr(a, "max_chars", 4000)
        output_pages("crawl", a.handle, p, res, [], time.time() - t0, a)
    else:
        if a.json:
            return emit_json(op, p, [], res)
        print_header(f"job {a.handle}", p, time.time() - t0, [])
        r = res["result"]
        print(r if isinstance(r, str) else json.dumps(r, ensure_ascii=False, indent=1))


def cmd_brand(a):
    try:
        p, res, attempts, secs = run_chain("brand", build_order("brand", a.provider, a.only),
                                           {"context": context_brand, "firecrawl": firecrawl_brand}, lambda p, fn: fn(a))
    except AllFailed as e:
        print_all_failed("brand", e.attempts, a.json)
    if a.json:
        return emit_json("brand", p, attempts, res)
    print_header(f"brand {a.domain}", p, secs, attempts)
    print(json.dumps(prune(res), ensure_ascii=False, indent=1))


def cmd_status(a):
    st = _load_state().get("exhausted", {})
    print(f"skill dir : {SKILL_DIR}")
    print(f".env      : {ENV_FILE} ({'found' if ENV_FILE.exists() else 'MISSING'})\n")
    print(f"{'provider':<10} {'key':<10} status")
    for p in PROVIDERS:
        key = cfg(KEY_VARS[p])
        shown = (key[:4] + "…") if key else "-"
        notes = []
        for scope, rec in st.items():
            if scope == p or scope.startswith(p + ":"):
                active = paused(scope)
                notes.append(f"{scope} {'PAUSED until ' + rec['until'] if active else 'was paused (expired)'}")
        if p == "keenable" and not key:
            notes.append("keyless mode" if keyless_ok() else "disabled (no key, keyless off)")
        elif not key:
            notes.append(f"skipped (set {KEY_VARS[p]})")
        print(f"{p:<10} {shown:<10} {'; '.join(notes) or 'ready'}")
    print("\nprovider order per command (first available wins, then fallback):")
    for op in DEFAULT_CHAINS:
        tag = " (overridden in .env)" if cfg("WS_CHAIN_" + op.upper()) else ""
        print(f"  {op:<15} {' > '.join(chain_for(op))}{tag}")


def cmd_reset(a):
    cleared = clear_exhausted(a.provider_name)
    print("cleared: " + (", ".join(cleared) if cleared else "nothing was paused"))


def cmd_test(a):
    names = a.providers or list(PROVIDERS)
    ns = argparse.Namespace(query="capital of France", num=2, type="web", include=[], exclude=[], since=None,
                            until=None, since_rel=False, as_of=None, country=None, content="none", fast=True,
                            deep=False, objective=None, timeout=45, snippet_chars=200)
    for p in names:
        if p not in PROVIDERS:
            print(f"{p:<10} unknown provider")
            continue
        if p != "keenable" and not has_key(p):
            print(f"{p:<10} SKIP   no {KEY_VARS[p]} in .env")
            continue
        t0 = time.time()
        try:
            res = SEARCH[p](ns)
            first = res["results"][0]["url"] if res["results"] else "-"
            print(f"{p:<10} OK     {time.time() - t0:5.1f}s  {res.get('mode', '')}  first hit: {first}")
        except ProviderError as e:
            extra = ""
            if e.kind == "exhausted" and p != "keenable":
                extra = f" -> paused until {mark_exhausted(pause_scope(p, 'search'), e.msg)}"
            print(f"{p:<10} FAIL   {e.kind}: {e.msg[:160]}{extra}")
        except Exception as e:
            print(f"{p:<10} ERROR  {type(e).__name__}: {e}")
    for n in dict.fromkeys(NOTES):
        print(f"note: {n}")


# --------------------------------------------------------------------------- argparse
def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-p", "--provider", help="put these providers first (comma list); the default chain follows")
    common.add_argument("--only", action="store_true", help="no fallback: use only --provider (or the chain without extras)")
    common.add_argument("--json", action="store_true", help="machine-readable output")
    common.add_argument("--timeout", type=float, help="per-request timeout in seconds")

    ap = argparse.ArgumentParser(prog="ws.py", description="Multi-provider web search / fetch / research router.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="Run 'ws.py <command> -h' for command options. Provider order per command: 'ws.py status'.")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="command")

    s = sub.add_parser("search", parents=[common], help="web search (types: web, news, code, papers, people, company)")
    s.add_argument("query", nargs="+")
    s.add_argument("-t", "--type", default="web", choices=["web", "news", "code", "papers", "people", "company"])
    s.add_argument("-n", "--num", type=int, default=8)
    s.add_argument("--include", help="only these domains (comma list)")
    s.add_argument("--exclude", help="drop these domains (comma list)")
    s.add_argument("--since", help="published after: 24h, 7d, 2w, 3m, 1y or YYYY-MM-DD")
    s.add_argument("--until", help="published before (same formats)")
    s.add_argument("--country", help="2-letter country code for localized results")
    s.add_argument("--content", default="highlights", choices=["highlights", "text", "none"],
                   help="per-result text: query-relevant highlights (default), page text, or none")
    s.add_argument("--fast", action="store_true",
                   help="lowest latency (exa lite, parallel turbo, tavily fast, keenable realtime)")
    s.add_argument("--deep", action="store_true",
                   help="exa deep search: iterative search + synthesis; parallel advanced mode; tavily advanced (2 credits)")
    s.add_argument("--objective", help="the larger goal this search serves (exa/parallel objective, tinyfish purpose)")
    s.add_argument("--alt-query", action="append", dest="alt_query", metavar="Q",
                   help="extra short keyword query, repeatable (parallel uses up to 3 in total; others ignore it)")
    s.add_argument("--as-of", dest="as_of", help="point-in-time: search the index as it stood then (keenable only)")
    s.add_argument("--multi", action="store_true", help="query every available provider in parallel and merge (RRF)")
    s.add_argument("--snippet-chars", type=int, help="max chars per result (default 600, or 4000 with --content text)")
    s.set_defaults(fn=cmd_search)

    f = sub.add_parser("fetch", parents=[common], help="read URL(s) as clean markdown (JS, bot walls, PDFs/Office docs)")
    f.add_argument("urls", nargs="+")
    f.add_argument("-q", "--question", help="return passages/answer relevant to this question instead of the whole page")
    f.add_argument("--fresh", action="store_true", help="bypass provider caches (live fetch)")
    f.add_argument("--full-page", action="store_true", help="keep nav/header/footer (default: main content only)")
    f.add_argument("--wait", type=int, help="extra ms to wait for JS rendering (context/firecrawl)")
    f.add_argument("--stealth", action="store_true", help="firecrawl enhanced proxy for hard anti-bot sites")
    f.add_argument("--max-chars", type=int, default=30000, help="print at most N chars per page (0 = no limit)")
    f.add_argument("--save", metavar="DIR", help="write each full page to DIR/<slug>.md and print a preview")
    f.set_defaults(fn=cmd_fetch)

    sm = sub.add_parser("similar", parents=[common], help="pages similar to a URL (exa)")
    sm.add_argument("url")
    sm.add_argument("-n", "--num", type=int, default=10)
    sm.add_argument("--include")
    sm.add_argument("--exclude")
    sm.add_argument("--since")
    sm.set_defaults(fn=cmd_similar)

    an = sub.add_parser("answer", parents=[common], help="synthesized answer with citations")
    an.add_argument("question", nargs="+")
    an.add_argument("--deep", action="store_true",
                    help="exa-pro / context ultra / parallel medium / brave high search context / tavily advanced")
    an.add_argument("--schema", help="JSON Schema for a structured answer (inline JSON or @file.json)")
    an.set_defaults(fn=cmd_answer)

    m = sub.add_parser("map", parents=[common], help="list a site's URLs")
    m.add_argument("url")
    m.add_argument("--search", help="rank/filter URLs by this topic")
    m.add_argument("--limit", type=int, default=200)
    m.add_argument("--subdomains", action="store_true", help="include subdomains")
    m.set_defaults(fn=cmd_map)

    c = sub.add_parser("crawl", parents=[common], help="crawl a site/section and return pages as markdown")
    c.add_argument("url")
    c.add_argument("--limit", type=int, default=25, help="max pages (default 25)")
    c.add_argument("--include-paths", help="comma list of path regexes to keep, e.g. 'docs/.*,guide/.*'")
    c.add_argument("--exclude-paths", help="comma list of path regexes to skip")
    c.add_argument("--depth", type=int, help="max link depth from the start URL")
    c.add_argument("--save", metavar="DIR", help="write pages to DIR instead of printing them")
    c.add_argument("--max-chars", type=int, default=4000, help="chars printed per page (0 = all)")
    c.add_argument("--max-wait", type=float, default=300, help="seconds to wait for async crawls")
    c.set_defaults(fn=cmd_crawl)

    e = sub.add_parser("extract", parents=[common], help="structured JSON from page(s)")
    e.add_argument("urls", nargs="+")
    e.add_argument("--schema", help="JSON Schema (inline JSON or @file.json)")
    e.add_argument("--prompt", help="what to extract, in words")
    e.add_argument("--max-wait", type=float, default=300)
    e.set_defaults(fn=cmd_extract)

    g = sub.add_parser("agent", parents=[common], help="browser agent for interactive multi-step tasks on a site")
    g.add_argument("url")
    g.add_argument("goal")
    g.add_argument("--schema", help="JSON Schema the result should follow")
    g.add_argument("--stealth", action="store_true", help="tinyfish stealth browser for bot-protected sites")
    g.add_argument("--proxy", metavar="CC", help="route through a proxy in this country (e.g. US)")
    g.add_argument("--max-wait", type=float, default=480, help="seconds to wait before returning a job handle")
    g.set_defaults(fn=cmd_agent)

    r = sub.add_parser("research", parents=[common], help="long-running multi-source research / list building")
    r.add_argument("query", nargs="+")
    r.add_argument("--effort", default="auto",
                   help="exa: minimal|low|medium|high|xhigh|auto; high+ -> tinyfish max; "
                        "parallel: low=base, medium=core, auto/high=pro; tavily always mini and brave "
                        "ignore it (WS_TAVILY_RESEARCH_MODEL picks pro)")
    r.add_argument("--schema", help="JSON Schema for structured output (inline JSON or @file.json)")
    r.add_argument("--max-wait", type=float, default=480, help="seconds to wait before returning a job handle")
    r.set_defaults(fn=cmd_research)

    j = sub.add_parser("job", parents=[common], help="check/finish a research, agent or crawl job by handle")
    j.add_argument("handle", help="e.g. exa-research:<id>, parallel-research:<id>, tavily-research:<id>, "
                                  "tinyfish-research:<id>, firecrawl-crawl:<id>")
    j.add_argument("--max-wait", type=float, default=300)
    j.add_argument("--save", metavar="DIR")
    j.add_argument("--max-chars", type=int, default=4000)
    j.set_defaults(fn=cmd_job)

    b = sub.add_parser("brand", parents=[common], help="brand identity for a domain: logos, colors, fonts, socials")
    b.add_argument("domain")
    b.set_defaults(fn=cmd_brand)

    st = sub.add_parser("status", help="keys, paused providers, provider order")
    st.set_defaults(fn=cmd_status)

    rs = sub.add_parser("reset", help="un-pause providers that were marked out of credits")
    rs.add_argument("provider_name", nargs="?", default="all", help="provider (or 'all')")
    rs.set_defaults(fn=cmd_reset)

    t = sub.add_parser("test", help="live probe: one tiny search per provider")
    t.add_argument("providers", nargs="*")
    t.set_defaults(fn=cmd_test)
    return ap


def main(argv=None):
    a = build_parser().parse_args(argv)
    try:
        a.fn(a)
    except KeyboardInterrupt:
        die("interrupted", 130)


if __name__ == "__main__":
    main()
