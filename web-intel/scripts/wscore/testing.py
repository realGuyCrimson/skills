"""wscore.testing: offline test helpers (a fake HTTP layer) for this skill's test suite.

Usage in a test file (pytest; the fixtures come from each tests/conftest.py):

    def test_exa_search(fake_http):
        fake_http.add("POST", "api.exa.ai/search", {"results": [{"url": "https://a.com", "title": "A"}]})
        res = p_exa.exa_search(make_args(query="x", num=3))
        assert fake_http.calls[0]["body"]["numResults"] == 3

`fake_http.add(method, url_part, response)`: `response` is a dict/list (returned as parsed JSON), an exception instance
(raised, e.g. ProviderError("exhausted", "...")), or a callable(call) -> either. The first matching route wins; routes
are consumed in order for the same (method, url_part) when `once=True`. An unmatched request fails the test, so a
test can never reach the network.
"""
from __future__ import annotations

import argparse
import sys
import types

import pytest

from . import core

KEY_NAMES = list(core.KEY_VARS.values())


class FakeHTTP:
    def __init__(self):
        self.routes: list = []
        self.calls: list = []

    def add(self, method: str, url_part: str, response=None, *, once: bool = False):
        self.routes.append({"method": method.upper(), "part": url_part, "response": response if response is not None else {},
                            "once": once})
        return self

    def _handle(self, method, url, headers=None, body=None, params=None, timeout=None, **kw):
        call = {"method": method.upper(), "url": url, "headers": headers or {}, "body": body, "params": params or {},
                "timeout": timeout, **kw}
        self.calls.append(call)
        for r in self.routes:
            if r["method"] in (call["method"], "*") and r["part"] in url:
                if r["once"]:
                    self.routes.remove(r)
                resp = r["response"]
                if callable(resp):
                    resp = resp(call)
                if isinstance(resp, BaseException):
                    raise resp
                return resp
        raise AssertionError(f"unexpected HTTP request in test: {method} {url} body={body!r} params={params!r}")

    def sse(self, url, *, headers, body, timeout):
        yield from self._handle("POST", url, headers=headers, body=body, timeout=timeout)


def install(monkeypatch, tmp_path):
    """Patch every loaded wscore/wintel module: fake http_json/sse_json, fake keys for every provider, temp state file."""
    fake = FakeHTTP()
    for name, mod in list(sys.modules.items()):
        if isinstance(mod, types.ModuleType) and name.split(".")[0] in ("wscore", "wintel"):
            if hasattr(mod, "http_json"):
                monkeypatch.setattr(mod, "http_json", fake._handle, raising=False)
            if hasattr(mod, "sse_json"):
                monkeypatch.setattr(mod, "sse_json", fake.sse, raising=False)
    for k in KEY_NAMES:
        monkeypatch.setitem(core.ENV, k, "test-key")
    monkeypatch.setattr(core, "STATE_FILE", tmp_path / "state.json", raising=False)
    monkeypatch.setenv("WS_DRY_RUN", "0")
    return fake


def make_args(**kw) -> argparse.Namespace:
    """A Namespace with sensible search/fetch defaults; override anything with keyword arguments."""
    base = dict(query="test", num=8, type="web", include=[], exclude=[], since=None, until=None, since_rel=False,
                as_of=None, country=None, content="highlights", fast=False, deep=False, objective=None, alt_query=None,
                timeout=None, snippet_chars=600, question=None, fresh=False, full_page=False, wait=None, stealth=False,
                max_chars=30000, save=None, schema=None, prompt=None, max_wait=300, json=False)
    base.update(kw)
    return argparse.Namespace(**base)


def fixtures():
    """Return the pytest fixture(s) to import in conftest.py."""
    @pytest.fixture
    def fake_http(monkeypatch, tmp_path):
        return install(monkeypatch, tmp_path)
    return fake_http
