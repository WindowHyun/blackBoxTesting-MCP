"""CT-05: assert_ — verification kinds (page/URL, element state, value, attribute).

Exposed to MCP as the tool name 'assert_' (assert is a Python keyword).

Two groups of kinds:

* original five — ``text_visible | element_visible | url_is | url_contains | count``
* element-state kinds — ``text_equals | value_is | enabled | disabled | checked |
  unchecked | attribute | text_hidden | element_hidden``

``timeout_ms`` turns any kind into an auto-retrying check: it is re-evaluated
every ~250 ms until it passes or the budget is spent (0 = evaluate once, the
historical behaviour). That is what makes "the toast appears after the fetch" or
"the spinner goes away" assertable without a hand-placed ``wait``.
"""
from __future__ import annotations

import asyncio

from ..browser import get_session
from ..browser.locator import resolve, resolve_count_population
from ..testing.secrets import is_sensitive_name, mask_value
from ._registry import tool
from .interact import _is_credential_field

_PAGE_KINDS = {"text_visible", "element_visible", "url_is", "url_contains", "count"}
# Kinds that inspect ONE resolved element's state.
_ELEMENT_KINDS = {"text_equals", "value_is", "enabled", "disabled", "checked",
                  "unchecked", "attribute", "text_hidden", "element_hidden"}
_KINDS = _PAGE_KINDS | _ELEMENT_KINDS


async def _named_like_credential(loc) -> bool:
    """The element's own name/id says credential, whatever the target looked
    like: a password box after "show password", a textarea called api_key."""
    try:
        if await loc.count() == 0:
            return False
        for attr in ("name", "id"):
            if is_sensitive_name(await loc.first.get_attribute(attr, timeout=_PROBE_MS) or ""):
                return True
    except Exception:
        return False
    return False
# Kinds that cannot be evaluated without an `expected` value.
NEEDS_EXPECTED = {"count", "text_equals", "value_is", "attribute"}

_POLL_S = 0.25
_MAX_TIMEOUT_MS = 60_000
_PROBE_MS = 1000          # per-call cap on Playwright's own 30s auto-wait


def _norm(s: str) -> str:
    """Whitespace-normalised: HTML collapses runs of spaces/newlines anyway."""
    return " ".join(str(s).split())


def _first_line(e: Exception) -> str:
    return (str(e).strip().splitlines() or [type(e).__name__])[0][:160]


async def _element_check(root, kind: str, target: str, expected) -> tuple[bool, object, bool]:
    """Evaluate one element-state kind → ``(passed, actual, sensitive)``."""
    if kind == "text_hidden":
        n = await root.get_by_text(target).filter(visible=True).count()
        return n == 0, ("hidden" if n == 0 else f"{n}개 보임"), False
    if kind == "element_hidden":
        loc, _ = await resolve(root, target, visible_only=True)
        n = await loc.filter(visible=True).count()
        return n == 0, ("hidden" if n == 0 else f"{n}개 보임"), False

    loc, _ = await resolve(root, target)
    # count() first: the state getters below would otherwise block for
    # Playwright's full 30s when the element does not exist.
    if await loc.count() == 0:
        return False, f"요소를 찾을 수 없음: {target}", False
    el = loc.first
    try:
        if kind == "enabled":
            ok = await el.is_enabled(timeout=_PROBE_MS)
            return ok, "enabled" if ok else "disabled", False
        if kind == "disabled":
            ok = await el.is_disabled(timeout=_PROBE_MS)
            return ok, "disabled" if ok else "enabled", False
        if kind in ("checked", "unchecked"):
            on = await el.is_checked(timeout=_PROBE_MS)
            return on == (kind == "checked"), "checked" if on else "unchecked", False
        if kind == "text_equals":
            text = await el.inner_text(timeout=_PROBE_MS)
            return _norm(text) == _norm(expected), text.strip()[:200], False
        if kind == "value_is":
            # A credential field's value must not reach the report in clear:
            # judged by the ELEMENT (type=password / autocomplete) AND by how the
            # target is named (#otp, [name=api_token] on a plain text input) — the
            # same two signals interact uses when it echoes what it typed.
            secret = (is_sensitive_name(target) or await _is_credential_field(loc)
                      or await _named_like_credential(loc))
            value = await el.input_value(timeout=_PROBE_MS)
            shown: object = mask_value(value) if secret else value
            return value == str(expected), shown, secret
        if kind == "attribute":
            name, sep, want = str(expected).partition("=")
            name = name.strip()
            got = await el.get_attribute(name, timeout=_PROBE_MS)
            # A credential-named attribute (data-token=…), or a credential field's
            # `value` attribute. Other attributes of a password input — type,
            # placeholder — are not secret, so they stay readable.
            secret = is_sensitive_name(name) or (
                name.lower() == "value"
                and (is_sensitive_name(target) or await _is_credential_field(loc)
                     or await _named_like_credential(loc)))
            if got is None:
                shown = "(없음)"
            else:
                shown = mask_value(got) if secret else got
            if not sep:                                   # presence only
                return got is not None, shown, secret and got is not None
            # Secret even when the attribute is absent: the EXPECTED text is
            # what must not be written down then.
            return got == want, shown, secret
    except Exception as e:  # not an input / not checkable / detached mid-probe
        return False, f"검사 불가: {_first_line(e)}", False
    return False, f"unhandled kind {kind}", False   # pragma: no cover


