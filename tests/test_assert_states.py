"""assert_ element-state kinds + timeout_ms auto-retry (real browser, file:// fixture)."""
from __future__ import annotations

import pytest
from conftest import fixture_url

from blackbox_mcp.testing import runner, schema
from blackbox_mcp.tools.assertion import _KINDS, NEEDS_EXPECTED, assert_
from blackbox_mcp.tools.navigate import navigate


@pytest.fixture
async def page(session):
    await navigate(fixture_url("assert_states.html"), "load")
    return session


async def _ok(kind, target, expected=None, **kw):
    r = await assert_(kind, target, expected, **kw)
    return r["passed"], r


# ── element state ────────────────────────────────────────────────────────
async def test_enabled_disabled(page):
    assert (await _ok("disabled", "#go"))[0] and not (await _ok("enabled", "#go"))[0]
    assert (await _ok("enabled", "#ok"))[0] and not (await _ok("disabled", "#ok"))[0]


async def test_checked_unchecked(page):
    assert (await _ok("checked", "#agree"))[0] and not (await _ok("unchecked", "#agree"))[0]
    assert (await _ok("unchecked", "#news"))[0] and not (await _ok("checked", "#news"))[0]


async def test_value_is_exact(page):
    assert (await _ok("value_is", "#name", "홍길동"))[0]
    ok, r = await _ok("value_is", "#name", "홍길")
    assert not ok and r["actual"] == "홍길동"            # exact, not substring


async def test_text_equals_normalises_whitespace_but_is_exact(page):
    assert (await _ok("text_equals", "#msg", "안녕 하세요 세계"))[0]
    ok, r = await _ok("text_equals", "#msg", "안녕")
    assert not ok and "안녕" in r["actual"]
    assert not (await _ok("text_equals", "#msg", "안녕 하세요 세계!"))[0]


async def test_attribute_value_and_presence(page):
    assert (await _ok("attribute", "#lnk", "href=/docs"))[0]
    assert (await _ok("attribute", "#lnk", "data-kind=nav"))[0]
    assert (await _ok("attribute", "#lnk", "data-kind"))[0]            # presence
    ok, r = await _ok("attribute", "#lnk", "target")
    assert not ok and r["actual"] == "(없음)"
    assert not (await _ok("attribute", "#lnk", "href=/other"))[0]


async def test_attribute_value_may_contain_equals(page):
    from blackbox_mcp.browser import get_session
    s = await get_session()
    await s.page.evaluate("document.getElementById('lnk').setAttribute('href','/a?x=1&y=2')")
    assert (await _ok("attribute", "#lnk", "href=/a?x=1&y=2"))[0]


async def test_hidden_kinds(page):
    assert (await _ok("element_hidden", "#late"))[0]          # display:none
    assert (await _ok("element_hidden", "#nope-missing"))[0]  # absent counts as hidden
    assert not (await _ok("element_hidden", "#ok"))[0]
    assert (await _ok("text_hidden", "지연 결과"))[0]
    assert not (await _ok("text_hidden", "확인"))[0]


async def test_missing_element_fails_fast_with_a_reason(page):
    import time
    t0 = time.monotonic()
    ok, r = await _ok("enabled", "#does-not-exist")
    assert not ok and "찾을 수 없음" in r["actual"]
    assert time.monotonic() - t0 < 5                      # never Playwright's 30s wait


async def test_wrong_element_type_reports_instead_of_raising(page):
    ok, r = await _ok("checked", "#msg")                  # a <p> is not checkable
    assert not ok and "검사 불가" in r["actual"]
    ok, r = await _ok("value_is", "#msg", "x")            # not an input
    assert not ok and "검사 불가" in r["actual"]


async def test_expected_required_is_reported(page):
    for kind in ("text_equals", "value_is", "attribute"):
        ok, r = await _ok(kind, "#name")
        assert not ok and "expected가 필요" in r["actual"]


async def test_value_is_masks_by_target_name_not_only_by_input_type(page):
    """interact masks a credential-NAMED field even when it is type=text; the
    assertion on the same field must not echo the value (or the expectation) in
    clear — review H5."""
    ok, r = await _ok("value_is", "#otp", "482913-otp")
    assert ok and r["actual"] == "***" and r["expected"] == "***" and r["sensitive"] is True
    ok, r = await _ok("value_is", "#otp", "000000")
    assert not ok and "482913" not in str(r) and "000000" not in str(r)


