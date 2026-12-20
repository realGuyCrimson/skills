"""Offline tests for the TinyFish everyday adapters (fake HTTP; no network)."""

import datetime as dt
import json

import pytest

from wscore import core, p_tinyfish as tf
from wscore.testing import make_args


def _search_reply(call):
    page = call["params"].get("page", 0)
    return {"query": "x", "page": page,
            "results": [{"title": f"t{page}-{i}", "url": f"https://e{page}.com/{i}", "snippet": "s"}
                        for i in range(10)]}


# ------------------------------------------------------------------ TinySearch

def test_search_paginates_past_page_2(fake_http):
    pages = []

    def reply(call):
        pages.append(call["params"].get("page", 0))  # params is reused by the adapter, so record at call time
        return _search_reply(call)

    fake_http.add("GET", "api.search.tinyfish.ai", reply)
    res = tf.tinyfish_search(make_args(query="x", num=25))
    assert len(res["results"]) == 25
    assert pages == [0, 1, 2]


def test_search_stops_at_page_10(fake_http):
    fake_http.add("GET", "api.search.tinyfish.ai", _search_reply)
    res = tf.tinyfish_search(make_args(query="x", num=500))
    assert len(fake_http.calls) == 11
    assert fake_http.calls[-1]["params"]["page"] == 10
    assert len(res["results"]) == 110


def test_search_domain_filters_fit_the_1000_char_cap(fake_http):
    fake_http.add("GET", "api.search.tinyfish.ai", _search_reply)
    inc = [f"d{i:03d}.example" for i in range(60)]
    exc = [f"x{i:03d}.example" for i in range(30)]
    core.NOTES.clear()
    tf.tinyfish_search(make_args(query="x", num=1, include=inc, exclude=exc))
    params = fake_http.calls[0]["params"]
    combined = len(params.get("include_domains", "")) + len(params.get("exclude_domains", ""))
    assert combined <= 1000
    assert params["include_domains"] == ",".join(inc)  # includes are kept first
    assert any("1000" in n and "dropped" in n for n in core.NOTES)


# ------------------------------------------------------------------- TinyFetch

def test_fetch_highlights_for_question(fake_http):
    fake_http.add("POST", "api.fetch.tinyfish.ai", {"results": [{
        "url": "https://a.com/x", "final_url": "https://a.com/x", "title": "A", "text": None,
        "highlights": [{"text": "second", "rank": 2}, {"text": "first", "rank": 1}]}]})
    res = tf.tinyfish_fetch("https://a.com/x", make_args(question="who?", fmt="html"))
    body = fake_http.calls[0]["body"]
    assert body["highlights"] == {"query": "who?"}
    assert body["purpose"] == "who?"
    assert body["format"] == "markdown"  # highlights are markdown-only
    assert res["passages"] == ["first", "second"]
    assert res["content"] == ""


def test_fetch_highlight_options(fake_http):
    fake_http.add("POST", "api.fetch.tinyfish.ai", {"results": [
        {"url": "https://a.com", "text": "page", "highlights": []}]})
    tf.tinyfish_fetch("https://a.com", make_args(question="q", snippets=9, max_highlight_chars=5000))
    body = fake_http.calls[0]["body"]
    assert body["highlights"] == {"query": "q", "max_snippets": 9, "max_characters": 5000}


def test_fetch_selectors_links_metadata_and_timeout(fake_http):
    fake_http.add("POST", "api.fetch.tinyfish.ai", {"results": [{
        "url": "https://a.com", "final_url": "https://a.com/", "title": "A", "text": "body",
        "links": ["https://a.com/1"], "page_metadata": {"canonical": "https://a.com/"},
        "etag": '"v1"', "last_modified": "Wed, 25 Nov 2026 23:44:53 GMT"}]})
    a = make_args(fmt="json", include_selectors=["main, article"], exclude_selectors=[".ad", ".cookie"],
                  links=True, metadata=True, per_url_timeout_ms=45000, validators=True)
    res = tf.tinyfish_fetch("https://a.com", a)
    body = fake_http.calls[0]["body"]
    assert body["format"] == "json"
    assert body["include_selectors"] == ["main, article"]
    assert body["exclude_selectors"] == [".ad", ".cookie"]
    assert body["links"] is True and body["page_metadata"] is True
    assert body["per_url_timeout_ms"] == 45000
    assert body["include_etag_and_last_modified"] is True
    assert res["links"] == ["https://a.com/1"]
    assert res["metadata"] == {"canonical": "https://a.com/"}
    assert res["etag"] == '"v1"'


