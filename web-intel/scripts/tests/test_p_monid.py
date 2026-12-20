"""Offline tests for wscore.p_monid (Monid free `sft` REST client).

Request shapes, the flat `input` form and error mappings are asserted exactly; live verification of the flat input
was one call to /free/reddit/user with {"handle": "spez"}.
"""
import pytest

from wscore import core, p_monid


def test_sft_endpoints_allowlist_has_the_29_free_paths():
    assert isinstance(p_monid.SFT_ENDPOINTS, frozenset)
    assert len(p_monid.SFT_ENDPOINTS) == 29
    assert p_monid.SFT_ENDPOINTS == frozenset({
        "/free/youtube/search", "/free/youtube/video", "/free/youtube/channel",
        "/free/youtube/channel-videos",
        "/free/youtube/comments", "/free/youtube/transcript",
        "/free/reddit/search",
        "/free/reddit/subreddit-posts", "/free/reddit/post", "/free/reddit/comments", "/free/reddit/user",
        "/free/tiktok/search", "/free/tiktok/profile", "/free/tiktok/video", "/free/tiktok/videos",
        "/free/tiktok/comments", "/free/tiktok/transcript",
        "/free/x/search", "/free/x/profile", "/free/x/replies", "/free/x/followers",
        "/free/instagram/profile", "/free/instagram/posts", "/free/instagram/reels",
        "/free/instagram/comments",
        "/free/linkedin/search", "/free/linkedin/enrich",
        "/free/people/enrich", "/free/people/search-by-description",
    })


def test_sft_limits_line_lists_all_people_caps():
    line = p_monid.SFT_LIMITS_LINE
    assert "300/day" in line and "200/day" in line and "50/hour" in line
    for endpoint in ("/free/linkedin/*", "/free/people/enrich", "/free/people/search-by-description"):
        assert endpoint in line
    assert "search-by-description 3/min" in line


def test_new_sft_endpoints_send_max_cost_zero(fake_http):
    for endpoint, body in [
        ("/free/reddit/search", {"query": "deno"}),
        ("/free/instagram/profile", {"handle": "natgeo"}),
        ("/free/instagram/comments", {"post": "https://www.instagram.com/p/DAjfqrnOZ7a/"}),
        ("/free/tiktok/comments", {"video": "https://www.tiktok.com/@nasa/video/7665075736742530317"}),
        ("/free/youtube/channel", {"channel": "@mkbhd"}),
        ("/free/people/search-by-description", {"description": "engineers in Berlin", "limit": 10}),
    ]:
        fake_http.add("POST", "api.monid.ai/v1/run", {
            "runId": "r-" + endpoint.rsplit("/", 1)[-1], "status": "COMPLETED",
            "providerResponse": {"httpStatus": 200}, "output": []})
        assert p_monid.run_sft(endpoint, body) == []
        sent = fake_http.calls[-1]["body"]
        assert sent["provider"] == "sft" and sent["maxCost"] == 0
        assert sent["endpoint"] == endpoint and sent["input"] == body


def test_allowlist_refusal_makes_no_request(fake_http):
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/paid/exa/search", {"query": "x"})
    assert e.value.kind == "unsupported"
    assert "not a free sft endpoint" in e.value.msg
    assert fake_http.calls == []


def test_request_body_is_flat_sft_with_max_cost_zero(fake_http):
    fake_http.add("POST", "api.monid.ai/v1/run", {
        "runId": "01RUN", "status": "COMPLETED", "providerResponse": {"httpStatus": 200},
        "output": {"handle": "spez", "displayName": "spez"}})
    out = p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    call = fake_http.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.monid.ai/v1/run"
    assert call["headers"]["Authorization"] == "Bearer test-key"
    assert call["body"] == {"provider": "sft", "endpoint": "/free/reddit/user",
                            "input": {"handle": "spez"}, "maxCost": 0}
    assert call["timeout"] == 90
    assert out == {"handle": "spez", "displayName": "spez"}


def test_body_none_sends_empty_flat_input(fake_http):
    fake_http.add("POST", "api.monid.ai/v1/run", {
        "runId": "r0", "status": "COMPLETED", "providerResponse": {"httpStatus": 200}, "output": []})
    assert p_monid.run_sft("/free/x/search", None, timeout=12) == []
    call = fake_http.calls[0]
    assert call["body"] == {"provider": "sft", "endpoint": "/free/x/search", "input": {}, "maxCost": 0}
    assert call["timeout"] == 12


