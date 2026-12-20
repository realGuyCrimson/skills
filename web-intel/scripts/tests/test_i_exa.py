import datetime as dt
import json

import pytest

from wintel import i_exa
from wscore import core
from wscore.testing import make_args


@pytest.fixture(autouse=True)
def _notes():
    core.NOTES.clear()
    yield
    core.NOTES.clear()


COLS = [{"name": "name", "type": "string"},
        {"name": "employees", "type": "number", "description": "headcount"}]


def test_decide_choice_builds_body_and_parses(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {
        "results": [{"url": "https://acme.com", "title": "Acme"}],
        "decisions": {"answers": {"decision": {"type": "choice", "choice": "operating",
                                               "probabilities": {"operating": 0.92, "acquired": 0.05,
                                                                 "shut_down": 0.03}, "confidence": 0.9}}}})
    res = i_exa.exa_decide(make_args(question="Is Acme still operating?",
                                     options=["operating", "acquired", "shut_down"]))
    call = fake_http.calls[0]
    assert call["url"] == "https://api.exa.ai/search"
    assert call["body"] == {
        "query": "Is Acme still operating?", "type": "auto", "numResults": 8,
        "decisions": {"questions": {"decision": {
            "type": "choice", "instructions": "Is Acme still operating?",
            "criteria": {"operating": "Use this option when the answer is operating.",
                         "acquired": "Use this option when the answer is acquired.",
                         "shut_down": "Use this option when the answer is shut_down."}}}}}
    assert res["decision"] == "operating"
    assert res["probabilities"]["operating"] == 0.92
    assert res["confidence"] == 0.9
    assert res["citations"] == [{"title": "Acme", "url": "https://acme.com"}]
    assert res["mode"] == "search/decisions"


def test_decide_schema_uses_output_schema_and_noul(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {
        "results": [{"url": "https://acme.com", "title": "Acme"}],
        "decisions": {"answers": {"answerable": {"type": "noul", "noul": 0.81}}},
        "output": {"content": {"status": "operating"}}})
    schema = {"type": "object", "properties": {"status": {"type": "string"}}}
    res = i_exa.exa_decide(make_args(question="What is Acme's status?", schema=schema, prompt="About Acme."))
    body = fake_http.calls[0]["body"]
    assert body["outputSchema"] == schema
    assert body["decisions"]["decisionPrompt"] == "About Acme."
    assert body["decisions"]["questions"]["answerable"] == {
        "type": "noul", "instructions": "Is the requested answer supported by the results? What is Acme's status?"}
    assert res["decision"] == {"status": "operating"}
    assert res["probabilities"] == {"answerable": 0.81}
    assert res["mode"] == "search/decisions+outputSchema"


def test_decide_needs_options_or_schema():
    with pytest.raises(core.ProviderError) as e:
        i_exa.exa_decide(make_args(question="q"))
    assert e.value.kind == "unsupported"


def test_monitor_create_with_webhook(fake_http):
    fake_http.add("POST", "api.exa.ai/monitors", {
        "id": "m1", "name": "Battery", "status": "active", "search": {"query": "battery recycling"},
        "trigger": {"type": "interval", "period": "1d"}, "webhookSecret": "whsec_1"})
    a = make_args(target="battery recycling", schedule="daily", name="Battery",
                  webhook="https://hooks.acme.io/exa")
    res = i_exa.exa_monitor("create", a)
    assert fake_http.calls[0]["url"] == "https://api.exa.ai/monitors"
    assert fake_http.calls[0]["body"] == {
        "name": "Battery",
        "search": {"query": "battery recycling", "contents": {"highlights": True}, "numResults": 8},
        "trigger": {"type": "interval", "period": "1d"},
        "webhook": {"url": "https://hooks.acme.io/exa", "events": ["monitor.run.completed"]}}
    assert res["id"] == "m1" and res["status"] == "active"
    assert res["target"] == "battery recycling" and res["schedule"] == "1d"
    assert res["webhook_secret"] == "whsec_1"


def test_monitor_create_manual_without_webhook(fake_http):
    fake_http.add("POST", "api.exa.ai/monitors", {"id": "m2", "status": "active",
                                                  "search": {"query": "acme"}, "trigger": None})
    res = i_exa.exa_monitor("create", make_args(target="acme"))
    body = fake_http.calls[0]["body"]
    assert "trigger" not in body and "webhook" not in body
    assert body["search"] == {"query": "acme", "contents": {"highlights": True}, "numResults": 8}
    assert res["schedule"] == "manual"


def test_monitor_schedule_variants():
    assert i_exa._period("every 6 hours") == "6h"
    assert i_exa._period("0 0 * * *") == "1d"
    assert i_exa._period("weekly") == "7d"
    with pytest.raises(core.ProviderError) as e:
        i_exa._period("30m")
    assert e.value.kind == "unsupported"
    with pytest.raises(core.ProviderError):
        i_exa._period("*/5 * * * *")