def test_fetch_conditional_request(fake_http):
    fake_http.add("POST", "api.fetch.tinyfish.ai", {"results": [
        {"url": "https://a.com", "title": "A", "text": None, "not_modified": True}]})
    res = tf.tinyfish_fetch("https://a.com", make_args(if_modified={"etag": '"v1"'}))
    body = fake_http.calls[0]["body"]
    assert body["if_none_match"] == '"v1"'
    assert body["include_etag_and_last_modified"] is True
    assert res["not_modified"] is True


def test_fetch_many_batches_ten(fake_http):
    fake_http.add("POST", "api.fetch.tinyfish.ai", {"results": [{"url": "https://a.com", "text": "body"}]})
    urls = [f"https://a.com/{i}" for i in range(12)]
    pages = tf.tinyfish_fetch_many(urls, make_args())
    assert len(fake_http.calls) == 2
    assert len(fake_http.calls[0]["body"]["urls"]) == 10
    assert len(fake_http.calls[1]["body"]["urls"]) == 2
    assert len(pages) == 2


def test_fetch_many_single_url_with_conditional(fake_http):
    fake_http.add("POST", "api.fetch.tinyfish.ai", {"results": [{"url": "https://a.com", "text": "body"}]})
    tf.tinyfish_fetch_many(["https://a.com/1", "https://a.com/2"], make_args(if_modified='"v1"'))
    assert len(fake_http.calls) == 2
    assert all(len(c["body"]["urls"]) == 1 for c in fake_http.calls)


def test_fetch_selector_not_matched_is_clear(fake_http):
    fake_http.add("POST", "api.fetch.tinyfish.ai", {"results": [], "errors": [{
        "url": "https://a.com", "error": "selector_not_matched",
        "unmatched_selectors": ["main"], "candidate_selectors": ["article", "#content"]}]})
    with pytest.raises(core.ProviderError) as ei:
        tf.tinyfish_fetch("https://a.com", make_args(include_selectors=["main"]))
    assert ei.value.kind == "empty"
    assert "candidate" in ei.value.msg or "try:" in ei.value.msg


def test_fetch_bot_blocked_error(fake_http):
    fake_http.add("POST", "api.fetch.tinyfish.ai",
                  {"results": [], "errors": [{"url": "https://a.com", "error": "bot_blocked"}]})
    with pytest.raises(core.ProviderError) as ei:
        tf.tinyfish_fetch("https://a.com", make_args())
    assert ei.value.kind == "blocked"


def test_fetch_non_country_proxy_is_refused(fake_http):
    with pytest.raises(core.ProviderError) as ei:
        tf.tinyfish_fetch("https://a.com", make_args(proxy="proxy.example.net:8080"))
    assert ei.value.kind == "unsupported"
    assert "country code" in ei.value.msg
    assert fake_http.calls == []


def test_fetch_country_proxy_is_not_sent(fake_http):
    fake_http.add("POST", "api.fetch.tinyfish.ai", {"results": [{"url": "https://a.com", "text": "body"}]})
    core.NOTES.clear()
    tf.tinyfish_fetch("https://a.com", make_args(proxy="us"))
    assert "proxy" not in fake_http.calls[0]["body"]
    assert "proxy_config" not in fake_http.calls[0]["body"]
    assert any("proxy" in n for n in core.NOTES)


