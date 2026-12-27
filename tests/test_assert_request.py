"""assert_request / get_requests — against a real local HTTP server."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from blackbox_mcp.testing import runner, schema, secrets
from blackbox_mcp.tools.interact import interact
from blackbox_mcp.tools.navigate import navigate
from blackbox_mcp.tools.request import assert_request, get_requests

_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>req</title></head><body>
<button id="order" onclick="fetch('/api/orders',{method:'POST',
  headers:{'Content-Type':'application/json'},body:JSON.stringify({qty:2,item:'책'})})
  .then(r=>document.getElementById('out').textContent='주문 '+r.status)">주문</button>
<button id="login" onclick="fetch('/api/login?token=abc123xyz',{method:'POST',
  headers:{'Content-Type':'application/json'},
  body:JSON.stringify({user:'alice',password:'hunter2-pass'})})">로그인</button>
<button id="form" onclick="fetch('/api/form',{method:'POST',
  headers:{'Content-Type':'application/x-www-form-urlencoded'},
  body:'name=%ED%99%8D%EA%B8%B8%EB%8F%99&api_key=sekret-key-1'})">폼</button>
<button id="bad" onclick="fetch('/api/missing')">없는 API</button>
<button id="slow" onclick="setTimeout(()=>fetch('/api/late',{method:'POST'}),500)">지연</button>
<button id="noop">아무 일 없음</button>
<p id="out"></p></body></html>"""


class _H(BaseHTTPRequestHandler):
    def log_message(self, *a):  # silence
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/":
            self._send(200, _PAGE, "text/html; charset=utf-8")
        elif self.path.startswith("/api/ping"):
            self._send(200, "{}")
        else:
            self._send(404, '{"error":"nf"}')

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        self._send(201 if self.path.startswith("/api/orders") else 200, "{}")


@pytest.fixture(scope="module")
def base():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture
async def page(session, base):
    await navigate(base + "/", "load")
    return session


# ── matching ─────────────────────────────────────────────────────────────
async def test_post_with_status_and_body(page):
    await interact("click", "#order")
    r = await assert_request("/api/orders", method="POST", status=201, timeout_ms=3000)
    assert r["passed"] and r["matched"] == 1
    assert (await assert_request("/api/orders", body_contains='"qty":2', timeout_ms=3000))["passed"]
    assert (await assert_request("/api/orders", body_contains="책"))["passed"]


async def test_method_status_and_body_mismatch_fail_with_diagnostics(page):
    await interact("click", "#order")
    await assert_request("/api/orders", timeout_ms=3000)
    for kw in ({"method": "GET"}, {"status": 500}, {"body_contains": "qty:99"}):
        r = await assert_request("/api/orders", **kw)
        assert not r["passed"] and r["recent_requests"], kw
    assert any("/api/orders" in x["url"] for x in r["recent_requests"])


async def test_count_exact_and_zero(page):
    await interact("click", "#order")
    await assert_request("/api/orders", timeout_ms=3000)
    assert (await assert_request("/api/orders", count=1))["passed"]
    assert not (await assert_request("/api/orders", count=2))["passed"]
    # "nothing was sent": the invalid-form check
    assert (await assert_request("/api/never-called", count=0))["passed"]
    assert not (await assert_request("/api/orders", count=0))["passed"]


async def test_failed_status_is_matchable(page):
    await interact("click", "#bad")
    r = await assert_request("/api/missing", status=404, timeout_ms=3000)
    assert r["passed"]


# ── window ───────────────────────────────────────────────────────────────
async def test_default_scope_ignores_requests_from_earlier_actions(page):
    await interact("click", "#order")
    await assert_request("/api/orders", timeout_ms=3000)
    await interact("click", "#noop")                       # new action → new window
    r = await assert_request("/api/orders")
    assert not r["passed"] and "scope='all'" in r["hint"]
    assert (await assert_request("/api/orders", scope="all"))["passed"]


async def test_navigation_requests_are_in_the_window(base, session):
    await navigate(base + "/", "load")
    r = await assert_request(base + "/", method="GET", status=200)
    assert r["passed"]


async def test_timeout_waits_for_a_delayed_request(page):
    await interact("click", "#slow")
    assert not (await assert_request("/api/late", method="POST"))["passed"]   # too early
    r = await assert_request("/api/late", method="POST", timeout_ms=3000)
    assert r["passed"] and r["attempts"] > 1


async def test_count_zero_waits_out_the_budget(page):
    await interact("click", "#slow")                       # request arrives at ~500ms
    r = await assert_request("/api/late", count=0, timeout_ms=1500)
    assert not r["passed"] and r["waited_ms"] >= 400       # not judged early


