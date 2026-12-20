"""Command-layer tests for `wi monitor`, `wi dataset`, `wi versions` (offline, canned HTTP replies)."""
from __future__ import annotations

import json

import pytest

from wintel.commands import main
from wscore.core import ProviderError


def test_monitor_create_id_is_prefixed_and_round_trips(fake_http, capsys):
    fake_http.add("POST", "api.firecrawl.dev/v2/monitor",
                  {"id": "abc123", "status": "active",
                   "targets": [{"type": "scrape", "urls": ["https://example.com"]}],
                   "schedule": {"text": "hourly", "timezone": "UTC"}})
    main(["monitor", "create", "--target", "https://example.com", "--schedule", "hourly",
          "-p", "firecrawl", "--only"])
    cap = capsys.readouterr()
    assert json.loads(cap.out)["id"] == "firecrawl:abc123"
    assert "# monitor create via firecrawl" in cap.err

    fake_http.add("GET", "api.firecrawl.dev/v2/monitor/abc123",
                  {"id": "abc123", "status": "active",
                   "targets": [{"type": "scrape", "urls": ["https://example.com"]}]})
    main(["monitor", "get", "--id", "firecrawl:abc123"])
    cap = capsys.readouterr()
    assert json.loads(cap.out)["id"] == "firecrawl:abc123"
    assert fake_http.calls[-1]["url"].endswith("/v2/monitor/abc123")
    assert "firecrawl:abc123" not in fake_http.calls[-1]["url"]


def test_monitor_bare_id_without_provider_fails(fake_http, capsys):
    with pytest.raises(SystemExit) as e:
        main(["monitor", "get", "--id", "abc123"])
    assert e.value.code == 1
    err = capsys.readouterr().err
    assert "prefixed" in err and "provider" in err
    assert fake_http.calls == []  # no request was made


def test_monitor_bare_id_with_one_provider_routes(fake_http, capsys):
    fake_http.add("GET", "api.exa.ai/monitors/abc",
                  {"id": "abc", "status": "active", "search": {"query": "x"},
                   "trigger": {"period": "1h"}})
    main(["monitor", "get", "--id", "abc", "-p", "exa", "--only"])
    assert json.loads(capsys.readouterr().out)["id"] == "exa:abc"


def test_monitor_prefixed_id_routes_only_to_that_provider(fake_http, capsys):
    fake_http.add("GET", "api.firecrawl.dev/v2/monitor/m1/checks", {"data": []})
    main(["monitor", "events", "--id", "firecrawl:m1", "-p", "exa"])
    cap = capsys.readouterr()
    assert fake_http.calls[0]["url"].endswith("/v2/monitor/m1/checks")
    assert json.loads(cap.out) == []
    assert "# monitor events via firecrawl" in cap.err


