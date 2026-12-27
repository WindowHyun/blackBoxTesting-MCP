# CLAUDE.md — Agent Context

Claude Code가 이 저장소에서 작업할 때 먼저 읽는 컨텍스트. 실행 절차의 단일 출처는
[`HARNESS.md`](./HARNESS.md), 설계는 [`DESIGN.md`](./DESIGN.md), 마일스톤은
[`ROADMAP.md`](./ROADMAP.md).

## 프로젝트 한 줄
Claude Desktop에 브라우저 조작 능력을 붙여 자연어로 UI를 블랙박스 테스트하는 MCP 서버.

## 스택
Python 3.11+ · Playwright(Chromium, **async API**, ≥1.60) · MCP 공식 SDK(FastMCP) · stdio

## 자주 쓰는 명령
```bash
# 격리 환경(시스템 pip는 PyJWT 충돌로 막힘 → 반드시 venv 사용)
python -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/playwright install chromium     # 브라우저 연동 테스트 시

.venv/bin/python -m pytest -q              # 테스트
.venv/bin/python -m blackbox_mcp.server    # 서버 기동(stdio)
```

## 아키텍처 지도 (어디에 뭐가 있나)
- `blackbox_mcp/server.py` — FastMCP 부팅: `ensure_chromium()` → `register_all()` → `mcp.run()`, lifespan으로 세션 정리
- `blackbox_mcp/cli.py` — CI 진입점(`ui-blackbox run/list/validate/doctor`): MCP 없이 runner/report 직접 호출, exit code+JUnit, `--parallel`은 서브프로세스 격리
- `blackbox_mcp/tools/` — **MCP Tool = 파일 1개**. `_registry.py`의 `@tool`로 등록(`@prompt`=슬래시 명령은 `_prompts.py`). register_all이 액션 도구를 recorder로 래핑하고 **모든 도구 결과를 `_with_scrub`(최외곽)으로 `secrets.scrub_deep`**
- `blackbox_mcp/browser/` — `session.py`(싱글톤 + 4 모드: 번들/채널·스텔스/영구프로필/CDP — DESIGN §3.7), `listeners.py`(콘솔/네트워크 버퍼), `locator.py`(D2 체인)
- `blackbox_mcp/testing/` — `runner.py`(시나리오+trace_on_failure), `report.py`(JSON/MD/HTML+회귀+리테인션), `recorder.py`(액션 자동 기록→save_report), `export.py`(기록→시나리오 스텝 변환, 순수 — 리터럴 자격증명은 `${VAR}`로 치환, 리포트 `raw`가 아니라 호출 인자에서 빌드), `guard.py`(opt-in 가드레일 — 호스트/file/업로드/`${VAR}` 접두사), `a11y.py`(접근성 — axe-core 선택 extra/`AXE_JS`, 없으면 휴리스틱 폴백, 엔진명 항상 보고), `library.py`, `secrets.py`(마스킹), `casegen.py`(분석→케이스 시드, 순수), `schema.py`(스텝 검증 — 러너가 읽는 키와 `SPECS`를 일치시킬 것, `tests/test_schema.py`가 드리프트 감시)
- 확장 도구: `tools/state.py`(로그인 상태 저장/로드 — headless 재사용·역할 전환), `tools/mock.py`(네트워크 모킹 — 컨텍스트 수명, reset 후 재장착)
- 리포트 인사이트: `report.compute_regression`이 `slow_steps`(≥1s **그리고** ≥중앙값×3)와 `flaky`(history JSON의 `step_history` p/f/r, 최근 10회, 겹침 가드·skipped 무기록)를 채운다. HTML trace 링크는 report_dir 하위 zip만.
- `tests/` — 브라우저 없는 단위 + `file://` 픽스처 통합. 브라우저 필요 테스트는 `browser` 마커(자동 부여) — 고속 레인: `-m "not browser"`

