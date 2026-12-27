"""Scenario step validation (testing/schema.py) and its integrations.

Pure-logic tests run in the fast lane (no browser); the runner integration test
carries the ``session`` fixture and is auto-marked ``browser``.
"""
from __future__ import annotations

import dataclasses
import inspect
import json
import pathlib
import re

import pytest

from blackbox_mcp import cli
from blackbox_mcp.testing import library as lib_store
from blackbox_mcp.testing import report, runner, schema

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _by(issues, level=None, field=None):
    return [i for i in issues
            if (level is None or i["level"] == level)
            and (field is None or i["field"] == field)]


# ── drift guards: the spec table must track the runner ───────────────────
def test_every_runner_action_has_a_spec():
    """The runner is the source of truth for which actions exist. An action
    added there without a spec would be reported as "unknown action" by the
    validator (a false error on a valid scenario)."""
    src = inspect.getsource(runner._dispatch_resolved)
    actions = set(re.findall(r'action == "([a-z_]+)"', src))
    for group in re.findall(r"action in \(([^)]*)\)", src):
        actions |= set(re.findall(r'"([a-z_]+)"', group))
    assert actions, "failed to extract runner actions — update this test"
    missing = actions - set(schema.SPECS)
    assert not missing, f"runner actions without a schema spec: {sorted(missing)}"


def test_every_spec_action_is_runnable():
    """The other direction: a spec for an action the runner can't run would
    bless a scenario that fails with 'unknown action'."""
    src = inspect.getsource(runner._dispatch_resolved)
    for action in schema.SPECS:
        assert f'"{action}"' in src, f"spec '{action}' has no runner branch"


def test_required_fields_match_the_runner_guard():
    """runner._required lists what it checks before dispatch; the spec must
    require at least those."""
    for action, keys in {"navigate": ["url"], "interact": ["selector"],
                         "assert": ["kind", "target"]}.items():
        assert set(keys) <= set(schema.SPECS[action].required)


def test_runner_reads_no_key_the_spec_does_not_know():
    """The third direction of drift: a runner branch reads a new optional key
    (expect_dialog's ``timeout_ms``) and the spec is not told, so --strict
    refuses a valid scenario while claiming the key is ignored."""
    src = inspect.getsource(runner._dispatch_resolved)
    heads = list(re.finditer(r'(?:if|elif) action (?:== "([a-z_]+)"|in \(([^)]*)\)):', src))
    assert heads, "failed to extract runner branches — update this test"
    for head, following in zip(heads, [*heads[1:], None]):
        body = src[head.end(): following.start() if following else len(src)]
        actions = [head.group(1)] if head.group(1) else re.findall(r'"([a-z_]+)"', head.group(2))
        read = set(re.findall(r'step(?:\.get\(|\[)"([a-z_0-9]+)"', body))
        for action in actions:
            spec = schema.SPECS[action]
            unknown = read - set(spec.required) - set(spec.optional) - set(schema._COMMON)
            assert not unknown, f"'{action}' reads keys its spec lacks: {sorted(unknown)}"


def test_bundled_example_scenarios_are_clean():
    """No false positives on the scenarios we ship: no errors, and no
    unknown-key warnings (unset ${VAR} warnings are environment-dependent)."""
    files = [ROOT / "examples/defect-lab/scenario.json",
             *sorted((ROOT / "examples/saucedemo").glob("*.json"))]
    assert files
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        issues = schema.validate_steps(data["steps"] if isinstance(data, dict) else data)
        bad = [i for i in issues
               if i["level"] == "error" or "알 수 없는 필드" in i["message"]]
        assert not bad, f"{f.name}: {bad}"


# ── what it catches ──────────────────────────────────────────────────────
def test_typo_in_optional_key_is_flagged_with_a_suggestion():
    issues = schema.validate_steps(
        [{"action": "navigate", "url": "http://x", "expect_staus": 404}])
    warn = _by(issues, "warning", "expect_staus")
    assert len(warn) == 1 and "expect_status" in warn[0]["message"]
    assert warn[0]["step"] == 1 and warn[0]["action"] == "navigate"


def test_retry_typo_is_flagged():
    issues = schema.validate_steps(
        [{"action": "assert", "kind": "url_is", "target": "x", "retyr": 2}])
    assert "retry" in _by(issues, "warning", "retyr")[0]["message"]


