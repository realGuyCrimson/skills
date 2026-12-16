"""wintel.i_tinyfish: TinyFish adapters for the professional `wi` commands (extraction, enrichment, leads, monitoring...).

CAPS maps a pro op name to its adapter; wintel/registry.py builds the tables. See reference/ARCHITECTURE.md.
"""
from __future__ import annotations

from wscore.core import *  # noqa: F401,F403

TF_MONITORS = f"{TF_AGENT}/monitors"
TF_DATASETS = f"{TF_AGENT}/datasets"
TF_WALLET = f"{TF_AGENT}/wallet"
TF_USAGE = f"{TF_AGENT}/usage"
ROW_COST = 0.10  # USD per complete TinySet row; incomplete/skipped/failed rows are free (pricing docs)
AGENT_STEP_COST = 0.016  # USD per TinyAgent step
AGENT_DEFAULT_STEPS = 150  # TinyFish's own cap when agent_config.max_steps is not sent
MONITOR_RUN_COST = 0.005  # USD per Monitor check (baseline, scheduled or run-now)


def _opt(a, name, default=None):
    return getattr(a, name, default)


_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")  # ids that go into a URL path (ARCHITECTURE.md rule 7)


def _job_id(v, what):
    """Validate an id that goes into a URL path; fullmatch, so a trailing newline is rejected too."""
    ident = str(v or "")
    if not _ID_RE.fullmatch(ident):
        raise ProviderError("unsupported", f"{what}: id {ident!r} contains characters that are not allowed "
                                           "in a URL path")
    return ident


def _need_id(a, what):
    """The validated (unquoted) id for a URL path; quote it with _path_id at the call site."""
    ident = str(_opt(a, "id") or "")
    if not ident:
        raise ProviderError("unsupported", f"{what} needs --id")
    return _job_id(ident, what)


def _path_id(ident: str) -> str:
    return urllib.parse.quote(str(ident), safe="")


def _wait(a, default):
    """a.max_wait in seconds; 0 is a real value (check once, then hand back a job handle)."""
    value = _opt(a, "max_wait")
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------------------------------------- extract

TF_SCHEMA_KEYS = {"anyOf", "enum", "format", "items", "maxItems", "maximum", "minItems", "minimum",
                  "nullable", "properties", "propertyOrdering", "required", "type"}
TF_SCHEMA_BAD = {"additionalProperties", "const", "example", "examples", "oneOf"}
TF_SCHEMA_ANNOTATIONS = {"$schema", "default", "description", "title"}  # pure annotations; dropped, not refused
TF_FORMATS = {"date", "date-time", "duration", "time"}


def _schema_problem(s, depth=0):
    """First rule of TinyFish's output_schema validator (structured-output docs) that `s` breaks, or ''."""
    if depth > 10:
        return "nesting deeper than 10 levels"
    if isinstance(s, bool):
        return "a literal boolean schema node"
    if not isinstance(s, dict):
        return ""
    for k in s:
        if k in TF_SCHEMA_BAD or k not in TF_SCHEMA_KEYS:
            return f'field "{k}" is not supported'
    t = s.get("type")
    if isinstance(t, list):
        return "a type array (use type + nullable: true)"
    if t is not None and not isinstance(t, str):
        return "a non-string type"
    fmt = s.get("format")
    if isinstance(fmt, str) and fmt not in TF_FORMATS:
        return f'format "{fmt}" (only {", ".join(sorted(TF_FORMATS))})'
    props = s.get("properties")
    for v in (props.values() if isinstance(props, dict) else ()):
        p = _schema_problem(v, depth + 1)
        if p:
            return p
    branches = s.get("anyOf")
    for v in (branches if isinstance(branches, list) else ()):
        p = _schema_problem(v, depth + 1)
        if p:
            return p
    if isinstance(s.get("items"), dict):
        return _schema_problem(s["items"], depth + 1)
    return ""


