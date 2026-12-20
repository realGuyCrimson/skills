"""Offline tests for wintel.i_monid (Monid sft `people` and `social` adapters).

`wscore.p_monid.run_sft` is monkeypatched with canned replies; every test asserts the exact endpoint/body.
"""
import types

import pytest

from wscore import core, p_monid
from wscore.testing import make_args
from wintel import i_monid


class FakeSft:
    def __init__(self, replies):
        self.replies = dict(replies)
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


def _fake(monkeypatch, replies):
    core.NOTES.clear()
    fake = FakeSft(replies)
    monkeypatch.setattr(p_monid, "run_sft", fake)
    return fake


def _args(**kw):
    return make_args(**kw)


# --- CAPS / tables ---------------------------------------------------------------------------------

def test_caps_exports_only_people_and_social():
    assert set(i_monid.CAPS) == {"people", "social"}
    assert i_monid.CAPS["people"] is i_monid.monid_people
    assert i_monid.CAPS["social"] is i_monid.monid_social


EXPECTED_MAP = [
    (("youtube", "search"), ("/free/youtube/search", "query", "limit")),
    (("youtube", "video"), ("/free/youtube/video", "video", None)),
    (("youtube", "channel"), ("/free/youtube/channel-videos", "channel", "limit")),
    (("youtube", "profile"), ("/free/youtube/channel", "channel", None)),
    (("youtube", "comments"), ("/free/youtube/comments", "video", "limit")),
    (("youtube", "transcript"), ("/free/youtube/transcript", "video", None)),
    (("reddit", "search"), ("/free/reddit/search", "query", "limit")),
    (("reddit", "subreddit"), ("/free/reddit/subreddit-posts", "subreddit", "limit")),
    (("reddit", "post"), ("/free/reddit/post", "post", None)),
    (("reddit", "comments"), ("/free/reddit/comments", "post", "limit")),
    (("reddit", "user"), ("/free/reddit/user", "handle", None)),
    (("tiktok", "search"), ("/free/tiktok/search", "query", "limit")),
    (("tiktok", "profile"), ("/free/tiktok/profile", "handle", None)),
    (("tiktok", "video"), ("/free/tiktok/video", "video", None)),
    (("tiktok", "videos"), ("/free/tiktok/videos", "handle", "limit")),
    (("tiktok", "comments"), ("/free/tiktok/comments", "video", "limit")),
    (("tiktok", "transcript"), ("/free/tiktok/transcript", "video", None)),
    (("x", "search"), ("/free/x/search", "query", "limit")),
    (("x", "profile"), ("/free/x/profile", "handle", None)),
    (("x", "replies"), ("/free/x/replies", "post", "limit")),
    (("x", "followers"), ("/free/x/followers", "handle", "limit")),
    (("instagram", "profile"), ("/free/instagram/profile", "handle", None)),
    (("instagram", "posts"), ("/free/instagram/posts", "handle", "limit")),
    (("instagram", "reels"), ("/free/instagram/reels", "handle", "limit")),
    (("instagram", "comments"), ("/free/instagram/comments", "post", "limit")),
]


def test_social_map_and_actions_match_inspected_endpoints():
    assert i_monid.SOCIAL_MAP == dict(EXPECTED_MAP)
    assert i_monid.SOCIAL_ACTIONS == {
        "youtube": ["search", "video", "channel", "profile", "comments", "transcript"],
        "reddit": ["search", "subreddit", "post", "comments", "user"],
        "tiktok": ["search", "profile", "video", "videos", "comments", "transcript"],
        "x": ["search", "profile", "replies", "followers"],
        "instagram": ["profile", "posts", "reels", "comments"],
    }


# --- people: search --------------------------------------------------------------------------------

