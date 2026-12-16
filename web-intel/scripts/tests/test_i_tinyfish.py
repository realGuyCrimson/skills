import datetime as dt
import json

import pytest

from wintel import i_tinyfish as tf
from wscore import core
from wscore.core import JobPending, ProviderError
from wscore.testing import make_args


@pytest.fixture(autouse=True)
def _clear_notes():
    core.NOTES.clear()
    yield
    core.NOTES.clear()


MONITOR = {
    "id": "m1", "name": "Pricing", "type": "fetch",
    "config": {"url": "https://ex.com/pricing", "format": "markdown", "links": False, "image_links": False, "ttl": 0},
    "schedule_cron": "0 9 * * *", "status": "active", "last_error": None,
    "webhook_url": "https://ex.com/hook", "created_at": "2026-09-09 09:00:00", "updated_at": "2026-09-09 09:00:00",
}


def test_caps_and_jobs_names():
    assert sorted(tf.CAPS) == ["dataset", "extract", "leads", "monitor"]
    assert sorted(tf.JOBS) == ["tinyfish-agent", "tinyfish-leads"]
    assert tf.JOBS["tinyfish-leads"][0] == "leads"


# -------------------------------------------------------------------------------------------------- monitor

def test_monitor_create_page(fake_http):
    fake_http.add("POST", "agent.tinyfish.ai/v1/monitors",
                  {"monitor": MONITOR, "run": {"id": "r1", "is_baseline": True, "results": [], "errors": []}})
    a = make_args(target="https://ex.com/pricing", schedule="0 9 * * *", goal="A plan price changes",
                  webhook="https://ex.com/hook", name="Pricing", format="markdown",
                  select=[".price"], drop=[".banner"])
    res = tf.tinyfish_monitor("create", a)
    call = fake_http.calls[0]
    assert call["method"] == "POST" and call["url"] == "https://agent.tinyfish.ai/v1/monitors"
    assert call["body"] == {
        "type": "fetch",
        "config": {"url": "https://ex.com/pricing", "format": "markdown",
                   "include_selectors": [".price"], "exclude_selectors": [".banner"]},
        "schedule_cron": "0 9 * * *", "name": "Pricing", "purpose": "A plan price changes",
        "webhook_url": "https://ex.com/hook",
    }
    assert res["id"] == "m1" and res["target"] == "https://ex.com/pricing"
    assert res["schedule"] == "0 9 * * *" and res["events"][0]["id"] == "r1"


def test_monitor_create_topic_plain_schedule(fake_http):
    monitor = {"id": "m2", "name": None, "type": "search",
               "config": {"query": "EV policy", "recency_minutes": 1440, "result_limit": 5},
               "schedule_cron": "0 */6 * * *", "status": "active", "last_error": None, "webhook_url": None,
               "created_at": "x", "updated_at": "x"}
    fake_http.add("POST", "/v1/monitors", {"monitor": monitor, "run": {"id": "r2", "is_baseline": True}})
    a = make_args(target="EV policy", schedule="every 6 hours", num=5, since="1d")
    res = tf.tinyfish_monitor("create", a)
    body = fake_http.calls[0]["body"]
    assert body["type"] == "search"
    assert body["config"] == {"query": "EV policy", "result_limit": 5, "recency_minutes": 1440}
    assert body["schedule_cron"] == "0 */6 * * *"
    assert "purpose" not in body and "webhook_url" not in body and "name" not in body
    assert res["target"] == "EV policy"


def test_monitor_topic_rejects_sub_30_minute_schedule():
    a = make_args(target="EV policy", schedule="every 10 minutes")
    with pytest.raises(ProviderError) as ei:
        tf.tinyfish_monitor("create", a)
    assert ei.value.kind == "unsupported" and "30 minutes" in ei.value.msg


