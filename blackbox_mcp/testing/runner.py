"""Scenario execution engine (SM-01, SM-02, SM-05~08, SM-10).

Runs an ordered list of JSON steps, dispatching each to the same primitives the
core tools use, and produces a result that conforms to DESIGN §6.1:

  step, action, raw, selector_input, resolved_by, expected, actual, passed,
  duration_ms, screenshot, console_errors, network_errors, severity,
  ai_reason, ai_suggestion

Notes
- The MCP server has no LLM, so ``ai_reason``/``ai_suggestion`` are rule-based
  (deterministic) hints here; a host LLM (Claude) can enrich them when driving
  interactively. They still give real value on failures.
- Console/network errors are attributed to the step that produced them by
  slicing the session buffers around each step (SM-06).
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Any

from ..browser import get_session
from ..browser.session import forget_resolved_secrets
from ..config import CONFIG, effective_browser
from ..tools.assertion import assert_
from ..tools.dialog import expect_dialog
from ..tools.download import expect_download
from ..tools.frame import switch_frame
from ..tools.interact import interact
from ..tools.navigate import navigate
from ..tools.mock import mock_route, unmock_route
from ..tools.popup import expect_popup
from ..tools.request import assert_request
from ..tools.session import reset_session
from ..tools.snapshot import snapshot
from ..tools.state import load_state, save_state
from ..tools.tabs import switch_tab
from ..tools.viewport import set_viewport
from ..tools.wait import wait
from . import a11y, report, schema, secrets


def empty_result(name: str) -> dict[str, Any]:
    return {"name": name, "steps": [], "summary": report.summarize([])}


# Single severity implementation lives in report.classify_failure.
_severity = report.classify_failure


def _as_retry(value) -> int:
    """Tolerant step-level retry count ("2", 2, garbage → 0..N, never raises)."""
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _append_skipped(result: dict, steps: list[dict], *, failed_idx: int) -> None:
    """Record the steps that never ran (early stop) as skipped — schema-shaped
    records so summaries/JUnit/renderers see the whole scenario, not a
    silently truncated one."""
    for j, rest in enumerate(steps[failed_idx:], start=failed_idx + 1):
        result["steps"].append(secrets.scrub_record(report.step_record(
            step=j,
            action=rest.get("action"),
            raw=secrets.mask_step(rest),
            selector_input=rest.get("selector") or rest.get("target"),
            actual=f"not run (step {failed_idx} failed)",
            passed=False,
            skipped=True,
            tag=rest.get("tag"),
            priority=rest.get("priority"),
            ai_reason="이전 스텝 실패로 미실행",
        )))


def _resolve_step(step: dict) -> tuple[dict, list[str]]:
    """Substitute ``${VAR}`` in every string field of a step.

    Resolution used to happen at two call sites only — ``navigate.url`` and
    ``interact.value`` — so an assert target, wait selector, popup expect_url,
    mock pattern or dialog text kept the literal ``"${VAR}"`` and could never
    match. The unresolved-var warning came from those same two sites, so a
    typo'd ``${BAES_URL}`` failed with no hint at all.

    Returns a COPY plus the vars that had no environment value. The report's
    ``raw``/``selector_input`` are built from the ORIGINAL step, so what lands
    on disk is still the placeholder, never a resolved secret.
    """
    out: dict[str, Any] = {}
    missing: list[str] = []
    for key, value in step.items():
        if isinstance(value, str):
            for name in secrets.unresolved_vars(value):
                if name not in missing:
                    missing.append(name)
            out[key] = secrets.resolve(value)
        else:
            out[key] = value
    return out, missing


def _blocked_vars(step: dict) -> list[str]:
    """${VAR} names in a step that SCENARIO_ENV_PREFIXES refuses to resolve."""
    blocked: list[str] = []
    for value in step.values():
        for name in secrets.blocked_vars(value):
            if name not in blocked:
                blocked.append(name)
    return blocked


async def _dispatch(step: dict) -> dict:
    """Resolve ``${VAR}`` across the step, run it, and annotate missing vars."""
    resolved, missing = _resolve_step(step)
    blocked = _blocked_vars(step)
    out = await _dispatch_resolved(resolved)
    notes = []
    if missing:
        notes.append(f"env var(s) not set: {', '.join(missing)} — "
                     "the literal ${...} placeholder was used")
    if blocked:
        notes.append(f"env var(s) blocked by SCENARIO_ENV_PREFIXES: {', '.join(blocked)} — "
                     "the literal ${...} placeholder was used")
    if notes:
        prev = out.get("ai_suggestion")
        note = " · ".join(notes)
        out["ai_suggestion"] = f"{prev} · {note}" if prev else note
    return out


async def _dispatch_resolved(step: dict) -> dict:
    """Execute a single step; return partial result fields (no I/O on buffers)."""
    action = step.get("action", "")
    out: dict[str, Any] = {
        "expected": None, "actual": None, "passed": False,
        "resolved_by": None, "ai_reason": "", "ai_suggestion": None,
    }

    # Clear errors for malformed steps (common with LLM-authored scenarios) —
    # better than a bare KeyError surfaced as a generic exception.
    _required = {"navigate": ["url"], "interact": ["selector"],
                 "assert": ["kind", "target"], "assert_": ["kind", "target"],
                 "assert_request": ["url_contains"]}
    missing = [k for k in _required.get(action, []) if k not in step]
    if missing:
        out.update(actual=f"missing required field(s): {', '.join(missing)}",
                   passed=False, ai_reason="malformed step",
                   ai_suggestion=f"add {missing} to the '{action}' step")
        return out

    if action == "navigate":
        res = await navigate(step["url"], step.get("wait_until"))
        status = res.get("status")
        expect = step.get("expect_status")  # opt-in: assert an exact status
        if res.get("error"):
            # DNS / refused / TLS / proxy failure — the page never loaded, so a
            # status-based verdict would wrongly read the absent status as "fine".
            out.update(expected=(f"HTTP {expect}" if expect is not None else "도착 (2xx/3xx)"),
                       actual=res["error"], passed=False,
                       severity_hint=report.severity_hint("navigate", res),
                       ai_reason="navigation failed before a response",
                       ai_suggestion="확인: URL/DNS, 프록시(PROXY_SERVER), 인증서"
                                     "(IGNORE_HTTPS_ERRORS), 사내망 접근 권한")
            return out
        if expect is not None:
            ok = status == expect
            reason = f"expected HTTP {expect}, got {status}"
            suggestion = None if ok else f"server returned {status}, not {expect}"
            # expect_status IS an assertion on the navigate, so a mismatch that
            # is NOT a server error (expected 500 via a mock, got 200) is an
            # assertion failure — severity_hint below only speaks for 4xx/5xx.
            if not ok:
                out["severity_hint"] = "assertion"
        else:
            # status is None on file:// or when the settle timed out (no response
            # object) — treat as reachable. A real 4xx/5xx is a failed load.
            ok = status is None or status < 400
            reason = f"navigated to {secrets.url_field(res.get('url'))} (status {status})"
            suggestion = None if ok else (f"navigation returned HTTP {status} — server "
                                          "error or missing page (set expect_status to allow)")
        out.update(expected=(f"HTTP {expect}" if expect is not None else "도착 (2xx/3xx)"),
                   actual=f"“{res.get('title')}” · HTTP {status}",
                   # a real 4xx/5xx outranks the assertion framing: "the server
                   # errored" is the more actionable finding.
                   severity_hint=(report.severity_hint("navigate", res)
                                  or out.get("severity_hint")),
                   passed=ok, ai_reason=reason, ai_suggestion=suggestion)
        if not res.get("settled"):
            out["ai_reason"] += " · load not settled (proceeded on timeout)"

    elif action == "interact":
        res = await interact(step.get("type"), step["selector"], step.get("value"))
        out.update(expected=f"{step.get('type')} ok", actual=res.get("detail") or res.get("error"),
                   passed=bool(res.get("ok")), resolved_by=res.get("resolved_by"),
                   sensitive=bool(res.get("sensitive")))
        out["ai_reason"] = (f"{step.get('type')} via {res.get('resolved_by')} selector"
                            if res.get("ok") else "action failed")
        if not res.get("ok"):
            out["ai_suggestion"] = "element not found or not actionable — selector may have changed"

    elif action in ("assert", "assert_"):
        res = await assert_(step["kind"], step["target"], step.get("expected"),
                            step.get("timeout_ms") or 0)
        # res["expected"] is already masked for a credential field's value_is.
        out.update(expected=res.get("expected") or step["kind"], actual=res.get("actual"),
                   passed=bool(res.get("passed")), sensitive=bool(res.get("sensitive")))
        out["ai_reason"] = f"{step['kind']} {'held' if res.get('passed') else 'did not hold'}"
        if not res.get("passed"):
            out["ai_suggestion"] = f"expected {step['kind']} on '{step['target']}' — verify the target"

    elif action == "assert_request":
        res = await assert_request(
            step["url_contains"], step.get("method"), step.get("status"),
            step.get("body_contains"), step.get("count"), step.get("scope", "action"),
            step.get("timeout_ms") or 0)
        want = " ".join(str(x) for x in (step.get("method"),
                                         secrets.redact_fragment(step["url_contains"])) if x)
        # body_contains/URLs can carry resolved secrets: show the redacted forms
        out.update(expected=secrets.redact_url(want), actual=res.get("actual"),
                   passed=bool(res.get("passed")))
        out["ai_reason"] = f"요청 {'발견' if res.get('passed') else '조건 불일치'}"
        if not res.get("passed"):
            seen = res.get("recent_requests") or []
            tail = (" · 최근 요청: " + "; ".join(
                f"{r['method']} {r['url']}" + (f"→{r['status']}" if "status" in r else "")
                for r in seen[-3:])) if seen else " · 이 구간에 요청이 없습니다"
            out["ai_suggestion"] = (res.get("hint") or
                                    "url_contains/method/status 조건과 scope를 확인") + tail

    elif action == "set_viewport":
        res = await set_viewport(step.get("width"), step.get("height"), step.get("device"),
                                 bool(step.get("reset", False)))
        vs = res.get("viewport") or {}
        shown = (f"{vs.get('width')}x{vs.get('height')}" if vs else
                 (res.get("error") or "ok"))
        out.update(expected=step.get("device") or ("reset" if step.get("reset") else
                   f"{step.get('width')}x{step.get('height')}"),
                   actual=shown, passed=bool(res.get("ok")),
                   ai_reason=f"viewport {res.get('mode') or 'unchanged'}")
        if not res.get("ok"):
            out["ai_suggestion"] = res.get("error") or "viewport 변경 실패"
            if res.get("did_you_mean"):
                out["ai_suggestion"] += f" — 혹시: {', '.join(res['did_you_mean'][:3])}"

    elif action == "snapshot":
        snap = await snapshot(step.get("mode", "a11y"), step.get("focus"), step.get("depth"))
        out.update(expected="snapshot", actual=f"{len(snap)} chars", passed=True,
                   ai_reason="captured page snapshot")

    elif action == "wait":
        # timeout_ms must ride along: a slow-by-design page (or a sluggish
        # intranet server) needs a longer budget than the 10s default, and
        # dropping the field silently capped every wait at 10s.
        res = await wait(step.get("ms"), step.get("selector"),
                         step.get("timeout_ms", 10000))
        out.update(expected="wait", actual=res.get("waited"), passed=bool(res.get("ok")),
                   ai_reason=f"waited {res.get('waited')}")
        if not res.get("ok"):
            out["ai_suggestion"] = res.get("error") or "대기 조건이 시간 내에 충족되지 않음"

    elif action == "switch_frame":
        res = await switch_frame(step.get("selector"))
        out.update(expected="frame switch", actual=res.get("context"),
                   passed=bool(res.get("ok")), ai_reason=f"context → {res.get('context')}")
        if res.get("matched") is False:
            miss = res.get("missing_at") or {}
            out["ai_suggestion"] = (
                f"iframe not found at depth {miss.get('depth')}: "
                f"{miss.get('selector')!r} — 중첩 iframe은 '#outer >>> #inner'로 체인")

    elif action == "expect_popup":
        if "trigger" not in step:
            out.update(actual="missing required field(s): trigger", passed=False,
                       ai_reason="malformed step",
                       ai_suggestion="add 'trigger' to the expect_popup step")
        else:
            res = await expect_popup(step["trigger"], expect_url=step.get("expect_url"),
                                     timeout_ms=step.get("timeout_ms", 30000))
            ok = bool(res.get("passed"))
            out.update(expected=step.get("expect_url") or "popup",
                       actual=res.get("url") or res.get("error"), passed=ok,
                       resolved_by=res.get("resolved_by"),
                       ai_reason="popup opened" if ok else "popup not opened as expected")
            if not ok:
                out["ai_suggestion"] = ("트리거가 새 창/탭을 여는지 확인 "
                                        "(팝업 차단·target=_blank 여부)")

    elif action == "switch_tab":
        res = await switch_tab(step.get("index", 0))
        out.update(expected="tab switch", actual=res.get("url") or res.get("error"),
                   passed=bool(res.get("ok")), ai_reason=f"tab → {step.get('index', 0)}")

    elif action == "expect_download":
        if "trigger" not in step:
            out.update(actual="missing required field(s): trigger", passed=False,
                       ai_reason="malformed step",
                       ai_suggestion="add 'trigger' to the expect_download step")
        else:
            res = await expect_download(
                step["trigger"], save_as=step.get("save_as"),
                expect_name=step.get("expect_name"),
                expect_extension=step.get("expect_extension"),
                min_bytes=step.get("min_bytes", 1),
                timeout_ms=step.get("timeout_ms", 30000))
            ok = bool(res.get("passed"))
            out.update(expected=(step.get("expect_name") or step.get("expect_extension")
                                 or "download"),
                       actual=(f"{res.get('filename')} ({res.get('size_bytes')}B)" if ok
                               else res.get("error")),
                       passed=ok, resolved_by=res.get("resolved_by"),
                       ai_reason="download verified" if ok else "download not verified")
            if not ok:
                out["ai_suggestion"] = ("트리거가 실제로 파일을 내려받는지, 서버가 "
                                        "에러 페이지를 대신 반환하지 않는지 확인")

    elif action == "reset_session":
        res = await reset_session()
        out.update(expected="reset", actual=res.get("message"), passed=bool(res.get("ok")),
                   ai_reason="session reset")

    elif action in ("save_state", "load_state"):
        fn = save_state if action == "save_state" else load_state
        res = await fn(step.get("name", "default"))
        ok = bool(res.get("ok"))
        out.update(expected=action, actual=res.get("path") or res.get("error"),
                   passed=ok, ai_reason=f"{action} {'ok' if ok else 'failed'}")
        if not ok:
            out["ai_suggestion"] = ("save_state로 먼저 저장했는지, 실 브라우저 모드가 "
                                    "아닌지 확인 (load_state는 번들/채널 전용)")

    elif action == "mock_route":
        if "pattern" not in step:
            out.update(actual="missing required field(s): pattern", passed=False,
                       ai_reason="malformed step",
                       ai_suggestion="add 'pattern' to the mock_route step")
        else:
            res = await mock_route(step["pattern"], body=step.get("body", ""),
                                   status=step.get("status", 200),
                                   content_type=step.get("content_type",
                                                         "application/json"))
            out.update(expected="mock armed", actual=res.get("pattern") or res.get("error"),
                       passed=bool(res.get("ok")), ai_reason="network mock armed")

    elif action == "unmock_route":
        res = await unmock_route(step.get("pattern"))
        out.update(expected="mock removed", actual=f"active={res.get('active')}",
                   passed=bool(res.get("ok")), ai_reason="network mock removed")

    elif action == "screenshot":
        # the actual capture happens in run() (it owns name/idx); flag it.
        out.update(expected="screenshot", actual="captured", passed=True,
                   ai_reason="explicit screenshot step", force_screenshot=True)

    elif action == "expect_dialog":
        # timeout_ms must ride along: a dialog raised after a server round trip
        # needs more than the default window, and dropping the field silently
        # capped every expect_dialog step at it.
        res = await expect_dialog(step.get("dialog_action", "accept"),
                                  step.get("expected_text"), step.get("trigger"),
                                  step.get("accept_text"),
                                  **({"timeout_ms": step["timeout_ms"]}
                                     if "timeout_ms" in step else {}))
        out.update(expected=step.get("expected_text") or "dialog",
                   actual=res.get("message") or res.get("error"),
                   passed=bool(res.get("passed")),
                   ai_reason=f"dialog {res.get('dialog_type')} {res.get('handled')}")
        if not res.get("passed"):
            out["ai_suggestion"] = "expected dialog did not appear or text mismatch"

    else:
        out.update(actual=f"unknown action: {action}", passed=False,
                   ai_reason="unknown action", ai_suggestion="use a supported action verb")

    return out


async def run(
    steps: list[dict],
    *,
    name: str = "scenario",
    description: str = "",
    continue_on_fail: bool = False,
    screenshot_each: bool = False,
    trace_on_failure: bool = False,
    fail_on_js_error: bool = False,
    a11y_each_page: bool | None = None,
) -> dict[str, Any]:
    """Execute steps and return a structured result (DESIGN §6.1).

    ``a11y_each_page``: audit every page the run lands on (URL change), not only
    the final one; None → the ``A11Y_EACH_PAGE`` setting."""
    session = await get_session()
    collector = a11y.A11yCollector(a11y_each_page)
    t0 = time.monotonic()
    result = empty_result(name)
    result["description"] = description
    result["meta"] = _meta(session)
    # What this report tested (PM/기획: "어느 대상의 리포트인가"). The raw step
    # url keeps ${VAR} placeholders — never the resolved secret-bearing form —
    # and a literal ?token= / user:pass@ in it is masked by name.
    result["meta"]["target_url"] = secrets.url_field(next(
        (s.get("url") for s in steps if s.get("action") == "navigate" and s.get("url")),
        None))
    # One run id shared by this run's screenshots AND its report files (below,
    # via result["run_id"]) so retention keeps/deletes them together. Id leads
    # the screenshot tag so _STAMP_RE extracts it, not a digit in `name`.
    run_id = report.new_run_id()
    result["run_id"] = run_id
    run_tag = f"{run_id}_{name}"

    # Authoring mistakes (typo'd optional keys, wrong types, unset ${VAR}).
    # Informational only: the run itself is unchanged — each step still
    # passes/fails exactly as it always did — but the report says up front that
    # the scenario may not be doing what its author meant.
    issues = schema.validate_steps(steps)
    if issues:
        result["validation"] = schema.as_validation(issues)

    # Playwright tracing: armed up front, kept only if the run fails —
    # trace.zip (DOM/network/console timeline, `playwright show-trace`) is far
    # richer failure evidence than a screenshot. Best-effort: tracing must
    # never break the run (e.g. a reset_session step swaps the context and
    # orphans the recorder — stop() then just fails quietly).
    tracing = trace_on_failure
    if tracing:
        try:
            await session._context.tracing.start(screenshots=True, snapshots=True)
        except Exception:
            tracing = False

    for idx, step in enumerate(steps, start=1):
        c0 = len(session.buffers.console)
        n0 = len(session.buffers.network)
        d0 = len(session.buffers.dialogs)
        s0 = time.monotonic()
        exc: Exception | None = None
        # Flaky-step handling: `retry: N` re-dispatches up to N extra times
        # (short backoff). A pass on any attempt counts, but is marked below
        # so QA can tell flaky-passed from solid-passed.
        attempts = _as_retry(step.get("retry")) + 1
        retries_used = 0
        for attempt in range(attempts):
            exc = None
            try:
                fields = await _dispatch(step)
            except Exception as e:  # a step blew up unexpectedly
                exc = e
                fields = {"expected": None, "actual": f"{type(e).__name__}: {e}",
                          "passed": False, "resolved_by": None,
                          "ai_reason": "step raised", "ai_suggestion": str(e)[:160]}
            retries_used = attempt
            if bool(fields["passed"]) or attempt == attempts - 1:
                break
            await asyncio.sleep(0.25)

        duration_ms = int((time.monotonic() - s0) * 1000)
        passed = bool(fields["passed"])
        new_console = [c.__dict__ for c in session.buffers.console[c0:]]
        new_network = [n.__dict__ for n in session.buffers.network[n0:]]
        new_dialogs = [d.__dict__ for d in session.buffers.dialogs[d0:]]

        # An uncaught exception is a defect even when the step's own assertion
        # held: the page threw, the UI just happened to still satisfy this
        # check. Capturing it without letting it affect the verdict means CI
        # stays green on a broken page — opt in to make it fail.
        js_errors = [c for c in new_console if c.get("source") == "pageerror"]
        failed_by_js = bool(fail_on_js_error and passed and js_errors)
        if failed_by_js:
            passed = False
            fields["actual"] = (f"{fields.get('actual')} · 미처리 JS 예외 "
                                f"{len(js_errors)}건")
            fields["ai_reason"] = (f"단언은 통과했으나 미처리 JS 예외 발생: "
                                   f"{js_errors[0]['text'][:100]}")
            fields["ai_suggestion"] = ("페이지가 예외를 던졌다 — 단언만으로는 "
                                       "드러나지 않는 결함")

        shot = None
        if not passed or screenshot_each or fields.get("force_screenshot"):
            shot = await report.capture_step_screenshot(session, run_tag, idx)

        try:
            page_url = session.page.url  # where the step actually ran (SPA 라우팅 디버깅)
        except Exception:
            page_url = None

        reason = fields.get("ai_reason", "")
        if passed and retries_used:
            reason += f" · passed after {retries_used} retry(s) — flaky?"
        # An unexpected native dialog is a finding in its own right: the step
        # "passed" only because Playwright's auto-dismiss unblocked the page.
        surprise = [d for d in new_dialogs if not d.get("expected")]
        if surprise:
            reason += (f" · 예상치 못한 {surprise[0]['type']} 발생: "
                       f"{surprise[0]['message'][:80]!r} (자동 dismiss)")

        record = report.step_record(
            step=idx,
            action=step.get("action"),
            raw=secrets.mask_step(step, sensitive_value=fields.get("sensitive", False)),
            selector_input=step.get("selector") or step.get("target"),
            resolved_by=fields.get("resolved_by"),
            expected=fields.get("expected"),
            actual=fields.get("actual"),
            passed=passed,
            duration_ms=duration_ms,
            screenshot=shot,
            page_url=page_url,
            tag=step.get("tag"),            # 요구사항/이슈 연결용 passthrough
            priority=step.get("priority"),  # 비즈니스 우선순위 passthrough
            retries=retries_used,
            console_errors=[e for e in new_console if e.get("level") == "error"],
            network_errors=new_network,
            dialogs=new_dialogs,
            severity=(_severity(step.get("action", ""), exc, failed_by_js,
                                hint=fields.get("severity_hint"))
                      if not passed else None),
            ai_reason=reason,
            ai_suggestion=fields.get("ai_suggestion"),
        )
        # cap first, then scrub: scrubbing entries that are about to be dropped
        # is wasted work on the exact pages that produce hundreds of them.
        result["steps"].append(secrets.scrub_record(report.cap_evidence(record)))

        try:
            await collector.after_step(session.page)    # per-page a11y (opt-in)
        except Exception:
            pass                                        # never let an audit fail a step

        if not passed and not continue_on_fail:
            # The un-run remainder must not silently vanish from the report —
            # "3 of 6 steps" reads as a 3-step scenario to a PM/planner.
            _append_skipped(result, steps, failed_idx=idx)
            break

    result["summary"] = report.summarize(result["steps"])
    result["meta"]["duration_ms"] = int((time.monotonic() - t0) * 1000)

    if tracing:
        result["trace"] = await _stop_tracing(
            session, failed=result["summary"]["failed"] > 0, run_tag=run_tag)

    try:
        result["a11y_findings"] = await collector.finish(session.page)   # SM-09
    except Exception:
        result["a11y_findings"] = []
    result["a11y_engine"] = collector.engine
    report.compute_regression(result)                      # SM-07
    # Records are already scrubbed at append time, so the run's resolved secrets
    # can be dropped now — bounds growth and stops cross-scenario over-scrub (L1).
    forget_resolved_secrets()
    return result


async def _stop_tracing(session, *, failed: bool, run_tag: str) -> str | None:
    """Stop tracing; keep the trace zip only for FAILED runs (stop() without a
    path discards — green runs shouldn't accumulate multi-MB artifacts). The
    filename carries the run id (leading, like screenshots) so retention
    keeps/deletes it with the rest of the run."""
    try:
        if not failed:
            await session._context.tracing.stop()
            return None
        base = report.ensure_dirs() / "traces"
        base.mkdir(parents=True, exist_ok=True)
        path = base / f"{report._SAFE.sub('_', run_tag)}.zip"
        await session._context.tracing.stop(path=str(path))
        return str(path)
    except Exception:
        return None  # context swapped mid-run (reset_session) etc.


async def _a11y_audit(session) -> list[dict]:
    """SM-09: accessibility findings of the page the run ended on (axe-core when
    installed, heuristic otherwise — see testing/a11y)."""
    findings, _engine = await a11y.audit(session.page)
    return findings


def _meta(session) -> dict[str, Any]:
    import platform
    from importlib.metadata import PackageNotFoundError, version

    try:
        pw = version("playwright")
    except PackageNotFoundError:  # pragma: no cover
        pw = "?"
    try:
        vs = session.page.viewport_size
        viewport = f"{vs['width']}x{vs['height']}" if vs else None
    except Exception:
        viewport = None
    try:
        # Actual engine build (재현성) — the playwright pin alone doesn't say
        # which Chromium ran when CHROMIUM_EXECUTABLE/channel is in play.
        browser_version = session._browser.version if session._browser else None
    except Exception:
        browser_version = None
    return {
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "os": platform.system(),
        "python": platform.python_version(),
        "playwright": pw,
        "browser": effective_browser(CONFIG.browser),  # what actually ran, not the raw env
        "browser_version": browser_version,
        "viewport": viewport,
        "headless": CONFIG.headless,
        "executable": CONFIG.chromium_executable or "bundled",
        "credentials_masked": True,
    }