def test_people_search_maps_filters_and_notes_cap(monkeypatch):
    fake = _fake(monkeypatch, {"/free/linkedin/search": {"people": [{
        "name": "Jane Doe", "headline": "Head of Growth at Acme", "title": "Head of Growth",
        "company": "Acme", "location": "Berlin, Germany",
        "linkedinUrl": "https://www.linkedin.com/in/janedoe"}]}})
    a = _args(action="search", query="Head of Growth",
              filters={"title": "VP Growth", "company": "Acme", "location": "Berlin", "seniority": "vp"},
              num=12)
    res = i_monid.monid_people(a)
    assert fake.calls == [{"endpoint": "/free/linkedin/search", "body": {
        "keywords": "Head of Growth", "title": "VP Growth", "company": "Acme", "location": "Berlin",
        "limit": 10}, "kwargs": {}}]
    assert res["mode"] == "monid sft linkedin search (free)"
    assert res["records"] == [{
        "name": "Jane Doe", "title": "Head of Growth", "company": "Acme", "domain": None,
        "location": "Berlin, Germany", "linkedin": "https://www.linkedin.com/in/janedoe",
        "email": None, "emails": [], "phones": [], "sources": ["https://www.linkedin.com/in/janedoe"],
        "headline": "Head of Growth at Acme"}]
    assert any("capped at 10" in n for n in core.NOTES)


def test_people_search_default_num_10_and_missing_optional_attrs(monkeypatch):
    fake = _fake(monkeypatch, {"/free/linkedin/search": {"people": [{"name": "A"}]}})
    a = types.SimpleNamespace(action="search", query="founder", num=None)
    res = i_monid.monid_people(a)
    assert fake.calls[0]["body"] == {"keywords": "founder", "limit": 10}
    assert res["records"][0]["name"] == "A"
    assert core.NOTES == []


def test_people_search_no_criteria_is_unsupported(monkeypatch):
    fake = _fake(monkeypatch, {})
    a = _args(action="search", query=None, filters={"seniority": "vp"})
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_people(a)
    assert e.value.kind == "unsupported"
    assert fake.calls == []


def test_people_search_free_text_falls_back_to_description(monkeypatch):
    fake = _fake(monkeypatch, {
        "/free/linkedin/search": core.ProviderError("empty", "not found", 404),
        "/free/people/search-by-description": {"people": [{
            "name": "Alex Kim", "title": "CTO", "company": "Acme", "location": "Berlin",
            "linkedinUrl": "https://www.linkedin.com/in/alexkim"}]},
    })
    res = i_monid.monid_people(_args(action="search", query="CTOs at Berlin startups", filters={}, num=5))
    assert [c["endpoint"] for c in fake.calls] == [
        "/free/linkedin/search", "/free/people/search-by-description"]
    assert fake.calls[0]["body"] == {"keywords": "CTOs at Berlin startups", "limit": 5}
    assert fake.calls[1]["body"] == {"description": "CTOs at Berlin startups", "limit": 5}
    assert fake.calls[1]["kwargs"] == {"timeout": i_monid.DESCRIPTION_TIMEOUT}
    assert res["mode"] == "monid sft people search-by-description (free)"
    assert res["records"][0]["name"] == "Alex Kim"
    assert res["records"][0]["linkedin"] == "https://www.linkedin.com/in/alexkim"
    assert res["records"][0]["emails"] == [] and res["records"][0]["email"] is None
    assert any("search-by-description" in n and "fell back" in n for n in core.NOTES)


def test_people_search_empty_list_also_falls_back(monkeypatch):
    fake = _fake(monkeypatch, {
        "/free/linkedin/search": {"people": []},
        "/free/people/search-by-description": [{"name": "B", "title": "Dev"}],
    })
    res = i_monid.monid_people(_args(action="search", query="developers in Paris", filters=None, num=None))
    assert [c["endpoint"] for c in fake.calls] == [
        "/free/linkedin/search", "/free/people/search-by-description"]
    assert fake.calls[1]["body"] == {"description": "developers in Paris", "limit": 10}
    assert res["records"][0]["name"] == "B"


def test_people_search_filters_disable_description_fallback(monkeypatch):
    fake = _fake(monkeypatch, {"/free/linkedin/search": core.ProviderError("empty", "not found", 404)})
    a = _args(action="search", query="growth", filters={"title": "VP Growth", "company": "Acme"}, num=5)
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_people(a)
    assert e.value.kind == "empty"
    assert [c["endpoint"] for c in fake.calls] == ["/free/linkedin/search"]
    assert not any("fell back" in n for n in core.NOTES)


