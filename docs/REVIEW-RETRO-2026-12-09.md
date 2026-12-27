# 코드 리뷰 · 기능 점검 · 회고 — 이번 세션 구현분 (2026-12-09)

대상: 병합 기준점 `dd4dd08` 이후 14개 커밋 (코드 +2,963/−117 · 테스트 +2,501 · 문서·예시 +1,203)
환경: Python 3.13.18 · 사전설치 Chromium · Linux
방법: ① 코드 정독 ② **프로브 스크립트로 가설 재현**(실측) ③ 수정 전에 테스트가 실패하는지 확인
④ 실제 stdio MCP 클라이언트·CLI·휠 설치로 기능 점검. 표기: **실측** = 직접 재현, **정적** = 코드로만 확인.

> 이 리뷰는 같은 에이전트가 쓴 코드를 같은 에이전트가 본 것이다. 사각지대가 있다 — 독립 리뷰를 권한다(§5).

---

## 1. 결론

기능은 의도대로 동작한다(§3). 다만 **이번 세션에 내가 추가한 마스킹 코드와, 이미 있던 `snapshot`
도구에서 자격증명이 새는 경로**가 확인되어 고쳤다(P1 2건). 판정을 뒤집을 만한(P0) 결함은 없었다.

| 우선순위 | 의미 | 건수 | 조치 |
|---|---|---|---|
| **P0** | 사용 차단 · 데이터 파괴 | 0 | — |
| **P1** | 자격증명 누출 | 2 | **수정** (F1, F2) |
| **P2** | 오판정 · 마스킹 불일치 · 안전장치 사각 | 4 | 3건 **수정**, 1건(O1)은 보고 후 **후속 수정**(아래 §2 O1) |
| **P3** | 위생 · 문서 · 호환 | 8 | O4만 일부 수정(도구·프롬프트 행), 나머지 보고 |

---

## 2. 발견 사항 (우선순위순)

### P1 — 자격증명 누출 (수정함)

**F1. `redact_url`/`redact_body`가 흔한 변형에서 새고 있었다** — *이번 세션 추가분, 실측*
`assert_request`/`get_requests`/가드/a11y 리포트에 나가는 URL·바디의 마스킹이 "키 이름 + 스칼라 값"
가정에 묶여 있었다. 프로브로 확인된 누수(전부 평문이 그대로 출력):

| 입력 | 이전 | 이후 |
|---|---|---|
| `{"credentials":{"pass":"x"}}` · `{"tokens":["x"]}` (민감 키가 객체/배열) | 누수 | `"***"` 통째 |
| multipart 파트 `name="password"` · XML `<password>x</password>` | 누수 | 마스킹 |
| GraphQL 인라인 `login(password:"x")` (JSON 문자열 안 포함) | 누수 | 마스킹 |
| **4000자에서 잘린 JSON 바디**(캡처 한도) — JSON 파싱 실패 → 전부 평문 | 누수 | 텍스트 스윕이 마스킹 |
| URL `?api-key=` · `?key=` · `?session_id=` · `X-Amz-Signature=` | 누수 | 마스킹 |
| URL `#access_token=…` (OAuth 암시적 흐름) · `#/reset?token=…` | 누수 | 마스킹 |
| URL `user:pass@host` · `;jsessionid=…` | 누수 | 마스킹 |
| 이름 판정: `api-key`, `X-Api-Key`, `session_id`, `jwt`, `cvv`, `ssn`, `passcode` … | 비민감으로 판정 | 민감 |

수정: `secrets.is_sensitive_name`(하이픈/언더스코어 무시, 모호한 `key`/`session`/`sid`는 이름 **전체**일 때만),
`_redact_json`(민감 키는 값 전체), `redact_url`(프래그먼트·userinfo·경로 파라미터, **마스킹할 게 없으면 원문 그대로** —
이전엔 `%20`→`+`로 인코딩을 다시 써서 증거가 바뀌었다), `redact_body`(비-JSON 경로에 multipart/XML/`name: value` 스윕).
검증: `tests/test_redaction.py` 63건(누수 케이스 + **네거티브 컨트롤** — `shipping`/`classname`/`sort_key`/`?page=1` 등은 그대로) —
**옛 구현에서는 34건 실패**.