def test_monitor_events_filters_since_and_limits(fake_http):
    now = core.now_utc()
    old = (now - dt.timedelta(days=10)).isoformat()
    new = (now - dt.timedelta(hours=2)).isoformat()
    fake_http.add("GET", "api.exa.ai/monitors/m1/runs", {"data": [
        {"id": "run2", "status": "completed", "createdAt": new, "completedAt": new,
         "output": {"results": [{"url": "https://a.com", "title": "A"}], "content": "new"}},
        {"id": "run1", "status": "completed", "createdAt": old, "output": {"results": []},
         "failReason": None}]})
    a = make_args(id="m1", num=5, since=now - dt.timedelta(days=7))
    res = i_exa.exa_monitor("events", a)
    call = fake_http.calls[0]
    assert call["url"] == "https://api.exa.ai/monitors/m1/runs"
    assert call["params"] == {"limit": 5, "cursor": None}
    assert [e["id"] for e in res["events"]] == ["run2"]
    assert res["events"][0]["results"][0]["url"] == "https://a.com"


def test_monitor_run_and_delete(fake_http):
    fake_http.add("POST", "api.exa.ai/monitors/m1/trigger", {"triggered": True})
    res = i_exa.exa_monitor("run", make_args(id="m1"))
    assert fake_http.calls[0]["method"] == "POST"
    assert res == {"id": "m1", "status": "triggered", "target": None, "schedule": None, "events": []}

    fake_http.calls.clear()
    fake_http.add("DELETE", "api.exa.ai/monitors/m1", {"id": "m1", "status": "deleted",
                                                       "search": {"query": "x"}})
    res = i_exa.exa_monitor("delete", make_args(id="m1"))
    assert fake_http.calls[0]["method"] == "DELETE"
    assert res["id"] == "m1" and res["status"] == "deleted"


def test_monitor_list(fake_http):
    fake_http.add("GET", "api.exa.ai/monitors", {"data": [
        {"id": "m1", "status": "active", "search": {"query": "x"}, "trigger": {"period": "1h"}}]})
    res = i_exa.exa_monitor("list", make_args(num=25))
    assert fake_http.calls[0]["params"] == {"type": "all", "limit": 25, "cursor": None, "name": None}
    assert res[0]["schedule"] == "1h"


def test_monitor_list_reads_the_limit_flag(fake_http):
    """`wi monitor list` defines --limit, not --num; the adapter must send it."""
    fake_http.add("GET", "api.exa.ai/monitors", {"data": []})
    i_exa.exa_monitor("list", make_args(limit=5, num=8))
    assert fake_http.calls[0]["params"]["limit"] == 5


def test_monitor_events_reads_the_limit_flag(fake_http):
    fake_http.add("GET", "api.exa.ai/monitors/m1/runs", {"data": []})
    i_exa.exa_monitor("events", make_args(id="m1", limit=7, num=8))
    assert fake_http.calls[0]["params"]["limit"] == 7


def test_monitor_create_reads_the_max_results_flag(fake_http):
    """`wi monitor create` defines --max-results, not --num."""
    fake_http.add("POST", "api.exa.ai/monitors", {"id": "m3", "status": "active",
                                                 "search": {"query": "x"}, "trigger": None})
    i_exa.exa_monitor("create", make_args(target="x", max_results=3, num=8))
    assert fake_http.calls[0]["body"]["search"]["numResults"] == 3


def test_monitor_create_url_body_and_parse(fake_http):
    schema = {"type": "object", "properties": {"price": {"type": "number"}}, "required": ["price"]}
    fake_http.add("POST", "api.exa.ai/monitors", {
        "id": "u1", "type": "url", "name": "Prices", "status": "active",
        "urls": ["https://shop.example.com/ipad", "https://shop.example.com/pencil"],
        "instructions": "Report price changes",
        "trigger": {"type": "interval", "period": "6h"}, "outputSchema": schema, "metadata": None,
        "webhook": {"url": "https://hooks.acme.io/exa", "events": ["monitor.run.completed"]},
        "nextRunAt": None, "createdAt": "2026-12-14T10:00:00.000Z",
        "updatedAt": "2026-12-14T10:00:00.000Z", "webhookSecret": "whsec_u1"})
    a = make_args(target="https://shop.example.com/ipad https://shop.example.com/pencil",
                  schedule="every 6 hours", goal="Report price changes", name="Prices",
                  webhook="https://hooks.acme.io/exa", schema=schema)
    res = i_exa.exa_monitor("create", a)
    assert fake_http.calls[0]["url"] == "https://api.exa.ai/monitors"
    assert fake_http.calls[0]["body"] == {
        "type": "url",
        "urls": ["https://shop.example.com/ipad", "https://shop.example.com/pencil"],
        "name": "Prices",
        "instructions": "Report price changes",
        "trigger": {"type": "interval", "period": "6h"},
        "webhook": {"url": "https://hooks.acme.io/exa", "events": ["monitor.run.completed"]},
        "outputSchema": schema}
    assert res["id"] == "u1" and res["type"] == "url" and res["status"] == "active"
    assert res["target"] == ["https://shop.example.com/ipad", "https://shop.example.com/pencil"]
    assert res["schedule"] == "6h" and res["webhook_secret"] == "whsec_u1"
    assert any("baseline" in n for n in core.NOTES)