def test_monitor_rejects_plain_schedule_that_does_not_fit_a_cron(fake_http):
    for sched in ("every 45 minutes", "every 5 hours", "every 7 days"):
        with pytest.raises(ProviderError) as ei:
            tf.tinyfish_monitor("create", make_args(target="https://ex.com", schedule=sched))
        assert ei.value.kind == "unsupported" and "five-field cron" in ei.value.msg
    assert fake_http.calls == []


def test_monitor_accepts_even_plain_schedules(fake_http):
    fake_http.add("POST", "/v1/monitors", {"monitor": {"id": "m3"}})
    expected = []
    for sched, cron in (("every 15 minutes", "*/15 * * * *"), ("every 2 hours", "0 */2 * * *"),
                        ("every 1 day", "0 0 * * *")):
        tf.tinyfish_monitor("create", make_args(target="https://ex.com", schedule=sched))
        expected.append(cron)
    assert [c["body"]["schedule_cron"] for c in fake_http.calls] == expected


def test_monitor_create_notes_recurring_cost(fake_http):
    fake_http.add("POST", "/v1/monitors", {"monitor": {"id": "m4"}})
    tf.tinyfish_monitor("create", make_args(target="https://ex.com", schedule="every 1 minutes"))
    note = " ".join(core.NOTES)
    assert "1440 time(s) a day" in note and "7.20/day" in note and "216.00/month" in note


def test_monitor_rejects_bad_schedule_and_target():
    with pytest.raises(ProviderError):
        tf.tinyfish_monitor("create", make_args(target="x", schedule="whenever"))
    with pytest.raises(ProviderError):
        tf.tinyfish_monitor("create", make_args(target="", schedule="0 9 * * *"))


def test_monitor_list(fake_http):
    fake_http.add("GET", "/v1/monitors", {"monitors": [MONITOR]})
    res = tf.tinyfish_monitor("list", make_args())
    assert fake_http.calls[0]["method"] == "GET"
    assert fake_http.calls[0]["url"] == "https://agent.tinyfish.ai/v1/monitors"
    assert res[0]["id"] == "m1" and res[0]["events"] == []


def test_monitor_get(fake_http):
    fake_http.add("GET", "/v1/monitors/m1", MONITOR)
    res = tf.tinyfish_monitor("get", make_args(id="m1"))
    assert fake_http.calls[0]["url"] == "https://agent.tinyfish.ai/v1/monitors/m1"
    assert res["status"] == "active"


def test_monitor_delete(fake_http):
    fake_http.add("DELETE", "/v1/monitors/m1", {"deleted": True, "id": "m1"})
    res = tf.tinyfish_monitor("delete", make_args(id="m1"))
    assert fake_http.calls[0]["method"] == "DELETE"
    assert res == {"id": "m1", "deleted": True, "status": "deleted",
                   "target": None, "schedule": None, "events": []}


def test_monitor_run_records_result(fake_http):
    fake_http.add("POST", "/v1/monitors/m1/runs", {"run": {"id": "r3", "outcome": "changed"}})
    fake_http.add("GET", "/v1/monitors/m1", MONITOR)
    res = tf.tinyfish_monitor("run", make_args(id="m1"))
    assert fake_http.calls[0]["method"] == "POST"
    assert fake_http.calls[0]["url"] == "https://agent.tinyfish.ai/v1/monitors/m1/runs"
    assert res["id"] == "m1" and res["events"][0]["outcome"] == "changed"


def test_monitor_events_is_unsupported():
    with pytest.raises(ProviderError) as ei:
        tf.tinyfish_monitor("events", make_args(id="m1"))
    assert ei.value.kind == "unsupported" and "dashboard" in ei.value.msg


def test_monitor_get_needs_id():
    with pytest.raises(ProviderError) as ei:
        tf.tinyfish_monitor("get", make_args())
    assert ei.value.kind == "unsupported"


def test_monitor_id_rejects_traversal(fake_http):
    with pytest.raises(ProviderError) as ei:
        tf.tinyfish_monitor("delete", make_args(id="m1/../../wallet"))
    assert ei.value.kind == "unsupported"
    assert fake_http.calls == []