**F2. `snapshot`이 `${VAR}`로 넣은 비밀번호를 모델에게 되돌려줬다** — *기존 코드, 실측*
`interact(type, "input[type=password]", "${MYPW}")` 직후:
`snapshot(a11y)` → `- textbox "비밀번호": Sup3r-secret-pw`, `snapshot(dom)` → `input: Sup3r-secret-pw`.
모델은 `${MYPW}`만 알아야 하는데(프로젝트의 자격증명 외부화 약속), 읽기 도구가 값을 돌려주고 있었다.
`aria_snapshot()`이 입력의 현재 값을 그대로 찍고 Chromium AX 트리는 password를 마스킹하지 않는다(DESIGN §13에 기록).
DOM 모드는 hidden 입력(CSRF 토큰)의 값도 찍었다.
수정: 최종 텍스트에 `scrub()`(등록된 `${VAR}` 값→placeholder) + a11y는 **자격증명 이름** 필드 값 `***` +
dom은 password/hidden의 value 미출력. 검증: `tests/test_snapshot_masking.py` 7건(a11y·dom 모두, 일반 필드 값은 그대로 보이는 네거티브 컨트롤 포함).

### P2 — 오판정 · 불일치 · 사각

**F3. `assert_ value_is`/`attribute`는 `type=password`만 마스킹, 이름이 민감한 일반 입력은 평문** — *실측(수정 전 테스트 2/2 실패)*
`interact`는 이름(`#otp`, `[name=api_token]`)과 요소 유형 두 신호로 마스킹하는데 어서션은 유형만 봤다.
수정: 같은 두 신호 + `attribute`는 속성명이 민감하거나 credential 필드의 `value`일 때만(`type=password`·`placeholder`는 그대로 보임).

**F4. flaky 이력 키가 `"스텝번호:action"`뿐이라 스텝을 끼워 넣으면 이웃의 이력이 합쳐졌다** — *실측(수정 전 테스트 실패)*
스텝 하나를 끼워 넣으면 새 스텝(항상 통과)은 그 자리에 있던 `#a`의 실패 이력을 물려받아 **flaky로 오보**되고, 반대로 계속 실패 중인 `#a`는 밀려난 `#b`의 통과 이력을 물려받아 "가끔 실패"로 **둔갑**한다(실측: 옛 키에서 두 스텝 모두 flaky 판정).
수정: `report._step_key` = 번호 + action + **대상 지문**(selector/url/kind/type/trigger…, **값은 해시에도 넣지 않음** — 비밀이 이력 파일에 흔적을 남기면 안 된다).
편집·이동된 스텝은 이력이 새로 시작된다(보수적: 오탐을 물려받지 않는다). 기존 `step:action` 키도 파싱은 된다.

**F5. 가드레일 사각 두 가지** — *실측*
- **(a) `ALLOWED_HOSTS`만 설정하면 `file:///etc/hostname`이 열린다**(`ALLOW_FILE_URLS` 기본 true). DESIGN §14에 "한계"로 적혀 있었지만 **런타임에서 보이지 않았다**.
  → `doctor`/`status`가 경고(`guard.config_warnings`). 기본값은 바꾸지 않았다(로컬 픽스처·리포트가 `file://`을 쓴다 — 결정 사항으로 남김).
- **(b) 사전 검사 파서 불일치**: Chromium은 `http://bad.test\@good.test/`를 `bad.test`로 가는데 `urlsplit`은 호스트를 `good.test`로 읽어 `navigate` 사전 검사를 통과시켰다
  (route 백스톱이 정규화된 URL을 보고 막아서 **실제 우회는 아니었다**). → 사전 검사도 `\`→`/` 정규화.

**O1. 같은 부류의 누수가 다른 읽기 도구에도 남아 있다** — *보고(정적) → 후속 커밋에서 실측 후 **수정함***
`get_console_logs`·`get_network_errors`·`get_dialogs`·`list_tabs`는 `scrub()`하지 않는다.
`scrub_record`(리포트)도 해석된 `${VAR}` 값만 치환하므로, 앱이 만든 토큰이 든 `page_url`/네트워크 오류 URL(OAuth `#access_token=`)은 리포트에 그대로 남는다.
권장: ① `_registry`의 단일 지점에서 모든 도구 결과를 깊이 스크럽 ② `page_url`·`network_errors[].url`에 `redact_url`. (스키마 어노테이션과의 상호작용 검증이 필요해 이번엔 보류.)

**후속 수정 (같은 날):**
- **실측(수정 전)**: 입력값을 에코하는 픽스처(`tests/fixtures/echo_secret.html`)에 `${VAR}`로 입력 → 실제 등록 경로(`FastMCP.call_tool`)와
  실제 stdio(공식 클라이언트)에서 위 4개 도구가 **해석된 평문을 반환**했다. 리포트에선 `page_url`·`raw.url`·`network_errors[].url`·콘솔 `location`·URL 단언 `actual`에 `?token=`/`#access_token=` 잔존.