def _strip_annotations(node):
    """Copy of a schema node without annotation-only keys; returns (copy, count dropped).

    TinyFish's validator only accepts the 13 execution keywords, so `description`, `title`, `$schema` and
    `default` (which carry no validation semantics) are dropped with a NOTE instead of refusing the request.
    """
    if isinstance(node, list):
        out, dropped = [], 0
        for v in node:
            clean, n = _strip_annotations(v)
            out.append(clean)
            dropped += n
        return out, dropped
    if not isinstance(node, dict):
        return node, 0
    out, dropped = {}, 0
    for k, v in node.items():
        if k in TF_SCHEMA_ANNOTATIONS:
            dropped += 1
        elif k == "properties" and isinstance(v, dict):
            props = {}
            for pname, sub in v.items():
                props[pname], n = _strip_annotations(sub)
                dropped += n
            out[k] = props
        elif k in ("items", "anyOf"):
            out[k], n = _strip_annotations(v)
            dropped += n
        else:
            out[k] = v
    return out, dropped


def _check_schema(schema):
    """Refuse locally what the API would reject with 400 before execution (no billable run started).

    Returns the schema to send: annotation-only keys are stripped first, with a NOTE.
    """
    if not isinstance(schema, dict):
        raise ProviderError("unsupported", "TinyFish output_schema must be a JSON object")
    schema, dropped = _strip_annotations(schema)
    size = len(json.dumps(schema))
    if size > 64_000:
        raise ProviderError("unsupported", f"TinyFish output_schema is {size:,} bytes; the maximum is 64 KB")
    if "anyOf" in schema:
        raise ProviderError("unsupported", "TinyFish output_schema does not support a top-level anyOf")
    if schema.get("type") not in (None, "object"):
        raise ProviderError("unsupported", 'TinyFish output_schema must declare type "object" at the top level')
    problem = _schema_problem(schema)
    if problem:
        raise ProviderError("unsupported", f"TinyFish output_schema: {problem}")
    if dropped:
        NOTES.append(f"TinyFish output_schema: dropped {dropped} annotation field(s) (description, title, $schema, "
                     "default) that its validator does not accept")
    return schema


def _agent_config(a):
    cfg = {"max_duration_seconds": max(1, int(_opt(a, "max_duration", 0) or 420))}
    steps = None
    raw = _opt(a, "max_steps")
    if raw:
        try:
            steps = max(1, min(500, int(raw)))
        except (TypeError, ValueError):
            raise ProviderError("unsupported", f"--max-steps must be an integer 1-500, not {raw!r}")
    cap = _opt(a, "max_cost")
    if cap not in (None, ""):
        try:
            cap = float(cap)
        except (TypeError, ValueError):
            raise ProviderError("unsupported", f"--max-cost must be a USD amount, not {cap!r}")
        allowed = int(cap / AGENT_STEP_COST + 1e-9)
        if allowed < 1:
            raise ProviderError("unsupported", f"--max-cost ${cap:.2f} is under one TinyAgent step "
                                             f"(${AGENT_STEP_COST:.3f}); nothing was started")
        if (steps or AGENT_DEFAULT_STEPS) > allowed:
            NOTES.append(f"--max-cost ${cap:.2f} caps the TinyFish agent run at {allowed} step(s)")
            steps = allowed
    if steps:
        cfg["max_steps"] = steps
    if _opt(a, "strict"):
        cfg["mode"] = "strict"
    return cfg


def finish_tinyfish_agent(rid, max_wait):
    """Finish a TinyAgent run and return the extracted object (also the wi job finisher for `extract`)."""
    rid = _job_id(rid, "tinyfish-agent")
    qid = _path_id(rid)
    st = poll(lambda: api("tinyfish", "GET", f"{TF_AGENT}/runs/{qid}", timeout=60),
              lambda s: str(s.get("status", "")).upper() in ("COMPLETED", "FAILED", "CANCELLED"),
              max_wait, 5, f"tinyfish-agent:{rid}")
    status = str(st.get("status", "")).upper()
    if status != "COMPLETED":
        raise ProviderError("http", f"agent run {status}: {_err_text(json.dumps(st.get('error') or {}))}")
    res = st.get("result")
    if isinstance(res, dict) and str(res.get("status", "")).lower() in ("failure", "failed", "error"):
        raise ProviderError("empty", f"agent reported failure: {res.get('reason') or res.get('error') or res}")
    if res in (None, "", {}, []):
        raise ProviderError("empty", "agent returned no result")
    return res