def test_monitor_id_rejects_a_trailing_newline(fake_http):
    """fullmatch, not match: match would accept "m1\\n" because $ matches before a final newline."""
    with pytest.raises(ProviderError) as ei:
        tf.tinyfish_monitor("delete", make_args(id="m1\n"))
    assert ei.value.kind == "unsupported"
    assert fake_http.calls == []


def test_monitor_ids_return_unquoted_while_paths_quote(fake_http):
    fake_http.add("DELETE", "/v1/monitors/mon%3A1", {"deleted": True})
    res = tf.tinyfish_monitor("delete", make_args(id="mon:1"))
    assert res["id"] == "mon:1"
    assert fake_http.calls[0]["url"].endswith("/v1/monitors/mon%3A1")

    fake_http.add("POST", "/v1/monitors/mon%3A1/runs", {"run": {"id": "r1", "outcome": "changed"}})
    fake_http.add("GET", "/v1/monitors/mon%3A1", ProviderError("rate", "busy"))
    res = tf.tinyfish_monitor("run", make_args(id="mon:1"))
    assert res["id"] == "mon:1"


def test_finishers_reject_unsafe_job_ids(fake_http):
    for fn in (tf.finish_tinyfish_agent, tf.finish_tinyfish_leads):
        with pytest.raises(ProviderError) as ei:
            fn("r1/../../wallet", 0)
        assert ei.value.kind == "unsupported"
    assert fake_http.calls == []


# -------------------------------------------------------------------------------------------------- dataset

def test_dataset_create_with_columns(fake_http):
    fake_http.add("POST", "/v1/datasets", {"id": "d1", "status": "populating", "row_count": 0})
    a = make_args(query="Coffee shops in Oakland", num=2, name="Coffee",
                  columns=[{"name": "shop", "description": "the shop name", "type": "string"},
                           {"name": "site", "type": "url"}])
    res = tf.tinyfish_dataset("create", a)
    body = fake_http.calls[0]["body"]
    assert fake_http.calls[0]["url"] == "https://agent.tinyfish.ai/v1/datasets"
    assert body["populate"] is True and body["target_rows"] == 2
    assert body["spec"] == {
        "name": "Coffee", "description": "Coffee shops in Oakland",
        "columns": [{"name": "shop", "type": "string", "is_primary_key": True, "retrieval_hint": "the shop name"},
                    {"name": "site", "type": "url", "is_primary_key": False}],
    }
    assert res["id"] == "d1"


def test_dataset_create_from_prompt_only(fake_http):
    fake_http.add("POST", "/v1/datasets", {"id": "d2"})
    tf.tinyfish_dataset("create", make_args(query="Coffee shops", num=1))
    body = fake_http.calls[0]["body"]
    assert body == {"populate": True, "target_rows": 1, "prompt": "Coffee shops"}


def test_dataset_create_accepts_json_string_columns(fake_http):
    fake_http.add("POST", "/v1/datasets", {"id": "d7"})
    cols = json.dumps([{"name": "shop", "type": "string"}, {"name": "site", "type": "url"}])
    tf.tinyfish_dataset("create", make_args(query="Coffee shops", num=1, columns=cols))
    spec = fake_http.calls[0]["body"]["spec"]
    assert [c["name"] for c in spec["columns"]] == ["shop", "site"]


def test_dataset_create_needs_num_before_billing(fake_http):
    with pytest.raises(ProviderError) as ei:
        tf.tinyfish_dataset("create", make_args(query="Coffee shops", num=None))
    assert ei.value.kind == "unsupported" and "0.10" in ei.value.msg
    assert fake_http.calls == []


def test_dataset_create_without_populate_needs_no_num(fake_http):
    fake_http.add("POST", "/v1/datasets", {"id": "d3"})
    tf.tinyfish_dataset("create", make_args(query="Coffee shops", populate=False, num=None))
    assert fake_http.calls[0]["body"] == {"populate": False, "prompt": "Coffee shops"}