- **① 레지스트리**: `_with_scrub`(최외곽 래퍼)이 모든 도구 반환값에 `scrub_deep`. 37개 도구의 이름·설명·입력/출력 스키마가 **수정 전과 동일**함을 확인했다.
  보류 사유였던 "반환 스키마와의 상호작용"은 문제가 되지 않았다 — 단, 레코더 도구가 모듈-로컬 타입(`Literal` 등)을 파라미터로 쓰면 단순 래퍼는 등록이 깨지므로(실측, 합성 도구) 래퍼가 평가된 서명을 게시한다.
- **② 리포트 URL**: `page_url`·`network_errors[].url`·콘솔 `location`·URL 단언·`raw.url`·`meta.target_url`·navigate `ai_reason`/오류 문구에 이름 기반 `redact_url`(`secrets.url_field`).
  프로브가 **처음 계획에 없던 두 곳**(`meta.target_url`, navigate `ai_reason` — "navigated to <url>")과, Playwright 이동 실패 메시지가 대상 URL을 원문 그대로 두 번 인용한다는 사실도 찾아냈다.
- **검증**: 신규 34건, 11개 뮤테이션(래퍼 제거·`scrub_deep` 무력화·단순 래퍼·URL 필드별 제거 7종·오류 문구) **전부 테스트가 잡음**(처음엔 2건이 "생존"으로 보였으나 하네스가 문법 오류를 실패로 세지 않은 탓 — 하네스를 고쳐 재확인). 전체 599건 통과, ruff·mypy clean.
- **남은 갭(의도/보류)**: 도구가 던진 예외 메시지 미scrub · 실시간 `get_network_errors`/`list_tabs` URL은 scrub만(모델에겐 실제 URL 필요) · 콘솔 `text`·dialog 문구 같은 자유 텍스트는 해석된 `${VAR}`만 치환 · `code` 파라미터는 의도적으로 비민감.

### P3 — 위생 (보고)

| # | 내용 | 근거 |
|---|---|---|
| O2 | `include_failed=True` 내보내기 + 존재하지 않는 불투명 셀렉터(`#p`)에 **리터럴** 비밀번호를 쳤다 실패한 호출 → 시나리오 파일에 평문 가능(요소가 없으면 민감 판정을 못 함). 기본(실패 제외)에선 안전 | 정적 |
| O3 | `serverInfo.version`이 패키지(0.2.0)가 아니라 **MCP SDK 버전(1.30.0)** 으로 보고됨 — 클라이언트 UI가 잘못된 버전을 표시 | 실측 |
| O4 | README.ko.md 환경변수 표에 13개 누락(프록시·`VIEWPORT`·`DOWNLOAD_DIR`…). 도구 6개·`/ui-explore`는 이번에 보강 | 실측 |
| O5 | `config.redact_url`(프록시 계정)과 `secrets.redact_url`(요청 자격증명)이 **같은 이름·다른 동작** | 정적 |
| O6 | `save_state`가 쿠키 파일을 기본 umask로 쓴 뒤 `chmod 0600`(짧은 노출 창). `os.open(..., 0o600)`로 생성하는 편이 안전 | 정적 |
| O7 | ~~분류자에 3.12까지 명시, CI는 **3.11만** 실행(로컬 3.13은 통과)~~ ✅ 해결(2026-12-10): 분류자에 3.13 추가 + CI `unit-newer-python`(3.12/3.13) 레인 | 정적 |
| O8 | CI의 Windows/macOS 브라우저 레인은 YAML 문법만 확인 — 한 번도 실행되지 않음(`experimental`) | 정적 |
| O9 | 이력 JSON 쓰기가 원자적이지 않음(동일 시나리오 동시 실행 시 경합) | 정적 |

**확인했고 문제 없던 것**: 이름 기반 경로(시나리오/상태/다운로드)는 `[^A-Za-z0-9_-가-힣]`→`_` 정규화로 경로 조작 불가(실측),
`view-source:file://`·`blob:`·`filesystem:`로 `ALLOW_FILE_URLS=false` 우회 불가(실측), 업로드 루트 포함 검사(접두사 버그·심볼릭 링크 해석, 실측),
`assert_request` 판정은 원문·출력은 마스킹(실측), 서버 코드의 `print()`는 전부 stderr(정적 — stdout은 JSON-RPC 파이프).

