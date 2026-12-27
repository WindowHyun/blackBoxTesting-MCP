"""Recorded tool calls → scenario steps (pure — no browser, no MCP SDK).

An interactive flow ("/ui-test …") is recorded call by call for the report. This
turns those calls into the JSON step format ``run_scenario`` / ``ui-blackbox run``
execute, so a flow built in chat can be promoted to a CI regression test.

Two things make this more than a field rename:

1. **Names differ.** The ``interact`` tool takes ``action="click"`` while the
   scenario step is ``{"action": "interact", "type": "click"}``; ``assert_`` →
   ``assert``; ``expect_dialog``'s ``action`` → ``dialog_action``. ``_FIELDS``
   is the explicit map (and tests pin it to the schema in ``testing/schema``).

2. **Secrets must not reach the file.** The report's ``raw`` is already masked
   (``"***"``), which would be a broken literal in a scenario — so the step is
   built from the call itself, at capture time. A value the user passed as
   ``${VAR}`` stays a placeholder (it is not a secret). A *literal* value typed
   into a credential field is NEVER stored: it becomes ``${PASSWORD}`` (or
   ``${TOKEN}``…), and the caller is told which environment variables to set.
   Distinct literals get distinct names (``PASSWORD``, ``PASSWORD_2``) via a
   salted hash, so two different passwords are not conflated into one variable
   and no plaintext (or unsalted hash) is kept in memory.
"""
from __future__ import annotations

import hashlib
import os
import re
from typing import Any

from . import secrets

_VAR = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")

# tool kwarg → scenario step field, per recordable tool. Tools absent here are
# not runnable by the scenario runner (reported as "unsupported", never dropped
# silently). ``None`` as a source-name means "no params".
_FIELDS: dict[str, tuple[str, dict[str, str]]] = {
    # tool:            (step action,   {tool kwarg: step field})
    "navigate":        ("navigate",    {"url": "url", "wait_until": "wait_until"}),
    "interact":        ("interact",    {"action": "type", "selector": "selector",
                                        "value": "value"}),
    "assert_":         ("assert",      {"kind": "kind", "target": "target",
                                        "expected": "expected",
                                        "timeout_ms": "timeout_ms"}),
    "assert_request":  ("assert_request", {
        "url_contains": "url_contains", "method": "method", "status": "status",
        "body_contains": "body_contains", "count": "count", "scope": "scope",
        "timeout_ms": "timeout_ms"}),
    "wait":            ("wait",        {"ms": "ms", "selector": "selector",
                                        "timeout_ms": "timeout_ms"}),
    "switch_frame":    ("switch_frame", {"selector": "selector"}),
    "expect_dialog":   ("expect_dialog", {"action": "dialog_action",
                                          "expected_text": "expected_text",
                                          "trigger": "trigger",
                                          "accept_text": "accept_text",
                                          "timeout_ms": "timeout_ms"}),
    "expect_popup":    ("expect_popup", {"trigger": "trigger", "expect_url": "expect_url",
                                         "timeout_ms": "timeout_ms"}),
    "expect_download": ("expect_download", {
        "trigger": "trigger", "save_as": "save_as", "expect_name": "expect_name",
        "expect_extension": "expect_extension", "min_bytes": "min_bytes",
        "timeout_ms": "timeout_ms"}),
    "switch_tab":      ("switch_tab",  {"index": "index"}),
    "set_viewport":    ("set_viewport", {"width": "width", "height": "height",
                                         "device": "device", "reset": "reset"}),
    "reset_session":   ("reset_session", {}),
    "save_state":      ("save_state",  {"name": "name"}),
    "load_state":      ("load_state",  {"name": "name"}),
    "mock_route":      ("mock_route",  {"pattern": "pattern", "body": "body",
                                        "status": "status",
                                        "content_type": "content_type"}),
    "unmock_route":    ("unmock_route", {"pattern": "pattern"}),
    "screenshot":      ("screenshot",  {}),
}

UNSUPPORTED = {
    "use_real_browser": "실 브라우저 전환은 시나리오 스텝이 아니다(환경/실행 방식)",
    "dismiss_banners": "시나리오 러너가 지원하지 않는 액션",
}

# Interact actions whose `value` is written into a field — the only place a
# credential literal can sit.
_VALUE_WRITERS = {"type", "type_keys", "select", "press"}

# Placeholder base name chosen from the field's selector (order matters).
# (substring needles, whole-word tokens, name). Short tokens ("pw", "pin") are
# matched as whole words only — "pin" must not fire inside "shipping".
_NAME_HINTS = (
    (("password", "passwd", "pwd", "비밀번호", "패스워드", "암호"), ("pw", "pass"), "PASSWORD"),
    (("api_key", "apikey"), (), "API_KEY"),
    (("token",), (), "TOKEN"),
    (("인증번호",), ("otp",), "OTP"),
    ((), ("pin",), "PIN"),
    (("secret", "credential"), (), "SECRET"),
)
_WORDS = re.compile(r"[^a-z0-9]+")

# Step fields that can spell a credential out: tool → ((field, is it a URL), …)
_CARRIERS = {
    "navigate": (("url", True),),
    "expect_popup": (("expect_url", True),),
    "assert_": (("expected", True),),                  # URL assertions only
    "assert_request": (("url_contains", True), ("body_contains", False)),
}
_USERINFO = re.compile(r"(://[^/?#@:]*:)([^/?#]+)(?=@)")      # user:PASSWORD@host
_URL_PARTS = re.compile(r"([?#&;])")

