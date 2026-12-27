"""CLI runner (CI entrypoint) — exit codes, reports, JUnit, doctor."""
from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
import pathlib
import threading
import xml.etree.ElementTree as ET
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import fixture_url

from blackbox_mcp import cli
from blackbox_mcp.testing import report

# CLI runs drive a real browser without the session fixture — mark explicitly;
# conftest globally skips browser-marked tests when no Chromium is launchable.
pytestmark = pytest.mark.browser


def _steps_file(tmp_path, name, steps):
    p = tmp_path / f"{name}.json"
    p.write_text(json.dumps({"name": name, "steps": steps}), encoding="utf-8")
    return str(p)


def _patch_report_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(report, "CONFIG",
                        dataclasses.replace(report.CONFIG, report_dir=tmp_path))


def test_cli_run_pass_exit_0_and_junit(tmp_path, monkeypatch, capsys):
    _patch_report_dir(monkeypatch, tmp_path)
    f = _steps_file(tmp_path, "ok", [
        {"action": "navigate", "url": fixture_url("basic.html")},
        {"action": "assert", "kind": "element_visible", "target": "css=form"},
    ])
    junit = str(tmp_path / "junit.xml")
    code = cli.main(["run", f, "--format", "json", "--junit", junit])
    assert code == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "PASS 2/2" in out
    suite = ET.parse(junit).getroot().find("testsuite")
    assert suite.get("tests") == "2" and suite.get("failures") == "0"


def test_cli_run_fail_exit_1(tmp_path, monkeypatch):
    _patch_report_dir(monkeypatch, tmp_path)
    f = _steps_file(tmp_path, "bad", [
        {"action": "navigate", "url": fixture_url("basic.html")},
        {"action": "assert", "kind": "text_visible", "target": "존재하지않는텍스트XYZ"},
    ])
    assert cli.main(["run", f, "--format", "json"]) == cli.EXIT_FAILED


def test_cli_unknown_scenario_exit_2(tmp_path, monkeypatch, capsys):
    _patch_report_dir(monkeypatch, tmp_path)
    assert cli.main(["run", "no_such_scenario_xyz"]) == cli.EXIT_ERROR
    assert "error" in capsys.readouterr().err


def test_cli_doctor_ok(capsys):
    assert cli.main(["doctor"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "doctor: OK" in out and "report_dir" in out


# ── cross-scenario isolation (P2 regression) ──────────────────────
#
# Sequential runs share one browser session; --parallel forks a process per
# scenario and therefore does NOT share state. Without a reset between
# scenarios the same suite reached different verdicts depending on a flag
# meant to affect only scheduling — and the leaky path was the default.

class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture
def fixtures_over_http():
    """The storage tests need a real origin. Chromium does not reliably show a
    file:// page what the previous navigation wrote to localStorage (measured:
    missed in about 12% of runs under load, 0 of 360 over http), which made the
    chaining test flaky and let the isolation test pass with no isolation."""
    handler = functools.partial(
        _QuietHandler, directory=str(pathlib.Path(__file__).parent / "fixtures"))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def _leak_suite(tmp_path, base):
    writer = _steps_file(tmp_path, "writer", [
        {"action": "navigate", "url": f"{base}/storage_writer.html"},
    ])
    reader = _steps_file(tmp_path, "reader", [
        {"action": "navigate", "url": f"{base}/storage_reader.html"},
        {"action": "assert", "kind": "text_visible", "target": "CLEAN"},
    ])
    return writer, reader


def test_sequential_scenarios_start_from_a_clean_context(tmp_path, monkeypatch,
                                                         capsys, fixtures_over_http):
    """Scenario A's localStorage must not decide scenario B's verdict."""
    _patch_report_dir(monkeypatch, tmp_path)
    writer, reader = _leak_suite(tmp_path, fixtures_over_http)

    code = cli.main(["run", writer, reader, "--format", "json"])

    assert code == cli.EXIT_OK
    assert "total: 3/3 passed" in capsys.readouterr().out


@pytest.mark.parametrize("emulation", [{"width": 375, "height": 667},
                                       {"device": "iPhone 13"}],
                         ids=["viewport", "device"])
def test_sequential_scenarios_do_not_inherit_the_viewport(tmp_path, monkeypatch,
                                                          capsys, emulation):
    """set_viewport outlives reset_session by design, so a context reset alone
    left one scenario's phone layout to decide the next one's verdict."""
    _patch_report_dir(monkeypatch, tmp_path)
    page = tmp_path / "width.html"
    page.write_text("<!doctype html><meta name=viewport content='width=device-width'><body>"
                    "<script>document.body.textContent = innerWidth >= 800 ? 'WIDE' : 'NARROW'"
                    "</script>", encoding="utf-8")
    shrink = _steps_file(tmp_path, "shrink", [
        {"action": "set_viewport", **emulation},
        {"action": "navigate", "url": page.as_uri()},
        {"action": "assert", "kind": "text_visible", "target": "NARROW"},
    ])
    desktop = _steps_file(tmp_path, "desktop", [
        {"action": "navigate", "url": page.as_uri()},
        {"action": "assert", "kind": "text_visible", "target": "WIDE"},
    ])

    code = cli.main(["run", shrink, desktop, "--format", "json"])

    assert code == cli.EXIT_OK
    assert "total: 5/5 passed" in capsys.readouterr().out


def test_share_session_keeps_the_old_chaining_behaviour(tmp_path, monkeypatch,
                                                        capsys, fixtures_over_http):
    """The opt-out still chains — that is what a login-once suite needs, and
    it is exactly the state bleed the default now prevents."""
    _patch_report_dir(monkeypatch, tmp_path)
    writer, reader = _leak_suite(tmp_path, fixtures_over_http)

    code = cli.main(["run", writer, reader, "--format", "json",
                     "--share-session"])

    # the reader now sees LEAKED, so its "CLEAN" assertion fails
    assert code == cli.EXIT_FAILED
    assert "1 failed" in capsys.readouterr().out


def test_share_session_is_refused_with_parallel(tmp_path, monkeypatch, capsys,
                                                fixtures_over_http):
    """Each parallel child is its own process — there is no session to share,
    so the flag is refused rather than silently ignored."""
    _patch_report_dir(monkeypatch, tmp_path)
    writer, reader = _leak_suite(tmp_path, fixtures_over_http)

    code = cli.main(["run", writer, reader, "--parallel", "2",
                     "--share-session"])

    assert code == cli.EXIT_ERROR
    assert "--share-session is not supported" in capsys.readouterr().err


@pytest.mark.parametrize("owned", [True, False])
def test_isolating_a_real_browser_says_that_nothing_was_wiped(monkeypatch, capsys, owned):
    """CDP and saved-profile modes are never wiped: the suite must not look isolated."""
    class Session:
        def _owns_context(self):
            return owned

        async def clear_emulation(self):
            pass

        async def reset(self):
            pass

    async def get_session():
        return Session()

    monkeypatch.setattr("blackbox_mcp.browser.session.get_session", get_session)
    asyncio.run(cli._isolate())
    assert ("carry over" in capsys.readouterr().err) is (not owned)
