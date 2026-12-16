"""wintel.output: tabular input/output helpers and the cost guard shared by the professional commands.

Data goes to stdout (or --out FILE); progress headers, notes and warnings go to stderr, so `wi ... > file` and
pipes stay clean.
"""
from __future__ import annotations

import csv
import io
import json
import pathlib
import sys

from wscore.core import NOTES, die

ASK_ABOVE_USD = 0.50  # estimates above this need --yes


def info(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def flush_notes() -> None:
    for n in dict.fromkeys(NOTES):
        info(f"# note: {n}")
    NOTES.clear()


def read_rows(path: str) -> list:
    """Rows from a .csv, .jsonl/.ndjson or .json (list of objects) file; '-' reads CSV from stdin."""
    if path == "-":
        text, suffix = sys.stdin.read().lstrip("\ufeff"), ".csv"
    else:
        p = pathlib.Path(path)
        try:
            text = p.read_text(encoding="utf-8-sig")
        except OSError as e:
            die(f"cannot read {path}: {e}")
        suffix = p.suffix.lower()
    try:
        if suffix in (".jsonl", ".ndjson"):
            return [json.loads(line) for line in text.splitlines() if line.strip()]
        if suffix == ".json":
            data = json.loads(text)
        else:
            data = None
    except json.JSONDecodeError as e:
        die(f"{path}: not valid JSON ({e})")
    if suffix == ".json":
        if not isinstance(data, list):
            die(f"{path}: expected a JSON list of objects")
        return data
    return list(csv.DictReader(io.StringIO(text)))


def _cell(v):
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, default=str)
    return "" if v is None else v


def format_rows(rows: list, fmt: str) -> str:
    """fmt: json, jsonl or csv. CSV columns are the union of keys in first-seen order; nested values become JSON text."""
    if fmt == "jsonl":
        return "\n".join(json.dumps(r, ensure_ascii=False, default=str) for r in rows) + ("\n" if rows else "")
    if fmt == "csv":
        cols: list = []
        for r in rows:
            for k in r:
                if k not in cols:
                    cols.append(k)
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(cols)
        for r in rows:
            w.writerow([_cell(r.get(c)) for c in cols])
        return buf.getvalue()
    return json.dumps(rows, ensure_ascii=False, indent=1, default=str) + "\n"


def write_output(data, out: str | None, fmt: str | None = None) -> None:
    """Write `data` to `out` (format from the extension unless `fmt` is given) or print it as JSON to stdout.
    Lists of dicts can be written as csv/jsonl; anything else is JSON."""
    fmt = fmt or (pathlib.Path(out).suffix.lower().lstrip(".") if out else "json")
    fmt = {"ndjson": "jsonl"}.get(fmt, fmt)
    if isinstance(data, dict) and isinstance(data.get("rows"), list) and fmt in ("csv", "jsonl"):
        data = data["rows"]  # lead/enrich results: write the rows themselves
    elif (isinstance(data, dict) and isinstance(data.get("data"), list) and fmt in ("csv", "jsonl")
          and data["data"] and all(isinstance(r, dict) for r in data["data"])):
        data = data["data"]  # --json envelope {"op", "data": [rows]}: a .csv/.jsonl file holds the rows
    if isinstance(data, list) and all(isinstance(r, dict) for r in data) and fmt in ("csv", "jsonl"):
        text = format_rows(data, fmt)
    else:
        text = json.dumps(data, ensure_ascii=False, indent=1, default=str) + "\n"
    if out:
        pathlib.Path(out).write_text(text, encoding="utf-8")
        info(f"# wrote {out}")
    else:
        sys.stdout.write(text)


def confirm_cost(estimate_usd: float | None, a, what: str) -> None:
    """Stop before spending: refuse when the estimate exceeds --max-cost, or exceeds ASK_ABOVE_USD without --yes."""
    if estimate_usd is None:
        return
    cap = getattr(a, "max_cost", None)
    if cap is not None and estimate_usd > cap + 1e-9:
        die(f"{what}: estimated ${estimate_usd:.2f} is above --max-cost ${cap:.2f}; raise the cap or shrink the job", 2)
    if estimate_usd > ASK_ABOVE_USD and not getattr(a, "yes", False):
        die(f"{what}: estimated ${estimate_usd:.2f}. Re-run with --yes to confirm this spend (or lower --num).", 2)
    info(f"# estimated cost for {what}: about ${estimate_usd:.2f}")
