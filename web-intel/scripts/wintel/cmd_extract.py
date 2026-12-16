"""wintel.cmd_extract: `wi extract`, `wi parse`, `wi brand` (page data and documents)."""
from __future__ import annotations

import argparse
import glob

from wscore.core import *  # noqa: F401,F403

from .common import header  # noqa: F401
from .i_tinyfish import AGENT_DEFAULT_STEPS, AGENT_STEP_COST
from .output import ASK_ABOVE_USD, confirm_cost, flush_notes, info, read_rows, write_output  # noqa: F401
from .registry import OPS

# Published prices used for the pre-run estimate (USD). context.dev: Developer plan is $20 for 10,000 credits.
CTX_USD_PER_CREDIT = 0.002
CTX_EXTRACT_CREDITS = 5      # 1 scrape + 4 for JSON extraction
CTX_BRAND_CREDITS = 10       # per successful brand lookup
FC_JSON_CREDITS = 5          # 1 page scrape + 4 for the json format (ZDR +1, redactPII +4)
EXA_USD_PER_PAGE = 0.001     # i_exa.py: extract costs $1 per 1,000 pages
FC_PARSE_PAGE_CREDITS = 1    # /parse bills 1 credit per PDF page (a non-PDF file is one page)
FC_PARSE_REDACT_CREDITS = 4  # redactPII adds 4 credits/page
FC_PARSE_DEFAULT_PAGES = 10  # i_firecrawl's maxPages default when neither --max-pages nor --max-cost is given
TF_MAX_STEPS = 500           # i_tinyfish._agent_config caps --max-steps at 500
_URL_SUFFIXES = (".csv", ".jsonl", ".ndjson", ".json")
_BRAND_BY = {"context": {"domain", "name", "email", "ticker"}, "firecrawl": {"domain"}}


def _fc_rate() -> float:
    try:
        return float(cfg("WS_FIRECRAWL_USD_PER_CREDIT", "0.005") or 0.005)
    except (TypeError, ValueError):
        return 0.005


def _tinyfish_steps(a) -> int:
    """Upper bound on the TinyAgent steps one page will take, mirroring i_tinyfish._agent_config."""
    steps = AGENT_DEFAULT_STEPS
    raw = getattr(a, "max_steps", None)
    if raw:
        try:
            steps = max(1, min(TF_MAX_STEPS, int(raw)))
        except (TypeError, ValueError):
            pass  # the adapter refuses a bad --max-steps before starting; the default bound still applies
    cap = getattr(a, "max_cost", None)
    if cap not in (None, ""):
        try:
            allowed = int(float(cap) / AGENT_STEP_COST + 1e-9)
        except (TypeError, ValueError):
            allowed = 0
        if allowed < steps:
            steps = max(1, allowed)  # under one step: the estimate still exceeds the cap and refuses first
    return steps


def _per_url_usd(p: str, a):
    """Documented cost of one extraction page on `p`, or None when the adapter documents none."""
    if p == "firecrawl":
        credits = FC_JSON_CREDITS + (1 if getattr(a, "zdr", False) else 0)
        credits += 4 if getattr(a, "redact_pii", None) else 0
        return credits * _fc_rate()
    if p == "context":
        return CTX_EXTRACT_CREDITS * CTX_USD_PER_CREDIT
    if p == "tinyfish":
        # Default step cap x step price; --max-steps / --max-cost lower the cap exactly as the adapter does.
        return _tinyfish_steps(a) * AGENT_STEP_COST
    if p == "exa":
        return EXA_USD_PER_PAGE
    return None


def _estimate_extract(order: list, pages: int, a):
    """Cost of the provider that would serve the pages first (the cheapest published price wins only by order)."""
    for p in order:
        if p not in OPS.get("extract", {}) or unavailable_reason(p, "extract"):
            continue
        per = _per_url_usd(p, a)
        if per is None:
            NOTES.append(f"{p} publishes no per-page price, so the cost of this run is not estimated")
            return None
        return per * pages
    return None


