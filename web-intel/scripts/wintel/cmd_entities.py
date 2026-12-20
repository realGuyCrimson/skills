"""wintel.cmd_entities: `wi company`, `wi people`, `wi enrich`, `wi leads` (entities and lead lists)."""
from __future__ import annotations

import copy
import csv
import io
import json
import pathlib
import sys
from concurrent.futures import ThreadPoolExecutor

from wscore.core import *  # noqa: F401,F403

from .common import all_failed, deferred_common, deliver, pending, run_op  # noqa: F401
from .i_parallel import FINDALL_GENERATORS, TASK_PRICE, _leads_plan
from .output import confirm_cost, format_rows, info, read_rows, write_output  # noqa: F401
from .registry import OPS  # noqa: F401

# Contract keys first, so CSV headers and JSON stay stable; provider extras follow in their own order.
COMPANY_KEYS = ("name", "domain", "description", "industry", "hq", "employees", "founded", "revenue",
                "funding", "socials", "emails", "phones", "tech", "sources")
PERSON_KEYS = ("name", "title", "company", "domain", "location", "linkedin", "email", "emails", "phones",
               "sources")
COLUMN_TYPES = ("string", "number", "integer", "boolean", "array", "object")

ROW_PRICE = {"parallel": 0.10, "exa": 0.025}  # USD per row (I-parallel "base", I-exa "low")
DEFAULT_ROW_PRICE = 0.05                      # unknown provider price: estimate high enough to ask
ENRICH_CHUNK = 25                             # rows per enrich_batch call
ENRICH_FLUSH = 25                             # rewrite --out every N finished rows (resume support)
PREVIEW_LEADS = ("parallel",)                 # FindAll preview: ~$0.10 fixed, 5-10 candidates
LIST_FILTERS = {"countries", "country", "company_domains", "company_domain", "excluded_company_domains",
                "includeDomains", "include_domains", "excludeDomains", "exclude_domains"}


# ---------------------------------------------------------------- shared helpers


def _parse_filters(items):
    """--filter key=value (repeatable) -> dict for a.filters. List-valued keys split on commas."""
    out = {}
    for item in items or []:
        key, sep, val = str(item).partition("=")
        key = key.strip()
        if not sep or not key:
            die(f"--filter expects key=value, got {item!r}")
        val = val.strip()
        if key in LIST_FILTERS and "," in val:
            out[key] = [v.strip() for v in val.split(",") if v.strip()]
        else:
            out[key] = val
    return out


def _records(data):
    recs = data.get("records") if isinstance(data, dict) else data
    return [r for r in recs or [] if isinstance(r, dict)]


def _mode(data):
    return str(data.get("mode") or "") if isinstance(data, dict) else ""


def _normalized(rec, keys):
    """Contract keys first (non-null only), then any extra keys the provider returned."""
    out = {k: rec[k] for k in keys if rec.get(k) is not None}
    for k, v in rec.items():
        if k not in out and v is not None:
            out[k] = v
    return out


def _available(op, order):
    """First provider in `order` that has an adapter for `op` and a usable key / no credit pause."""
    adapters = OPS.get(op) or {}
    for p in order:
        if p in adapters and unavailable_reason(p, op) is None:
            return p
    return None


def _available_providers(op, order):
    """Every provider in `order` with an adapter for `op` and a usable key / no credit pause."""
    adapters = OPS.get(op) or {}
    return [p for p in order if p in adapters and unavailable_reason(p, op) is None]


def _err(e):
    return f"{e.kind}: {e.msg[:160]}" if isinstance(e, ProviderError) else f"{type(e).__name__}: {e}"


def _looks_domain(text):
    t = str(text or "").strip().lower()
    return "." in t and " " not in t and "@" not in t


