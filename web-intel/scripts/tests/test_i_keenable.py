"""Offline tests for wintel.i_keenable (Time Machine `versions`, Live Monitors `monitor`).

Request bodies, params and URLs are asserted exactly; replies are canned from the provider delta reports
researched 2026-12-12 (Keenable: N5/N9 for Time Machine, D1 for Monitors).
"""
import datetime as dt
import uuid

import pytest

from wscore import core
from wscore.testing import make_args
from wintel import i_keenable


def _args(**kw):
    return make_args(**kw)


# --- versions: list snapshots (Time Machine) -------------------------------------------------------

def test_versions_list_builds_body_and_parses(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/time-machine/versions", {
        "url": "https://www.wework.com/",
        "versions": [{"acquired_at": "2019-12-28T06:14:09Z"}, {"acquired_at": "2019-11-30T21:40:52Z"}],
        "has_more": True, "next_cursor": "cur_2",
        "usage": {"items": [{"sku": "fetch.time_machine_versions", "quantity": 2}],
                  "total": {"amount": 0, "amount_decimal": "0", "currency": "usd"}}})
    a = _args(**{"url": "https://www.wework.com/", "from_": "2019-01-01", "until": "2019-12-31",
                 "collapse": "month", "limit": 2})
    res = i_keenable.keenable_versions(a)
    call = fake_http.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.keenable.ai/v1/time-machine/versions"
    assert call["body"] == {"url": "https://www.wework.com/", "from": "2019-01-01T00:00:00Z",
                            "to": "2019-12-31T23:59:59Z", "collapse": "month", "limit": 2}
    assert call["headers"]["X-API-Key"] == "test-key"
    assert res["snapshots"] == [{"url": "https://www.wework.com/", "timestamp": "2019-12-28T06:14:09Z"},
                                {"url": "https://www.wework.com/", "timestamp": "2019-11-30T21:40:52Z"}]
    assert res["next_cursor"] == "cur_2"
    assert "cur_2" in core.NOTES[-1]


def test_versions_list_minimal_body_and_empty_list(fake_http):
    fake_http.add("POST", "v1/time-machine/versions", {"url": "https://a.com/x", "versions": [],
                                                       "has_more": False, "next_cursor": None})
    a = _args(url="https://a.com/x", frm=None)
    res = i_keenable.keenable_versions(a)
    assert fake_http.calls[0]["body"] == {"url": "https://a.com/x"}
    assert res["snapshots"] == []  # no captures in range is a normal answer, not an error


def test_versions_reads_page_at_as_of(fake_http):
    fake_http.add("POST", "v1/time-machine/fetch", {
        "as_of": "2019-09-01T00:00:00Z",
        "results": [{"url": "https://businessinsider.com/wework", "status": "ok",
                     "acquired_at": "2019-08-23T12:47:36Z", "published_at": "2019-08-14T00:00:00Z",
                     "title": "WeWork history", "content": " WeWork filed its IPO paperwork. ", "truncated": True,
                     "total_chars": 1132}]})
    a = _args(url="https://businessinsider.com/wework",
              as_of=dt.datetime(2019, 9, 1, tzinfo=dt.timezone.utc), max_chars=500)
    res = i_keenable.keenable_versions(a)
    call = fake_http.calls[0]
    assert call["url"] == "https://api.keenable.ai/v1/time-machine/fetch"
    assert call["body"] == {"urls": ["https://businessinsider.com/wework"], "as_of": "2019-09-01T00:00:00Z",
                            "content": {"max_chars": 500}}
    assert res["content"] == " WeWork filed its IPO paperwork. "
    assert res["title"] == "WeWork history"
    assert res["acquired_at"] == "2019-08-23T12:47:36Z"
    assert res["date"] == "2019-08-14T00:00:00Z"
    assert res["truncated"] is True
    assert res["mode"].startswith("time-machine fetch")


def test_versions_read_accepts_iso_string_as_of(fake_http):
    fake_http.add("POST", "v1/time-machine/fetch", {"results": [{"url": "https://a.com/", "status": "ok",
                                                                 "content": "text"}]})
    res = i_keenable.keenable_versions(_args(url="https://a.com/", as_of="2019-09-01T00:00:00Z", max_chars=None))
    assert fake_http.calls[0]["body"] == {"urls": ["https://a.com/"], "as_of": "2019-09-01T00:00:00Z"}
    assert res["content"] == "text"