def _read_urls(path: str) -> list:
    if path == "-" or pathlib.Path(path).suffix.lower() in _URL_SUFFIXES:
        rows = read_rows(path)
        out = []
        for r in rows:
            v = r if isinstance(r, str) else ((r.get("url") or r.get("URL")) if isinstance(r, dict) else None)
            if isinstance(v, str) and v.strip():
                out.append(v.strip())
        return out
    try:
        text = pathlib.Path(path).read_text(encoding="utf-8-sig")
    except OSError as e:
        die(f"cannot read {path}: {e}")
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def _gather_urls(a) -> list:
    raw = list(getattr(a, "urls", None) or [])
    if getattr(a, "urls_file", None):
        raw += _read_urls(a.urls_file)
    urls, seen = [], set()
    for u in raw:
        u = str(u or "").strip()
        if not u or u.startswith("#"):
            continue
        if not re.match(r"^https?://", u, re.I):
            u = "https://" + u
        if u not in seen:
            seen.add(u)
            urls.append(u)
    if not urls:
        die("extract needs at least one URL (positional or --urls-file)")
    return urls


def _redact_pii(a):
    """--redact-pii may be a bare flag or carry JSON options; the Firecrawl adapter takes True or a dict."""
    v = getattr(a, "redact_pii", None)
    if v in (None, False, "", "false", "0"):
        return None
    if isinstance(v, (bool, dict)):
        return v
    s = str(v).strip()
    if s.startswith("{"):
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            die("--redact-pii: not valid JSON")
    return True


def _extract_record(url: str, order: list, a):
    try:
        p, data, _, _ = run_chain("extract", order, OPS["extract"], lambda q, fn: fn(url, a))
        return {"url": url, "ok": True, "provider": p, "data": data}, None
    except AllFailed as e:
        return {"url": url, "ok": False, "error": attempts_line(e.attempts),
                "attempts": [{"provider": x, "kind": k, "message": m} for x, k, m in e.attempts]}, None
    except JobPending as e:
        return {"url": url, "ok": False, "pending": e.handle, "status": e.status}, e


def _flatten(records: list) -> list:
    """CSV view: url/ok/provider plus the top-level keys of each `data` object."""
    rows = []
    for r in records:
        row = {"url": r.get("url"), "ok": r.get("ok"), "provider": r.get("provider")}
        d = r.get("data")
        if isinstance(d, dict):
            for k, v in d.items():
                key = str(k)
                row["data_" + key if key in row else key] = v
        elif d is not None:
            row["data"] = d
        for k in ("error", "pending", "status"):
            if r.get(k):
                row[k] = r[k]
        rows.append(row)
    return rows


def _out_fmt(out: str | None) -> str:
    return pathlib.Path(out).suffix.lower().lstrip(".") if out else "json"


def cmd_extract(a):
    a.schema = load_json_arg(getattr(a, "schema", None), "schema")
    if not a.schema and not getattr(a, "prompt", None):
        die("extract needs --schema and/or --prompt")
    a.redact_pii = _redact_pii(a)
    try:
        workers = int(getattr(a, "concurrency", None) or 4)
    except (TypeError, ValueError):
        workers = 0
    if workers < 1:
        die("--concurrency must be a positive integer")
    urls = _gather_urls(a)
    order = build_order("extract", a.provider, a.only)

    estimate = _estimate_extract(order, len(urls), a)
    # One page is confirmed too when its estimate is already above the ask threshold (a TinyAgent run is) or a
    # cap was given (so the cap is honoured before the first call).
    if len(urls) > 1 or (estimate is not None and (estimate > ASK_ABOVE_USD
                                                  or getattr(a, "max_cost", None) is not None)):
        confirm_cost(estimate, a, f"extract {len(urls)} pages")

    records: list = [None] * len(urls)
    pending: list = []
    done = 0
    workers = min(workers, len(urls))
    if dry_run() or workers == 1:
        for i, url in enumerate(urls):
            records[i], pend = _extract_record(url, order, a)
            done += 1
            _progress(done, len(urls), url, records[i])
            if pend:
                pending.append(pend)
    else:
        with cf.ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(_extract_record, u, order, a): i for i, u in enumerate(urls)}
            for f in cf.as_completed(futs):
                i = futs[f]
                records[i], pend = f.result()
                done += 1
                _progress(done, len(urls), urls[i], records[i])
                if pend:
                    pending.append(pend)

    ok = [r for r in records if r.get("ok")]
    notes = list(dict.fromkeys(NOTES))
    flush_notes()
    providers = ", ".join(dict.fromkeys(r["provider"] for r in ok))
    info(f"# extract: {len(ok)}/{len(urls)} pages ok" + (f" via {providers}" if providers else ""))
    if getattr(a, "json", False):
        write_output({"op": "extract", "ok": bool(ok), "provider": providers, "notes": notes, "data": records}, a.out)
    elif _out_fmt(a.out) == "csv":
        write_output(_flatten(records), a.out, "csv")
    else:
        write_output(records, a.out)
    sys.exit(3 if pending else (0 if ok else 2))


