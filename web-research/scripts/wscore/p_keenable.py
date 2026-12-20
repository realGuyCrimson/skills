"""wscore.p_keenable: Keenable adapters for the everyday `ws` commands.

CAPS maps an op name to its adapter; registry.py builds the per-op tables from it. See reference/ARCHITECTURE.md.
"""


from __future__ import annotations

from decimal import Decimal, InvalidOperation

from .core import *  # noqa: F401,F403


_LAST_BALANCE = ""  # the last usage.balance we saw, for a readable 402


def _money_str(m) -> str:
    """amount_decimal of a Keenable Money object, as the exact string (never a float)."""
    if isinstance(m, dict):
        v = m.get("amount_decimal")
        if v is not None:
            return str(v)
    return ""


def _track_usage(obj) -> None:
    """Remember the latest balance so an out-of-credits message can name it."""
    global _LAST_BALANCE
    if not isinstance(obj, dict):
        return
    u = obj.get("usage")
    if isinstance(u, dict):
        s = _money_str(u.get("balance"))
        if s:
            _LAST_BALANCE = s
            return
    acct = obj.get("account")
    if isinstance(acct, dict):
        s = _money_str((acct.get("balance") or {}).get("available"))
        if s:
            _LAST_BALANCE = s


def _credits(amount_decimal: str) -> str:
    """US dollars -> credits at $0.004 each, exactly, without float arithmetic."""
    try:
        return format((Decimal(str(amount_decimal)) / Decimal("0.004")).normalize(), "f")
    except (InvalidOperation, ValueError):
        return ""


def _with_balance(msg: str) -> str:
    if _LAST_BALANCE and "balance" not in msg.lower():
        return f"{msg} (last known balance ${_LAST_BALANCE})"
    return msg


def keenable_call(method: str, path: str, *, session: str | None = None, info: dict | None = None, **kw):
    """Keyed endpoint when a working key exists; otherwise Keenable's keyless /public endpoint.

    `info["keyless"]` reports which endpoint answered, so a caller can label its mode truthfully.
    """
    if info is not None:
        info["keyless"] = False
    hdrs = {"X-Keenable-Session-Id": session} if session else {}
    key = cfg("KEENABLE_API_KEY")
    if key and not paused("keenable"):
        try:
            return http_json(method, KEEN + path, headers={"X-API-Key": key, **hdrs}, **kw)
        except ProviderError as e:
            if e.kind == "exhausted":
                msg = _with_balance(e.msg)
                until = mark_exhausted("keenable", msg)
                NOTES.append(f"keenable key is out of credits ({msg[:160]}); paused until {until}; using the keyless endpoint")
                if not keyless_ok():
                    raise ProviderError("exhausted", f"{msg}; paused until {until}", e.status)
            elif e.kind == "auth":
                NOTES.append("keenable key was rejected; using the keyless endpoint")
                if not keyless_ok():
                    raise
            else:
                raise
    if not keyless_ok():
        raise ProviderError("nokey", "KEENABLE_API_KEY is not set and WS_KEENABLE_KEYLESS=0")
    if info is not None:
        info["keyless"] = True
    try:
        return http_json(method, KEEN + path + "/public",
                         headers={"X-Keenable-Title": KEENABLE_APP_TITLE, **hdrs}, **kw)
    except ProviderError as e:
        if e.kind == "rate":
            e.msg += " (keyless limit: 1,000 req/hour per IP; add KEENABLE_API_KEY to lift it)"
        raise


_DNS_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_EXCLUDE_HOST_RE = re.compile(rf"^(?:{_DNS_LABEL}\.)+{_DNS_LABEL}$")
_EXCLUDE_SUFFIX_RE = re.compile(rf"^\.(?:{_DNS_LABEL}\.)*{_DNS_LABEL}$")


def _exclude_domains(values) -> list:
    """Keep only entries Keenable accepts in exclude_domains: a host or a `.suffix` (docs N18/N26).

    A wildcard on a host (`*.x.com`) becomes that host; paths and bare suffixes (no leading dot)
    are dropped, so one bad entry cannot fail the whole search with 400 invalid_filter.
    """
    keep, dropped, changed = [], [], []
    for raw in values:
        d = re.sub(r"^[A-Za-z][A-Za-z0-9+.-]*://", "", str(raw).strip()).strip("/")
        if not d:
            continue
        if d.startswith("*."):
            rest = d[2:]
            d = rest if "." in rest else "." + rest
            changed.append(f"{raw} -> {d}")
        if "/" in d or len(d.encode("utf-8")) > 2048:
            dropped.append(str(raw))
        elif _EXCLUDE_HOST_RE.match(d) or _EXCLUDE_SUFFIX_RE.match(d):
            if d not in keep:
                keep.append(d)
        else:
            dropped.append(str(raw))
    if dropped:
        shown = ", ".join(dropped[:5]) + (f" (+{len(dropped) - 5} more)" if len(dropped) > 5 else "")
        NOTES.append(f"keenable: dropped --exclude entries the API rejects (paths or bare suffixes): {shown}")
    if changed:
        shown = ", ".join(changed[:5]) + (f" (+{len(changed) - 5} more)" if len(changed) > 5 else "")
        NOTES.append(f"keenable: --exclude wildcard applied as a host or suffix: {shown}")
    return keep