async def test_bad_arguments_report_not_raise(page):
    assert not (await assert_request("/x", scope="week"))["passed"]
    assert not (await assert_request("/x", count="many"))["passed"]


# ── redaction ────────────────────────────────────────────────────────────
async def test_credentials_in_url_and_body_never_appear(page):
    await interact("click", "#login")
    r = await assert_request("/api/login", body_contains="alice", timeout_ms=3000)
    assert r["passed"]
    blob = json.dumps(r, ensure_ascii=False)
    assert "hunter2" not in blob and "abc123xyz" not in blob
    assert "***" in blob
    await interact("click", "#form")
    r2 = await assert_request("/api/form", body_contains="홍길동", timeout_ms=3000)  # url-decoded
    assert r2["passed"] and "sekret-key-1" not in json.dumps(r2, ensure_ascii=False)


async def test_get_requests_lists_and_filters(page):
    await interact("click", "#order")
    await assert_request("/api/orders", timeout_ms=3000)
    out = await get_requests(url_contains="/api/")
    assert out["ok"] and out["total"] == 1 and out["requests"][0]["method"] == "POST"
    assert out["requests"][0]["body"].startswith("{")
    assert (await get_requests(scope="oops"))["ok"] is False
    # static assets are hidden unless asked for
    assert all(r["method"] for r in (await get_requests(include_static=True))["requests"])


# ── runner / schema / exporter ───────────────────────────────────────────
async def test_runner_executes_assert_request_steps(base, session):
    steps = [
        {"action": "navigate", "url": base + "/", "wait_until": "load"},
        {"action": "interact", "type": "click", "selector": "#order"},
        {"action": "assert_request", "url_contains": "/api/orders", "method": "POST",
         "status": 201, "timeout_ms": 3000},
        {"action": "interact", "type": "click", "selector": "#noop"},
        {"action": "assert_request", "url_contains": "/api/orders", "count": 0},
    ]
    res = await runner.run(steps, name="req")
    assert res["summary"]["failed"] == 0, res["steps"]
    assert "validation" not in res


async def test_runner_failure_explains_what_was_sent(base, session):
    steps = [{"action": "navigate", "url": base + "/", "wait_until": "load"},
             {"action": "interact", "type": "click", "selector": "#noop"},
             {"action": "assert_request", "url_contains": "/api/orders"}]
    res = await runner.run(steps, name="req-fail", continue_on_fail=True)
    bad = res["steps"][-1]
    assert not bad["passed"] and "요청이 없습니다" in bad["ai_suggestion"]


async def test_runner_report_hides_secrets_in_request_assertions(base, session, monkeypatch):
    monkeypatch.setenv("QPW", "hunter2-pass")
    steps = [{"action": "navigate", "url": base + "/", "wait_until": "load"},
             {"action": "interact", "type": "click", "selector": "#login"},
             {"action": "assert_request", "url_contains": "/api/login",
              "body_contains": "${QPW}", "timeout_ms": 3000}]
    res = await runner.run(steps, name="req-secret")
    assert res["summary"]["failed"] == 0, res["steps"]
    assert "hunter2" not in json.dumps(res, ensure_ascii=False)


def test_schema_validates_assert_request():
    ok = {"action": "assert_request", "url_contains": "/api", "method": "POST",
          "status": 201, "count": 1, "scope": "all", "timeout_ms": 500}
    assert schema.validate_steps([ok]) == []
    bad = schema.validate_steps([{"action": "assert_request"}])
    assert any(i["level"] == "error" for i in bad)
    bad2 = schema.validate_steps([{**ok, "scope": "week", "method": "FETCH", "status": "ok"}])
    assert {i["field"] for i in bad2} >= {"scope", "method", "status"}


def test_redact_helpers():
    assert secrets.redact_url("http://h/p?token=abc&q=1") == "http://h/p?token=***&q=1"
    assert secrets.redact_url("http://h/p") == "http://h/p"
    assert json.loads(secrets.redact_body('{"u":"a","password":"x","n":{"api_key":"k"}}')) == {
        "u": "a", "password": "***", "n": {"api_key": "***"}}
    assert secrets.redact_body("a=1&password=zzz") == "a=1&password=***"
    assert secrets.redact_body("plain text") == "plain text"
    assert secrets.redact_body(None) is None
    long = secrets.redact_body("x" * 1000)
    assert long.startswith("x" * 300) and "(+700자)" in long


async def test_exporter_maps_assert_request():
    from blackbox_mcp.testing import export
    step, note = export.build_step("assert_request", {"url_contains": "/api", "count": 0})
    assert step == {"action": "assert_request", "url_contains": "/api", "count": 0}
    assert note is None
