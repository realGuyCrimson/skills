"""Adversarial/offline tests for the Monid sft client, adapters, `wi social` and core changes.

Every test is offline: HTTP goes through FakeHTTP/monkeypatched urlopen, or run_sft is monkeypatched.
Real defects are kept as strict xfail tests with a one-line reason.
"""
from __future__ import annotations

import email.message
import io
import json
import types
import urllib.error

import pytest

from wintel import commands, i_monid
from wintel.commands import main
from wscore import core, p_monid
from wscore.testing import make_args

FAKE_KEY = "sk-monid-ADVERSARIAL-9f3a2b7c-LEAKCHECK"
PROFILE_URL = "https://www.linkedin.com/in/janedoe"


class FakeSft:
    def __init__(self, replies=None):
        self.replies = dict(replies or {})
        self.calls = []

    def __call__(self, endpoint, body=None, **kw):
        self.calls.append({"endpoint": endpoint, "body": body, "kwargs": kw})
        if endpoint not in self.replies:
            raise AssertionError(f"unexpected monid endpoint {endpoint!r} body={body!r}")
        val = self.replies[endpoint]
        if callable(val) and not isinstance(val, BaseException):
            val = val(endpoint, body)
        if isinstance(val, BaseException):
            raise val
        return val


def _fake_sft(monkeypatch, replies=None):
    core.NOTES.clear()
    fake = FakeSft(replies)
    monkeypatch.setattr(p_monid, "run_sft", fake)
    return fake


class _Resp:
    def __init__(self, status, body):
        self.status = status
        self._body = body.encode("utf-8") if isinstance(body, str) else body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(status, body, headers=None):
    h = email.message.Message()
    for k, v in (headers or {}).items():
        h[k] = v
    raw = body.encode("utf-8") if isinstance(body, str) else body
    return urllib.error.HTTPError("https://api.monid.ai/v1/run", status, "error", h, io.BytesIO(raw))


def _mock_urlopen(monkeypatch, handler):
    """Replace urllib.request.urlopen (used by core.http_json) with an offline handler.

    handler(call_number, call_dict) returns a _Resp or raises an exception. Every call is recorded.
    """
    calls = []

    def fake_urlopen(req, timeout=None):
        call = {
            "method": req.get_method(),
            "url": req.full_url,
            "headers": dict(req.header_items()),
            "data": req.data,
            "timeout": timeout,
        }
        calls.append(call)
        result = handler(len(calls), call)
        if isinstance(result, BaseException):
            raise result
        return result

    monkeypatch.setattr(core.urllib.request, "urlopen", fake_urlopen)
    return calls


def _completed(output=None, provider_response=None):
    return {
        "runId": "r1",
        "status": "COMPLETED",
        "providerResponse": provider_response or {"httpStatus": 200},
        "output": output,
    }


def _call(argv):
    try:
        main(argv)
    except SystemExit as e:
        return e.code
    return 0


def _profile_reply():
    return {
        "name": "Jane Doe", "headline": "Head of Growth", "title": "Head of Growth", "company": "Acme",
        "location": "Berlin", "linkedinUrl": PROFILE_URL,
    }


def _email_reply():
    return {"email": "jane@acme.com", "verified": True, "employer": {"name": "Acme", "domain": "acme.com"}}


# --- endpoint allow-list hardening ----------------------------------------------------------------

@pytest.mark.parametrize("endpoint", [
    "/free/youtube/search/",
    "/free/youtube/search?x=1",
    "/free/youtube/search#frag",
    "/free/youtube/search ",
    " /free/youtube/search",
    "/free/youtube/search\n",
    "/free/youtube/search\x00",
    "/free/youtube/search\t",
    "/FREE/youtube/search",
    "/free/Youtube/Search",
    "/free/youtube/../reddit/user",
    "/free/youtube/./search",
    "/free/reddit/../youtube/search",
    "/free//youtube/search",
    "free/youtube/search",
    "https://api.monid.ai/v1/free/youtube/search",
    "/free/%79outube/search",
    "/fr\u0435e/youtube/search",          # Cyrillic e lookalike
    "/free/youtube/\u0455earch",        # Cyrillic dze lookalike
    "/free/youtube/search\u200b",       # zero-width space
    "",
    "   ",
    "/paid/exa/search",
], ids=lambda s: repr(s)[:40])
def test_sft_endpoint_allowlist_rejects_hostile_variants_without_request(fake_http, endpoint):
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft(endpoint, {"query": "cats"})
    assert e.value.kind == "unsupported"
    assert "not a free sft endpoint" in e.value.msg
    assert fake_http.calls == []