## 불변 규칙 (반드시 지킬 것)
1. **Tool 추가 = `tools/`에 파일 1개 + `tools/__init__.py`에 import 한 줄.** `server.py`는 절대 수정하지 않는다.
2. **async 일관성** — tool/세션은 async. Playwright **async API**만 사용(sync API는 asyncio 루프에서 불가). 단 `bootstrap.ensure_chromium()`은 루프 시작 전이라 sync 허용.
3. **공식 문서 검증** — MCP/Playwright API를 쓰기 전 공식 문서로 확인하고, 새 사실은 `DESIGN.md §13`에 기록. 추측 금지.
4. **자격증명** — 시나리오의 `${VAR}`는 env에서 주입, 리포트엔 완전 마스킹(`***`) + 해석값 scrub(`testing/secrets.py` — 파생 URL/에러 텍스트까지). 평문 저장 금지. 리포트에 닿는 새 텍스트 필드는 `scrub_record` 경유.
5. **셀렉터 우선순위(D2)** — data-testid → role+name → text → css. `browser/locator.py` 경유.
6. **리포트 스키마 단일 출처** — `DESIGN.md §6.1`. 스텝 필드는 거기에 맞춘다.
7. 각 작업 후 `pytest` 통과 + 커밋. PR/병합은 명시 요청 시에만.

## 작업 브랜치
세션별 지정 `claude/*` 브랜치에 커밋(메인라인 `main`, 병합은 PR로 — 명시 요청 시에만).
배포: PyPI `ui-blackbox-mcp` (릴리스 절차는 `RELEASING.md` — main 병합 후
GitHub Release 발행 또는 Actions `Release → Run workflow`).

## 함정(Gotchas)
- 시스템 Python `pip install`은 PyJWT RECORD 충돌로 실패 → **venv 필수**.
- Chromium 다운로드 ~150MB — 첫 설치가 느릴 수 있다(CDN이 막힌 환경은 아래 CDN 항목).
- `BrowserType.executable_path`는 "설치 여부"가 아니라 "기대 경로" → `os.path.exists()`로 확인.
- 4xx/5xx는 `requestfailed`가 아니라 `response`(status≥400)로 잡힌다.
- **잡히지 않은 JS 예외/미처리 rejection은 `console` 이벤트로 오지 않는다** — `pageerror`
  전용. `listeners.attach`가 상시 등록하며 `source="pageerror"`로 태깅(레벨은 error라
  기존 소비자가 그대로 집계). 이걸 빼면 앱이 터진 페이지가 "통과"로 보고된다.
- dialog 리스너가 **하나도 없으면** Playwright가 자동 dismiss → 로드 시점 alert이 흔적
  없이 사라진다. 그래서 상시 recorder 1개만 두고, `expect_dialog`는 자기 리스너를 걸지
  않고 `buffers.dialog_handler` 오버라이드를 쓴다(`page.on`은 등록된 모든 리스너를
  실행 → 먼저 등록된 recorder의 dismiss가 accept를 이긴다). 해제는 반드시 `finally`.
- 팝업의 context `page` 이벤트는 **navigation 커밋 후**에야 발화한다(실측: click 반환
  75ms vs 이벤트 1080ms). 그래서 click 직후 어서션은 opener를 본다 → 팝업을 검증하려면
  `expect_popup`(액션 주위 arm) 사용. 자동 채택(`_adopt_page`)+`settle()`은 best-effort
  보조일 뿐이며, `settle()`은 `get_session()` 1곳에서만 await한다(락 밖에서).
- 셀렉터 문자열은 **iframe 경계를 못 넘는다**(`#outer >> #inner` = 0건). 프레임 컨텍스트는
  `_frame_chain: list[str]`이고 `root`가 hop마다 `frame_locator()`를 건다. 사용자 표기는
  `>>>`(Playwright의 `>>`와 충돌 방지). `_frame_selector`는 표시용 read-only 프로퍼티.
