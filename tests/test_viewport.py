"""set_viewport — resize, device emulation, reset; schema + runner wiring."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import fixture_url

from blackbox_mcp.testing import runner, schema
from blackbox_mcp.tools.assertion import assert_
from blackbox_mcp.tools.navigate import navigate
from blackbox_mcp.tools.session import reset_session
from blackbox_mcp.tools.viewport import set_viewport


async def _text(session, sel="#dims"):
    """The page's own readout. It is refreshed by a `resize` listener, which the
    browser fires asynchronously after set_viewport_size — so wait until the text
    agrees with the real inner size instead of reading it once (a race otherwise)."""
    await session.page.wait_for_function(
        "() => document.getElementById('dims').textContent.startsWith(innerWidth + 'x' + innerHeight)",
        timeout=3000)
    return await session.page.locator(sel).inner_text()


@pytest.fixture
async def page(session):
    await set_viewport(reset=True)
    await navigate(fixture_url("responsive.html"), "load")
    yield session
    await set_viewport(reset=True)


# ── resize ───────────────────────────────────────────────────────────────
async def test_resize_drives_the_media_query(page):
    assert (await assert_("element_visible", "#desktop"))["passed"]
    r = await set_viewport(480, 800)
    assert r["ok"] and r["viewport"] == {"width": 480, "height": 800}
    assert (await assert_("element_visible", "#mobile"))["passed"]
    assert not (await assert_("element_visible", "#desktop"))["passed"]
    assert (await _text(page)).startswith("480x800")


async def test_resize_survives_reset_session_and_reset_clears_it(page):
    await set_viewport(500, 700)
    await reset_session()
    await navigate(fixture_url("responsive.html"), "load")
    assert (await _text(page)).startswith("500x700")        # emulation is configuration
    r = await set_viewport(reset=True)
    assert r["ok"]
    await navigate(fixture_url("responsive.html"), "load")
    assert (await _text(page)).startswith("1280x720")


async def test_resize_applies_to_every_open_page(page):
    second = await page.page.context.new_page()
    await set_viewport(640, 480)
    assert second.viewport_size == {"width": 640, "height": 480}
    await second.close()


async def test_argument_validation(page):
    for kw in ({}, {"width": 400}, {"device": "iPhone 13", "width": 400, "height": 300},
               {"reset": True, "width": 400, "height": 300}):
        r = await set_viewport(**kw)
        assert not r["ok"], kw
    assert not (await set_viewport(50, 50))["ok"]           # out of range
    assert not (await set_viewport(99999, 800))["ok"]


# ── device emulation ─────────────────────────────────────────────────────
async def test_device_emulation_applies_ua_touch_and_scale(page):
    r = await set_viewport(device="iPhone 13")
    assert r["ok"] and r["is_mobile"] and r["has_touch"] and r["device_scale_factor"] == 3
    assert "about:blank" in r["note"]                       # honest about the reset
    assert page.page.url == "about:blank"
    await navigate(fixture_url("responsive.html"), "load")
    text = await _text(page)
    assert "touch=true" in text and "dpr=3" in text and "ua=iphone" in text
    assert (await assert_("element_visible", "#mobile"))["passed"]


async def test_device_survives_reset_session_then_reset_clears_it(page):
    await set_viewport(device="Pixel 7")
    await reset_session()
    await navigate(fixture_url("responsive.html"), "load")
    assert "touch=true" in await _text(page)
    await set_viewport(reset=True)
    await navigate(fixture_url("responsive.html"), "load")
    assert "touch=false" in await _text(page)


class _H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        data = b"<!DOCTYPE html><title>c</title><p id=x>ok</p>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Set-Cookie", "sid=abc123; Path=/")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


async def test_device_switch_keeps_login_cookies(session):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        await set_viewport(reset=True)
        await navigate(f"http://127.0.0.1:{srv.server_address[1]}/", "load")
        before = {c["name"] for c in await session._context.cookies()}
        assert "sid" in before
        await set_viewport(device="iPhone 13")
        after = {c["name"] for c in await session._context.cookies()}
        assert "sid" in after                              # login survives the context swap
    finally:
        srv.shutdown()
        await set_viewport(reset=True)


async def test_unknown_device_suggests_and_list_works(page):
    r = await set_viewport(device="iPhone 133")
    assert not r["ok"] and any("iPhone 13" in n for n in r["did_you_mean"])
    lst = await set_viewport(device="list")
    assert lst["ok"] and lst["count"] > 50 and "iPhone 13" in lst["devices"]


async def test_device_is_rejected_for_real_browser_modes(page, monkeypatch):
    monkeypatch.setattr(page, "_owns_context", lambda: False)
    r = await set_viewport(device="iPhone 13")
    assert not r["ok"] and "width/height" in r["error"]
    assert (await set_viewport(700, 500))["ok"]            # plain resize still works


async def test_reset_gives_a_real_browser_window_its_size_back(page, monkeypatch):
    """CDP and saved-profile modes keep their own window: a resize there must
    still be undone by reset."""
    monkeypatch.setattr(page, "_owns_context", lambda: False)     # their branch
    size = "[innerWidth, innerHeight]"
    before = await page.page.evaluate(size)
    await set_viewport(390, 700)
    await set_viewport(480, 800)          # go back to the first size, not the last
    assert (await set_viewport(reset=True))["ok"]
    assert await page.page.evaluate(size) == before


# ── scenario runner / schema / exporter ──────────────────────────────────
async def test_runner_executes_viewport_steps(session):
    steps = [
        {"action": "set_viewport", "device": "iPhone 13"},
        {"action": "navigate", "url": fixture_url("responsive.html"), "wait_until": "load"},
        {"action": "assert", "kind": "element_visible", "target": "#mobile"},
        {"action": "set_viewport", "reset": True},
        {"action": "navigate", "url": fixture_url("responsive.html"), "wait_until": "load"},
        {"action": "assert", "kind": "element_visible", "target": "#desktop"},
        {"action": "set_viewport", "width": 480, "height": 800},
        {"action": "assert", "kind": "element_visible", "target": "#mobile"},
    ]
    res = await runner.run(steps, name="vp")
    assert res["summary"]["failed"] == 0, res["steps"]
    assert "validation" not in res
    await set_viewport(reset=True)


async def test_runner_reports_an_unknown_device(session):
    res = await runner.run([{"action": "set_viewport", "device": "iPhone 133"}], name="vp-bad",
                           continue_on_fail=True)
    st = res["steps"][0]
    assert not st["passed"] and "iPhone 13" in st["ai_suggestion"]


def test_schema_rules():
    assert schema.validate_steps([{"action": "set_viewport", "width": 375, "height": 812}]) == []
    assert schema.validate_steps([{"action": "set_viewport", "device": "iPhone 13"}]) == []
    assert schema.validate_steps([{"action": "set_viewport", "reset": True}]) == []
    for bad in ({"action": "set_viewport"},
                {"action": "set_viewport", "width": 300},
                {"action": "set_viewport", "device": "x", "reset": True}):
        assert any(i["level"] == "error" for i in schema.validate_steps([bad])), bad
    types = schema.validate_steps([{"action": "set_viewport", "width": "wide", "height": 5,
                                    "reset": "yes"}])
    assert {i["field"] for i in types} >= {"width", "reset"}


def test_schema_warns_when_device_follows_navigate():
    steps = [{"action": "navigate", "url": "http://x"},
             {"action": "set_viewport", "device": "iPhone 13"}]
    issues = schema.validate_steps(steps)
    assert [i["level"] for i in issues] == ["warning"] and issues[0]["step"] == 2
    ok = schema.validate_steps([steps[1], steps[0]])          # device first: clean
    assert ok == []
    # plain resize after navigate is fine
    assert schema.validate_steps([steps[0], {"action": "set_viewport", "width": 400,
                                             "height": 600}]) == []


def test_exporter_maps_set_viewport():
    from blackbox_mcp.testing import export
    step, note = export.build_step("set_viewport", {"device": "iPhone 13"})
    assert step == {"action": "set_viewport", "device": "iPhone 13"} and note is None
