#!/usr/bin/env python3
"""Generate the couple-cycle regression scenarios (see CASES.md for the catalog).

Why a generator instead of static JSON: the app is *date-driven* ("오늘" decides the
cycle day, the forecast, the calendar marks, the month header). A static scenario
can only assert date-free strings ("생리 1일째"), which is how the first draft ended
up with assertions that passed whatever the app did. Here every expected value is
COMPUTED from the rules below with today's date — an oracle independent of the app's
own output — and written into the scenario.

Rules (basis column in CASES.md says which are spec vs. observed):
    next period start   N = start + cycle                       (cycle default 29)
    period days            start .. start + period - 1           (period default 6)
    ovulation           O = N - 14
    fertile window         O-4 .. O+2   (observed; medical correctness NOT verified)

Usage:  python build_scenarios.py [OUT_DIR]        (default ~/ui-blackbox/scenarios)
The browser and this script must agree on "today" — run both on the same machine.
"""
from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path

URL = "https://couple-cycle.pages.dev/"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / "ui-blackbox" / "scenarios"
TODAY = date.today()
WEEKDAYS = "월화수목금토일"

# ── date / label oracle ──────────────────────────────────────────────────
def md(d: date) -> str:                      # "1/7"  (app shows no zero padding)
    return f"{d.month}/{d.day}"


def wd(d: date) -> str:
    return WEEKDAYS[d.weekday()] + "요일"


def cell(d: date) -> str:                    # trailing space: "1월 1일 " != "1월 10일 "
    return f"section button[aria-label^='{d.month}월 {d.day}일 ']"


def label(d: date, marks: list[str]) -> str:
    return f"{d.month}월 {d.day}일 {wd(d)}" + "".join(f", {m}" for m in marks)


def same_month(d: date) -> bool:
    return (d.year, d.month) == (TODAY.year, TODAY.month)


def months_between(a: date, b: date) -> int:
    return (a.year - b.year) * 12 + (a.month - b.month)


def marks_for(d: date, start: date, cycle: int = 29, plen: int = 6) -> list[str]:
    nxt = start + timedelta(cycle)
    ov = nxt - timedelta(14)
    marks: list[str] = []
    if d == TODAY:
        marks.append("오늘")
    if start <= d < start + timedelta(plen):
        marks.append("생리 기록")
    elif nxt <= d < nxt + timedelta(plen):
        marks.append("생리 예정")
        if d == nxt:
            marks.append("생리 예정 시작일")
    elif d == ov:
        marks.append("배란 예정일")
    elif ov - timedelta(4) <= d <= ov + timedelta(2):
        marks.append("가임기")
    return marks


# ── step builders ────────────────────────────────────────────────────────
class Case:
    """Accumulates steps; every step carries its case id so JUnit/HTML group by case."""

    def __init__(self) -> None:
        self.steps: list[dict] = []
        self._tag: str | None = None
        self._priority: str | None = None

    def case(self, tag: str, priority: str = "medium") -> "Case":
        self._tag, self._priority = tag, priority
        self._first = True
        return self

    def _add(self, step: dict) -> None:
        if self._tag:
            step["tag"] = self._tag
            if self._first and self._priority:
                step["priority"] = self._priority
        self._first = False
        self.steps.append(step)

    def fresh(self) -> None:
        self._add({"action": "reset_session"})
        self._add({"action": "navigate", "url": URL, "wait_until": "networkidle",
                   "expect_status": 200})

    def reload(self) -> None:
        self._add({"action": "navigate", "url": URL, "wait_until": "networkidle",
                   "expect_status": 200})

    def click(self, sel: str, n: int = 1) -> None:
        for _ in range(n):
            self._add({"action": "interact", "type": "click", "selector": sel})

    def type(self, sel: str, value: str) -> None:
        self._add({"action": "interact", "type": "type", "selector": sel, "value": value})

    def wait(self, ms: int) -> None:
        self._add({"action": "wait", "ms": ms})

    def press(self, sel: str, key: str) -> None:
        self._add({"action": "interact", "type": "press", "selector": sel, "value": key})

    def upload(self, sel: str, path: str) -> None:
        self._add({"action": "interact", "type": "upload", "selector": sel, "value": path})

    def check(self, kind: str, target: str, expected: str | int | None = None,
              timeout_ms: int = 4000) -> None:
        step: dict = {"action": "assert", "kind": kind, "target": target,
                      "timeout_ms": timeout_ms}
        if expected is not None:
            step["expected"] = expected
        self._add(step)

    def viewport(self, **kw) -> None:
        self._add({"action": "set_viewport", **kw})

    def download(self, trigger: str, ext: str, min_bytes: int) -> None:
        self._add({"action": "expect_download", "trigger": trigger,
                   "expect_extension": ext, "min_bytes": min_bytes})

    # first-run → calendar with `start` as the last period start
    def begin(self, quick: str = "오늘") -> None:
        self.click(quick)
        self.click("시작하기")

    def goto_month(self, frm: date, to: date) -> None:
        n = months_between(frm, to)
        self.click("이전 달" if n > 0 else "다음 달", abs(n))

    def keypad(self, digits: str) -> None:
        for ch in digits:
            self.click(f'[role=dialog] button:text-is("{ch}")')