def test_fetch_highlights_403_falls_back_to_full_page(fake_http):
    bodies = []

    def deny(call):
        bodies.append(dict(call["body"]))  # the adapter mutates its body, so snapshot at call time
        return core.ProviderError("forbidden", "highlights beta", 403)

    fake_http.add("POST", "api.fetch.tinyfish.ai", deny, once=True)
    fake_http.add("POST", "api.fetch.tinyfish.ai", {"results": [{"url": "https://a.com", "text": "full page"}]})
    res = tf.tinyfish_fetch("https://a.com", make_args(question="q"))
    assert len(fake_http.calls) == 2
    assert "highlights" in bodies[0]
    assert "highlights" not in fake_http.calls[1]["body"]
    assert res["content"] == "full page"


def test_fetch_many_highlights_403_falls_back_to_full_page(fake_http):
    bodies = []

    def deny(call):
        bodies.append(dict(call["body"]))
        return core.ProviderError("forbidden", "highlights beta", 403)

    fake_http.add("POST", "api.fetch.tinyfish.ai", deny, once=True)
    fake_http.add("POST", "api.fetch.tinyfish.ai", {"results": [{"url": "https://a.com", "text": "full page"}]})
    pages = tf.tinyfish_fetch_many(["https://a.com"], make_args(question="q"))
    assert len(fake_http.calls) == 2
    assert "highlights" in bodies[0]
    assert "highlights" not in fake_http.calls[1]["body"]
    assert pages[0]["content"] == "full page"


def test_fetch_many_drops_empty_pages(fake_http):
    fake_http.add("POST", "api.fetch.tinyfish.ai", {"results": [
        {"url": "https://a.com/empty", "text": ""}, {"url": "https://a.com/ok", "text": "body"}]})
    core.NOTES.clear()
    pages = tf.tinyfish_fetch_many(["https://a.com/empty", "https://a.com/ok"], make_args())
    assert [p["url"] for p in pages] == ["https://a.com/ok"]
    assert any("no page content" in n for n in core.NOTES)


def test_fetch_many_all_empty_raises(fake_http):
    fake_http.add("POST", "api.fetch.tinyfish.ai", {"results": [{"url": "https://a.com", "text": ""}]})
    with pytest.raises(core.ProviderError) as ei:
        tf.tinyfish_fetch_many(["https://a.com"], make_args())
    assert ei.value.kind == "empty"


# ------------------------------------------------------------------- TinyAgent

def test_agent_sends_native_schema_and_config(fake_http):
    schema = {"type": "object", "properties": {"price": {"type": "number"}}}
    fake_http.add("POST", "automation/run-async", {"run_id": "r1", "error": None})
    fake_http.add("GET", "runs/r1", {"status": "COMPLETED", "result": {"price": 1}})
    a = make_args(schema=schema, max_steps=40, max_duration=300, profile="prof_1", vault=True,
                  credential=["cred:a:b"], max_wait=1)
    res = tf.tinyfish_agent("https://a.com", "find the price", a)
    body = fake_http.calls[0]["body"]
    assert body["goal"] == "find the price"  # no schema text appended to the prompt
    assert body["output_schema"] == schema
    assert body["agent_config"] == {"max_steps": 40, "max_duration_seconds": 300}
    assert body["use_profile"] is True and body["profile_id"] == "prof_1"
    assert body["use_vault"] is True and body["credential_item_ids"] == ["cred:a:b"]
    assert res["result"] == {"price": 1}


def test_agent_schema_400_marks_unsupported(fake_http):
    fake_http.add("POST", "automation/run-async",
                  core.ProviderError("http", 'HTTP 400: {"error":{"message":"output_schema is invalid"}}', 400))
    with pytest.raises(core.ProviderError) as ei:
        tf.tinyfish_agent_run("https://a.com", "g", make_args(schema={"type": "object"}, max_wait=1))
    assert ei.value.kind == "unsupported"


def test_agent_beta_403_marks_unsupported(fake_http):
    fake_http.add("POST", "automation/run-async", core.ProviderError("forbidden", "HTTP 403", 403))
    with pytest.raises(core.ProviderError) as ei:
        tf.tinyfish_agent_run("https://a.com", "g", make_args(max_steps=10, max_wait=1))
    assert ei.value.kind == "unsupported"