def test_dataset_create_respects_max_cost(fake_http):
    with pytest.raises(ProviderError) as ei:
        tf.tinyfish_dataset("create", make_args(query="x", num=10, max_cost=0.5))
    assert ei.value.kind == "unsupported" and "1.00" in ei.value.msg
    assert fake_http.calls == []


def test_dataset_list(fake_http):
    fake_http.add("GET", "/v1/datasets", {"data": [{"id": "d1"}], "pagination": {"has_more": False}})
    res = tf.tinyfish_dataset("list", make_args(limit=5))
    assert fake_http.calls[0]["method"] == "GET"
    assert fake_http.calls[0]["params"]["limit"] == 5
    assert res["data"][0]["id"] == "d1"


def test_dataset_get(fake_http):
    fake_http.add("GET", "/v1/datasets/d1", {"id": "d1", "status": "ready"})
    res = tf.tinyfish_dataset("get", make_args(id="d1"))
    assert fake_http.calls[0]["url"] == "https://agent.tinyfish.ai/v1/datasets/d1"
    assert res["status"] == "ready"


def test_dataset_rows_page(fake_http):
    fake_http.add("GET", "/v1/datasets/d1/rows",
                  {"columns": [{"name": "shop"}], "rows": [{"_id": "r1", "data": {"shop": "A"}}],
                   "truncated": False})
    tf.tinyfish_dataset("rows", make_args(id="d1", limit=100, after="c1"))
    call = fake_http.calls[0]
    assert call["url"] == "https://agent.tinyfish.ai/v1/datasets/d1/rows"
    assert call["params"] == {"limit": 100, "after": "c1"}


def test_dataset_delete(fake_http):
    fake_http.add("DELETE", "/v1/datasets/d1", {"id": "d1", "deleted": True})
    res = tf.tinyfish_dataset("delete", make_args(id="d1"))
    assert fake_http.calls[0]["method"] == "DELETE"
    assert res["deleted"] is True


def test_dataset_needs_id():
    with pytest.raises(ProviderError) as ei:
        tf.tinyfish_dataset("rows", make_args())
    assert ei.value.kind == "unsupported"


# -------------------------------------------------------------------------------------------------- leads

def test_leads_creates_dataset_then_reads_rows(fake_http):
    fake_http.add("POST", "/v1/datasets", {"id": "d9", "status": "populating", "run": {"id": "run1", "status": "running"}})
    fake_http.add("GET", "/v1/datasets/d9/rows",
                  {"columns": [{"name": "name", "type": "string"}],
                   "rows": [{"_id": "row1", "data": {"name": "A"}}], "truncated": False})
    fake_http.add("GET", "/v1/datasets/d9", {"id": "d9", "status": "ready", "row_count": 1,
                                            "run": {"id": "run1", "status": "done"}})
    a = make_args(query="Coffee shops", num=1, columns=[{"name": "name", "type": "string"}])
    res = tf.tinyfish_leads(a)
    assert fake_http.calls[0]["method"] == "POST"
    assert fake_http.calls[0]["body"]["target_rows"] == 1
    assert fake_http.calls[1]["url"] == "https://agent.tinyfish.ai/v1/datasets/d9"
    assert fake_http.calls[2]["url"] == "https://agent.tinyfish.ai/v1/datasets/d9/rows"
    assert res["mode"] == "tinyset" and res["id"] == "d9"
    assert res["columns"] == ["name"]
    assert res["rows"][0]["name"] == "A" and res["rows"][0]["_sources"] == []


def test_leads_puts_exclude_list_into_fill_instructions(fake_http):
    fake_http.add("POST", "/v1/datasets", {"id": "d4"})
    fake_http.add("GET", "/v1/datasets/d4/rows",
                  {"columns": [{"name": "name"}], "rows": [{"_id": "r1", "data": {"name": "A"}}], "truncated": False})
    fake_http.add("GET", "/v1/datasets/d4", {"id": "d4", "status": "ready", "row_count": 1})
    a = make_args(query="coffee roasters", num=1, exclude="acme.com,beans.io")
    tf.tinyfish_leads(a)
    prompt = fake_http.calls[0]["body"]["prompt"]
    assert "acme.com" in prompt and "beans.io" in prompt
    assert any("exclude" in n.lower() for n in core.NOTES)


