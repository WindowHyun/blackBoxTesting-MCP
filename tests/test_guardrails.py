"""Opt-in guardrails: ALLOWED_HOSTS, ALLOW_FILE_URLS, UPLOAD_ROOT, SCENARIO_ENV_PREFIXES."""
from __future__ import annotations

import dataclasses
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import fixture_url

from blackbox_mcp import cli, config, guard
from blackbox_mcp.testing import runner, schema, secrets
from blackbox_mcp.tools.interact import interact
from blackbox_mcp.tools.mock import mock_route, unmock_route
from blackbox_mcp.tools.navigate import navigate
from blackbox_mcp.tools.network import get_network_errors
from blackbox_mcp.tools.session import reset_session


def _cfg(monkeypatch, **overrides):
    monkeypatch.setattr(guard, "CONFIG", dataclasses.replace(config.CONFIG, **overrides))


# ── pure rules ───────────────────────────────────────────────────────────
def test_list_parsing():
    assert config._as_list(None) == () and config._as_list(" , ") == ()
    assert config._as_list("a.com, *.b.com ,") == ("a.com", "*.b.com")


def test_host_matching():
    pats = ("example.com", "*.corp.example.com", "10.0.0.5")
    assert guard.host_matches("EXAMPLE.com", pats)                 # case-insensitive
    assert guard.host_matches("example.com.", pats)                # trailing dot
    assert guard.host_matches("app.corp.example.com", pats)
    assert guard.host_matches("a.b.corp.example.com", pats)
    assert guard.host_matches("10.0.0.5", pats)
    assert not guard.host_matches("corp.example.com", ("*.corp.example.com",))   # apex not covered
    assert not guard.host_matches("evil-example.com", pats)
    assert not guard.host_matches("example.com.evil.io", pats)     # suffix trick
    assert not guard.host_matches("10.0.0.50", pats)
    assert guard.host_matches("anything.io", ("*",))


def test_check_url_reads_backslashes_like_the_browser(monkeypatch):
    """In http(s) URLs a backslash is a slash to the browser but not to urlsplit:
    "http://bad.test\\@good.test/" was judged host good.test (allowed) while
    Chromium navigates to bad.test. Measured: Chromium rewrites it to
    http://bad.test/@good.test/ (review G-2)."""
    _cfg(monkeypatch, allowed_hosts=("good.test",))
    assert guard.check_url("http://bad.test\\@good.test/")            # refused up front
    assert guard.check_url("https://bad.test\\good.test/")
    assert guard.check_url("http://good.test\\path\\x") is None     # host really is good.test
    assert guard.check_url("http://good.test/a\\b") is None


def test_config_warnings_flag_hosts_without_file_block(monkeypatch, capsys):
    _cfg(monkeypatch)
    assert guard.config_warnings() == []
    _cfg(monkeypatch, allow_file_urls=False)
    assert guard.config_warnings() == []
    _cfg(monkeypatch, allowed_hosts=("a.test",), allow_file_urls=False)
    assert guard.config_warnings() == []
    _cfg(monkeypatch, allowed_hosts=("a.test",))                    # the footgun
    (w,) = guard.config_warnings()
    assert "file://" in w and "ALLOW_FILE_URLS=false" in w
    cli.main(["doctor"])
    assert "⚠" in capsys.readouterr().out


def test_check_url_rules(monkeypatch):
    _cfg(monkeypatch)                                              # nothing configured
    for u in ("http://anything.io/", "file:///etc/passwd", "about:blank", "data:text/html,x"):
        assert guard.check_url(u) is None, u

    _cfg(monkeypatch, allowed_hosts=("good.test", "*.ok.test"))
    assert guard.check_url("https://good.test:8443/x?y=1") is None   # port ignored
    assert guard.check_url("http://a.ok.test/") is None
    assert "ALLOWED_HOSTS" in guard.check_url("http://bad.test/")
    assert "ALLOWED_HOSTS" in guard.check_url("http://good.test.evil.test/")
    assert guard.check_url("http://good.test@bad.test/")             # userinfo trick → host is bad.test
    assert guard.check_url("data:text/html,<script>") and guard.check_url("javascript:alert(1)")
    assert guard.check_url("about:blank") is None and guard.check_url("about:config")
    assert guard.check_url("ftp://good.test/")                       # only http(s)

    _cfg(monkeypatch, allow_file_urls=False)
    assert "ALLOW_FILE_URLS" in guard.check_url("file:///etc/passwd")
    assert guard.check_url("http://anything.io/") is None            # hosts unrestricted