def test_agent_defaults_max_duration_to_bound_spend(fake_http):
    fake_http.add("POST", "automation/run-async", {"run_id": "r1", "error": None})
    fake_http.add("GET", "runs/r1", {"status": "COMPLETED", "result": {"ok": True}})
    core.NOTES.clear()
    tf.tinyfish_agent_run("https://a.com", "g", make_args(max_wait=1))
    assert fake_http.calls[0]["body"]["agent_config"] == {"max_duration_seconds": 420}
    assert any("420" in n for n in core.NOTES)


def test_agent_max_wait_none_uses_the_default(fake_http):
    fake_http.add("POST", "automation/run-async", {"run_id": "r1", "error": None})
    fake_http.add("GET", "runs/r1", {"status": "COMPLETED", "result": {"ok": True}})
    res = tf.tinyfish_agent_run("https://a.com", "g", make_args(max_wait=None))
    assert res["result"] == {"ok": True}


# ---------------------------------------------------------------- TinyResearch

def _research_routes(fake_http, mode_result=None):
    fake_http.add("POST", "run-research-async", {"research_run_id": "r1", "error": None})
    dr = {"result": "report", "citations": ["https://a.com"],
          "termination_reason": "planner_done", "freshness_report": {"sources_with_dates": 2}}
    fake_http.add("GET", "research-run/r1", {"status": "COMPLETED", "deep_result": dr, "run_ids": ["agent-1"]})
    if mode_result is not None:
        fake_http.routes[-1]["response"] = {"status": "COMPLETED", "deep_result": mode_result, "run_ids": []}


def test_research_high_effort_stays_deep(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "WS_TINYFISH_RESEARCH_MODE", "")
    monkeypatch.delenv("WS_TINYFISH_RESEARCH_MODE", raising=False)
    _research_routes(fake_http)
    core.NOTES.clear()
    res = tf.tinyfish_research(make_args(query="q", effort="high", max_wait=1))
    assert fake_http.calls[0]["body"]["mode"] == "deep"
    assert any("$2" in n for n in core.NOTES)
    assert res["termination_reason"] == "planner_done"
    assert res["freshness_report"] == {"sources_with_dates": 2}
    assert res["run_ids"] == ["agent-1"]


def test_research_max_requires_explicit_choice(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "WS_TINYFISH_RESEARCH_MODE", "")
    monkeypatch.delenv("WS_TINYFISH_RESEARCH_MODE", raising=False)
    _research_routes(fake_http)
    core.NOTES.clear()
    tf.tinyfish_research(make_args(query="q", effort="max", max_wait=1))
    assert fake_http.calls[0]["body"]["mode"] == "max"
    assert any("$3" in n for n in core.NOTES)


def test_research_env_can_select_max(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "WS_TINYFISH_RESEARCH_MODE", "max")
    _research_routes(fake_http)
    tf.tinyfish_research(make_args(query="q", effort="auto", max_wait=1))
    assert fake_http.calls[0]["body"]["mode"] == "max"


def test_research_extra_request_fields(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "WS_TINYFISH_RESEARCH_MODE", "")
    monkeypatch.delenv("WS_TINYFISH_RESEARCH_MODE", raising=False)
    _research_routes(fake_http)
    a = make_args(query="q", effort="deep", output_language="pt-BR", include="who.int, cdc.gov",
                  exclude="spam.example", domain_mode="exclusive", continue_id="prior-1", max_wait=1)
    tf.tinyfish_research(a)
    body = fake_http.calls[0]["body"]
    assert body["output_language"] == "pt-BR"
    assert body["domain_filter"] == {"mode": "exclusive", "domains": ["who.int", "cdc.gov"],
                                     "block": ["spam.example"]}
    assert body["prior_run_id"] == "prior-1"


def test_research_session_id_wins(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "WS_TINYFISH_RESEARCH_MODE", "")
    monkeypatch.delenv("WS_TINYFISH_RESEARCH_MODE", raising=False)
    _research_routes(fake_http)
    tf.tinyfish_research(make_args(query="q", effort="deep", session_id="sess-1", prior_run_id="p-1",
                                   max_wait=1))
    body = fake_http.calls[0]["body"]
    assert body["session_id"] == "sess-1"
    assert "prior_run_id" not in body