- 프록시는 **launch** 레벨(`proxy=`), http_credentials/viewport는 **context** 레벨.
  `_base_launch_kwargs()`/`_context_kwargs()` 한 쌍을 번들·영구프로필 양쪽에서 재사용해야
  한다 — 한쪽에만 걸면 헤드리스에선 되고 실브라우저에선 조용히 실패한다.
- `bootstrap`의 `playwright install`은 **timeout 필수**(`BROWSER_INSTALL_TIMEOUT_S`).
  `mcp.run()` 이전이라, 막힌 CDN에서 무한 대기하면 클라이언트엔 "죽은 서버"로만 보인다.
- 마스킹은 **표적**이어야 한다 — 무조건 `mask_value`를 씌우면 리포트가 "selected ***"로
  도배돼 증거 가치를 잃는다. `interact._display_value`: 민감한 필드명이면 마스킹,
  아니면 `scrub`(해석된 `${SECRET}`만 placeholder로 환원).
- 출력 경로는 **홈 기준 절대경로**(`~/ui-blackbox/...`). MCP 서버 cwd가 시스템 경로일 수 있어 상대경로 저장은 막힌다(`ensure_dirs` 홈 폴백).
- recorder 래핑은 **MCP 등록 함수만** 감싼다(모듈 함수는 unwrapped) → `run_scenario` 내부 호출은 이중 기록 안 됨. 래퍼는 반환 어노테이션을 떼서 `Image` 스키마 오류를 피한다.
- 브라우저 CDN(`cdn.playwright.dev`) 차단 환경: `CHROMIUM_EXECUTABLE`/사전설치 자동감지로 우회.
- **가드레일(`guard.py`, 전부 opt-in)**: `ALLOWED_HOSTS` 등. 서버측 302 리다이렉트는 **route에 보이지 않는다**(실측) →
  `framenavigated`로 사후 무력화(`session._on_frame_navigated`)가 백스톱. 프레임을 모르는 이동 요청(팝업 첫 요청)은
  최상위로 간주(fail-closed). 차단은 `abort("aborted")`(blockedbyclient는 오류 페이지로 교체). 가드 route는 컴파일된
  정규식 패턴 — `unroute_all()`을 쓰지 말 것(가드까지 지워짐). 새 컨텍스트 생성 경로는 `guard.install_route_guard` 호출 필수.
- `set_viewport(device=…)`는 **컨텍스트를 재생성**(쿠키는 `storage_state`로 이월, 페이지·mock은 소실). 에뮬레이션은
  `session._emulation`에 두고 `_new_context`가 매번 합쳐 적용 → `reset_session` 후에도 유지. 새 컨텍스트 생성 경로를
  추가하면 `_new_context`를 거칠 것.
- 요청 로그(`buffers.requests`)는 `navigate`/`interact` 시작 시 `mark_requests()`로 윈도우를 끊는다 —
  `assert_request` 기본 scope가 이 마크 이후다(새 액션 도구를 추가하면 마크 여부를 결정할 것). 요청 URL/바디가
  리포트에 닿는 곳은 반드시 `secrets.redact_url`/`redact_body` 경유(바디는 로그인 비밀번호를 담는다).
