"""Registry-level scrub of every MCP tool result (review O1).

The leak this closes: a `${VAR}` secret the scenario resolved at run time is typed
into the page; an app that echoes it (console, failed-request URL, dialog, tab
title) then hands it back to the MODEL through the read tools. One wrapper in
`register_all` scrubs every tool's result, so no per-tool `scrub` call can be
forgotten.

Pure tests pin the wrapper's contract (it must not change what FastMCP advertises
and must keep the return-type guard honest); the browser tests drive the real
registration path (`FastMCP.call_tool`, what Claude Desktop uses).
"""
from __future__ import annotations

import asyncio
import dataclasses
import inspect
import json
import typing
from typing import Literal

import pytest
from conftest import fixture_url
from mcp.server.fastmcp import Context

from blackbox_mcp.testing import secrets

SECRET = "Sup3r-secret-pw"
READ_TOOLS = ("get_console_logs", "get_network_errors", "get_dialogs", "list_tabs")


def _registered_server(monkeypatch, *, scrub: bool):
    """A FastMCP with every tool bound, with or without the scrub wrapper."""
    import blackbox_mcp.tools as tools
    import blackbox_mcp.tools._registry as reg
    from mcp.server.fastmcp import FastMCP

    tools._import_all()
    monkeypatch.setattr(reg, "_REGISTERED", False)        # restored → other tests unaffected
    if not scrub:
        monkeypatch.setattr(reg, "_with_scrub", lambda fn: fn)
    server = FastMCP("scrub-test")
    reg.register_all(server)
    return server


async def _advertised(server):
    return {t.name: (t.description, t.inputSchema, t.outputSchema)
            for t in await server.list_tools()}


# ── the wrapper changes behaviour only, never the contract ───────────────
async def test_wrapper_does_not_change_any_advertised_tool_schema(monkeypatch):
    """FastMCP derives input/output schemas from the registered callable. Wrapping
    must be invisible there (string annotations from `from __future__ import
    annotations` resolve against the WRAPPER's globals, so the wrapper has to hand
    over evaluated types). Compared against the same registration without it."""
    with_scrub = await _advertised(_registered_server(monkeypatch, scrub=True))
    without = await _advertised(_registered_server(monkeypatch, scrub=False))
    assert with_scrub.keys() == without.keys() and len(with_scrub) > 30
    for name in without:
        assert with_scrub[name] == without[name], f"{name}: schema changed by _with_scrub"


async def _fake_ctx_tool(url: str, ctx: Context | None = None) -> dict:
    """Stands in for a tool that takes the injected MCP Context (progress reporting,
    say). `Context` is named only in THIS module's namespace, like a real tool module."""
    return {"url": url, "ctx": "injected" if ctx is not None else "missing"}


async def test_context_parameter_is_still_injected_not_exposed():
    """FastMCP recognises `ctx: Context | None` by TYPE ANNOTATION (DESIGN §13) and
    must not ask the model for it. No shipped tool takes a Context any more (the
    sampling path is gone), so this pins the registry wrapper's half of that contract
    for the next tool that does."""
    from mcp.server.fastmcp import FastMCP

    from blackbox_mcp.tools._registry import _with_scrub

    server = FastMCP("t")
    server.tool(name="fake_ctx")(_with_scrub(_fake_ctx_tool))
    props = set((await server.list_tools())[0].inputSchema.get("properties", {}))
    assert props == {"url"}                                   # hidden from the model …
    out = _text(await server.call_tool("fake_ctx", {"url": "x"}))
    assert "injected" in out and "missing" not in out         # … but handed to the tool


async def test_generate_scenario_asks_for_nothing_but_description_and_url(monkeypatch):
    """The authoring kit needs no client capability (no sampling, no Context)."""
    server = _registered_server(monkeypatch, scrub=True)
    tools = {t.name: t for t in await server.list_tools()}
    assert set(tools["generate_scenario"].inputSchema["properties"]) == {"description", "url"}