def test_unknown_action_suggests_closest():
    issues = schema.validate_steps([{"action": "naviage", "url": "x"}])
    assert issues[0]["level"] == "error" and "navigate" in issues[0]["message"]


def test_missing_action_and_non_object_step():
    assert _by(schema.validate_steps([{"url": "x"}]), "error", "action")
    assert schema.validate_steps(["navigate"])[0]["level"] == "error"


def test_missing_required_fields():
    assert _by(schema.validate_steps([{"action": "navigate"}]), "error", "url")
    assert _by(schema.validate_steps([{"action": "expect_popup"}]), "error", "trigger")
    assert _by(schema.validate_steps([{"action": "mock_route"}]), "error", "pattern")


def test_enum_values_are_checked_with_suggestion():
    nav = schema.validate_steps(
        [{"action": "navigate", "url": "x", "wait_until": "networkidel"}])
    assert "networkidle" in _by(nav, "error", "wait_until")[0]["message"]
    act = schema.validate_steps(
        [{"action": "interact", "type": "clik", "selector": "#a"}])
    assert "click" in _by(act, "error", "type")[0]["message"]
    kind = schema.validate_steps(
        [{"action": "assert", "kind": "text_visble", "target": "x"}])
    assert "text_visible" in _by(kind, "error", "kind")[0]["message"]


def test_type_checks():
    # int field given a string: runner would compare "404" == 404 → never equal
    assert _by(schema.validate_steps(
        [{"action": "navigate", "url": "x", "expect_status": "404"}]),
        "error", "expect_status")
    # bool is not an int
    assert _by(schema.validate_steps(
        [{"action": "wait", "ms": True}]), "error", "ms")
    # mock body must be a string (a dict would blow up at run time)
    issue = _by(schema.validate_steps(
        [{"action": "mock_route", "pattern": "**/a", "body": {"a": 1}}]),
        "error", "body")[0]
    assert "직렬화" in issue["message"]


def test_retry_accepts_numeric_string_but_not_garbage():
    """runner._as_retry tolerates "2"; garbage silently means 0 retries."""
    ok = schema.validate_steps(
        [{"action": "assert", "kind": "url_is", "target": "x", "retry": "2"}])
    assert not _by(ok, field="retry")
    bad = schema.validate_steps(
        [{"action": "assert", "kind": "url_is", "target": "x", "retry": "many"}])
    assert _by(bad, "error", "retry")


def test_cross_field_rules():
    # value-requiring interact types
    for t in ("type", "type_keys", "select", "press", "upload"):
        assert _by(schema.validate_steps(
            [{"action": "interact", "type": t, "selector": "#a"}]), "error", "value"), t
    assert not _by(schema.validate_steps(
        [{"action": "interact", "type": "click", "selector": "#a"}]), field="value")
    # wait needs ms or selector
    assert schema.validate_steps([{"action": "wait"}])[0]["level"] == "error"
    assert not schema.validate_steps([{"action": "wait", "ms": 10}])
    # count needs a numeric expected, else it can never pass
    assert _by(schema.validate_steps(
        [{"action": "assert", "kind": "count", "target": ".r"}]), "error", "expected")
    assert _by(schema.validate_steps(
        [{"action": "assert", "kind": "count", "target": ".r", "expected": "many"}]),
        "error", "expected")
    assert not schema.validate_steps(
        [{"action": "assert", "kind": "count", "target": ".r", "expected": "3"}])


def test_underscore_keys_are_comments():
    """generate_scenario's own kit carries "_note" — copying it must not warn."""
    assert not schema.validate_steps(
        [{"action": "interact", "type": "click", "selector": "#a", "_note": "hi"}])


def test_assert_underscore_alias_and_flow_keys_are_allowed():
    assert not schema.validate_steps(
        [{"action": "assert_", "kind": "url_is", "target": "x",
          "tag": "REQ-1", "priority": "high", "retry": 1}])


