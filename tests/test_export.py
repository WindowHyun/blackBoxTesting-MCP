"""Recorded flow → scenario (testing/export, recorder.scenario_steps,
save_recorded_as_scenario). Secrets must never reach the scenario file."""
from __future__ import annotations

import dataclasses
import importlib
import inspect
import json

import pytest
from conftest import fixture_url

from blackbox_mcp import tools
from blackbox_mcp.testing import export, recorder, schema
from blackbox_mcp.testing import library as lib_store
from blackbox_mcp.tools import _registry


@pytest.fixture(autouse=True)
def _fresh():
    recorder.reset()
    yield
    recorder.reset()


@pytest.fixture
def no_browser(monkeypatch):
    """run_and_record opportunistically calls get_session() (it tolerates
    failure). Pure tests must not start — and leak — a real Chromium through it:
    a leaked global session is bound to a dead event loop and breaks the next
    browser test with TargetClosedError."""
    async def boom():
        raise RuntimeError("no browser in a pure test")
    monkeypatch.setattr("blackbox_mcp.browser.get_session", boom)


# ── structural guards ────────────────────────────────────────────────────
def test_every_recordable_tool_is_exportable_or_explicitly_unsupported():
    """A tool added to RECORDABLE must say how it exports (or that it can't) —
    otherwise interactive flows silently lose it from saved scenarios."""
    for name in recorder.RECORDABLE:
        assert name in export._FIELDS or name in export.UNSUPPORTED, name


def test_export_field_map_matches_the_scenario_schema():
    """Every step the exporter can emit must be a valid step for the runner."""
    for tool_name, (action, fmap) in export._FIELDS.items():
        spec = schema.SPECS[action]
        allowed = set(spec.required) | set(spec.optional)
        stray = set(fmap.values()) - allowed
        assert not stray, f"{tool_name}: fields not accepted by '{action}': {stray}"
        # and every REQUIRED step field is reachable from some tool kwarg
        assert set(spec.required) <= set(fmap.values()), tool_name


def test_every_parameter_of_an_exportable_tool_is_exported():
    """A tool that gains a parameter (expect_dialog's ``timeout_ms``) would
    otherwise lose it from saved scenarios without a word, and the replay would
    behave differently from the recorded run."""
    for module in tools._TOOL_MODULES:          # tool imports are lazy
        importlib.import_module(f"blackbox_mcp.tools.{module}")
    params = {p.name or p.fn.__name__: set(inspect.signature(p.fn).parameters) - {"ctx"}
              for p in _registry._PENDING}
    # The runner takes its own screenshot and has no full_page option.
    exempt = {("screenshot", "full_page")}
    for tool_name, (_action, fmap) in export._FIELDS.items():
        missing = {(tool_name, p) for p in params[tool_name] - set(fmap)} - exempt
        assert not missing, f"parameters not exported: {sorted(missing)}"


def test_unsupported_tools_are_reported_not_dropped():
    step, note = export.build_step("dismiss_banners", {})
    assert step is None and note
    step, note = export.build_step("get_console_logs", {})
    assert step is None and note


# ── mapping ──────────────────────────────────────────────────────────────
def test_names_are_translated_to_scenario_vocabulary():
    s, _ = export.build_step("interact", {"action": "click", "selector": "#a"})
    assert s == {"action": "interact", "type": "click", "selector": "#a"}
    s, _ = export.build_step("assert_", {"kind": "url_is", "target": "x"})
    assert s == {"action": "assert", "kind": "url_is", "target": "x"}
    s, _ = export.build_step("expect_dialog", {"action": "dismiss", "trigger": "#t"})
    assert s == {"action": "expect_dialog", "dialog_action": "dismiss", "trigger": "#t"}


def test_only_passed_arguments_are_exported():
    s, _ = export.build_step("navigate", {"url": "http://x"})
    assert s == {"action": "navigate", "url": "http://x"}      # no wait_until default
    s, _ = export.build_step("screenshot", {"full_page": True})
    assert s == {"action": "screenshot"}