def test_people_search_description_fallback_empty_raises_empty(monkeypatch):
    fake = _fake(monkeypatch, {
        "/free/linkedin/search": core.ProviderError("empty", "not found", 404),
        "/free/people/search-by-description": {"people": []},
    })
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_people(_args(action="search", query="astronauts on mars", filters={}, num=3))
    assert e.value.kind == "empty"
    assert len(fake.calls) == 2


def test_people_search_non_empty_error_does_not_fall_back(monkeypatch):
    fake = _fake(monkeypatch, {
        "/free/linkedin/search": core.ProviderError("exhausted", "daily free limit reached", 429)})
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_people(_args(action="search", query="astronauts on mars", filters={}, num=3))
    assert e.value.kind == "exhausted"
    assert [c["endpoint"] for c in fake.calls] == ["/free/linkedin/search"]


def test_people_search_description_fallback_caps_num_and_notes_cap(monkeypatch):
    fake = _fake(monkeypatch, {
        "/free/linkedin/search": {"people": []},
        "/free/people/search-by-description": {"people": [{"name": f"P{i}"} for i in range(12)]},
    })
    res = i_monid.monid_people(_args(action="search", query="experienced product designers", filters={}, num=15))
    assert fake.calls[1]["body"] == {"description": "experienced product designers", "limit": 10}
    assert len(res["records"]) == 10
    assert any("capped at 10" in n for n in core.NOTES)


@pytest.mark.parametrize("query", ["Jane", "Jane Doe", "a b"])
def test_people_search_description_fallback_requires_three_words(monkeypatch, query):
    fake = _fake(monkeypatch, {
        "/free/linkedin/search": {"people": []},
        "/free/people/search-by-description": {"people": [{"name": "B", "title": "Dev"}]},
    })
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_people(_args(action="search", query=query, filters={}, num=5))
    assert e.value.kind == "empty"
    assert [c["endpoint"] for c in fake.calls] == ["/free/linkedin/search"]
    assert not any("search-by-description" in n for n in core.NOTES)


def test_people_search_description_fallback_truncates_to_500_chars(monkeypatch):
    query = "CTO at Berlin startup " * 40
    fake = _fake(monkeypatch, {
        "/free/linkedin/search": {"people": []},
        "/free/people/search-by-description": {"people": [{"name": "B", "title": "Dev"}]},
    })
    res = i_monid.monid_people(_args(action="search", query=query, filters={}, num=5))
    assert res["records"][0]["name"] == "B"
    assert fake.calls[1]["body"]["description"] == query[:500]
    assert any("truncated" in n and "500" in n for n in core.NOTES)


# --- people: enrich --------------------------------------------------------------------------------

PROFILE_URL = "https://www.linkedin.com/in/janedoe"


def _profile_reply():
    return {
        "name": "Jane Doe", "headline": "Head of Growth", "title": "Head of Growth", "company": "Acme",
        "location": "Berlin", "bio": "Bio text", "followers": 123,
        "avatarUrl": "https://img/a.png", "linkedinUrl": PROFILE_URL,
        "experience": [{"title": "Head of Growth", "company": "Acme"}],
        "education": [{"school": "Uni"}], "skills": ["growth", "seo"],
    }


def _email_reply():
    return {"email": "jane@acme.com", "verified": True, "employer": {"name": "Acme", "domain": "acme.com"}}