def test_monitor_create_url_requires_webhook(fake_http):
    with pytest.raises(core.ProviderError) as e:
        i_exa.exa_monitor("create", make_args(target="https://shop.example.com/ipad", schedule="hourly"))
    assert e.value.kind == "unsupported"
    assert "--webhook" in e.value.msg
    assert fake_http.calls == []


def test_monitor_create_url_validation_errors(fake_http):
    for target in ("https://a.com and some words", "https://a.com/" + "x" * 2050,
                   " ".join(f"https://ex.com/{i}" for i in range(101))):
        with pytest.raises(core.ProviderError) as e:
            i_exa.exa_monitor("create", make_args(target=target, webhook="https://hooks.acme.io/exa"))
        assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_monitor_create_url_dedupes_and_truncates_goal(fake_http):
    fake_http.add("POST", "api.exa.ai/monitors", {"id": "u2", "type": "url", "status": "active",
                                                 "urls": ["https://a.com"], "trigger": None})
    a = make_args(target="https://a.com https://a.com", goal="g" * 4100,
                  webhook="https://hooks.acme.io/exa")
    res = i_exa.exa_monitor("create", a)
    body = fake_http.calls[0]["body"]
    assert body["urls"] == ["https://a.com"]
    assert len(body["instructions"]) == 4096
    assert "trigger" not in body and body["name"] == "https://a.com"
    assert res["target"] == ["https://a.com"] and res["schedule"] == "manual"
    assert any("duplicate" in n for n in core.NOTES)
    assert any("truncated" in n for n in core.NOTES)


def test_monitor_list_shows_both_types(fake_http):
    fake_http.add("GET", "api.exa.ai/monitors", {"data": [
        {"id": "s1", "type": "search", "status": "active", "name": "Topic",
         "search": {"query": "battery recycling"}, "trigger": {"period": "1d"}},
        {"id": "u1", "type": "url", "status": "paused", "name": "Prices",
         "urls": ["https://a.com", "https://b.com"], "trigger": {"period": "6h"}}]})
    res = i_exa.exa_monitor("list", make_args(limit=10))
    assert fake_http.calls[0]["params"]["type"] == "all"
    assert res[0]["type"] == "search" and res[0]["target"] == "battery recycling"
    assert res[1]["type"] == "url" and res[1]["target"] == ["https://a.com", "https://b.com"]
    assert res[1]["schedule"] == "6h" and res[1]["status"] == "paused"


def test_monitor_get_delete_and_run_url_monitor(fake_http):
    monitor = {"id": "u1", "type": "url", "status": "active",
               "url": "https://a.com", "urls": ["https://a.com"],
               "trigger": {"period": "6h"}, "name": "Prices"}
    fake_http.add("GET", "api.exa.ai/monitors/u1", monitor)
    got = i_exa.exa_monitor("get", make_args(id="u1"))
    assert got["id"] == "u1" and got["type"] == "url" and got["target"] == ["https://a.com"]
    fake_http.add("POST", "api.exa.ai/monitors/u1/trigger", {"triggered": True})
    assert i_exa.exa_monitor("run", make_args(id="u1"))["status"] == "triggered"
    fake_http.add("DELETE", "api.exa.ai/monitors/u1", monitor)
    deleted = i_exa.exa_monitor("delete", make_args(id="u1"))
    assert deleted["id"] == "u1" and deleted["type"] == "url" and deleted["target"] == ["https://a.com"]


def test_monitor_url_events_report_haschange_diff_and_paginate(fake_http):
    now = core.now_utc().isoformat()
    fake_http.add("GET", "api.exa.ai/monitors/u1/runs/run1", {
        "id": "run1", "type": "url", "status": "completed",
        "output": {"results": [
            {"url": "https://c.com", "statusCode": None, "fetchedAt": now, "previousFetchedAt": now,
             "hasChange": True, "content": {"price": 9}, "diff": "@@ -1 +1 @@\n-$10\n+$9"}],
            "hasMore": False, "nextCursor": None}})
    fake_http.add("GET", "api.exa.ai/monitors/u1/runs", {"data": [
        {"id": "run1", "monitorId": "u1", "type": "url", "status": "completed",
         "createdAt": now, "completedAt": now, "output": {"results": [
             {"url": "https://a.com", "statusCode": None, "fetchedAt": now, "previousFetchedAt": now,
              "hasChange": True, "content": "Price dropped", "diff": "@@ -1 +1 @@\n-$10\n+$9"},
             {"url": "https://b.com", "statusCode": None, "fetchedAt": None, "previousFetchedAt": now,
              "hasChange": False, "error": {"tag": "CRAWL_TIMEOUT"}}],
             "hasMore": True, "nextCursor": "c1"}}]})
    res = i_exa.exa_monitor("events", make_args(id="u1", limit=5))
    assert fake_http.calls[0]["url"] == "https://api.exa.ai/monitors/u1/runs"
    assert fake_http.calls[1]["url"] == "https://api.exa.ai/monitors/u1/runs/run1"
    assert fake_http.calls[1]["params"] == {"cursor": "c1", "limit": 100}
    ev = res["events"][0]
    assert ev["type"] == "url" and ev["id"] == "run1" and ev["has_more"] is False
    assert ev["next_cursor"] is None
    by_url = {x["url"]: x for x in ev["results"]}
    assert by_url["https://a.com"]["hasChange"] is True
    assert by_url["https://a.com"]["diff"].startswith("@@ -1 +1 @@")
    assert by_url["https://a.com"]["content"] == "Price dropped"
    assert by_url["https://b.com"]["hasChange"] is False
    assert by_url["https://b.com"]["error"] == {"tag": "CRAWL_TIMEOUT"}
    assert "diff" not in by_url["https://b.com"]
    assert by_url["https://c.com"]["content"] == {"price": 9}
    assert by_url["https://c.com"]["hasChange"] is True


