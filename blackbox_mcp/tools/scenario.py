"""SM-01: run_scenario — execute a JSON scenario and report results."""
from __future__ import annotations

from ..testing import report, runner, schema
from ._registry import tool


@tool(description="Run a JSON scenario (array of steps) and report per-step results. "
                  "continue_on_fail controls whether execution stops at the first "
                  "failure; save_report writes JSON/MD/HTML under REPORT_DIR "
                  "(report_format ∈ json|md|html|both|all). trace_on_failure "
                  "records a Playwright trace and keeps the .zip only when the "
                  "run fails (open with `playwright show-trace`). "
                  "fail_on_js_error fails a step whose assertion held but whose "
                  "page threw an uncaught JS exception (default off — the error "
                  "is always recorded either way). strict=True refuses to run when "
                  "validation finds ANY issue (unknown keys, wrong types…) and "
                  "returns the list instead; by default issues are only recorded "
                  "under result['validation']. a11y_each_page=True runs the "
                  "accessibility audit on every page the run lands on (default: "
                  "only the final page).")
async def run_scenario(
    steps: list[dict],
    name: str = "scenario",
    description: str = "",
    continue_on_fail: bool = False,
    save_report: bool = True,
    report_format: str = "both",
    screenshot_each: bool = False,
    trace_on_failure: bool = False,
    fail_on_js_error: bool = False,
    strict: bool = False,
    a11y_each_page: bool | None = None,
) -> dict:
    if strict:
        issues = schema.validate_steps(steps)
        if issues:
            return {"ok": False, "aborted": "strict validation failed — nothing was run",
                    "validation": schema.as_validation(issues)}
    result = await runner.run(
        steps, name=name, description=description,
        continue_on_fail=continue_on_fail, screenshot_each=screenshot_each,
        trace_on_failure=trace_on_failure, fail_on_js_error=fail_on_js_error,
        a11y_each_page=a11y_each_page,
    )
    if save_report:
        result["report_files"] = report.save(result, formats=report_format)
    return result