def _lines(path):
    try:
        text = pathlib.Path(path).read_text(encoding="utf-8-sig")
    except OSError as e:
        die(f"cannot read {path}: {e}")
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def _run_targets(op, a, targets, fill):
    """Run `op` once per target through its chain. Returns (records, provider, attempts, seconds, failures).

    With --max-cost each target gets 1/N of the cap, so N targets cannot spend N x the cap."""
    order = build_order(op, getattr(a, "provider", None), getattr(a, "only", False))
    per_cap = None
    cap = getattr(a, "max_cost", None)
    if cap not in (None, "") and targets:
        try:
            per_cap = float(cap) / len(targets)
        except (TypeError, ValueError):
            per_cap = None
    recs, provider, secs_total, attempts_all, failures = [], None, 0.0, [], []
    for target in targets:
        args = copy.copy(a)
        if per_cap is not None:
            args.max_cost = per_cap
        fill(args, target)
        try:
            p, data, attempts, secs = run_chain(op, order, OPS.get(op) or {},
                                                lambda _p, fn, args=args: fn(args))
        except JobPending as e:
            pending(e, getattr(a, "json", False))
        except AllFailed as e:
            failures.append((target, e.attempts))
            attempts_all.extend(e.attempts)
            continue
        provider = provider or p
        secs_total += secs
        attempts_all.extend(attempts)
        recs.extend(_records(data))
    return recs, provider, attempts_all, secs_total, failures


def _report_targets(kind, a, recs, provider, attempts, secs, failures, keys):
    for target, att in failures:
        info(f"# {target}: all providers failed ({attempts_line(att)})")
    if not recs and failures:
        all_failed(kind, failures[-1][1], getattr(a, "json", False))
    recs = [_normalized(r, keys) for r in recs]
    deliver(kind, a, provider or "chain", recs, attempts, secs)


# ---------------------------------------------------------------- company


def cmd_company_search(a):
    a.action = "search"
    a.filters = _parse_filters(getattr(a, "filter", None)) or None
    p, data, attempts, secs = run_op("company", a, lambda _p, fn: fn(a))
    deliver("company", a, p, [_normalized(r, COMPANY_KEYS) for r in _records(data)], attempts, secs,
            extra=_mode(data))


def cmd_company_enrich(a):
    targets = [t.strip() for t in (getattr(a, "targets", None) or []) if t.strip()]
    if getattr(a, "file", None):
        targets += _lines(a.file)
    if not targets:
        die("company enrich needs at least one domain/name argument or --file FILE")
    confirm_cost(len(targets) * DEFAULT_ROW_PRICE, a, f"company enrich of {len(targets)} target(s)")

    def fill(args, target):
        args.action = "enrich"
        args.domain, args.name = (target, None) if _looks_domain(target) else (None, target)

    recs, provider, attempts, secs, failures = _run_targets("company", a, targets, fill)
    _report_targets("company", a, recs, provider, attempts, secs, failures, COMPANY_KEYS)


# ---------------------------------------------------------------- people


def cmd_people_search(a):
    filters = {}
    for key in ("title", "company", "location", "seniority"):
        val = getattr(a, key, None)
        if val:
            filters[key] = val
    filters.update(_parse_filters(getattr(a, "filter", None)))
    a.action = "search"
    a.filters = filters or None
    p, data, attempts, secs = run_op("people", a, lambda _p, fn: fn(a))
    deliver("people", a, p, [_normalized(r, PERSON_KEYS) for r in _records(data)], attempts, secs,
            extra=_mode(data))


def _person_targets(a):
    """--linkedin/--email/--name (+--company) may repeat; index i pairs the i-th value of each list."""
    li = list(getattr(a, "linkedin_url", None) or [])
    emails = list(getattr(a, "email", None) or [])
    names = list(getattr(a, "name", None) or [])
    comps = list(getattr(a, "company", None) or [])
    targets = []
    for i in range(max(len(li), len(emails), len(names), len(comps))):
        t = {"linkedin_url": li[i] if i < len(li) else None, "email": emails[i] if i < len(emails) else None,
             "name": names[i] if i < len(names) else None, "company": comps[i] if i < len(comps) else None}
        if t["linkedin_url"] or t["email"] or t["name"]:
            targets.append(t)
    if not targets:
        die("people enrich needs --linkedin URL, --email E, or --name N (with --company C); they may repeat")
    return targets


def cmd_people_enrich(a):
    def fill(args, target):
        args.action = "enrich"
        for key, val in target.items():
            setattr(args, key, val)

    targets = _person_targets(a)
    pref = [p.strip().lower() for p in str(getattr(a, "provider", None) or "").split(",") if p.strip()]
    price = 0.0 if getattr(a, "only", False) and pref and set(pref) == {"monid"} else DEFAULT_ROW_PRICE
    confirm_cost(len(targets) * price, a, f"people enrich of {len(targets)} target(s)")
    recs, provider, attempts, secs, failures = _run_targets("people_enrich", a, targets, fill)
    _report_targets("people", a, recs, provider, attempts, secs, failures, PERSON_KEYS)


