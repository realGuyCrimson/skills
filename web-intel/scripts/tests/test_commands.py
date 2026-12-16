"""Offline tests for wintel.commands: shared parser guards and the `wi job` handle check."""
import pytest

from wintel import commands


def test_max_cost_rejects_non_finite_and_negative_values(capsys):
    parser = commands.build_parser()
    for bad in ("nan", "inf", "-1", "-0.01", "abc"):
        with pytest.raises(SystemExit) as exc:
            parser.parse_args(["scholar", "search", "x", "--max-cost", bad])
        assert exc.value.code == 2
        assert "--max-cost must be a non-negative number" in capsys.readouterr().err


def test_max_cost_keeps_zero_and_positive_values():
    parser = commands.build_parser()
    assert parser.parse_args(["scholar", "search", "x", "--max-cost", "0"]).max_cost == 0
    assert parser.parse_args(["scholar", "search", "x", "--max-cost", "1.25"]).max_cost == 1.25


def test_job_handle_rejects_an_unsafe_id_before_any_request(fake_http, capsys):
    with pytest.raises(SystemExit) as exc:
        commands.main(["job", "tinyfish-agent:r1/../../wallet"])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "invalid job id" in err
    assert fake_http.calls == []