def test_people_enrich_by_linkedin_url_calls_profile_and_email(monkeypatch):
    fake = _fake(monkeypatch, {
        "/free/linkedin/enrich": _profile_reply(),
        "/free/people/enrich": _email_reply(),
    })
    a = types.SimpleNamespace(action="enrich", linkedin_url=PROFILE_URL)
    res = i_monid.monid_people(a)
    assert [c["endpoint"] for c in fake.calls] == ["/free/linkedin/enrich", "/free/people/enrich"]
    assert fake.calls[0]["body"] == {"url": PROFILE_URL}
    assert fake.calls[1]["body"] == {"url": PROFILE_URL}
    assert res["mode"] == "monid sft linkedin enrich + work email (free)"
    rec = res["records"][0]
    assert rec["name"] == "Jane Doe"
    assert rec["title"] == "Head of Growth" and rec["company"] == "Acme"
    assert rec["domain"] == "acme.com"
    assert rec["location"] == "Berlin"
    assert rec["linkedin"] == PROFILE_URL
    assert rec["email"] == "jane@acme.com" and rec["emails"] == ["jane@acme.com"]
    assert rec["phones"] == [] and rec["sources"] == [PROFILE_URL]
    assert rec["headline"] == "Head of Growth" and rec["bio"] == "Bio text"
    assert rec["experience"] == [{"title": "Head of Growth", "company": "Acme"}]
    assert rec["education"] == [{"school": "Uni"}] and rec["skills"] == ["growth", "seo"]
    assert "followers" not in rec and "avatarUrl" not in rec and "verified" not in rec
    assert core.NOTES == []


def test_people_enrich_email_empty_still_returns_profile(monkeypatch):
    fake = _fake(monkeypatch, {
        "/free/linkedin/enrich": _profile_reply(),
        "/free/people/enrich": core.ProviderError("empty", "no email found", 404),
    })
    res = i_monid.monid_people(types.SimpleNamespace(action="enrich", linkedin_url=PROFILE_URL))
    assert len(fake.calls) == 2
    rec = res["records"][0]
    assert rec["name"] == "Jane Doe" and rec["email"] is None and rec["emails"] == []
    assert rec["domain"] is None
    assert any("skipped" in n and "empty" in n for n in core.NOTES)
    assert not any("no work email" in n for n in core.NOTES)


def test_people_enrich_email_empty_reply_notes_no_work_email(monkeypatch):
    _fake(monkeypatch, {
        "/free/linkedin/enrich": _profile_reply(),
        "/free/people/enrich": {},
    })
    res = i_monid.monid_people(types.SimpleNamespace(action="enrich", linkedin_url=PROFILE_URL))
    assert res["records"][0]["email"] is None
    notes = [n for n in core.NOTES if "no work email" in n]
    assert len(notes) == 1
    assert not any("skipped" in n for n in core.NOTES)


def test_people_enrich_both_empty_raises_empty(monkeypatch):
    fake = _fake(monkeypatch, {
        "/free/linkedin/enrich": core.ProviderError("empty", "not found", 404),
        "/free/people/enrich": core.ProviderError("empty", "not found", 404),
    })
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_people(types.SimpleNamespace(action="enrich", linkedin_url=PROFILE_URL))
    assert e.value.kind == "empty"
    assert len(fake.calls) == 2


def test_people_enrich_profile_empty_but_email_works(monkeypatch):
    _fake(monkeypatch, {
        "/free/linkedin/enrich": core.ProviderError("empty", "no profile", 404),
        "/free/people/enrich": _email_reply(),
    })
    res = i_monid.monid_people(types.SimpleNamespace(action="enrich", linkedin_url=PROFILE_URL))
    rec = res["records"][0]
    assert rec["name"] is None
    assert rec["linkedin"] == PROFILE_URL and rec["sources"] == [PROFILE_URL]
    assert rec["email"] == "jane@acme.com" and rec["emails"] == ["jane@acme.com"]
    assert rec["domain"] == "acme.com" and rec["company"] == "Acme"


def test_people_enrich_exhausted_email_returns_profile_with_note(monkeypatch):
    _fake(monkeypatch, {
        "/free/linkedin/enrich": _profile_reply(),
        "/free/people/enrich": core.ProviderError("exhausted", "daily free limit reached", 429),
    })
    res = i_monid.monid_people(types.SimpleNamespace(action="enrich", linkedin_url=PROFILE_URL))
    rec = res["records"][0]
    assert rec["name"] == "Jane Doe" and rec["email"] is None
    assert any("skipped" in n and "exhausted" in n for n in core.NOTES)


def test_people_enrich_exhausted_email_without_profile_propagates(monkeypatch):
    _fake(monkeypatch, {
        "/free/linkedin/enrich": core.ProviderError("empty", "no profile", 404),
        "/free/people/enrich": core.ProviderError("exhausted", "daily free limit reached", 429),
    })
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_people(types.SimpleNamespace(action="enrich", linkedin_url=PROFILE_URL))
    assert e.value.kind == "exhausted"


