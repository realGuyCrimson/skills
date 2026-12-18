"""Offline tests for Monid registration: provider list, chains, status and usage fallback."""
from wintel.commands import main
from wintel.registry import PRO_CHAINS, PRO_PROVIDERS
from wscore.core import DEFAULT_CHAINS


def _call(argv):
    try:
        main(argv)
    except SystemExit as e:
        return e.code
    return 0


def test_monid_in_pro_providers():
    assert "monid" in PRO_PROVIDERS
    assert PRO_PROVIDERS[-1] == "monid"


def test_monid_chains():
    assert PRO_CHAINS["social"] == ["monid"]
    assert PRO_CHAINS["people"][-1] == "monid"
    assert PRO_CHAINS["people_enrich"] == ["monid", "context", "exa", "firecrawl", "parallel"]
    assert DEFAULT_CHAINS["social"] == ["monid"]
    assert DEFAULT_CHAINS["people"][-1] == "monid"
    assert DEFAULT_CHAINS["people_enrich"] == PRO_CHAINS["people_enrich"]


def test_people_enrich_op_shares_people_adapters_and_pause_scope():
    from wintel.registry import OPS
    from wscore import core
    assert OPS["people_enrich"] == OPS["people"]
    assert core.pause_scope("monid", "people_enrich") == "monid:people"
    assert core.pause_scope("monid", "people") == "monid:people"


def test_people_enrich_chain_can_be_overridden_in_env(monkeypatch):
    from wscore import core
    monkeypatch.setitem(core.ENV, "WS_CHAIN_PEOPLE_ENRICH", "exa,monid")
    assert core.chain_for("people_enrich") == ["exa", "monid"]
    assert core.build_order("people_enrich", None, False) == ["exa", "monid"]


def test_status_lists_monid_and_social_order(fake_http, capsys):
    code = _call(["status"])
    out, _ = capsys.readouterr()
    assert code == 0
    lines = out.splitlines()
    monid_lines = [line for line in lines if line.startswith("monid ")]
    assert len(monid_lines) == 1
    assert "ready" in monid_lines[0] or "PAUSED" in monid_lines[0] or "skipped" in monid_lines[0]
    assert any(line.strip().startswith("social") and "monid" in line for line in lines)
    enrich_line = next(line for line in lines if line.strip().startswith("people_enrich"))
    assert "monid > context > exa > firecrawl > parallel" in enrich_line


def test_usage_falls_back_to_core_usage(fake_http, capsys, monkeypatch):
    import wscore.p_monid as p_monid
    import wscore.registry as wcore_registry
    assert wcore_registry.USAGE["monid"] is p_monid.usage
    monkeypatch.setattr(p_monid, "usage", lambda: ["free sft tier: 300 calls/day sentinel"])
    monkeypatch.setitem(wcore_registry.USAGE, "monid", p_monid.usage)
    code = _call(["usage", "monid"])
    out, _ = capsys.readouterr()
    assert code == 0
    assert "free sft tier: 300 calls/day sentinel" in out


def test_usage_no_args_lists_core_usage_providers(fake_http, capsys, monkeypatch):
    import wintel.commands as wc
    monkeypatch.setattr(wc, "USAGE", {"tinyfish": lambda: ["tinyfish sentinel"]})
    monkeypatch.setattr(wc, "CORE_USAGE", {"monid": lambda: ["monid sentinel"]})
    code = _call(["usage"])
    out, _ = capsys.readouterr()
    assert code == 0
    assert "tinyfish sentinel" in out
    assert "monid sentinel" in out