def tinyfish_extract(url, a):
    schema = getattr(a, "schema", None)
    goal = getattr(a, "prompt", None)
    if schema:
        schema = _check_schema(schema)
        goal = goal or "Extract the data described by the schema from this page."
    elif not str(goal or "").strip():
        raise ProviderError("unsupported", "TinyFish extract needs --schema and/or --prompt; nothing was started")
    else:
        goal = str(goal) + "\nReturn the result as JSON."
    body = {"url": url, "goal": goal, "agent_config": _agent_config(a)}
    if schema:
        body["output_schema"] = schema  # native, validated field (the schema wins over the prompt)
    if getattr(a, "stealth", False):
        body["browser_profile"] = "stealth"
    if getattr(a, "proxy", None):
        body["proxy_config"] = {"enabled": True, "country_code": a.proxy.upper()}
    steps = body["agent_config"].get("max_steps") or AGENT_DEFAULT_STEPS
    NOTES.append(f"TinyFish agent bills ${AGENT_STEP_COST:.3f}/step; at most {steps} step(s) "
                 f"(about ${steps * AGENT_STEP_COST:.2f}) and {body['agent_config']['max_duration_seconds']}s "
                 "wall clock (pass --max-duration to change)")
    try:
        r = api("tinyfish", "POST", f"{TF_AGENT}/automation/run-async", body=body, timeout=60)
    except ProviderError as e:
        if e.status == 400:
            raise ProviderError("unsupported", f"TinyFish rejected the request: {e.msg}")
        if e.status == 403 and ("max_steps" in body["agent_config"] or "mode" in body["agent_config"]):
            raise ProviderError("forbidden", f"TinyFish refused agent_config (mode/max_steps need the beta program): {e.msg}")
        raise
    rid = r.get("run_id")
    if r.get("error") or not rid:
        raise ProviderError("http", f"could not start run: {_err_text(json.dumps(r.get('error') or r))}")
    return finish_tinyfish_agent(rid, _wait(a, 300))


# -------------------------------------------------------------------------------------------------------- monitor

CRON_RE = re.compile(r"^(CRON_TZ=\S+\s+)?\S+(\s+\S+){4}$")


def _is_url(s) -> bool:
    return str(s or "").strip().lower().startswith(("http://", "https://"))


def _monitor_type(target, a) -> str:
    kind = str(_opt(a, "type") or "").lower()
    if kind in ("fetch", "page"):
        return "fetch"
    if kind in ("search", "topic"):
        return "search"
    return "fetch" if _is_url(target) else "search"


def _cron(a, mtype) -> str:
    """A five-field cron (or CRON_TZ-prefixed one), or a few plain-word schedules turned into one."""
    sched = str(_opt(a, "schedule") or "").strip()
    if not sched:
        raise ProviderError("unsupported", "monitor needs --schedule (a five-field cron expression)")
    note = None
    if CRON_RE.match(sched):
        cron = sched
    else:
        words = re.sub(r"\s+", " ", sched.lower()).strip()
        every = re.fullmatch(r"every (\d+) (minutes?|mins?|hours?|hrs?|days?)", words)
        if every:
            n, unit = int(every.group(1)), every.group(2)
            if unit.startswith("min"):
                if not 1 <= n <= 59 or 60 % n:
                    raise ProviderError("unsupported", f"monitor: {sched!r} does not divide the hour evenly "
                                                       f"({n} minutes); pass a five-field cron")
                cron = f"*/{n} * * * *"
            elif unit.startswith("hour"):
                if not 1 <= n <= 23 or 24 % n:
                    raise ProviderError("unsupported", f"monitor: {sched!r} does not divide the day evenly "
                                                       f"({n} hours); pass a five-field cron")
                cron = f"0 */{n} * * *"
            elif unit.startswith("day"):
                if n != 1:
                    raise ProviderError("unsupported", f"monitor: {sched!r} cannot run evenly in a cron "
                                                       "(calendar months have different lengths); pass a five-field cron")
                cron = "0 0 * * *"
        elif words in ("hourly", "every hour"):
            cron = "0 * * * *"
        elif words in ("daily", "every day"):
            cron, note = "0 9 * * *", "monitor schedule 'daily' -> 09:00 UTC; pass a cron to choose another time"
        elif words in ("weekdays", "every weekday"):
            cron, note = "0 9 * * 1-5", "monitor schedule 'weekdays' -> 09:00 UTC Mon-Fri; pass a cron to choose"
        elif words in ("weekly", "every week"):
            cron, note = "0 9 * * 1", "monitor schedule 'weekly' -> 09:00 UTC on Monday; pass a cron to choose"
        else:
            raise ProviderError("unsupported", f"monitor: can't turn {sched!r} into a cron; pass a five-field cron")
    if note:
        NOTES.append(note)
    if mtype == "search":
        step = re.fullmatch(r"\*/(\d+) \* \* \* \*", cron)
        if step and int(step.group(1)) < 30:
            raise ProviderError("unsupported", "TinyMonitor topic schedules must keep runs at least 30 minutes apart")
    return cron