def test_people_enrich_by_name_accepted(monkeypatch):
    fake = _fake(monkeypatch, {
        "/free/linkedin/search": {"people": [{
            "name": "jane DOE", "title": "Head of Growth", "company": "Acme",
            "linkedinUrl": PROFILE_URL}]},
        "/free/linkedin/enrich": _profile_reply(),
        "/free/people/enrich": _email_reply(),
    })
    res = i_monid.monid_people(types.SimpleNamespace(action="enrich", name="Jane Doe", company="Acme"))
    assert [c["endpoint"] for c in fake.calls] == [
        "/free/linkedin/search", "/free/linkedin/enrich", "/free/people/enrich"]
    assert fake.calls[0]["body"] == {"keywords": "Jane Doe", "company": "Acme"}
    assert fake.calls[1]["body"] == {"url": PROFILE_URL}
    assert fake.calls[2]["body"] == {"url": PROFILE_URL}
    assert res["records"][0]["email"] == "jane@acme.com"
    assert any("matched" in n and "by name" in n for n in core.NOTES)


def test_people_enrich_by_name_rejected_no_confident_match(monkeypatch):
    fake = _fake(monkeypatch, {"/free/linkedin/search": {"people": [{
        "name": "Jane Smith", "linkedinUrl": "https://www.linkedin.com/in/janesmith"}]}})
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_people(types.SimpleNamespace(action="enrich", name="Jane Doe", company="Acme"))
    assert e.value.kind == "empty"
    assert "no confident match" in e.value.msg
    assert [c["endpoint"] for c in fake.calls] == ["/free/linkedin/search"]


def test_people_enrich_by_name_requires_every_token(monkeypatch):
    fake = _fake(monkeypatch, {"/free/linkedin/search": {"people": [{
        "name": "Jane Doe", "linkedinUrl": PROFILE_URL}]}})
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_people(types.SimpleNamespace(action="enrich", name="Jane Q Doe", company="Acme"))
    assert e.value.kind == "empty" and "no confident match" in e.value.msg
    assert len(fake.calls) == 1


def test_people_enrich_by_name_search_empty_is_no_confident_match(monkeypatch):
    _fake(monkeypatch, {"/free/linkedin/search": core.ProviderError("empty", "not found", 404)})
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_people(types.SimpleNamespace(action="enrich", name="Jane Doe", company="Acme"))
    assert e.value.kind == "empty" and "no confident match" in e.value.msg


def test_people_enrich_email_only_is_unsupported(monkeypatch):
    fake = _fake(monkeypatch, {})
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_people(types.SimpleNamespace(action="enrich", email="jane@acme.com"))
    assert e.value.kind == "unsupported"
    assert "reverse-email" in e.value.msg
    assert fake.calls == []


def test_people_unknown_action_is_unsupported(monkeypatch):
    _fake(monkeypatch, {})
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_people(types.SimpleNamespace(action="reverse"))
    assert e.value.kind == "unsupported"


# --- social: mapping -------------------------------------------------------------------------------

def _target_for(platform, action, field):
    if field == "post":
        if platform == "x":
            return "https://x.com/NASA/status/1863613367423541248"
        if platform == "instagram":
            return "https://www.instagram.com/p/DAjfqrnOZ7a/"
        return "https://www.reddit.com/r/Deno/comments/1xvtz0z/"
    if field == "video":
        return ("https://www.tiktok.com/@nasa/video/7665075736742530317" if platform == "tiktok"
                else "https://youtu.be/jNQXAC9IVRw")
    return {"query": "space telescope", "channel": "@mkbhd", "subreddit": "programming",
            "handle": "nasa"}[field]


@pytest.mark.parametrize("platform,action,expected", [
    (key[0], key[1], val) for key, val in EXPECTED_MAP
])
def test_social_each_action_maps_to_endpoint_and_target_field(monkeypatch, platform, action, expected):
    endpoint, target_field, _limit_field = expected
    fake = _fake(monkeypatch, {endpoint: [{"id": "item1"}]})
    target = _target_for(platform, action, target_field)
    a = types.SimpleNamespace(platform=platform, action=action, target=target, num=None, params=None)
    res = i_monid.monid_social(a)
    assert fake.calls == [{"endpoint": endpoint, "body": {target_field: target}, "kwargs": {}}]
    assert res == {"results": [{"id": "item1"}], "mode": f"monid sft {platform} {action} (free)"}