def test_versions_not_captured_is_empty(fake_http):
    fake_http.add("POST", "v1/time-machine/fetch", {"results": [
        {"url": "https://a.com/", "status": "not_captured",
         "error": {"code": "version_not_found", "message": "no copy"}}]})
    with pytest.raises(core.ProviderError) as e:
        i_keenable.keenable_versions(_args(url="https://a.com/", as_of="2019-06-01T00:00:00Z"))
    assert e.value.kind == "empty"
    assert "2019-06-01T00:00:00Z" in e.value.msg


def test_time_machine_403_is_gated_unsupported(fake_http):
    fake_http.add("POST", "v1/time-machine/versions", core.ProviderError("forbidden", "Feature not enabled", 403))
    with pytest.raises(core.ProviderError) as e:
        i_keenable.keenable_versions(_args(url="https://a.com/"))
    assert e.value.kind == "unsupported"
    assert e.value.msg.startswith("Time Machine is gated:")


def test_versions_needs_a_url(fake_http):
    with pytest.raises(core.ProviderError) as e:
        i_keenable.keenable_versions(_args(url=None, query=None))
    assert e.value.kind == "unsupported"


# --- monitor: create -------------------------------------------------------------------------------

def test_monitor_create_full_body(fake_http):
    fake_http.add("POST", "api.keenable.ai/v2/monitors", {
        "id": "mon_1", "status": "active", "name": "EU AI Act",
        "search": {"query": "EU AI Act enforcement", "objective": "Only enforcement decisions"},
        "schedule": {"interval": "6h"}, "next_delivery_at": "2026-12-12T10:00:00Z",
        "webhook": {"secret": "whsec_abc"}})
    a = _args(target="EU AI Act enforcement", goal="Only enforcement decisions", moderation="strict",
              exclude=["pinterest.com"], min_importance="notable", max_results=25, snippet_max_length=400,
              dedupe=False, schedule="6h", tz=None, webhook="https://example.com/hook", name="EU AI Act")
    res = i_keenable.keenable_monitor("create", a)
    call = fake_http.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.keenable.ai/v2/monitors"
    assert call["body"] == {
        "search": {"query": "EU AI Act enforcement", "objective": "Only enforcement decisions",
                   "exclude_domains": ["pinterest.com"], "moderation": "strict"},
        "min_importance": "notable", "max_results": 25, "snippet_max_length": 400, "deduplicate": False,
        "name": "EU AI Act", "schedule": {"interval": "6h"}, "webhook": {"url": "https://example.com/hook"}}
    assert res["id"] == "mon_1"
    assert res["status"] == "active"
    assert res["target"] == "EU AI Act enforcement"
    assert res["schedule"] == {"interval": "6h"}
    assert res["webhook_secret"] == "whsec_abc"
    assert "$2 per 1,000" in core.NOTES[-1]


def test_monitor_create_sends_idempotency_key(fake_http):
    fake_http.add("POST", "v2/monitors", {"id": "mon_1", "status": "active", "search": {"query": "q"}})
    i_keenable.keenable_monitor("create", _args(target="q"))
    key = fake_http.calls[0]["headers"]["Idempotency-Key"]
    assert str(uuid.UUID(key)) == key  # a fresh uuid4: a replayed POST must not create a second monitor


def test_monitor_run_sends_its_own_idempotency_key(fake_http):
    fake_http.add("POST", "v2/monitors", {"id": "mon_1", "status": "active", "search": {"query": "q"}})
    fake_http.add("POST", "v2/monitors/mon_1/trigger", {})
    i_keenable.keenable_monitor("create", _args(target="q"))
    i_keenable.keenable_monitor("run", _args(id="mon_1"))
    create_key = fake_http.calls[0]["headers"]["Idempotency-Key"]
    trigger_key = fake_http.calls[1]["headers"]["Idempotency-Key"]
    assert str(uuid.UUID(trigger_key)) == trigger_key
    assert trigger_key != create_key


def test_monitor_create_splits_comma_separated_exclude_and_webhook_events(fake_http):
    fake_http.add("POST", "v2/monitors", {"id": "mon_1", "status": "active", "search": {"query": "q"}})
    i_keenable.keenable_monitor("create", _args(
        target="q", exclude="a.com, b.com", webhook="https://example.com/hook",
        webhook_events="monitor.delivered,monitor.paused"))
    body = fake_http.calls[0]["body"]
    assert body["search"]["exclude_domains"] == ["a.com", "b.com"]  # not ['a', '.', 'c', ...]
    assert body["webhook"]["events"] == ["monitor.delivered", "monitor.paused"]