def test_leads_failed_fill_returns_rows_already_billed(fake_http):
    fake_http.add("POST", "/v1/datasets", {"id": "d5"})
    fake_http.add("GET", "/v1/datasets/d5/rows",
                  {"columns": [{"name": "name"}], "rows": [{"_id": "r1", "data": {"name": "A"}}], "truncated": False})
    fake_http.add("GET", "/v1/datasets/d5",
                  {"id": "d5", "status": "failed", "run": {"status": "failed", "error": {"message": "boom"}}})
    res = tf.tinyfish_leads(make_args(query="x", num=1))
    assert res["rows"][0]["name"] == "A" and res["columns"] == ["name"]
    assert res["mode"] == "tinyset (partial)"
    assert any("already billed" in n for n in core.NOTES)


def test_leads_empty_status_without_run_stays_pending(fake_http):
    fake_http.add("POST", "/v1/datasets", {"id": "d6"})
    fake_http.add("GET", "/v1/datasets/d6", {"id": "d6", "status": "empty"})
    with pytest.raises(JobPending) as ei:
        tf.tinyfish_leads(make_args(query="x", num=1, max_wait=0))
    assert ei.value.handle == "tinyfish-leads:d6"


def test_leads_requires_num(fake_http):
    with pytest.raises(ProviderError) as ei:
        tf.tinyfish_leads(make_args(query="Coffee shops", num=None))
    assert ei.value.kind == "unsupported" and "--num" in ei.value.msg
    assert fake_http.calls == []


def test_leads_respects_max_cost(fake_http):
    with pytest.raises(ProviderError) as ei:
        tf.tinyfish_leads(make_args(query="Coffee shops", num=3, max_cost=0.10))
    assert ei.value.kind == "unsupported" and "0.30" in ei.value.msg
    assert fake_http.calls == []


def test_leads_returns_pending_handle(fake_http):
    fake_http.add("POST", "/v1/datasets", {"id": "d1"})
    fake_http.add("GET", "/v1/datasets/d1", {"id": "d1", "status": "populating", "run": {"status": "running"}})
    with pytest.raises(JobPending) as ei:
        tf.tinyfish_leads(make_args(query="x", num=1, max_wait=0))
    assert ei.value.handle == "tinyfish-leads:d1" and ei.value.status == "populating"


# -------------------------------------------------------------------------------------------------- extract

