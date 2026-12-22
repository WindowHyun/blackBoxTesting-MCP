# 다음 작업 메모 — 최신성·모델 적합성 점검 이후 (2026-12-10)

기준: 브랜치 `claude/adoring-feynman-1din62`, 커밋 `ed3f14f`. 이전 목록은
[`REVIEW-RETRO-2026-12-09.md`](./REVIEW-RETRO-2026-12-09.md) §6.

이 문서는 **남은 일의 목록**이지 결정 기록이 아니다. 근거·측정값은 `DESIGN.md §13`의
"최신성 점검(2026-12)" 블록에 있다. 항목을 끝내면 취소선 + 커밋 해시로 표시하고, 새로 확인한 사실은
§13으로 옮긴다.
표기 — **실측**: 직접 재현·측정 · **문서**: 공식 문서·SDK 소스 확인 · **미확인**: 확인하지 못함.
항목 ID(A1…, C1…, D1…)는 점검 보고서의 번호다.

---

## 0. 이미 끝난 것 (`ed3f14f`)

A1·A2·A3·A4(주석)·A6 + 샘플링 분기 삭제: `mcp>=1.22,<2` · 3.13 classifier · pytest-asyncio 설정 ·
`config.py`·CLAUDE.md 정정 · CI `oldest`/`unit-newer-python` 레인 · `tests/test_packaging.py`
(pyproject 하한 ↔ CI 핀 드리프트 가드).
로컬 결과: 전체 596 통과(단위 327 + 브라우저 269), ruff·mypy clean, 새 레인 둘은 새 venv에서 재현(각 327 통과).

**남은 것**: A4(시간 예산)·A5, C1–C6, D1–D3(D4는 유지 권장), 그리고 아래 §1의 확인 사항.

---

## 1. 먼저 — 코드 변경 없이 확인할 것

1. **새 CI 잡 3개가 GitHub Actions에서 실제로 통과하는지**: `unit (oldest mcp)`, `unit (py3.12)`, `unit (py3.13)`.
   지금까지는 로컬 재현과 YAML 문법 검증뿐이다(Actions에서 실행된 적 없음).
   - 재현 기대값: Python 3.11 + `pip install -e ".[dev]" "mcp==1.22.0"` → `pytest -q -m "not browser"` = 327 통과.
   - `oldest`가 실패하면 SDK·pydantic 조합부터 본다. 하한 1.22는 **현재 pydantic 2.14.4 기준** 측정이다
     (≤1.21은 이 pydantic에서 import 단계에서 실패). 새 pydantic이 나오면 하한이 움직일 수 있다. 움직이면
     pyproject 하한과 CI 핀을 함께 올린다(`test_packaging.py`가 어긋남을 잡는다).
2. **새 잡을 브랜치 보호의 필수 체크로 지정할지** — 저장소 설정이라 사용자 결정. 기존 잡 이름은 바꾸지 않았다.
3. **Windows/macOS 브라우저 레인**: 지금 `experimental: true`(`continue-on-error`). retro O8 시점엔 한 번도
   실행된 적이 없었다. 이후 푸시로 실행됐는지 확인하고, green이 쌓였으면 `ci.yml` matrix의 `experimental`을
   `false`로 올려 게이트화한다. 실패가 있으면 OS별 원인부터.
4. **워크플로 액션 메이저가 최신인지**: `actions/checkout@v4` · `actions/setup-python@v5` ·
   `actions/upload-artifact@v4` · `actions/download-artifact@v4` · `pypa/gh-action-pypi-publish@release/v1`.
   저장소 범위 밖이라 **미조회**.

---

## 2. 작업 묶음 (권장 순서)

**공통 게이트**(CLAUDE.md 불변 규칙): 변경마다 전체 `pytest`(약 5분; 빠른 레인은 `-m "not browser"`) +
`ruff check blackbox_mcp` + `mypy blackbox_mcp` 통과 후 커밋. 새로 확인한 사실은 `DESIGN.md §13`에 기록,
공식 문서로 확인하지 못한 API는 쓰지 않는다. PR·병합은 명시 요청 시에만.