def test_monitor_ids_return_unquoted_and_paths_quoted(fake_http):
    fake_http.add("GET", "api.exa.ai/monitors/mon%3A1/runs", {"data": []})
    ev = i_exa.exa_monitor("events", make_args(id="mon:1"))
    assert ev["id"] == "mon:1"
    assert fake_http.calls[0]["url"].endswith("/monitors/mon%3A1/runs")

    fake_http.add("DELETE", "api.exa.ai/monitors/mon%3A1", {"status": "deleted"})
    deleted = i_exa.exa_monitor("delete", make_args(id="mon:1"))
    assert deleted["id"] == "mon:1"

    fake_http.add("POST", "api.exa.ai/monitors/mon%3A1/trigger", {"triggered": True})
    ran = i_exa.exa_monitor("run", make_args(id="mon:1"))
    assert ran["id"] == "mon:1"


def test_path_id_rejects_a_trailing_newline():
    with pytest.raises(core.ProviderError) as e:
        i_exa._path_id("r1\n", "run")
    assert e.value.kind == "unsupported"


def test_monitor_webhook_must_be_public_https():
    with pytest.raises(core.ProviderError) as e:
        i_exa.exa_monitor("create", make_args(target="x", webhook="http://localhost:8080/hook"))
    assert e.value.kind == "unsupported"


def test_monitor_brief_tolerates_non_list_urls(fake_http):
    fake_http.add("GET", "api.exa.ai/monitors/u1", {
        "id": "u1", "type": "url", "status": "active", "urls": "https://a.com"})
    got = i_exa.exa_monitor("get", make_args(id="u1"))
    assert got["target"] == ["https://a.com"]

    fake_http.add("GET", "api.exa.ai/monitors/u2", {
        "id": "u2", "type": "url", "status": "active", "urls": 123, "url": "https://b.com"})
    got = i_exa.exa_monitor("get", make_args(id="u2"))
    assert got["target"] == ["https://b.com"]

    fake_http.add("GET", "api.exa.ai/monitors/u3", {
        "id": "u3", "type": "url", "status": "active", "urls": 123})
    got = i_exa.exa_monitor("get", make_args(id="u3"))
    assert got["target"] == []


def test_monitor_events_tolerates_non_dict_output(fake_http):
    now = core.now_utc().isoformat()
    fake_http.add("GET", "api.exa.ai/monitors/u1/runs", {"data": [
        {"id": "run1", "type": "url", "status": "completed", "createdAt": now, "output": "not-a-dict"},
        {"id": "run2", "type": "search", "status": "completed", "createdAt": now, "output": ["not", "a", "dict"]}]})
    res = i_exa.exa_monitor("events", make_args(id="u1"))
    assert res["events"][0]["results"] == [] and res["events"][0]["has_more"] is False
    assert res["events"][1]["results"] == []


def test_monitor_events_tolerates_non_dict_output_while_paginating(fake_http):
    now = core.now_utc().isoformat()
    fake_http.add("GET", "api.exa.ai/monitors/u1/runs/run1", {
        "id": "run1", "type": "url", "status": "completed", "output": "not-a-dict"})
    fake_http.add("GET", "api.exa.ai/monitors/u1/runs", {"data": [
        {"id": "run1", "type": "url", "status": "completed", "createdAt": now,
         "output": {"results": [], "hasMore": True, "nextCursor": "c1"}}]})
    res = i_exa.exa_monitor("events", make_args(id="u1"))
    assert res["events"][0]["results"] == []
    assert res["events"][0]["has_more"] is False


