"""wscore.p_monid: Monid `sft` REST client (free social and people endpoints).

Monid's other providers are paid: `SFT_ENDPOINTS` is the allow-list that keeps every call on the free `sft`
provider with `maxCost: 0`. Other modules call `run_sft(endpoint, body)` directly; `CAPS` is empty because the
base engine exposes no Monid op yet. See reference/ARCHITECTURE.md.
"""

from __future__ import annotations

from urllib.parse import quote

from .core import *  # noqa: F401,F403


SFT_ENDPOINTS: frozenset[str] = frozenset({
    "/free/youtube/search",
    "/free/youtube/video",
    "/free/youtube/channel",
    "/free/youtube/channel-videos",
    "/free/youtube/comments",
    "/free/youtube/transcript",
    "/free/reddit/search",
    "/free/reddit/subreddit-posts",
    "/free/reddit/post",
    "/free/reddit/comments",
    "/free/reddit/user",
    "/free/tiktok/search",
    "/free/tiktok/profile",
    "/free/tiktok/video",
    "/free/tiktok/videos",
    "/free/tiktok/comments",
    "/free/tiktok/transcript",
    "/free/x/search",
    "/free/x/profile",
    "/free/x/replies",
    "/free/x/followers",
    "/free/instagram/profile",
    "/free/instagram/posts",
    "/free/instagram/reels",
    "/free/instagram/comments",
    "/free/linkedin/search",
    "/free/linkedin/enrich",
    "/free/people/enrich",
    "/free/people/search-by-description",
})

TERMINAL_STATUSES = frozenset({"COMPLETED", "FAILED", "BLOCKED", "STOPPED", "CANCELLED", "TIMED_OUT"})

SFT_LIMITS_LINE = (
    "monid sft free limits: 300/day across all sft; 200/day and 50/hour shared by instagram/youtube/tiktok/x/"
    "reddit/linkedin; /free/linkedin/*, /free/people/enrich and /free/people/search-by-description 30/day each "
    "(people/enrich 3/min; search-by-description 3/min)"
)

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")
_DAILY_LIMIT_RE = DAILY_LIMIT_RE


def _body_error(err) -> tuple[str, str]:
    """(errorCode, message) from a Monid error object."""
    if isinstance(err, dict):
        ec = str(err.get("errorCode") or err.get("error_code") or "")
        msg = err.get("message") or err.get("error")
        if isinstance(msg, dict):
            msg = msg.get("message")
        if msg is None:
            msg = _err_text(json.dumps(err))
        return ec, str(msg or "")
    if isinstance(err, str):
        return "", _err_text(err)
    if err:
        return "", _err_text(json.dumps(err))
    return "", ""


def _map_error(status: int, msg: str = "", error_code: str = "") -> ProviderError:
    """Map a Monid HTTP status (or providerResponse.httpStatus) to a ProviderError per the adapter contract."""
    msg = (msg or "").strip()
    ec = (error_code or "").upper()
    if ec and ec not in msg.upper():
        msg = f"{msg} ({ec})" if msg else ec
    if status == 400:
        return ProviderError("unsupported", msg or "bad request", status)
    if status == 401:
        return ProviderError("auth", msg or "unauthorized", status)
    if status == 403:
        return ProviderError("forbidden", msg or "forbidden", status)
    if status == 404:
        text = msg or "no match"
        if "no match" not in text.lower():
            text = f"no match: {text}"
        return ProviderError("empty", text, status)
    if status == 402:
        return ProviderError("exhausted", msg or "wallet balance too low", status)
    if status == 408:
        return ProviderError("timeout", msg or "run timed out", status)
    if status == 410:
        return ProviderError("unsupported", msg or "endpoint retired", status)
    if status == 429:
        daily = ("DAILY" in ec or ec == "FREE_LOOKUPS_USED" or "FREE_LOOKUPS_USED" in msg.upper()
                 or bool(_DAILY_LIMIT_RE.search(msg)))
        if daily:
            return ProviderError("exhausted", msg or "daily free limit reached", status)
        return ProviderError("rate", msg or "rate limited", status)
    if status >= 500:
        text = msg if msg.lower().startswith(f"http {status}") else (f"HTTP {status}: {msg}" if msg else f"HTTP {status}")
        return ProviderError("http", text, status)
    text = msg if msg and f"http {status}" in msg.lower() else (f"HTTP {status}: {msg}" if msg else f"HTTP {status}")
    return ProviderError("http", text, status)


def _as_run(obj) -> dict:
    if (not isinstance(obj, dict) or "_text" in obj
            or ("status" not in obj and "runId" not in obj)):
        raise ProviderError("http", "monid: unexpected response from /v1/run")
    return obj


def _provider_status(run: dict) -> tuple[int | None, str, str]:
    pr = run.get("providerResponse")
    if not isinstance(pr, dict):
        return None, "", ""
    raw = pr.get("httpStatus")
    try:
        status = int(raw) if raw is not None else None
    except (TypeError, ValueError):
        status = None
    ec, msg = _body_error(pr.get("error"))
    return status, ec, msg


