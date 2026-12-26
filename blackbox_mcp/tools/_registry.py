"""Tool registry — NFR Maintainability: "adding a tool = adding one file".

Tool modules decorate their functions with ``@tool(...)``. Importing the
``tools`` package collects every decorated function into ``_PENDING``;
``register_all(mcp)`` then binds them onto the FastMCP instance. ``server.py``
never needs to change when a tool is added — only a new module + one import
line in ``tools/__init__.py``.
"""
from __future__ import annotations

import functools
import inspect
import typing
from dataclasses import dataclass
from typing import Callable


@dataclass
class _PendingTool:
    fn: Callable
    name: str | None
    description: str | None


_PENDING: list[_PendingTool] = []
_PENDING_PROMPTS: list[_PendingTool] = []


def tool(name: str | None = None, description: str | None = None):
    """Mark a function for registration as an MCP tool."""

    def decorator(fn: Callable) -> Callable:
        _PENDING.append(_PendingTool(fn=fn, name=name, description=description))
        return fn

    return decorator


def prompt(name: str | None = None, description: str | None = None):
    """Mark a function for registration as an MCP prompt (slash command)."""

    def decorator(fn: Callable) -> Callable:
        _PENDING_PROMPTS.append(_PendingTool(fn=fn, name=name, description=description))
        return fn

    return decorator


def _with_recorder(name: str, fn: Callable) -> Callable:
    """Wrap an MCP-exposed tool so its call is recorded for the final report.

    Only wraps recordable action tools; preserves the original signature so
    FastMCP still builds the correct input schema. The module-level function
    stays unwrapped, so run_scenario's internal use is never double-recorded.
    """
    from ..testing import recorder

    if name not in recorder.RECORDABLE:
        return fn

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        return await recorder.run_and_record(name, fn, args, kwargs)

    # Preserve input params for FastMCP's schema, but drop the return annotation:
    # some tools return Image, which pydantic can't schema-ify through a wrapper.
    sig = inspect.signature(fn)
    wrapper.__signature__ = (  # type: ignore[attr-defined]
        sig.replace(return_annotation=inspect.Signature.empty))
    wrapper.__annotations__ = {k: v for k, v in getattr(fn, "__annotations__", {}).items()
                               if k != "return"}
    return wrapper


def _with_scrub(fn: Callable) -> Callable:
    """Outermost wrapper of every MCP tool: what the model reads back is scrubbed.

    A secret the model never saw (a ``${VAR}`` resolved at run time) can still
    come back through any tool that reports what the PAGE says — console text, a
    failed request's URL, a dialog, a tab title/URL, an assertion's ``actual``.
    Doing it here, once, covers every current tool and every future one; the
    per-tool ``scrub`` calls that exist (snapshot, interact errors) stay as
    defence in depth. It sits OUTSIDE the recorder wrapper, so the report is
    still built from the raw result (it scrubs its own records) and only the
    value handed to the client changes. Module-level functions stay unwrapped,
    like with the recorder, so ``run_scenario``'s internal calls are unaffected.
    """
    from ..testing import secrets

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            result = await fn(*args, **kwargs)
        except Exception as exc:
            # FastMCP sends the exception text to the client, and Playwright
            # quotes page elements (values and all) in it.
            text = str(exc)
            clean = secrets.scrub(text)
            if clean == text:
                raise
            raise RuntimeError(f"{type(exc).__name__}: {clean}") from None
        return secrets.scrub_deep(result)

    # FastMCP builds the schema from this wrapper's signature and resolves STRING
    # annotations (every tool module uses `from __future__ import annotations`)
    # against the wrapper's own module globals — not the tool's. Hand it evaluated
    # types so a signature naming something only the tool module imports (an MCP
    # `Context` parameter, a module-local `Literal`) behaves exactly as when it
    # was unwrapped.
    hints = typing.get_type_hints(fn, include_extras=True)
    sig = inspect.signature(fn)
    wrapper.__signature__ = sig.replace(  # type: ignore[attr-defined]
        parameters=[p.replace(annotation=hints.get(p.name, p.annotation))
                    for p in sig.parameters.values()],
        return_annotation=hints.get("return", sig.return_annotation))
    wrapper.__annotations__ = dict(hints)
    return wrapper


_REGISTERED = False


def register_all(mcp) -> int:
    """Register every pending tool and prompt onto the FastMCP instance.

    Idempotent: a second call is a no-op instead of double-registering every
    tool (which FastMCP rejects as duplicate names). Returns the tool count.
    """
    global _REGISTERED
    if _REGISTERED:
        return len(_PENDING)
    _REGISTERED = True
    for pending in _PENDING:
        kwargs = {}
        if pending.name:
            kwargs["name"] = pending.name
        if pending.description:
            kwargs["description"] = pending.description
        fn = _with_scrub(_with_recorder(pending.name or pending.fn.__name__, pending.fn))
        mcp.tool(**kwargs)(fn)
    for pending in _PENDING_PROMPTS:
        kwargs = {}
        if pending.name:
            kwargs["name"] = pending.name
        if pending.description:
            kwargs["description"] = pending.description
        mcp.prompt(**kwargs)(pending.fn)
    return len(_PENDING)