def test_monitor_urlsplit_value_error_is_unsupported(fake_http):
    with pytest.raises(core.ProviderError) as e:
        i_exa.exa_monitor("create", make_args(target="https://[::1", webhook="https://hooks.acme.io/exa"))
    assert e.value.kind == "unsupported"
    with pytest.raises(core.ProviderError) as e:
        i_exa.exa_monitor("create", make_args(target="x", webhook="https://[::1"))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_monitor_url_events_stop_on_repeated_cursor(fake_http):
    now = core.now_utc().isoformat()
    fake_http.add("GET", "api.exa.ai/monitors/u1/runs/run1", {
        "id": "run1", "type": "url", "status": "completed",
        "output": {"results": [{"url": "https://b.com", "hasChange": False}],
                   "hasMore": True, "nextCursor": "c1"}})
    fake_http.add("GET", "api.exa.ai/monitors/u1/runs", {"data": [
        {"id": "run1", "type": "url", "status": "completed", "createdAt": now,
         "output": {"results": [], "hasMore": True, "nextCursor": "c1"}}]})
    res = i_exa.exa_monitor("events", make_args(id="u1"))
    ev = res["events"][0]
    assert len(fake_http.calls) == 2
    assert [x["url"] for x in ev["results"]] == ["https://b.com"]
    assert ev["has_more"] is False and ev["next_cursor"] is None


def test_enrich_one_row(fake_http):
    fake_http.add("POST", "api.exa.ai/agent/runs", {
        "id": "r1", "status": "completed",
        "output": {"structured": {"name": "Acme", "employees": 120},
                   "grounding": [{"field": "name", "citations": [{"url": "https://acme.com", "title": "Acme"}],
                                  "confidence": "high"}]},
        "costDollars": {"total": 0.025}})
    res = i_exa.exa_enrich({"name": "Acme"}, COLS, make_args())
    body = fake_http.calls[0]["body"]
    assert fake_http.calls[0]["url"] == "https://api.exa.ai/agent/runs"
    assert body == {
        "query": "Enrich every input record: fill these fields from the web: name = name; employees = headcount. "
                 "Use each record as the entity to look up, leave a field null when no source supports it, "
                 "and do not guess.",
        "effort": "low",
        "outputSchema": {"type": "object",
                         "properties": {"name": {"type": "string"},
                                        "employees": {"type": "number", "description": "headcount"}},
                         "required": ["name", "employees"]},
        "input": {"data": [{"name": "Acme"}]}}
    assert res == {"name": "Acme", "employees": 120, "_sources": ["https://acme.com"],
                   "_confidence": {"name": "high"}}


def test_enrich_pending_raises_job_handle(fake_http):
    fake_http.add("POST", "api.exa.ai/agent/runs", {"id": "r2", "status": "running"})
    fake_http.add("GET", "api.exa.ai/agent/runs/r2", {"id": "r2", "status": "running"})
    with pytest.raises(core.JobPending) as e:
        i_exa.exa_enrich({"name": "Acme"}, COLS, make_args(max_wait=0))
    assert e.value.handle == "exa-enrich:r2"


def test_enrich_batch_one_run_and_row_sources(fake_http):
    fake_http.add("POST", "api.exa.ai/agent/runs", {
        "id": "r3", "status": "completed",
        "output": {"structured": {"rows": [{"name": "A", "employees": 5}, {"name": "B", "employees": 9}]},
                   "grounding": [{"field": "rows[1].name",
                                  "citations": [{"url": "https://b.io", "title": "B"}],
                                  "confidence": "high"}]}})
    res = i_exa.exa_enrich_batch([{"name": "A"}, {"name": "B"}], COLS, make_args())
    body = fake_http.calls[0]["body"]
    assert body["input"] == {"data": [{"name": "A"}, {"name": "B"}]}
    assert body["outputSchema"] == {
        "type": "object", "properties": {"rows": {"type": "array", "items": {
            "type": "object", "properties": {"name": {"type": "string"},
                                             "employees": {"type": "number", "description": "headcount"}},
            "required": ["name", "employees"]}}}, "required": ["rows"]}
    assert res[0] == {"name": "A", "employees": 5}
    assert res[1] == {"name": "B", "employees": 9, "_sources": ["https://b.io"],
                      "_confidence": {"name": "high"}}


def test_enrich_batch_accepts_wide_schemas(fake_http):
    cols = [{"name": f"c{i}"} for i in range(12)]
    fake_http.add("POST", "api.exa.ai/agent/runs", {
        "id": "r4", "status": "completed",
        "output": {"structured": {"rows": [{c["name"]: i for i, c in enumerate(cols)}]}, "grounding": []}})
    res = i_exa.exa_enrich_batch([{"x": 1}], cols, make_args())
    props = fake_http.calls[0]["body"]["outputSchema"]["properties"]["rows"]["items"]["properties"]
    assert len(props) == 12
    assert len(res) == 1


def test_finish_enrich_job(fake_http):
    fake_http.add("GET", "api.exa.ai/agent/runs/r9", {
        "id": "r9", "status": "completed", "stopReason": "schema_satisfied",
        "output": {"structured": {"rows": [{"name": "A", "employees": 1}]},
                   "grounding": [{"field": "rows[0].name",
                                  "citations": [{"url": "https://a.io", "title": "A"}],
                                  "confidence": "high"}]}})
    res = i_exa.finish_exa_enrich("r9", 0)
    assert res["rows"] == [{"name": "A", "employees": 1, "_sources": ["https://a.io"],
                            "_confidence": {"name": "high"}}]
    assert res["run"] == "r9" and res["stop"] == "schema_satisfied"