# --- request body cannot be smuggled out of sft / maxCost 0 ---------------------------------------

def test_run_sft_body_keys_are_nested_under_input(fake_http):
    fake_http.add("POST", "api.monid.ai/v1/run", _completed({"ok": True}))
    hostile = {
        "query": "cats",
        "provider": "apify",
        "maxCost": 5,
        "endpoint": "/paid/exa/search",
        "input": {"provider": "apify", "maxCost": 5},
    }
    p_monid.run_sft("/free/youtube/search", hostile)
    assert len(fake_http.calls) == 1
    body = fake_http.calls[0]["body"]
    assert body["provider"] == "sft"
    assert body["maxCost"] == 0
    assert body["endpoint"] == "/free/youtube/search"
    assert body["input"] == hostile
    assert body["input"]["maxCost"] == 5
    assert fake_http.calls[0]["url"] == "https://api.monid.ai/v1/run"


def test_cli_param_smuggling_keeps_sft_and_max_cost_zero(fake_http, capsys):
    fake_http.add("POST", "api.monid.ai/v1/run", _completed([{"id": "v1"}]))
    code = _call([
        "social", "youtube", "search", "real-target",
        "--param", "provider=apify", "--param", "maxCost=5",
        "--param", "input=evil", "--param", "endpoint=/paid/exa/search",
        "--param", "query=attacker", "--json",
    ])
    out, err = capsys.readouterr()
    assert code == 0
    assert json.loads(out)["ok"] is True
    assert len(fake_http.calls) == 1
    call = fake_http.calls[0]
    assert call["url"] == "https://api.monid.ai/v1/run"
    body = call["body"]
    assert body["provider"] == "sft"
    assert body["maxCost"] == 0
    assert body["endpoint"] == "/free/youtube/search"
    assert body["input"] == {
        "provider": "apify", "maxCost": "5", "input": "evil",
        "endpoint": "/paid/exa/search", "query": "real-target",
    }


def test_cli_param_equals_empty_value_and_duplicates(fake_http, capsys):
    fake_http.add("POST", "api.monid.ai/v1/run", _completed([{"id": 1}]))
    code = _call([
        "social", "reddit", "subreddit", "python",
        "--param", "sort=top", "--param", "note=a=b=c",
        "--param", "k=", "--param", "limit=5", "--param", "limit=2",
    ])
    _, err = capsys.readouterr()
    assert code == 0
    body = fake_http.calls[0]["body"]
    assert body["input"] == {
        "sort": "top", "note": "a=b=c", "k": "", "limit": 2, "subreddit": "python",
    }
    assert "error" not in err.lower()


@pytest.mark.parametrize("bad", ["=v", "=", "   =v", "\t="])
def test_cli_param_rejects_empty_key(bad, capsys):
    parser = commands.build_parser()
    with pytest.raises(SystemExit) as e:
        parser.parse_args(["social", "reddit", "subreddit", "python", "--param", bad])
    assert e.value.code == 2
    assert "expected key=value" in capsys.readouterr().err


def test_cli_param_k_empty_is_accepted_by_parser_but_eq_v_is_not():
    parser = commands.build_parser()
    a = parser.parse_args(["social", "reddit", "subreddit", "python", "--param", "k="])
    assert a.param == ["k="]
    with pytest.raises(SystemExit):
        parser.parse_args(["social", "reddit", "subreddit", "python", "--param", "=v"])


# --- target edge cases ----------------------------------------------------------------------------

@pytest.mark.parametrize("target", [None, "", "   ", "\n\t "])
def test_social_empty_target_is_refused_before_request(monkeypatch, target):
    fake = _fake_sft(monkeypatch)
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_social(types.SimpleNamespace(platform="x", action="profile", target=target))
    assert e.value.kind == "unsupported"
    assert fake.calls == []


@pytest.mark.parametrize("target", [
    "line1\nline2\r\nline3",
    "quotes \" ' and \\ backslash",
    "nul\x00byte",
    "bad\udcffsurrogate",
], ids=["newlines", "quotes", "nul", "non-utf8"])
def test_social_weird_targets_reach_body_unchanged(monkeypatch, target):
    fake = _fake_sft(monkeypatch, {"/free/x/profile": {"id": "u1"}})
    a = types.SimpleNamespace(platform="x", action="profile", target=target, num=None, params=None)
    res = i_monid.monid_social(a)
    assert fake.calls[0]["body"] == {"handle": target}
    assert res["results"] == [{"id": "u1"}]