def test_upload_root(monkeypatch, tmp_path):
    root = tmp_path / "up"
    root.mkdir()
    (root / "ok.txt").write_text("x")
    outside = tmp_path / "secret.txt"
    outside.write_text("s")
    (root / "link.txt").symlink_to(outside)
    _cfg(monkeypatch)
    assert guard.check_upload_path(str(outside)) is None            # unset → unrestricted
    _cfg(monkeypatch, upload_roots=(str(root),))
    assert guard.check_upload_path(str(root / "ok.txt")) is None
    assert "UPLOAD_ROOT" in guard.check_upload_path(str(outside))
    assert guard.check_upload_path(str(root / ".." / "secret.txt"))   # traversal
    assert guard.check_upload_path(str(root / "link.txt"))            # symlink escape
    assert guard.check_upload_path(str(tmp_path / "up-evil" / "a"))   # prefix lookalike


def test_env_prefixes(monkeypatch):
    monkeypatch.setenv("UITEST_USER", "alice")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "do-not-leak-123456")
    _cfg(monkeypatch)
    assert secrets.resolve("${AWS_SECRET_ACCESS_KEY}") == "do-not-leak-123456"   # default: open
    _cfg(monkeypatch, env_prefixes=("UITEST_", "QA_"))
    assert secrets.resolve("u=${UITEST_USER}") == "u=alice"
    assert secrets.resolve("k=${AWS_SECRET_ACCESS_KEY}") == "k=${AWS_SECRET_ACCESS_KEY}"
    assert secrets.blocked_vars("${UITEST_USER} ${AWS_SECRET_ACCESS_KEY} ${X}") == [
        "AWS_SECRET_ACCESS_KEY", "X"]
    # a blocked var is not "unset" — it has its own diagnosis
    assert secrets.unresolved_vars("${AWS_SECRET_ACCESS_KEY} ${UITEST_MISSING}") == [
        "UITEST_MISSING"]
    secrets.clear_registry()


def test_schema_flags_blocked_vars(monkeypatch):
    monkeypatch.setenv("UITEST_USER", "alice")
    monkeypatch.setenv("HOME_TOKEN", "abc")
    _cfg(monkeypatch, env_prefixes=("UITEST_",))
    issues = schema.validate_steps([{"action": "interact", "type": "type", "selector": "#u",
                                     "value": "${HOME_TOKEN}"}])
    assert len(issues) == 1 and issues[0]["level"] == "warning"
    assert "SCENARIO_ENV_PREFIXES" in issues[0]["message"] and "HOME_TOKEN" in issues[0]["message"]
    assert schema.validate_steps([{"action": "interact", "type": "type", "selector": "#u",
                                   "value": "${UITEST_USER}"}]) == []


# ── a local server with a second host name (localhost vs 127.0.0.1) ──────
HITS: list[str] = []


class _H(BaseHTTPRequestHandler):
    port = 0

    def log_message(self, *a):
        pass

    def _send(self, body, code=200, ctype="text/html; charset=utf-8", extra=None):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        HITS.append(f"{self.headers.get('Host', '')}{self.path}")
        other = f"http://localhost:{_H.port}"
        if self.path == "/":
            self._send(f"""<!DOCTYPE html><title>home</title>
<a id="ext" href="{other}/target">외부</a> <a id="ok" href="/ok">내부</a>
<a id="redir" href="/redir">리다이렉트</a>
<button id="pop" onclick="window.open('{other}/target')">팝업</button>
<img src="{other}/pixel.gif"> <iframe src="{other}/frame"></iframe>
<input id="file" type="file">""")
        elif self.path == "/redir":
            self._send("", 302, extra={"Location": f"{other}/target"})
        elif self.path == "/ok":
            self._send("<title>ok</title><p>OK PAGE</p>")
        elif self.path == "/target":
            self._send("<title>target</title><p>TARGET PAGE</p>")
        elif self.path == "/frame":
            self._send("<p>FRAME</p>")
        else:
            self._send("", 200, "image/gif")