def test_company_search_normalizes_entities(fake_http):
    entity = {"id": "co_1", "type": "company", "version": 2, "properties": {
        "name": "Acme", "foundedYear": 2015, "description": "Widgets",
        "workforce": {"total": 120}, "headquarters": {"address": "1 Main", "city": "Austin",
                                                     "postalCode": "78701", "country": "US"},
        "financials": {"revenueAnnual": 1000000, "fundingTotal": 5000000, "fundingLatestRound": None},
        "webTraffic": None, "research": None}}
    fake_http.add("POST", "api.exa.ai/search", {"results": [
        {"title": "Acme", "url": "https://acme.com/about", "entities": [entity]},
        {"title": "Acme again", "url": "https://news.example.org/acme", "entities": [entity]}]})
    res = i_exa.exa_company(make_args(action="search", query="widget companies"))
    body = fake_http.calls[0]["body"]
    assert body["category"] == "company"
    assert body["contents"] == {"highlights": True}
    assert res["mode"] == "search/company"
    assert len(res["records"]) == 1
    rec = res["records"][0]
    assert rec["name"] == "Acme" and rec["domain"] == "acme.com"
    assert rec["hq"] == {"country": "US", "city": "Austin"}
    assert rec["employees"] == 120 and rec["founded"] == 2015
    assert rec["revenue"] == 1000000 and rec["funding"] == 5000000


def test_company_enrich_by_domain(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [
        {"title": "Acme", "url": "https://acme.com/about", "entities": [
            {"id": "co_1", "type": "company", "version": 2,
             "properties": {"name": "Acme", "description": "Widgets"}}]}]})
    res = i_exa.exa_company(make_args(action="enrich", domain="https://www.acme.com/"))
    assert fake_http.calls[0]["body"]["query"] == "acme.com"
    assert res["mode"] == "enrich/company"
    assert res["records"][0]["name"] == "Acme"


def test_company_drops_unsupported_filters(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": []})
    with pytest.raises(core.ProviderError):
        i_exa.exa_company(make_args(action="search", query="x",
                                    filters={"startPublishedDate": "2026-01-01", "country": "US"}))
    body = fake_http.calls[0]["body"]
    assert body["userLocation"] == "US"
    assert "startPublishedDate" not in body


def test_people_search_drops_dates_and_excludes(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [
        {"title": "Jane Doe - CTO - Stripe", "url": "https://www.linkedin.com/in/jane", "entities": [
            {"id": "p1", "type": "person", "version": 2, "properties": {
                "name": "Jane Doe", "location": "London",
                "workHistory": [{"title": "CTO", "location": "London",
                                 "company": {"id": "co_1", "name": "Stripe"}}]}}]}]})
    a = make_args(query="fintech leaders", since=core.now_utc() - dt.timedelta(days=30),
                  exclude=["old.com"], filters={"title": "CTO", "company": "Stripe", "location": "London"})
    res = i_exa.exa_people(a)
    body = fake_http.calls[0]["body"]
    assert body["category"] == "people"
    assert body["query"] == "fintech leaders CTO Stripe London"
    assert "startPublishedDate" not in body and "excludeDomains" not in body
    rec = res["records"][0]
    assert rec["name"] == "Jane Doe" and rec["title"] == "CTO" and rec["company"] == "Stripe"
    assert rec["linkedin"] == "https://www.linkedin.com/in/jane"


def test_people_enrich_by_linkedin(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [
        {"title": "Jane", "url": "https://www.linkedin.com/in/jane", "entities": [
            {"id": "p1", "type": "person", "version": 2, "properties": {"name": "Jane Doe"}}]}]})
    res = i_exa.exa_people(make_args(action="enrich", linkedin_url="https://linkedin.com/in/jane"))
    assert fake_http.calls[0]["body"]["query"] == "https://linkedin.com/in/jane"
    assert res["mode"] == "enrich/people"
    assert res["records"][0]["name"] == "Jane Doe"


def test_extract_uses_summary_schema_and_subpages(fake_http):
    schema = {"type": "object", "properties": {"price": {"type": "number"}}, "required": ["price"]}
    fake_http.add("POST", "api.exa.ai/contents", {
        "results": [{"url": "https://acme.com", "title": "Acme", "summary": json.dumps({"price": 42})}]})
    res = i_exa.exa_extract("https://acme.com", make_args(schema=schema, subpages=3,
                                                          subpage_target=["pricing", "plans"]))
    assert fake_http.calls[0]["url"] == "https://api.exa.ai/contents"
    assert fake_http.calls[0]["body"] == {
        "urls": ["https://acme.com"], "summary": {"schema": schema}, "subpages": 3,
        "subpageTarget": ["pricing", "plans"]}
    assert res == {"price": 42}