# ── secrets ──────────────────────────────────────────────────────────────
def test_env_placeholders_are_preserved():
    s, _ = export.build_step("interact", {"action": "type", "selector": "testid=password",
                                          "value": "${APP_PW}"}, sensitive=True)
    assert s["value"] == "${APP_PW}"


def test_literal_secret_becomes_a_placeholder_and_never_hits_the_step():
    s, _ = export.build_step("interact", {"action": "type", "selector": "testid=password",
                                          "value": "hunter2-pass"})
    assert s["value"] == "${PASSWORD}"
    assert "hunter2" not in json.dumps(s)


def test_opaque_selector_uses_the_runtime_sensitive_verdict():
    s, _ = export.build_step("interact", {"action": "type", "selector": "#p",
                                          "value": "hunter2-pass"}, sensitive=True)
    assert s["value"].startswith("${") and "hunter2" not in json.dumps(s)
    plain, _ = export.build_step("interact", {"action": "type", "selector": "#q",
                                              "value": "노트북"}, sensitive=False)
    assert plain["value"] == "노트북"                      # not over-masked


def test_distinct_literals_get_distinct_names_and_same_literal_is_stable():
    a1, _ = export.build_step("interact", {"action": "type", "selector": "#password",
                                           "value": "alpha-pass"})
    b, _ = export.build_step("interact", {"action": "type", "selector": "#password",
                                          "value": "bravo-pass"})
    a2, _ = export.build_step("interact", {"action": "type", "selector": "#password",
                                           "value": "alpha-pass"})
    assert (a1["value"], b["value"], a2["value"]) == (
        "${PASSWORD}", "${PASSWORD_2}", "${PASSWORD}")
    tok, _ = export.build_step("interact", {"action": "type", "selector": "#api-token",
                                            "value": "t0k3n-value"})
    assert tok["value"] == "${TOKEN}"


def test_non_writing_actions_keep_their_value():
    s, _ = export.build_step("interact", {"action": "click", "selector": "#password-reset",
                                          "value": "x"}, sensitive=True)
    assert s["value"] == "x"          # click is not a credential write


@pytest.mark.parametrize("key", ["Enter", "Tab", "Control+a"])
def test_a_key_press_is_not_a_typed_value(key):
    """"Press Enter on the password field" replayed as a variable would not run."""
    s, _ = export.build_step("interact", {"action": "press", "selector": "#password",
                                          "value": key}, sensitive=True)
    assert s["value"] == key


def test_a_single_character_pressed_into_a_password_field_is_still_hidden():
    s, _ = export.build_step("interact", {"action": "press", "selector": "#password",
                                          "value": "k"}, sensitive=True)
    assert s["value"] == "${PASSWORD}"


def test_reset_forgets_name_assignments():
    export.build_step("interact", {"action": "type", "selector": "#pw", "value": "one-pass"})
    export.build_step("interact", {"action": "type", "selector": "#pw", "value": "two-pass"})
    export.reset()
    s, _ = export.build_step("interact", {"action": "type", "selector": "#pw",
                                          "value": "three-pass"})
    assert s["value"] == "${PASSWORD}"


def test_resolved_secret_in_other_fields_is_scrubbed(monkeypatch):
    from blackbox_mcp.testing import secrets
    monkeypatch.setenv("API_TOKEN", "abcdef123456")
    secrets.resolve("${API_TOKEN}")                 # registers the resolved value
    s, _ = export.build_step("navigate", {"url": "http://x/?t=abcdef123456"})
    assert "abcdef123456" not in s["url"] and "${API_TOKEN}" in s["url"]


def test_referenced_vars_in_first_seen_order():
    steps = [{"action": "navigate", "url": "${BASE}/a"},
             {"action": "interact", "type": "type", "selector": "#p", "value": "${PW}"},
             {"action": "navigate", "url": "${BASE}/b"}]
    assert export.referenced_vars(steps) == ["BASE", "PW"]


# ── recorder integration (no browser: run_and_record tolerates no session) ──
async def _call(name, result=None, exc=None, **kwargs):
    async def fn(**kw):
        if exc:
            raise exc
        return result
    try:
        await recorder.run_and_record(name, fn, (), kwargs)
    except Exception:
        pass