# ---------------------------------------------------------------- columns


def parse_columns(spec):
    """'name:description:type,other:desc' -> [{'name','description','type'}]; type defaults to string, the
    description defaults to the name."""
    cols = []
    for part in str(spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        bits = [b.strip() for b in part.split(":")]
        if len(bits) > 3 or not bits[0]:
            die(f"bad column {part!r}: expected name[:description[:type]]")
        name = bits[0]
        desc = bits[1] if len(bits) > 1 and bits[1] else name
        typ = (bits[2] if len(bits) > 2 and bits[2] else "string").lower()
        if typ not in COLUMN_TYPES:
            die(f"column {name!r}: type must be one of {', '.join(COLUMN_TYPES)}")
        cols.append({"name": name, "description": desc, "type": typ})
    names = [c["name"] for c in cols]
    if len(names) != len(set(names)):
        die("duplicate column names in --columns")
    return cols


def _columns_from_file(path):
    try:
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8-sig"))
    except OSError as e:
        die(f"cannot read {path}: {e}")
    except json.JSONDecodeError as e:
        die(f"{path}: not valid JSON ({e})")
    if isinstance(data, dict):
        data = data.get("columns") or []
    if not isinstance(data, list):
        die(f"{path}: expected a JSON list of column names or {{name, description, type}} objects")
    cols = []
    for item in data:
        if isinstance(item, str) and item.strip():
            cols.append({"name": item.strip(), "description": item.strip(), "type": "string"})
        elif isinstance(item, dict) and (item.get("name") or item.get("column")):
            name = str(item.get("name") or item.get("column"))
            typ = str(item.get("type") or "string").lower()
            if typ not in COLUMN_TYPES:
                die(f"{path}: column {name!r}: type must be one of {', '.join(COLUMN_TYPES)}")
            cols.append({"name": name, "description": str(item.get("description") or name), "type": typ})
        else:
            die(f"{path}: each column needs a name")
    return cols


def _load_columns(a):
    if getattr(a, "columns_file", None):
        cols = _columns_from_file(a.columns_file)
    else:
        cols = parse_columns(getattr(a, "columns", None))
    if not cols:
        die('needs --columns "name:description:type,..." or --columns-file FILE.json')
    return cols


# ---------------------------------------------------------------- enrich


def _row_key(row, i, keycol):
    if keycol and row.get(keycol) not in (None, ""):
        return f"k:{row[keycol]}"
    return f"i:{i}"


def _truthy(val):
    return str(val).strip().lower() not in ("", "0", "false", "none", "no")


_RESUME_FORMATS = ("csv", "jsonl", "ndjson", "json")


def _prior_file_rows(path: pathlib.Path, suffix: str):
    """Rows from an enrich --out file, including the --json envelope enrich itself writes."""
    text = path.read_text(encoding="utf-8-sig")
    try:
        if suffix == "json":
            rows = json.loads(text)
        elif suffix in ("jsonl", "ndjson"):
            rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        else:
            rows = list(csv.DictReader(io.StringIO(text)))
    except json.JSONDecodeError:
        rows = None
    if isinstance(rows, dict):  # {"op": "enrich", ..., "data": [rows]}
        rows = rows.get("data") if isinstance(rows.get("data"), list) else rows.get("rows")
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict) or "_done" not in rows[0]:
        # --json with a .csv/.jsonl --out writes the envelope as whole-file JSON; read it that way.
        try:
            alt = json.loads(text)
        except json.JSONDecodeError:
            return rows if isinstance(rows, list) else []
        if isinstance(alt, dict):
            alt = alt.get("data") if isinstance(alt.get("data"), list) else alt.get("rows")
        if isinstance(alt, list) and alt and isinstance(alt[0], dict) and "_done" in alt[0]:
            return alt
    return rows if isinstance(rows, list) else []