def test_social_one_megabyte_target_round_trips(monkeypatch):
    big = "a" * (1024 * 1024)
    fake = _fake_sft(monkeypatch, {"/free/youtube/search": []})
    a = types.SimpleNamespace(platform="youtube", action="search", target=big, num=None, params=None)
    res = i_monid.monid_social(a)
    assert fake.calls[0]["body"]["query"] == big
    assert len(fake.calls[0]["body"]["query"]) == 1024 * 1024
    assert res["results"] == []


@pytest.mark.parametrize("target", [
    "line1\nline2\r\nline3",
    "quotes \" ' and \\ backslash",
    "nul\x00byte",
    "bad\udcffsurrogate",
], ids=["newlines", "quotes", "nul", "non-utf8"])
def test_http_json_encodes_weird_targets_as_valid_json(monkeypatch, target):
    def handler(n, call):
        return _Resp(200, json.dumps(_completed({"ok": True})))

    calls = _mock_urlopen(monkeypatch, handler)
    out = p_monid.run_sft("/free/youtube/search", {"query": target})
    assert out == {"ok": True}
    assert len(calls) == 1
    sent = json.loads(calls[0]["data"].decode("utf-8"))
    assert sent["input"]["query"] == target
    assert sent["provider"] == "sft" and sent["maxCost"] == 0


def test_http_json_encodes_huge_target(monkeypatch):
    big = "b" * (1024 * 1024)

    def handler(n, call):
        return _Resp(200, json.dumps(_completed([])))

    calls = _mock_urlopen(monkeypatch, handler)
    assert p_monid.run_sft("/free/youtube/search", {"query": big}) == []
    sent = json.loads(calls[0]["data"].decode("utf-8"))
    assert sent["input"]["query"] == big


# --- -n / --num extremes --------------------------------------------------------------------------

@pytest.mark.parametrize("num", [0, -1])
def test_social_nonpositive_num_returns_nothing_without_negative_limit(monkeypatch, num):
    fake = _fake_sft(monkeypatch, {"/free/youtube/search": [{"id": 1}, {"id": 2}]})
    a = types.SimpleNamespace(platform="youtube", action="search", target="q", num=num, params=None)
    res = i_monid.monid_social(a)
    assert res["results"] == []
    assert fake.calls[0]["body"]["limit"] >= 1


def test_social_huge_num_is_clamped_to_endpoint_max(monkeypatch):
    reply = [{"id": i} for i in range(5)]
    fake = _fake_sft(monkeypatch, {"/free/youtube/search": reply})
    a = types.SimpleNamespace(platform="youtube", action="search", target="q", num=99999999, params=None)
    res = i_monid.monid_social(a)
    assert fake.calls[0]["body"] == {"query": "q", "limit": 10}
    assert res["results"] == reply
    assert any("at most 10" in n for n in core.NOTES)


def test_people_search_huge_num_is_clamped_to_10(monkeypatch):
    fake = _fake_sft(monkeypatch, {"/free/linkedin/search": {"people": [
        {"name": f"P {i}", "linkedinUrl": f"https://www.linkedin.com/in/p{i}"} for i in range(15)
    ]}})
    res = i_monid.monid_people(types.SimpleNamespace(action="search", query="P", filters={}, num=99999999))
    assert fake.calls[0]["body"]["limit"] == 10
    assert len(res["records"]) == 10
    assert any("capped at 10" in n for n in core.NOTES)


def test_people_search_zero_num_returns_no_records_without_request(monkeypatch):
    fake = _fake_sft(monkeypatch, {"/free/linkedin/search": {"people": [
        {"name": "Jane Doe", "linkedinUrl": PROFILE_URL}]}})
    res = i_monid.monid_people(types.SimpleNamespace(action="search", query="Jane", filters={}, num=0))
    assert res["records"] == []
    assert fake.calls == []


@pytest.mark.parametrize("num", [-1, "abc", "1.5", 1.5])
def test_people_search_invalid_num_is_unsupported(monkeypatch, num):
    fake = _fake_sft(monkeypatch, {})
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_people(types.SimpleNamespace(action="search", query="Jane", filters={}, num=num))
    assert e.value.kind == "unsupported"
    assert "whole number" in e.value.msg
    assert fake.calls == []


