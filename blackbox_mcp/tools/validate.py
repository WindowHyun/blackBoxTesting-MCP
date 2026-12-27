"""validate_scenario — lint a step array without running it (no browser needed).

LLM-authored scenarios fail in a recognisable way: a misspelled optional key
(``expect_staus``, ``retyr``) is silently ignored, so the step runs with default
behavior instead of what was asked for. Calling this before ``save_scenario`` /
``run_scenario`` turns that into an explicit, fixable list.
"""
from __future__ import annotations

from ..testing import schema
from ._registry import tool


@tool(description="시나리오 steps를 실행하지 않고 검사한다(브라우저 불필요). 알 수 없는 "
                  "action/필드(오타는 '~를 의도하셨나요?' 제안), 필수 필드 누락, 잘못된 "
                  "타입·enum 값, 설정되지 않은 ${VAR}를 찾아낸다. save_scenario/run_scenario "
                  "전에 호출하면 조용히 무시되는 오타를 막을 수 있다. error는 해당 스텝이 "
                  "의도대로 동작할 수 없음, warning은 실행은 되지만 의도와 다를 가능성.")
async def validate_scenario(steps: list[dict]) -> dict:
    v = schema.as_validation(schema.validate_steps(steps))
    return {"ok": v["errors"] == 0, **v}