_ISO_DAY_FULL_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _until_bound(when, raw=None) -> str:
    """A bare --until date must keep that whole day: Keenable resolves a date to 23:59:59.999Z (J2).

    `raw` is the user's original string: a bare YYYY-MM-DD widens to the named day, while an explicit
    timestamp (even midnight) stays exact. Without raw, fall back to widening a midnight datetime.
    """
    if raw is not None:
        s = str(raw).strip()
        if _ISO_DAY_FULL_RE.match(s):
            return s
        return iso_s(when) if isinstance(when, dt.datetime) else str(when)
    if isinstance(when, dt.datetime):
        u = when.astimezone(dt.timezone.utc)
        if (u.hour, u.minute, u.second, u.microsecond) == (0, 0, 0, 0):
            return u.strftime("%Y-%m-%d")
        return iso_s(when)
    return str(when)


def keenable_search(a):
    body = {"query": a.query, "max_results": max(1, min(50, a.num)),
            "mode": "realtime" if a.fast else "pro",
            "snippet_max_length": {"text": 4000, "none": 180}.get(a.content, 700)}
    if a.include:
        if len(a.include) == 1:
            body["site"] = a.include[0]
        else:
            ops = " OR ".join(f"site:{d}" for d in a.include)
            body["query"] = f"{a.query} {ops}"
    exclude = _exclude_domains(getattr(a, "exclude", None) or ())
    if exclude:
        body["exclude_domains"] = exclude
    objective = getattr(a, "objective", None)
    if objective:
        body["objective"] = objective[:1000]
    moderation = getattr(a, "moderation", None)
    if moderation:
        body["moderation"] = moderation
    if getattr(a, "no_cards", False):
        body["disable_cards"] = True
    session = getattr(a, "session_id", None)
    if session:
        body["session_id"] = session
    if a.since:
        body["published_after"] = iso_s(a.since)
    if a.until:
        body["published_before"] = _until_bound(a.until, getattr(a, "until_raw", None))
    if a.as_of:
        body["query_time"] = iso_s(a.as_of)
    route = {}
    r = keenable_call("POST", "/search", body=body, timeout=a.timeout or 30, info=route)
    _track_usage(r)
    results = [{"title": x.get("title") or "", "url": x.get("url") or "",
                "date": x.get("published_at") or "", "snippet": x.get("snippet") or ""}
               for x in r.get("results") or []]
    if r.get("warning"):
        NOTES.append(f"keenable: {r['warning']}")
    for w in r.get("warnings") or []:
        text = (w.get("message") or w.get("path")) if isinstance(w, dict) else str(w)
        NOTES.append("keenable warning: " + (text or str(w)))
    results = _cap(results, a.num)
    if not results:
        raise ProviderError("empty", "0 results")
    return {"results": results, "mode": body["mode"] + (", keyless" if route.get("keyless") else "")}


def _max_age_hours(a):
    """retrieval.max_age_hours: 0 live (--fresh), -1 indexed copy only (--stored-only), else the caller's value.

    Keenable only accepts -1 or 0..720 (fractions allowed); a value outside that range would fail
    the whole fetch with 400 invalid_parameter, so clamp it to the nearest accepted bound.
    """
    if getattr(a, "fresh", False):
        return 0
    if getattr(a, "offline", False):
        return -1
    v = getattr(a, "max_age_hours", None)
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        NOTES.append(f"keenable: ignoring max_age_hours={v!r} (not a number)")
        return None
    if v == -1 or 0 <= v <= 720:
        return int(v) if v.is_integer() else v
    fixed = 0 if -1 < v < 0 else (-1 if v < -1 else 720)
    NOTES.append(f"keenable: max_age_hours {v:g} is outside -1 or 0..720; the API would reject it, used {fixed}")
    return fixed


def _fetch_request(urls: list, a):
    body = {"urls": list(urls), "content": {"max_chars": 200000}}
    question = getattr(a, "question", None)
    if question:
        body["content"]["prompt"] = question[:2000]
    max_age = _max_age_hours(a)
    if max_age is not None:
        body["retrieval"] = {"max_age_hours": max_age}
    r = keenable_call("POST", "/fetch", body=body, session=getattr(a, "session_id", None),
                      timeout=getattr(a, "timeout", None) or 60)
    pages = r.get("results")
    if not isinstance(pages, list) or not pages:
        raise ProviderError("empty", "keenable returned no results")
    for page in pages:
        _track_usage(page)
    return pages