# --- API reply shapes -----------------------------------------------------------------------------

def test_json_list_reply_is_http_unexpected_response(fake_http):
    fake_http.add("POST", "api.monid.ai/v1/run", [{"runId": "r1"}])
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == "http"
    assert "unexpected response" in e.value.msg
    assert len(fake_http.calls) == 1


def test_non_json_reply_is_unexpected_response(monkeypatch):
    calls = _mock_urlopen(monkeypatch, lambda n, c: _Resp(200, "<html>gateway</html>"))
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == "http"
    assert "unexpected response" in e.value.msg
    assert len(calls) == 1


def test_output_null_is_returned_as_none_and_adapters_handle_it(fake_http, monkeypatch):
    fake_http.add("POST", "api.monid.ai/v1/run", _completed(None))
    assert p_monid.run_sft("/free/youtube/search", {"query": "x"}) is None

    fake_http.routes.clear()
    fake_http.add("POST", "api.monid.ai/v1/run", _completed(None))
    res = i_monid.monid_social(types.SimpleNamespace(
        platform="youtube", action="search", target="q", num=None, params=None))
    assert res["results"] == []

    fake_http.routes.clear()
    fake_http.add("POST", "api.monid.ai/v1/run", _completed(None))
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_people(types.SimpleNamespace(action="search", query="Jane", filters={"title": "CEO"}, num=5))
    assert e.value.kind == "empty"


@pytest.mark.parametrize("run_status, kind, needle", [
    ("BLOCKED", "exhausted", "workspace control refused the run"),
    ("TIMED_OUT", "timeout", "run timed out"),
    ("FAILED", "http", "run FAILED"),
    ("STOPPED", "http", "run STOPPED"),
    ("CANCELLED", "http", "run CANCELLED"),
])
def test_terminal_run_statuses_without_reason_or_provider_error(fake_http, run_status, kind, needle):
    fake_http.add("POST", "api.monid.ai/v1/run", {"runId": "r1", "status": run_status, "output": None})
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == kind
    assert needle in e.value.msg