def _progress(done: int, total: int, url: str, record: dict) -> None:
    if record.get("ok"):
        info(f"# [{done}/{total}] {url} -> {record.get('provider')}")
    elif record.get("pending"):
        info(f"# [{done}/{total}] {url} -> pending job {record['pending']}")
    else:
        info(f"# [{done}/{total}] {url} -> FAILED ({str(record.get('error') or '')[:160]})")


def _expand(paths: list) -> list:
    out = []
    for pat in paths:
        hits = sorted(glob.glob(pat, recursive=True)) if any(c in pat for c in "*?[") else []
        for h in hits or [pat]:
            if h not in out:
                out.append(h)
    return out


def _count_pdf_pages(path: str) -> int:
    """Page objects in a local PDF, counted cheaply; 0 when the count cannot be trusted/none was found."""
    try:
        raw = pathlib.Path(path).read_bytes()
    except OSError:
        return 0
    found = len(re.findall(rb"/Type\s*/Page(?![A-Za-z])", raw))
    return found if found > 0 else 0


def _pdf_pages(path: str, a) -> int:
    """Pages Firecrawl will parse for one PDF, mirroring i_firecrawl._pdf_page_budget."""
    cap = 0
    raw = getattr(a, "max_pages", None)
    if raw not in (None, ""):
        try:
            cap = max(int(raw), 0)
        except (TypeError, ValueError):
            cap = 0
    per_page = (FC_PARSE_PAGE_CREDITS + (FC_PARSE_REDACT_CREDITS if getattr(a, "redact_pii", None) else 0)) * _fc_rate()
    max_cost = getattr(a, "max_cost", None)
    if max_cost not in (None, ""):
        try:
            allowed = int(float(max_cost) / per_page + 1e-9)
        except (TypeError, ValueError, ZeroDivisionError):
            allowed = 0
        if allowed < 1:
            return 1  # the adapter refuses this cap; one page makes the estimate refuse it a step earlier
        cap = min(cap, allowed) if cap else allowed
    if not cap:
        cap = FC_PARSE_DEFAULT_PAGES
    known = _count_pdf_pages(path)
    return min(known, cap) if known else cap


def _estimate_parse(order: list, paths: list, a):
    """Upper-bound cost of the parse run: PDFs bill per page, every other file is one page."""
    if not any(p in OPS.get("parse", {}) and not unavailable_reason(p, "parse") for p in order):
        return None
    if "firecrawl" not in order or unavailable_reason("firecrawl", "parse"):
        return None
    credits_per_page = FC_PARSE_PAGE_CREDITS + (FC_PARSE_REDACT_CREDITS if getattr(a, "redact_pii", None) else 0)
    pages = 0
    for path in paths:
        if pathlib.Path(path).suffix.lower() == ".pdf":
            pages += _pdf_pages(path, a)
        else:
            pages += 1
    return pages * credits_per_page * _fc_rate()