@pytest.fixture(scope="module")
def srv():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    _H.port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{_H.port}"
    server.shutdown()


@pytest.fixture
async def armed(session, srv, monkeypatch):
    """Session whose context was created WITH the guard (allowed: 127.0.0.1 only)."""
    HITS.clear()
    _cfg(monkeypatch, allowed_hosts=("127.0.0.1",))
    await reset_session()
    return session


def _hit(path_part: str) -> bool:
    return any(path_part in h for h in HITS)


# ── enforcement in a real browser ────────────────────────────────────────
async def test_default_config_changes_nothing(session, srv):
    HITS.clear()
    r = await navigate(f"http://localhost:{_H.port}/target", "load")
    assert not r["error"] and _hit("/target")


async def test_navigate_to_a_blocked_host_fails_before_any_request(armed, srv):
    assert not (await navigate(srv + "/ok", "load"))["error"]
    HITS.clear()
    r = await navigate(f"http://localhost:{_H.port}/target", "load")
    assert r["error"].startswith("blocked:") and "ALLOWED_HOSTS" in r["error"]
    assert r["status"] is None and r["url"].endswith("/ok")         # page untouched
    assert not _hit("/target")


async def test_clicking_a_link_to_a_blocked_host_is_aborted(armed, srv):
    await navigate(srv + "/", "load")
    HITS.clear()
    await interact("click", "#ext")
    await armed.page.wait_for_timeout(300)
    assert armed.page.url.startswith(srv)                           # stayed ("aborted", not an error page)
    assert not _hit("/target")
    errs = await get_network_errors()
    assert any("blocked" in (e.get("failure") or "") and "/target" in e["url"] for e in errs)


async def test_server_side_redirect_to_a_blocked_host_is_neutralized(armed, srv):
    """Routes never see a 302 hop (measured), so this is detection, not prevention:
    the page is undone and the failure reported — the content never reaches the agent."""
    r = await navigate(srv + "/redir", "load")
    assert r["error"].startswith("blocked:") and "리다이렉트" in r["error"]
    assert r["title"] is None and armed.page.url == "about:blank"
    errs = await get_network_errors()
    assert any("blocked" in (e.get("failure") or "") and "/target" in e["url"] for e in errs)


async def test_redirect_reached_by_click_is_neutralized_before_the_next_tool(armed, srv):
    await navigate(srv + "/", "load")
    await interact("click", "#redir")
    # the next tool call goes through get_session()/settle(), which waits for the undo
    from blackbox_mcp.tools.snapshot import snapshot
    text = await snapshot("dom")
    assert "TARGET PAGE" not in text
    assert armed.page.url == "about:blank"


async def test_popup_to_a_blocked_host_is_aborted(armed, srv):
    await navigate(srv + "/", "load")
    HITS.clear()
    await interact("click", "#pop")
    await armed.page.wait_for_timeout(500)
    assert not _hit("/target")     # regression: a popup's first request has no frame yet — fail CLOSED


async def test_subresources_and_iframes_are_not_blocked(armed, srv):
    """Documented limit: the guard governs top-level navigations, not what a page loads."""
    HITS.clear()
    await navigate(srv + "/", "load")
    await armed.page.wait_for_timeout(300)
    assert _hit("/pixel.gif") and _hit("/frame")


async def test_allowed_navigation_still_works(armed, srv):
    r = await navigate(srv + "/ok", "load")
    assert not r["error"] and r["title"] == "ok"


async def test_unmock_without_pattern_keeps_the_guard(armed, srv):
    await navigate(srv + "/", "load")
    await mock_route("**/nothing-here**", body="x")
    out = await unmock_route()
    assert out["ok"] and out["active"] == []
    HITS.clear()
    await interact("click", "#ext")
    await armed.page.wait_for_timeout(300)
    assert not _hit("/target")                                      # guard survived unmock