def test_social_unknown_action_lists_valid_actions(monkeypatch):
    fake = _fake(monkeypatch, {})
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_social(types.SimpleNamespace(platform="youtube", action="download", target="x"))
    assert e.value.kind == "unsupported"
    for action in ("search", "video", "channel", "comments", "transcript"):
        assert action in e.value.msg
    assert fake.calls == []


def test_social_unknown_platform_is_unsupported(monkeypatch):
    fake = _fake(monkeypatch, {})
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_social(types.SimpleNamespace(platform="mastodon", action="search", target="x"))
    assert e.value.kind == "unsupported"
    assert "youtube" in e.value.msg and "instagram" in e.value.msg
    assert fake.calls == []


def test_social_missing_target_uses_schema_description(monkeypatch):
    fake = _fake(monkeypatch, {})
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_social(types.SimpleNamespace(platform="youtube", action="search", target=None))
    assert e.value.kind == "unsupported"
    assert "query" in e.value.msg and "What to search YouTube for" in e.value.msg
    assert fake.calls == []


def test_social_blank_target_is_missing(monkeypatch):
    fake = _fake(monkeypatch, {})
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_social(types.SimpleNamespace(platform="reddit", action="user", target="   "))
    assert e.value.kind == "unsupported"
    assert "The account: a username, u/username or profile URL" in e.value.msg
    assert fake.calls == []


# --- social: body, params, normalization, cap ------------------------------------------------------

def test_social_params_are_coerced_by_endpoint_schema(monkeypatch):
    fake = _fake(monkeypatch, {"/free/reddit/subreddit-posts": {"posts": [{"id": 1}]}})
    a = types.SimpleNamespace(platform="reddit", action="subreddit", target="python", num=None,
                              params={"sort": "top", "limit": "7", "postedWithin": "this-week",
                                      "flag": "true", "n": "5"})
    i_monid.monid_social(a)
    assert fake.calls[0]["body"] == {
        "sort": "top", "limit": 7, "postedWithin": "this-week", "flag": "true", "n": "5",
        "subreddit": "python"}


def test_social_new_endpoint_fields_and_limits(monkeypatch):
    fake = _fake(monkeypatch, {
        "/free/reddit/search": {"posts": [{"id": "p1"}]},
        "/free/instagram/profile": {"handle": "natgeo", "followers": 100},
        "/free/instagram/comments": [{"id": "c1"}],
        "/free/tiktok/comments": {"comments": [{"id": "t1"}]},
        "/free/youtube/channel": {"handle": "@mkbhd", "followers": 1},
    })
    i_monid.monid_social(types.SimpleNamespace(
        platform="reddit", action="search", target="deno vs bun", num=999, params=None))
    assert fake.calls[-1]["body"] == {"query": "deno vs bun", "limit": 25}
    assert any("at most 25" in n for n in core.NOTES)

    res = i_monid.monid_social(types.SimpleNamespace(
        platform="instagram", action="profile", target="natgeo", num=None, params=None))
    assert fake.calls[-1]["body"] == {"handle": "natgeo"}
    assert res["results"] == [{"handle": "natgeo", "followers": 100}]

    i_monid.monid_social(types.SimpleNamespace(
        platform="instagram", action="comments", target="https://www.instagram.com/p/DAjfqrnOZ7a/",
        num=99, params={"limit": "50"}))
    assert fake.calls[-1]["body"]["limit"] == 50
    assert fake.calls[-1]["body"]["post"] == "https://www.instagram.com/p/DAjfqrnOZ7a/"

    i_monid.monid_social(types.SimpleNamespace(
        platform="tiktok", action="comments",
        target="https://www.tiktok.com/@nasa/video/7665075736742530317", num=None, params={"limit": "999"}))
    assert fake.calls[-1]["body"]["limit"] == 20
    assert any("at most 20" in n for n in core.NOTES)

    res = i_monid.monid_social(types.SimpleNamespace(
        platform="youtube", action="profile", target="@mkbhd", num=None, params=None))
    assert fake.calls[-1]["body"] == {"channel": "@mkbhd"}
    assert res["results"] == [{"handle": "@mkbhd", "followers": 1}]


