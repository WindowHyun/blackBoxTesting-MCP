"""CT-04: interact — UI actions via the D2 selector chain."""
from __future__ import annotations

import os

from ..browser import get_session
from ..browser.locator import resolve
from .. import guard
from ..config import CONFIG
from ..testing.secrets import (is_sensitive_name, mask_value, names_a_credential,
                               resolve as resolve_env, scrub)
from ._registry import tool

# Actions needing no value.
_NO_VALUE = {"click", "dblclick", "hover", "check", "uncheck", "focus",
             "clear", "scroll_into_view"}
# Actions requiring a value.
_NEEDS_VALUE = {"type", "type_keys", "select", "press", "upload"}
_ACTIONS = _NO_VALUE | _NEEDS_VALUE

# Per-character delay for type_keys. Not 0: a debounced/throttled handler
# (search-as-you-type usually debounces 150~300ms) needs the keystrokes to be
# spread out to behave like a human, and 0 makes them arrive in one burst.
_KEY_DELAY_MS = 25


def _display_value(selector: str, action: str, value: str | None,
                   *, sensitive: bool | None = None) -> str | None:
    """What to echo back for ``value`` in results and reports.

    Masking used to be unconditional, which turned every step into
    "selected ***" / "pressed ***" and made reports unreadable — the reviewer
    could not tell which option was chosen. Mask only what is actually
    sensitive: a credential-looking target field, or a value that came from a
    resolved ${SECRET} (scrub swaps those back to their placeholder).

    ``sensitive`` overrides the name-based guess with the runtime verdict
    (see _is_credential_field); None means "decide from the names alone".
    """
    if not value:
        return value
    if sensitive is None:
        sensitive = is_sensitive_name(selector) or is_sensitive_name(action)
    return mask_value(value) if sensitive else scrub(value)


async def _is_credential_field(locator) -> bool:
    """True when the RESOLVED element is really a password input.

    Sensitivity used to be inferred from how the selector reads, which misses
    opaque ones: "#p" on <input type="password"> wrote the plaintext straight
    into the report's `raw.value`. The element itself is ground truth and it
    is already resolved here.

    count() first so this never waits: get_attribute() would block for the
    full element timeout when the target does not exist, turning every
    mistyped selector into a slow failure.
    """
    try:
        if await locator.count() == 0:
            return False
        el = locator.first
        probe = min(CONFIG.selector_timeout_ms, 1000)
        if (await el.get_attribute("type", timeout=probe) or "").lower() == "password":
            return True
        auto = (await el.get_attribute("autocomplete", timeout=probe) or "").lower()
        return "password" in auto
    except Exception:
        return False


async def _named_like_credential(locator) -> bool:
    """The element's own name/id says credential, whatever the selector looked
    like: "css=#k" on <input name="api_key">, a password box after "show password"."""
    try:
        if await locator.count() == 0:
            return False
        probe = min(CONFIG.selector_timeout_ms, 1000)
        for attr in ("name", "id"):
            if names_a_credential(await locator.first.get_attribute(attr, timeout=probe) or ""):
                return True
    except Exception:
        return False
    return False


def _error_text(exc: Exception, value: str | None, sensitive: bool) -> str:
    """An exception as it may be shown: Playwright quotes the page's elements in
    it, and a failed fill also quotes the text being typed (`fill("…")`, copied
    raw, so only an exact replacement finds it)."""
    message = f"{type(exc).__name__}: {exc}"
    # The password check is repeated on the message: the field may have appeared
    # only after the element probe had given up.
    if value and (sensitive or 'type="password"' in message):
        message = message.replace(f'"{value}"', '"***"')
        if len(value) >= 4:     # shorter would mangle timeouts and counts
            message = message.replace(value, "***")
    return scrub(message)


def _upload_paths(value: str) -> tuple[list[str], str | None]:
    """Split a comma-separated file list and verify each path exists."""
    paths = [p.strip() for p in value.split(",") if p.strip()]
    if not paths:
        return [], "no file path given"
    expanded = [os.path.expanduser(p) for p in paths]
    for p in expanded:                      # UPLOAD_ROOT guardrail (before touching the FS)
        refused = guard.check_upload_path(p)
        if refused:
            return [], f"blocked: {refused}"
    missing = [p for p in expanded if not os.path.isfile(p)]
    if missing:
        return [], f"file(s) not found: {', '.join(missing)}"
    return expanded, None


