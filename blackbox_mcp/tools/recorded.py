"""save_recorded_as_scenario — promote a chat-built flow to a reusable scenario.

The interactive flow ("/ui-test …") is already recorded call by call so it can
end in a report. This turns the same recording into the JSON steps that
``run_scenario`` and ``ui-blackbox run`` execute — the bridge from "I tried it
in chat" to "it now runs in CI".

Call it BEFORE ``save_report``: saving a report ends the recording (the next
flow starts fresh), so the calls would already be gone.
"""
from __future__ import annotations

import os

from ..testing import export, library, recorder, schema
from ._registry import tool


@tool(description="지금까지 대화로 수행한 동작(navigate/interact/assert 등)을 재실행 가능한 "
                  "시나리오로 저장한다 → 이후 run_scenario나 CLI(ui-blackbox run)로 회귀 "
                  "테스트. save_report 전에 호출할 것(리포트 저장 시 기록이 초기화된다). "
                  "실패한 호출은 기본 제외(include_failed=True로 포함). 비밀번호 등 민감 "
                  "필드에 넣은 평문 값은 파일에 저장되지 않고 ${PASSWORD} 같은 placeholder로 "
                  "치환되며, 실행 전에 설정해야 할 환경변수 목록을 돌려준다. 이름이 이미 "
                  "있으면 overwrite=True가 필요하다.")
async def save_recorded_as_scenario(name: str, overwrite: bool = False,
                                    include_failed: bool = False) -> dict:
    steps, skipped = recorder.scenario_steps(include_failed=include_failed)
    if not steps:
        return {"ok": False, "skipped": skipped,
                "error": "변환할 동작이 없습니다 — 먼저 도구로 흐름을 수행하세요 "
                         "(save_report를 이미 호출했다면 기록은 초기화된 상태입니다)."}
    try:
        path = library.save(name, steps, overwrite=overwrite)
    except FileExistsError as e:
        return {"ok": False, "exists": True, "error": str(e)}

    variables = export.referenced_vars(steps)
    out: dict = {
        "ok": True, "path": path, "steps": len(steps), "skipped": skipped,
        "env_vars": [{"name": v, "set": v in os.environ} for v in variables],
    }
    unset = [v for v in variables if v not in os.environ]
    if unset:
        out["note"] = ("실행 전에 환경변수를 설정하세요: " + ", ".join(unset)
                       + " (비밀 값은 시나리오 파일에 저장되지 않습니다)")
    issues = schema.validate_steps(steps)
    if issues:
        out["validation"] = schema.as_validation(issues)
    return out