def test_research_synthesis_failed_is_partial(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "WS_TINYFISH_RESEARCH_MODE", "")
    monkeypatch.delenv("WS_TINYFISH_RESEARCH_MODE", raising=False)
    _research_routes(fake_http, {"result": "interim", "termination_reason": "synthesis_failed"})
    core.NOTES.clear()
    res = tf.tinyfish_research(make_args(query="q", effort="deep", max_wait=1))
    assert res["partial"] is True
    assert res["text"] == "interim"
    assert any("interim" in n for n in core.NOTES)


def test_research_concurrency_429_is_clear(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "WS_TINYFISH_RESEARCH_MODE", "")
    monkeypatch.delenv("WS_TINYFISH_RESEARCH_MODE", raising=False)
    fake_http.add("POST", "run-research-async",
                  core.ProviderError("rate", "Maximum of 5 concurrent Research runs reached", 429))
    with pytest.raises(core.ProviderError) as ei:
        tf.tinyfish_research(make_args(query="q", effort="deep", max_wait=1))
    assert ei.value.kind == "rate"
    assert "5 concurrent" in ei.value.msg


def test_research_refuses_unpaid_fallback(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "WS_TINYFISH_RESEARCH_MODE", "")
    monkeypatch.delenv("WS_TINYFISH_RESEARCH_MODE", raising=False)
    with pytest.raises(core.ProviderError) as ei:
        tf.tinyfish_research(make_args(query="q", effort="auto", max_wait=1))
    assert ei.value.kind == "unsupported"
    assert "$2" in ei.value.msg
    assert fake_http.calls == []  # nothing was started, so nothing can be billed


def test_research_budget_below_price_refuses(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "WS_TINYFISH_RESEARCH_MODE", "")
    monkeypatch.delenv("WS_TINYFISH_RESEARCH_MODE", raising=False)
    with pytest.raises(core.ProviderError) as ei:
        tf.tinyfish_research(make_args(query="q", budget_usd=1.0, max_wait=1))
    assert ei.value.kind == "unsupported"
    assert "$2" in ei.value.msg and "budget" in ei.value.msg
    assert fake_http.calls == []


def test_research_budget_below_max_price_refuses(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "WS_TINYFISH_RESEARCH_MODE", "")
    monkeypatch.delenv("WS_TINYFISH_RESEARCH_MODE", raising=False)
    with pytest.raises(core.ProviderError) as ei:
        tf.tinyfish_research(make_args(query="q", effort="max", budget_usd=2.5, max_wait=1))
    assert ei.value.kind == "unsupported"
    assert "$3" in ei.value.msg
    assert fake_http.calls == []


def test_research_budget_covering_the_run_is_consent(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "WS_TINYFISH_RESEARCH_MODE", "")
    monkeypatch.delenv("WS_TINYFISH_RESEARCH_MODE", raising=False)
    _research_routes(fake_http)
    core.NOTES.clear()
    res = tf.tinyfish_research(make_args(query="q", budget_usd=2.0, max_wait=1))
    assert fake_http.calls[0]["body"]["mode"] == "deep"
    assert any("budget covers" in n for n in core.NOTES)
    assert res["text"] == "report"


def test_research_rejects_schema(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "WS_TINYFISH_RESEARCH_MODE", "")
    monkeypatch.delenv("WS_TINYFISH_RESEARCH_MODE", raising=False)
    with pytest.raises(core.ProviderError) as ei:
        tf.tinyfish_research(make_args(query="q", effort="deep", schema={"type": "object"}, max_wait=1))
    assert ei.value.kind == "unsupported"
    assert "schema" in ei.value.msg
    assert fake_http.calls == []


def test_research_max_wait_none_uses_the_default(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "WS_TINYFISH_RESEARCH_MODE", "")
    monkeypatch.delenv("WS_TINYFISH_RESEARCH_MODE", raising=False)
    _research_routes(fake_http)
    res = tf.tinyfish_research(make_args(query="q", effort="deep", max_wait=None))
    assert res["text"] == "report"