async def test_recorder_builds_scenario_and_excludes_failed_by_default(no_browser):
    await _call("navigate", {"status": 200, "title": "t", "url": "u"}, url="http://x")
    await _call("interact", {"ok": False, "error": "nope"}, action="click", selector="#bad")
    await _call("interact", {"ok": True, "resolved_by": "css", "detail": "clicked"},
                action="click", selector="#good")
    await _call("assert_", {"passed": False, "kind": "url_is", "target": "z"},
                kind="url_is", target="z")
    await _call("dismiss_banners", {"ok": True, "dismissed": []})

    steps, skipped = recorder.scenario_steps()
    assert [s["selector"] for s in steps if s["action"] == "interact"] == ["#good"]
    assert [s["action"] for s in steps] == ["navigate", "interact"]
    reasons = {k["step"]: k["reason"] for k in skipped}
    assert "실패" in reasons[2] and "실패" in reasons[4] and "지원" in reasons[5]

    steps_all, skipped_all = recorder.scenario_steps(include_failed=True)
    assert [s["action"] for s in steps_all] == ["navigate", "interact", "interact", "assert"]
    assert [k["step"] for k in skipped_all] == [5]                # only the unsupported one


async def test_exceptions_are_recorded_as_failed_not_exported(no_browser):
    await _call("navigate", exc=RuntimeError("boom"), url="http://x")
    steps, skipped = recorder.scenario_steps()
    assert steps == [] and len(skipped) == 1


async def test_scenario_capture_never_holds_the_plaintext_secret(no_browser):
    await _call("interact", {"ok": True, "sensitive": True, "detail": "typed"},
                action="type", selector="#pw", value="hunter2-pass")
    assert "hunter2" not in json.dumps(recorder._SCENARIO)
    assert "hunter2" not in json.dumps(recorder.steps())          # report side too


async def test_reset_clears_the_scenario_twin(no_browser):
    await _call("navigate", {"status": 200}, url="http://x")
    recorder.reset()
    assert recorder.scenario_steps() == ([], [])


# ── the tool ─────────────────────────────────────────────────────────────
@pytest.fixture
def scenario_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(lib_store, "CONFIG",
                        dataclasses.replace(lib_store.CONFIG, scenario_dir=tmp_path))
    return tmp_path


async def test_tool_saves_lists_env_vars_and_respects_overwrite(scenario_dir, monkeypatch,
                                                                  no_browser):
    from blackbox_mcp.tools.recorded import save_recorded_as_scenario

    monkeypatch.delenv("PASSWORD", raising=False)
    await _call("navigate", {"status": 200}, url="http://x")
    await _call("interact", {"ok": True, "sensitive": True}, action="type",
                selector="#pw", value="hunter2-pass")

    r = await save_recorded_as_scenario("flow")
    assert r["ok"] and r["steps"] == 2
    assert r["env_vars"] == [{"name": "PASSWORD", "set": False}]
    assert "PASSWORD" in r["note"] and "저장되지 않습니다" in r["note"]
    saved = (scenario_dir / "flow.json").read_text(encoding="utf-8")
    assert "hunter2" not in saved and "${PASSWORD}" in saved
    assert lib_store.load("flow")[1]["value"] == "${PASSWORD}"
    assert r["validation"]["errors"] == 0                          # only the unset-env warning

    again = await save_recorded_as_scenario("flow")
    assert again["ok"] is False and again["exists"] is True
    assert (await save_recorded_as_scenario("flow", overwrite=True))["ok"] is True

    monkeypatch.setenv("PASSWORD", "x")
    await _call("assert_", {"passed": True, "kind": "url_is", "target": "t"},
                kind="url_is", target="t")
    r2 = await save_recorded_as_scenario("flow2")
    assert r2["env_vars"] == [{"name": "PASSWORD", "set": True}] and "note" not in r2


async def test_tool_with_nothing_recorded_explains_save_report_resets(scenario_dir):
    from blackbox_mcp.tools.recorded import save_recorded_as_scenario

    r = await save_recorded_as_scenario("empty")
    assert r["ok"] is False and "save_report" in r["error"]