def test_every_tool_returns_a_type_scrub_deep_understands():
    """scrub_deep walks str / dict / list / tuple and passes anything else through
    (an `Image` has no text to scrub). A tool that starts returning a new shape —
    a dataclass, a pydantic model — would silently bypass the registry scrub, so a
    new return type has to be a decision here, not an accident."""
    from mcp.server.fastmcp import Image

    import blackbox_mcp.tools as tools
    from blackbox_mcp.tools._registry import _PENDING

    tools._import_all()
    allowed = {dict, str, list[dict], Image}
    odd = {}
    for p in _PENDING:
        ret = typing.get_type_hints(p.fn, include_extras=True).get("return")
        if ret not in allowed:
            odd[p.name or p.fn.__name__] = ret
    assert not odd, f"extend secrets.scrub_deep (and this list) for: {odd}"


async def test_with_scrub_scrubs_the_result_and_keeps_the_signature(monkeypatch):
    from blackbox_mcp.tools._registry import _with_scrub

    monkeypatch.setenv("LEAK_PW", SECRET)
    secrets.resolve("${LEAK_PW}")

    async def fake_tool(selector: str, limit: int = 5) -> dict:
        """Docstring survives."""
        return {"echo": f"{selector}:{SECRET}", "rows": [f"x{SECRET}"], "n": limit}

    wrapped = _with_scrub(fake_tool)
    assert wrapped.__name__ == "fake_tool" and wrapped.__doc__ == "Docstring survives."
    sig = inspect.signature(wrapped)
    assert list(sig.parameters) == ["selector", "limit"] and sig.return_annotation is dict
    out = await wrapped("#a", limit=2)
    assert out == {"echo": "#a:${LEAK_PW}", "rows": ["x${LEAK_PW}"], "n": 2}
    assert SECRET in (await fake_tool("#a"))["echo"]           # the unwrapped one is untouched


def test_with_scrub_resolves_string_annotations_from_the_tools_own_module():
    """The reason the wrapper evaluates hints itself: a name only the tool's module
    imports must not become a NameError (or a hidden/exposed mix-up) at registration."""
    from blackbox_mcp.tools._registry import _with_scrub

    ann = inspect.signature(_with_scrub(_fake_ctx_tool)).parameters["ctx"].annotation
    assert not isinstance(ann, str)                            # evaluated, not a forward ref


async def _fake_recordable_action(mode: Literal["fast", "slow"], note: str | None = None) -> dict:
    """Stands in for a future recordable action tool whose parameter annotation
    names something only ITS module imports (Literal here)."""
    return {"mode": mode, "note": note}


async def test_recordable_tool_with_module_only_annotations_still_registers(monkeypatch):
    """Measured (DESIGN §13): `_with_recorder` publishes a `__signature__` holding the
    tool's STRING annotations, and `functools.wraps` carries it onto any outer
    wrapper — so a naive scrub wrapper leaves FastMCP/pydantic to evaluate
    `Literal[...]` in a module that never imported it (PydanticUserError: not fully
    defined). No tool has such a parameter today; the next one that does must not
    be the day registration breaks."""
    from mcp.server.fastmcp import FastMCP

    from blackbox_mcp.testing import recorder
    from blackbox_mcp.tools._registry import _with_recorder, _with_scrub

    monkeypatch.setattr(recorder, "RECORDABLE", recorder.RECORDABLE | {"fake_action"})
    server = FastMCP("t")
    server.tool(name="fake_action")(
        _with_scrub(_with_recorder("fake_action", _fake_recordable_action)))

    props = (await server.list_tools())[0].inputSchema["properties"]
    assert props["mode"]["enum"] == ["fast", "slow"]
    assert "note" in props


# ── real registration path, real browser ─────────────────────────────────
def _text(result) -> str:
    """Flatten whatever FastMCP.call_tool returned (content blocks, a (blocks,
    structured) tuple, or a plain structure) into one searchable string."""
    def plain(o):
        if hasattr(o, "text") and isinstance(o.text, str):
            return o.text
        if hasattr(o, "model_dump"):
            return o.model_dump()
        return str(o)
    return json.dumps(result, ensure_ascii=False, default=plain)