def test_monitor_create_minimal_body_zero_cost_default(fake_http):
    fake_http.add("POST", "v2/monitors", {"id": "mon_2", "status": "active",
                                          "search": {"query": "data breaches and zero-days"}})
    res = i_keenable.keenable_monitor("create", _args(target="data breaches and zero-days"))
    assert fake_http.calls[0]["body"] == {"search": {"query": "data breaches and zero-days"}}
    assert res == {"id": "mon_2", "status": "active", "target": "data breaches and zero-days", "events": []}


def test_monitor_create_cron_with_timezone(fake_http):
    fake_http.add("POST", "v2/monitors", {"id": "mon_3", "status": "active",
                                          "search": {"query": "q"}, "schedule": {
                                              "cron": "0 9 * * 1-5", "timezone": "Europe/Paris"}})
    i_keenable.keenable_monitor("create", _args(target="q", schedule="0 9 * * 1-5", tz="Europe/Paris"))
    assert fake_http.calls[0]["body"]["schedule"] == {"cron": "0 9 * * 1-5", "timezone": "Europe/Paris"}


def test_monitor_create_live_and_plain_words(fake_http):
    fake_http.add("POST", "v2/monitors", {"id": "m", "status": "active", "search": {"query": "q"}})
    i_keenable.keenable_monitor("create", _args(target="q", schedule="live"))
    assert fake_http.calls[0]["body"]["schedule"] == "live"
    fake_http.add("POST", "v2/monitors", {"id": "m", "status": "active", "search": {"query": "q"}})
    i_keenable.keenable_monitor("create", _args(target="q", schedule="every 6 hours"))
    assert fake_http.calls[1]["body"]["schedule"] == {"interval": "6h"}


@pytest.mark.parametrize("spec, want", [
    (None, None),
    ("10m", {"interval": "10m"}),
    ("6 h", {"interval": "6h"}),
    ("daily", {"interval": "1d"}),
    ("every 30 minutes", {"interval": "30m"}),
    ("hourly", {"interval": "1h"}),
    ({"cron": "0 9 * * *"}, {"cron": "0 9 * * *"}),
])
def test_schedule_forms(spec, want):
    assert i_keenable._schedule(spec) == want


def test_schedule_unreadable_is_unsupported():
    with pytest.raises(core.ProviderError) as e:
        i_keenable._schedule("monthly")
    assert e.value.kind == "unsupported"


def test_monitor_create_needs_target(fake_http):
    with pytest.raises(core.ProviderError) as e:
        i_keenable.keenable_monitor("create", _args(query=None))
    assert e.value.kind == "unsupported"


# --- monitor: list / get / delete / run / events ---------------------------------------------------

def test_monitor_list_params_and_rows(fake_http):
    fake_http.add("GET", "api.keenable.ai/v2/monitors", {
        "data": [{"id": "mon_1", "status": "active", "name": "A", "search": {"query": "q1"},
                  "schedule": {"interval": "10m"}, "next_delivery_at": "2026-12-12T10:00:00Z"}],
        "has_more": True, "next_cursor": "c2"})
    res = i_keenable.keenable_monitor("list", _args(status="active", limit=10))
    call = fake_http.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == "https://api.keenable.ai/v2/monitors"
    assert call["params"]["status"] == "active"
    assert call["params"]["limit"] == 10
    assert res[0]["id"] == "mon_1" and res[0]["target"] == "q1"
    assert "c2" in core.NOTES[-1]


def test_monitor_get(fake_http):
    fake_http.add("GET", "v2/monitors/mon_9", {"id": "mon_9", "status": "paused", "paused_reason": "client",
                                               "search": {"query": "q"}, "schedule": "live"})
    res = i_keenable.keenable_monitor("get", _args(id="mon_9"))
    assert fake_http.calls[0]["url"] == "https://api.keenable.ai/v2/monitors/mon_9"
    assert res["status"] == "paused" and res["paused_reason"] == "client" and res["schedule"] == "live"


@pytest.mark.parametrize("bad", ["mon_1/deliveries", "mon_1?x=1", "mon_1#frag", "mon 1", "mon_1\n"])
def test_monitor_rejects_ids_with_url_metacharacters(fake_http, bad):
    for action in ("get", "delete", "run"):
        with pytest.raises(core.ProviderError) as e:
            i_keenable.keenable_monitor(action, _args(id=bad))
        assert e.value.kind == "unsupported"
        assert "not a Keenable monitor id" in e.value.msg
    assert fake_http.calls == []


