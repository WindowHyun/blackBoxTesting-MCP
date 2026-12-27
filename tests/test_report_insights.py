"""Run insights — slow steps, flaky steps (history across runs), trace link."""
from __future__ import annotations

import dataclasses
import json

import pytest

from blackbox_mcp.testing import report


@pytest.fixture
def report_dir(tmp_path, monkeypatch):
    cfg = dataclasses.replace(report.CONFIG, report_dir=tmp_path)
    monkeypatch.setattr(report, "CONFIG", cfg)
    return tmp_path


def _step(n, ms, action="assert", passed=True, **kw):
    return {"step": n, "action": action, "passed": passed, "duration_ms": ms, **kw}


def _result(steps, name="ins", **kw):
    ok = sum(1 for s in steps if s["passed"])
    return {"name": name, "steps": steps, "meta": {"started_at": "t"},
            "summary": {"total": len(steps), "passed": ok, "failed": len(steps) - ok,
                        "skipped": 0, "pass_rate": 1.0}, **kw}


# ── slow steps ────────────────────────────────────────────────────────────
def test_slow_needs_absolute_floor_and_relative_outlier():
    # fast run: a 30ms step among 5ms ones is relatively slow but below the floor
    assert report.compute_slow_steps(_result([_step(1, 5), _step(2, 5), _step(3, 30)])) == []
    # slow server: everything ~2s, nothing stands out
    assert report.compute_slow_steps(_result([_step(i, 2000) for i in range(1, 5)])) == []
    slow = report.compute_slow_steps(_result([_step(1, 50), _step(2, 60), _step(3, 4000)]))
    assert [x["step"] for x in slow] == [3] and slow[0]["share"] > 0.9


def test_slow_orders_worst_first_caps_and_ignores_skipped():
    steps = [_step(i, 10) for i in range(1, 4)]
    steps += [_step(10 + i, 2000 + i * 100) for i in range(8)]
    steps += [{"step": 99, "action": "assert", "passed": False, "skipped": True}]
    steps += [_step(i, 10) for i in range(30, 60)]     # keep the median low
    slow = report.compute_slow_steps(_result(steps))
    assert len(slow) == 5
    assert [x["duration_ms"] for x in slow] == sorted((x["duration_ms"] for x in slow), reverse=True)
    assert all(x["step"] != 99 for x in slow)
    assert report.compute_slow_steps(_result([_step(1, 9000)])) == []   # one step: no baseline


def test_slow_hints():
    steps = [_step(i, 10) for i in range(10, 20)] + [
             _step(3, 3000, "wait", raw={"ms": 3000}),
             _step(4, 6000, "navigate", raw={"url": "http://x", "wait_until": "networkidle"}),
             _step(5, 2500, "interact", retries=2)]
    by = {x["step"]: x for x in report.compute_slow_steps(_result(steps))}
    assert "wait(selector" in by[3]["hint"]
    assert "domcontentloaded" in by[4]["hint"] and by[4]["target"] == "http://x"
    assert "재시도 2회" in by[5]["hint"]


# ── flaky history ─────────────────────────────────────────────────────────
def test_flaky_from_history_classification():
    out = report._flaky_from_history({"1:navigate:aaaaaa": "pppp", "2:assert:bbbbbb": "ppfpf",
                                      "3:interact:cccccc": "pprp", "4:assert:dddddd": "ffff",
                                      "5:wait": "pfp"})            # old-format key still parses
    keys = {x["step"] for x in out}
    assert keys == {2, 3, 5}                   # all-pass / all-fail are not flaky
    assert {x["action"] for x in out} == {"assert", "interact", "wait"}
    first = out[0]
    assert first["step"] == 2 and first["flips"] == 3 and first["fails"] == 2
    assert [x for x in out if x["step"] == 3][0]["retried"] == 1


def test_history_persists_across_runs_and_flags_flake(report_dir):
    def run(second_ok, retries=0):
        steps = [_step(1, 5, "navigate"), _step(2, 5, "assert", passed=second_ok)]
        if retries:
            steps[0]["retries"] = retries
        return report.compute_regression(_result(steps))

    r1 = run(True)
    assert r1["flaky"]["steps"] == []
    r2 = run(False)
    assert [x["step"] for x in r2["flaky"]["steps"]] == [2]      # passed then failed
    r3 = run(True, retries=1)
    steps = {x["step"]: x for x in r3["flaky"]["steps"]}
    assert steps[2]["history"] == "pfp" and steps[1]["history"] == "ppr"
    hist = json.loads((report_dir / "history" / "ins.json").read_text(encoding="utf-8"))
    assert hist["step_history"][report._step_key(_step(2, 5))] == "pfp"


def test_history_window_is_capped(report_dir):
    for _ in range(report._HISTORY_WINDOW + 5):
        r = report.compute_regression(_result([_step(1, 5, "navigate"), _step(2, 5)]))
    hist = json.loads((report_dir / "history" / "ins.json").read_text(encoding="utf-8"))
    assert len(hist["step_history"][report._step_key(_step(2, 5))]) == report._HISTORY_WINDOW
    assert r["flaky"]["window"] == report._HISTORY_WINDOW


def test_unrelated_baseline_contributes_no_history(report_dir):
    report.compute_regression(_result([_step(1, 5, "navigate"), _step(2, 5, "assert", passed=False)]))
    # same name, entirely different flow → no step overlap → fresh history
    r = report.compute_regression(_result([_step(1, 5, "interact"), _step(2, 5, "wait")]))
    assert r["flaky"]["steps"] == []
    hist = json.loads((report_dir / "history" / "ins.json").read_text(encoding="utf-8"))
    assert hist["step_history"] == {report._step_key(_step(1, 5, "interact")): "p",
                                    report._step_key(_step(2, 5, "wait")): "p"}