def test_extract_passes_native_output_schema(fake_http):
    fake_http.add("POST", "/v1/automation/run-async", {"run_id": "r1", "error": None})
    fake_http.add("GET", "/v1/runs/r1", {"status": "COMPLETED", "result": {"title": "T"}})
    schema = {"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]}
    res = tf.tinyfish_extract("https://ex.com", make_args(schema=schema, prompt="Get the title"))
    body = fake_http.calls[0]["body"]
    assert fake_http.calls[0]["url"] == "https://agent.tinyfish.ai/v1/automation/run-async"
    assert body["url"] == "https://ex.com" and body["goal"] == "Get the title"
    assert body["output_schema"] == schema
    assert body["agent_config"] == {"max_duration_seconds": 420}
    assert "JSON Schema" not in body["goal"]
    assert res == {"title": "T"}


def test_extract_agent_config_caps(fake_http):
    fake_http.add("POST", "/v1/automation/run-async", {"run_id": "r1"})
    fake_http.add("GET", "/v1/runs/r1", {"status": "COMPLETED", "result": {"ok": True}})
    tf.tinyfish_extract("https://ex.com", make_args(prompt="Get it", max_steps=20, max_duration=300, strict=True))
    body = fake_http.calls[0]["body"]
    assert body["agent_config"] == {"max_duration_seconds": 300, "max_steps": 20, "mode": "strict"}
    assert "output_schema" not in body
    assert body["goal"].endswith("\nReturn the result as JSON.")


def test_extract_needs_schema_or_prompt(fake_http):
    with pytest.raises(ProviderError) as ei:
        tf.tinyfish_extract("https://ex.com", make_args(schema=None, prompt=None))
    assert ei.value.kind == "unsupported" and "schema" in ei.value.msg
    assert fake_http.calls == []


def test_extract_honours_max_cost(fake_http):
    fake_http.add("POST", "/v1/automation/run-async", {"run_id": "r1"})
    fake_http.add("GET", "/v1/runs/r1", {"status": "COMPLETED", "result": {"ok": True}})
    tf.tinyfish_extract("https://ex.com", make_args(prompt="x", max_cost=0.032))
    assert fake_http.calls[0]["body"]["agent_config"]["max_steps"] == 2
    assert any("caps the TinyFish agent run at 2 step(s)" in n for n in core.NOTES)


def test_extract_refuses_max_cost_below_one_step(fake_http):
    with pytest.raises(ProviderError) as ei:
        tf.tinyfish_extract("https://ex.com", make_args(prompt="x", max_cost=0.01))
    assert ei.value.kind == "unsupported" and "under one TinyAgent step" in ei.value.msg
    assert fake_http.calls == []


def test_extract_strips_schema_annotations(fake_http):
    fake_http.add("POST", "/v1/automation/run-async", {"run_id": "r1"})
    fake_http.add("GET", "/v1/runs/r1", {"status": "COMPLETED", "result": {"price": 3}})
    schema = {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": "Price",
              "type": "object", "default": {},
              "properties": {"price": {"type": "number", "description": "USD"}}}
    res = tf.tinyfish_extract("https://ex.com", make_args(schema=schema, prompt="Get the price"))
    assert fake_http.calls[0]["body"]["output_schema"] == {
        "type": "object", "properties": {"price": {"type": "number"}}}
    assert any("annotation" in n for n in core.NOTES)
    assert res == {"price": 3}


def test_agent_job_finisher_returns_extracted_object(fake_http):
    fake_http.add("GET", "/v1/runs/r1",
                  {"status": "COMPLETED", "result": {"title": "T"}, "video_url": "https://v/rec"})
    assert tf.JOBS["tinyfish-agent"][1]("r1", 5) == {"title": "T"}


def test_extract_rejects_schema_before_spending(fake_http):
    schema = {"type": "object", "properties": {"x": {"oneOf": [{"type": "string"}]}}}
    with pytest.raises(ProviderError) as ei:
        tf.tinyfish_extract("https://ex.com", make_args(schema=schema, prompt="x"))
    assert ei.value.kind == "unsupported" and "oneOf" in ei.value.msg
    assert fake_http.calls == []


def test_extract_rejects_top_level_anyof_and_type_arrays(fake_http):
    for schema in ({"anyOf": [{"type": "object"}]},
                   {"type": "object", "properties": {"t": {"type": ["string", "null"]}}}):
        with pytest.raises(ProviderError) as ei:
            tf.tinyfish_extract("https://ex.com", make_args(schema=schema, prompt="x"))
        assert ei.value.kind == "unsupported"
    assert fake_http.calls == []


def test_extract_maps_api_400_to_unsupported(fake_http):
    fake_http.add("POST", "/v1/automation/run-async",
                  ProviderError("http", 'HTTP 400: output_schema field "format" bad', 400))
    with pytest.raises(ProviderError) as ei:
        tf.tinyfish_extract("https://ex.com", make_args(prompt="x"))
    assert ei.value.kind == "unsupported" and "rejected" in ei.value.msg


def test_extract_explains_beta_403(fake_http):
    fake_http.add("POST", "/v1/automation/run-async", ProviderError("forbidden", "HTTP 403: beta", 403))
    with pytest.raises(ProviderError) as ei:
        tf.tinyfish_extract("https://ex.com", make_args(prompt="x", max_steps=5))
    assert ei.value.kind == "forbidden" and "beta" in ei.value.msg


def test_extract_failed_run(fake_http):
    fake_http.add("POST", "/v1/automation/run-async", {"run_id": "r1"})
    fake_http.add("GET", "/v1/runs/r1", {"status": "FAILED", "error": {"message": "boom"}})
    with pytest.raises(ProviderError) as ei:
        tf.tinyfish_extract("https://ex.com", make_args(prompt="x"))
    assert ei.value.kind == "http" and "FAILED" in ei.value.msg


# -------------------------------------------------------------------------------------------------- usage

def test_usage_wallet_and_totals(fake_http, monkeypatch):
    monkeypatch.setattr(tf, "now_utc", lambda: dt.datetime(2026, 12, 12, 12, 0, tzinfo=dt.timezone.utc))
    fake_http.add("GET", "/v1/wallet", {"available_balance": "8.00", "currency": "USD", "auto_reload": None,
                                       "pending_top_up": None, "rates": None})
    fake_http.add("GET", "/v1/usage",
                  lambda call: {"total_units": 12 if call["params"]["product"] == "search" else 3})
    lines = tf.usage()
    assert "TinyFish wallet: 8.00 USD available" in lines
    assert any("TinyFish search: 12 units since 2026-12-06" == l for l in lines)
    assert any("TinyFish fetch: 3 units since 2026-12-06" == l for l in lines)
    usage_calls = [c for c in fake_http.calls if c["url"].endswith("/v1/usage")]
    assert [c["params"]["product"] for c in usage_calls] == ["search", "fetch"]
    assert usage_calls[0]["params"] == {"product": "search", "start_date": "2026-12-06", "end_date": "2026-12-13"}


def test_usage_without_key(monkeypatch):
    monkeypatch.setattr(tf, "has_key", lambda p: False)
    assert tf.usage() == []


def test_usage_legacy_wallet_404(fake_http, monkeypatch):
    monkeypatch.setattr(tf, "now_utc", lambda: dt.datetime(2026, 12, 12, 12, 0, tzinfo=dt.timezone.utc))
    fake_http.add("GET", "/v1/wallet", ProviderError("http", "HTTP 404: FEATURE_NOT_AVAILABLE", 404))
    fake_http.add("GET", "/v1/usage", {"total_units": 0})
    lines = tf.usage()
    assert any("legacy" in line for line in lines)
    assert any("0 units" in line for line in lines)


def test_usage_days_env(fake_http, monkeypatch):
    monkeypatch.setattr(tf, "now_utc", lambda: dt.datetime(2026, 12, 12, 12, 0, tzinfo=dt.timezone.utc))
    monkeypatch.setitem(core.ENV, "WS_TINYFISH_USAGE_DAYS", "2")
    fake_http.add("GET", "/v1/wallet", {"available_balance": "1.00", "currency": "USD"})
    fake_http.add("GET", "/v1/usage", {"total_units": 0})
    tf.usage()
    usage_calls = [c for c in fake_http.calls if c["url"].endswith("/v1/usage")]
    assert usage_calls[0]["params"]["start_date"] == "2026-12-11"


def test_compact_rates_lists_priced_meters_only():
    from wintel.i_tinyfish import _compact_rates
    line = _compact_rates({"meters": [
        {"label": "TinyFish Agent", "unit_amount": "0.016", "per": "step"},
        {"label": "TinyFish Router", "unit_amount": "0", "per": "unit"},
        {"label": "TinyFish Set", "unit_amount": "0.1", "per": "row"}]})
    assert line == "Agent 0.016/step, Set 0.1/row"
    assert len(_compact_rates({"meters": [{"label": "X" * 50, "unit_amount": "1", "per": "u"}] * 20})) <= 300
    assert _compact_rates({"other": 1}) == '{"other": 1}'