def test_monitor_delete(fake_http):
    fake_http.add("DELETE", "v2/monitors/mon_4", {
        "id": "mon_4", "status": "deleted", "deleted_at": "2026-12-12T09:00:00Z",
        "next_delivery_at": None, "restorable_until": "2027-01-11T09:00:00Z", "search": {"query": "q"}})
    res = i_keenable.keenable_monitor("delete", _args(id="mon_4"))
    call = fake_http.calls[0]
    assert call["method"] == "DELETE"
    assert call["url"] == "https://api.keenable.ai/v2/monitors/mon_4"
    assert res["status"] == "deleted"
    assert res["restorable_until"] == "2027-01-11T09:00:00Z"
    assert "next_delivery_at" not in res


def test_monitor_run_triggers(fake_http):
    fake_http.add("POST", "v2/monitors/mon_5/trigger", {})
    res = i_keenable.keenable_monitor("run", _args(id="mon_5"))
    call = fake_http.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.keenable.ai/v2/monitors/mon_5/trigger"
    assert res == {"id": "mon_5", "status": "triggered"}


@pytest.mark.parametrize("kw", [{"since": "2026-12-01"}, {"since": "2026-12-01T10:00:00Z"},
                                {"since": dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)},
                                {"after": "2026-12-01"}])
def test_monitor_events_rejects_a_date_cursor(fake_http, kw):
    with pytest.raises(core.ProviderError) as e:
        i_keenable.keenable_monitor("events", _args(id="mon_6", **kw))
    assert e.value.kind == "unsupported"
    assert "delivery id" in e.value.msg
    assert fake_http.calls == []


def test_monitor_events_reads_monitor_and_deliveries(fake_http):
    fake_http.add("GET", "v2/monitors/mon_6/deliveries", {
        "data": [{"id": "dlv_42", "delivered_at": "2026-12-12T10:00:00Z", "truncated": False, "duplicates": 2,
                  "webhook_status": "sent", "webhook_status_code": 200,
                  "results": [{"url": "https://a.com/n", "title": "A", "snippet": "s", "importance": "major",
                               "matched_at": "2026-12-12T09:59:00Z", "published_at": "2026-12-11T00:00:00Z"}]},
                 {"id": "dlv_43", "delivered_at": "2026-12-12T11:00:00Z", "results": []}],
        "has_more": True})
    fake_http.add("GET", "v2/monitors/mon_6", {"id": "mon_6", "status": "active", "search": {"query": "q6"},
                                               "schedule": {"interval": "10m"}})
    res = i_keenable.keenable_monitor("events", _args(id="mon_6", since="dlv_41"))
    assert fake_http.calls[0]["url"] == "https://api.keenable.ai/v2/monitors/mon_6"
    assert fake_http.calls[1]["url"] == "https://api.keenable.ai/v2/monitors/mon_6/deliveries"
    assert fake_http.calls[1]["params"]["after"] == "dlv_41"
    assert res["status"] == "active" and res["target"] == "q6"
    assert res["events"][0]["id"] == "dlv_42"
    assert res["events"][0]["results"][0]["url"] == "https://a.com/n"
    assert res["events"][0]["duplicates"] == 2
    assert res["next_after"] == "dlv_43"


def test_monitor_unknown_action_is_unsupported(fake_http):
    with pytest.raises(core.ProviderError) as e:
        i_keenable.keenable_monitor("pause", _args(id="mon_1"))
    assert e.value.kind == "unsupported"


def test_monitor_403_from_api_is_not_reworded(fake_http):
    fake_http.add("POST", "v2/monitors", core.ProviderError("forbidden", "monitors_not_enabled", 403))
    with pytest.raises(core.ProviderError) as e:
        i_keenable.keenable_monitor("create", _args(target="q"))
    assert e.value.kind == "forbidden"


# --- dry-run ---------------------------------------------------------------------------------------

def test_dry_run_prints_request_without_network(monkeypatch, capsys):
    monkeypatch.setitem(core.ENV, "WS_DRY_RUN", "1")
    try:
        with pytest.raises(core.DryRun):
            i_keenable.keenable_monitor("create", _args(target="q"))
    finally:
        core.ENV.pop("WS_DRY_RUN", None)
    out = capsys.readouterr().out
    assert "# DRY-RUN POST https://api.keenable.ai/v2/monitors" in out
    assert '"query": "q"' in out
    assert "<redacted>" in out