def _prior_rows(path, keycol):
    """Finished rows from an earlier --out file (one with a `_done` column), keyed like the input rows."""
    if not path or not pathlib.Path(path).exists():
        return {}
    p = pathlib.Path(path)
    suffix = p.suffix.lower().lstrip(".")
    if suffix not in _RESUME_FORMATS:
        die(f"cannot resume from --out {path}: only .csv, .jsonl/.ndjson and .json tables can be resumed "
            f"(remove the file or use one of those formats)", 1)
    try:
        prior = _prior_file_rows(p, suffix)
    except OSError as e:
        die(f"cannot read {path} for resume: {e}", 1)
    if not prior or not isinstance(prior[0], dict) or "_done" not in prior[0]:
        return {}
    out = {}
    for i, row in enumerate(prior):
        if isinstance(row, dict) and _truthy(row.get("_done")):
            out[_row_key(row, i, keycol)] = row
    return out


def _flush(path, rows):
    """Rewrite --out mid-run so an interrupted table can be resumed (no header, no envelope)."""
    if not path or len(rows) < 2:
        return
    fmt = {"csv": "csv", "jsonl": "jsonl", "ndjson": "jsonl"}.get(pathlib.Path(path).suffix.lower().lstrip("."))
    text = format_rows(rows, fmt) if fmt else json.dumps(rows, ensure_ascii=False, indent=1, default=str) + "\n"
    pathlib.Path(path).write_text(text, encoding="utf-8")


def _merge_row(row, got):
    out = dict(row)
    if isinstance(got, dict):
        out.update({k: v for k, v in got.items() if k != "_done"})
    else:
        out["_error"] = "provider returned a non-object result"
    if out.get("_error"):
        out["_done"] = 0
    else:
        out.pop("_error", None)
        out["_done"] = 1
    return out


def _enrich_one(op, order, a, row, cols):
    try:
        _p, data, _attempts, _secs = run_chain(op, order, OPS.get(op) or {},
                                               lambda _p, fn: fn(row, cols, a))
    except JobPending as e:
        return {**row, "_error": f"job still {e.status}: {e.handle}; run `python3 wi.py job {e.handle}`",
                "_done": 0}
    except AllFailed as e:
        return {**row, "_error": attempts_line(e.attempts), "_done": 0}
    except Exception as e:  # noqa: BLE001 - one bad row never stops the table
        return {**row, "_error": _err(e), "_done": 0}
    return _merge_row(row, data)


def cmd_enrich(a):
    cols = _load_columns(a)
    rows = [r for r in read_rows(a.input) if isinstance(r, dict)]
    if not rows:
        die(f"{a.input}: no object rows to enrich")
    if getattr(a, "limit", None) is not None:
        if int(a.limit) < 1:
            die("--limit must be at least 1")
        rows = rows[:int(a.limit)]
    a.columns = cols
    order = build_order("enrich", a.provider, a.only)
    primary = _available("enrich", order)
    price = ROW_PRICE.get(primary, DEFAULT_ROW_PRICE)
    keycol = getattr(a, "key", None)
    prior = _prior_rows(getattr(a, "out", None), keycol)
    results, todo = {}, []
    for i, row in enumerate(rows):
        k = _row_key(row, i, keycol)
        if k in prior:
            results[i] = prior[k]
        else:
            todo.append((i, row))
    if todo:
        confirm_cost(len(todo) * price, a, f"enrich {len(todo)} row(s) at about ${price:.2f}/row")

    workers = max(1, int(getattr(a, "concurrency", None) or 1))
    done_count = 0

    def record(i, row_out):
        nonlocal done_count
        results[i] = row_out
        done_count += 1
        if done_count % ENRICH_FLUSH == 0:
            _flush(getattr(a, "out", None), [results[j] for j in sorted(results)])

    batch_fn = (OPS.get("enrich_batch") or {}).get(primary) if primary else None
    if batch_fn and len(todo) >= 2:
        for start in range(0, len(todo), ENRICH_CHUNK):
            chunk = todo[start:start + ENRICH_CHUNK]
            batch = None
            try:
                batch = batch_fn([row for _i, row in chunk], cols, a)
            except JobPending as e:
                info(f"# enrich_batch still {e.status}: {e.handle}; finishing those rows one by one")
            except Exception as e:  # noqa: BLE001
                info(f"# enrich_batch failed ({_err(e)}); finishing those rows one by one")
            if not isinstance(batch, list) or len(batch) != len(chunk):
                for i, row in chunk:
                    record(i, _enrich_one("enrich", order, a, row, cols))
            else:
                for (i, row), got in zip(chunk, batch):
                    record(i, _merge_row(row, got))
    elif workers > 1 and len(todo) > 1:
        def work(item):
            i, row = item
            return i, _enrich_one("enrich", order, a, row, cols)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for i, row_out in pool.map(work, todo):  # pool.map keeps the input order
                record(i, row_out)
    else:
        for i, row in todo:
            record(i, _enrich_one("enrich", order, a, row, cols))

    out_rows = [results[i] for i in sorted(results)]
    failed = [r for r in out_rows if r.get("_error")]
    ok = len(out_rows) - len(failed)
    deliver("enrich", a, primary or "chain", out_rows, [], 0.0,
            extra=f"{ok} ok, {len(failed)} failed")
    if not ok:
        sys.exit(2)


