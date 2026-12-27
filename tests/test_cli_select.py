"""CLI scenario selection (--tag/--priority/--all/list) and merged parallel JUnit."""
from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest
from conftest import fixture_url

from blackbox_mcp import cli
from blackbox_mcp.config import CONFIG
from blackbox_mcp.testing import library, report

NAV = {"action": "navigate", "url": "http://x"}


def _steps(tag=None, priority=None):
    st = {"action": "assert", "kind": "url_contains", "target": "x"}
    if tag:
        st["tag"] = tag
    if priority:
        st["priority"] = priority
    return [NAV, st]


@pytest.fixture
def lib(tmp_path, monkeypatch):
    d = tmp_path / "scn"
    monkeypatch.setattr(library, "CONFIG", dataclasses.replace(CONFIG, scenario_dir=d))
    library.save("login", _steps("JIRA-1", "high"))
    library.save("search", _steps("JIRA-22", "low"))
    library.save("smoke_home", _steps("smoke", "critical"))
    library.save("untagged", _steps())
    return d


# ── pure matching ────────────────────────────────────────────────────────
def test_matches_semantics():
    s = _steps("JIRA-7", "High")
    assert cli._matches(s, ["jira-7"], None)                 # case-insensitive
    assert cli._matches(s, ["JIRA-*"], None)                 # glob
    assert not cli._matches(s, ["OTHER-*"], None)
    assert cli._matches(s, ["x", "JIRA-7"], None)            # any tag
    assert cli._matches(s, None, ["high"])
    assert not cli._matches(s, None, ["low"])
    assert cli._matches(s, ["JIRA-*"], ["high", "low"])      # tag AND priority
    assert not cli._matches(s, ["JIRA-*"], ["low"])
    assert cli._matches(_steps(), None, None)                # no filter → all
    assert not cli._matches(_steps(), ["any"], None)         # untagged never matches a tag filter


def test_matches_ignores_malformed_steps():
    assert not cli._matches([None, "x", {"action": "navigate"}], ["t"], None)


