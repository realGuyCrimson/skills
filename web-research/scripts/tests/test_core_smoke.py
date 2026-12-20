from wscore import p_exa, core
from wscore.testing import make_args


def test_exa_search_builds_request_and_parses(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [{"url": "https://a.com/x", "title": "A", "highlights": ["hi"]}]})
    res = p_exa.exa_search(make_args(query="x", num=3))
    assert fake_http.calls[0]["body"]["numResults"] == 3
    assert res["results"][0]["url"] == "https://a.com/x"


def test_unmatched_request_fails(fake_http):
    import pytest
    with pytest.raises(AssertionError):
        p_exa.exa_search(make_args(query="x"))


def test_434_is_not_credit_exhaustion():
    e = core._status_error(434, "capacity")
    assert e.kind == "rate"


def test_other_provider_monthly_429_still_classified_exhausted():
    body = '{"error": {"message": "monthly credit quota exceeded"}}'
    e = core._status_error(429, core._err_text(body), body)
    assert e.kind == "exhausted"


def test_plain_monthly_429_message_still_classified_exhausted():
    e = core._status_error(429, "monthly usage limit reached")
    assert e.kind == "exhausted"


def test_other_provider_details_limit_429_stays_exhausted():
    body = '{"error":"credit balance exhausted","details":{"limit":100}}'
    e = core._status_error(429, core._err_text(body), body)
    assert e.kind == "exhausted"
    assert e.window_seconds is None