async def _evaluate(session, kind: str, target: str, expected) -> tuple[bool, object, bool]:
    root = session.root
    if kind == "text_visible":
        # "visible somewhere": a VISIBLE match must exist. filter(visible=True)
        # (not .first.is_visible()) so a hidden first match doesn't mask a
        # visible later one — and so this agrees with element_visible on the
        # same page instead of contradicting it.
        ok = await root.get_by_text(target).filter(visible=True).count() > 0
        return ok, ok, False
    if kind == "element_visible":
        # Full D2 chain, probed for VISIBLE matches: "#form input" resolves as
        # CSS, visible text like "Order #123" lands on the text tier, and a
        # hidden testid that shares the asserted text can't win a tier and
        # shadow the visible match behind it.
        loc, _ = await resolve(root, target, visible_only=True)
        ok = await loc.filter(visible=True).count() > 0
        return ok, ok, False
    if kind == "url_is":
        url = session.page.url
        return url == target, url, False
    if kind == "url_contains":
        url = session.page.url
        return target in url, url, False
    if kind == "count":
        # count's verdict depends on WHICH population is counted — see
        # resolve_count_population: selectors count their strategy, everything
        # else counts text matches, and a colliding testid/role name never
        # silently switches the population.
        loc, _ = await resolve_count_population(root, target)
        n = await loc.count()
        try:
            return expected is not None and n == int(expected), n, False
        except (TypeError, ValueError):
            return False, f"{n} (expected not an int: {expected!r})", False
    if kind in NEEDS_EXPECTED and expected is None:
        return False, f"kind='{kind}'에는 expected가 필요합니다", False
    return await _element_check(root, kind, target, expected)


@tool(name="assert_",
      description="Assert a condition. kind ∈ text_visible|element_visible|url_is|"
                  "url_contains|count (page) · text_equals|value_is|enabled|disabled|"
                  "checked|unchecked|attribute|text_hidden|element_hidden (element "
                  "state). target is text/selector/url. expected: count → a number; "
                  "text_equals/value_is → the exact string; attribute → 'name=value' "
                  "(or just 'name' for presence). timeout_ms > 0 re-checks until it "
                  "passes (use it for results that appear/disappear asynchronously).")
async def assert_(kind: str, target: str, expected: str | None = None,
                  timeout_ms: int = 0) -> dict:
    if kind not in _KINDS:
        return {"passed": False, "kind": kind, "target": target,
                "expected": expected, "actual": f"unknown kind; expected {sorted(_KINDS)}"}

    session = await get_session()
    budget = max(0, min(int(timeout_ms or 0), _MAX_TIMEOUT_MS)) / 1000
    loop = asyncio.get_running_loop()
    start = loop.time()
    deadline = start + budget
    attempts = 0
    while True:
        attempts += 1
        passed, actual, sensitive = await _evaluate(session, kind, target, expected)
        remaining = deadline - loop.time()
        if passed or remaining <= 0:
            break
        await asyncio.sleep(min(_POLL_S, remaining))

    out = {"passed": passed, "kind": kind, "target": target,
           "expected": mask_value(expected) if sensitive and expected else expected,
           "actual": actual}
    if sensitive:
        out["sensitive"] = True
    if budget:
        out["waited_ms"] = int((loop.time() - start) * 1000)
        out["attempts"] = attempts
    return out
