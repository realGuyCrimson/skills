"""Offline tests for wintel.cmd_entities: company/people/enrich/leads command wiring."""
import csv
import json
import threading
import time

import pytest

from wintel import cmd_entities, commands
from wintel.registry import OPS
from wscore.core import JobPending, ProviderError
from wscore.testing import make_args


def _csv(path, n, header="name,company"):
    lines = [header] + [f"p{i},co{i}" for i in range(n)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _rows(path):
    with path.open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


# ---------------------------------------------------------------- column specs


def test_parse_columns_defaults_and_types():
    cols = cmd_entities.parse_columns("industry:their industry:string,size:head count:number,name")
    assert cols == [
        {"name": "industry", "description": "their industry", "type": "string"},
        {"name": "size", "description": "head count", "type": "number"},
        {"name": "name", "description": "name", "type": "string"},
    ]


def test_parse_columns_rejects_unknown_type():
    with pytest.raises(SystemExit) as exc:
        cmd_entities.parse_columns("x:desc:csv")
    assert exc.value.code == 1


def test_parse_columns_rejects_duplicates():
    with pytest.raises(SystemExit):
        cmd_entities.parse_columns("a,a")


def test_columns_file_list_and_objects(tmp_path):
    spec = tmp_path / "cols.json"
    spec.write_text(json.dumps([{"name": "a", "description": "A"}, "b"]), encoding="utf-8")
    cols = cmd_entities._load_columns(make_args(columns_file=str(spec), columns=None))
    assert cols == [{"name": "a", "description": "A", "type": "string"},
                    {"name": "b", "description": "b", "type": "string"}]


# ---------------------------------------------------------------- company / people


COMPANY_REC = {"name": "Acme", "domain": "acme.com", "description": "widgets", "hq": {"country": "US"},
               "sources": ["https://acme.com"], "organization_type": "private"}


def test_company_search_filters_json_and_key_order(fake_http, monkeypatch, capsys):
    got = {}

    def stub(a):
        got.update(filters=a.filters, num=a.num, action=a.action)
        return {"records": [COMPANY_REC], "mode": "test"}

    monkeypatch.setitem(OPS, "company", {"exa": stub})
    commands.main(["company", "search", "widget makers", "--filter", "country=US,CA",
                   "--filter", "employees_min=50", "-n", "3", "--json", "-p", "exa", "--only"])
    cap = capsys.readouterr()
    out = json.loads(cap.out)
    assert out["ok"] is True and out["provider"] == "exa"
    assert got == {"filters": {"country": ["US", "CA"], "employees_min": "50"}, "num": 3, "action": "search"}
    assert list(out["data"][0])[:3] == ["name", "domain", "description"]
    assert out["data"][0]["organization_type"] == "private"
    assert "extra_field" not in out["data"][0]
    assert "# company via exa" in cap.err


def test_company_enrich_routes_domains_and_names(fake_http, monkeypatch, tmp_path):
    seen = []

    def stub(a):
        seen.append((a.action, a.domain, a.name))
        return {"records": [{"name": a.name or a.domain, "domain": a.domain or "x.test"}], "mode": "t"}

    monkeypatch.setitem(OPS, "company", {"context": stub})
    targets = tmp_path / "targets.txt"
    targets.write_text("acme.com\n# comment\n\nAcme Inc\n", encoding="utf-8")
    commands.main(["company", "enrich", "globex.io", "--file", str(targets), "-p", "context", "--only", "--json"])
    assert seen == [("enrich", "globex.io", None), ("enrich", "acme.com", None), ("enrich", None, "Acme Inc")]


def test_company_enrich_without_targets_dies(fake_http):
    with pytest.raises(SystemExit) as exc:
        commands.main(["company", "enrich", "-p", "context", "--only"])
    assert exc.value.code == 1


def test_people_search_filters(fake_http, monkeypatch):
    got = {}

    def stub(a):
        got.update(filters=a.filters, action=a.action, num=a.num)
        return {"records": [{"name": "Ada", "title": "CTO"}], "mode": "t"}

    monkeypatch.setitem(OPS, "people", {"exa": stub})
    commands.main(["people", "search", "payments", "--title", "CTO", "--company", "Acme",
                   "--filter", "seniority=vp", "-p", "exa", "--only"])
    assert got["action"] == "search"
    assert got["filters"] == {"title": "CTO", "company": "Acme", "seniority": "vp"}


def test_people_enrich_clues_are_scalar_per_call(fake_http, monkeypatch):
    seen = []

    def stub(a):
        seen.append((a.action, a.linkedin_url, a.email, a.name, a.company))
        return {"records": [{"name": a.name or "x", "linkedin": a.linkedin_url}], "mode": "t"}

    monkeypatch.setitem(OPS, "people_enrich", {"exa": stub})
    commands.main(["people", "enrich", "--linkedin", "https://linkedin.com/in/ada", "--email", "ada@x.test",
                   "--name", "Ada", "--company", "Acme", "-p", "exa", "--only"])
    assert seen == [("enrich", "https://linkedin.com/in/ada", "ada@x.test", "Ada", "Acme")]


def test_people_enrich_uses_people_enrich_chain_monid_first(fake_http, monkeypatch):
    seen = []

    def monid_stub(a):
        seen.append(("monid", a.action, a.linkedin_url))
        return {"records": [{"name": "Ada"}], "mode": "t"}

    def exa_stub(a):
        seen.append(("exa", a.action))
        return {"records": [{"name": "Ada"}], "mode": "t"}

    monkeypatch.setitem(OPS, "people_enrich", {"monid": monid_stub, "exa": exa_stub})
    commands.main(["people", "enrich", "--linkedin", "https://linkedin.com/in/ada"])
    assert seen == [("monid", "enrich", "https://linkedin.com/in/ada")]


def test_people_search_keeps_monid_last(fake_http, monkeypatch):
    seen = []

    def monid_stub(a):
        seen.append("monid")
        raise ProviderError("empty", "no results")

    def context_stub(a):
        seen.append("context")
        return {"records": [{"name": "Ada"}], "mode": "t"}

    monkeypatch.setitem(OPS, "people", {"monid": monid_stub, "context": context_stub})
    commands.main(["people", "search", "payments"])
    assert seen == ["context"]


def test_people_enrich_needs_a_clue(fake_http):
    with pytest.raises(SystemExit) as exc:
        commands.main(["people", "enrich", "-p", "exa", "--only"])
    assert exc.value.code == 1


def test_company_enrich_splits_max_cost_across_targets(fake_http, monkeypatch):
    """N targets must not each get the full --max-cost (N x cap)."""
    seen = []

    def stub(a):
        seen.append(a.max_cost)
        return {"records": [{"name": a.domain or a.name}], "mode": "t"}

    monkeypatch.setitem(OPS, "company", {"context": stub})
    commands.main(["company", "enrich", "a.com", "b.com", "c.com", "d.com", "e.com",
                   "--max-cost", "0.25", "-p", "context", "--only"])
    assert seen == [pytest.approx(0.05)] * 5


# ---------------------------------------------------------------- enrich


def test_enrich_csv_round_trip(fake_http, monkeypatch, tmp_path, capsys):
    inp = _csv(tmp_path / "in.csv", 2)
    out = tmp_path / "out.csv"
    calls = []

    def stub(row, columns, a):
        calls.append((dict(row), columns))
        return {"industry": f"{row['company']} Ltd", "_confidence": 0.9, "_sources": ["https://x.test"]}

    monkeypatch.setitem(OPS, "enrich", {"context": stub})
    monkeypatch.setitem(OPS, "enrich_batch", {})
    commands.main(["enrich", str(inp), "--columns", "industry:their industry:string", "--out", str(out),
                   "-p", "context", "--only", "--concurrency", "1"])
    rows = _rows(out)
    assert [r["industry"] for r in rows] == ["co0 Ltd", "co1 Ltd"]
    assert [r["_done"] for r in rows] == ["1", "1"]
    assert json.loads(rows[0]["_sources"]) == ["https://x.test"]
    assert len(calls) == 2
    assert calls[0][1] == [{"name": "industry", "description": "their industry", "type": "string"}]
    cap = capsys.readouterr()
    assert cap.out == ""
    assert "# wrote" in cap.err
    assert "estimated cost" in cap.err


def test_enrich_cost_refusal_without_yes(fake_http, monkeypatch, tmp_path, capsys):
    inp = _csv(tmp_path / "big.csv", 20)
    called = []
    monkeypatch.setitem(OPS, "enrich", {"parallel": lambda row, cols, a: called.append(row) or {}})
    with pytest.raises(SystemExit) as exc:
        commands.main(["enrich", str(inp), "--columns", "industry:x:string"])
    assert exc.value.code == 2
    assert "--yes" in capsys.readouterr().err
    assert called == []


def test_enrich_row_failure_continues(fake_http, monkeypatch, tmp_path):
    inp = _csv(tmp_path / "in.csv", 2)
    out = tmp_path / "out.csv"

    def stub(row, columns, a):
        if row["name"] == "p1":
            raise ProviderError("empty", "nothing found")
        return {"industry": "ok"}

    monkeypatch.setitem(OPS, "enrich", {"context": stub})
    monkeypatch.setitem(OPS, "enrich_batch", {})
    commands.main(["enrich", str(inp), "--columns", "industry:x:string", "--out", str(out),
                   "-p", "context", "--only", "--concurrency", "1"])
    rows = _rows(out)
    assert rows[0]["_done"] == "1" and rows[0]["industry"] == "ok"
    assert rows[1]["_done"] == "0" and "empty" in rows[1]["_error"]


def test_enrich_resume_skips_done_rows(fake_http, monkeypatch, tmp_path):
    inp = _csv(tmp_path / "in.csv", 2)
    out = tmp_path / "out.csv"
    monkeypatch.setitem(OPS, "enrich", {"context": lambda row, cols, a: {"industry": row["company"] + " Ltd"}})
    monkeypatch.setitem(OPS, "enrich_batch", {})
    argv = ["enrich", str(inp), "--columns", "industry:x:string", "--out", str(out),
            "-p", "context", "--only", "--concurrency", "1"]
    commands.main(argv)
    calls = []
    monkeypatch.setitem(OPS, "enrich",
                        {"context": lambda row, cols, a: calls.append(row) or {"industry": "again"}})
    commands.main(argv)
    assert calls == []
    assert [r["industry"] for r in _rows(out)] == ["co0 Ltd", "co1 Ltd"]


@pytest.mark.parametrize("name", ["out.json", "out.jsonl", "out.csv"])
def test_enrich_resume_reads_json_envelope(fake_http, monkeypatch, tmp_path, name):
    inp = _csv(tmp_path / "in.csv", 2)
    out = tmp_path / name
    monkeypatch.setitem(OPS, "enrich", {"context": lambda row, cols, a: {"industry": row["company"] + " Ltd"}})
    monkeypatch.setitem(OPS, "enrich_batch", {})
    argv = ["enrich", str(inp), "--columns", "industry:x:string", "--json", "--out", str(out),
            "-p", "context", "--only", "--concurrency", "1"]
    commands.main(argv)
    calls = []
    monkeypatch.setitem(OPS, "enrich",
                        {"context": lambda row, cols, a: calls.append(row) or {"industry": "again"}})
    commands.main(argv)
    assert calls == []
    text = out.read_text(encoding="utf-8")
    if name.endswith(".json"):
        assert json.loads(text)["op"] == "enrich"  # whole-file JSON keeps the envelope
    elif name.endswith(".jsonl"):
        rows = [json.loads(x) for x in text.splitlines() if x.strip()]
        assert [r["industry"] for r in rows] == ["co0 Ltd", "co1 Ltd"]  # rows, not an envelope
    else:
        assert not text.lstrip().startswith("{") and "industry" in text.splitlines()[0]


def test_enrich_resume_unsupported_format_message(fake_http, monkeypatch, tmp_path, capsys):
    inp = _csv(tmp_path / "in.csv", 1)
    out = tmp_path / "out.txt"
    out.write_text("not a table", encoding="utf-8")
    monkeypatch.setitem(OPS, "enrich", {"context": lambda row, cols, a: {"industry": "x"}})
    with pytest.raises(SystemExit):
        commands.main(["enrich", str(inp), "--columns", "industry:x:string", "--out", str(out),
                       "-p", "context", "--only", "--concurrency", "1"])
    err = capsys.readouterr().err
    assert ".csv" in err and ".jsonl" in err and ".json" in err


def test_common_flags_before_or_after_company_action():
    parser = commands.build_parser()
    before = parser.parse_args(["company", "--yes", "--out", "f.json", "search", "x", "-p", "exa", "--only"])
    after = parser.parse_args(["company", "search", "x", "--yes", "--out", "f.json", "-p", "exa", "--only"])
    plain = parser.parse_args(["company", "search", "x"])
    assert before.yes is True and before.out == "f.json" and before.provider == "exa"
    assert after.yes is True and after.out == "f.json" and after.provider == "exa"
    assert plain.yes is False and plain.out is None
    people = parser.parse_args(["people", "--max-cost", "1", "--json", "search", "x"])
    assert people.max_cost == 1 and people.json is True


def test_enrich_limit_and_columns_file(fake_http, monkeypatch, tmp_path):
    inp = _csv(tmp_path / "in.csv", 5)
    out = tmp_path / "out.jsonl"
    spec = tmp_path / "cols.json"
    spec.write_text(json.dumps([{"name": "industry", "description": "sector"}]), encoding="utf-8")
    monkeypatch.setitem(OPS, "enrich", {"context": lambda row, cols, a: {"industry": "x"}})
    monkeypatch.setitem(OPS, "enrich_batch", {})
    commands.main(["enrich", str(inp), "--columns-file", str(spec), "--limit", "2", "--out", str(out),
                   "-p", "context", "--only", "--concurrency", "1"])
    lines = [json.loads(ln) for ln in out.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2
    assert lines[0]["industry"] == "x" and lines[0]["_done"] == 1


def test_enrich_all_rows_failed_exits_2(fake_http, monkeypatch, tmp_path):
    inp = _csv(tmp_path / "in.csv", 2)

    def stub(row, columns, a):
        raise ProviderError("empty", "nothing")

    monkeypatch.setitem(OPS, "enrich", {"context": stub})
    monkeypatch.setitem(OPS, "enrich_batch", {})
    with pytest.raises(SystemExit) as exc:
        commands.main(["enrich", str(inp), "--columns", "industry:x:string",
                       "-p", "context", "--only", "--concurrency", "1"])
    assert exc.value.code == 2


def test_enrich_json_envelope(fake_http, monkeypatch, tmp_path, capsys):
    inp = _csv(tmp_path / "in.csv", 1)
    monkeypatch.setitem(OPS, "enrich", {"context": lambda row, cols, a: {"industry": "x"}})
    monkeypatch.setitem(OPS, "enrich_batch", {})
    commands.main(["enrich", str(inp), "--columns", "industry:x:string", "-p", "context", "--only",
                   "--concurrency", "1", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and out["provider"] == "context"
    assert out["data"][0]["industry"] == "x" and out["data"][0]["_done"] == 1


def test_enrich_uses_batch_when_the_provider_has_it(fake_http, monkeypatch, tmp_path):
    inp = _csv(tmp_path / "in.csv", 3)
    out = tmp_path / "out.csv"
    batch_calls = []

    def batch(rows, columns, a):
        batch_calls.append([r["name"] for r in rows])
        return [{"industry": f"{r['company']} B"} for r in rows]

    def never(row, cols, a):
        raise AssertionError("per-row enrich must not run when enrich_batch works")

    monkeypatch.setitem(OPS, "enrich", {"parallel": never})
    monkeypatch.setitem(OPS, "enrich_batch", {"parallel": batch})
    commands.main(["enrich", str(inp), "--columns", "industry:x:string", "--out", str(out),
                   "-p", "parallel", "--only"])
    assert batch_calls == [["p0", "p1", "p2"]]
    assert [r["industry"] for r in _rows(out)] == ["co0 B", "co1 B", "co2 B"]
    assert [r["_done"] for r in _rows(out)] == ["1", "1", "1"]


def test_enrich_batch_failure_falls_back_to_single_rows(fake_http, monkeypatch, tmp_path, capsys):
    inp = _csv(tmp_path / "in.csv", 2)

    def batch(rows, columns, a):
        raise ProviderError("rate", "group busy")

    monkeypatch.setitem(OPS, "enrich", {"parallel": lambda row, cols, a: {"industry": "one"}})
    monkeypatch.setitem(OPS, "enrich_batch", {"parallel": batch})
    commands.main(["enrich", str(inp), "--columns", "industry:x:string", "-p", "parallel", "--only",
                   "--concurrency", "1"])
    assert "enrich_batch failed" in capsys.readouterr().err


def test_enrich_concurrency_runs_rows_in_the_pool(fake_http, monkeypatch, tmp_path):
    """--concurrency must submit the rows to the thread pool, not run them eagerly on the main thread."""
    inp = _csv(tmp_path / "in.csv", 4)
    out = tmp_path / "out.jsonl"
    names = []
    lock = threading.Lock()

    def stub(row, columns, a):
        with lock:
            names.append(threading.current_thread().name)
        time.sleep(0.05)  # give the other workers time to pick up rows
        return {"industry": row["company"] + " Ltd"}

    monkeypatch.setitem(OPS, "enrich", {"context": stub})
    monkeypatch.setitem(OPS, "enrich_batch", {})
    commands.main(["enrich", str(inp), "--columns", "industry:x:string", "--out", str(out),
                   "-p", "context", "--only", "--concurrency", "4"])
    assert len(names) == 4
    assert any(name != "MainThread" for name in names)
    lines = [json.loads(ln) for ln in out.read_text(encoding="utf-8").splitlines()]
    assert [r["industry"] for r in lines] == ["co0 Ltd", "co1 Ltd", "co2 Ltd", "co3 Ltd"]


def test_company_search_all_failed_reports_on_stderr(fake_http, monkeypatch, capsys):
    def stub(a):
        raise ProviderError("empty", "0 records")

    monkeypatch.setitem(OPS, "company", {"exa": stub})
    with pytest.raises(SystemExit) as exc:
        commands.main(["company", "search", "x", "-p", "exa", "--only"])
    assert exc.value.code == 2
    cap = capsys.readouterr()
    assert cap.out == ""
    assert "ALL PROVIDERS FAILED" in cap.err


# ---------------------------------------------------------------- leads


def test_leads_job_pending_exit_3(fake_http, monkeypatch, capsys):
    def stub(a):
        raise JobPending("parallel-leads:job-123", "running")

    monkeypatch.setitem(OPS, "leads", {"parallel": stub})
    with pytest.raises(SystemExit) as exc:
        commands.main(["leads", "fintech startups in Berlin", "--columns", "name:company name:string",
                       "-n", "5"])
    assert exc.value.code == 3
    err = capsys.readouterr().err
    assert "parallel-leads:job-123" in err
    assert "wi.py job parallel-leads:job-123" in err


def test_leads_num_required_without_preview(fake_http, monkeypatch, capsys):
    monkeypatch.setitem(OPS, "leads", {"tinyfish": lambda a: {"rows": []}})
    with pytest.raises(SystemExit) as exc:
        commands.main(["leads", "x", "--columns", "name:n:string", "-p", "tinyfish", "--only"])
    assert exc.value.code == 2
    assert "needs -n" in capsys.readouterr().err


def test_leads_cost_refusal_then_yes(fake_http, monkeypatch, tmp_path, capsys):
    def stub(a):
        assert a.num == 20
        return {"rows": [{"name": "Acme", "_sources": ["https://a.test"]}], "columns": ["name"],
                "mode": "findall-preview"}

    monkeypatch.setitem(OPS, "leads", {"parallel": stub})
    # --max-cost requests a full FindAll run, so the estimate (0.25 + 0.03/match) needs --yes
    with pytest.raises(SystemExit) as exc:
        commands.main(["leads", "berlin fintech", "--columns", "name:company:string", "-n", "20",
                       "--max-cost", "2"])
    assert exc.value.code == 2
    assert "--yes" in capsys.readouterr().err

    out = tmp_path / "leads.csv"
    commands.main(["leads", "berlin fintech", "--columns", "name:company:string", "-n", "20", "--yes",
                   "--max-cost", "2", "--out", str(out)])
    rows = _rows(out)
    assert rows[0]["name"] == "Acme"
    assert json.loads(rows[0]["_sources"]) == ["https://a.test"]


def test_leads_max_cost_cap_blocks_estimate(fake_http, monkeypatch, capsys):
    called = []
    monkeypatch.setitem(OPS, "leads", {"parallel": lambda a: called.append(a) or {"rows": []}})
    with pytest.raises(SystemExit) as exc:
        commands.main(["leads", "x", "--columns", "name:n:string", "-n", "20", "--max-cost", "0.01",
                       "--yes"])
    assert exc.value.code == 2
    assert "cannot cover" in capsys.readouterr().err
    assert called == []


def test_leads_estimate_covers_the_paid_fallback(fake_http, monkeypatch, capsys):
    """A $0.10 parallel preview must not let the tinyfish fallback bill $25 (250 x $0.10) without --yes."""
    called = []

    def stub(a):
        called.append(a)
        return {"rows": []}

    monkeypatch.setitem(OPS, "leads", {"parallel": stub, "tinyfish": stub})
    with pytest.raises(SystemExit) as exc:
        commands.main(["leads", "x", "--columns", "name:n:string", "-n", "250"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "estimated $25.00" in err and "--yes" in err
    assert called == []

    with pytest.raises(SystemExit) as exc:
        commands.main(["leads", "x", "--columns", "name:n:string", "-n", "250", "--max-cost", "0.05"])
    assert exc.value.code == 2
    assert "max-cost" in capsys.readouterr().err
    assert called == []


def test_leads_estimate_skips_a_provider_that_cannot_fit_the_cap(fake_http, monkeypatch, capsys):
    """When parallel's cheapest plan exceeds the cap the chain would fall through to tinyfish; price tinyfish."""
    called = []

    def stub(a):
        called.append(a)
        return {"rows": [{"name": "Acme"}], "columns": ["name"], "mode": "t"}

    monkeypatch.setitem(OPS, "leads", {"parallel": stub, "tinyfish": stub})
    commands.main(["leads", "x", "--columns", "name:n:string", "-n", "1", "--max-cost", "0.10"])
    assert called  # tinyfish's 1 x $0.10 fits the cap, so the run is allowed
    assert "estimated cost" in capsys.readouterr().err


def test_leads_estimate_mirrors_plan_with_columns_and_budget():
    cols = [{"name": "name", "description": "n", "type": "string"}]
    # base $0.25 + 20 matches x ($0.03 + lite enrichment $0.005)
    est = cmd_entities._leads_estimate("parallel", make_args(columns=cols, num=20, max_cost=2))
    assert est == pytest.approx(0.25 + 0.03 * 20 + 0.005 * 20)
    # no budget: the adapter runs a preview and skips enrichment
    assert cmd_entities._leads_estimate("parallel", make_args(columns=cols, num=20)) == pytest.approx(0.10)


def test_leads_generator_flag_reaches_adapter(fake_http, monkeypatch, capsys):
    got = {}

    def stub(a):
        got["generator"] = a.generator
        return {"rows": [{"name": "Acme"}], "columns": ["name"], "mode": "findall-base"}

    monkeypatch.setitem(OPS, "leads", {"parallel": stub})
    commands.main(["leads", "berlin fintech", "--columns", "name:company:string", "-n", "20",
                   "--generator", "base", "--yes", "-p", "parallel", "--only"])
    assert got["generator"] == "base"
    assert "# estimated cost" in capsys.readouterr().err


def test_leads_exclude_list_and_preview_without_num(fake_http, monkeypatch, capsys):
    got = {}

    def stub(a):
        got.update(num=a.num, exclude=a.exclude)
        return {"rows": [{"name": "Acme"}], "columns": ["name"], "mode": "findall-preview"}

    monkeypatch.setitem(OPS, "leads", {"parallel": stub})
    commands.main(["leads", "berlin fintech", "--columns", "name:company:string",
                   "--exclude", "acme.com, Globex", "--json"])
    cap = capsys.readouterr()
    assert got == {"num": None, "exclude": ["acme.com", "Globex"]}
    assert json.loads(cap.out)["data"][0]["name"] == "Acme"