_SALT = os.urandom(8)
_NAMES: dict[str, str] = {}          # salted digest of a literal → placeholder name
_COUNTS: dict[str, int] = {}


def reset() -> None:
    """Flow boundary: forget the literal→name assignments (and rotate the salt)."""
    global _SALT
    _NAMES.clear()
    _COUNTS.clear()
    _SALT = os.urandom(8)


def _base_name(selector: str) -> str:
    low = (selector or "").lower()
    words = set(_WORDS.split(low))
    for needles, tokens, name in _NAME_HINTS:
        if any(n in low for n in needles) or words & set(tokens):
            return name
    return "SECRET"


def _placeholder_for(literal: str, selector: str) -> str:
    key = hashlib.sha256(_SALT + literal.encode("utf-8")).hexdigest()
    name = _NAMES.get(key)
    if name is None:
        base = _base_name(selector)
        _COUNTS[base] = _COUNTS.get(base, 0) + 1
        name = base if _COUNTS[base] == 1 else f"{base}_{_COUNTS[base]}"
        _NAMES[key] = name
    return "${" + name + "}"


def _with_placeholders(text: str, *, is_url: bool) -> str:
    """A URL or request filter with its credential values turned into ${VAR}s."""
    def swap(m):
        quote, name, sep, val = m.groups()
        q = val[0] if val[:1] in ('"', "'") else ""
        literal = val[len(q):len(val) - len(q)]
        if (not secrets.names_a_credential(name) or not literal
                or literal[0] in "{[" or _VAR.search(literal)):    # {[ : see below
            return m.group(0)
        return f"{quote}{name}{quote}{sep}{q}{_placeholder_for(literal, name)}{q}"

    def userinfo(m):
        pw = m.group(2)
        return m.group(1) + (pw if _VAR.search(pw) else _placeholder_for(pw, "password"))

    def renamed(m):
        # "author" only looks sensitive: it must not count in the last look below.
        quote, name, sep, val = m.groups()
        accident = secrets.is_sensitive_name(name) and not secrets.names_a_credential(name)
        return f"{quote}x{quote}{sep}{val}" if accident else m.group(0)

    def each_pair(fn, s):
        # A URL is split first: "http:" would otherwise swallow all that follows.
        return "".join(secrets.KV_PAIR.sub(fn, part)
                       for part in (_URL_PARTS.split(s) if is_url else [s]))

    out = each_pair(swap, _USERINFO.sub(userinfo, text, count=1) if is_url else text)
    # Still a credential once those names are set aside? Then it has a
    # shape the pairs do not cover (an object, an XML element): hide all of it.
    if secrets.has_literal_credential(each_pair(renamed, out)):
        return _placeholder_for(text, "secret")
    return out


def build_step(tool_name: str, bound: dict[str, Any], *,
               sensitive: bool = False) -> tuple[dict | None, str | None]:
    """One recorded call → ``(step, None)`` or ``(None, reason)`` if not exportable.

    ``bound`` are the arguments the caller actually passed (defaults omitted, so
    they don't bloat the scenario). ``sensitive`` is interact's runtime verdict
    that the target is a credential field (type=password …).
    """
    if tool_name in UNSUPPORTED:
        return None, UNSUPPORTED[tool_name]
    if tool_name not in _FIELDS:
        return None, "시나리오로 변환할 수 없는 도구"
    action, field_map = _FIELDS[tool_name]

    step: dict[str, Any] = {"action": action}
    for kwarg, field in field_map.items():
        if kwarg in bound and bound[kwarg] is not None:
            step[field] = bound[kwarg]

    if tool_name == "interact":
        val = step.get("value")
        # press takes a key name ("Enter", "Control+a"), which is not what the
        # field holds; only a single character could be part of a secret.
        writes = (step.get("type") in _VALUE_WRITERS
                  and not (step.get("type") == "press" and len(str(val)) > 1))
        if (isinstance(val, str) and writes and not _VAR.search(val)
                and (sensitive or secrets.is_sensitive_name(str(step.get("selector", ""))))):
            step["value"] = _placeholder_for(val, str(step.get("selector", "")))

    if tool_name == "assert_" and secrets.secret_expectation(step, sensitive):
        # "value_is" compares the whole string; "attribute" is "name=value".
        expected = str(step.get("expected", ""))
        name, sep, literal = (expected.partition("=") if step.get("kind") == "attribute"
                              else ("", "", expected))
        if literal and not _VAR.search(literal):
            step["expected"] = name + sep + _placeholder_for(literal, str(step.get("target", "")))

    # Values the run already resolved from ${VAR} (URLs/tokens that leaked into a
    # literal) go back to their placeholder. Nothing else is rewritten: the step
    # is replayed, so a typed payload must stay exactly what was typed.
    for key, v in list(step.items()):
        if isinstance(v, str):
            step[key] = secrets.unresolve(v)

    # A credential written into a URL or a request filter. Done last, so a value
    # that came from ${VAR} has already got its own name back.
    url_expected = str(step.get("kind", "")).startswith("url_")
    for field, is_url in _CARRIERS.get(tool_name, ()):
        value = step.get(field)
        if (isinstance(value, str) and (field != "expected" or url_expected)
                and secrets.has_literal_credential(value)):
            step[field] = _with_placeholders(value, is_url=is_url)
    return step, None


def referenced_vars(steps: list[dict]) -> list[str]:
    """Every ${VAR} name the steps use, in first-seen order."""
    seen: list[str] = []
    for step in steps:
        for v in step.values():
            if isinstance(v, str):
                for m in _VAR.findall(v):
                    name = m[2:-1]
                    if name not in seen:
                        seen.append(name)
    return seen
