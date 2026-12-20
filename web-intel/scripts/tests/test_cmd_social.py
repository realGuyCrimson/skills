"""Offline tests for `wi social`: parser pair validation, --list, --param, delivery and failures."""
import json

import pytest

from wintel import commands
from wintel.commands import main
from wscore.core import ProviderError

SOCIAL_ACTIONS = {
    "youtube": ["search", "video", "channel", "profile", "comments", "transcript"],
    "reddit": ["search", "subreddit", "post", "comments", "user"],
    "tiktok": ["search", "profile", "video", "videos", "comments", "transcript"],
    "x": ["search", "profile", "replies", "followers"],
    "instagram": ["profile", "posts", "reels", "comments"],
}


def call(argv):
    try:
        main(argv)
    except SystemExit as e:
        return e.code
    return 0


def _stub(monkeypatch, result=None, error=None):
    seen = {}

    def fn(a):
        seen.update(vars(a))
        if error is not None:
            raise error
        return result

    import wintel.registry as reg
    monkeypatch.setitem(reg.OPS["social"], "monid", fn)
    return seen


@pytest.mark.parametrize("platform,action", [(p, act) for p, acts in SOCIAL_ACTIONS.items() for act in acts])
def test_parser_accepts_every_valid_pair(platform, action):
    parser = commands.build_parser()
    a = parser.parse_args(["social", platform, action, "target", "-n", "3",
                           "--param", "limit=25", "--param", "sort=top"])
    assert a.platform == platform and a.action == action
    assert a.target == "target" and a.num == 3
    assert a.param == ["limit=25", "sort=top"]


@pytest.mark.parametrize("platform,action", [("reddit", "transcript"), ("youtube", "posts"),
                                             ("instagram", "search"), ("tiktok", "user")])
def test_parser_rejects_action_not_in_platform(platform, action, capsys):
    parser = commands.build_parser()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["social", platform, action])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "not valid for platform" in err
    assert ", ".join(SOCIAL_ACTIONS[platform]) in err


@pytest.mark.parametrize("argv", [["social", "myspace", "search"],
                                  ["social", "reddit", "explode"],
                                  ["social", "reddit", "post", "--param", "oops"]])
def test_parser_rejects_bad_choices_and_bad_param(argv, capsys):
    parser = commands.build_parser()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(argv)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "invalid choice" in err or "expected key=value" in err


def test_list_prints_table_without_network(fake_http, capsys):
    code = call(["social", "--list"])
    out, err = capsys.readouterr()
    assert code == 0
    for platform, actions in SOCIAL_ACTIONS.items():
        assert platform in out
        for action in actions:
            assert action in out
    assert fake_http.calls == []


def test_social_json_envelope_and_args(fake_http, capsys, monkeypatch):
    seen = _stub(monkeypatch, {"results": [{"name": "spez", "karma": 1}], "mode": "monid-sft"})
    code = call(["social", "reddit", "user", "spez", "-n", "5",
                 "--param", "limit=25", "--param", "sort=top", "--json"])
    out, err = capsys.readouterr()
    assert code == 0
    env = json.loads(out)
    assert env["op"] == "social" and env["ok"] is True and env["provider"] == "monid"
    assert env["data"] == [{"name": "spez", "karma": 1}]
    assert "monid-sft" in err
    assert seen["platform"] == "reddit" and seen["action"] == "user" and seen["target"] == "spez"
    assert seen["num"] == 5
    assert seen["params"] == {"limit": "25", "sort": "top"}


def test_social_params_reach_adapter_as_raw_strings(fake_http, capsys, monkeypatch):
    seen = _stub(monkeypatch, {"results": [], "mode": "monid-sft"})
    code = call(["social", "instagram", "reels", "natgeo",
                 "--param", "cursor=12345", "--param", "flag=true", "--param", "rate=1.5", "--json"])
    capsys.readouterr()
    assert code == 0
    assert seen["params"] == {"cursor": "12345", "flag": "true", "rate": "1.5"}


def test_social_csv_out(fake_http, capsys, monkeypatch, tmp_path):
    _stub(monkeypatch, {"results": [{"name": "spez", "karma": 1}, {"name": "kn0thing", "karma": 2}],
                        "mode": "monid-sft"})
    dest = tmp_path / "users.csv"
    code = call(["social", "reddit", "user", "spez", "--out", str(dest)])
    out, err = capsys.readouterr()
    assert code == 0
    lines = dest.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "name,karma"
    assert "spez,1" in lines and "kn0thing,2" in lines
    assert out.strip() == ""
    assert f"# wrote {dest}" in err
    assert "# social via monid" in err


def test_social_missing_target_is_none(fake_http, capsys, monkeypatch):
    seen = _stub(monkeypatch, {"results": [], "mode": "monid-sft"})
    code = call(["social", "instagram", "reels", "--json"])
    out, _ = capsys.readouterr()
    assert code == 0
    assert json.loads(out)["data"] == []
    assert seen["target"] is None and seen["num"] is None and seen["params"] == {}


def test_social_all_failed_exits_2(fake_http, capsys, monkeypatch):
    _stub(monkeypatch, error=ProviderError("http", "boom", 500))
    code = call(["social", "youtube", "search", "x"])
    out, err = capsys.readouterr()
    assert code == 2
    assert "ALL PROVIDERS FAILED" in err
    assert "ALL PROVIDERS FAILED" not in out


def test_social_missing_key_uses_unavailable_reason(fake_http, capsys, monkeypatch):
    seen = _stub(monkeypatch, {"results": [{"x": 1}], "mode": "monid-sft"})
    import wscore.core as core
    monkeypatch.setitem(core.ENV, "MONID_API_KEY", "")
    monkeypatch.delenv("MONID_API_KEY", raising=False)
    code = call(["social", "reddit", "user", "spez", "-p", "monid", "--only"])
    out, err = capsys.readouterr()
    assert code == 2
    assert "MONID_API_KEY not set" in err
    assert seen == {}
    assert out.strip() == ""


def test_social_zero_max_cost_still_runs(fake_http, capsys, monkeypatch):
    _stub(monkeypatch, {"results": [{"n": 1}], "mode": "monid-sft"})
    code = call(["social", "x", "profile", "jack", "--max-cost", "0", "--json"])
    out, _ = capsys.readouterr()
    assert code == 0
    assert json.loads(out)["data"] == [{"n": 1}]


@pytest.mark.parametrize("argv", [["social", "-h"], ["social", "youtube", "search", "x", "-h"]])
def test_social_help_exits_zero(argv, capsys):
    code = call(argv)
    out, _ = capsys.readouterr()
    assert code == 0
    assert "usage:" in out