def cmd_parse(a):
    a.schema = load_json_arg(getattr(a, "schema", None), "schema")
    if getattr(a, "formats", None):
        a.formats = [x.strip().lower() for x in str(a.formats).split(",") if x.strip()] or None
    paths = _expand(list(a.files))
    if not paths:
        die("parse: no files matched")
    order = build_order("parse", a.provider, a.only)
    estimate = _estimate_parse(order, paths, a)
    confirm_cost(estimate, a, f"parse {len(paths)} file(s)")
    try:
        max_chars = int(getattr(a, "max_chars", None) or 0)
    except (TypeError, ValueError):
        max_chars = 0
    stream = not (a.json or a.out or a.save)
    records, notes, pending = [], [], []
    for path in paths:
        name = pathlib.Path(path).name
        try:
            p, res, attempts, secs = run_chain("parse", order, OPS["parse"], lambda q, fn, f=path: fn(f, a))
        except AllFailed as e:
            notes += list(dict.fromkeys(NOTES))
            flush_notes()
            info(f"# parse FAILED for {path}")
            for x, kind, msg in e.attempts:
                info(f"#   {x}: {kind} - {msg[:200]}")
            records.append({"file": path, "ok": False, "error": attempts_line(e.attempts)})
            continue
        except JobPending as e:
            pending.append(e)
            records.append({"file": path, "ok": False, "pending": e.handle, "status": e.status})
            continue
        content = res.get("content") or ""
        rec = {"file": path, "ok": True, "provider": p, "title": res.get("title") or "", "chars": len(content),
               "content": clip(content, max_chars)}
        notes += list(dict.fromkeys(NOTES))
        header(f"parse {name}", p, secs, attempts)
        if a.save:
            out = pathlib.Path(a.save) / (pathlib.Path(path).stem + ".md")
            try:
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(content, encoding="utf-8")
            except OSError as e:
                die(f"cannot write {out}: {e}")
            rec["saved"] = str(out)
            info(f"# saved {out} ({len(content):,} chars{', ' + rec['title'] if rec['title'] else ''})")
        elif stream:
            sys.stdout.write(clip(content, max_chars) + "\n")
            if len(paths) > 1:
                sys.stdout.write("\n")
        records.append(rec)

    ok = [r for r in records if r.get("ok")]
    providers = ", ".join(dict.fromkeys(r["provider"] for r in ok))
    if a.json or a.out:
        payload = records
        if a.json:
            payload = {"op": "parse", "ok": bool(ok), "provider": providers,
                       "notes": list(dict.fromkeys(notes)), "data": records}
        write_output(payload, a.out)
    info(f"# parse: {len(ok)}/{len(records)} files ok" + (f" via {providers}" if providers else ""))
    sys.exit(3 if pending else (0 if ok else 2))


def cmd_brand(a):
    by = str(getattr(a, "by", None) or "domain").lower()
    values = [v for v in (getattr(a, "values", None) or []) if str(v).strip()]
    if not values:
        die("brand needs at least one domain, name, email or ticker")
    order = build_order("brand", a.provider, a.only)
    kept = [p for p in order if by in _BRAND_BY.get(p, {by})]
    if not kept:
        die(f"brand --by {by}: no provider in the order supports that kind of lookup")
    if len(kept) < len(order):
        skipped = ", ".join(p for p in order if p not in kept)
        NOTES.append(f"brand by {by}: {skipped} only looks brands up by domain, so it was skipped")
    order = kept
    estimate = None
    if "context" in order and not unavailable_reason("context", "brand"):
        estimate = CTX_BRAND_CREDITS * CTX_USD_PER_CREDIT * len(values)
    confirm_cost(estimate, a, f"brand lookup for {len(values)} value(s)")

    records, pending = [], []
    for i, value in enumerate(values, 1):
        for field in ("domain", "name", "email", "ticker"):
            setattr(a, field, None)
        setattr(a, by, str(value).strip())
        try:
            p, data, attempts, secs = run_chain("brand", order, OPS["brand"], lambda q, fn: fn(a))
        except AllFailed as e:
            info(f"# [{i}/{len(values)}] {value} -> FAILED ({attempts_line(e.attempts)[:160]})")
            records.append({"input": value, "ok": False, "error": attempts_line(e.attempts),
                            "attempts": [{"provider": x, "kind": k, "message": m} for x, k, m in e.attempts]})
            continue
        except JobPending as e:
            pending.append(e)
            records.append({"input": value, "ok": False, "pending": e.handle, "status": e.status})
            continue
        info(f"# [{i}/{len(values)}] {value} -> {p}")
        records.append({"input": value, "ok": True, "provider": p, "data": data})

    ok = [r for r in records if r.get("ok")]
    notes = list(dict.fromkeys(NOTES))
    flush_notes()
    providers = ", ".join(dict.fromkeys(r["provider"] for r in ok))
    if a.json:
        write_output({"op": "brand", "ok": bool(ok), "provider": providers, "notes": notes, "data": records}, a.out)
    else:
        write_output(records, a.out)
    sys.exit(3 if pending else (0 if ok else 2))