### 2-A. 도구 스키마 — C1 · C2 (모델 호출 없이 테스트로 검증 가능)

**C1. 도구 `title` + annotations (현재 0/37)**
- 근거(**문서**): Anthropic 커넥터 검토 기준은 모든 도구에 `title`과 해당 힌트(`readOnlyHint`/`destructiveHint`)를
  요구하고, 클라이언트가 이 힌트로 사용자 확인 여부를 정할 수 있다고 한다. MCP 스펙 2026-07-28은 annotations를
  **신뢰하지 않는 힌트**로 규정한다 → 보안 경계로 쓰지 말 것(경계는 `blackbox_mcp/guard.py`).
- 구현 지점(**실측**): `tools/_registry.py`의 `tool()` / `_PendingTool`에 `title`·힌트 인자를 추가하고
  `register_all`의 `mcp.tool(**kwargs)`로 `title=`·`annotations=ToolAnnotations(...)`를 넘긴다.
  `FastMCP.tool(name, title, description, annotations, …)` 서명은 mcp 1.22.0과 1.30.0 둘 다 같다
  → **mcp 하한을 올릴 필요 없다**. 도구 파일은 `@tool(...)`에 인자만 추가(파일 1개 + import 1줄 규칙 유지).
- **기본값 주의(문서: SDK `ToolAnnotations`)**: `readOnlyHint=false`, `destructiveHint=true`,
  `openWorldHint=true`가 기본이다. 힌트를 안 달면 모든 쓰기 도구가 "파괴적 + 열린 세계"로 간주된다 →
  `navigate`·`interact`처럼 상태만 바꾸는 도구는 `destructiveHint=False`를 **명시**해야 한다.
- 읽기 전용 후보(점검 시점, 이름은 모두 실제 등록 도구와 일치 **실측**): `snapshot`, `screenshot`,
  `get_console_logs`, `get_network_errors`, `get_dialogs`, `get_requests`, `list_tabs`, `list_states`,
  `list_scenarios`, `load_scenario`, `validate_scenario`, `status`. 파괴적 후보: `reset_session`,
  `use_real_browser`. 나머지(특히 파일을 쓰는 `save_report`·`save_scenario`·`save_state`·
  `save_recorded_as_scenario`)는 구현 때 도구별로 판단 — 덮어쓰기 가능 여부가 기준.
- 검증: (1) 레지스트리 기반 가드 테스트 — 모든 도구가 `title`과 `readOnlyHint` 또는 `destructiveHint`를 명시,
  (2) 래퍼(`_with_recorder`/`_with_scrub`)를 거쳐도 `tools/list`에 annotations가 실려 나옴(실제 stdio
  핸드셰이크로도 1회), (3) `tools/list` 크기 재측정(지금 도구 37개, 전체 객체 합 21,573자 —
  측정 정의는 `DESIGN.md §13`의 "도구 정의 규모"; 문자 수이며 토큰 수가 아니다).
- **미확인**: 힌트로 Claude Desktop의 승인 프롬프트가 실제로 줄어드는지 — Desktop에서만 확인 가능.

**C2. 값 목록을 스키마로 (현재 파라미터 설명 0/87, enum 0)**
- 현황(**실측**): `interact.action`(13종), `assert_`의 `kind`(14종), `navigate.wait_until`, `snapshot.mode` 등의
  허용값이 설명 산문에만 있다. 출처가 이미 여럿이다 — `interact._ACTIONS`, `testing/schema.py`의 `SPECS`, 설명 산문.
