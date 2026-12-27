"""scrub_deep + URL-bearing report fields (pure — no browser).

Review O1: a resolved ${VAR} secret reached the model through read tools
(console / network / dialog / tab text), and the REPORT kept URLs carrying tokens
the app itself made up (OAuth `#access_token=`, a `?token=`) because scrub_record
only knew values the scenario had resolved.
"""
from __future__ import annotations

import dataclasses
import json

import pytest
from conftest import fixture_url

from blackbox_mcp.testing import report, secrets

SECRET = "Sup3r-secret-pw"


@pytest.fixture
def registered(monkeypatch):
    monkeypatch.setenv("LEAK_PW", SECRET)
    secrets.resolve("${LEAK_PW}")
    yield
    secrets.clear_registry()


# ── scrub_deep ───────────────────────────────────────────────────────────
def test_scrub_deep_reaches_every_string_in_nested_results(registered):
    out = secrets.scrub_deep({
        "text": f"typed:{SECRET}",
        "rows": [{"url": f"http://h/?t={SECRET}", "n": 3, "ok": True, "none": None},
                 (f"a {SECRET}", 1.5)],
        "nested": {"deep": {"deeper": [[f"x{SECRET}y"]]}},
    })
    assert SECRET not in repr(out)
    assert out["text"] == "typed:${LEAK_PW}"
    assert out["rows"][0] == {"url": "http://h/?t=${LEAK_PW}", "n": 3, "ok": True, "none": None}
    assert out["rows"][1] == ("a ${LEAK_PW}", 1.5)            # a tuple stays a tuple
    assert out["nested"]["deep"]["deeper"] == [["x${LEAK_PW}y"]]


def test_scrub_deep_scrubs_a_bare_string(registered):
    assert secrets.scrub_deep(f"- textbox: {SECRET}") == "- textbox: ${LEAK_PW}"


def test_scrub_deep_leaves_other_objects_and_keys_alone(registered):
    class Opaque:               # stands in for Image / anything that is not str/dict/list/tuple
        text = SECRET

    obj = Opaque()
    out = secrets.scrub_deep({SECRET: obj, "n": 7})
    assert out[SECRET] is obj and out["n"] == 7               # keys are not rewritten
    assert secrets.scrub_deep(obj) is obj


def test_scrub_deep_is_a_no_copy_no_op_when_nothing_is_registered():
    secrets.clear_registry()
    payload = {"text": SECRET, "rows": [SECRET]}
    assert secrets.scrub_deep(payload) is payload             # same object: no secrets → no work


def test_scrub_deep_is_idempotent(registered):
    once = secrets.scrub_deep({"t": f"a{SECRET}b"})
    assert secrets.scrub_deep(once) == once


# ── console locations ────────────────────────────────────────────────────
@pytest.mark.parametrize("loc, expected", [
    ("http://h/app.js?token=abc:12:5", "http://h/app.js?token=***:12:5"),
    ("file:///x/echo.html?token=abc:8", "file:///x/echo.html?token=***:8"),
    ("http://h/app.js:3:9", "http://h/app.js:3:9"),            # nothing sensitive → untouched
    ("http://h:8080/app.js:3", "http://h:8080/app.js:3"),
    ("", ""),
    (None, None),
])
def test_redact_location_keeps_the_position(loc, expected):
    assert secrets.redact_location(loc) == expected


# ── url_field / the navigation failure text ──────────────────────────────
def test_url_field_passes_non_urls_through_and_masks_credentials():
    assert secrets.url_field(None) is None and secrets.url_field("") == ""
    assert secrets.url_field(42) == 42
    assert secrets.url_field("http://h/p?token=AAA&q=1") == "http://h/p?token=***&q=1"
    assert secrets.url_field("http://h/p?q=1") == "http://h/p?q=1"


def test_navigation_failure_text_masks_the_url_it_quotes():
    """Measured (DESIGN §13): Playwright's goto error quotes the target URL verbatim,
    twice. The userinfo password, ?token= and ;jsessionid= must not survive in it."""
    from blackbox_mcp.tools.navigate import _failure_text

    url = "http://user:PassW0rd999@h:81/p;jsessionid=SessTok123456?token=TokTok123456&a=1"
    exc = RuntimeError(f'Page.goto: net::ERR_X at {url}\nCall log:\n'
                       f'  - navigating to "{url}", waiting until "load"\n')
    text = _failure_text(exc, url)
    for leaked in ("PassW0rd999", "SessTok123456", "TokTok123456"):
        assert leaked not in text
    assert text.count("user:***@h:81/p;jsessionid=***?token=***&a=1") == 2   # both quotes, rest readable
    assert text.startswith("RuntimeError: Page.goto: net::ERR_X at ")