def register(sub, common):
    e = sub.add_parser("extract", parents=[common], help="structured JSON from page(s), in parallel")
    e.add_argument("urls", nargs="*", help="page URLs (or use --urls-file)")
    e.add_argument("--urls-file", dest="urls_file", metavar="FILE",
                   help="URLs from FILE: one per line, or .csv/.jsonl with a url column")
    e.add_argument("--schema", help="JSON Schema (inline JSON or @file.json)")
    e.add_argument("--prompt", help="what to extract, in words")
    e.add_argument("--concurrency", type=int, default=4, help="pages fetched in parallel (default 4)")
    e.add_argument("--zdr", action="store_true", help="zero data retention at the provider (+1 Firecrawl credit/page)")
    e.add_argument("--redact-pii", dest="redact_pii", nargs="?", const="true", metavar="JSON",
                   help="redact personal data (+4 credits/page); optional options as JSON")
    e.add_argument("--max-wait", type=float, default=300, help="seconds to wait for slow agent-backed pages")
    e.set_defaults(fn=cmd_extract)

    p = sub.add_parser("parse", parents=[common], help="text or JSON from local PDF, DOCX, XLSX or HTML files")
    p.add_argument("files", nargs="+", metavar="FILE", help="file or glob pattern (expanded by wi)")
    p.add_argument("--format", dest="formats", metavar="LIST",
                   help="output formats, comma-separated (markdown, html, json)")
    p.add_argument("--schema", help="JSON Schema for a json format (inline JSON or @file.json)")
    p.add_argument("--prompt", help="what to pull out, for a json format")
    p.add_argument("--pdf-mode", dest="pdf_mode", choices=("fast", "auto", "ocr"), help="PDF parser mode")
    p.add_argument("--ocr", action="store_true", help="OCR scanned pages (implies --pdf-mode ocr)")
    p.add_argument("--max-pages", dest="max_pages", type=int, help="stop after N PDF pages")
    p.add_argument("--page-markers", dest="page_markers", action="store_true", help="keep page boundaries in the text")
    p.add_argument("--pages", action="store_true", help="also return per-page markdown (PDF; no extra cost)")
    p.add_argument("--blocks", action="store_true", help="also return layout blocks with bounding boxes (PDF; no extra cost)")
    p.add_argument("--only-main-content", dest="only_main_content", action=argparse.BooleanOptionalAction, default=None,
                   help="keep only the main content (Firecrawl defaults to on; --no-only-main-content keeps everything)")
    p.add_argument("--redact-pii", dest="redact_pii", action="store_true", help="redact personal data (+4 credits/page)")
    p.add_argument("--include-tags", dest="include_tags", action="append", metavar="CSS",
                   help="keep only these CSS selectors (repeatable)")
    p.add_argument("--exclude-tags", dest="exclude_tags", action="append", metavar="CSS",
                   help="drop these CSS selectors (repeatable)")
    p.add_argument("--save", metavar="DIR", help="write <name>.md per file into DIR instead of printing")
    p.add_argument("--max-chars", dest="max_chars", type=int, default=20000,
                   help="clip printed content to N chars (0 = all)")
    p.set_defaults(fn=cmd_parse)

    b = sub.add_parser("brand", parents=[common], help="brand identity for a domain: logos, colors, fonts, socials")
    b.add_argument("values", nargs="+", metavar="DOMAIN", help="domain, or a name/email/ticker with --by")
    b.add_argument("--by", choices=("domain", "name", "email", "ticker"), default="domain",
                   help="what each argument is (default domain)")
    b.set_defaults(fn=cmd_brand)