def test_202_polls_until_terminal_and_returns_output(fake_http, monkeypatch):
    monkeypatch.setattr(core.time, "sleep", lambda _s: None)
    fake_http.add("POST", "api.monid.ai/v1/run", {"runId": "01RUN202", "status": "RUNNING"})
    fake_http.add("GET", "api.monid.ai/v1/runs/01RUN202",
                  {"runId": "01RUN202", "status": "RUNNING"}, once=True)
    fake_http.add("GET", "api.monid.ai/v1/runs/01RUN202", {
        "runId": "01RUN202", "status": "COMPLETED", "providerResponse": {"httpStatus": 200},
        "output": {"results": [{"id": 1}]}})
    out = p_monid.run_sft("/free/youtube/search", {"query": "cats"})
    assert out == {"results": [{"id": 1}]}
    assert [c["method"] for c in fake_http.calls] == ["POST", "GET", "GET"]
    assert fake_http.calls[1]["url"] == "https://api.monid.ai/v1/runs/01RUN202"
    assert fake_http.calls[1]["headers"]["Authorization"] == "Bearer test-key"


def test_202_with_bad_run_id_is_refused_before_get(fake_http):
    fake_http.add("POST", "api.monid.ai/v1/run", {"runId": "../other", "status": "RUNNING"})
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/youtube/search", {"query": "cats"})
    assert e.value.kind == "unsupported"
    assert len(fake_http.calls) == 1


@pytest.mark.parametrize("exc, kind, needle", [
    (core.ProviderError("http", "HTTP 400: handle is required", 400), "unsupported", "handle is required"),
    (core.ProviderError("auth", "UNAUTHENTICATED", 401), "auth", "UNAUTHENTICATED"),
    (core.ProviderError("forbidden", "missing scope", 403), "forbidden", "missing scope"),
    (core.ProviderError("http", "HTTP 404: no match", 404), "empty", "no match"),
    (core.ProviderError("timeout", "HTTP 408: timed out", 408), "timeout", "timed out"),
    (core.ProviderError("exhausted", "wallet balance too low", 402), "exhausted", "wallet"),
    (core.ProviderError("http", "HTTP 410: ENDPOINT_RETIRED", 410), "unsupported", "ENDPOINT_RETIRED"),
    (core.ProviderError("rate", "daily limit reached", 429), "exhausted", "daily"),
    (core.ProviderError("rate", "per-day cap reached", 429), "exhausted", "per-day"),
    (core.ProviderError("rate", "FREE_LOOKUPS_USED", 429), "exhausted", "FREE_LOOKUPS_USED"),
    (core.ProviderError("rate", "RATE_LIMITED (Retry-After: 30)", 429), "rate", "Retry-After: 30"),
    (core.ProviderError("http", "HTTP 500: INTERNAL_ERROR", 500), "http", "INTERNAL_ERROR"),
    (core.ProviderError("http", "HTTP 502: provider 402", 502), "http", "provider 402"),
])
def test_http_error_mapping(fake_http, exc, kind, needle):
    fake_http.add("POST", "api.monid.ai/v1/run", exc)
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == kind
    assert needle in e.value.msg


def test_network_error_passes_through(fake_http):
    fake_http.add("POST", "api.monid.ai/v1/run", core.ProviderError("network", "connection reset"))
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == "network"
    assert "connection reset" in e.value.msg


def test_client_timeout_without_status_passes_through(fake_http):
    fake_http.add("POST", "api.monid.ai/v1/run", core.ProviderError("timeout", "no response within 90s"))
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == "timeout"
    assert "no response" in e.value.msg


@pytest.mark.parametrize("http_status, error_body, kind, needle", [
    (400, {"code": 400, "message": "bad handle field", "errorCode": "VALIDATION_FAILED"},
     "unsupported", "bad handle field"),
    (404, {"code": 404, "message": "no match for handle"}, "empty", "no match"),
    (429, {"code": 429, "message": "Daily limit reached"}, "exhausted", "Daily limit"),
    (429, {"code": 429, "message": "all used", "errorCode": "FREE_LOOKUPS_USED"},
     "exhausted", "FREE_LOOKUPS_USED"),
    (429, {"code": 429, "message": "slow down"}, "rate", "slow down"),
    (500, {"code": 500, "message": "upstream exploded"}, "http", "upstream exploded"),
])
def test_provider_response_status_in_completed_run(fake_http, http_status, error_body, kind, needle):
    fake_http.add("POST", "api.monid.ai/v1/run", {
        "runId": "r", "status": "COMPLETED",
        "providerResponse": {"httpStatus": http_status, "error": error_body}, "output": None})
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == kind
    assert needle in e.value.msg


def test_provider_response_http_402_is_exhausted(fake_http):
    fake_http.add("POST", "api.monid.ai/v1/run", {
        "runId": "r", "status": "COMPLETED",
        "providerResponse": {"httpStatus": 402, "error": {"message": "vendor balance"}}})
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == "exhausted"