def test_navigation_failure_text_is_untouched_when_the_url_has_no_credentials():
    from blackbox_mcp.tools.navigate import _failure_text

    exc = RuntimeError("Page.goto: net::ERR_NAME_NOT_RESOLVED at http://nope.invalid/x?page=2")
    assert _failure_text(exc, "http://nope.invalid/x?page=2") == f"RuntimeError: {exc}"
    assert _failure_text(exc, "") == f"RuntimeError: {exc}"      # an empty url must not mangle the text


# ── report records ───────────────────────────────────────────────────────
def _record(**over):
    rec = {"step": 1, "action": "navigate", "expected": "x", "actual": "y", "ai_reason": None,
           "ai_suggestion": None, "page_url": None, "raw": {}, "console_errors": [],
           "network_errors": [], "dialogs": []}
    rec.update(over)
    return rec


def test_scrub_record_masks_credentials_in_every_url_field():
    out = secrets.scrub_record(_record(
        page_url="http://h/cb?token=AAA#access_token=BBB&state=ok",
        network_errors=[{"url": "http://h/api?api_key=CCC&q=1", "status": 500}],
        console_errors=[{"text": "boom", "location": "http://h/app.js?session_id=DDD:4:2"}]))
    flat = repr(out)
    for leaked in ("AAA", "BBB", "CCC", "DDD"):
        assert leaked not in flat
    assert out["page_url"] == "http://h/cb?token=***#access_token=***&state=ok"   # rest is readable
    assert out["network_errors"][0] == {"url": "http://h/api?api_key=***&q=1", "status": 500}
    assert out["console_errors"][0]["location"] == "http://h/app.js?session_id=***:4:2"


def test_scrub_record_masks_the_url_in_a_url_assertion_only():
    url = "http://h/p?token=AAA"
    for kind in ("url_is", "url_contains"):
        out = secrets.scrub_record(_record(action="assert", raw={"kind": kind},
                                           expected=url, actual=url))
        assert out["actual"] == out["expected"] == "http://h/p?token=***"
    # a TEXT assertion's `actual` is page text, not a URL: it is not rewritten by name
    out = secrets.scrub_record(_record(action="assert", raw={"kind": "text_equals"},
                                       actual="see ?token=AAA", expected="see ?token=AAA"))
    assert out["actual"] == "see ?token=AAA"


def test_scrub_record_leaves_ordinary_urls_and_missing_fields_alone():
    out = secrets.scrub_record(_record(
        page_url="http://h/list?page=2&sort=name",
        network_errors=[{"url": "http://h/x", "status": 404}],
        console_errors=[{"text": "t", "location": None}]))
    assert out["page_url"] == "http://h/list?page=2&sort=name"
    assert out["network_errors"] == [{"url": "http://h/x", "status": 404}]
    assert out["console_errors"][0]["location"] is None
    assert secrets.scrub_record(_record(page_url=None))["page_url"] is None


def test_scrub_record_still_scrubs_resolved_secrets_everywhere(registered):
    out = secrets.scrub_record(_record(
        page_url=f"http://h/p/{SECRET}", actual=f"got {SECRET}",
        network_errors=[{"url": f"http://h/q/{SECRET}"}],
        console_errors=[{"text": f"t {SECRET}", "location": f"http://h/{SECRET}.js:1"}],
        dialogs=[{"message": f"hi {SECRET}"}]))
    assert SECRET not in repr(out)


def test_mask_step_redacts_credentials_in_an_authored_url():
    out = secrets.mask_step({"action": "navigate", "url": "http://h/login?token=AAA&next=%2F"})
    assert out["url"] == "http://h/login?token=***&next=%2F"
    out = secrets.mask_step({"action": "expect_popup", "trigger": "#a",
                             "expect_url": "http://h/cb#access_token=BBB"})
    assert out["expect_url"] == "http://h/cb#access_token=***"
    assert secrets.mask_step({"action": "navigate", "url": "http://h/ok?page=1"})["url"] \
        == "http://h/ok?page=1"