---

## 3. 기능 점검 매트릭스 (실측)

| 영역 | 점검 | 결과 |
|---|---|---|
| **MCP 프로토콜** | 공식 클라이언트로 stdio 핸드셰이크 → `tools/list`(37)·`prompts/list`(6)·스키마에 `ctx` 노출 없음·설명 누락 없음 | ✅ |
| **대화→CI 왕복** | `navigate`→`analyze_page`→`interact`→`assert_`→`get_requests`→`check_accessibility`→`set_viewport`→`save_recorded_as_scenario`→`load_scenario`→`validate_scenario`→`run_scenario`(재생 5/5)→`save_report` | ✅ 시나리오 파일·리포트 어디에도 평문 비밀번호 없음(`${PASSWORD}`로 치환) |
| **패키징** | 휠 빌드(0.2.0)·엔트리포인트 2개·extras(`a11y`,`dev`)·`py.typed`·테스트/예시 미포함 → **깨끗한 venv에 설치** → `ui-blackbox doctor` OK | ✅ |
| **CLI** | `list`·`list --tag 'JIRA-*'`·`validate`(정상/오류)·`run --strict`(exit 2)·`--tag`·`--priority`(복수)·무일치(exit 2)·`--parallel 3`(실패 1건→exit 1)·`--junit`(병합 XML 유효: suite 4·case 8·failure 1, 임시 파일 잔존 없음)·`--a11y-each-page`·`doctor` | ✅ 종료 코드 전부 의도대로 |
| **가드레일** | `ALLOWED_HOSTS` 사전 거부/route/리다이렉트 백스톱, `file://`, 업로드 루트, `${VAR}` 접두사, 백슬래시 | ✅ (F5 두 건 보완) |
| **리포트 인사이트** | 느린 스텝·flaky 이력·HTML trace 링크 | ✅ (F4 보완) |
| **정적 게이트** | `ruff check blackbox_mcp tests` · `mypy blackbox_mcp` | ✅ clean |
| **테스트** | 전체 스위트(브라우저 포함, 257초) | 리뷰 전 489건 → 리뷰 후 **565건 전부 통과**(+76) |

**점검하지 못한 것**: Windows/macOS 브라우저 레인(로컬 불가), Python 3.11/3.12 실행(로컬 3.13만), 커버리지 수치(측정 안 함),
실서비스 SPA 대상 장시간 안정성.

---

## 4. 이번 리뷰로 바뀐 것

| 파일 | 변경 |
|---|---|
| `testing/secrets.py` | 이름 어휘 확장·정규화, `redact_url`/`redact_body`/`_redact_json` 재작성 |
| `tools/snapshot.py` | `scrub` + 자격증명 이름 필드 마스킹 + dom password/hidden 값 생략 |
| `tools/assertion.py` | `value_is`/`attribute` 이름 기반 마스킹 |
| `testing/report.py` | `_step_key`(지문 포함 이력 키) |
| `guard.py` · `tools/status.py` · `cli.py` | 백슬래시 정규화, `config_warnings`, doctor/status 경고 |
| `README.ko.md` · `DESIGN.md §13` · `CLAUDE.md` | 도구/프롬프트 누락 보강, 실측 사실·함정 기록 |
| `tests/` | `test_redaction.py`(63) · `test_snapshot_masking.py`(7) · assert_states(+2) · guardrails(+2) · report_insights(+2) |

모든 신규 테스트는 **수정 전 코드에서 실패함을 확인**했다(뮤테이션 체크).

---

## 5. 회고

### 잘한 것
1. **가설을 읽기만으로 닫지 않고 프로브로 확정했다.** `snapshot` 누수는 어떤 문서에도 "위험"으로 적혀 있지 않았고, 읽기만으로는 보이지 않았다.
2. **고치기 전에 실패하는 테스트를 먼저 확인**했다(이번 신규 테스트 34/63·2/2·1/1·… 모두 옛 코드에서 실패). 통과하는 테스트가 곧 증거는 아니다 — 이전 세션에서 약한 어서션을 잡은 방식 그대로.
3. **한계를 문서에 솔직히 적어둔 덕에** F5(a)는 "새 버그 발견"이 아니라 "이미 아는 사각을 런타임에 보이게 하기"로 끝났다.
4. 실제 프로토콜·실제 휠·실제 CLI로 **사용자가 밟는 경로**를 그대로 점검했다(단위 테스트가 못 보는 직렬화·패키징·종료 코드).