def test_monitor_list_json_envelope_prefixed(fake_http, capsys):
    fake_http.add("GET", "api.firecrawl.dev/v2/monitor",
                  {"data": [{"id": "m1", "status": "active",
                             "targets": [{"type": "scrape", "urls": ["https://example.com"]}]}]})
    main(["monitor", "list", "-p", "firecrawl", "--only", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert out["op"] == "monitor list" and out["ok"] is True and out["provider"] == "firecrawl"
    assert out["data"][0]["id"] == "firecrawl:m1"


def test_monitor_list_sends_the_limit_flag(fake_http, capsys):
    fake_http.add("GET", "api.exa.ai/monitors", {"data": []})
    main(["monitor", "list", "--limit", "5", "-p", "exa", "--only"])
    assert fake_http.calls[0]["params"]["limit"] == 5
    assert json.loads(capsys.readouterr().out) == []


def test_monitor_url_create_via_exa_requires_webhook(capsys):
    with pytest.raises(SystemExit) as e:
        main(["monitor", "create", "--target", "https://example.com/pricing",
              "--schedule", "daily", "-p", "exa", "--only"])
    assert e.value.code == 2
    assert "--webhook" in capsys.readouterr().err


def test_monitor_url_create_and_list_via_cli(fake_http, capsys):
    fake_http.add("POST", "api.exa.ai/monitors", {
        "id": "u1", "type": "url", "status": "active", "name": "Prices",
        "urls": ["https://a.example.org/x", "https://b.example.org/y"],
        "instructions": "Report price changes", "trigger": {"type": "interval", "period": "6h"},
        "webhook": {"url": "https://hooks.acme.io/exa", "events": ["monitor.run.completed"]},
        "webhookSecret": "whsec_1"})
    main(["monitor", "create", "--target", "https://a.example.org/x https://b.example.org/y",
          "--schedule", "every 6 hours", "--goal", "Report price changes",
          "--webhook", "https://hooks.acme.io/exa", "-p", "exa", "--only"])
    body = fake_http.calls[0]["body"]
    assert body["type"] == "url"
    assert body["urls"] == ["https://a.example.org/x", "https://b.example.org/y"]
    assert body["instructions"] == "Report price changes"
    assert body["webhook"]["url"] == "https://hooks.acme.io/exa"
    out = json.loads(capsys.readouterr().out)
    assert out["id"] == "exa:u1" and out["type"] == "url"
    assert out["target"] == ["https://a.example.org/x", "https://b.example.org/y"]
    assert out["webhook_secret"] == "whsec_1"

    fake_http.add("GET", "api.exa.ai/monitors", {"data": [
        {"id": "s1", "type": "search", "status": "active", "search": {"query": "x"},
         "trigger": {"period": "1d"}},
        {"id": "u1", "type": "url", "status": "active", "urls": ["https://a.example.org/x"],
         "trigger": {"period": "6h"}}]})
    main(["monitor", "list", "-p", "exa", "--only"])
    assert fake_http.calls[-1]["params"]["type"] == "all"
    rows = json.loads(capsys.readouterr().out)
    assert [r["id"] for r in rows] == ["exa:s1", "exa:u1"]
    assert [r["type"] for r in rows] == ["search", "url"]


def test_monitor_multi_url_target_restricts_chain_to_exa(fake_http, capsys):
    fake_http.add("POST", "api.exa.ai/monitors", {
        "id": "u1", "type": "url", "status": "active",
        "urls": ["https://a.example.org/x", "https://b.example.org/y"], "trigger": None})
    main(["monitor", "create", "--target", "https://a.example.org/x https://b.example.org/y",
          "--schedule", "daily", "--webhook", "https://hooks.acme.io/exa"])
    assert len(fake_http.calls) == 1
    assert fake_http.calls[0]["url"] == "https://api.exa.ai/monitors"
    assert fake_http.calls[0]["body"]["urls"] == ["https://a.example.org/x", "https://b.example.org/y"]
    assert json.loads(capsys.readouterr().out)["id"] == "exa:u1"


def test_monitor_multi_url_target_dies_when_exa_excluded(fake_http, capsys):
    with pytest.raises(SystemExit) as e:
        main(["monitor", "create", "--target", "https://a.example.org/x https://b.example.org/y",
              "--schedule", "daily", "-p", "firecrawl", "--only"])
    assert e.value.code == 1
    assert "Exa" in capsys.readouterr().err
    assert fake_http.calls == []


def test_monitor_multi_url_target_dies_when_exa_unavailable(fake_http, capsys, monkeypatch):
    import wscore.core as core
    monkeypatch.setitem(core.ENV, "EXA_API_KEY", "")
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    with pytest.raises(SystemExit) as e:
        main(["monitor", "create", "--target", "https://a.example.org/x https://b.example.org/y",
              "--schedule", "daily"])
    assert e.value.code == 1
    assert "unavailable" in capsys.readouterr().err
    assert fake_http.calls == []


@pytest.mark.parametrize("provider", ["firecrawl", "exa"])
def test_monitor_mixed_url_and_words_dies_before_provider(fake_http, capsys, provider):
    with pytest.raises(SystemExit) as e:
        main(["monitor", "create", "--target", "https://a.example.org/x and some words",
              "--schedule", "daily", "-p", provider, "--only"])
    assert e.value.code == 1
    assert "mixes" in capsys.readouterr().err
    assert fake_http.calls == []


def test_monitor_live_maps_to_live_schedule(fake_http, capsys):
    fake_http.add("POST", "api.keenable.ai/v2/monitors", {"id": "k1", "status": "active"})
    main(["monitor", "create", "--target", "ai chips", "--live", "-p", "keenable", "--only"])
    assert fake_http.calls[0]["body"]["schedule"] == "live"
    assert json.loads(capsys.readouterr().out)["id"] == "keenable:k1"


def test_monitor_failure_text_goes_to_stderr(fake_http, capsys):
    fake_http.add("GET", "api.firecrawl.dev/v2/monitor/m1", ProviderError("forbidden", "no access"))
    with pytest.raises(SystemExit) as e:
        main(["monitor", "get", "--id", "firecrawl:m1"])
    cap = capsys.readouterr()
    assert e.value.code == 2
    assert "no access" in cap.err and cap.out == ""


def test_monitor_create_needs_target(capsys):
    with pytest.raises(SystemExit) as e:
        main(["monitor", "create", "--schedule", "hourly"])
    assert e.value.code == 1
    assert "--target" in capsys.readouterr().err


def test_dataset_create_refuses_without_num(capsys):
    with pytest.raises(SystemExit) as e:
        main(["dataset", "create", "--query", "startups", "--columns", "name,url"])
    assert e.value.code == 1
    assert "--num" in capsys.readouterr().err


def test_dataset_create_needs_query_and_columns(capsys):
    with pytest.raises(SystemExit) as e:
        main(["dataset", "create", "--columns", "name"])
    assert e.value.code == 1 and "--query" in capsys.readouterr().err
    with pytest.raises(SystemExit) as e:
        main(["dataset", "create", "--query", "x"])
    assert e.value.code == 1 and "--columns" in capsys.readouterr().err


def test_dataset_create_bills_and_builds_spec(fake_http, capsys):
    fake_http.add("POST", "agent.tinyfish.ai/v1/datasets", {"id": "ds1", "status": "ready"})
    main(["dataset", "create", "--query", "startups", "--columns",
          '[{"name": "url", "type": "url"}, {"name": "name"}]', "--num", "3"])
    body = fake_http.calls[0]["body"]
    assert body["populate"] is True and body["target_rows"] == 3
    assert [c["name"] for c in body["spec"]["columns"]] == ["url", "name"]
    cap = capsys.readouterr()
    assert json.loads(cap.out)["id"] == "ds1"
    assert "$0.30" in cap.err


def test_dataset_create_over_half_dollar_needs_yes(fake_http, capsys):
    with pytest.raises(SystemExit) as e:
        main(["dataset", "create", "--query", "x", "--columns", "name", "--num", "6"])
    assert e.value.code == 2
    assert "--yes" in capsys.readouterr().err
    assert fake_http.calls == []


def test_dataset_no_populate_skips_num_check(fake_http, capsys):
    fake_http.add("POST", "agent.tinyfish.ai/v1/datasets", {"id": "ds2", "status": "ready"})
    main(["dataset", "create", "--query", "x", "--columns", "name", "--no-populate"])
    assert fake_http.calls[0]["body"]["populate"] is False
    assert json.loads(capsys.readouterr().out)["id"] == "ds2"


def test_dataset_rows_limit_after_and_out(fake_http, capsys, tmp_path):
    fake_http.add("GET", "agent.tinyfish.ai/v1/datasets/ds1/rows",
                  {"rows": [{"name": "A", "_id": "r1", "_sources": []}],
                   "columns": [{"name": "name", "type": "string"}], "truncated": False})
    out = tmp_path / "rows.csv"
    main(["dataset", "rows", "--id", "ds1", "--limit", "2", "--after", "cur0", "--out", str(out)])
    assert fake_http.calls[0]["params"] == {"limit": 2, "after": "cur0"}
    text = out.read_text(encoding="utf-8")
    assert text.splitlines()[0].startswith("name,") and "A" in text
    cap = capsys.readouterr()
    assert cap.out == ""
    assert "# wrote" in cap.err


def test_dataset_get_needs_id(capsys):
    with pytest.raises(SystemExit) as e:
        main(["dataset", "get"])
    assert e.value.code == 1 and "--id" in capsys.readouterr().err


def test_versions_lists_snapshots(fake_http, capsys):
    fake_http.add("POST", "api.keenable.ai/v1/time-machine/versions",
                  {"url": "https://example.com", "versions": [{"acquired_at": "2026-01-02T00:00:00Z"}],
                   "has_more": False})
    main(["versions", "https://example.com", "-p", "keenable", "--only",
          "--from", "2026-01-01", "--to", "2026-02-01", "--collapse", "day", "--limit", "5"])
    body = fake_http.calls[0]["body"]
    assert body["from"] == "2026-01-01T00:00:00Z"
    assert body["to"] == "2026-02-01T23:59:59Z"
    assert body["collapse"] == "day" and body["limit"] == 5
    out = json.loads(capsys.readouterr().out)
    assert out["snapshots"][0]["timestamp"] == "2026-01-02T00:00:00Z"


def test_versions_as_of_reads_page_text(fake_http, capsys):
    fake_http.add("POST", "api.keenable.ai/v1/time-machine/fetch",
                  {"as_of": "2026-01-01T00:00:00Z",
                   "results": [{"url": "https://example.com", "status": "ok", "content": "old text",
                                "acquired_at": "2025-12-31T12:00:00Z"}]})
    main(["versions", "https://example.com", "--as-of", "2026-01-01T00:00:00Z", "--max-chars", "100"])
    body = fake_http.calls[0]["body"]
    assert body["urls"] == ["https://example.com"] and body["content"] == {"max_chars": 100}
    assert json.loads(capsys.readouterr().out)["content"] == "old text"


def test_versions_shows_gated_message(fake_http, capsys):
    fake_http.add("POST", "api.keenable.ai/v1/time-machine/versions",
                  ProviderError("forbidden", "Feature not enabled"))
    with pytest.raises(SystemExit) as e:
        main(["versions", "https://example.com"])
    assert e.value.code == 2
    assert "Time Machine is gated: Feature not enabled" in capsys.readouterr().err