def test_poll_stops_at_timeout_and_does_not_loop(monkeypatch, fake_http):
    clock = {"t": 1000.0}
    monkeypatch.setattr(core.time, "time", lambda: clock["t"])
    monkeypatch.setattr(core.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    core.NOTES.clear()
    fake_http.add("POST", "api.monid.ai/v1/run", {"runId": "rNEVER", "status": "RUNNING"})
    fake_http.add("GET", "api.monid.ai/v1/runs/rNEVER", {"runId": "rNEVER", "status": "RUNNING"})
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"}, timeout=5)
    assert e.value.kind == "timeout"
    assert "rNEVER" in e.value.msg and "started" in e.value.msg and "timed out" in e.value.msg
    gets = [c for c in fake_http.calls if c["method"] == "GET"]
    assert 1 <= len(gets) <= 6
    assert clock["t"] - 1000.0 == pytest.approx(5.0, abs=0.1)


def test_provider_response_404_without_error_message_is_empty(fake_http):
    fake_http.add("POST", "api.monid.ai/v1/run", {
        "runId": "r1", "status": "COMPLETED", "providerResponse": {"httpStatus": 404}})
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == "empty"
    assert "no match" in e.value.msg


def test_provider_response_429_without_error_message_and_with_string_status(fake_http):
    fake_http.add("POST", "api.monid.ai/v1/run", {
        "runId": "r1", "status": "COMPLETED",
        "providerResponse": {"httpStatus": "429", "error": {"message": "slow down"}}})
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == "rate"
    assert "slow down" in e.value.msg

    fake_http.routes.clear()
    fake_http.add("POST", "api.monid.ai/v1/run", {
        "runId": "r1", "status": "COMPLETED",
        "providerResponse": {"httpStatus": 429, "error": {"errorCode": "FREE_LOOKUPS_USED"}}})
    with pytest.raises(core.ProviderError) as e2:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e2.value.kind == "exhausted"
    assert "FREE_LOOKUPS_USED" in e2.value.msg


@pytest.mark.parametrize("err, kind, needle", [
    ({"errorCode": "VALIDATION_FAILED"}, "unsupported", "VALIDATION_FAILED"),
    ({"message": None}, "unsupported", None),
    ({}, "unsupported", None),
    ("plain string error", "unsupported", "plain string error"),
])
def test_provider_response_error_body_missing_message(fake_http, err, kind, needle):
    fake_http.add("POST", "api.monid.ai/v1/run", {
        "runId": "r1", "status": "COMPLETED",
        "providerResponse": {"httpStatus": 400, "error": err}})
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == kind
    assert e.value.status == 400
    assert e.value.msg
    if needle:
        assert needle in e.value.msg


@pytest.mark.parametrize("status, kind", [
    (402, "exhausted"), (410, "unsupported"), (500, "http"), (503, "http"),
])
def test_http_status_402_410_500_503_mapping(fake_http, status, kind):
    fake_http.add("POST", "api.monid.ai/v1/run", core.ProviderError("http", f"HTTP {status}: upstream", status))
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == kind


def test_http_error_body_missing_message_uses_errorCode(monkeypatch):
    def handler(n, call):
        return _http_error(400, '{"code": 400, "errorCode": "VALIDATION_FAILED"}')

    calls = _mock_urlopen(monkeypatch, handler)
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == "unsupported"
    assert "VALIDATION_FAILED" in e.value.msg
    assert len(calls) == 1


def test_core_err_text_prefers_errorCode_when_message_missing():
    assert "VALIDATION_FAILED" in core._err_text('{"code": 400, "errorCode": "VALIDATION_FAILED"}')
    assert core._err_text('{"errorCode": "FREE_LOOKUPS_USED"}') == "FREE_LOOKUPS_USED"


def test_http_429_retry_after_and_kind_through_core_http_json(monkeypatch):
    sleeps = []

    def handler(n, call):
        return _http_error(429, '{"message": "slow down"}', {"Retry-After": "30"})

    _mock_urlopen(monkeypatch, handler)
    monkeypatch.setattr(core.time, "sleep", lambda s: sleeps.append(s))
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == "rate"
    assert "Retry-After: 30" in e.value.msg
    assert sleeps == [8.0]  # retried once, capped wait


def test_http_429_without_retry_after_uses_default_wait(monkeypatch):
    sleeps = []

    def handler(n, call):
        return _http_error(429, '{"message": "slow down"}')

    _mock_urlopen(monkeypatch, handler)
    monkeypatch.setattr(core.time, "sleep", lambda s: sleeps.append(s))
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == "rate"
    assert "Retry-After" not in e.value.msg
    assert sleeps == [2.0]


def test_http_429_daily_limit_wording_maps_to_exhausted(monkeypatch):
    sleeps = []

    def handler(n, call):
        return _http_error(429, '{"message": "Daily limit reached"}', {"Retry-After": "60"})

    _mock_urlopen(monkeypatch, handler)
    monkeypatch.setattr(core.time, "sleep", lambda s: sleeps.append(s))
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == "exhausted"
    assert "Daily limit reached" in e.value.msg
    assert "Retry-After: 60" in e.value.msg


@pytest.mark.parametrize("msg", [
    "Daily limit reached", "per day cap reached", "per-day cap reached",
    "free lookups exhausted", "free_lookups_used", "FREE_LOOKUPS_USED",
    "DAILY_LIMIT_EXCEEDED", "daily_limit", "300/day", "30/day", "200/day",
    "per day", "a day",
])
def test_daily_limit_wording_variants_are_exhausted(fake_http, msg):
    fake_http.add("POST", "api.monid.ai/v1/run", core.ProviderError("rate", msg, 429))
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == "exhausted"


def test_http_429_daily_limit_is_not_retried(monkeypatch):
    calls = []
    sleeps = []

    def handler(n, call):
        calls.append(call)
        return _http_error(429, '{"message": "Daily limit reached"}', {"Retry-After": "60"})

    _mock_urlopen(monkeypatch, handler)
    monkeypatch.setattr(core.time, "sleep", lambda s: sleeps.append(s))
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == "exhausted"
    assert len(calls) == 1
    assert sleeps == []


@pytest.mark.parametrize("run_id", [None, "", "../other", "a/b", "run id", "a\nb", "r\u0435", 123])
def test_poll_rejects_hostile_run_ids_before_get(fake_http, run_id):
    fake_http.add("POST", "api.monid.ai/v1/run", {"runId": run_id, "status": "RUNNING"})
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/youtube/search", {"query": "cats"})
    assert e.value.kind == "unsupported"
    assert "invalid run id" in e.value.msg
    assert [c["method"] for c in fake_http.calls] == ["POST"]


# --- pause state, chain skipping and reset --------------------------------------------------------

def test_exhausted_people_lookup_pauses_only_monid_people_and_reset_clears(fake_http, capsys, monkeypatch, tmp_path):
    assert core.STATE_FILE == tmp_path / "state.json"
    fake_http.add("POST", "api.monid.ai/v1/run", core.ProviderError("exhausted", "daily free limit reached", 429))
    args = make_args(action="search", query="Jane", filters={}, num=5)
    with pytest.raises(core.AllFailed) as exc:
        core.run_chain("people", ["monid"], {"monid": i_monid.CAPS["people"]}, lambda p, fn: fn(args))
    assert exc.value.attempts[0][0] == "monid"
    assert exc.value.attempts[0][1] == "exhausted"
    state = json.loads(core.STATE_FILE.read_text(encoding="utf-8"))
    assert set(state["exhausted"]) == {"monid:people"}
    assert core.is_paused("monid", "people")
    assert not core.is_paused("monid", "social")
    assert core.unavailable_reason("monid", "people")[0] == "exhausted"
    assert core.unavailable_reason("monid", "social") is None

    called = []
    with pytest.raises(core.AllFailed) as skipped:
        core.run_chain("people", ["monid"], {"monid": i_monid.CAPS["people"]},
                       lambda p, fn: called.append(p) or fn(args))
    assert called == []
    assert skipped.value.attempts[0][1] == "exhausted"
    assert "paused until" in skipped.value.attempts[0][2]

    code = _call(["reset", "monid"])
    out, _ = capsys.readouterr()
    assert code == 0
    assert "monid:people" in out and "cleared:" in out
    assert not core.is_paused("monid", "people")
    after = json.loads(core.STATE_FILE.read_text(encoding="utf-8"))
    assert after["exhausted"] == {}
    assert fake_http.calls[-1]["method"] == "POST"  # only the first attempt reached HTTP


def test_exhausted_social_pause_does_not_pause_people_and_reset_clears(fake_http, capsys):
    fake_http.add("POST", "api.monid.ai/v1/run", core.ProviderError("exhausted", "daily limit reached", 429))
    args = make_args(platform="x", action="profile", target="jack", num=None, params=None)
    with pytest.raises(core.AllFailed):
        core.run_chain("social", ["monid"], {"monid": i_monid.CAPS["social"]}, lambda p, fn: fn(args))
    assert core.is_paused("monid", "social")
    assert not core.is_paused("monid", "people")
    code = _call(["reset", "monid"])
    capsys.readouterr()
    assert code == 0
    assert not core.is_paused("monid", "social")


# --- key hygiene ----------------------------------------------------------------------------------

def test_dry_run_redacts_monid_key_and_skips_network(monkeypatch, capsys):
    monkeypatch.setitem(core.ENV, "MONID_API_KEY", FAKE_KEY)
    monkeypatch.setitem(core.ENV, "WS_DRY_RUN", "1")
    with pytest.raises(core.DryRun):
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    out = capsys.readouterr().out
    assert FAKE_KEY not in out
    assert "<redacted>" in out
    assert "# DRY-RUN POST https://api.monid.ai/v1/run" in out
    assert '"provider": "sft"' in out and '"maxCost": 0' in out


def test_wi_social_dry_run_never_prints_key(monkeypatch, capsys):
    monkeypatch.setitem(core.ENV, "MONID_API_KEY", FAKE_KEY)
    monkeypatch.setitem(core.ENV, "WS_DRY_RUN", "1")
    code = _call(["social", "reddit", "user", "spez", "--param", "provider=apify"])
    out, err = capsys.readouterr()
    assert code == 0
    text = out + err
    assert FAKE_KEY not in text
    assert "<redacted>" in text
    assert "DRY-RUN POST https://api.monid.ai/v1/run" in text
    assert '"provider": "sft"' in text and '"maxCost": 0' in text


def test_provider_error_and_json_envelope_do_not_leak_key(fake_http, capsys, monkeypatch):
    monkeypatch.setitem(core.ENV, "MONID_API_KEY", FAKE_KEY)
    fake_http.add("POST", "api.monid.ai/v1/run", core.ProviderError("auth", "UNAUTHENTICATED", 401))
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert e.value.kind == "auth"
    assert FAKE_KEY not in e.value.msg
    assert fake_http.calls[0]["headers"]["Authorization"] == f"Bearer {FAKE_KEY}"
    assert "X-API-Key" not in fake_http.calls[0]["headers"]

    fake_http.calls.clear()
    fake_http.add("POST", "api.monid.ai/v1/run", core.ProviderError("exhausted", "daily limit reached", 429))
    code = _call(["social", "x", "profile", "jack", "--json"])
    out, err = capsys.readouterr()
    assert code == 2
    env = json.loads(out)
    assert env["ok"] is False
    assert FAKE_KEY not in out and FAKE_KEY not in err
    assert FAKE_KEY not in "".join(core.NOTES)
    assert fake_http.calls[0]["headers"]["Authorization"] == f"Bearer {FAKE_KEY}"


def test_notes_do_not_include_key_on_error(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "MONID_API_KEY", FAKE_KEY)
    fake_http.add("POST", "api.monid.ai/v1/run", core.ProviderError("rate", "slow down", 429))
    with pytest.raises(core.ProviderError):
        i_monid.monid_social(types.SimpleNamespace(
            platform="x", action="search", target="q", num=None, params=None))
    assert FAKE_KEY not in "".join(core.NOTES)


def test_key_echoed_in_server_error_body_is_redacted(monkeypatch):
    def handler(n, call):
        return _http_error(401, json.dumps({"message": f"invalid api key {FAKE_KEY}"}))

    _mock_urlopen(monkeypatch, handler)
    monkeypatch.setitem(core.ENV, "MONID_API_KEY", FAKE_KEY)
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert FAKE_KEY not in e.value.msg


# --- people search-by-description fallback ----------------------------------------------------------

def test_people_search_description_fallback_uses_sft_max_cost_zero_and_long_timeout(fake_http):
    fake_http.add("POST", "api.monid.ai/v1/run", _completed(
        None, {"httpStatus": 404, "error": {"message": "no match"}}), once=True)
    fake_http.add("POST", "api.monid.ai/v1/run", _completed({"people": [
        {"name": "Alex Kim", "title": "CTO", "company": "Acme", "location": "Berlin", "linkedinUrl": None}]}))
    res = i_monid.monid_people(make_args(action="search", query="CTOs in Berlin", filters={}, num=3))
    assert res["mode"] == "monid sft people search-by-description (free)"
    assert res["records"][0]["name"] == "Alex Kim"
    assert len(fake_http.calls) == 2
    for call in fake_http.calls:
        assert call["body"]["provider"] == "sft" and call["body"]["maxCost"] == 0
    assert fake_http.calls[0]["body"]["endpoint"] == "/free/linkedin/search"
    assert fake_http.calls[1]["body"]["endpoint"] == "/free/people/search-by-description"
    assert fake_http.calls[1]["body"]["input"] == {"description": "CTOs in Berlin", "limit": 3}
    assert fake_http.calls[1]["timeout"] == i_monid.DESCRIPTION_TIMEOUT


def test_people_search_description_fallback_not_run_for_zero_num(monkeypatch):
    fake = _fake_sft(monkeypatch, {"/free/linkedin/search": {"people": []}})
    res = i_monid.monid_people(make_args(action="search", query="CTOs in Berlin", filters={}, num=0))
    assert res["records"] == []
    assert fake.calls == []


# --- people enrich name-match logic ---------------------------------------------------------------

@pytest.mark.parametrize("want, got, expected", [
    ("Jane Doe", "jane doe", True),          # case-insensitive
    ("Jane Doe", "Doe Jane", True),          # reversed order
    ("Jane Doe", "Jane Marie Doe", True),    # middle name in hit
    ("Jane Marie Doe", "Jane Doe", False),   # missing query token rejected
    ("Madonna", "Madonna", True),            # one-token exact
    ("Jane Doe", None, False),               # null name rejected
    (None, "Jane Doe", False),               # empty query rejected
])
def test_name_tokens_match_intended_cases(want, got, expected):
    assert i_monid._name_tokens_match(want, got) is expected


@pytest.mark.parametrize("want,got", [("Ann", "Hannah"), ("Jane Doe", "Jane Doeson"), ("Al", "Alice"),
                                      ("Jane", "Janet")])
def test_name_tokens_match_rejects_substring_false_positives(want, got):
    assert i_monid._name_tokens_match(want, got) is False


def test_people_enrich_by_name_accent_difference_is_a_confident_match(monkeypatch):
    fake = _fake_sft(monkeypatch, {
        "/free/linkedin/search": {"people": [{"name": "Jose Garcia", "linkedinUrl": PROFILE_URL}]},
        "/free/linkedin/enrich": _profile_reply(),
        "/free/people/enrich": _email_reply(),
    })
    res = i_monid.monid_people(types.SimpleNamespace(action="enrich", name="José García", company="Acme"))
    assert res["records"][0]["email"] == "jane@acme.com"
    assert fake.calls[1]["body"] == {"url": PROFILE_URL}


def test_people_enrich_skips_null_name_first_hit_and_uses_matching_second(monkeypatch):
    fake = _fake_sft(monkeypatch, {
        "/free/linkedin/search": {"people": [
            {"name": None, "linkedinUrl": "https://www.linkedin.com/in/wrong"},
            {"name": "Jane Doe", "linkedinUrl": PROFILE_URL},
        ]},
        "/free/linkedin/enrich": _profile_reply(),
        "/free/people/enrich": _email_reply(),
    })
    res = i_monid.monid_people(types.SimpleNamespace(action="enrich", name="Jane Doe", company="Acme"))
    assert res["records"][0]["email"] == "jane@acme.com"
    assert fake.calls[1]["body"] == {"url": PROFILE_URL}


def test_people_enrich_null_name_hit_is_rejected_without_crashing(monkeypatch):
    fake = _fake_sft(monkeypatch, {"/free/linkedin/search": {"people": [
        {"name": None, "linkedinUrl": PROFILE_URL}]}})
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_people(types.SimpleNamespace(action="enrich", name="Jane Doe", company="Acme"))
    assert e.value.kind == "empty"
    assert "no confident match" in e.value.msg
    assert [c["endpoint"] for c in fake.calls] == ["/free/linkedin/search"]


def test_people_enrich_skips_null_linkedin_and_uses_next_matching_hit(monkeypatch):
    fake = _fake_sft(monkeypatch, {
        "/free/linkedin/search": {"people": [
            {"name": "Jane Doe", "linkedinUrl": None},
            {"name": "Jane Doe", "linkedinUrl": PROFILE_URL},
        ]},
        "/free/linkedin/enrich": _profile_reply(),
        "/free/people/enrich": _email_reply(),
    })
    res = i_monid.monid_people(types.SimpleNamespace(action="enrich", name="Jane Doe", company="Acme"))
    assert res["records"][0]["email"] == "jane@acme.com"
    assert fake.calls[1]["body"] == {"url": PROFILE_URL}


# --- secret redaction of key fragments and NOTES ------------------------------------------------

def test_key_fragments_in_error_and_notes_are_redacted(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "MONID_API_KEY", FAKE_KEY)
    first, last = FAKE_KEY[:8], FAKE_KEY[-8:]
    fake_http.add("POST", "api.monid.ai/v1/run", core.ProviderError("auth", f"bad keys {first} / {last}", 401))
    with pytest.raises(core.ProviderError) as e:
        p_monid.run_sft("/free/reddit/user", {"handle": "spez"})
    assert first not in e.value.msg and last not in e.value.msg
    assert "<redacted>" in e.value.msg

    fake_http.routes.clear()
    fake_http.calls.clear()

    def reply(call):
        if call["body"]["endpoint"] == "/free/linkedin/enrich":
            return _completed(_profile_reply())
        return core.ProviderError("auth", f"bad api key {first}", 401)

    fake_http.add("POST", "api.monid.ai/v1/run", reply)
    res = i_monid.monid_people(types.SimpleNamespace(action="enrich", linkedin_url=PROFILE_URL))
    assert res["records"][0]["name"] == "Jane Doe"
    assert first not in "".join(core.NOTES)
    assert "<redacted>" in "".join(core.NOTES)


# --- command cost estimates ---------------------------------------------------------------------

def test_people_enrich_monid_only_has_zero_estimate_and_other_providers_unchanged(
        fake_http, capsys, monkeypatch):
    from wintel.registry import OPS

    def stub(a):
        return {"records": [{"name": "Jane Doe", "linkedin": PROFILE_URL}], "mode": "t"}

    monkeypatch.setitem(OPS["people_enrich"], "monid", stub)
    code = _call(["people", "enrich", "--linkedin", PROFILE_URL, "-p", "monid", "--only"])
    _, err = capsys.readouterr()
    assert code == 0
    assert "about $0.00" in err and "$0.05" not in err

    monkeypatch.setitem(OPS["people_enrich"], "exa", stub)
    code = _call(["people", "enrich", "--linkedin", PROFILE_URL, "-p", "exa", "--only"])
    _, err = capsys.readouterr()
    assert code == 0
    assert "about $0.05" in err