@pytest.mark.parametrize("run_status, kind, needle", [
    ("BLOCKED", "exhausted", "workspace budget"),
    ("TIMED_OUT", "timeout", "timed out"),
    ("FAILED", "http", "FAILED"),
    ("STOPPED", "http", "STOPPED"),
    ("CANCELLED", "http", "CANCELLED"),
])
def test_run_status_mapping(fake_http, run_status, kind, needle):
    fake_http.add("POST", "api.monid.ai/v1/run", {
        "runId": "r", "status": run_status, "reason": "workspace budget" if run_status == "BLOCKED" else "timed out"})
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == kind
    assert needle in e.value.msg


def test_poll_terminal_provider_error_is_mapped(fake_http, monkeypatch):
    monkeypatch.setattr(core.time, "sleep", lambda _s: None)
    fake_http.add("POST", "api.monid.ai/v1/run", {"runId": "rP", "status": "RUNNING"})
    fake_http.add("GET", "api.monid.ai/v1/runs/rP", {
        "runId": "rP", "status": "COMPLETED",
        "providerResponse": {"httpStatus": 404, "error": {"message": "no match"}}})
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == "empty"


def test_poll_http_error_is_mapped(fake_http, monkeypatch):
    monkeypatch.setattr(core.time, "sleep", lambda _s: None)
    fake_http.add("POST", "api.monid.ai/v1/run", {"runId": "rP2", "status": "RUNNING"})
    fake_http.add("GET", "api.monid.ai/v1/runs/rP2",
                  core.ProviderError("http", "HTTP 401: UNAUTHENTICATED", 401))
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == "auth"


def test_pause_scope_values():
    assert core.pause_scope("monid", "people") == "monid:people"
    assert core.pause_scope("monid", "social") == "monid:social"
    assert core.pause_scope("monid", "company") == "monid"
    assert core.pause_scope("monid", "search") == "monid"
    assert core.pause_scope("exa", "people") == "exa"


def test_monid_pause_is_family_scoped(fake_http):
    assert core.unavailable_reason("monid", "social") is None
    core.mark_exhausted("monid:social", "daily cap")
    assert core.is_paused("monid", "social")
    assert not core.is_paused("monid", "people")
    assert core.unavailable_reason("monid", "people") is None
    assert core.unavailable_reason("monid", "social")[0] == "exhausted"


def test_usage_reads_balance_and_usage(fake_http):
    fake_http.add("GET", "api.monid.ai/v1/wallet/balance", {
        "balance": {"value": 12.5, "currency": "USD"}, "held": {"value": 1.0, "currency": "USD"},
        "topup": {}})
    fake_http.add("GET", "api.monid.ai/v1/usage", {
        "range": "month", "totals": {"runs": 7, "cost": 0},
        "providers": [{"provider": "sft", "runs": 5, "cost": 0}, {"provider": "exa", "runs": 2, "cost": 0.1}]})
    lines = p_monid.usage()
    assert fake_http.calls[0]["url"] == "https://api.monid.ai/v1/wallet/balance"
    assert fake_http.calls[1]["url"] == "https://api.monid.ai/v1/usage"
    assert fake_http.calls[1]["params"] == {"range": "month", "top": "50"}
    assert any("monid balance: $12.50 USD" in x and "held $1.00 USD" in x for x in lines)
    assert any("monid usage (month): 7 runs, $0.00" in x for x in lines)
    assert any("monid sft usage: 5 runs, $0.00" in x for x in lines)
    assert "300/day" in lines[-1]


def test_usage_never_raises_on_errors(fake_http):
    fake_http.add("GET", "api.monid.ai/v1/wallet/balance", core.ProviderError("network", "down"))
    fake_http.add("GET", "api.monid.ai/v1/usage", core.ProviderError("network", "down"))
    lines = p_monid.usage()
    assert any("balance unavailable" in x for x in lines)
    assert any("usage unavailable" in x for x in lines)
    assert "300/day" in lines[-1]


def test_usage_without_key_returns_empty(fake_http, monkeypatch):
    monkeypatch.delitem(core.ENV, "MONID_API_KEY", raising=False)
    monkeypatch.delenv("MONID_API_KEY", raising=False)
    assert p_monid.usage() == []
    assert fake_http.calls == []


def test_dry_run_prints_request_without_network(monkeypatch, capsys):
    monkeypatch.setitem(core.ENV, "MONID_API_KEY", "sk-test-dry-run-key")
    monkeypatch.setitem(core.ENV, "WS_DRY_RUN", "1")
    with pytest.raises(core.DryRun):
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    out = capsys.readouterr().out
    assert "# DRY-RUN POST https://api.monid.ai/v1/run" in out
    assert '"provider": "sft"' in out
    assert '"maxCost": 0' in out
    assert "<redacted>" in out
