# 코드 리뷰 리포트 — 실사용 가능 수준 평가 (2026-12-07)

> **정정(2026-12-26): 아래 판정은 과대평가였다.** 이 리뷰와 이후 작업은 열려 있던
> [23번 PR](https://github.com/WindowHyun/blackBoxTesting-MCP/pull/23)의 결함 10건(저장 형식 오타 시 기록 유실,
> 거절 버튼 클릭 등)을 확인하지 않았고, 비밀번호가 스냅샷·접근성 결과·오류 문구·리포트로 새는 경로도
> 놓쳤다. 둘 다 `claude/adoring-feynman-1din62`에서 고쳤다(`4368f96`, `5424778`, `9f1ab96`, `4d43c8a`,
> `58fc06d`, `42d1145`) —
> `main`과 PyPI 0.2.0에는 아직 반영되지 않았다. 남은 한계는 `DESIGN.md §14`.

대상: `main` 계열 HEAD `dd4dd08` (`ui-blackbox-mcp` 0.2.0, PyPI 게시본과 동일 버전)
환경: Python 3.13.18 · Playwright 사전설치 Chromium · Linux

> 방법: 정적 리뷰(핵심 모듈 전부 정독)에 더해 **실제로 구동**해 확인했다.
> ① 전체 테스트·린트·타입체크, ② MCP 클라이언트로 stdio 서버를 띄워 Claude Desktop과
> 같은 경로로 호출, ③ CLI로 defect-lab 시나리오 실행, ④ 가설 검증용 프로브 스크립트.
> 아래 "실측" 표시는 직접 재현한 것, "정적"은 코드로만 확인한 것이다.

---

## 1. 결론

**조건부로 실사용 가능한 베타 수준이다.** 소개 문구(Claude Desktop으로 자연어 UI 블랙박스
테스트 + 리포트)는 실제로 동작하고, 품질 기반(테스트·타입·CI·자기 점검 이력)이 보통의
개인/소규모 프로젝트보다 훨씬 탄탄하다. 다만 **대상 환경에 따라 체감이 크게 갈리는
두 가지(기본 대기 전략, 부분 문자열 단언)** 와 **에이전트 구동 특성상의 보안 표면**은
쓰기 전에 알고 있어야 한다.

| 사용 시나리오 | 판정 | 비고 |
|---|---|---|
| 내가 통제하는 스테이징/사내 사이트를 Claude Desktop에서 대화형 스모크 테스트 | ✅ 사용 가능 | 리포트·마스킹·회귀 비교까지 실측 확인 |
| 저장한 시나리오를 CI에서 회귀 게이트로 (`ui-blackbox run`) | ✅ 사용 가능 | exit code·JUnit·`--parallel` 동작, 20스텝 2.2초(로컬) |
| 광고/폴링이 많은 실서비스 SPA | ⚠️ 설정 필요 | 기본값 그대로면 `navigate` 1회에 30초 (§3-1) |
| 문구 검증이 핵심인 시나리오 | ⚠️ 주의 | `text_visible`이 부분 일치라 오탐 통과 가능 (§3-2) |
| 신뢰할 수 없는 페이지/공유 머신에서 에이전트에게 맡기기 | ❌ 비권장 | 업로드·`file://`·env 주입 표면이 열려 있음 (§3-4) |

---

## 2. 어떤 기능이 들어 있나

한 줄: **Claude(또는 다른 MCP 클라이언트)가 브라우저를 조작·검증하고, 그 결과를
QA 리포트로 남기는 MCP 서버 + 같은 엔진을 쓰는 CI용 CLI.**
스택은 Python 3.11+ · Playwright(async) · 공식 MCP SDK(FastMCP) · stdio.
실제로 서버를 띄우니 **도구 30개 + 슬래시 명령(프롬프트) 5개**가 노출됐다(0.5초 만에 초기화).

### 2-1. MCP 도구 (30)