def write(name: str, case: Case) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{name}.json").write_text(
        json.dumps({"name": name, "steps": case.steps}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    print(f"{name}: {len(case.steps)} steps")


# ── scenarios ────────────────────────────────────────────────────────────
def onboarding() -> None:
    c = Case()
    c.case("CC-01", "high")
    c.fresh()
    c.check("text_visible", "처음 오셨네요")
    c.check("disabled", "시작하기")                       # no date → cannot start
    c.check("text_visible", "날짜를 고르면 시작할 수 있어요")

    c.case("CC-02", "medium")
    c.click("나중에 입력할게요")
    c.check("text_hidden", "처음 오셨네요")
    c.click("마지막 생리일 입력하기")                     # empty state re-opens the dialog
    c.check("text_visible", "처음 오셨네요")

    c.case("CC-03", "high")                              # date picker: bounds + effect
    c.click("날짜 선택")
    two_years_ago = TODAY.replace(year=TODAY.year - 2) if not (TODAY.month == 2 and TODAY.day == 29) \
        else TODAY.replace(year=TODAY.year - 2, day=28)
    c.check("attribute", "input[type=date]", f"max={TODAY.isoformat()}")
    c.check("attribute", "input[type=date]", f"min={two_years_ago.isoformat()}")
    picked = TODAY - timedelta(3)
    c.type("input[type=date]", picked.isoformat())
    c.check("enabled", "시작하기")
    c.click("시작하기")
    c.check("text_hidden", "처음 오셨네요")
    c.check("text_visible", "생리 4일째")                 # 3 days ago → day 4
    c.check("text_visible", f"다음 생리까지 {29 - 3}일")
    c.check("text_visible", f"{md(picked + timedelta(29))} 예정")

    c.case("CC-04", "medium")                            # steppers stop at the bounds
    c.fresh()
    c.click("바꾸기")
    c.click("평균 생리주기 줄이기", 8)                    # 29 → 21
    c.check("text_visible", "평균 주기 21일")
    c.check("disabled", "평균 생리주기 줄이기")
    c.click("평균 생리주기 늘리기", 24)                   # 21 → 45
    c.check("text_visible", "평균 주기 45일")
    c.check("disabled", "평균 생리주기 늘리기")
    c.click("평균 생리기간 줄이기", 4)                    # 6 → 2
    c.check("text_visible", "생리 2일")
    c.check("disabled", "평균 생리기간 줄이기")
    c.click("평균 생리기간 늘리기", 8)                    # 2 → 10
    c.check("text_visible", "생리 10일")
    c.check("disabled", "평균 생리기간 늘리기")
    write("cc_onboarding", c)


def forecast() -> None:
    c = Case()
    # CC-06 default 29/6, start today
    c.case("CC-06", "high")
    c.fresh()
    c.begin("오늘")
    nxt = TODAY + timedelta(29)
    ov = nxt - timedelta(14)
    c.check("text_visible", "생리 1일째")
    c.check("text_visible", "다음 생리까지 29일")
    c.check("text_visible", f"{md(nxt)} 예정")
    c.click("주기 조정 열기")
    c.check("text_visible", f"{md(ov - timedelta(4))} ~ {md(ov + timedelta(2))}")   # fertile range
    c.click("완료")

    # CC-09 calendar marks, only for cells inside the displayed month
    c.case("CC-09", "high")
    probes = {
        TODAY, TODAY + timedelta(5), TODAY + timedelta(6),
        ov - timedelta(5), ov - timedelta(4), ov, ov + timedelta(2), ov + timedelta(3),
        nxt, nxt + timedelta(5), nxt + timedelta(6),
    }
    for d in sorted(probes):
        if same_month(d):
            c.check("attribute", cell(d), "aria-label=" + label(d, marks_for(d, TODAY)))

    # CC-07 shorter cycle moves the forecast
    c.case("CC-07", "high")
    c.fresh()
    c.click("바꾸기")
    c.click("평균 생리주기 줄이기", 8)                    # 21
    c.begin("오늘")
    n21 = TODAY + timedelta(21)
    o21 = n21 - timedelta(14)
    c.check("text_visible", "다음 생리까지 21일")
    c.check("text_visible", f"{md(n21)} 예정")
    for d in (o21, n21):
        if same_month(d):
            c.check("attribute", cell(d), "aria-label=" + label(d, marks_for(d, TODAY, cycle=21)))

    # CC-08 quick choices
    for quick, ago in (("어제", 1), ("2일 전", 2)):
        c.case("CC-08", "high")
        c.fresh()
        c.begin(quick)
        c.check("text_visible", f"생리 {ago + 1}일째")
        c.check("text_visible", f"다음 생리까지 {29 - ago}일")
        c.check("text_visible", f"{md(TODAY - timedelta(ago) + timedelta(29))} 예정")
    write("cc_forecast", c)


def calendar() -> None:
    c = Case()
    c.case("CC-10", "high")                              # month navigation changes the header
    c.fresh()
    c.begin("오늘")
    cur = f"{TODAY.year}년 {TODAY.month}월"
    prev = (TODAY.replace(day=1) - timedelta(1))
    nxt_m = (TODAY.replace(day=28) + timedelta(8)).replace(day=1)
    pl, nl = f"{prev.year}년 {prev.month}월", f"{nxt_m.year}년 {nxt_m.month}월"
    c.check("text_visible", cur)
    c.click("이전 달")
    c.check("text_visible", pl)
    c.check("text_hidden", cur)
    c.check("element_visible", cell(prev.replace(day=1)))   # first day of that month is shown
    c.click("다음 달", 2)
    c.check("text_visible", nl)
    c.check("text_hidden", cur)                          # two steps forward → current month is gone
    c.click("이전 달")
    c.check("text_visible", cur)
    c.check("element_visible", "[aria-current=date]")       # today is back in view

    c.case("CC-11", "high")                              # data + settings survive a reload
    c.fresh()
    c.click("바꾸기")
    c.click("평균 생리주기 늘리기")                       # 30
    c.begin("오늘")
    c.check("text_visible", "다음 생리까지 30일")
    c.reload()
    c.check("text_hidden", "처음 오셨네요")
    c.check("text_visible", "생리 1일째")
    c.check("text_visible", "다음 생리까지 30일")
    write("cc_calendar", c)


def records() -> None:
    c = Case()
    today_cell = "[aria-current=date]"
    memo = "[role=dialog] textarea"

    c.case("CC-12", "high")                              # save + reopen
    c.fresh()
    c.begin("오늘")
    c.click(today_cell)
    c.click("복통")
    c.click("피로")
    c.click("양성")
    c.type("기초체온", "36.55")
    c.type(memo, "컨디션 좋음")
    c.click("[role=dialog] button[role=switch]")           # 사랑기록
    c.click("완료")
    c.check("attribute", today_cell,
            "aria-label=" + label(TODAY, ["오늘", "생리 기록", "사랑기록", "메모 있음", "증상 기록"]))
    c.click(today_cell)
    c.check("value_is", "기초체온", "36.55")
    c.check("value_is", memo, "컨디션 좋음")
    c.check("attribute", "복통", "aria-pressed=true")
    c.check("attribute", "피로", "aria-pressed=true")
    c.check("attribute", "불면", "aria-pressed=false")
    c.check("attribute", "양성", "aria-checked=true")
    c.click("완료")

    c.case("CC-13", "high")                              # temperature range 34~42 (inclusive)
    hint = "34~42℃ 사이로 입력해 주세요"
    c.click(today_cell)
    for bad in ("33.9", "42.1", "abc", "99"):
        c.type("기초체온", bad)
        c.click("완료")
        c.check("text_visible", hint)                    # still open + explained
    c.type("기초체온", "34")
    c.click("완료")                                      # boundary accepted
    c.check("text_hidden", hint)
    c.click(today_cell)
    c.check("value_is", "기초체온", "34")
    c.type("기초체온", "42")
    c.click("완료")
    c.click(today_cell)
    c.check("value_is", "기초체온", "42")
    c.type("기초체온", "36.555")                         # observed: rounds to 2 decimals
    c.click("완료")
    c.click(today_cell)
    c.check("value_is", "기초체온", "36.56")
    c.click("완료")

    c.case("CC-14", "medium")                            # markup in memo stays text
    c.click(today_cell)
    c.type(memo, "<b>x</b>")
    c.click("완료")
    c.click(today_cell)
    c.check("value_is", memo, "<b>x</b>")
    c.check("count", '[role=dialog] b:text-is("생리")', 1)   # positive control: selector works
    c.check("count", '[role=dialog] b:text-is("x")', 0)       # the memo's <b> is not an element
    c.check("count", 'main b:text-is("x")', 0)
    c.click("완료")
    write("cc_records", c)


def periods() -> None:
    c = Case()
    start = TODAY - timedelta(29)                        # lands in an earlier month
    end = start + timedelta(5)
    mid = start + timedelta(2)
    c.case("CC-15", "high")                              # create a past period from the calendar
    c.fresh()
    c.begin("오늘")
    c.goto_month(TODAY, start)
    c.click(cell(start))
    c.click("이 날 생리 시작")
    c.check("attribute", cell(start), "aria-label=" + label(start, ["생리 기록"]))
    if (end.year, end.month) == (start.year, start.month):
        c.check("attribute", cell(end), "aria-label=" + label(end, ["생리 기록"]))
    after = end + timedelta(1)
    if (after.year, after.month) == (start.year, start.month):
        c.check("attribute", cell(after), "aria-label=" + label(after, []))

    c.case("CC-16", "medium")                            # day sheet shows the period + edit bounds
    c.click(cell(mid))
    c.check("text_visible", f"{md(start)} 시작 · 생리 3일째")
    c.check("text_visible", f"{md(end)} 종료")
    c.click("시작일 수정")
    c.check("value_is", "input[type=date]", start.isoformat())
    c.check("attribute", "input[type=date]", f"min={(start - timedelta(60)).isoformat()}")
    c.click('[role=dialog] button:text-is("확인")')      # unchanged date → no-op
    c.check("text_visible", f"{md(start)} 시작 · 생리 3일째")
    c.click("완료")

    c.case("CC-17", "high")                              # delete → undo
    c.click(cell(mid))
    c.click("이 생리 기록 삭제")
    c.check("text_visible", "이 생리 기록을 삭제할까요?")
    c.click('[role=dialog] button:text-is("삭제")')
    c.check("attribute", cell(start), "aria-label=" + label(start, []))
    c.click("[role=status] button")                      # 실행 취소 toast
    c.check("attribute", cell(start), "aria-label=" + label(start, ["생리 기록"]))

    c.case("CC-18", "medium")                            # ending the current period
    c.goto_month(start, TODAY)
    c.click("[aria-current=date]")
    c.click("이 날 생리 종료")
    c.click("[aria-current=date]")
    c.check("text_visible", f"{md(TODAY)} 종료")
    c.click("완료")
    write("cc_periods", c)


def stats() -> None:
    c = Case()
    a = TODAY - timedelta(29)
    b = a - timedelta(31)
    d = b - timedelta(28)
    cycles = [29, 31, 28]                                # today-a, a-b, b-d
    avg = sum(cycles) / 3
    mean = avg
    sd = (sum((x - mean) ** 2 for x in cycles) / len(cycles)) ** 0.5       # population σ (observed)
    c.case("CC-19", "high")
    c.fresh()
    c.begin("오늘")
    here = TODAY
    for target in (a, b, d):
        c.goto_month(here, target)
        c.click(cell(target))
        c.click("이 날 생리 시작")
        here = target
    c.click("통계")
    c.check("text_visible", f"{avg:.1f}일")                          # 29.3일
    c.check("text_visible", f"{min(cycles)} ~ {max(cycles)}일")     # 28 ~ 31일
    c.check("text_visible", f"±{sd:.1f}일")                         # ±1.2일
    c.check("text_visible", "6.0일")                                  # each created period: 6 days
    c.check("text_visible", "기록한 주기 3번")
    c.click("캘린더")
    c.check("text_visible", f"다음 생리까지 {round(avg)}일")
    write("cc_stats", c)


def settings(fixtures: Path) -> None:
    c = Case()
    fixtures.mkdir(parents=True, exist_ok=True)
    (fixtures / "notjson.json").write_text("{broken", encoding="utf-8")
    (fixtures / "wrongapp.json").write_text('{"app":"other","version":1,"data":{}}', encoding="utf-8")
    (fixtures / "valid.json").write_text(json.dumps({
        "app": "couple_cycle", "version": 1, "exportedAt": TODAY.isoformat() + "T00:00:00.000Z",
        "data": {"periods": [{"start": (TODAY - timedelta(60)).isoformat(),
                              "end": (TODAY - timedelta(55)).isoformat()}],
                 "records": {}, "defaultCycle": 29, "defaultPeriod": 6},
    }), encoding="utf-8")

    c.case("CC-20", "medium")                            # purpose mode + theme
    c.fresh()
    c.begin("오늘")
    c.click("설정")
    c.click("피임 중")
    c.check("attribute", "피임 중", "aria-checked=true")
    c.click("다크")
    c.check("attribute", "html[data-theme]", "data-theme=dark")
    c.click("뒤로")
    c.check("text_visible", "임신 주의")                 # legend wording in contraception mode

    c.case("CC-22", "medium")                            # backup file out, bad files rejected
    c.click("설정")
    c.download("백업 파일 저장", ".json", 100)
    c.upload("input[type=file]", str(fixtures / "notjson.json"))
    c.check("text_visible", "JSON 형식이 아니에요")
    c.upload("input[type=file]", str(fixtures / "wrongapp.json"))
    c.check("text_visible", "이 앱에서 만든 백업 파일이 아니에요")
    c.upload("input[type=file]", str(fixtures / "valid.json"))
    c.check("text_visible", "백업을 복원할까요?")
    c.check("text_visible", "생리 기록 1건, 일별 기록 0건")
    c.click('[role=dialog] button:text-is("취소")')      # cancel → data untouched
    c.check("text_hidden", "백업을 복원할까요?")

    c.case("CC-23", "high")                              # delete all: cancel keeps, confirm wipes
    c.click("모든 데이터 삭제")
    c.check("text_visible", "모든 데이터를 삭제할까요?")
    c.click('[role=dialog] button:text-is("취소")')
    c.check("text_hidden", "모든 데이터를 삭제할까요?")
    c.reload()
    c.check("text_visible", "생리 1일째")                # cancelled → data still there
    c.click("설정")
    c.click("모든 데이터 삭제")
    c.click('[role=dialog] button:text-is("삭제")')
    c.reload()
    c.check("text_visible", "처음 오셨네요")             # confirmed → first-run state

    lock = 'button[role=switch][aria-label="앱 잠금"]'
    c.case("CC-21", "high")                              # app lock (last: it persists in its own key)
    c.begin("오늘")
    c.click("설정")
    c.click(lock)
    c.check("text_visible", "사용할 PIN 4자리")
    c.keypad("1234")
    c.check("text_visible", "한 번 더 입력해 주세요")
    c.keypad("4321")                                     # mismatch
    c.check("text_visible", "PIN이 달라요")
    c.check("attribute", lock, "aria-checked=false")
    c.wait(800)      # the pad ignores keys for a moment after a mismatch (observed ~ <0.9s)
    c.keypad("1234")
    c.check("text_visible", "한 번 더 입력해 주세요")   # state-based wait: the pad switches to confirm
    c.keypad("1234")
    c.check("attribute", lock, "aria-checked=true")
    c.reload()
    c.check("text_visible", "PIN을 입력해 주세요")
    c.keypad("0000")
    c.check("text_visible", "남은 횟수 4")
    c.keypad("1234")
    c.check("text_hidden", "PIN을 입력해 주세요")
    c.click("설정")                                      # the content sits behind the lock in the DOM,
    c.check("text_visible", "위험 구역")                 # so only a working click proves it is unlocked
    write("cc_settings", c)


def share_and_layout() -> None:
    c = Case()
    c.case("CC-24", "low")                               # display name: limit + persistence
    c.fresh()
    c.begin("오늘")
    c.click("공유")
    c.check("attribute", "내 이름", "maxlength=20")
    c.type("내 이름", "홍길동")
    c.press("내 이름", "Tab")                            # observed: saved on blur, not while typing
    c.reload()
    c.click("공유")
    c.check("value_is", "내 이름", "홍길동")
    c.type("내 이름", "가" * 25)
    c.check("value_is", "내 이름", "가" * 20)

    c.case("CC-25", "low")                               # narrow screen keeps the main controls
    c.click("캘린더")
    c.viewport(width=360, height=640)
    for name in ("캘린더", "통계", "공유", "+ 오늘 기록", "설정"):
        c.check("element_visible", name)
    c.check("element_visible", "[aria-current=date]")
    c.viewport(reset=True)
    write("cc_share_layout", c)


if __name__ == "__main__":
    onboarding()
    forecast()
    calendar()
    records()
    periods()
    stats()
    settings(OUT / "couple_cycle_fixtures")
    share_and_layout()
    print(f"today={TODAY} → {OUT}")