- **구현 방식 두 가지(실측 probe, mcp 1.30.0 / pydantic 2.14.4)**:
  - `Literal[...]`: 스키마에 `enum`이 실린다. 그러나 잘못된 값은 도구 본문에 닿기 전에 `ToolError`
    (pydantic 검증 오류)가 된다. 지금 `interact`는 같은 입력에 허용값 목록을 담은 구조화된 실패
    (`ok: False` + `detail: "unknown action; expected one of …"`)를 돌려주므로 **행동이 바뀐다**(모델이 받는
    오류 형태가 달라짐).
    또 런타임에서 만든 `Literal[KEYS]`는 mypy가 `valid-type`으로 거부한다 → `SPECS`에서 파생하려면 부적합,
    손으로 쓰고 `SPECS` 키와의 일치를 테스트로 고정해야 한다.
  - `Annotated[str, Field(description=…, json_schema_extra={"enum": [...]})]`: 스키마에 `enum`과 설명이 실리고
    잘못된 값은 **여전히 본문에 도달**한다(행동 불변). `SPECS`에서 파생 가능하고 mypy도 문제없다.
    → 기본 선택지로 권장. 값 검증은 지금처럼 본문이 맡는다.
- 어느 쪽이든 `tests/test_schema.py`의 드리프트 감시(러너가 읽는 키 ↔ `SPECS`)와 이어 붙여 출처가 늘어나지
  않게 한다. 검증: 스키마에 enum·설명이 실리는지, `SPECS`와 일치하는지, `tools/list` 크기 재측정.

### 2-B. 설명·지시문의 위치 — C3 · C4 · C5 · D1–D3 (**모델 호출 평가 선행**)

이번 점검은 모델을 한 번도 호출하지 않았다 — 아래 변경의 효과는 **미측정**이다. 지시를 줄이거나 옮기는
변경은 Sonnet 5.5 / Haiku 5.5의 `low`·`medium`에서 변경 전/후를 같은 과제 세트(예: `examples/`의 시나리오,
`tests/fixtures`)로 먼저 비교한다. 모델 호출은 실비용이 드니 시작 전에 과제 세트와 비용 한도를 사용자와 정한다.

- **C3 — 도구 설명 속 행동 지시를 계약 서술로**
  대상: `tools/analyze.py`(`analyze_page`: "승인받은 뒤 run_scenario로 실행"), `tools/savereport.py`,
  `tools/recorded.py`(`save_recorded_as_scenario`: "save_report 전에 호출"), `tools/overlays.py`
  (`dismiss_banners`), `tools/popup.py`(`expect_popup`).
  기준(**문서**): "Describe what the tool does, and don't tell Claude how to behave." 순서·승인 규칙은 C4와
  슬래시 프롬프트로 옮긴다. 단 **사실 제약은 설명에 남긴다** — 예: 리포트를 저장하면 기록이 초기화돼
  `save_recorded_as_scenario`가 불가능해진다는 것은 지시가 아니라 도구의 제약이다.
- **C4 — 서버 `instructions`**
  `server.py:34`의 `FastMCP("ui-blackbox", lifespan=lifespan)`에 `instructions=`를 넘긴다(생성자 인자는
  1.22.0·1.30.0 둘 다 있음, **실측**). CLAUDE.md 불변 규칙 1이 `server.py` 수정을 "절대" 금지하는 문맥은
  도구 추가이므로, 이 변경이 규칙 취지에 어긋나지 않는지 CLAUDE.md 문구와 함께 정리한다.
  **미확인**: Claude Code는 `instructions`를 시스템 프롬프트에 주입하지만 Claude Desktop이 주입하는지는
  확인하지 못했다 → Desktop에서 확인되기 전엔 중요한 흐름 지시를 `instructions`에만 두지 말고 슬래시
  프롬프트에도 남긴다.
- **C5 — 프롬프트 인자 설명(0/11, 예: `ui-explore.mode`)과 `get_dialogs`·`snapshot`·`screenshot` 설명 보강**
  (반환 형태·제한 명시). 효과가 작아 우선순위 낮음.
