"""Scenario step validation — catch authoring mistakes BEFORE (or alongside) a run.

Why this exists: the runner reads optional step fields with ``step.get(...)``,
so a misspelled optional key is not an error — it is silently ignored and the
step runs with the DEFAULT behavior instead of what the author asked for:
``"retyr": 2`` runs with no retries, a misspelled ``timeout_ms`` falls back to
the 10s default, and ``"expect_staus": 404`` falls back to the default verdict,
which fails the very 404 page the author meant to assert. Scenarios are usually
authored by an LLM, which makes this class of mistake common, and the only
existing guard was "missing required field" at run time.

This module is pure (no browser, no MCP SDK — the CLI path must not import
``mcp``), so it can run in ``ui-blackbox validate``, in the MCP
``validate_scenario`` tool, and at the head of every run.

Severity model
- ``error``   — the step cannot do what the author meant (unknown action,
  missing required field, wrong type, bad enum value). The runner still fails
  such a step at run time exactly as before; validation only says so earlier.
- ``warning`` — the step will run, but something is probably not what the author
  meant (unknown key, unresolved ``${VAR}``).

Keys beginning with ``_`` are treated as comments and ignored (the authoring
kit from ``generate_scenario`` itself carries a ``_note`` key).
"""
from __future__ import annotations

import difflib
from dataclasses import dataclass
from typing import Any

from ..tools.assertion import _KINDS as _ASSERT_KINDS
from ..tools.assertion import NEEDS_EXPECTED
from ..tools.interact import _ACTIONS as _INTERACT_ACTIONS
from ..tools.interact import _NEEDS_VALUE as _INTERACT_NEEDS_VALUE
from . import secrets

ERROR, WARNING = "error", "warning"

# Keys any step may carry (runner passthrough / flow control).
_COMMON = ("action", "tag", "priority", "retry")

_WAIT_UNTIL = ("load", "domcontentloaded", "networkidle", "commit")
_DIALOG_ACTIONS = ("accept", "dismiss")
_SNAPSHOT_MODES = ("a11y", "dom")
_HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")


@dataclass(frozen=True)
class _Spec:
    """What one action accepts. ``str_fields`` must be strings, ``int_fields``
    must be integers; ``enums`` maps a field to its allowed values."""
    required: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()
    str_fields: tuple[str, ...] = ()
    int_fields: tuple[str, ...] = ()
    bool_fields: tuple[str, ...] = ()
    enums: tuple[tuple[str, tuple[str, ...]], ...] = ()


_ASSERT = _Spec(
    required=("kind", "target"), optional=("expected", "timeout_ms"),
    str_fields=("target",), int_fields=("timeout_ms",),
    enums=(("kind", tuple(sorted(_ASSERT_KINDS))),))

# Mirrors runner._dispatch_resolved — one entry per action it can run. The
# runner is the source of truth for which keys it reads; keep them in step
# (tests/test_schema.py pins every runner action to a spec).
SPECS: dict[str, _Spec] = {
    "navigate": _Spec(required=("url",), optional=("wait_until", "expect_status"),
                      str_fields=("url",), int_fields=("expect_status",),
                      enums=(("wait_until", _WAIT_UNTIL),)),
    "interact": _Spec(required=("selector", "type"), optional=("value",),
                      str_fields=("selector", "value"),
                      enums=(("type", tuple(sorted(_INTERACT_ACTIONS))),)),
    "assert": _ASSERT,
    "assert_": _ASSERT,
    "assert_request": _Spec(
        required=("url_contains",),
        optional=("method", "status", "body_contains", "count", "scope", "timeout_ms"),
        str_fields=("url_contains", "method", "body_contains"),
        int_fields=("status", "count", "timeout_ms"),
        enums=(("scope", ("action", "all")),
               ("method", _HTTP_METHODS))),
    "snapshot": _Spec(optional=("mode", "focus", "depth"),
                      str_fields=("focus",), int_fields=("depth",),
                      enums=(("mode", _SNAPSHOT_MODES),)),
    "wait": _Spec(optional=("ms", "selector", "timeout_ms"),
                  str_fields=("selector",), int_fields=("ms", "timeout_ms")),
    "switch_frame": _Spec(optional=("selector",), str_fields=("selector",)),
    "expect_popup": _Spec(required=("trigger",), optional=("expect_url", "timeout_ms"),
                          str_fields=("trigger", "expect_url"), int_fields=("timeout_ms",)),
    "switch_tab": _Spec(optional=("index",), int_fields=("index",)),
    "expect_download": _Spec(
        required=("trigger",),
        optional=("save_as", "expect_name", "expect_extension", "min_bytes", "timeout_ms"),
        str_fields=("trigger", "save_as", "expect_name", "expect_extension"),
        int_fields=("min_bytes", "timeout_ms")),
    "reset_session": _Spec(),
    "save_state": _Spec(optional=("name",), str_fields=("name",)),
    "load_state": _Spec(optional=("name",), str_fields=("name",)),
    "mock_route": _Spec(required=("pattern",),
                        optional=("body", "status", "content_type"),
                        str_fields=("pattern", "body", "content_type"),
                        int_fields=("status",)),
    "unmock_route": _Spec(optional=("pattern",), str_fields=("pattern",)),
    "screenshot": _Spec(),
    "set_viewport": _Spec(optional=("width", "height", "device", "reset"),
                          str_fields=("device",), int_fields=("width", "height"),
                          bool_fields=("reset",)),
    "expect_dialog": _Spec(
        required=("trigger",),
        optional=("dialog_action", "expected_text", "accept_text", "timeout_ms"),
        str_fields=("trigger", "expected_text", "accept_text"),
        int_fields=("timeout_ms",),
        enums=(("dialog_action", _DIALOG_ACTIONS),)),
}


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _issue(step_no: int, action: Any, level: str, field: str | None, message: str) -> dict:
    return {"step": step_no, "action": action if isinstance(action, str) else None,
            "level": level, "field": field, "message": message}