def test_research_lists_and_cancels(fake_http):
    fake_http.add("GET", "v1/research-run", {"data": [{"research_run_id": "r1", "status": "COMPLETED",
                                                       "query": "q", "run_ids": []}],
                                             "pagination": {"next_cursor": None}})
    rows = tf.tinyfish_research_runs(make_args(num=5))
    assert rows[0]["id"] == "r1"
    assert fake_http.calls[0]["params"]["limit"] == 5
    fake_http.add("POST", "research-run/r2/cancel", {"research_run_id": "r2", "status": "CANCELLED",
                                                     "cancelled": True})
    assert "CANCELLED" in tf.cancel_tinyfish_research("r2")


def test_agent_lists_and_cancels(fake_http):
    fake_http.add("GET", "v1/runs", {"data": [{"run_id": "r1", "status": "COMPLETED", "goal": "g"}],
                                     "pagination": {}})
    rows = tf.tinyfish_agent_runs(make_args(num=7, status="COMPLETED"))
    assert rows == [{"id": "r1", "status": "COMPLETED", "goal": "g", "created_at": None}]
    assert fake_http.calls[0]["params"] == {"limit": 7, "sort_direction": "desc", "status": "COMPLETED"}
    fake_http.add("POST", "runs/r2/cancel", {"run_id": "r2", "status": "CANCELLED", "message": None})
    assert "CANCELLED" in tf.cancel_tinyfish_agent("r2")


# ---------------------------------------------------------------- wallet/usage

def test_usage_reports_wallet_and_totals(fake_http):
    fake_http.add("GET", "v1/wallet", {"available_balance": "7.50", "currency": "USD",
                                       "rates": {"agent_step": 0.016, "browser_minute": 0.002,
                                                 "fetch_url": 0.001, "search_query": 0.0,
                                                 "research_deep": 2.0, "research_max": 3.0,
                                                 "dataset_row": 0.10, "monitor_run": 0.005}})
    fake_http.add("GET", "v1/usage",
                  lambda call: {"product": call["params"]["product"], "items": [],
                                "total_units": 42 if call["params"]["product"] == "search" else 7})
    lines = tf.usage()
    assert any("7.50 USD" in ln for ln in lines)
    rate_line = next(ln for ln in lines if ln.startswith("rates: "))
    assert "agent 0.016/step" in rate_line
    assert "browser 0.002/min" in rate_line
    assert "fetch 0.001/url" in rate_line
    assert "research deep 2/run" in rate_line and "research max 3/run" in rate_line
    assert "set row 0.1/row" in rate_line and "monitor run 0.005/run" in rate_line
    assert "meters=" not in rate_line and "{" not in rate_line
    assert len(rate_line) <= 301
    assert any("search units" in ln and "42" in ln for ln in lines)
    assert any("fetch units" in ln and "7" in ln for ln in lines)


def test_usage_rates_handles_nested_prices_and_truncates(fake_http):
    fake_http.add("GET", "v1/wallet", {"available_balance": "1.00",
                                       "rates": {"run_web_automation": {"unit_price": 0.016, "unit": "step"},
                                                 "research": {"deep": 2.0, "max": 3.0}}})
    fake_http.add("GET", "v1/usage", {"total_units": 0})
    lines = tf.usage()
    rate_line = next(ln for ln in lines if ln.startswith("rates: "))
    assert "agent 0.016/step" in rate_line
    assert "research deep 2/run" in rate_line and "research max 3/run" in rate_line
    assert len(rate_line) <= 301


def test_usage_rates_reads_a_meters_list(fake_http):
    fake_http.add("GET", "v1/wallet", {"available_balance": "1.00", "rates": {"meters": [
        {"product": "agent_step", "unit_price": 0.016, "unit": "step"},
        {"product": "create_monitor", "unit_price": 0.005, "unit": "run"}]}})
    fake_http.add("GET", "v1/usage", {"total_units": 0})
    lines = tf.usage()
    rate_line = next(ln for ln in lines if ln.startswith("rates: "))
    assert "agent 0.016/step" in rate_line and "monitor run 0.005/run" in rate_line