# ---------------------------------------------------------------- leads


def _leads_estimate(provider, a):
    n = getattr(a, "num", None)
    if n not in (None, ""):
        try:
            n = int(n)
        except (TypeError, ValueError):
            die(f"--num must be a whole number of rows, got {n!r}")
        if n < 1:
            die("--num must be at least 1")
    else:
        n = None
    if provider == "parallel":
        # Mirror the adapter's plan: generator fixed + per-match, plus enrichment at the cheapest fitting
        # processor. Without a budget the adapter returns a preview and skips enrichment, so only the preview bills.
        num = max(5, min(1000, n or 10))
        gen, limit, eproc = _leads_plan(num, len(getattr(a, "columns", None) or []), a)
        fixed, per = FINDALL_GENERATORS[gen]
        return fixed + per * limit + (TASK_PRICE[eproc] * limit if eproc else 0.0)
    if provider == "tinyfish":
        return 0.10 * (n or 1)  # TinySet: $0.10 per completed row
    if provider == "firecrawl":
        cap = getattr(a, "max_cost", None)
        try:
            return float(cap) if cap not in (None, "") else DEFAULT_ROW_PRICE * (n or 10)
        except (TypeError, ValueError):
            return DEFAULT_ROW_PRICE * (n or 10)
    return DEFAULT_ROW_PRICE * (n or 10)


def cmd_leads(a):
    cols = _load_columns(a)
    query = str(getattr(a, "query", None) or "").strip()
    if not query:
        die("leads needs an ideal-customer description")
    a.columns = cols
    order = build_order("leads", a.provider, a.only)
    primary = _available("leads", order)
    if primary not in PREVIEW_LEADS and getattr(a, "num", None) in (None, ""):
        die("leads needs -n N (target rows); only parallel has a preview mode (FindAll preview, ~$0.10, "
            "5-10 rows)", 2)
    if isinstance(getattr(a, "exclude", None), str):
        a.exclude = [x.strip() for x in a.exclude.split(",") if x.strip()] or None
    # The chain falls back down `order`, so confirm the priciest provider that could serve the run: a parallel
    # preview estimate must not let a tinyfish fallback bill $0.10/row without --yes. A provider whose cheapest
    # plan cannot fit --max-cost would be skipped by the chain, so it does not set the estimate.
    providers = _available_providers("leads", order)
    estimates, last_error = [], None
    for p in providers:
        try:
            estimates.append(_leads_estimate(p, a))
        except ProviderError as e:
            last_error = last_error or e
    if not estimates and last_error is not None:
        die(f"leads: {last_error.msg}", 2)
    est = max(estimates) if estimates else None
    confirm_cost(est, a, f"leads via {primary or 'the chain'}")
    try:
        p, data, attempts, secs = run_chain("leads", order, OPS.get("leads") or {},
                                            lambda _p, fn: fn(a))
    except JobPending as e:
        pending(e, a.json)
    except AllFailed as e:
        all_failed("leads", e.attempts, a.json)
    rows = data.get("rows") if isinstance(data, dict) else data
    deliver("leads", a, p, [r for r in rows or [] if isinstance(r, dict)], attempts, secs,
            extra=_mode(data))


# ---------------------------------------------------------------- parser