def _validate_step(step_no: int, step: Any) -> list[dict]:
    if not isinstance(step, dict):
        return [_issue(step_no, None, ERROR, None,
                       f"스텝은 객체여야 합니다 (받은 값: {type(step).__name__})")]
    action = step.get("action")
    if not isinstance(action, str) or not action:
        return [_issue(step_no, None, ERROR, "action", "'action' 필드가 없습니다")]
    spec = SPECS.get(action)
    if spec is None:
        known = sorted(a for a in SPECS if a != "assert_")
        near = difflib.get_close_matches(action, known, n=1, cutoff=0.6)
        hint = f" — '{near[0]}'를 의도하셨나요?" if near else f" (지원: {', '.join(known)})"
        return [_issue(step_no, action, ERROR, "action", f"알 수 없는 action '{action}'{hint}")]

    out: list[dict] = []
    allowed = set(_COMMON) | set(spec.required) | set(spec.optional)

    # unknown keys → warning (+ closest valid key). "_x" keys are comments.
    for key in step:
        if key in allowed or (isinstance(key, str) and key.startswith("_")):
            continue
        near = difflib.get_close_matches(str(key), sorted(allowed), n=1, cutoff=0.6)
        hint = (f" — '{near[0]}'를 의도하셨나요?" if near
                else f" ('{action}'가 받는 필드: {', '.join(sorted(allowed - {'action'}))})")
        out.append(_issue(step_no, action, WARNING, str(key),
                          f"알 수 없는 필드 '{key}'는 무시됩니다{hint}"))

    for key in spec.required:
        if key not in step:
            out.append(_issue(step_no, action, ERROR, key, f"필수 필드 '{key}'가 없습니다"))

    for key in spec.str_fields:
        val = step.get(key)
        if key in step and val is not None and not isinstance(val, str):
            extra = (" — JSON 본문이면 문자열로 직렬화하세요" if key == "body" else "")
            out.append(_issue(step_no, action, ERROR, key,
                              f"'{key}'는 문자열이어야 합니다 (받은 값: "
                              f"{type(val).__name__}){extra}"))

    for key in spec.int_fields:
        if key in step and step[key] is not None and not _is_int(step[key]):
            out.append(_issue(step_no, action, ERROR, key,
                              f"'{key}'는 정수여야 합니다 (받은 값: "
                              f"{type(step[key]).__name__})"))

    for key in spec.bool_fields:
        if key in step and step[key] is not None and not isinstance(step[key], bool):
            out.append(_issue(step_no, action, ERROR, key,
                              f"'{key}'는 true/false여야 합니다 (받은 값: "
                              f"{type(step[key]).__name__})"))

    for key, choices in spec.enums:
        val = step.get(key)
        if key in step and val is not None and val not in choices:
            near = difflib.get_close_matches(str(val), choices, n=1, cutoff=0.6)
            hint = f" — '{near[0]}'를 의도하셨나요?" if near else ""
            out.append(_issue(step_no, action, ERROR, key,
                              f"'{key}' 값 '{val}'은(는) 올바르지 않습니다 "
                              f"(허용: {', '.join(choices)}){hint}"))

    # retry is tolerated as a numeric string by the runner (_as_retry), but
    # garbage silently means "no retries".
    if "retry" in step and step["retry"] is not None:
        r = step["retry"]
        ok = _is_int(r) or (isinstance(r, str) and r.strip().lstrip("-").isdigit())
        if not ok:
            out.append(_issue(step_no, action, ERROR, "retry",
                              f"'retry'는 정수여야 합니다 (받은 값: {r!r}) — 재시도가 "
                              "조용히 0회로 처리됩니다"))

    # cross-field rules
    if action == "interact" and step.get("type") in _INTERACT_NEEDS_VALUE \
            and step.get("value") is None:
        out.append(_issue(step_no, action, ERROR, "value",
                          f"type='{step.get('type')}'에는 'value'가 필요합니다"))
    if action == "wait" and step.get("ms") is None and step.get("selector") is None:
        out.append(_issue(step_no, action, ERROR, None,
                          "'ms' 또는 'selector' 중 하나가 필요합니다"))
    if action == "set_viewport":
        modes = sum([bool(step.get("reset")), step.get("device") is not None,
                     step.get("width") is not None or step.get("height") is not None])
        if modes != 1:
            out.append(_issue(step_no, action, ERROR, None,
                              "정확히 하나를 지정하세요: width+height, device, 또는 reset=true"))
        elif (step.get("device") is None and not step.get("reset")
              and (step.get("width") is None or step.get("height") is None)):
            out.append(_issue(step_no, action, ERROR, None,
                              "width와 height를 함께 지정하세요"))
    if action in ("assert", "assert_") and step.get("kind") in NEEDS_EXPECTED:
        kind = step.get("kind")
        exp = step.get("expected")
        if exp is None:
            what = "(숫자)" if kind == "count" else "(비교할 값)"
            out.append(_issue(step_no, action, ERROR, "expected",
                              f"kind='{kind}'에는 'expected'{what}가 필요합니다 — 없으면 "
                              "항상 실패합니다"))
        elif kind == "count":
            try:
                int(exp)
            except (TypeError, ValueError):
                out.append(_issue(step_no, action, ERROR, "expected",
                                  f"count의 'expected'는 숫자여야 합니다 (받은 값: {exp!r})"))

    # ${VAR} that has no value in this process's environment. Names only —
    # never the resolved values.
    missing: list[str] = []
    blocked: list[str] = []
    for key, val in step.items():
        if isinstance(val, str):
            for name in secrets.unresolved_vars(val):
                if name not in missing:
                    missing.append(name)
            for name in secrets.blocked_vars(val):
                if name not in blocked:
                    blocked.append(name)
    if blocked:
        out.append(_issue(step_no, action, WARNING, None,
                          f"SCENARIO_ENV_PREFIXES가 읽기를 차단한 환경변수: "
                          f"{', '.join(blocked)} — 실행 시 ${{...}} 문자열 그대로 입력됩니다 "
                          "(허용 접두사로 이름을 바꾸세요)"))
    if missing:
        out.append(_issue(step_no, action, WARNING, None,
                          f"환경변수가 설정되지 않았습니다: {', '.join(missing)} — "
                          "실행 시 ${...} 문자열 그대로 입력됩니다"))
    return out