def test_unset_env_var_warns_by_name_only(monkeypatch):
    monkeypatch.delenv("SCHEMA_TEST_UNSET", raising=False)
    monkeypatch.setenv("SCHEMA_TEST_SET", "s3cr3t-value")
    issues = schema.validate_steps(
        [{"action": "navigate", "url": "${SCHEMA_TEST_UNSET}/${SCHEMA_TEST_SET}"}])
    warn = _by(issues, "warning")
    assert len(warn) == 1 and "SCHEMA_TEST_UNSET" in warn[0]["message"]
    assert "SCHEMA_TEST_SET" not in warn[0]["message"]
    assert "s3cr3t-value" not in json.dumps(issues)


def test_scenario_level_errors_never_raise():
    assert schema.validate_steps("nope")[0]["level"] == "error"
    assert schema.validate_steps(None)[0]["level"] == "error"
    assert schema.validate_steps([])[0]["level"] == "error"


def test_clean_scenario_has_no_issues():
    assert schema.validate_steps([
        {"action": "navigate", "url": "https://example.com", "wait_until": "load"},
        {"action": "interact", "type": "type", "selector": "testid=e", "value": "a"},
        {"action": "assert", "kind": "text_visible", "target": "ok"},
        {"action": "screenshot"}, {"action": "reset_session"},
    ]) == []


def test_counts_and_format():
    issues = schema.validate_steps(
        [{"action": "navigate", "url": "x", "bogus": 1}, {"action": "nope"}])
    assert schema.counts(issues) == {"errors": 1, "warnings": 1}
    assert schema.as_validation(issues)["issues"] == issues
    assert all(schema.format_issue(i).startswith(("✗", "!")) for i in issues)


# ── integrations ─────────────────────────────────────────────────────────
async def test_runner_records_validation_without_changing_the_verdict(session):
    """A typo'd key is reported, but the step still runs and passes exactly as
    it would have — validation is informational unless --strict."""
    res = await runner.run([{"action": "wait", "ms": 1, "tiemout_ms": 5}],
                           name="schema_probe")
    assert res["summary"]["failed"] == 0
    val = res["validation"]
    assert val["warnings"] == 1 and val["errors"] == 0
    assert "timeout_ms" in val["issues"][0]["message"]


async def test_runner_omits_validation_key_when_clean(session):
    res = await runner.run([{"action": "wait", "ms": 1}], name="schema_clean")
    assert "validation" not in res


async def test_validate_scenario_tool():
    from blackbox_mcp.tools.validate import validate_scenario

    ok = await validate_scenario([{"action": "navigate", "url": "x"}])
    assert ok == {"ok": True, "errors": 0, "warnings": 0, "issues": []}
    bad = await validate_scenario([{"action": "navigate"}])
    assert bad["ok"] is False and bad["errors"] == 1


async def test_save_scenario_saves_but_reports_issues(tmp_path, monkeypatch):
    from blackbox_mcp.tools.library import save_scenario

    monkeypatch.setattr(lib_store, "CONFIG",
                        dataclasses.replace(lib_store.CONFIG, scenario_dir=tmp_path))
    r = await save_scenario("draft", [{"action": "navigate", "url": "x", "bogus": 1}])
    assert r["ok"] is True                       # a draft is still worth keeping
    assert r["validation"]["warnings"] == 1
    clean = await save_scenario("clean", [{"action": "navigate", "url": "x"}])
    assert "validation" not in clean


async def test_run_scenario_strict_aborts_before_running():
    from blackbox_mcp.tools.scenario import run_scenario

    out = await run_scenario([{"action": "navigate", "url": "x", "bogus": 1}],
                             strict=True, save_report=False)
    assert out["ok"] is False and "nothing was run" in out["aborted"]
    assert out["validation"]["warnings"] == 1
    assert "summary" not in out                  # no browser, no run


def test_tool_registered_and_offered_to_the_host_llm():
    import blackbox_mcp.tools as tools
    tools._import_all()
    from blackbox_mcp.tools import _prompts
    from blackbox_mcp.tools._registry import _PENDING

    assert "validate_scenario" in {p.name or p.fn.__name__ for p in _PENDING}
    assert "validate_scenario" in _prompts._only()


# ── CLI ──────────────────────────────────────────────────────────────────
def _write(tmp_path, name, steps):
    p = tmp_path / name
    p.write_text(json.dumps({"name": name, "steps": steps}), encoding="utf-8")
    return str(p)


