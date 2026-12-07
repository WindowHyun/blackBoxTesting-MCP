"""MCP Prompts → slash commands in Claude Desktop.

These appear as `/ui-test`, `/ui-scenario`, `/ui-generate` in the input box. Each
returns a primer that scopes the request to the ui-blackbox tools, so a
competing browser tool (e.g. "Claude in Chrome") doesn't intercept the request.

Not MCP tools — registered via the same registry with @prompt (underscore-named
module so the tools package importer doesn't treat it as a tool).
"""
from __future__ import annotations

from ._registry import prompt

_ONLY_HEAD = ("**ui-blackbox MCP 서버의 도구만** 사용해. 다른 브라우저 도구"
              "(예: Claude in Chrome, 일반 브라우저 커넥터)는 절대 쓰지 마. ")


def _only() -> str:
    """The "use only these tools" primer, with the list GENERATED from the registry.

    It used to be a hand-written literal and it drifted: five registered tools
    (expect_popup, expect_download, switch_tab, list_tabs, get_dialogs) had
    fallen out of it. Since the primer says to use ONLY the listed tools, a
    flow started from a slash command was actively steered away from the
    popup / download / tab verification tools — the very ones whose absence
    also made them invisible in the report. Deriving the list means adding a
    tool file is still the only step (NFR Maintainability).
    """
    from ._registry import _PENDING

    names = sorted({p.name or p.fn.__name__ for p in _PENDING})
    return f"{_ONLY_HEAD}사용 가능한 도구: {' · '.join(names)}."


# Observation → tool selection matrix (qa-autopilot pattern): tells the host
# LLM which escalation each symptom calls for, instead of trial and error.
# Principle: start with the simple tools; escalate only on the listed signals.
_MATRIX = (
    "\n\n**상황별 도구 선택** (기본 도구로 시작, 아래 신호가 보일 때만 승격):\n"
    "- 클릭이 'intercepts pointer events'로 막힘 → `dismiss_banners`(동의/쿠키 배너)\n"
    "- 로그인/캡차 장벽 → `use_real_browser`(사용자가 그 창에서 직접 로그인) 후 "
    "`save_state`로 저장 — 다음부턴 headless에서 `load_state`로 재사용\n"
    "- 게스트/회원 등 역할 비교 → 역할별 `save_state` 해두고 `reset_session`+"
    "`load_state`로 전환하며 같은 흐름 반복\n"
    "- 요소가 늦게 나타남/타이밍 이슈 → `wait(selector=...)`(고정 ms 지연보다 우선), "
    "또는 `assert_`의 `timeout_ms=3000`(통과할 때까지 재확인 — 토스트·로딩 사라짐 검증에 적합)\n"
    "- 접근성(대비·라벨·대체텍스트·ARIA) 확인 → `check_accessibility`(WCAG 2.x, 현재 페이지; "
    "결과의 engine이 heuristic이면 간이 점검이라 '0건'이 안전을 뜻하지 않는다)\n"
    "- 모바일/반응형 확인 → `set_viewport`(width+height 리사이즈, 또는 device='iPhone 13' 등 "
    "기기 에뮬레이션 — device는 컨텍스트를 재생성하므로 **navigate 전에** 호출, 끝나면 reset=True)\n"
    "- 폼 제출/버튼이 서버를 제대로 호출했는지 → `assert_request`(메서드·상태·바디, "
    "`count=0`이면 '요청이 나가지 않음' — 잘못된 입력이 서버까지 가지 않아야 할 때), 어떤 "
    "엔드포인트인지 모르면 `get_requests`로 먼저 확인. 화면 문구만으로는 전송 여부를 알 수 없다\n"
    "- 값/상태 검증 → `assert_`의 `value_is`(입력값)·`text_equals`(정확한 문구)·"
    "`enabled`/`disabled`·`checked`/`unchecked`·`attribute`(`href=/x`)·"
    "`text_hidden`/`element_hidden` — 단순 `text_visible`은 부분 일치라 값 오류를 못 잡는다\n"
    "- 입력했는데 화면이 반응 없음(자동완성·실시간 추천·글자수·키 필터·Enter 제출) → "
    "`interact`의 type_keys 액션 — 기본 type은 fill()이라 키 이벤트가 발생하지 않아 "
    "키 기반 UI가 무반응인데도 스텝은 통과로 기록된다\n"
    "- 외부 API가 불안정/미구현이라 flaky → `mock_route`로 해당 요청만 로컬 응답 대체 "
    "(reset 후엔 다시 걸 것)\n"
    "- 에러 페이지 자체를 검증 → navigate 스텝에 `expect_status` "
    "(mock_route status=500과 조합하면 오프라인 검증 가능)\n"
    "- 시나리오를 저장·실행하기 전 → `validate_scenario`(오타·누락 필드·타입 오류 점검; "
    "선택 필드의 오타는 에러 없이 무시돼 기본 동작으로 실행된다)\n"
    "- 원인 불명 실패 → `status`로 세션 상태 확인 + `get_console_logs`/"
    "`get_network_errors`로 증거 수집\n"
    "- 무엇을 테스트할지 모름/화면을 보고 케이스를 만들어야 함 → `analyze_page`(폼 제약·"
    "링크·표·모달 + 케이스 시드) 후 `/ui-explore` 절차\n"
    "- 페이지 구조를 모름 → `snapshot`(트리) 또는 `generate_scenario`(작성 키트)")