async def test_attribute_masks_credential_named_attributes_only(page):
    ok, r = await _ok("attribute", "#plain", "data-token=tok-abc-123456")
    assert ok and r["actual"] == "***" and r["expected"] == "***" and r["sensitive"] is True
    ok, r = await _ok("attribute", "#plain", "data-token=nope")
    assert not ok and "tok-abc" not in str(r)
    ok, r = await _ok("attribute", "#plain", "data-token")                 # presence form
    assert ok and r["actual"] == "***"
    # an ordinary attribute of an ordinary field stays readable evidence …
    ok, r = await _ok("attribute", "#plain", "placeholder=note")
    assert ok and r["actual"] == "note" and "sensitive" not in r
    # … and so does the `type` of a PASSWORD input (only its value is secret)
    ok, r = await _ok("attribute", "#pw", "type=password")
    assert ok and r["actual"] == "password" and "sensitive" not in r
    # the value attribute of a credential field is secret
    ok, r = await _ok("attribute", "#pw", "value=hunter2-pass")
    assert ok and r["actual"] == "***" and "hunter2" not in str(r)
    # an absent credential-named attribute is not a secret: say so
    ok, r = await _ok("attribute", "#name", "data-secret")
    assert not ok and r["actual"] == "(없음)" and "sensitive" not in r


async def test_password_value_is_masked_in_the_result(page):
    ok, r = await _ok("value_is", "#pw", "hunter2-pass")
    assert ok
    assert r["actual"] == "***" and r["expected"] == "***" and r["sensitive"] is True
    ok, r = await _ok("value_is", "#pw", "wrong")
    assert not ok and "hunter2" not in str(r)              # a failing compare leaks nothing


# ── timeout_ms auto-retry ────────────────────────────────────────────────
async def test_without_timeout_a_late_result_fails_once(page):
    ok, r = await _ok("element_visible", "#late")
    assert not ok and "attempts" not in r                  # default: evaluate once


async def test_timeout_retries_until_it_appears(page):
    ok, r = await _ok("text_visible", "지연 결과", timeout_ms=3000)
    assert ok and r["attempts"] > 1 and 300 < r["waited_ms"] < 2500


async def test_timeout_waits_for_disappearance(page):
    ok, r = await _ok("text_hidden", "로딩 중", timeout_ms=3000)
    assert ok and r["attempts"] > 1


async def test_timeout_is_bounded_when_it_never_holds(page):
    ok, r = await _ok("text_visible", "영원히 안 나옴", timeout_ms=700)
    assert not ok and 600 <= r["waited_ms"] < 2500


async def test_retry_does_not_slow_an_immediate_pass(page):
    ok, r = await _ok("text_visible", "확인", timeout_ms=5000)
    assert ok and r["attempts"] == 1 and r["waited_ms"] < 1000


# ── scenario runner + schema ─────────────────────────────────────────────
async def test_runner_executes_new_kinds_and_timeout(page):
    steps = [
        {"action": "navigate", "url": fixture_url("assert_states.html"), "wait_until": "load"},
        {"action": "assert", "kind": "disabled", "target": "#go"},
        {"action": "assert", "kind": "value_is", "target": "#name", "expected": "홍길동"},
        {"action": "assert", "kind": "text_visible", "target": "지연 결과", "timeout_ms": 3000},
    ]
    res = await runner.run(steps, name="states")
    assert res["summary"]["failed"] == 0, res["steps"]
    assert "validation" not in res


async def test_runner_masks_a_credential_value_in_the_report(page, monkeypatch):
    monkeypatch.setenv("PWV", "hunter2-pass")
    steps = [{"action": "navigate", "url": fixture_url("assert_states.html"), "wait_until": "load"},
             {"action": "assert", "kind": "value_is", "target": "#pw", "expected": "${PWV}"}]
    res = await runner.run(steps, name="mask")
    assert res["summary"]["failed"] == 0
    import json
    assert "hunter2" not in json.dumps(res)


def test_schema_knows_every_kind_and_timeout():
    for kind in sorted(_KINDS):
        step = {"action": "assert", "kind": kind, "target": "#x"}
        if kind in NEEDS_EXPECTED:
            step["expected"] = "3" if kind == "count" else "a=b"
        assert schema.validate_steps([step]) == [], kind
    assert schema.validate_steps([{"action": "assert", "kind": "count", "target": "li",
                                   "expected": 2, "timeout_ms": 500}]) == []


def test_schema_requires_expected_for_value_kinds():
    for kind in ("text_equals", "value_is", "attribute", "count"):
        issues = schema.validate_steps([{"action": "assert", "kind": kind, "target": "#x"}])
        assert any(i["level"] == "error" and i["field"] == "expected" for i in issues), kind
    bad = schema.validate_steps([{"action": "assert", "kind": "enabled", "target": "#x",
                                  "timeout_ms": "soon"}])
    assert any(i["field"] == "timeout_ms" for i in bad)