def test_inserting_a_step_does_not_merge_histories(report_dir):
    """Review H9: history was keyed "index:action", so inserting a step shifted
    every later step onto its neighbour's history — the new always-passing step
    inherited #a's failures ("fffp") and the still-failing #a inherited #b's
    passes ("pppf"): both reported flaky."""
    def interact(n, sel, passed=True):
        return _step(n, 5, "interact", passed=passed, selector_input=sel,
                     raw={"action": "interact", "type": "click", "selector": sel})

    nav = _step(1, 5, "navigate", selector_input=None, raw={"url": "http://x"})
    for _ in range(3):         # old layout: #a (flaky: always fails), #b (rock solid)
        report.compute_regression(_result([nav, interact(2, "#a", passed=False),
                                           interact(3, "#b")]))
    # a new interact is inserted before #a: #a moves to index 3, #b to index 4
    r = report.compute_regression(_result([nav, interact(2, "#new"), interact(3, "#a", False),
                                           interact(4, "#b")]))
    flaky = {x["step"] for x in r["flaky"]["steps"]}
    assert flaky == set()                          # nobody inherited a neighbour's past
    hist = json.loads((report_dir / "history" / "ins.json").read_text(encoding="utf-8"))
    # only the untouched navigate keeps its 4 outcomes; every step whose index or
    # target changed starts over (conservative: no flake is ever inherited)
    assert sorted(len(h) for h in hist["step_history"].values()) == [1, 1, 1, 4]


def test_an_unchanged_step_keeps_its_history_when_a_value_changes(report_dir):
    """The fingerprint is over the target, not the typed value: re-running with a
    different password must not reset the step's history (and never hashes it)."""
    def typed(value):
        return _step(2, 5, "interact", passed=True, selector_input="#pw",
                     raw={"type": "type", "selector": "#pw", "value": value})
    nav = _step(1, 5, "navigate", raw={"url": "http://x"})
    report.compute_regression(_result([nav, typed("one")]))
    r = report.compute_regression(_result([nav, typed("two")]))
    hist = json.loads((report_dir / "history" / "ins.json").read_text(encoding="utf-8"))
    assert [len(h) for h in hist["step_history"].values()] == [2, 2]
    assert r["flaky"]["window"] == 2


def test_editing_a_request_assertion_starts_a_fresh_history():
    """It has no selector: the filters are what tell one assertion from another."""
    def request(url="/api/a", method="POST", body=None):
        return _step(2, 5, "assert_request", raw={
            "action": "assert_request", "url_contains": url, "method": method,
            "body_contains": body})
    base = report._step_key(request())
    assert report._step_key(request()) == base
    for edited in (request(url="/api/b"), request(method="PUT"), request(body="qty=2")):
        assert report._step_key(edited) != base


def test_skipped_steps_record_no_outcome(report_dir):
    first = [_step(1, 5, "navigate"), _step(2, 5, "assert", passed=False)]
    report.compute_regression(_result(first))
    skipped = [_step(1, 5, "navigate"),
               {"step": 2, "action": "assert", "passed": False, "skipped": True}]
    r = report.compute_regression(_result(skipped))
    hist = json.loads((report_dir / "history" / "ins.json").read_text(encoding="utf-8"))
    assert hist["step_history"][report._step_key(_step(2, 5))] == "f"   # not "ff": it never ran
    assert r["flaky"]["steps"] == []


# ── rendering ─────────────────────────────────────────────────────────────
def _with_insights():
    r = _result([_step(1, 5)])
    r["slow_steps"] = [{"step": 3, "action": "wait", "duration_ms": 4000, "share": 0.8,
                        "target": "<b>x</b>", "hint": "hint <i>"}]
    r["flaky"] = {"window": 3, "steps": [{"step": 2, "action": "assert<", "history": "pfp",
                                          "runs": 3, "fails": 1, "retried": 0, "flips": 2}]}
    return r


def test_markdown_renders_insights():
    md = report._render_markdown(_with_insights())
    assert "느린 스텝 (1)" in md and "4000 ms" in md and "80%" in md
    assert "불안정(flaky) 스텝 (1)" in md and "`pfp`" in md and "3회 중 실패 1회" in md


def test_markdown_omits_insights_when_empty():
    md = report._render_markdown(_result([_step(1, 5)]))
    assert "느린 스텝" not in md and "flaky" not in md


def test_html_insights_chapter_is_escaped(tmp_path):
    out = report._render_html(_with_insights(), tmp_path)
    assert "성능·안정성" in out
    assert "<b>x</b>" not in out and "&lt;b&gt;x&lt;/b&gt;" in out
    assert "assert&lt;" in out
    assert "hint <i>" not in out


def test_html_without_insights_has_no_chapter(tmp_path):
    assert "성능·안정성" not in report._render_html(_result([_step(1, 5)]), tmp_path)


def test_trace_is_linked_only_inside_report_dir(tmp_path):
    (tmp_path / "traces").mkdir()
    inside = tmp_path / "traces" / "x.zip"
    inside.write_bytes(b"z")
    r = _result([_step(1, 5)], trace=str(inside))
    out = report._render_html(r, tmp_path)
    assert 'href="traces/x.zip"' in out and "playwright show-trace" in out

    outside = tmp_path.parent / "elsewhere.zip"
    r2 = _result([_step(1, 5)], trace=str(outside))
    out2 = report._render_html(r2, tmp_path)
    assert "href=" not in out2.split("Trace", 1)[1].split("<br>", 1)[0]
    assert "elsewhere.zip" in out2
    assert "playwright show-trace" in report._render_markdown(r)