# Every test flow must end with a saved report.
_FINISH = ("\n\n**마지막에 반드시 `save_report(report_format='all')`를 호출해 "
           "JSON/MD/HTML 리포트를 저장하고, 저장된 파일 경로를 알려줘.** "
           "(run_scenario를 썼다면 그건 자체적으로 리포트를 저장하므로 생략 가능.)\n"
           "이 흐름을 다음에도 돌릴 만하면 **`save_report`보다 먼저** "
           "`save_recorded_as_scenario(name)`로 시나리오로 저장할지 제안해(리포트를 저장하면 "
           "기록이 초기화돼 변환할 수 없다). 저장하면 `run_scenario`나 CLI로 회귀 실행할 수 있다.")


@prompt(name="ui-test", description="ui-blackbox 도구로 UI를 테스트하고 리포트를 남긴다")
def ui_test(task: str) -> str:
    return (f"{_only()}{_MATRIX}\n\n다음 작업을 수행하고, 각 단계의 결과(통과/실패)와 발견한 "
            f"콘솔/네트워크 에러를 요약해줘.\n\n"
            f"작업: {task}{_FINISH}")


@prompt(name="ui-scenario",
        description="자연어 설명으로 시나리오를 만들어 실행하고 리포트를 남긴다")
def ui_scenario(description: str, url: str = "") -> str:
    target = f" 대상 URL: {url}." if url else ""
    return (f"{_only()}\n\n아래 설명을 바탕으로 시나리오 steps를 구성해 `run_scenario`로 "
            f"실행하고, JSON/MD/HTML 리포트를 저장(report_format='all')해줘. "
            f"필요하면 `generate_scenario`로 페이지 구조를 먼저 파악해.{target}\n\n"
            f"검증할 흐름: {description}")


@prompt(name="ui-login",
        description="실제 크롬(로그인 유지)으로 전환해 로그인이 필요한 사이트를 테스트한다")
def ui_login(task: str, url: str = "") -> str:
    target = f" 대상: {url}." if url else ""
    return (f"{_only()}\n\n`use_real_browser`를 **한 번만** 호출해 실제 크롬(영구 프로필)으로 "
            f"전환해(이미 떠 있으면 같은 창을 재사용하니 다시 호출하지 마). 로그인 페이지로 "
            f"이동한 뒤, **로그인/캡차가 필요하면 사용자가 그 창에서 직접 처리하도록 안내하고 "
            f"잠시 대기**한 다음 같은 창에서 작업을 이어가. 절대 새 창을 열거나 재로그인을 "
            f"요구하지 마. 로그인이 확인되면 `save_state`로 상태를 저장해 두면 다음엔 "
            f"headless에서 `load_state`로 재사용할 수 있다고 안내해.{target}\n\n"
            f"작업: {task}{_FINISH}")


@prompt(name="ui-generate",
        description="페이지를 분석해 재사용 시나리오를 생성하고 이름 붙여 저장한다")
def ui_generate(description: str, url: str, name: str = "") -> str:
    save = f" 완성하면 '{name}'(으)로 저장해줘." if name else " 적당한 이름으로 저장해줘."
    return (f"{_only()}\n\n`generate_scenario(description, url)`로 작성 키트를 받아 "
            f"steps를 만든 뒤 `save_scenario`로 저장해.{save}\n\n"
            f"URL: {url}\n설명: {description}")


@prompt(name="ui-sync",
        description="저장된 시나리오를 현재 페이지와 대조해 변경점을 찾아 갱신한다(변경 감지)")
