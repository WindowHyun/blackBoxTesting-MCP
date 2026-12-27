"""Accessibility audit: axe-core engine, heuristic fallback, per-page collection."""
from __future__ import annotations

import dataclasses
import json
from collections import Counter

import pytest
from conftest import fixture_url

from blackbox_mcp import config
from blackbox_mcp.testing import a11y, recorder, report, runner
from blackbox_mcp.tools import a11y as a11y_tool
from blackbox_mcp.tools.navigate import navigate

axe_available = a11y.axe_script() is not None
needs_axe = pytest.mark.skipif(not axe_available, reason="axe-playwright-python not installed")


@pytest.fixture
def report_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(report, "CONFIG", dataclasses.replace(report.CONFIG, report_dir=tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def _fresh():
    recorder.reset()
    yield
    recorder.reset()


async def _go(name):
    await navigate(fixture_url(name), "load")


# ── pure ─────────────────────────────────────────────────────────────────
def test_tag_parsing():
    assert config._as_tags(None) == config._DEFAULT_A11Y_TAGS
    assert config._as_tags("  ") == config._DEFAULT_A11Y_TAGS
    assert config._as_tags("wcag2a, best-practice,") == ("wcag2a", "best-practice")


def test_axe_path_honours_explicit_setting(monkeypatch, tmp_path):
    js = tmp_path / "axe.min.js"
    js.write_text("/*! axe v9.9.9 */ window.axe={}", encoding="utf-8")
    monkeypatch.setattr(a11y, "CONFIG", dataclasses.replace(config.CONFIG, axe_js=str(js)))
    a11y._script_cache.clear()
    assert a11y.axe_path() == js and a11y.engine_name() == "axe-core 9.9.9"
    # an explicit-but-missing file must NOT silently fall back to the extra
    monkeypatch.setattr(a11y, "CONFIG",
                        dataclasses.replace(config.CONFIG, axe_js=str(tmp_path / "nope.js")))
    assert a11y.axe_path() is None and a11y.engine_name() == "heuristic"
    a11y._script_cache.clear()


def test_normalise_axe_shape():
    viol = [{"id": "label", "impact": "critical", "help": "Form elements must have labels",
             "helpUrl": "https://x/y", "nodes": [{"target": ["#q"], "html": "<input id=q>"},
                                                 {"target": ["#r"], "html": "<input id=r>"}]}]
    f = a11y._normalise_axe(viol, "http://h/p?token=abc")[0]
    assert f["type"] == "label" and f["tag"] == "input" and f["target"] == "#q"
    assert f["nodes"] == 2 and f["impact"] == "critical" and f["source"] == "axe"
    assert "abc" not in f["page_url"]                      # credential-named query masked


# ── axe engine ───────────────────────────────────────────────────────────
@needs_axe
async def test_axe_finds_real_wcag_defects_worst_first(session):
    await _go("a11y_bad.html")
    findings, engine = await a11y.audit(session.page)
    assert engine.startswith("axe-core ")
    types = {f["type"] for f in findings}
    assert {"image-alt", "button-name", "link-name", "label", "color-contrast"} <= types
    impacts = [f["impact"] for f in findings]
    order = ["critical", "serious", "moderate", "minor"]
    assert impacts == sorted(impacts, key=order.index)       # worst first
    label = next(f for f in findings if f["type"] == "label")
    assert label["target"] == "#q" and label["tag"] == "input"
    assert label["help_url"].startswith("https://") and label["source"] == "axe"


@needs_axe
async def test_axe_selector_scope_and_tags(session):
    await _go("a11y_bad.html")
    scoped, _ = await a11y.audit(session.page, selector="#scope")
    assert {f["type"] for f in scoped} == {"image-alt", "button-name"}   # nothing outside #scope
    default, _ = await a11y.audit(session.page)
    best, _ = await a11y.audit(session.page, tags=["best-practice"])
    assert "page-has-heading-one" not in {f["type"] for f in default}    # WCAG-only default
    assert "page-has-heading-one" in {f["type"] for f in best}


@needs_axe
async def test_clean_page_has_no_findings(session):
    await _go("a11y_clean.html")
    assert (await a11y.audit(session.page))[0] == []


async def test_blank_page_is_skipped(session):
    await session.page.goto("about:blank")
    assert (await a11y.audit(session.page))[0] == []


# ── fallback ─────────────────────────────────────────────────────────────
async def test_heuristic_fallback_when_axe_is_absent(session, monkeypatch):
    monkeypatch.setattr(a11y, "axe_script", lambda: None)
    await _go("a11y_bad.html")
    findings, engine = await a11y.audit(session.page)
    assert engine == "heuristic"
    assert {"img-missing-alt", "control-missing-label"} <= {f["type"] for f in findings}
    assert all(f["source"] == "heuristic" for f in findings)
    out = await a11y_tool.check_accessibility()
    assert out["engine"] == "heuristic" and "접근성 문제 없음" in out["note"]       # not-checked warning


async def test_engine_failure_falls_back_instead_of_raising(session, monkeypatch):
    monkeypatch.setattr(a11y, "axe_script", lambda: "throw new Error('boom')")
    await _go("a11y_bad.html")
    findings, engine = await a11y.audit(session.page)
    assert engine == "heuristic" and findings


_NAMED = """
<form>
  <label>Name <input></label>
  <span id=addr>Address</span><input aria-labelledby=addr>
  <input title=Phone><input type=submit><input type=reset><input type=button value=Go>
  <input type=image alt=Send><label for=s>Size</label><select id=s><option>S</option></select>
</form>
<button aria-labelledby=addr></button><button title=Close></button>
<a href="/h"><img src=h.png alt=Home></a>
"""
_UNNAMED = """
<input><input><label><select><option>S</option></select></label><textarea></textarea>
<button></button><button></button><input type=button>
<img src="/chart.png?token=app-made-998877"><img src="/chart.png?token=app-made-998877">
"""


async def test_heuristic_accepts_every_way_an_element_is_named(session, monkeypatch):
    monkeypatch.setattr(a11y, "axe_script", lambda: None)
    await session.page.set_content(_NAMED)
    assert (await a11y.audit(session.page))[0] == []


async def test_heuristic_counts_each_unnamed_element(session, monkeypatch):
    monkeypatch.setattr(a11y, "axe_script", lambda: None)
    await session.page.set_content(_UNNAMED)
    kept = await a11y.A11yCollector().finish(session.page)
    assert Counter(f["type"] for f in kept) == {
        "control-missing-label": 4, "no-accessible-name": 3, "img-missing-alt": 2}
    assert len({f["target"] for f in kept}) == len(kept)     # says which element
    assert "app-made-998877" not in json.dumps(kept)         # an image address may hold a token


async def test_heuristic_stays_inside_the_selector(session, monkeypatch):
    monkeypatch.setattr(a11y, "axe_script", lambda: None)
    await session.page.set_content(
        "<input name=outside><section class=part><input name=inside></section>"
        "<input class=part name=itself>")
    found, _ = await a11y.audit(session.page, selector=".part")
    assert [f["name"] for f in found] == ["inside", "itself"]


@pytest.mark.parametrize("selector", ["#nothing-here", "text=Save"])
async def test_a_selector_that_matches_nothing_is_an_error(session, selector):
    """It used to fail inside axe and come back as a whole-page heuristic audit."""
    await _go("a11y_bad.html")
    out = await a11y_tool.check_accessibility(selector=selector)
    assert out["ok"] is False and "selector" in out["error"]


# ── tool ─────────────────────────────────────────────────────────────────
@needs_axe
async def test_check_accessibility_tool(session):
    await _go("a11y_bad.html")
    out = await a11y_tool.check_accessibility()
    assert out["ok"] and out["total"] == len(out["findings"]) and "note" not in out
    assert out["by_impact"].get("critical", 0) >= 3
    assert out["engine"].startswith("axe-core")


# ── per-page collection in the runner ────────────────────────────────────
@needs_axe
async def test_runner_final_page_only_by_default(session, report_dir):
    steps = [{"action": "navigate", "url": fixture_url("a11y_p1.html"), "wait_until": "load"},
             {"action": "navigate", "url": fixture_url("a11y_p2.html"), "wait_until": "load"},
             {"action": "navigate", "url": fixture_url("a11y_clean.html"), "wait_until": "load"}]
    res = await runner.run(steps, name="final-only", a11y_each_page=False)
    assert res["a11y_findings"] == []                  # the broken pages were never audited
    assert res["a11y_engine"].startswith("axe-core")


@needs_axe
async def test_runner_each_page_collects_every_page(session, report_dir):
    steps = [{"action": "navigate", "url": fixture_url("a11y_p1.html"), "wait_until": "load"},
             {"action": "navigate", "url": fixture_url("a11y_p2.html"), "wait_until": "load"},
             {"action": "navigate", "url": fixture_url("a11y_clean.html"), "wait_until": "load"}]
    res = await runner.run(steps, name="each", a11y_each_page=True)
    by_page = {(f["page_url"].rsplit("/", 1)[-1], f["type"]) for f in res["a11y_findings"]}
    assert ("a11y_p1.html", "image-alt") in by_page
    assert ("a11y_p2.html", "label") in by_page
    assert not any(p == "a11y_clean.html" for p, _ in by_page)


@needs_axe
async def test_page_reached_by_click_is_audited_too(session, report_dir):
    steps = [{"action": "navigate", "url": fixture_url("a11y_p1.html"), "wait_until": "load"},
             {"action": "interact", "type": "click", "selector": "text=다음"},
             {"action": "interact", "type": "click", "selector": "text=끝"}]
    res = await runner.run(steps, name="click-nav", a11y_each_page=True)
    types_by_page = {(f["page_url"].rsplit("/", 1)[-1], f["type"]) for f in res["a11y_findings"]}
    assert ("a11y_p2.html", "label") in types_by_page      # reached via click, not navigate


@needs_axe
async def test_same_page_is_not_reported_twice(session, report_dir):
    steps = [{"action": "navigate", "url": fixture_url("a11y_p2.html"), "wait_until": "load"},
             {"action": "wait", "ms": 10}]
    res = await runner.run(steps, name="dedupe", a11y_each_page=True)
    labels = [f for f in res["a11y_findings"] if f["type"] == "label"]
    assert len(labels) == 1                              # per-page audit + final audit merged


# ── interactive recorder / save_report ───────────────────────────────────
@needs_axe
async def test_recorder_collects_per_page_and_save_report_attaches_it(session, report_dir):
    from blackbox_mcp.tools.savereport import save_report
    recorder._A11Y.each_page = True
    rec = recorder.run_and_record
    await rec("navigate", navigate, (), {"url": fixture_url("a11y_p2.html"),
                                         "wait_until": "load"})
    await rec("navigate", navigate, (), {"url": fixture_url("a11y_clean.html"),
                                         "wait_until": "load"})
    out = await save_report(report_format="json")
    assert out["ok"], out
    import json
    data = json.loads(next(report_dir.glob("*.json")).read_text(encoding="utf-8"))
    assert any(f["type"] == "label" for f in data["a11y_findings"])
    assert data["a11y_engine"].startswith("axe-core")


# ── report rendering ─────────────────────────────────────────────────────
def _result(findings, engine):
    return {"name": "r", "steps": [], "summary": report.summarize([]),
            "a11y_findings": findings, "a11y_engine": engine, "meta": {}}


def test_report_renders_axe_details_and_escapes_page_content(report_dir):
    f = [{"type": "label", "tag": "input", "name": "Form elements must have labels",
          "impact": "critical", "target": "#q\"><script>alert(1)</script>", "nodes": 3,
          "page_url": "http://h/p", "source": "axe"}]
    md = report._render_markdown(_result(f, "axe-core 4.14.1"))
    assert "**critical**" in md and "`label`" in md and "×3" in md and "axe-core 4.14.1" in md
    html_doc = report._render_html(_result(f, "axe-core 4.14.1"), report_dir)
    assert "<script>alert(1)</script>" not in html_doc          # escaped, not executable
    assert "[critical]" in html_doc and "axe-core 4.14.1" in html_doc


def test_report_warns_when_only_the_heuristic_ran(report_dir):
    f = [{"type": "img-missing-alt", "tag": "img", "info": "x.png", "source": "heuristic"}]
    md = report._render_markdown(_result(f, "heuristic"))
    assert "axe-core 미설치" in md
    assert "axe-core 미설치" in report._render_html(_result(f, "heuristic"), report_dir)


def test_a_heuristic_audit_with_no_findings_still_says_it_was_heuristic(report_dir):
    """Silence reads as a clean full audit; only three checks ran."""
    result = _result([], "heuristic")
    assert "axe-core 미설치" in report._render_markdown(result)
    assert "axe-core 미설치" in report._render_html(result, report_dir)


@pytest.mark.parametrize("engine", ["axe-core 4.14.1", ""])
def test_no_findings_from_axe_or_no_audit_adds_no_section(report_dir, engine):
    result = _result([], engine)
    assert "접근성 발견" not in report._render_markdown(result)
    assert "접근성 발견" not in report._render_html(result, report_dir)