def test_usage_service_busy_stays_one_short_line(fake_http):
    fake_http.add("GET", "v1/wallet", {"available_balance": "7.50"})
    fake_http.add("GET", "v1/usage", core.ProviderError("http", "HTTP 503: SERVICE_BUSY", 503))
    lines = tf.usage()
    busy = [ln for ln in lines if "SERVICE_BUSY" in ln]
    assert busy == ["search usage: SERVICE_BUSY (503)", "fetch usage: SERVICE_BUSY (503)"]
    assert all("\n" not in ln for ln in lines)


def test_usage_without_key_returns_empty(monkeypatch):
    monkeypatch.setitem(core.ENV, "TINYFISH_API_KEY", "")
    monkeypatch.delenv("TINYFISH_API_KEY", raising=False)
    assert tf.usage() == []


@pytest.mark.parametrize("effort", ["minimal", "low", "medium"])
def test_research_low_efforts_do_not_start_a_two_dollar_run(fake_http, monkeypatch, effort):
    monkeypatch.delenv("WS_TINYFISH_RESEARCH_MODE", raising=False)
    monkeypatch.setitem(core.ENV, "WS_TINYFISH_RESEARCH_MODE", "")
    with pytest.raises(core.ProviderError) as e:
        tf.tinyfish_research(make_args(query="q", effort=effort, max_wait=1))
    assert e.value.kind == "unsupported"
    assert not fake_http.calls


# ---------------------------------------------- Hobby free allowance (429) errors and pauses

TF_DAILY_429 = json.dumps({"error": {
    "code": "RATE_LIMIT_EXCEEDED",
    "message": "You've reached your daily free Search limit. Your allowance resets at 00:00 UTC.",
    "details": {"reason": "free_allowance_exhausted", "window_seconds": 86400}}})
TF_MINUTE_429 = json.dumps({"error": {
    "code": "RATE_LIMIT_EXCEEDED",
    "message": "Rate limit exceeded. Limit: 30 requests per minute.",
    "details": {"limit": 30, "unit": "requests", "window_seconds": 60}}})
FIXED_UTC = dt.datetime(2026, 12, 20, 10, 20, tzinfo=dt.timezone.utc)


def test_tinyfish_daily_allowance_429_maps_to_exhausted():
    err = core._status_error(429, core._err_text(TF_DAILY_429), TF_DAILY_429)
    assert err.kind == "exhausted" and err.status == 429
    assert err.window_seconds == 86400
    via_msg = core._status_error(429, TF_DAILY_429)  # raw JSON body passed as the message
    assert via_msg.kind == "exhausted" and via_msg.window_seconds == 86400


def test_tinyfish_per_minute_429_stays_rate():
    err = core._status_error(429, core._err_text(TF_MINUTE_429), TF_MINUTE_429)
    assert err.kind == "rate" and err.status == 429


def test_tinyfish_free_allowance_429_without_window_is_exhausted():
    body = json.dumps({"error": {"code": "RATE_LIMIT_EXCEEDED", "message": "Daily limit reached.",
                                 "details": {"reason": "free_allowance_exhausted"}}})
    err = core._status_error(429, core._err_text(body), body)
    assert err.kind == "exhausted" and err.window_seconds is None


def test_tinyfish_search_pause_is_hourly(fake_http, monkeypatch):
    monkeypatch.setattr(core, "now_utc", lambda: FIXED_UTC)
    assert core.mark_exhausted("tinyfish:search", "free_allowance_exhausted") == "2026-12-20 11:05Z"
    assert core.mark_exhausted("tinyfish:search", "free_allowance_exhausted", 3600) == "2026-12-20 11:05Z"


def test_tinyfish_fetch_pause_is_daily_reset(fake_http, monkeypatch):
    monkeypatch.setattr(core, "now_utc", lambda: FIXED_UTC)
    assert core.mark_exhausted("tinyfish:fetch", "free_allowance_exhausted") == "2026-12-21 00:05Z"