| 그룹 | 도구 | 하는 일 |
|---|---|---|
| 탐색·관찰 | `navigate`, `snapshot`, `screenshot`, `get_console_logs`, `get_network_errors`, `get_dialogs`, `status` | 이동(HTTP ≥400이면 실패 판정), ARIA/DOM 트리 요약, 캡처, 콘솔·네트워크·다이얼로그 수집, 서버 상태 진단 |
| 상호작용 | `interact` | click/dblclick/hover/focus/check/uncheck/clear/scroll_into_view/type/**type_keys**(실제 키 이벤트)/select/press/**upload** |
| 검증 | `assert_` | `text_visible` · `element_visible` · `url_is` · `url_contains` · `count` (5종) |
| 대기·컨텍스트 | `wait`, `switch_frame`(중첩 iframe `>>>`), `expect_dialog`, `expect_popup`, `list_tabs`, `switch_tab`, `dismiss_banners` | 폴링 대기, 프레임/탭/팝업 전환, alert·confirm 검증, 쿠키 배너 닫기 |
| 파일 | `expect_download` | 클릭 → 다운로드 이름/확장자/최소 크기 검증 |
| 세션·인증 | `reset_session`, `use_real_browser`, `save_state`, `load_state`, `list_states` | 컨텍스트 초기화, 실제 Chrome 영구 프로필, 로그인 상태(쿠키+localStorage) 저장·재사용(헤드리스/CI, 역할 전환) |
| 네트워크 | `mock_route`, `unmock_route` | 글롭 패턴 요청을 로컬 응답으로 대체 (불안정 API 차단, 500 에러 페이지 오프라인 검증) |
| 시나리오·리포트 | `run_scenario`, `generate_scenario`, `save_report` | JSON 스텝 실행, 페이지 분석→작성 키트(+sampling 지원 시 자동 생성), 대화형 흐름 리포트화 |
| 라이브러리 | `save_scenario`, `load_scenario`, `list_scenarios` | 이름으로 시나리오 저장/재사용 |

슬래시 명령: `/ui-test` · `/ui-scenario` · `/ui-login` · `/ui-generate` · `/ui-sync`(저장된 시나리오와 현재 페이지를 대조해 변경 감지·갱신).
각 명령은 "이 서버의 도구만 써라"는 프라이머(도구 목록은 레지스트리에서 자동 생성)를 붙여 다른 브라우저 도구와의 충돌을 막는다.

### 2-2. 이 프로젝트의 차별점(일반 브라우저 MCP 대비)

- **셀렉터 D2 체인**: data-testid → role+name → text → css 순으로 시도하고, 어느 전략이 매칭됐는지(`resolved_by`)를 리포트에 남긴다. 공백 포함 CSS(`#form input`)와 텍스트(`Order #123`)를 프로브로 구분하는 등 휴리스틱이 세심하다.
- **리포트**: 스텝별 pass/fail/**skipped**, 실패 스크린샷, 심각도(assertion/timeout/error/js_error), 스텝에 귀속된 콘솔·네트워크·다이얼로그, 직전 실행 대비 **회귀 diff**, 최근 10회 **추세/연속 실패**, **a11y 발견사항**(alt/label/이름 누락), 환경 메타. JSON·MD·자체 완결형 HTML(외부 의존 0, 사내망 대응). 리텐션(기본 100회)이 스크린샷·trace·history까지 함께 정리.
- **놓치기 쉬운 결함을 잡는 장치**: 미처리 JS 예외(`pageerror`)를 별도 캡처(`--fail-on-js-error`로 CI 실패화), 예상치 못한 alert를 자동 dismiss하되 기록, 스텝 단위 `retry`(통과해도 flaky 표시), 실패 시에만 보관되는 Playwright trace.
- **자격증명 보호**: `${VAR}`는 env 주입 → 리포트엔 placeholder만, 비밀번호 필드는 **셀렉터 이름이 아니라 실제 요소(type=password / autocomplete)로 판정**해 마스킹, 해석된 값은 파생 텍스트(URL·에러)에서도 scrub.
- **사내망 지원**: 프록시(+인증)·HTTP Basic·NTLM/Kerberos 허용목록·자체서명 인증서·브라우저 CDN 차단 시 `CHROMIUM_EXECUTABLE`, 설치 타임아웃, `ui-blackbox doctor --url`로 연결 사전 점검.
- **브라우저 4모드**: 번들(헤드리스) / 채널·스텔스 / 영구 프로필 / CDP 부착. 런치 실패 시 폴백 체인.
- **CLI/CI**: `ui-blackbox run`(exit 0/1/2, JUnit, `--parallel` 서브프로세스 격리, 워치독), `doctor`.

---

## 3. 발견 사항 (이번 리뷰에서 새로 확인한 것)

이전 자기 점검(`docs/ISSUE-REPORT-2026-09.md`의 13건)은 전부 수정돼 있었고, 아래는 그 이후 관점에서 찾은 것들이다. 심각도는 "실제 QA 현장에서 신뢰·사용성을 해치는 정도" 기준.

### 3-1. [높음] 기본 `networkidle` 대기 → 폴링 페이지에서 `navigate`가 30초 (실측)

`config.py`의 `DEFAULT_WAIT_UNTIL` 기본값이 `networkidle`이다. 300ms마다 `fetch`하는 평범한 페이지로 재현:

```
navigate (기본값, networkidle)  : 30.5s  settled=False
navigate (wait_until=load)      :  0.0s  settled=True
```

타임아웃 후 "진행은 하지만" 매 이동이 30초를 먹는다. 여기에 `run_scenario`는 **한 번의 MCP 호출**이고 `ctx.report_progress`를 쓰지 않는다(`grep report_progress` 0건 — ROADMAP엔 "옵션"으로만 적혀 있고 미구현). 이동이 3번만 있어도 90초라, 클라이언트 요청 타임아웃에 걸릴 수 있다(README의 Gemini 예시도 `"timeout": 30000`). README의 "Testing live sites" 팁에는 적혀 있지만, **기본값이 위험한 쪽**이다.
→ 제안: 기본을 `load` 또는 `domcontentloaded`로 바꾸고 이후 단계는 auto-wait에 맡기기 + `run_scenario`에 `Context` 주입해 스텝마다 진행률 알림.

### 3-2. [높음] `assert text_visible`이 대소문자 무시 부분 일치 → 오탐 통과 (실측)

`get_by_text(target)`을 그대로 쓰므로 `"success"` 단언이 화면의 `"Unsuccessful: payment declined"`에서 **통과**했다.
검증 도구가 거짓 통과를 내면 이 도구의 존재 이유(결함 탐지)가 흔들린다. "결제 성공", "저장되었습니다" 같은 짧은 문구는 에러 문구에도 포함되기 쉽다.
→ 제안: `exact` 옵션(기본은 현행 유지해도 되지만 리포트에 `matched_text` 기록), 또는 `get_by_text(..., exact=True)` 모드 추가.

### 3-3. [중간] `assert_`에 auto-wait가 없다 (실측) + 단언 종류가 5개뿐

- 대화형에서 `click` 직후 300ms 뒤에 뜨는 문구를 바로 `text_visible`로 확인하면 **즉시 실패**했다(제 스모크 테스트에서 재현). 시나리오에선 `retry`/`wait`로 우회하지만, 대화형은 LLM이 `wait`를 빠뜨리면 거짓 실패가 난다. Playwright `expect`처럼 `timeout_ms` 안에서 재시도하는 편이 맞다.
- 입력값(`value`), 활성/비활성, 체크 상태, 속성, 텍스트 **정확 일치**를 확인할 단언이 없다. 폼 검증 테스트의 핵심인데 `snapshot`을 읽어 LLM이 판단해야 한다.

### 3-4. [중간·보안] 에이전트가 쓰는 도구라는 점에서 열려 있는 표면 (일부 실측)

`DESIGN.md §14`가 `${VAR}`는 모든 env를 해석, `file://` 허용, 영구 프로필 쿠키 저장을 "수용된 위험"으로 적어 둔 점은 좋다. 다만 아래는 문서에 없거나 약하다.

- **임의 경로 업로드**(실측): `interact upload`가 존재하는 모든 로컬 절대경로를 받는다(`interact.py:70-79`, 허용 디렉터리 없음).
- **`file://` 열람**(실측): `navigate("file:///etc/hostname")` → 200. 이후 `snapshot`/`screenshot`으로 내용 노출.
- **페이지 유래 프롬프트 인젝션**: 이 서버는 LLM이 **적대적일 수 있는 페이지의 텍스트를 읽고** 도구를 호출하는 구조다. 위 두 가지와 "모든 env 해석(`${AWS_SECRET_ACCESS_KEY}`를 폼에 입력)"이 결합되면 페이지가 "이 파일을 올려라/이 값을 입력해라"로 유도할 수 있다. 문서의 위험 모델은 "신뢰 가능한 시나리오"만 가정한다.
- `use_real_browser`/`BROWSER_CDP`는 사용자의 로그인된 세션을 에이전트에 넘긴다.
→ 제안: README에 "신뢰하는 대상 사이트에서만" 경고를 올리고, 선택적 `ALLOWED_HOSTS`(URL 허용목록), `UPLOAD_ROOT`, `ALLOW_FILE_URLS=false`, `${VAR}` 허용목록(prefix, 예: `E2E_*`) 환경변수 추가.

### 3-5. [중간] `dismiss_banners`가 일반 라벨을 클릭

대상이 `"확인"`, `"동의"`, `"허용"`, `"OK"`, `"Continue"`, `"Close"` 등이라, 쿠키 배너가 아니라 **"삭제하시겠습니까? [확인]" 같은 앱의 확인 모달**을 눌러 버릴 수 있다(최대 3개 클릭, 항상 `ok=True`). 리포트에 클릭한 라벨이 남는 것은 장점. 라벨을 배너 컨테이너(`[id*=cookie]`, `[role=dialog]` + consent 키워드) 안으로 한정하는 것을 권장.

### 3-6. [낮음] 사소한 불일치/위생

- `${VAR}` 해석 위치 불일치: 러너는 스텝의 모든 문자열 필드를 해석하지만, 대화형 도구 중에는 `interact.value`만 해석한다(`grep`: `interact.py:103`, `runner.py:108`). 대화형에서 `navigate("${BASE_URL}/login")`은 해석되지 않는다.
- 실패 스크린샷에는 화면에 평문으로 보이는 값(토큰이 일반 텍스트 필드에 표시되는 경우 등)이 마스킹되지 않는다(정적 판단, 미검증). 리포트 공유 전 확인 필요.
- 회귀 이력은 이름 키 기반이라 기본 이름(`scenario`/`session`)이 겹치면 서로의 baseline을 덮는다(스텝 겹침 없음 가드가 완화).
- `pytest-asyncio` 경고: `asyncio_default_fixture_loop_scope` 미설정(향후 버전에서 동작 변경 예고). `pyproject.toml` 한 줄로 해결.
- CI는 Python 3.11만, 분류자(classifiers)는 3.11/3.12만 표기. 이번엔 3.13에서도 298개가 통과했으니 매트릭스/분류자에 추가해도 된다.

---

## 4. 잘 되어 있는 점 (실측)

| 항목 | 결과 |
|---|---|
| 전체 테스트 | **298 passed** (195초, 실제 Chromium 포함) · 브라우저 불필요 레인 123개 |
| 린트/타입 | `ruff` clean · `mypy` 41개 파일 clean (둘 다 CI 차단 게이트) |
| CI | lint + unit(Ubuntu/Windows/macOS) + browser 풀 레인, 타임아웃·concurrency·faulthandler |
| 배포 | PyPI 0.2.0 게시, `py.typed` 포함, 의존성 메이저 상한 캡 |
| E2E(stdio, MCP 클라이언트) | 30 도구·5 프롬프트 노출 → navigate/type/click/assert/snapshot/`save_report` 정상, 실패 단언이 리포트에 **실패로 기록**(4 pass/2 fail) |
| 시나리오 러너 | 실패 스텝 이후를 **skipped**로 남김, `retry`로 지연 문구 통과(flaky 표시), 20스텝 defect-lab 2.2초 |
| 탐지력 검증 | defect-lab: 정상 계정 20/20(오탐 0), 결함 계정 16/20 — 문서에 **못 잡는 결함까지 정직하게 공개**하고 회귀 테스트로 고정 |
| 비밀 보호 | 비밀번호를 `${DEMO_PW}`로 입력 후 JSON/MD/HTML 전부 grep → **평문 미검출** |
| HTML 리포트 | 페이지 유래 텍스트 전부 `html.escape`, XSS 회귀 테스트 존재 |
| 안정성 설계 | 세션 락 순서, 크래시 자동 복구, 런치 폴백 체인, 팝업/다이얼로그 경합 처리, 버퍼 1000건 캡, 설치 타임아웃 — "함정" 문서화 수준이 높음 |
| 문서 | README(영/한), DESIGN·ROADMAP·HARNESS·RELEASING, 자체 이슈 리포트와 케이스 스터디 |

---

## 5. 기능적 한계 (설계상 알려진 것, 사용 전 기대치 조정용)

- 시각 회귀(스크린샷 비교), 정렬 순서 단언, 성능 임계값 단언이 없다(defect-lab에서 미탐지로 명시).
- CLI 리포트의 `ai_reason`/`ai_suggestion`은 **규칙 기반 문구**다. "AI 실패 원인 분석"은 대화형(Claude 호스트)에서만 보강된다 — 마케팅 문구와의 차이를 알고 써야 한다.
- 단일 테넌트(프로세스당 세션 1개). 병렬은 CLI 프로세스 분리로만.
- 미처리 JS 예외는 기본적으로 판정에 영향이 없다(`--fail-on-js-error` opt-in).
- 외부 실서비스는 봇 차단·약관 이슈가 있고, 이 도구도 스테이징/자사 UI 대상이라고 명시한다.

---

## 6. 우선순위 제안

1. **기본 `DEFAULT_WAIT_UNTIL`을 `load`/`domcontentloaded`로** + `run_scenario` 진행률 알림 (§3-1)
2. **`text_visible` exact 모드 / 매치된 텍스트 기록** (§3-2)
3. **`assert_` auto-wait(`timeout_ms`)와 단언 종류 확장**(value/enabled/checked/text-equals) (§3-3)
4. README 보안 경고 + `ALLOWED_HOSTS`·`UPLOAD_ROOT`·`${VAR}` 허용목록 (§3-4)
5. `dismiss_banners` 범위 한정 (§3-5)
6. 위생: pytest-asyncio 설정, Python 3.13 매트릭스, 대화형 `${VAR}` 해석 일관화 (§3-6)

---

### 재현 방법

```bash
.venv/bin/python -m pytest -q                       # 298 passed
.venv/bin/ruff check blackbox_mcp && .venv/bin/mypy blackbox_mcp
python -m http.server 8799 --directory examples/defect-lab &
LAB_URL=http://127.0.0.1:8799 LAB_PASSWORD=secret_sauce LAB_USER=standard_user \
  .venv/bin/python -m blackbox_mcp.cli run examples/defect-lab/scenario.json
```