def test_extract_prompt_maps_to_summary_query(fake_http):
    fake_http.add("POST", "api.exa.ai/contents", {
        "results": [{"url": "https://acme.com", "summary": json.dumps({"price": "$42"})}]})
    res = i_exa.exa_extract("https://acme.com", make_args(prompt="what is the price?", schema=None))
    assert fake_http.calls[0]["body"]["summary"] == {"query": "what is the price?"}
    assert res == {"price": "$42"}


def test_scholar_publication_normalization(fake_http):
    since = core.now_utc() - dt.timedelta(days=365)
    fake_http.add("POST", "api.exa.ai/search", {"results": [
        {"title": "Paper", "url": "https://arxiv.org/abs/1", "author": "A One",
         "publishedDate": "2025-05-01T00:00:00.000Z", "highlights": ["finding"],
         "entities": [{"id": "pub1", "type": "publication", "version": 2, "properties": {
             "title": "Paper", "year": 2025, "doi": "10.1/x", "citationCount": 55,
             "abstract": "We show...", "authors": [{"name": "A One", "id": "p1"},
                                                   {"name": "B Two", "id": None}]}}]}]})
    res = i_exa.exa_scholar(make_args(query="graph neural nets", since=since))
    body = fake_http.calls[0]["body"]
    assert body["category"] == "publication"
    assert body["startPublishedDate"] == core.iso_z(since)
    row = res["results"][0]
    assert row["authors"] == ["A One", "B Two"]
    assert row["year"] == 2025 and row["citations"] == 55 and row["doi"] == "10.1/x"
    assert row["snippet"] == "finding"
    assert set(row) == {"title", "authors", "year", "venue", "citations", "abstract", "url", "pdf_url",
                        "doi", "snippet"}


def test_leads_agent_body_with_budget_and_exclusions(fake_http):
    fake_http.add("POST", "api.exa.ai/agent/runs", {
        "id": "r7", "status": "completed", "stopReason": "schema_satisfied",
        "output": {"structured": {"rows": [{"company": "NewCo", "cfo": "Ann"},
                                           {"company": "OtherCo", "cfo": "Ben"}]},
                   "grounding": [{"field": "rows[0].company",
                                  "citations": [{"url": "https://newco.com", "title": "NewCo"}],
                                  "confidence": "high"}]}})
    a = make_args(query="SaaS CFOs", num=2, max_cost=2.5, exclude="acme.com, Bob Smith",
                  columns=[{"name": "company", "type": "string"}, {"name": "cfo", "type": "string"}])
    res = i_exa.exa_leads(a)
    body = fake_http.calls[0]["body"]
    assert body == {
        "query": "Build a list of up to 2 rows matching this ideal-customer description: SaaS CFOs. "
                 "Return exactly the rows inside `rows`, each with these fields: company = company; cfo = cfo. "
                 "Every value must be supported by a source URL; leave a field null when no source supports it. "
                 "Exclude these companies/people: acme.com, Bob Smith.",
        "effort": "low",
        "outputSchema": {"type": "object", "properties": {"rows": {"type": "array", "items": {
            "type": "object", "properties": {"company": {"type": "string"}, "cfo": {"type": "string"}},
            "required": ["company", "cfo"]}}}, "required": ["rows"]},
        "input": {"exclusion": [{"domain": "acme.com"}, {"name": "Bob Smith"}]},
        "budget": {"maxCostDollars": 2.5}}
    assert res["columns"] == ["company", "cfo"]
    assert res["rows"][0]["_sources"] == ["https://newco.com"]
    assert res["mode"].startswith("agent/low")


def test_leads_ultra_needs_a_budget():
    cols = [{"name": "company"}]
    with pytest.raises(core.ProviderError) as e:
        i_exa.exa_leads(make_args(query="q", columns=cols, effort="ultra"))
    assert e.value.kind == "unsupported"


def test_budget_refuses_metered_cap_below_one_dollar():
    for eff in ("auto", "ultra"):
        with pytest.raises(core.ProviderError) as e:
            i_exa._budget(make_args(max_cost=0.25), eff)
        assert e.value.kind == "unsupported"
        assert "$1" in e.value.msg


def test_budget_refuses_zero_and_negative_caps():
    for cap in (0, 0.0, -1):
        with pytest.raises(core.ProviderError) as e:
            i_exa._budget(make_args(max_cost=cap), "low")
        assert e.value.kind == "unsupported"


def test_budget_refuses_fixed_cap_below_effort_price():
    with pytest.raises(core.ProviderError) as e:
        i_exa._budget(make_args(max_cost=0.25), "high")
    assert e.value.kind == "unsupported"
    with pytest.raises(core.ProviderError):
        i_exa._budget(make_args(max_cost=0.009), "minimal")


def test_budget_fixed_effort_sends_budget_only_above_api_minimum():
    assert i_exa._budget(make_args(max_cost=0.025), "low") == {}
    assert any("cannot be capped" in n for n in core.NOTES)
    core.NOTES.clear()
    assert i_exa._budget(make_args(max_cost=2.5), "low") == {"maxCostDollars": 2.5}