# ── end to end: the report a scenario actually writes ─────────────────────
@pytest.fixture
def report_dir(tmp_path, monkeypatch):
    cfg = dataclasses.replace(report.CONFIG, report_dir=tmp_path)
    monkeypatch.setattr(report, "CONFIG", cfg)
    return tmp_path


def _url_fields(step: dict) -> dict[str, list]:
    """Every URL-bearing field of one report step, by name."""
    return {
        "page_url": [step.get("page_url")],
        "raw.url": [(step.get("raw") or {}).get("url")],
        "network_errors[].url": [e.get("url") for e in step.get("network_errors") or []],
        "console_errors[].location": [e.get("location") for e in step.get("console_errors") or []],
        "assert actual/expected": ([step.get("actual"), step.get("expected")]
                                   if (step.get("raw") or {}).get("kind") == "url_contains" else []),
    }


async def test_report_url_fields_never_carry_credentials_the_app_made_up(session, report_dir):
    """A real page puts credentials in its own URLs — an OAuth `#access_token=`, a
    `?token=` it was opened with, a request it fires with the typed value. None of
    that is a scenario `${VAR}`, so the resolved-secret scrub never sees it; the
    report must still not keep it (it is written to disk and shared)."""
    from blackbox_mcp.tools.scenario import run_scenario

    entry, typed = "urlTok123456", "typedVal789012"
    res = await run_scenario(
        [{"action": "navigate", "url": fixture_url("echo_secret.html") + f"?token={entry}",
          "wait_until": "load"},
         {"action": "interact", "type": "type", "selector": "#pw", "value": typed},
         {"action": "wait", "ms": 600},
         {"action": "assert", "kind": "url_contains", "target": "echo_secret"}],
        name="echoes_credentials", continue_on_fail=True, report_format="all")

    fields = {f"step{s['step']}.{k}": v for s in res["steps"] for k, v in _url_fields(s).items()}
    flat = json.dumps(fields, ensure_ascii=False)
    # the page was opened with ?token=…, then the app echoed what was typed into
    # the fragment and into a failing request: all of it masked, in every step
    assert entry not in flat and typed not in flat, flat
    # …but only the VALUES: the report is still readable evidence
    net = [u for k, v in fields.items() if k.endswith(".network_errors[].url") for u in v]
    assert any(u.endswith("/ping?token=***") for u in net), net
    pages = [u for k, v in fields.items() if k.endswith(".page_url") for u in v]
    assert any(u and u.endswith("?token=***#access_token=***") for u in pages), pages
    # and the files that were actually written
    for kind, path in res["report_files"].items():
        text = open(path, encoding="utf-8").read()
        assert entry not in text, f"{kind} report kept the URL credential"


async def test_report_keeps_ordinary_urls_verbatim(session, report_dir):
    """Negative control: masking is by credential NAME — a plain query string and a
    harmless fragment are evidence and must survive untouched."""
    from blackbox_mcp.tools.scenario import run_scenario

    url = fixture_url("basic.html") + "?page=2&sort=name#section"
    res = await run_scenario(
        [{"action": "navigate", "url": url, "wait_until": "load"},
         {"action": "assert", "kind": "url_contains", "target": "page=2"}],
        name="plain_urls", report_format="json")
    assert [s["page_url"] for s in res["steps"]] == [url, url]
    assert res["steps"][1]["actual"] == url


async def test_a_failed_navigation_reports_the_url_without_its_credentials(session, report_dir):
    """The goto failure text lands in the step's `actual` and in the saved files."""
    from blackbox_mcp.tools.scenario import run_scenario

    bad = "http://user:PassW0rd999@127.0.0.1:9/p;jsessionid=SessTok123456?token=NavTok123456&a=1"
    res = await run_scenario([{"action": "navigate", "url": bad, "wait_until": "load"}],
                             name="bad_nav", report_format="all")
    step = res["steps"][0]
    assert step["passed"] is False
    for text in (json.dumps(res, ensure_ascii=False, default=str),
                 *(open(p, encoding="utf-8").read() for p in res["report_files"].values())):
        for leaked in ("PassW0rd999", "SessTok123456", "NavTok123456"):
            assert leaked not in text, leaked
    assert "token=***&a=1" in step["actual"]                     # still says what failed