def validate_steps(steps: Any) -> list[dict]:
    """Validate a scenario's step list; returns issue dicts (empty == clean).

    Each issue: ``{step, action, level, field, message}`` (``step`` is 1-based,
    matching the report). Never raises.
    """
    if not isinstance(steps, list):
        return [_issue(0, None, ERROR, None,
                       f"steps는 배열이어야 합니다 (받은 값: {type(steps).__name__})")]
    if not steps:
        return [_issue(0, None, ERROR, None, "스텝이 하나도 없습니다")]
    issues: list[dict] = []
    navigated = False
    for i, step in enumerate(steps, start=1):
        issues.extend(_validate_step(i, step))
        act = step.get("action") if isinstance(step, dict) else None
        if act == "navigate":
            navigated = True
        elif (act == "set_viewport" and navigated
              and step.get("device") not in (None, "list")):
            issues.append(_issue(i, act, WARNING, "device",
                                 "device 전환은 컨텍스트를 재생성해 현재 페이지가 초기화됩니다 "
                                 "(mock_route도 해제) — navigate 앞에 두세요"))
    return issues


def counts(issues: list[dict]) -> dict[str, int]:
    return {"errors": sum(1 for i in issues if i["level"] == ERROR),
            "warnings": sum(1 for i in issues if i["level"] == WARNING)}


def as_validation(issues: list[dict]) -> dict:
    """The shape stored under ``result["validation"]`` / returned by the tool."""
    return {**counts(issues), "issues": issues}


def format_issue(issue: dict) -> str:
    where = f"step {issue['step']}" if issue.get("step") else "scenario"
    act = f" ({issue['action']})" if issue.get("action") else ""
    mark = "✗" if issue["level"] == ERROR else "!"
    return f"{mark} {where}{act}: {issue['message']}"