def test_social_new_actions_missing_target_uses_schema(monkeypatch):
    fake = _fake(monkeypatch, {})
    for platform, action, needle in [
        ("reddit", "search", "What to search Reddit posts for"),
        ("instagram", "comments", "The post or reel"),
        ("tiktok", "comments", "The video: its URL or numeric id"),
        ("instagram", "profile", "The account: a username"),
        ("youtube", "profile", "The channel: a handle"),
    ]:
        with pytest.raises(core.ProviderError) as e:
            i_monid.monid_social(types.SimpleNamespace(platform=platform, action=action, target=None))
        assert e.value.kind == "unsupported" and needle in e.value.msg
    assert fake.calls == []


def test_social_param_coercion_helper_types():
    integer = {"type": "integer"}
    boolean = {"type": "boolean"}
    string = {"type": "string"}
    assert i_monid._coerce_param("12", integer) == 12
    assert i_monid._coerce_param("-3", integer) == -3
    assert i_monid._coerce_param("1.5", integer) == "1.5"
    assert i_monid._coerce_param("true", boolean) is True
    assert i_monid._coerce_param("FALSE", boolean) is False
    assert i_monid._coerce_param("yes", boolean) == "yes"
    assert i_monid._coerce_param("42", string) == "42"
    assert i_monid._coerce_param("true", string) == "true"
    assert i_monid._coerce_param("42", {}) == "42"
    assert i_monid._coerce_param(5, integer) == 5


def test_social_normalize_list(monkeypatch):
    reply = [{"id": 1}, {"id": 2}]
    _fake(monkeypatch, {"/free/youtube/search": reply})
    res = i_monid.monid_social(types.SimpleNamespace(
        platform="youtube", action="search", target="q", num=None, params=None))
    assert res["results"] == reply


def test_social_normalize_single_list_dict(monkeypatch):
    reply = {"videos": [{"id": 1}, {"id": 2}], "nextCursor": "c2"}
    _fake(monkeypatch, {"/free/youtube/channel-videos": reply})
    res = i_monid.monid_social(types.SimpleNamespace(
        platform="youtube", action="channel", target="@mkbhd", num=None, params=None))
    assert res["results"] == [{"id": 1}, {"id": 2}]


def test_social_normalize_plain_dict_is_one_item(monkeypatch):
    reply = {"id": "v1", "title": "A video"}
    _fake(monkeypatch, {"/free/youtube/video": reply})
    res = i_monid.monid_social(types.SimpleNamespace(
        platform="youtube", action="video", target="jNQXAC9IVRw", num=None, params=None))
    assert res["results"] == [reply]


def test_social_normalize_dict_with_two_lists_is_one_item(monkeypatch):
    reply = {"language": "en", "segments": [{"text": "hi"}], "extra": [1]}
    _fake(monkeypatch, {"/free/youtube/transcript": reply})
    res = i_monid.monid_social(types.SimpleNamespace(
        platform="youtube", action="transcript", target="jNQXAC9IVRw", num=None, params=None))
    assert res["results"] == [reply]


@pytest.mark.parametrize("platform, action, target, endpoint, reply", [
    ("instagram", "profile", "natgeo", "/free/instagram/profile",
     {"handle": "natgeo", "followers": 100, "posts": [{"id": "p1"}]}),
    ("youtube", "profile", "@mkbhd", "/free/youtube/channel",
     {"handle": "@mkbhd", "videos": [{"id": "v1"}]}),
    ("youtube", "video", "jNQXAC9IVRw", "/free/youtube/video",
     {"id": "v1", "formats": [{"quality": "hd"}]}),
    ("tiktok", "profile", "nasa", "/free/tiktok/profile",
     {"handle": "nasa", "videos": [{"id": "t1"}]}),
    ("tiktok", "video", "7665075736742530317", "/free/tiktok/video",
     {"id": "t1", "captions": [{"lang": "en"}]}),
    ("x", "profile", "nasa", "/free/x/profile",
     {"handle": "nasa", "posts": [{"id": "x1"}]}),
])
def test_social_normalize_single_object_does_not_unwrap_list_field(
        monkeypatch, platform, action, target, endpoint, reply):
    _fake(monkeypatch, {endpoint: reply})
    res = i_monid.monid_social(types.SimpleNamespace(
        platform=platform, action=action, target=target, num=None, params=None))
    assert res["results"] == [reply]