async def _drive_echo_page(server, monkeypatch):
    """Type the secret into the echo fixture through the registered tools and
    return a `call(tool, **kw) -> flat text` helper."""
    monkeypatch.setenv("LEAK_PW", SECRET)

    async def call(name, **kw):
        return _text(await server.call_tool(name, kw))

    await call("navigate", url=fixture_url("echo_secret.html"), wait_until="load")
    await call("interact", action="type", selector="#pw", value="${LEAK_PW}")
    await asyncio.sleep(0.8)        # console / request / dialog / title events land async
    return call


@pytest.mark.parametrize("tool", READ_TOOLS)
async def test_read_tools_never_return_the_resolved_secret(session, monkeypatch, tool):
    """The four read tools that reported page text unscrubbed (CLAUDE.md's 'known
    gap'). Each is fed the secret by the fixture; each must show the placeholder."""
    server = _registered_server(monkeypatch, scrub=True)
    call = await _drive_echo_page(server, monkeypatch)

    out = await call(tool)
    assert SECRET not in out
    assert "${LEAK_PW}" in out, f"{tool} no longer reports the echoed value at all:\n{out}"


async def test_without_the_wrapper_the_same_tools_do_leak(session, monkeypatch):
    """Positive control: proves the fixture + probe can see the leak, so the test
    above isn't green merely because nothing was echoed."""
    server = _registered_server(monkeypatch, scrub=False)
    call = await _drive_echo_page(server, monkeypatch)

    leaked = {t for t in READ_TOOLS if SECRET in await call(t)}
    assert leaked == set(READ_TOOLS)


async def test_module_level_functions_stay_unwrapped(session, monkeypatch):
    """run_scenario / the CLI call tool functions directly; scrubbing is the
    MCP boundary's job (the report scrubs its own records). The raw function must
    still return the live value."""
    from blackbox_mcp.tools.console import get_console_logs
    from blackbox_mcp.tools.interact import interact
    from blackbox_mcp.tools.navigate import navigate

    monkeypatch.setenv("LEAK_PW", SECRET)
    await navigate(fixture_url("echo_secret.html"), wait_until="load")
    await interact("type", "#pw", value="${LEAK_PW}")
    await asyncio.sleep(0.8)
    assert SECRET in json.dumps(await get_console_logs(), ensure_ascii=False)


async def test_read_tools_keep_the_real_url_after_a_step_is_recorded(session, monkeypatch,
                                                                     tmp_path):
    """Waiting for network idle puts the failed request inside the recorded step,
    so the step record is built from it. Redacting the record must not rewrite
    what the live tool answers: the model needs the real URL to act on it."""
    server = _registered_server(monkeypatch, scrub=True)
    page = tmp_path / "p.html"
    page.write_text("<title>p</title><script>"
                    "fetch('http://127.0.0.1:9/ping?token=app-made-1').catch(()=>{})</script>",
                    encoding="utf-8")
    await server.call_tool("navigate", {"url": page.as_uri(), "wait_until": "networkidle"})

    assert "token=app-made-1" in _text(await server.call_tool("get_network_errors", {}))


@pytest.mark.parametrize("boundary", ["a recorded flow is saved", "a scenario run ends"])
async def test_read_tools_stay_clean_after_the_flow_forgets_its_secrets(
        session, monkeypatch, tmp_path, boundary):
    """The ${VAR} registry is cleared when a flow ends, but its evidence stays in
    the live buffers: the values have to leave them first."""
    from blackbox_mcp.testing import recorder, report, runner

    monkeypatch.setattr(report, "CONFIG",
                        dataclasses.replace(report.CONFIG, report_dir=tmp_path))
    server = _registered_server(monkeypatch, scrub=True)
    call = await _drive_echo_page(server, monkeypatch)
    if boundary == "a recorded flow is saved":
        recorder.reset()                    # what save_report does after writing
    else:
        await runner.run([{"action": "wait", "ms": 100}], name="boundary")

    for tool in ("get_console_logs", "get_network_errors", "get_dialogs"):
        out = await call(tool)
        assert SECRET not in out, f"{tool}:\n{out}"
        assert "${LEAK_PW}" in out, f"{tool} lost the evidence:\n{out}"