# ── list / collect ───────────────────────────────────────────────────────
def test_list_shows_labels_and_honours_filters(lib, capsys):
    assert cli.main(["list"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "login" in out and "tags=jira-1" in out and "priority=high" in out
    assert "untagged" in out

    assert cli.main(["list", "--tag", "JIRA-*"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "login" in out and "search" in out and "smoke_home" not in out
    assert "untagged" not in out

    assert cli.main(["list", "--priority", "critical", "--priority", "high"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "login" in out and "smoke_home" in out and "search" not in out


def test_list_with_no_match_says_so(lib, capsys):
    assert cli.main(["list", "--tag", "nope"]) == cli.EXIT_OK
    assert "no scenarios match" in capsys.readouterr().out


def test_collect_all_and_filter(lib, capsys):
    args = cli.argparse.Namespace(scenario=[], all=True, tag=["smoke"], priority=None)
    got = cli._collect(args)
    assert [n for _r, n, _s in got] == ["smoke_home"]
    assert "1/4 scenario(s) selected" in capsys.readouterr().out


def test_collect_errors(lib, capsys):
    # filter matching nothing must not turn a CI gate silently green
    args = cli.argparse.Namespace(scenario=[], all=True, tag=["typo"], priority=None)
    assert cli._collect(args) is None
    assert "no scenario matches" in capsys.readouterr().err
    # neither refs nor --all
    args = cli.argparse.Namespace(scenario=[], all=False, tag=None, priority=None)
    assert cli._collect(args) is None
    assert "--all" in capsys.readouterr().err


def test_run_exit_codes_for_selection_errors(lib):
    assert cli.main(["run", "--all", "--tag", "typo"]) == cli.EXIT_ERROR
    assert cli.main(["run"]) == cli.EXIT_ERROR


# ── real run: only the selected scenarios execute ────────────────────────
@pytest.mark.browser
def test_run_all_with_filter_executes_only_selected(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(report, "CONFIG",
                        dataclasses.replace(report.CONFIG, report_dir=tmp_path / "rep"))
    d = tmp_path / "scn"
    monkeypatch.setattr(library, "CONFIG", dataclasses.replace(CONFIG, scenario_dir=d))
    page = fixture_url("basic.html")
    ok = [{"action": "navigate", "url": page},
          {"action": "assert", "kind": "element_visible", "target": "css=form",
           "tag": "smoke", "priority": "high"}]
    bad = [{"action": "navigate", "url": page},
           {"action": "assert", "kind": "text_visible", "target": "없는텍스트XYZ",
            "tag": "slow"}]
    library.save("good", ok)
    library.save("broken", bad)            # would fail — must NOT run under --tag smoke
    junit = str(tmp_path / "j.xml")
    code = cli.main(["run", "--all", "--tag", "smoke", "--format", "json", "--junit", junit])
    out = capsys.readouterr().out
    assert code == cli.EXIT_OK, out
    assert "▶ good" in out and "▶ broken" not in out
    names = [s.get("name") for s in ET.parse(junit).getroot().findall("testsuite")]
    assert names == ["good"]


# ── merged parallel JUnit ────────────────────────────────────────────────
def _write_child(path, name, failed=0):
    res = {"name": name, "summary": {"total": 2, "passed": 2 - failed, "failed": failed,
                                     "skipped": 0, "pass_rate": 0.0},
           "steps": [{"step": 1, "action": "navigate", "passed": True, "duration_ms": 5},
                     {"step": 2, "action": "assert", "passed": not failed,
                      "actual": "boom", "severity": "error", "duration_ms": 7}]}
    cli._write_junit([res], str(path))


def test_merge_junit_combines_children_in_order(tmp_path, capsys):
    a, b = tmp_path / "0.xml", tmp_path / "1.xml"
    _write_child(a, "alpha")
    _write_child(b, "beta", failed=1)
    out = tmp_path / "merged.xml"
    cli._merge_junit([("alpha", str(a), 0), ("beta", str(b), 1)], str(out))
    suites = ET.parse(out).getroot().findall("testsuite")
    assert [s.get("name") for s in suites] == ["alpha", "beta"]
    assert suites[1].get("failures") == "1"
    assert suites[1].find("testcase[2]/failure") is not None


def test_merge_junit_never_drops_a_child_that_died(tmp_path):
    a = tmp_path / "0.xml"
    _write_child(a, "alpha")
    out = tmp_path / "merged.xml"
    # child 1 was killed by the watchdog (exit 2) and wrote nothing; child 2 garbage
    (tmp_path / "2.xml").write_text("<not xml", encoding="utf-8")
    cli._merge_junit([("alpha", str(a), 0), ("killed", str(tmp_path / "1.xml"), 2),
                      ("garbled", str(tmp_path / "2.xml"), 1)], str(out))
    suites = ET.parse(out).getroot().findall("testsuite")
    assert [s.get("name") for s in suites] == ["alpha", "killed", "garbled"]
    assert suites[1].get("failures") == "1"
    assert "watchdog" in ET.tostring(suites[1], encoding="unicode")
    assert "exit code 1" in ET.tostring(suites[2], encoding="unicode")


@pytest.mark.browser
def test_parallel_run_writes_one_merged_junit(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("REPORT_DIR", str(tmp_path / "rep"))     # children are subprocesses
    page = fixture_url("basic.html")
    refs = []
    for name, target in (("p_ok", "css=form"), ("p_bad", "css=#nope-missing")):
        f = tmp_path / f"{name}.json"
        f.write_text(json.dumps({"name": name, "steps": [
            {"action": "navigate", "url": page},
            {"action": "assert", "kind": "element_visible", "target": target}]}),
            encoding="utf-8")
        refs.append(str(f))
    junit = tmp_path / "merged.xml"
    code = cli.main(["run", *refs, "--parallel", "2", "--format", "json",
                     "--junit", str(junit)])
    assert code == cli.EXIT_FAILED                         # p_bad fails
    suites = ET.parse(junit).getroot().findall("testsuite")
    assert sorted(s.get("name") for s in suites) == ["p_bad", "p_ok"]
    by = {s.get("name"): s for s in suites}
    assert by["p_ok"].get("failures") == "0" and by["p_bad"].get("failures") == "1"


def test_output_survives_a_console_that_cannot_encode_it(tmp_path):
    """Redirected output on Windows uses the code page (cp1252), which has no
    Korean: a scenario name must not crash the command that prints it."""
    (tmp_path / "로그인.json").write_text(
        json.dumps({"name": "로그인", "steps": [NAV]}), encoding="utf-8")
    env = {**os.environ, "SCENARIO_DIR": str(tmp_path), "PYTHONIOENCODING": "cp1252"}

    proc = subprocess.run([sys.executable, "-m", "blackbox_mcp.cli", "list"],
                          env=env, capture_output=True, timeout=60)

    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert b"(1 steps)" in proc.stdout