def test_cli_validate_exit_codes(tmp_path, capsys):
    clean = _write(tmp_path, "clean.json", [{"action": "navigate", "url": "x"}])
    warn = _write(tmp_path, "warn.json", [{"action": "navigate", "url": "x", "bogus": 1}])
    err = _write(tmp_path, "err.json", [{"action": "navigate"}])

    assert cli.main(["validate", clean]) == cli.EXIT_OK
    assert cli.main(["validate", warn]) == cli.EXIT_OK            # warnings allowed
    assert cli.main(["validate", warn, "--strict"]) == cli.EXIT_FAILED
    assert cli.main(["validate", err]) == cli.EXIT_FAILED
    # one bad scenario among several still fails the whole call
    assert cli.main(["validate", clean, err]) == cli.EXIT_FAILED

    out = capsys.readouterr().out
    assert "OK clean.json" in out and "WARN warn.json" in out and "FAIL err.json" in out
    assert "'url'" in out


def test_cli_validate_unloadable_is_an_error(tmp_path, capsys):
    bad = tmp_path / "broken.json"
    bad.write_text("{not json", encoding="utf-8")
    assert cli.main(["validate", str(bad)]) == cli.EXIT_ERROR


def test_cli_run_strict_refuses_without_launching_a_browser(tmp_path, capsys, monkeypatch):
    """--strict must stop BEFORE ensure_chromium()/asyncio.run — proven by making
    both blow up if reached."""
    import blackbox_mcp.bootstrap as bootstrap

    def boom(*a, **k):
        raise AssertionError("browser path reached under --strict")

    monkeypatch.setattr(bootstrap, "ensure_chromium", boom)
    monkeypatch.setattr(cli.asyncio, "run", boom)
    warn = _write(tmp_path, "warn.json", [{"action": "navigate", "url": "x", "bogus": 1}])
    assert cli.main(["run", warn, "--strict"]) == cli.EXIT_ERROR
    err = capsys.readouterr().err
    assert "nothing was run" in err and "bogus" in err


def test_cli_parallel_forwards_strict_to_children():
    """--strict on a --parallel run is enforced by each child process."""
    src = inspect.getsource(cli._run_parallel)
    assert '"--strict"' in src


# ── report rendering ─────────────────────────────────────────────────────
def _result_with_issues(msg: str) -> dict:
    issues = [{"step": 1, "action": "navigate", "level": "warning",
               "field": "x", "message": msg}]
    return {"name": "n", "description": "",
            "summary": {"total": 1, "passed": 1, "failed": 0, "skipped": 0,
                        "pass_rate": 1.0},
            "meta": {"os": "x", "python": "3", "playwright": "1", "browser": "c",
                     "headless": True, "started_at": "t", "duration_ms": 1},
            "steps": [{"step": 1, "action": "navigate", "passed": True,
                       "duration_ms": 1, "screenshot": None, "ai_reason": "",
                       "console_errors": [], "network_errors": [], "dialogs": []}],
            "validation": schema.as_validation(issues)}


def test_markdown_report_lists_schema_issues():
    md = report._render_markdown(_result_with_issues("필드 'bogus' 무시"))
    assert "시나리오 스키마 점검" in md and "필드 'bogus' 무시" in md


def test_html_report_has_schema_chapter_and_escapes_it():
    x = "<script>alert(1)</script>"
    html = report._render_html(_result_with_issues(x), pathlib.Path("/tmp"))
    assert "시나리오 스키마 점검" in html
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_reports_without_validation_are_unchanged():
    res = _result_with_issues("x")
    res.pop("validation")
    assert "스키마" not in report._render_markdown(res)
    assert "스키마" not in report._render_html(res, pathlib.Path("/tmp"))


@pytest.mark.parametrize("fmt", ["json"])
def test_validation_survives_json_roundtrip(tmp_path, monkeypatch, fmt):
    monkeypatch.setattr(report, "CONFIG",
                        dataclasses.replace(report.CONFIG, report_dir=tmp_path))
    files = report.save(_result_with_issues("m"), formats=fmt)
    data = json.loads(pathlib.Path(files["json"]).read_text(encoding="utf-8"))
    assert data["validation"]["warnings"] == 1