- **D1 — `tools/_prompts.py:14-35`**: "도구만 사용 / 절대 쓰지 마" + 등록된 37개 이름 자동 나열(`_only()`).
  이름 나열은 도구 목록의 복제라 유지비이고, "절대" 규칙은 글자 그대로 적용된다는 것이 모델 가이드의 설명이다
  (예시 수치는 있으나 이 저장소에서 측정한 값이 아님). → 나열을 삭제하고 **이유와 예외**("사용자가 명시하면
  허용")를 문장에 넣는다. 동기화 테스트도 함께 정리.
- **D2 — `_prompts.py:73` `_FINISH`**: "마지막에 반드시 save_report" → 요건은 유지하되 "테스트 실행을 끝냈다면"처럼
  조건화하고 강조를 뺀다.
- **D3 — `ui_login`(`_prompts.py:100`)**: "절대 새 창을 열거나 재로그인을 요구하지 마"에 이유가 없다 → 병기.
- **D4 — 유지 권장**: `_MATRIX`, `ui-sync`·`ui-explore`의 단계 목록, "승인 전 실행 금지" 게이트는 사용자가 호출한
  절차이자 계약 지식이다. 줄이려면 위 평가를 먼저.

### 2-C. 별도 작업 — 버전·한도

**E1. mcp 2.x 이행 (A5 포함)** — 급하지 않다. v1도 2.0.0 이후 계속 릴리스된다(최신 1.30.0, 2026-09-07).
- 상태(**실측**, 스크래치 복사본 스파이크 — 저장소는 건드리지 않음): mcp 2.0.0(2026-07-28), 최신 2.3.0(2026-10-02).
  `mcp.server.fastmcp`가 제거되고 `mcp.server.mcpserver.MCPServer`로 바뀐다. 스파이크는 import 3줄을 바꾼
  것만으로 도구 37개 등록·`ctx` 비노출·outputSchema 7개 유지·단위 325/328이었다(실패 3건은 테스트가 읽는
  `inputSchema`가 v2에선 `input_schema`라서). 샘플링 제거 뒤 현재 import 위치는 소스 2곳
  (`server.py`, `tools/screenshot.py`)과 테스트 2개 파일(`tests/test_registry.py`,
  `tests/test_registry_scrub.py`)이다.
- **미측정**: v2의 브라우저 레인, 실제 stdio 핸드셰이크.
- **결정 필요**: v1 지원을 유지할지. 이중 호환(import shim)이면 하한·`oldest` 레인·`test_packaging.py`의 캡
  테스트를 함께 손봐야 하고, v2 전용이면 하한이 2.x로 바뀐다.
- 이행 때 같이 할 것: `<2` 캡 제거(+ `test_declared_mcp_floor_is_capped_below_the_next_major` 수정),
  **A5/O3 — `serverInfo.version` 정정**(지금은 0.2.0이 아니라 SDK 버전 1.30.0으로 나간다. v1
  `FastMCP.__init__`에는 `version` 인자가 없다 — 1.22.0·1.30.0 서명 **실측** — 그래서 v2의
  `MCPServer(version=…)`로 처리), 테스트의 `inputSchema` → `input_schema`, 무상태로 바뀐 스펙
  2026-07-28(`initialize` 제거, stdio 하위호환 프로브 `server/discover`)과의 stdio 호환 확인.

**E2. `run_scenario` 시간 예산 + compact 반환 (A4·C6)**
- 근거: Anthropic 문서(**문서**)는 claude.ai·Desktop에서 도구 호출당 240초, 결과 약 150,000자. 원격 커넥터
  안내 문서라 **로컬 stdio에도 같은 한도가 걸리는지는 미확인**.
- 현황(**실측**): `run_scenario`는 총 시간 예산이 없고 전체 리포트를 인라인 반환한다. 스텝당 약 520~640자
  (51스텝 27,639자, 201스텝 105,148자) → 글자 수 한도는 대략 230~290스텝에서 닿는 **계산**(추정). 시간 쪽이
  더 현실적인 위험이다: 스텝당 셀렉터 해석 예산(`SELECTOR_TIMEOUT_MS`)이 있어도 느린 스텝이 쌓이면 합이
  240초를 넘을 수 있다.
- 방안: `max_seconds`(기본값은 문서 한도보다 충분히 짧게) 초과 시 지금까지의 결과로 부분 리포트를 저장하고
  `partial: true`로 반환 · 긴 실행용 compact 반환(요약 + 실패 스텝 + 리포트 파일 경로). 리포트에 필드를 더하면
  단일 출처 규칙에 따라 `DESIGN.md §6.1`도 갱신. CLI(`ui-blackbox run`)에는 이 한도가 없으니 CLI 동작은 그대로 두는
  쪽이 기본.

### 2-D. 이 점검과 무관하게 이어지는 백로그 (세부는 retro)
- 문서 드리프트 가드(레지스트리의 모든 도구·프롬프트가 README 영/한에 있는지 테스트) + README.ko 환경변수 표
  동기화(O4).
- **결정 필요**: `ALLOWED_HOSTS` 설정 시 `ALLOW_FILE_URLS` 기본값을 false로 연동할지(F5-a) — 안전하지만 로컬
  `file://` 픽스처 흐름이 바뀐다.
- `save_state` 원자적 0600 생성(O6), 이력 JSON 원자적 쓰기(O9).
- 앞선 회고의 MCP 백로그 P1: 스토리지 시드/어서션 스텝, 상태 기반 a11y, 커버리지 리포트, strict-mode 위반 진단.
- 독립 리뷰 1회(사람 또는 다른 에이전트) — 특히 `guard.py`와 `secrets.py`.

### 2-E. 작은 잔여물
- `blackbox_mcp/tools/__init__.py` 독스트링이 "screenshot.py/generate.py가 `mcp.*`를 import한다"고 적는데,
  샘플링 제거로 `generate.py`는 더 이상 import하지 않는다(screenshot.py만). 이 파일을 다음에 손볼 때 정정.
- CLAUDE.md "아키텍처 지도"가 `guard.py`를 `blackbox_mcp/testing/` 항목 아래에 적고 있으나 실제 경로는
  `blackbox_mcp/guard.py`(패키지 최상위)다(**실측**, 이번 변경 이전부터의 불일치). 다음에 CLAUDE.md를 손볼 때 정정.
- `docs/CODE-REVIEW-2026-12.md`의 표에 "(+sampling…" 문구가 남아 있다 — 과거 시점 스냅샷이라 의도적으로 유지.

---

## 3. 사용자 결정이 필요한 것
1. 새 CI 잡을 필수 체크로 지정할지 (§1-2).
2. mcp 2.x 이행 시 v1 호환을 유지할지 (E1).
3. `ALLOW_FILE_URLS` 기본값 연동 (§2-D).
4. C3·D 적용 전 모델 호출 평가의 과제 세트와 비용 한도 (§2-B).

## 4. 이 점검이 확인하지 못한 것
- **Claude Desktop의 실제 동작**: annotations가 승인 프롬프트에 미치는 영향 · 로컬 stdio의 실제 도구 호출
  타임아웃(문서의 240초는 원격 커넥터 기준) · `instructions` 주입 여부 · 협상되는 프로토콜 개정(v1 SDK는
  2025-11-25까지 지원, 스펙 2026-07-28은 `initialize`를 없앴다).
- **프롬프트·설명 변경이 모델 행동에 미치는 효과** — 이 점검은 모델을 호출하지 않았다(코드·SDK 호환·한도만 실측).
- v2의 브라우저 레인과 실제 stdio 핸드셰이크.
- Windows/macOS: 새 레인 둘은 Linux 전용이고, 3.12/3.13의 Windows/macOS는 측정하지 않았다.
- 점검 범위 밖: `.env`, 자격증명, 개인 키, 코딩 에이전트 설정·MCP 파일(그 안의 프롬프트·모델 ID).

## 5. 출처 (점검 시점)
- https://claude.com/docs/connectors/building — 미지원 기능(샘플링), 도구 호출 240초·결과 약 150,000자(원격 커넥터)
- https://claude.com/docs/connectors/building/review-criteria.md — 도구 `title`/annotations 요건, 설명 작성 기준
- https://modelcontextprotocol.io/specification/2026-07-28/changelog.md — Roots/Sampling/Logging deprecated,
  `initialize` 제거, annotations는 신뢰하지 않는 힌트
- https://modelcontextprotocol.io/seps/2577-deprecate-roots-sampling-and-logging.md
- https://py.sdk.modelcontextprotocol.io/v2/migration/ — mcp 2.x 마이그레이션