def test_social_num_sets_limit_and_caps_results(monkeypatch):
    fake = _fake(monkeypatch, {"/free/youtube/search": [
        {"id": 1}, {"id": 2}, {"id": 3}]})
    res = i_monid.monid_social(types.SimpleNamespace(
        platform="youtube", action="search", target="q", num=2, params=None))
    assert fake.calls[0]["body"] == {"query": "q", "limit": 2}
    assert res["results"] == [{"id": 1}, {"id": 2}]


def test_social_num_caps_plain_dict_without_limit_field(monkeypatch):
    fake = _fake(monkeypatch, {"/free/youtube/video": {"id": "v1"}})
    res = i_monid.monid_social(types.SimpleNamespace(
        platform="youtube", action="video", target="jNQXAC9IVRw", num=3, params=None))
    assert fake.calls[0]["body"] == {"video": "jNQXAC9IVRw"}
    assert res["results"] == [{"id": "v1"}]
    res0 = i_monid.monid_social(types.SimpleNamespace(
        platform="youtube", action="video", target="jNQXAC9IVRw", num=0, params=None))
    assert res0["results"] == []


def test_social_num_over_endpoint_max_is_clamped_with_note(monkeypatch):
    fake = _fake(monkeypatch, {"/free/youtube/search": [{"id": 1}]})
    i_monid.monid_social(types.SimpleNamespace(
        platform="youtube", action="search", target="q", num=50, params=None))
    assert fake.calls[0]["body"] == {"query": "q", "limit": 10}
    assert any("at most 10" in n for n in core.NOTES)


def test_social_param_limit_over_endpoint_max_is_clamped_with_note(monkeypatch):
    fake = _fake(monkeypatch, {"/free/youtube/search": [{"id": 1}]})
    i_monid.monid_social(types.SimpleNamespace(
        platform="youtube", action="search", target="q", num=None, params={"limit": "999"}))
    assert fake.calls[0]["body"] == {"query": "q", "limit": 10}
    assert any("at most 10" in n and "999" in n for n in core.NOTES)


# --- social: limit error notes ---------------------------------------------------------------------

def test_social_exhausted_raises_and_notes_shared_caps_once(monkeypatch):
    _fake(monkeypatch, {"/free/x/search": core.ProviderError("exhausted", "daily free limit reached", 429)})
    a = types.SimpleNamespace(platform="x", action="search", target="q", num=None, params=None)
    for _ in range(2):
        with pytest.raises(core.ProviderError) as e:
            i_monid.monid_social(a)
        assert e.value.kind == "exhausted"
    notes = [n for n in core.NOTES if "50/hour" in n and "200/day" in n]
    assert len(notes) == 1


def test_social_rate_raises_and_notes_shared_caps(monkeypatch):
    _fake(monkeypatch, {"/free/x/search": core.ProviderError("rate", "slow down", 429)})
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_social(types.SimpleNamespace(
            platform="x", action="search", target="q", num=None, params=None))
    assert e.value.kind == "rate"
    assert any("50/hour" in n and "200/day" in n for n in core.NOTES)


def test_social_other_errors_do_not_add_cap_note(monkeypatch):
    _fake(monkeypatch, {"/free/x/search": core.ProviderError("http", "bad gateway", 503)})
    with pytest.raises(core.ProviderError) as e:
        i_monid.monid_social(types.SimpleNamespace(
            platform="x", action="search", target="q", num=None, params=None))
    assert e.value.kind == "http"
    assert not any("50/hour" in n for n in core.NOTES)