def test_tool_registered_and_offered_to_the_host_llm():
    import blackbox_mcp.tools as tools
    tools._import_all()
    from blackbox_mcp.tools import _prompts
    from blackbox_mcp.tools._registry import _PENDING

    assert "save_recorded_as_scenario" in {p.name or p.fn.__name__ for p in _PENDING}
    assert "save_recorded_as_scenario" in _prompts._only()
    assert "save_recorded_as_scenario" in _prompts._FINISH     # told to call it BEFORE save_report


# ── real round trip: chat flow → scenario file → rerun green ─────────────
async def test_roundtrip_record_save_rerun(session, scenario_dir, monkeypatch):
    from blackbox_mcp.testing import runner
    from blackbox_mcp.tools.assertion import assert_
    from blackbox_mcp.tools.interact import interact
    from blackbox_mcp.tools.navigate import navigate
    from blackbox_mcp.tools.recorded import save_recorded_as_scenario

    url = fixture_url("login_roundtrip.html")
    rec = recorder.run_and_record
    await rec("navigate", navigate, (), {"url": url})
    await rec("interact", interact, (), {"action": "type", "selector": "#u", "value": "alice"})
    # a literal password typed in chat; "#p" is opaque, only the element reveals it
    await rec("interact", interact, (), {"action": "type", "selector": "#p",
                                         "value": "hunter2-pass"})
    await rec("interact", interact, (), {"action": "click", "selector": "#bad-guess"})
    await rec("interact", interact, (), {"action": "click", "selector": "#go"})
    await rec("assert_", assert_, (), {"kind": "text_visible", "target": "환영합니다"})

    saved = await save_recorded_as_scenario("login_flow")
    assert saved["ok"] and saved["steps"] == 5                      # bad click left out
    assert [k["reason"] for k in saved["skipped"]] == ["실패한 호출 (include_failed=True로 포함 가능)"]
    text = (scenario_dir / "login_flow.json").read_text(encoding="utf-8")
    assert "hunter2" not in text, text
    assert "${SECRET}" in text            # opaque selector → generic name

    # rerun the SAVED file with only the env var provided → green
    monkeypatch.setenv("SECRET", "hunter2-pass")
    res = await runner.run(lib_store.load("login_flow"), name="login_flow")
    assert res["summary"]["failed"] == 0, res["steps"]
    assert "validation" not in res                                   # exporter output is schema-clean

    # and without it the scenario fails loudly instead of passing wrongly
    monkeypatch.delenv("SECRET")
    res2 = await runner.run(lib_store.load("login_flow"), name="login_flow", continue_on_fail=True)
    assert res2["summary"]["failed"] >= 1
    assert any("SECRET" in (st.get("ai_suggestion") or "") for st in res2["steps"])


async def test_var_keyword_functions_are_flattened(no_browser):
    """A tool declared with **kwargs must still export by parameter name."""
    async def fn(**kw):
        return {"ok": True}
    await recorder.run_and_record("interact", fn, (), {"action": "click", "selector": "#a"})
    assert recorder.scenario_steps()[0] == [
        {"action": "interact", "type": "click", "selector": "#a"}]


async def test_positional_arguments_are_bound_by_name(no_browser):
    async def interact(action, selector, value=None):
        return {"ok": True}
    await recorder.run_and_record("interact", interact, ("click", "#a"), {})
    assert recorder.scenario_steps()[0][0]["selector"] == "#a"


def test_short_credential_words_match_as_whole_words_only():
    for sel, want in (("#pw", "PASSWORD"), ("input[name=pw2]", "SECRET"),
                      ("#user-pin", "PIN"), ("#shipping", "SECRET"),
                      ("#비밀번호", "PASSWORD"), ("#otp-code", "OTP")):
        s, _ = export.build_step("interact", {"action": "type", "selector": sel,
                                              "value": "some-literal"}, sensitive=True)
        assert s["value"] == "${" + want + "}", (sel, s["value"])
        export.reset()