def _selector_list(value):
    """CSS selectors from a list, or a comma-separated string (TinyMonitor caps each list at 20)."""
    if not value:
        return []
    items = value.split(",") if isinstance(value, str) else list(value)
    return [str(s).strip() for s in items if str(s).strip()][:20]


def _monitor_config(mtype, a):
    target = str(_opt(a, "target") or "").strip()
    if mtype == "fetch":
        if not _is_url(target):
            raise ProviderError("unsupported", "monitor create needs --target as an http(s) URL for a Page monitor")
        cfg = {"url": target}
        fmt = str(_opt(a, "format") or "").strip().lower()
        if fmt:
            if fmt not in ("json", "markdown", "html"):
                raise ProviderError("unsupported", f"monitor --format must be json, markdown or html, not {fmt!r}")
            cfg["format"] = fmt
        selectors = _selector_list(_opt(a, "select"))
        if selectors:
            cfg["include_selectors"] = selectors
        drop = _selector_list(_opt(a, "drop"))
        if drop:
            cfg["exclude_selectors"] = drop
        return cfg
    if not target:
        raise ProviderError("unsupported", "monitor create needs --target as a search query for a Topic monitor")
    cfg = {"query": target[:2000]}
    num = _opt(a, "num")
    if num:
        try:
            cfg["result_limit"] = max(1, min(10, int(num)))
        except (TypeError, ValueError):
            raise ProviderError("unsupported", f"monitor --num must be a result count 1-10, not {num!r}")
    since = _opt(a, "since")
    if since:
        try:
            when = parse_when(since)
        except SystemExit:
            raise ProviderError("unsupported", f"monitor: can't parse --since {since!r}")
        cfg["recency_minutes"] = max(1, min(5_256_000, int((now_utc() - when).total_seconds() // 60)))
    return cfg


def _monitor_view(m, events=None) -> dict:
    m = m if isinstance(m, dict) else {}
    cfg = m.get("config") or {}
    return {
        "id": m.get("id"),
        "status": m.get("status"),
        "target": cfg.get("url") or cfg.get("query"),
        "schedule": m.get("schedule_cron"),
        "events": events or [],
        "name": m.get("name"),
        "type": m.get("type"),
        "webhook": m.get("webhook_url"),
        "last_error": m.get("last_error"),
        "created_at": m.get("created_at"),
        "config": cfg,
    }


def _field_runs(field, span):
    """Times per span for one cron field ('*', '*/n' or a fixed number), or None when it is not that simple."""
    if field == "*":
        return span
    m = re.fullmatch(r"\*/(\d+)", field)
    if m:
        n = int(m.group(1))
        return span // n if n > 0 and span % n == 0 else None
    if re.fullmatch(r"\d+", field):
        return 1
    return None


def _runs_per_day(cron):
    """Scheduled runs a day for a simple daily-month cron, or None when the fields are lists/ranges/fixed days."""
    fields = str(cron or "").split()
    if len(fields) == 6 and fields[0].upper().startswith("CRON_TZ="):
        fields = fields[1:]
    if len(fields) != 5:
        return None
    minute, hour, dom, month, dow = fields
    if dom != "*" or month != "*" or dow != "*":
        return None
    minutes, hours = _field_runs(minute, 60), _field_runs(hour, 24)
    if not minutes or not hours:
        return None
    return minutes * hours


def _monitor_create(a):
    target = _opt(a, "target")
    if not str(target or "").strip():
        raise ProviderError("unsupported", "monitor create needs --target (a URL or a search query)")
    mtype = _monitor_type(target, a)
    body = {"type": mtype, "config": _monitor_config(mtype, a), "schedule_cron": _cron(a, mtype)}
    name = str(_opt(a, "name") or "").strip()
    if name:
        body["name"] = name[:100]
    purpose = str(_opt(a, "goal") or "").strip()
    if purpose:
        body["purpose"] = purpose[:2000]
    webhook = str(_opt(a, "webhook") or "").strip()
    if webhook:
        if not webhook.lower().startswith(("http://", "https://")):
            raise ProviderError("unsupported", "monitor --webhook must be an http(s) URL")
        body["webhook_url"] = webhook
    NOTES.append(f"creating a Monitor captures a baseline check (billed ${MONITOR_RUN_COST:.3f} plus its Search/Fetch)")
    runs = _runs_per_day(body["schedule_cron"])
    if runs:
        NOTES.append(f"TinyFish Monitor bills ${MONITOR_RUN_COST:.3f} per scheduled run; this schedule runs about "
                     f"{runs} time(s) a day (about ${runs * MONITOR_RUN_COST:.2f}/day, "
                     f"${runs * MONITOR_RUN_COST * 30:.2f}/month) plus each run's Search/Fetch")
    else:
        NOTES.append(f"TinyFish Monitor bills ${MONITOR_RUN_COST:.3f} per scheduled run plus each run's Search/Fetch")
    r = api("tinyfish", "POST", TF_MONITORS, body=body, timeout=60)
    return _monitor_view(r.get("monitor") or r, [r["run"]] if r.get("run") else [])


def _monitor_list():
    r = api("tinyfish", "GET", TF_MONITORS, timeout=60)
    return [_monitor_view(m) for m in (r.get("monitors") or [])]


def _monitor_get(a):
    mid = _need_id(a, "monitor get")
    r = api("tinyfish", "GET", f"{TF_MONITORS}/{_path_id(mid)}", timeout=60)
    return _monitor_view(r.get("monitor") or r)


def _monitor_delete(a):
    mid = _need_id(a, "monitor delete")
    r = api("tinyfish", "DELETE", f"{TF_MONITORS}/{_path_id(mid)}", timeout=60)
    return {"id": r.get("id") or mid, "deleted": bool(r.get("deleted", True)), "status": "deleted",
            "target": None, "schedule": None, "events": []}


def _monitor_run(a):
    mid = _need_id(a, "monitor run")
    qid = _path_id(mid)
    r = api("tinyfish", "POST", f"{TF_MONITORS}/{qid}/runs", timeout=120)
    run = r.get("run") or {}
    if not run:
        raise ProviderError("empty", "monitor run returned no result")
    NOTES.append("monitor run-now bills $0.005 plus the Search/Fetch and sends no webhook or email")
    try:
        m = api("tinyfish", "GET", f"{TF_MONITORS}/{qid}", timeout=60)
    except ProviderError as e:
        if e.kind in ("nokey", "exhausted", "auth"):
            raise
        return {"id": mid, "status": run.get("outcome") or run.get("status") or "ran",
                "target": None, "schedule": None, "events": [run]}
    return _monitor_view(m.get("monitor") or m, [run])


def tinyfish_monitor(action, a):
    action = str(action or "").lower()
    if action == "create":
        return _monitor_create(a)
    if action == "list":
        return _monitor_list()
    if action == "get":
        return _monitor_get(a)
    if action == "delete":
        return _monitor_delete(a)
    if action == "run":
        return _monitor_run(a)
    if action == "events":
        raise ProviderError("unsupported", "TinyMonitor keeps run history in the dashboard only; the REST API has no "
                            "run-history/events endpoint. `monitor run` records a check now and returns its result.")
    raise ProviderError("unsupported", f"monitor: unknown action {action!r} (create, list, get, delete, run, events)")


# -------------------------------------------------------------------------------------------------------- dataset

def _col_type(t) -> str:
    t = str(t or "string").strip().lower()
    return {"text": "string", "str": "string", "int": "number", "integer": "number", "float": "number",
            "bool": "boolean", "link": "url"}.get(t, t if t in ("string", "number", "boolean", "url", "date") else "string")


def _columns_arg(a) -> list:
    """a.columns as a list: a JSON string and a comma-separated string are accepted too."""
    cols = _opt(a, "columns")
    if isinstance(cols, str):
        try:
            cols = json.loads(cols)
        except json.JSONDecodeError:
            cols = [c.strip() for c in cols.split(",") if c.strip()]
    return cols if isinstance(cols, list) else []


def _dataset_spec(a, query):
    """The caller's columns as a TinySet spec, or None (then the prompt lets TinySet plan the columns)."""
    cols = []
    for c in _columns_arg(a)[:10]:
        if isinstance(c, str):
            c = {"name": c}
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip()
        if not name:
            continue
        col = {"name": name, "type": _col_type(c.get("type")), "is_primary_key": bool(c.get("is_primary_key"))}
        if c.get("label"):
            col["label"] = str(c["label"])[:200]
        hint = c.get("description") or c.get("retrieval_hint")
        if hint:
            col["retrieval_hint"] = str(hint)[:2000]
        for key in ("format", "examples", "is_unique"):
            if c.get(key):
                col[key] = c[key]
        cols.append(col)
    if not cols:
        return None
    marked = [c for c in cols if c["is_primary_key"] and c["type"] != "boolean"]
    key = marked[0] if marked else next((c for c in cols if c["type"] != "boolean"), cols[0])
    for c in cols:
        c["is_primary_key"] = c is key
    name = re.sub(r"\s+", " ", str(_opt(a, "name") or query or "Dataset")).strip()[:200] or "Dataset"
    return {"name": name, "description": str(query or name)[:2000], "columns": cols}


def _target_rows(a):
    """a.num as target rows (1-250), or None when not asked for."""
    n = _opt(a, "num")
    if n in (None, ""):
        return None
    try:
        n = int(n)
    except (TypeError, ValueError):
        raise ProviderError("unsupported", f"--num must be a whole number of rows (1-250), not {n!r}")
    if n < 1:
        raise ProviderError("unsupported", "--num must be at least 1 row")
    if n > 250:
        NOTES.append("TinySet fills at most 250 rows per run; --num capped at 250")
        n = 250
    return n


def _check_budget(a, rows) -> float:
    """Refuse a fill whose list price exceeds a.max_cost (USD). Returns the estimate."""
    est = rows * ROW_COST
    cap = _opt(a, "max_cost")
    if cap not in (None, ""):
        try:
            cap = float(cap)
        except (TypeError, ValueError):
            raise ProviderError("unsupported", f"--max-cost must be a USD amount, not {cap!r}")
        if est > cap + 1e-9:
            raise ProviderError("unsupported", f"{rows} rows cost about ${est:.2f} at ${ROW_COST:.2f}/row, "
                                f"over --max-cost ${cap:.2f}")
    return est


def _create_dataset(a, query, rows, populate=True):
    body = {"populate": bool(populate)}
    if rows:
        body["target_rows"] = rows
    spec = _dataset_spec(a, query)
    if spec:
        body["spec"] = spec
    elif query:
        body["prompt"] = str(query)[:15000]
    else:
        raise ProviderError("unsupported", "dataset create needs --query and/or --columns")
    return api("tinyfish", "POST", TF_DATASETS, body=body, timeout=_opt(a, "timeout") or 120)


def _dataset_rows(dsid, limit=2000):
    rows, cols, after = [], [], None
    for _ in range(5):
        r = api("tinyfish", "GET", f"{TF_DATASETS}/{dsid}/rows",
                params={"limit": limit, "after": after}, timeout=60)
        cols = r.get("columns") or cols
        for row in r.get("rows") or []:
            data = dict(row.get("data") or {})
            data["_sources"] = []
            if row.get("_id"):
                data["_id"] = row["_id"]
            rows.append(data)
        after = r.get("next_cursor")
        if not r.get("truncated") or not after:
            break
    return rows, cols


def _dataset_done(d) -> bool:
    status = str(d.get("status") or "").lower()
    if status in ("ready", "failed", "cancelled"):
        return True
    if status == "empty":  # no rows landed yet; terminal only once the run itself ended
        return str((d.get("run") or {}).get("status") or "").lower() in ("done", "failed", "cancelled")
    return False


def _dataset_create(a):
    rows = _target_rows(a)
    populate = _opt(a, "populate", True)
    populate = True if populate is None else bool(populate)
    if populate and not rows:
        raise ProviderError("unsupported", "dataset create starts a fill billed $0.10 per row; "
                                           "pass --num N (1-250) or --no-populate")
    if populate:
        est = _check_budget(a, rows)
        NOTES.append(f"TinySet bills about ${est:.2f} for {rows} rows ($0.10 per complete row); incomplete rows are free")
    ds = _create_dataset(a, _opt(a, "query"), rows, populate)
    if not ds.get("id"):
        raise ProviderError("empty", "TinySet did not return a dataset id")
    return ds


def tinyfish_dataset(action, a):
    action = str(action or "").lower()
    if action == "create":
        return _dataset_create(a)
    if action == "list":
        return api("tinyfish", "GET", TF_DATASETS, params={"limit": _opt(a, "limit")}, timeout=60)
    if action == "get":
        return api("tinyfish", "GET", f"{TF_DATASETS}/{_path_id(_need_id(a, 'dataset get'))}", timeout=60)
    if action == "rows":
        return api("tinyfish", "GET", f"{TF_DATASETS}/{_path_id(_need_id(a, 'dataset rows'))}/rows",
                   params={"limit": _opt(a, "limit"), "after": _opt(a, "after")}, timeout=60)
    if action == "delete":
        return api("tinyfish", "DELETE", f"{TF_DATASETS}/{_path_id(_need_id(a, 'dataset delete'))}", timeout=60)
    raise ProviderError("unsupported", f"dataset: unknown action {action!r} (create, list, get, rows, delete)")


# ---------------------------------------------------------------------------------------------------------- leads

def _column_names(cols) -> list:
    """TinySet column objects as the bare column names the `leads` result shape documents."""
    names = []
    for c in cols or []:
        if isinstance(c, dict):
            if c.get("name"):
                names.append(str(c["name"]))
        elif c:
            names.append(str(c))
    return names


def _leads_view(dsid, rows, cols, mode="tinyset"):
    return {"id": dsid, "rows": rows, "columns": _column_names(cols), "mode": mode}


def _dataset_rows_or_empty(dsid):
    try:
        return _dataset_rows(dsid)
    except ProviderError:
        return [], []


def finish_tinyfish_leads(dsid, max_wait):
    """Wait for a TinySet fill to finish and return its rows (wi job finisher for `leads`)."""
    dsid = _job_id(dsid, "tinyfish-leads")
    qid = _path_id(dsid)
    st = poll(lambda: api("tinyfish", "GET", f"{TF_DATASETS}/{qid}", timeout=60),
              _dataset_done, max_wait, 15, f"tinyfish-leads:{dsid}")
    status = str(st.get("status") or "").lower()
    run = st.get("run") or {}
    failed = status == "failed" or str(run.get("status") or "").lower() == "failed"
    if failed or status == "cancelled":
        # Complete rows are billed and stay in the dataset after a failure or cancel; return them, don't discard.
        rows, cols = _dataset_rows_or_empty(qid)
        if rows:
            why = "failed" if failed else "was cancelled"
            NOTES.append(f"TinySet fill {why} after {len(rows)} row(s); returning the rows already billed")
            return _leads_view(dsid, rows, cols, "tinyset (partial)")
        if failed:
            raise ProviderError("http", f"TinySet fill failed: {_err_text(json.dumps(run.get('error') or {}))}")
        raise ProviderError("empty", "TinySet fill was cancelled")
    rows, cols = _dataset_rows(qid)
    if not rows:
        raise ProviderError("empty", "TinySet returned no rows")
    return _leads_view(dsid, rows, cols)


def _exclude_text(a) -> str:
    """a.exclude (a list or a comma-separated string) as one prompt clause, or ''."""
    ex = _opt(a, "exclude")
    if isinstance(ex, str):
        ex = ex.split(",")
    items = [str(x).strip() for x in (ex or []) if str(x).strip()]
    return ", ".join(items[:100])


def tinyfish_leads(a):
    rows = _target_rows(a)
    if not rows:
        raise ProviderError("unsupported", "leads needs --num N (TinySet bills $0.10 per row; 1-250)")
    est = _check_budget(a, rows)
    NOTES.append(f"TinySet bills about ${est:.2f} for {rows} rows ($0.10 per complete row); incomplete rows are free")
    query = str(_opt(a, "query") or "").strip()
    excluded = _exclude_text(a)
    if excluded:
        query = (query + f"\nDo not include these companies or domains: {excluded}")[:15000]
        NOTES.append("TinySet has no native exclude filter; the --exclude list was added to the fill instructions")
    ds = _create_dataset(a, query, rows, True)
    if not ds.get("id"):
        raise ProviderError("empty", "TinySet did not return a dataset id")
    return finish_tinyfish_leads(ds["id"], _wait(a, 600))


# ---------------------------------------------------------------------------------------------------------- usage

def _usage_days() -> int:
    try:
        days = int(cfg("WS_TINYFISH_USAGE_DAYS", "7"))
    except ValueError:
        days = 7
    return max(1, min(31, days))


def _usage_totals(days) -> list:
    today = now_utc().date()
    start = max(dt.date(2026, 10, 1), today - dt.timedelta(days=days - 1))
    end = today + dt.timedelta(days=1)
    lines = []
    for product in ("search", "fetch"):
        try:
            r = api("tinyfish", "GET", TF_USAGE, params={"product": product, "start_date": start.isoformat(),
                                                        "end_date": end.isoformat()}, timeout=20)
        except ProviderError as e:
            if e.kind in ("nokey", "auth"):
                return lines
            lines.append(f"TinyFish {product} usage: unavailable ({e.kind}: {e.msg[:120]})")
            continue
        lines.append(f"TinyFish {product}: {r.get('total_units', 0)} units since {start.isoformat()}")
    return lines


def _compact_rates(rates: dict) -> str:
    """One short line from the wallet's rate card: `label price/unit` for the first meters, capped at 300 chars."""
    meters = rates.get("meters") if isinstance(rates, dict) else None
    if not isinstance(meters, list):
        return json.dumps(rates, ensure_ascii=False)[:300]
    bits = []
    for m in meters:
        if not isinstance(m, dict) or str(m.get("unit_amount") or "0") in ("0", "0.0"):
            continue
        label = str(m.get("label") or "").replace("TinyFish ", "")
        bits.append(f"{label} {m.get('unit_amount')}/{m.get('per') or 'unit'}")
    text = ", ".join(bits) or "no priced meters"
    return text if len(text) <= 300 else text[:297] + "..."


def usage():
    """Wallet balance/rates plus search/fetch usage totals for `wi usage` (read-only; never raises)."""
    if not has_key("tinyfish"):
        return []
    lines = []
    try:
        w = api("tinyfish", "GET", TF_WALLET, timeout=20)
    except ProviderError as e:
        if e.kind in ("nokey", "auth"):
            return []
        if e.status == 404:
            lines.append("TinyFish: legacy account without a wallet (404 FEATURE_NOT_AVAILABLE)")
        else:
            lines.append(f"TinyFish wallet: unavailable ({e.kind}: {e.msg[:120]})")
    else:
        balance = w.get("available_balance")
        if balance is not None:
            lines.append(f"TinyFish wallet: {balance} {w.get('currency') or 'USD'} available")
        if isinstance(w.get("auto_reload"), dict):
            lines.append(f"TinyFish auto-reload: {json.dumps(w['auto_reload'], ensure_ascii=False)[:200]}")
        if w.get("pending_top_up"):
            lines.append("TinyFish: a wallet top-up is pending")
        if isinstance(w.get("rates"), dict):
            lines.append(f"TinyFish rates: {_compact_rates(w['rates'])}")
    lines.extend(_usage_totals(_usage_days()))
    return lines


CAPS = {
    "extract": tinyfish_extract,
    "monitor": tinyfish_monitor,
    "dataset": tinyfish_dataset,
    "leads": tinyfish_leads,
}

# job-handle prefix -> (op, finisher(id, max_wait))
JOBS = {
    "tinyfish-leads": ("leads", finish_tinyfish_leads),
    "tinyfish-agent": ("extract", finish_tinyfish_agent),
}