def register(sub, common):
    """Add this group's subparsers to `sub` (each with parents=[common] and set_defaults(fn=...))."""
    deferred = deferred_common(common)
    co = sub.add_parser("company", parents=[common], help="company search and enrichment")
    csub = co.add_subparsers(dest="action", required=True, metavar="action")
    cs = csub.add_parser("search", parents=[deferred], help="find companies from a description")
    cs.add_argument("query")
    cs.add_argument("--filter", action="append", metavar="KEY=VALUE",
                    help="provider filter, repeatable (e.g. country=US, employees_min=50)")
    cs.add_argument("-n", "--num", type=int, metavar="N", help="max records (provider caps apply)")
    cs.add_argument("--deep", action="store_true", help="context.dev ultra mode (costlier)")
    cs.add_argument("--alexandria", action="store_true", help="Firecrawl Alexandria tools (billed per record)")
    cs.set_defaults(fn=cmd_company_search)
    ce = csub.add_parser("enrich", parents=[deferred], help="filled company record(s) for a domain or name")
    ce.add_argument("targets", nargs="*", metavar="domain-or-name")
    ce.add_argument("--file", metavar="FILE", help="one domain or name per line")
    ce.add_argument("-n", "--num", type=int, metavar="N", help="max records per target")
    ce.add_argument("--deep", action="store_true", help="context.dev ultra mode (costlier)")
    ce.add_argument("--alexandria", action="store_true", help="Firecrawl Alexandria tools (billed per record)")
    ce.set_defaults(fn=cmd_company_enrich)

    pe = sub.add_parser("people", parents=[common], help="people search and enrichment")
    psub = pe.add_subparsers(dest="action", required=True, metavar="action")
    ps = psub.add_parser("search", parents=[deferred], help="find people from a description")
    ps.add_argument("query")
    ps.add_argument("--title", help="job title filter")
    ps.add_argument("--company", help="current employer filter")
    ps.add_argument("--location", help="location filter")
    ps.add_argument("--seniority", help="seniority filter (e.g. director)")
    ps.add_argument("--filter", action="append", metavar="KEY=VALUE", help="extra provider filter, repeatable")
    ps.add_argument("-n", "--num", type=int, metavar="N", help="max records (provider caps apply)")
    ps.add_argument("--deep", action="store_true", help="context.dev ultra mode (costlier)")
    ps.add_argument("--alexandria", action="store_true", help="Firecrawl Alexandria tools (billed per record)")
    ps.set_defaults(fn=cmd_people_search)
    px = psub.add_parser("enrich", parents=[deferred], help="fill one person record from clues")
    px.add_argument("--linkedin", dest="linkedin_url", action="append", metavar="URL",
                    help="LinkedIn profile URL (repeatable)")
    px.add_argument("--email", action="append", metavar="E", help="email address (repeatable)")
    px.add_argument("--name", action="append", metavar="N", help="full name (repeatable; pairs with --company)")
    px.add_argument("--company", action="append", metavar="C", help="company name to disambiguate (repeatable)")
    px.set_defaults(fn=cmd_people_enrich)

    en = sub.add_parser("enrich", parents=[common], help="add columns to every row of a table")
    en.add_argument("input", metavar="INPUT.csv|jsonl|json")
    en.add_argument("--columns", metavar="SPEC", help="name:description:type,... (commas between columns)")
    en.add_argument("--columns-file", dest="columns_file", metavar="F.json",
                    help="JSON list of {name, description, type}")
    en.add_argument("--key", metavar="COL", help="column that identifies a row for resume (default: row number)")
    en.add_argument("--concurrency", type=int, default=4, metavar="N", help="parallel per-row calls (default 4)")
    en.add_argument("--limit", type=int, metavar="N", help="only the first N input rows (default: all)")
    en.set_defaults(fn=cmd_enrich)

    le = sub.add_parser("leads", parents=[common], help="build a lead list from an ideal-customer description")
    le.add_argument("query")
    le.add_argument("--columns", metavar="SPEC", help="name:description:type,... (commas between columns)")
    le.add_argument("--columns-file", dest="columns_file", metavar="F.json",
                    help="JSON list of {name, description, type}")
    le.add_argument("-n", "--num", type=int, metavar="N", help="target rows (needed unless using a preview)")
    le.add_argument("--exclude", metavar="A,B", help="companies or domains to exclude, comma separated")
    le.add_argument("--generator", choices=("preview", "base", "core", "pro"),
                    help="Parallel FindAll generator (preview $0.10; base $0.25+$0.03/match; core $2+$0.15/match; "
                         "pro $10+$1/match); without one and without --max-cost a $0.10 preview runs")
    le.add_argument("--max-wait", dest="max_wait", type=float, default=300, metavar="SECONDS",
                    help="how long to wait before handing back a job handle (default 300)")
    le.set_defaults(fn=cmd_leads)