async def test_guard_is_reinstalled_after_reset(armed, srv):
    await reset_session()
    r = await navigate(f"http://localhost:{_H.port}/target", "load")
    assert r["error"].startswith("blocked:")


async def test_mocks_take_precedence_over_the_guard(armed, srv):
    """Documented: a mock makes no network request, so it is served even for a blocked host."""
    await navigate(srv + "/", "load")
    await mock_route(f"http://localhost:{_H.port}/target", body="<p>MOCKED</p>",
                     content_type="text/html")
    HITS.clear()
    await interact("click", "#ext")
    await armed.page.wait_for_timeout(300)
    assert not _hit("/target")                                      # nothing hit the server


async def test_file_urls_blocked_only_when_asked(session, monkeypatch):
    url = fixture_url("basic.html")
    assert not (await navigate(url, "load"))["error"]               # default: allowed
    _cfg(monkeypatch, allow_file_urls=False)
    await reset_session()
    r = await navigate(url, "load")
    assert r["error"].startswith("blocked:") and "ALLOW_FILE_URLS" in r["error"]


# ── uploads ──────────────────────────────────────────────────────────────
async def test_upload_outside_root_is_refused(session, srv, monkeypatch, tmp_path):
    root = tmp_path / "up"
    root.mkdir()
    ok_file = root / "a.txt"
    ok_file.write_text("a")
    secret = tmp_path / "secret.txt"
    secret.write_text("s")
    await navigate(srv + "/", "load")
    _cfg(monkeypatch, upload_roots=(str(root),))
    good = await interact("upload", "#file", str(ok_file))
    assert good["ok"], good
    bad = await interact("upload", "#file", str(secret))
    assert not bad["ok"] and bad["error"].startswith("blocked:") and "UPLOAD_ROOT" in bad["error"]
    # a mixed list is refused as a whole — no partial upload of the allowed half
    mixed = await interact("upload", "#file", f"{ok_file},{secret}")
    assert not mixed["ok"] and "blocked" in mixed["error"]


# ── runner surface ───────────────────────────────────────────────────────
async def test_runner_marks_a_blocked_navigate_failed(armed, srv):
    steps = [{"action": "navigate", "url": f"http://localhost:{_H.port}/target"}]
    res = await runner.run(steps, name="blocked", continue_on_fail=True)
    st = res["steps"][0]
    assert not st["passed"] and "blocked" in str(st["actual"])


async def test_runner_explains_a_blocked_env_var(armed, srv, monkeypatch):
    monkeypatch.setenv("HOME_TOKEN", "abcdef-123456")
    _cfg(monkeypatch, allowed_hosts=("127.0.0.1",), env_prefixes=("UITEST_",))
    steps = [{"action": "navigate", "url": srv + "/ok"},
             {"action": "interact", "type": "type", "selector": "#nope",
              "value": "${HOME_TOKEN}"}]
    res = await runner.run(steps, name="envblock", continue_on_fail=True)
    note = res["steps"][1]["ai_suggestion"] or ""
    assert "SCENARIO_ENV_PREFIXES" in note and "HOME_TOKEN" in note
    assert "abcdef-123456" not in str(res)                          # never resolved, never leaked


# ── doctor / status ──────────────────────────────────────────────────────
def test_doctor_reports_guardrails(monkeypatch, capsys):
    _cfg(monkeypatch)
    cli.main(["doctor"])
    assert "guardrails: none" in capsys.readouterr().out
    _cfg(monkeypatch, allowed_hosts=("a.test",), allow_file_urls=False,
         upload_roots=("/srv/up",), env_prefixes=("UITEST_",))
    cli.main(["doctor"])
    out = capsys.readouterr().out
    assert "allowed_hosts: a.test" in out and "file URLs: BLOCKED" in out
    assert "upload_root: /srv/up" in out and "env prefixes: UITEST_" in out


async def test_status_exposes_guardrails(monkeypatch):
    from blackbox_mcp.tools.status import status
    _cfg(monkeypatch, allowed_hosts=("a.test",))
    out = await status()
    assert out["config"]["guardrails"]["allowed_hosts"] == ["a.test"]