def test_tinyfish_search_pause_uses_the_api_daily_window_when_given(fake_http, monkeypatch):
    monkeypatch.setattr(core, "now_utc", lambda: FIXED_UTC)
    assert core.mark_exhausted("tinyfish:search", "daily free allowance", 86400) == "2026-12-21 00:05Z"


def test_run_chain_uses_the_tinyfish_reset_window_for_the_pause(fake_http, monkeypatch):
    monkeypatch.setattr(core, "now_utc", lambda: FIXED_UTC)
    err = core._status_error(429, core._err_text(TF_DAILY_429), TF_DAILY_429)

    def adapter(a):
        raise err

    with pytest.raises(core.AllFailed) as ei:
        core.run_chain("search", ["tinyfish"], {"tinyfish": adapter}, lambda p, fn: fn(None))
    rec = core.paused("tinyfish:search")
    assert rec is not None and rec["until"].startswith("2026-12-21T00:05")
    assert "paused until 2026-12-21 00:05Z" in ei.value.attempts[0][2]


def test_tinyfish_below_day_windows_are_t_plus_window_not_hour_aligned(fake_http, monkeypatch):
    monkeypatch.setattr(core, "now_utc", lambda: FIXED_UTC)
    assert core.mark_exhausted("tinyfish:search", "free_allowance_exhausted", 60) == "2026-12-20 10:26Z"
    assert core.mark_exhausted("tinyfish:search", "free_allowance_exhausted", 1800) == "2026-12-20 10:55Z"
    assert core.mark_exhausted("tinyfish:search", "free_allowance_exhausted", 3600) == "2026-12-20 11:05Z"


def test_tinyfish_mark_exhausted_ignores_boolean_window(fake_http, monkeypatch):
    monkeypatch.setattr(core, "now_utc", lambda: FIXED_UTC)
    assert core.mark_exhausted("tinyfish:fetch", "free_allowance_exhausted", True) == "2026-12-21 00:05Z"


def test_tinyfish_boolean_window_seconds_is_ignored(fake_http):
    body = json.dumps({"error": {
        "code": "RATE_LIMIT_EXCEEDED", "message": "Daily free Search limit reached.",
        "details": {"reason": "free_allowance_exhausted", "window_seconds": True}}})
    err = core._status_error(429, core._err_text(body), body)
    assert err.kind == "exhausted" and err.window_seconds is None


def test_tinyfish_minute_limit_429_with_monthly_message_stays_rate(fake_http):
    body = json.dumps({"error": {
        "code": "RATE_LIMIT_EXCEEDED",
        "message": "Your monthly plan allows 30 requests per minute.",
        "details": {"limit": 30, "unit": "requests", "window_seconds": 60}}})
    err = core._status_error(429, core._err_text(body), body)
    assert err.kind == "rate" and err.status == 429
    via_msg = core._status_error(429, body)
    assert via_msg.kind == "rate" and via_msg.status == 429
    assert core._status_error(429, core._err_text(TF_DAILY_429), TF_DAILY_429).kind == "exhausted"


def test_tinyfish_non_free_allowance_exhaustion_pauses_until_0005(fake_http, monkeypatch):
    monkeypatch.setattr(core, "now_utc", lambda: FIXED_UTC)
    reason = "INSUFFICIENT_CREDITS: wallet balance is empty"
    assert core.mark_exhausted("tinyfish:search", reason) == "2026-12-21 00:05Z"
    assert core.mark_exhausted("tinyfish:fetch", reason) == "2026-12-21 00:05Z"


def test_tinyfish_reported_window_still_uses_the_window_pause(fake_http, monkeypatch):
    monkeypatch.setattr(core, "now_utc", lambda: FIXED_UTC)
    assert core.mark_exhausted("tinyfish:fetch", "rate limited", 3600) == "2026-12-20 11:05Z"
    assert core.mark_exhausted("tinyfish:search", "free_allowance_exhausted", 1800) == "2026-12-20 10:55Z"