def test_leads_budget_guard_refuses_before_any_request(fake_http):
    cols = [{"name": "company"}]
    for eff, cap in (("auto", 0.25), ("high", 0.25), ("low", 0)):
        with pytest.raises(core.ProviderError) as e:
            i_exa.exa_leads(make_args(query="q", columns=cols, effort=eff, max_cost=cap))
        assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_extract_keeps_prompt_with_schema(fake_http):
    schema = {"type": "object", "properties": {"price": {"type": "number"}}}
    fake_http.add("POST", "api.exa.ai/contents", {
        "results": [{"url": "https://acme.com", "summary": json.dumps({"price": 42})}]})
    res = i_exa.exa_extract("https://acme.com", make_args(schema=schema, prompt="only the enterprise tier"))
    assert fake_http.calls[0]["body"]["summary"] == {"schema": schema, "query": "only the enterprise tier"}
    assert res == {"price": 42}


def test_finish_enrich_single_row_keeps_grounding(fake_http):
    fake_http.add("GET", "api.exa.ai/agent/runs/r10", {
        "id": "r10", "status": "completed", "stopReason": "schema_satisfied",
        "output": {"structured": {"name": "Acme", "employees": 120},
                   "grounding": [{"field": "name", "citations": [{"url": "https://acme.com"}],
                                  "confidence": "high"}]}})
    res = i_exa.finish_exa_enrich("r10", 0)
    assert res["rows"] == [{"name": "Acme", "employees": 120, "_sources": ["https://acme.com"],
                            "_confidence": {"name": "high"}}]


def test_finish_leads_strips_confidence_and_reports_columns(fake_http):
    fake_http.add("GET", "api.exa.ai/agent/runs/r11", {
        "id": "r11", "status": "completed", "stopReason": "schema_satisfied",
        "output": {"structured": {"rows": [{"company": "NewCo", "cfo": "Ann"}]},
                   "grounding": [{"field": "rows[0].company",
                                  "citations": [{"url": "https://newco.com"}],
                                  "confidence": "high"}]}})
    res = i_exa.finish_exa_leads("r11", 0)
    assert res["rows"] == [{"company": "NewCo", "cfo": "Ann", "_sources": ["https://newco.com"]}]
    assert res["columns"] == ["company", "cfo"]
    assert res["mode"] == "agent/schema_satisfied"
    assert res["run"] == "r11" and res["stop"] == "schema_satisfied"


def test_ids_in_url_paths_are_validated():
    with pytest.raises(core.ProviderError) as e:
        i_exa.exa_monitor("delete", make_args(id="m1/../../agent/runs/abc"))
    assert e.value.kind == "unsupported"
    with pytest.raises(core.ProviderError) as e:
        i_exa.finish_exa_enrich("../monitors/x", 0)
    assert e.value.kind == "unsupported"
    assert i_exa._path_id("m1", "monitor") == "m1"


def test_every_minute_cron_is_refused():
    with pytest.raises(core.ProviderError) as e:
        i_exa._period("* * * * *")
    assert e.value.kind == "unsupported"


def test_cron_mapping_adds_creation_anchor_note():
    assert i_exa._period("0 0 * * 1") == "7d"
    assert any("creation time" in n for n in core.NOTES)


def test_bad_date_is_provider_error_not_system_exit():
    with pytest.raises(core.ProviderError) as e:
        i_exa._bound("not-a-date")
    assert e.value.kind == "unsupported"
    with pytest.raises(core.ProviderError) as e:
        i_exa._when("not-a-date")
    assert e.value.kind == "unsupported"


def test_company_search_passes_exclude_domains(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": []})
    with pytest.raises(core.ProviderError) as e:
        i_exa.exa_company(make_args(action="search", query="x", exclude="old.com, bad.io"))
    assert e.value.kind == "empty"
    assert fake_http.calls[0]["body"]["excludeDomains"] == ["old.com", "bad.io"]


def test_people_regional_linkedin_subdomain_in_typed_rows(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [
        {"url": "https://uk.linkedin.com/in/jane", "entities": [
            {"id": "p1", "type": "person", "properties": {"name": "Jane Doe"}}]}]})
    rec = i_exa.exa_people(make_args(query="jane doe"))["records"][0]
    assert rec["linkedin"] == "https://uk.linkedin.com/in/jane" and rec["domain"] == ""


def test_people_regional_linkedin_subdomain_in_fallback(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [
        {"url": "https://de.linkedin.com/in/jo", "title": "Jo - CTO - X"},
        {"url": "https://acme.com/team/jo", "title": "Jo - CTO - Acme"}]})
    rows = i_exa.exa_people(make_args(query="jo"))["records"]
    assert rows[0]["linkedin"] == "https://de.linkedin.com/in/jo" and rows[0]["domain"] == ""
    assert rows[1]["linkedin"] == "" and rows[1]["domain"] == "acme.com"