### 아쉬운 것
1. **내가 만든 보안 기능의 테스트가 "대표 케이스"에 머물렀다.** 마스킹은 우회 변형(배열·프래그먼트·multipart·잘린 바디)을 **설계할 때** 열거하고 네거티브 컨트롤과 함께 테스트했어야 한다 — 리뷰가 아니라 구현 단계에서.
2. **위협 모델을 "리포트"에만 그렸다.** `${VAR}` 비밀이 흐르는 곳은 리포트만이 아니라 **모델에게 돌아가는 모든 도구 출력**이다. 읽기 도구가 늘어날 때마다 같은 질문("이 출력에 사용자가 넣은 값이 나오는가?")을 해야 하고, 그 질문을 **한 지점(레지스트리)** 에서 강제하지 않으면 또 샌다(O1).
3. **"지금은 맞지만 편집하면 틀리는" 키**(스텝 번호 기반 이력)를 만들었다. 상태를 저장하는 새 기능은 삽입/삭제/이동 시나리오부터 생각한다.
4. **문서 동기화가 영문 위주**였다. 한글 README는 "도구 37개"라고 적고 31개만 나열했다. 사람이 기억하는 방식으로는 막을 수 없다 → 테스트로(아래).
5. **자기 리뷰의 한계.** 같은 모델이 쓰고 같은 모델이 봤다. 이번에 찾은 것도 "내가 의심한 곳"에 치우쳤을 가능성이 크다.
6. 탐색 지식이 **일회용 스크립트**에 남는다. 이번엔 프로브를 테스트로 승격했지만 이전 세션의 많은 실측은 DESIGN §13의 문장으로만 남았다.

### 교훈 (다음부터)
- 마스킹/필터/정규화 기능 = **"새는 케이스 목록 + 새면 안 되는 것의 네거티브 컨트롤"** 을 먼저 쓰고 구현한다.
- 새 "페이지 텍스트를 읽어 돌려주는" 도구의 체크리스트: ① `scrub` ② 이름 기반 마스킹 ③ 길이 캡 ④ 원문 매칭과 출력 분리.
- 상태 저장 키는 **내용 지문**을 포함한다(값은 제외).
- "문서에 한계로 적어둔 것"은 **런타임에서도 보이게** 한다(doctor/status).

---

## 6. 다음 제안 (우선순위)

1. ~~**O1** — 레지스트리 단일 지점에서 도구 결과를 깊이 스크럽 + `page_url`/네트워크 URL에 `redact_url`~~ ✅ **완료**(§2 O1 후속 수정). 남은 갭은 거기에 정리.
2. **문서 드리프트 가드** — "레지스트리의 모든 도구·프롬프트가 README(영/한)에 있는가" 테스트 + README.ko 환경변수 표 동기화(O4).
3. **결정 필요**: `ALLOWED_HOSTS` 설정 시 `ALLOW_FILE_URLS` 기본값을 false로 연동할지(F5-a) — 안전하지만 로컬 픽스처 사용 흐름이 바뀐다.
4. ~~CI에 Python 3.12/3.13 추가 + 분류자 정리(O7)~~ ✅ 완료(2026-12-10), `serverInfo.version` 정정(O3), `save_state` 원자적 0600 생성(O6).
5. 앞선 회고의 MCP 백로그 P1: 스토리지 시드/어서션 스텝, 상태 기반 a11y, 커버리지 리포트, strict-mode 위반 진단.
6. **독립 리뷰 1회**(사람 또는 다른 에이전트) — 특히 `guard.py`와 `secrets.py`.
7. **2026-12-26 추가 회고** — §1~5의 리뷰는 열린 PR(23번: 결함 10건)을 보지 않았고, 비밀번호 누출도
   "O1 완료"라고 적었지만 이름 있는 필드만 덮고 있었다. 다음부터: **리뷰 전에 열린 PR을 먼저 확인**하고,
   "가렸다"는 주장은 이름 없는 필드·iframe·오류 문구까지 값으로 검색해 확인한 뒤에 적는다.
8. 최신성·모델 적합성 점검(2026-12-10) 이후 남은 일(도구 annotations·스키마 enum, 설명·프롬프트 정리, mcp 2.x 이행,
   `run_scenario` 시간 예산, 새 CI 레인 확인) → [`NEXT-STEPS-2026-12-10.md`](./NEXT-STEPS-2026-12-10.md).