def ui_sync(name: str, url: str = "") -> str:
    target = f" 페이지 URL: {url} (없으면 시나리오의 navigate 스텝 URL 사용)." if url \
        else " 페이지 URL은 시나리오의 navigate 스텝에서 가져와."
    return (f"{_only()}\n\n저장된 시나리오가 현재 페이지와 여전히 맞는지 **변경 감지**를 "
            f"수행해줘.{target}\n\n"
            f"절차:\n"
            f"1. `load_scenario('{name}')`로 기존 steps를 읽는다.\n"
            f"2. `generate_scenario`로 현재 페이지의 작성 키트(요소 목록+추천 셀렉터)를 "
            f"새로 수집한다.\n"
            f"3. 기존 steps의 셀렉터/URL/기대값을 키트와 대조해 변경을 분류한다:\n"
            f"   - **셀렉터 변경**(testid/텍스트가 바뀜) → 해당 스텝의 selector만 교체\n"
            f"   - **URL 변경** → navigate url과 url_is/url_contains 기대값 갱신\n"
            f"   - **메시지/텍스트 변경** → assert의 target/expected 갱신\n"
            f"   - **기능 추가** → 새 스텝 제안(기존 번호 뒤에 추가)\n"
            f"   - **기능 제거** → 해당 스텝 삭제 제안(먼저 사용자에게 확인)\n"
            f"4. 변경이 없으면 '변경 없음'으로 종료. 변경이 있으면 항목별 diff를 보여주고 "
            f"동의를 받아 `save_scenario(name, steps, overwrite=True)`로 갱신한다.\n"
            f"5. 갱신했다면 `run_scenario`로 재실행해 green을 확인하고 리포트를 남긴다.\n\n"
            f"시나리오 이름: {name}")


@prompt(name="ui-explore",
        description="화면을 분석해 테스트케이스를 직접 도출→목록 승인→실행→리포트까지 수행한다")
def ui_explore(url: str, focus: str = "", mode: str = "ask") -> str:
    """Analyze → design cases → (approve) → run → report.

    The server cannot design cases (no LLM); it supplies the constraint-derived
    "case seeds" and this prompt makes the host LLM do the designing, in the
    order a QA engineer would — and stop for approval before anything runs.
    """
    focus_line = f"\n집중할 영역/목적: {focus}" if focus else ""
    approve = (
        "**사용자에게 케이스 목록을 보여주고 승인(또는 수정/제외 요청)을 받기 전에는 어떤 "
        "케이스도 실행하지 마.** 승인이 오면 그 범위만 실행해."
        if mode != "auto" else
        "mode=auto: 승인 대기 없이 진행하되, 목록은 먼저 출력하고 되돌릴 수 없는 동작"
        "(결제·삭제·발송)은 반드시 제외해.")
    return (
        f"{_only()}{_MATRIX}\n\n"
        f"다음 페이지를 **직접 분석해서 테스트케이스를 도출**하고 검증해줘. 대상: {url}{focus_line}\n\n"
        "절차:\n"
        f"1. `analyze_page('{url}')`로 화면을 분석한다(읽기 전용). 구조가 복잡하면 "
        "`screenshot`/`snapshot`도 본다. iframe이 있으면 `switch_frame` 후 다시 분석한다.\n"
        "2. 결과의 `case_seeds`를 출발점으로 **케이스 목록**을 만든다. 시드는 실행 가능한 "
        "스텝이 아니라 '이 제약을 어기면 어떻게 되나'라는 질문이다 — 구체적 입력값과 "
        "기대결과를 네가 정한다. 시드에 없는 것도 화면 문구·제목·표를 보고 추가한다"
        "(핵심 사용자 흐름은 정상 경로 먼저). 분류: happy_path · required · format · "
        "boundary · state · navigation · health.\n"
        "   - 표 열: ID · 분류 · 우선순위 · 입력(구체값) · 기대결과 · 근거(화면 문구/제약)\n"
        "   - 기대결과는 **페이지가 실제로 보여주는 문구·제약에 근거**해야 한다. 오류 문구를 "
        "모르면 추측하지 말고 '관찰 후 확정'으로 표시하고, 먼저 한 번 입력해 보고 `snapshot`으로 "
        "실제 문구를 읽은 다음 단언한다.\n"
        "   - 부정 케이스(필수 누락·형식 오류)는 '거부되고 안내가 보임'이 **통과** 기준이다.\n"
        "   - 비밀번호 등은 `${ENV_VAR}`로만 쓴다. 결제·삭제·메일/문자 발송처럼 되돌릴 수 없는 "
        "동작은 목록에 넣지 않거나 '사용자 확인 필요'로 표시한다.\n"
        f"3. {approve}\n"
        "4. 케이스마다 스텝을 구성한다 — 스텝의 `tag`에 케이스 ID(예: TC-03), `priority`에 "
        "우선순위를 넣고, **케이스끼리 상태가 섞이지 않게** 각 케이스 앞에 `navigate`(필요하면 "
        "`reset_session`)로 초기화한다. `validate_scenario`로 점검한 뒤 "
        "`run_scenario(continue_on_fail=True, report_format='all')`로 실행한다.\n"
        "5. 결과를 케이스 ID 기준으로 요약한다: 통과/실패, 실패는 **앱 결함인지 / 내 기대가 "
        "틀렸는지 / 셀렉터 문제인지** 구분하고 근거(콘솔·네트워크·스크린샷)를 붙인다. 앱 결함 "
        "의심은 재현 단계를 적는다.\n"
        "6. 통과한 케이스는 `save_scenario`로 저장할지 제안한다(다음엔 CLI로 회귀 실행 가능).\n"
        f"{_FINISH}")