- **stdout은 MCP JSON-RPC 파이프** — 서브프로세스/`print()`가 stdout에 쓰면 프로토콜이 깨진다(bootstrap 설치는 DEVNULL, 로깅은 stderr).
- 세션 수명주기는 락 경유 — `get_session()`·`close_session()`은 모듈 락, `reset/switch_to_persistent/restart/close`는 `_op_lock`(공개 메서드가 락 획득, 본체는 `_impl` — 락 보유 중 공개 메서드 재호출 금지, `restart`는 `_close_impl` 사용). 락 순서는 `_SESSION_LOCK` → `_op_lock`.
- `start()`는 런치 폴백 체인(channel → 존재하는 chromium 실행 파일 → 번들) — stale `CHROMIUM_EXECUTABLE`/미설치 channel이 런치를 영구 실패시키지 않는다. 실행 파일은 `BROWSER=chromium`일 때만 적용.
- 활성 페이지가 될 수 있는 모든 페이지는 `_watch_page` 경유(리스너+close 폴백 핸들러, 페이지당 1회 멱등) — 세션 코드에서 `attach()`를 직접 호출하지 말 것(이중 버퍼링).
- 콘솔/네트워크 버퍼는 1000건 캡, recorder 스텝 번호는 단조 카운터(`len(_LOG)+1` 아님).
- FastMCP Context 주입은 **타입 어노테이션 기반** — `ctx: Context | None = None`처럼 어노테이션 필수, 없으면 스키마에 입력 파라미터로 노출된다(DESIGN §13).
- 리포트↔스크린샷은 **동일 `run_id` 공유**(`result["run_id"]`, `save()`가 파일명에 재사용) → 리테인션이 run 단위로 함께 보관/삭제(DESIGN §7.2). 스크린샷 태그는 `{run_id}_{name}` — id를 앞에 둬 `_STAMP_RE`가 name의 숫자에 오염되지 않는다.
- `register_all`은 멱등(중복 등록 방지 가드). scrub 레지스트리(`secrets._RESOLVED_SECRETS`)는 flow 경계(`recorder.reset`·`runner.run` 종료)에서 clear — 레코드는 append 시점에 이미 스크럽됨. 살아 있는 버퍼에는 원문이 남으므로 경계에서는 `clear_registry()`가 아니라 `session.forget_resolved_secrets()`(버퍼를 먼저 치환)를 쓴다.
- CLI `--parallel` 자식은 `REPORT_RETENTION=0`(부모가 1회 정리), 시그널사는 error, `--timeout` 워치독, `--junit`은 자식별 임시 파일을 부모가 병합(죽은 자식은 실패 suite 합성). `--tag/--priority`는 시나리오 단위 선택(스텝 단위 아님), 0건이면 exit 2. stdout이 MCP 파이프가 아니라 print 자유(서버와 달리).
- navigate 판정은 **상태코드 기반**(`status>=400` 실패, `None`=file://·타임아웃은 통과, 스텝 `expect_status`로 정확 일치 검증). runner·recorder 양쪽 동일.
- D2 bare-string 체인은 testid→**role+name(흔한 role 순회)**→text — 단, 공백 포함 CSS 신호(`#form input`, `div > a`)는 CSS 프로브가 선행(0건이면 체인 계속 → `Order #123` 같은 텍스트는 텍스트 티어). CSS 즉시 확정은 `# [ ] >` 또는 선행 `.` **이고 공백 없음**일 때만. `locate()`(sync)는 보수적 — 공백 있으면 텍스트. `resolved_by`는 `role=button`처럼 구체 표기.
- 도구별 체인(DESIGN §4): element_visible은 `resolve(visible_only=True)`(숨은 testid가 가시 매치를 가리지 않게), count는 `resolve_count_population`(testid/role 티어 배제 — 공백 구조 문자열은 CSS 매치 있으면 CSS·없으면 텍스트), wait는 **폴링 재해석** + 단일 결정 전략 프로브 오류는 즉시 실패(`is_single_strategy`).
- `BROWSER` 오타(chrome 등)는 `config.effective_browser()`로 chromium 보정 — 세션 런치·bootstrap 설치 대상·doctor·리포트 meta가 **같은 보정값**을 쓴다(호출부는 모듈 로컬 `CONFIG.browser`를 인자로 전달).
- `secrets.scrub`은 긴 값부터 치환(부분문자열 secret 잔여 노출 방지). HTML 리포트 스크린샷 임베드는 report_dir 하위 경로만.
- `ai_reason`/`ai_suggestion`은 러너에선 **규칙 기반**(리포트 각주로 명시) — 대화형(Claude)에선 호스트 LLM이 보강. 필드명은 스키마(DESIGN §6.1)라 유지.
- 서버는 **단일 테넌트**(프로세스당 세션 1개·전역 recorder). 병렬은 CLI 프로세스 분리로만. 공유 서버는 스코프 밖(아키텍처 재작업 필요).
- **모델에게 되돌아가는 텍스트도 비밀을 새로 만든다**: `aria_snapshot`은 입력 필드의 현재 값을(비밀번호 포함) 그대로 찍는다 →
  `snapshot`은 `scrub` + 자격증명 이름 필드 마스킹 + **DOM에 물어본 비밀번호 필드 값 제거**, dom 모드는 입력값·textarea 내용을 싣지 않는다. 콘솔·실패 요청 URL·dialog·탭 제목도 같은 경로였다(O1) →
  **레지스트리의 `_with_scrub`이 모든 도구 반환값에 `scrub_deep`**(dict 값·list/tuple 항목의 문자열만, 키/`Image`/기타는 통과, 바뀐 게 없으면 원본 객체 그대로)을 건다.
  새 도구는 자동 적용이지만 **반환 타입이 `dict`/`str`/`list[dict]`/`Image` 밖이면 `scrub_deep`을 확장**할 것(`tests/test_registry_scrub.py`가 감시). 모듈 레벨 함수는 래핑되지 않는다
  (`run_scenario`·CLI는 원본을 받고, 리포트는 레코드를 스스로 scrub). 도구가 던진 예외 메시지도 래퍼가 scrub한다.
- **페이지 내용을 글로 옮기는 코드를 추가하면 비밀번호 누출부터 확인**(`tests/test_credential_leaks.py`): 비밀번호는 `${VAR}`가
  아니어도 페이지에 이미 채워져 있을 수 있다. 실측(DESIGN §13): Playwright 오류는 요소를 **이스케이프 없이** 인용하고
  `fill("원문")`·textarea 내용까지 싣는다, axe는 `input[value="…"]` 셀렉터를 만든다, `textContent`는 textarea 내용을 포함한다.
  `scrub`이 인용된 요소를 마스킹(`redact_markup`)하므로 **예외 문구는 반드시 `scrub` 경유**. 반대로 **재실행되는 데이터**
  (시나리오 스텝 export)는 `scrub`이 아니라 `unresolve` — 입력값 안의 마크업을 가리면 다른 것을 타이핑하게 된다.
  페이지를 읽는 수집 JS는 `textContent` 대신 `tools/_dom.py`의 `textOf`.
  **모델이 도구 인자로 적은 비밀번호**도 파일에 남는다 — 단언 `expected`·`assert_request` 필터·URL 인자는 `mask_step`
  (리포트)과 `export.build_step`(시나리오는 `${VAR}`, URL류는 `export._CARRIERS`)이 처리한다. 값·URL을 받는 새 인자를
  추가하면 양쪽에 반영할 것. "자격증명이 들어 있나"는 `has_literal_credential`(가림 표시 `***`가 새로 생겼는가)로 —
  문자열 비교는 URL 파서의 정규화(`/search?` → `/search`)를 자격증명으로 오인해 재실행을 깨뜨린다.
- **래퍼는 서명을 직접 게시한다**: `_with_recorder`의 `__signature__`는 문자열 어노테이션을 들고 있고 `functools.wraps`가 이를 바깥 래퍼로 복사한다 →
  평가하지 않으면 `Literal[...]` 같은 모듈-로컬 타입 파라미터가 있는 **레코더 도구는 등록 자체가 실패**(pydantic "not fully defined", 실측 — DESIGN §13).
  `_with_scrub`이 `typing.get_type_hints`로 평가한 `__signature__`/`__annotations__`를 만든다(스키마 동일성 + 합성 도구 테스트로 고정). 새 래퍼를 겹칠 때도 같은 규칙.
- **리포트의 URL 필드는 이름 기반으로도 마스킹**(`secrets.url_field` = `redact_url`, None/빈 값 통과): `page_url`·`network_errors[].url`·콘솔 `location`(`redact_location` — 끝의 `:줄:열` 보존)·
  URL 단언(`raw.kind`가 `url_is`/`url_contains`)의 `actual`/`expected`·`raw.url`/`raw.expect_url`(`mask_step`)·`meta.target_url`·navigate `ai_reason`/오류 문구(Playwright는 대상 URL을 원문 두 번 인용).
  앱이 스스로 만든 토큰(`#access_token=`, `?token=`)은 `${VAR}` 레지스트리가 모르기 때문. **자유 텍스트(콘솔 text·dialog·`ai_reason` 나머지)는 이름 기반으로 건드리지 않는다**(증거 가치). 리포트에 URL을 싣는 새 필드는 `url_field` 경유.
  `code` 파라미터는 의도적으로 민감 이름이 아니다. 실시간 `get_network_errors`/`list_tabs`는 `scrub`만(모델에겐 실제 URL이 필요).
  `analyze_page`의 링크·`snapshot`의 `/url:`도 같다(2026-12-27 사용자 결정 — 이름 기반으로 가리지 않는다).
- **스텝 증거는 버퍼 항목의 `__dict__`** — `scrub_record`는 복사본을 고친다. 제자리 마스킹은 실시간 읽기
  도구의 답을 `***`로 바꾼다(이벤트가 스텝 안에 들어오는 빠른 환경에서만 재현).
- **Windows 리다이렉트 stdout은 코드 페이지** — CLI `main`이 `errors="replace"`를 건다(서버 stdout은 MCP SDK
  소관). 리포트의 상대 경로는 `as_posix()`. Playwright 1.66+ 스냅샷은 `"이름" [required]: 값`처럼 상태를 끼운다.
- 오탐이 재실행을 깨는 자리(저장 시나리오 치환·요소 `name`/`id` 판정)는 `secrets.names_a_credential`
  (`author`/`tokenizer` 우연만 제외, `author_token`은 잡는다). `press`의 키 이름은 값이 아니다.
- 마스킹 어휘는 `secrets.is_sensitive_name`(하이픈/언더스코어 무시) 한 곳 — URL/바디 마스킹(`redact_url`/`redact_body`)은 키 이름 기반이며 객체/배열 값·프래그먼트·multipart·XML·텍스트까지 덮는다(`tests/test_redaction.py`가 누수 케이스+네거티브 컨트롤을 고정).
- flaky 이력 키는 `report._step_key`(index+action+대상 지문) — index만 쓰면 스텝 삽입 시 이웃 스텝의 이력이 합쳐진다. 지문엔 **값(value/expected)을 넣지 않는다**.
- **`trace.zip`(`trace_on_failure`)에는 입력값이 평문**으로 남는다 — 리포트 마스킹이 닿지 않는다. 공유 전 주의.
- 시나리오 사이 격리(`cli._isolate`)는 `clear_emulation()` → `reset()` 순서 — `reset()`만 하면 `set_viewport`가 다음 시나리오로 샌다.
  실브라우저(CDP/영구 프로필)는 지우지 않으므로 경고를 찍는다.
  저장소 누수 테스트는 `file://`이 아니라 HTTP 서버로(`file://` localStorage는 직전 이동의 쓰기가 안 보일 수 있다).
- CI 레인(`.github/workflows/ci.yml`): lint(ruff·mypy) · unit(3 OS, 브라우저 없음) · browser(3 OS, 실 Chromium). browser의 Windows/macOS는 `experimental: true`(`continue-on-error`) — green 이력이 쌓이면 matrix에서 false로 올려 게이트화. 로컬에서 검증 불가(워크플로 YAML 문법만 확인됨).
- 린트 게이트: `ruff check blackbox_mcp`·`mypy blackbox_mcp` 둘 다 CI 차단(현재 clean). 세션의 Playwright 속성은 `Any`로 타입(옵셔널-init — 생존은 `is_alive()`가 런타임 보장). mypy 메이저는 pyproject에서 `<2` 캡.