@tool(description="Perform a UI action: action ∈ click|dblclick|type|type_keys|hover|"
                  "select|press|check|uncheck|clear|focus|scroll_into_view|upload. "
                  "selector uses the priority chain testid= / role= / text= / css=. "
                  "value is required for type/type_keys/select/press/upload (upload "
                  "takes one or more comma-separated local file paths). "
                  "'type' sets the value in one shot (fast; fires ONE input event, no "
                  "keydown/keyup) — use 'type_keys' for anything driven by typing: "
                  "search autocomplete, live suggestions, character counters, "
                  "digits-only key filters, Enter-to-submit handlers. type_keys sends "
                  "real keystrokes per character (CJK has no key mapping, so it is "
                  "inserted as text — input still fires per character, keydown does not).")
async def interact(action: str, selector: str, value: str | None = None) -> dict:
    if action not in _ACTIONS:
        return {"ok": False, "action": action, "selector": selector,
                "detail": f"unknown action; expected one of {sorted(_ACTIONS)}"}
    if action in _NEEDS_VALUE and value is None:
        return {"ok": False, "action": action, "selector": selector,
                "error": f"'{action}' requires a value"}

    session = await get_session()
    session.buffers.mark_requests()      # assert_request's default window starts here
    locator, resolved_by = await resolve(session.root, selector)
    value_resolved = resolve_env(value) if value is not None else None

    # Name-based signal first (free), then ask the element itself — but only
    # for the actions that actually WRITE a credential into a field.
    sensitive = is_sensitive_name(selector) or is_sensitive_name(action)
    # press with a single character types it; a key name ("Enter") does not.
    writes = action in ("type", "type_keys", "select") or (
        action == "press" and len(value_resolved or "") == 1)
    if not sensitive and writes:
        sensitive = (await _is_credential_field(locator)
                     or await _named_like_credential(locator))
    value_shown = _display_value(selector, action, value_resolved,
                                 sensitive=sensitive)

    t = CONFIG.selector_timeout_ms
    try:
        if action == "click":
            await locator.click(timeout=t)
            detail = "clicked"
        elif action == "dblclick":
            await locator.dblclick(timeout=t)
            detail = "double-clicked"
        elif action == "hover":
            await locator.hover(timeout=t)
            detail = "hovered"
        elif action == "focus":
            await locator.focus(timeout=t)
            detail = "focused"
        elif action == "check":
            await locator.check(timeout=t)
            detail = "checked"
        elif action == "uncheck":
            await locator.uncheck(timeout=t)
            detail = "unchecked"
        elif action == "clear":
            await locator.clear(timeout=t)
            detail = "cleared"
        elif action == "scroll_into_view":
            await locator.scroll_into_view_if_needed(timeout=t)
            detail = "scrolled into view"
        elif action == "type":
            await locator.fill(value_resolved or "", timeout=t)
            detail = "typed"
        elif action == "type_keys":
            text = value_resolved or ""
            # Replace first (fill semantics), then send real keystrokes:
            # press_sequentially appends, and "set this field to X" is what a
            # scenario author means by typing.
            await locator.fill("", timeout=t)
            # The per-character delay is inside the operation's own budget, so
            # a long value must not be capped by the plain selector timeout.
            await locator.press_sequentially(
                text, delay=_KEY_DELAY_MS,
                timeout=t + len(text) * _KEY_DELAY_MS)
            detail = f"typed {len(text)} char(s) as key events"
        elif action == "select":
            # A bare string matches by value OR label, so "부산" and "v2" both
            # work on <option value="v2">부산</option> — QA writes what it sees.
            await locator.select_option(value_resolved, timeout=t)
            detail = f"selected {value_shown}"
        elif action == "upload":
            paths, err = _upload_paths(value_resolved or "")
            if err:
                return {"ok": False, "action": action, "selector": selector,
                        "resolved_by": resolved_by, "sensitive": sensitive,
                        "error": err}
            await locator.set_input_files(paths, timeout=t)
            detail = f"uploaded {len(paths)} file(s): " + ", ".join(
                os.path.basename(p) for p in paths)
        else:  # press
            await locator.press(value_resolved or "", timeout=t)
            detail = f"pressed {value_shown}"
    except Exception as exc:
        return {"ok": False, "action": action, "selector": selector,
                "resolved_by": resolved_by, "sensitive": sensitive,
                "error": _error_text(exc, value_resolved, sensitive)}

    # `sensitive` travels with the result so the report builders can mask
    # raw.value — they only see the step/kwargs, never the element.
    return {"ok": True, "action": action, "selector": selector,
            "resolved_by": resolved_by, "sensitive": sensitive, "detail": detail}