def _page_error(page: dict) -> dict:
    """Map one results[i].error to a ProviderError kind (the call itself returned 200)."""
    e = page.get("error") or {}
    status = e.get("status")
    code = (e.get("code") or "").lower()
    msg = e.get("message") or e.get("error") or code or "fetch failed"
    if status == 402 or code == "insufficient_credits":
        kind = "exhausted"
    elif status == 429 or code.endswith("rate_limited"):
        kind = "rate"
    elif status == 401:
        kind = "auth"
    elif status == 403 or code == "target_blocked":
        kind = "blocked"
    elif status in (404, 422) or code in ("not_stored", "page_not_found", "content_not_extracted",
                                          "target_paywalled", "target_wrong_page", "target_http_error"):
        kind = "empty"
    else:
        kind = "http"
    text = f"{code}: {msg}" if code else str(msg)
    return {"kind": kind, "message": text[:300], "status": status}


def _page_result(page: dict, url: str, a) -> dict:
    """One fetch-shaped page, or {"url", "error": {...}} when that URL failed."""
    if page.get("error"):
        return {"url": page.get("url") or url, "error": _page_error(page)}
    out_url = page.get("url") or url
    title = page.get("title") or ""
    content = page.get("content") or ""
    if page.get("stale") is True:
        NOTES.append("keenable: returned an older indexed copy (stale)")
    if getattr(a, "question", None):
        if not content.strip():
            return {"url": out_url, "error": {"kind": "empty", "message": "no answer extracted", "status": None}}
        return {"url": out_url, "title": title, "content": "", "answer": content}
    try:
        check_content(content)
    except ProviderError as e:
        return {"url": out_url, "error": {"kind": e.kind, "message": e.msg, "status": e.status}}
    return {"url": out_url, "title": title, "content": content}


def keenable_fetch(url, a):
    pages = _fetch_request([url], a)
    out = _page_result(pages[0], url, a)
    if out.get("error"):
        e = out["error"]
        raise ProviderError(e["kind"], e["message"], e.get("status"))
    return out


def keenable_fetch_many(urls, a):
    """Fetch many URLs in as few POSTs as the endpoint allows: 10 per call (the keyless limit).

    Returns one entry per input URL, in order: a fetch-shaped page dict, or {"url", "error": {kind, message, status}}.
    """
    urls = [u for u in urls if u]
    if not urls:
        return []
    unique = list(dict.fromkeys(urls))  # a repeated URL fails the whole Keenable call
    got: dict = {}
    for i in range(0, len(unique), 10):
        chunk = unique[i:i + 10]
        try:
            pages = _fetch_request(chunk, a)
        except ProviderError as e:
            for u in chunk:
                got[u] = {"url": u, "error": {"kind": e.kind, "message": e.msg, "status": e.status}}
            if e.kind in ("exhausted", "auth", "nokey"):
                for u in unique[i + len(chunk):]:
                    got[u] = {"url": u, "error": {"kind": e.kind, "message": e.msg, "status": e.status}}
                break
            continue
        for j, u in enumerate(chunk):
            page = pages[j] if j < len(pages) else {}
            got[u] = _page_result(page, u, a)
    return [got.get(u) or {"url": u, "error": {"kind": "empty", "message": "no result", "status": None}}
            for u in urls]


def usage():
    """Live Keenable figures for `ws status --usage`: balance, credits left, plan (prices) and recent usage."""
    if not has_key("keenable"):
        return []
    try:
        billing = api("keenable", "GET", KEEN + "/billing", timeout=15)
    except ProviderError as e:
        return [f"keenable: billing unavailable ({e.msg[:120]})"]
    _track_usage(billing)
    lines = []
    account = billing.get("account") or {}
    available = (account.get("balance") or {}).get("available") or {}
    amount = _money_str(available)
    if amount:
        currency = available.get("currency") or "usd"
        when = f" as of {account['as_of']}" if account.get("as_of") else ""
        lines.append(f"keenable balance: ${amount} {currency}{when}")
        credits = _credits(amount)
        if credits:
            lines.append(f"keenable credits remaining: {credits} (1 credit = $0.004)")
    elif account:
        lines.append("keenable balance: not reported")
    prices = billing.get("prices") or []
    if prices:
        contract = [p["sku"] for p in prices if p.get("source") == "contract" and p.get("sku")]
        plan = "contract prices for " + ", ".join(contract) if contract else "list prices"
        bits = []
        for p in prices:
            price = _money_str(p.get("unit_price"))
            if price and p.get("sku"):
                bits.append(f"{p['sku']} ${price}/{p.get('unit') or 'unit'}")
        lines.append(f"keenable plan: {plan}" + (f" ({'; '.join(bits)})" if bits else ""))
    try:
        used = api("keenable", "GET", KEEN + "/usage", params={"days": 30}, timeout=15)
    except ProviderError:
        used = {}
    if used.get("keys") is not None:
        total = sum(int(k.get("total") or 0) for k in used.get("keys") or [])
        lines.append(f"keenable usage: {total} requests in the last {used.get('days', 30)} days")
    return lines


CAPS = {
    "search": keenable_search,
    "fetch": keenable_fetch,
}


JOBS = {}


# adapters used instead of the keyed ones when the key is missing or the account is out of credits
KEYLESS = {}