def _run_error(run: dict) -> ProviderError | None:
    """A ProviderError for a non-successful terminal run, or None when it completed cleanly."""
    status = str(run.get("status") or "").upper()
    pr_status, pr_ec, pr_msg = _provider_status(run)
    if pr_status is not None and pr_status >= 400:
        return _map_error(pr_status, pr_msg, pr_ec)
    if status == "BLOCKED":
        reason = str(run.get("reason") or pr_msg or "workspace control refused the run")
        return ProviderError("exhausted", reason)
    if status == "TIMED_OUT":
        return ProviderError("timeout", str(run.get("reason") or pr_msg or "run timed out"))
    if status == "FAILED":
        detail = str(run.get("reason") or pr_msg or "")
        return ProviderError("http", "run FAILED" + (f": {detail}" if detail else ""))
    if status in ("STOPPED", "CANCELLED"):
        detail = str(run.get("reason") or pr_msg or "")
        return ProviderError("http", f"run {status}" + (f": {detail}" if detail else ""))
    return None


def _get_run(run_id, timeout: float) -> dict:
    if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
        raise ProviderError("unsupported", f"monid: invalid run id {run_id!r}")
    return _as_run(api("monid", "GET", f"{MONID}/runs/{quote(run_id, safe='')}", timeout=timeout))


def _poll_get(run_id, timeout: float) -> dict:
    try:
        return _get_run(run_id, timeout)
    except ProviderError as e:
        if e.status is None:
            raise
        raise _map_error(e.status, e.msg) from e


def _redact(text) -> str:
    s = str(text)
    key = cfg("MONID_API_KEY")
    if not key:
        return s
    needles = {key, key[:8], key[-8:]}
    for needle in sorted((n for n in needles if n), key=len, reverse=True):
        s = s.replace(needle, "<redacted>")
    return s


def _redacted_error(e: ProviderError) -> ProviderError:
    msg = _redact(e.msg)
    if msg == e.msg:
        return e
    return ProviderError(e.kind, msg, e.status)


def run_sft(endpoint: str, body: dict | None = None, *, timeout: float = 90) -> object:
    """Run one free Monid `sft` endpoint and return the run's `output`.

    `body` is sent flat as `input` (verified live on /free/reddit/user with {"handle":"spez"}). Always sends
    provider "sft" and `maxCost: 0`; endpoints outside SFT_ENDPOINTS are refused before any request.
    """
    try:
        return _run_sft(endpoint, body, timeout=timeout)
    except ProviderError as e:
        red = _redacted_error(e)
        if red is e:
            raise
        raise red from None


def _run_sft(endpoint: str, body: dict | None, *, timeout: float) -> object:
    if endpoint not in SFT_ENDPOINTS:
        raise ProviderError("unsupported", f"monid: {endpoint!r} is not a free sft endpoint")
    payload = {"provider": "sft", "endpoint": endpoint, "input": dict(body or {}), "maxCost": 0}
    started = time.time()
    try:
        run = _as_run(api("monid", "POST", f"{MONID}/run", body=payload, timeout=timeout))
    except ProviderError as e:
        if e.status is None:
            raise
        raise _map_error(e.status, e.msg) from e
    status = str(run.get("status") or "").upper()
    if status not in TERMINAL_STATUSES:
        run_id = run.get("runId")
        remaining = max(1.0, timeout - (time.time() - started))
        try:
            run = poll(lambda: _poll_get(run_id, max(1.0, min(timeout, 30.0))),
                       lambda r: str(r.get("status") or "").upper() in TERMINAL_STATUSES,
                       remaining, 2.0, f"monid:{run_id}")
        except JobPending:
            raise ProviderError(
                "timeout", f"monid run {run_id} was started and timed out after {timeout:g}s") from None
    err = _run_error(_as_run(run))
    if err:
        raise err
    return run.get("output")


def _money_str(obj) -> str:
    if isinstance(obj, dict):
        try:
            return f"${float(obj.get('value') or 0):.2f} {obj.get('currency') or 'USD'}"
        except (TypeError, ValueError):
            return ""
    return ""


def _short_err(e) -> str:
    msg = getattr(e, "msg", None) or str(e)
    return _redact(str(msg))[:120]


def usage() -> list[str]:
    """Live Monid wallet balance and usage for `wi usage`, plus the sft free-tier limits. Never raises."""
    lines: list[str] = []
    try:
        if not has_key("monid"):
            return []
        try:
            bal = api("monid", "GET", f"{MONID}/wallet/balance", timeout=15)
            if isinstance(bal, dict):
                b = _money_str(bal.get("balance"))
                held = _money_str(bal.get("held"))
                if b:
                    lines.append(f"monid balance: {b}" + (f" (held {held})" if held else ""))
        except Exception as e:  # noqa: BLE001
            lines.append(f"monid balance unavailable ({_short_err(e)})")
        try:
            u = api("monid", "GET", f"{MONID}/usage", params={"range": "month", "top": "50"}, timeout=15)
            if isinstance(u, dict):
                totals = u.get("totals") if isinstance(u.get("totals"), dict) else {}
                runs = totals.get("runs", 0)
                try:
                    cost = float(totals.get("cost") or 0)
                except (TypeError, ValueError):
                    cost = 0.0
                lines.append(f"monid usage ({u.get('range') or 'month'}): {runs} runs, ${cost:.2f}")
                for p in u.get("providers") or []:
                    if isinstance(p, dict) and p.get("provider") == "sft":
                        try:
                            pcost = float(p.get("cost") or 0)
                        except (TypeError, ValueError):
                            pcost = 0.0
                        lines.append(f"monid sft usage: {p.get('runs', 0)} runs, ${pcost:.2f}")
        except Exception as e:  # noqa: BLE001
            lines.append(f"monid usage unavailable ({_short_err(e)})")
        lines.append(SFT_LIMITS_LINE)
    except Exception:  # noqa: BLE001
        return lines or [SFT_LIMITS_LINE]
    return lines or [SFT_LIMITS_LINE]


CAPS = {}
