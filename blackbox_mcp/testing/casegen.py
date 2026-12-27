"""Test-case seeds derived from a page analysis (pure — no browser, no MCP SDK).

The MCP server has no LLM, so it cannot "design test cases" by itself. What it
CAN do deterministically is read the constraints the page already declares
(``required``, ``type=email``, ``pattern``, ``min``/``max``/``maxlength``,
select options, ``accept`` …) and turn each one into the question a QA engineer
would ask: *what happens when this is violated?* Those questions are the
**case seeds** returned by ``analyze_page``. The host LLM (Claude) turns the
seeds into concrete steps and expected results, shows the list to the user, and
only then runs it (see the ``/ui-explore`` prompt).

A seed is deliberately NOT a runnable step: the server cannot know a valid
value for a field or the exact wording of the app's error message. Each seed
carries a plain-language ``hint`` saying how to probe it and what evidence to
read, and ``selector`` where one is derivable. Expected results must be
grounded in what the page actually shows (observe first, then assert).

Categories (stable vocabulary — the prompt and reports rely on it):
  happy_path · required · format · boundary · state · navigation · health
"""
from __future__ import annotations

from typing import Any

# Priorities follow how likely/costly the failure is in a real product.
HIGH, MEDIUM, LOW = "high", "medium", "low"

# input types that carry a built-in format check in the browser.
_FORMAT_TYPES = {
    "email": ("이메일 형식이 아닌 값", ["abc", "a@", "@b.com", "a b@c.com"]),
    "url": ("URL 형식이 아닌 값", ["abc", "http//x", "://x"]),
    "tel": ("전화번호 형식이 아닌 값", ["abc", "12-"]),
}
_NUMERIC_TYPES = {"number", "range", "date", "datetime-local", "month", "week", "time"}
# input types that are free text (the ones where "empty" and "too long" apply).
_TEXTUAL = {"text", "search", "email", "url", "tel", "password", "textarea", "number", ""}

_MAX_SEEDS = 60


def _label(field: dict) -> str:
    return (field.get("label") or field.get("placeholder") or field.get("name")
            or field.get("id") or field.get("tag") or "field")


def _sel(field: dict) -> str | None:
    return field.get("suggested_selector")


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


class _Builder:
    def __init__(self) -> None:
        self.seeds: list[dict] = []

    def add(self, category: str, priority: str, title: str, hint: str, *,
            form: str | None = None, field: dict | None = None,
            examples: list[str] | None = None) -> None:
        seed: dict[str, Any] = {"category": category, "priority": priority,
                                "title": title, "hint": hint}
        if form:
            seed["form"] = form
        if field is not None:
            seed["field"] = _label(field)
            if _sel(field):
                seed["selector"] = _sel(field)
        if examples:
            seed["examples"] = examples
        self.seeds.append(seed)


def _form_name(form: dict, idx: int) -> str:
    return (form.get("name") or form.get("id") or form.get("testid")
            or form.get("action") or f"form#{idx}")


def _seeds_for_form(b: _Builder, form: dict, idx: int) -> None:
    fname = _form_name(form, idx)
    fields = [f for f in form.get("fields", []) if not f.get("disabled")]
    if not fields:
        return
    pseudo = bool(form.get("pseudo"))   # inputs outside any <form> (SPA style)
    pw_fields = [f for f in fields if f.get("type") == "password"]
    has_password = bool(pw_fields)
    # A login form is small: one password and at most a couple of other inputs.
    # (A signup form has more fields / a password confirmation — different cases.)
    is_login = len(pw_fields) == 1 and len(fields) <= 3
    submit = (form.get("submit") or [{}])[0].get("text") or "제출"

    b.add("happy_path", HIGH, f"[{fname}] 유효한 값으로 " + ("동작" if pseudo else "제출"),
          ("값을 입력하고 실행(Enter/버튼)한 뒤, " if pseudo else
           f"모든 필수 필드에 유효한 값을 넣고 '{submit}'을 누른 뒤, ")
          + "성공을 보여주는 증거(URL 변경·성공 문구·목록 반영)를 단언한다."
          + (" 비밀번호 등 비밀값은 ${ENV_VAR}로 주입한다." if has_password else ""),
          form=fname)

    required = [f for f in fields if f.get("required")]
    if required:
        b.add("required", HIGH, f"[{fname}] 필수 필드를 모두 비우고 제출",
              "아무것도 입력하지 않고 제출 → 제출이 막히고(URL 불변) 필수 안내가 "
              "나타나는지 확인. 안내 문구는 먼저 관찰한 뒤 그대로 단언한다.",
              form=fname)
    for f in required:
        if f.get("type") in ("checkbox", "radio"):
            b.add("required", MEDIUM, f"[{fname}] '{_label(f)}' 미체크 상태로 제출",
                  "필수 체크/선택을 하지 않고 제출 → 막히는지 확인(약관 동의 등).",
                  form=fname, field=f)
        else:
            b.add("required", HIGH, f"[{fname}] '{_label(f)}'만 비우고 제출",
                  "다른 필드는 유효하게 채우고 이 필드만 비운다 → 이 필드에 대한 "
                  "오류가 나는지(다른 필드 오류와 섞이지 않는지) 확인.",
                  form=fname, field=f)

    free_text: list[dict] = []
    for f in fields:
        ftype = (f.get("type") or "").lower()
        label = _label(f)

        if ftype in _FORMAT_TYPES:
            desc, examples = _FORMAT_TYPES[ftype]
            b.add("format", HIGH, f"[{fname}] '{label}'에 {desc}",
                  f"type={ftype} 필드에 잘못된 형식을 넣고 제출 → 거부되는지, "
                  "오류가 어디에 어떤 문구로 나오는지 확인.",
                  form=fname, field=f, examples=examples)
        if f.get("pattern"):
            b.add("format", MEDIUM, f"[{fname}] '{label}'에 pattern 위반 값",
                  f"pattern={f['pattern']!r}에 맞지 않는 값과 맞는 값을 각각 넣어 "
                  "경계를 확인한다.", form=fname, field=f)

        if f.get("maxlength") is not None and ftype in _TEXTUAL:
            n = f["maxlength"]
            b.add("boundary", MEDIUM, f"[{fname}] '{label}' 최대 길이 {n}자 경계",
                  f"{n}자와 {n + 1}자를 입력해 실제로 입력된 값(잘림 여부)과 검증 "
                  "메시지를 확인. 한 번에 값을 넣는 type은 키 입력 제한을 우회할 수 "
                  "있으니 type_keys로도 확인한다.", form=fname, field=f,
                  examples=[f"{n}자", f"{n + 1}자"])
        if f.get("minlength") is not None and ftype in _TEXTUAL:
            n = f["minlength"]
            b.add("boundary", MEDIUM, f"[{fname}] '{label}' 최소 길이 {n}자 경계",
                  f"{n - 1}자(거부 기대)와 {n}자(허용 기대)를 비교한다.",
                  form=fname, field=f, examples=[f"{max(n - 1, 0)}자", f"{n}자"])
        if ftype in _NUMERIC_TYPES and (f.get("min") not in (None, "")
                                         or f.get("max") not in (None, "")):
            lo, hi = f.get("min"), f.get("max")
            ex: list[str] = []
            lo_n, hi_n = _num(lo), _num(hi)
            if ftype in ("number", "range"):
                if lo_n is not None:
                    ex += [f"{lo_n - 1:g} (min-1)", f"{lo_n:g} (min)"]
                if hi_n is not None:
                    ex += [f"{hi_n:g} (max)", f"{hi_n + 1:g} (max+1)"]
            else:
                ex = [str(v) for v in (lo, hi) if v not in (None, "")]
            b.add("boundary", MEDIUM, f"[{fname}] '{label}' 범위 경계 (min={lo}, max={hi})",
                  "경계 안/밖 값을 넣어 어디서부터 거부되는지 확인한다.",
                  form=fname, field=f, examples=ex or None)

        if ftype in _TEXTUAL and ftype != "password" and f.get("tag") != "select":
            free_text.append(f)

        if f.get("tag") == "select":
            opts = f.get("options") or []
            first_empty = bool(opts) and not (opts[0].get("value") or "").strip()
            if first_empty:
                b.add("required", MEDIUM, f"[{fname}] '{label}' 기본(미선택) 상태로 제출",
                      f"첫 옵션 '{opts[0].get('text')}'은 값이 비어 있다 — 선택하지 않고 "
                      "제출했을 때 막히는지 확인.", form=fname, field=f)
            if len(opts) > 1:
                b.add("state", LOW, f"[{fname}] '{label}'의 각 옵션 선택",
                      f"옵션 {len(opts)}개를 하나씩 선택해 선택 직후 화면/값이 맞게 "
                      "바뀌는지(종속 필드·가격 등) 확인.", form=fname, field=f)
        if ftype == "file":
            acc = f.get("accept")
            b.add("boundary", MEDIUM, f"[{fname}] '{label}' 업로드 파일 검증",
                  (f"accept={acc!r} 밖의 확장자, " if acc else "")
                  + "빈 파일, 큰 파일을 올려 거부/안내가 나는지 확인.",
                  form=fname, field=f)

    if free_text:
        names = ", ".join(f"'{_label(f)}'" for f in free_text[:4])
        more = f" 외 {len(free_text) - 4}개" if len(free_text) > 4 else ""
        b.add("boundary", LOW, f"[{fname}] 자유 입력 {len(free_text)}개에 공백만/특수문자/긴 값",
              f"{names}{more}에 공백만, `<script>`·따옴표 같은 특수문자, 수백 자를 넣어 → "
              "화면이 깨지거나 미처리 JS 예외(콘솔)가 나지 않는지, 값이 이스케이프되어 "
              "표시되는지 확인한다.", form=fname,
              examples=["   ", "<b>x</b>", "'\"; --", "(수백 자 길이의 문자열)"])

    if is_login:
        b.add("required", HIGH, f"[{fname}] 잘못된 자격증명으로 제출",
              "존재하지 않는 계정/틀린 비밀번호 → 로그인되지 않고 URL이 유지되며 "
              "오류 문구가 나는지 확인(계정 존재 여부를 노출하지 않는 문구인지도).",
              form=fname)
    elif has_password:
        b.add("format", HIGH, f"[{fname}] 비밀번호 정책 위반 값",
              "너무 짧은 값·숫자만·공백 포함 등 약한 비밀번호로 제출 → 거부되고 정책 "
              "안내가 나는지 확인."
              + (" 비밀번호 확인 칸이 있으면 서로 다른 값도 넣어본다." if len(pw_fields) > 1 else ""),
              form=fname)

    if not pseudo:
        b.add("state", LOW, f"[{fname}] 제출 버튼 연타(중복 제출)",
              "유효한 값으로 제출 버튼을 빠르게 두 번 누른다 → 항목이 두 번 생성되거나 "
              "오류가 나지 않는지 확인(요청 수·목록 건수).", form=fname)


def derive_case_seeds(analysis: dict) -> list[dict]:
    """Turn an ``analyze_page`` result into ordered case seeds with ids.

    Order: the page's forms first (highest value), then non-form concerns, with
    ``high`` priority seeds before ``medium`` before ``low`` inside the final
    list. Capped so a huge page cannot flood the host LLM's context.
    """
    b = _Builder()
    for i, form in enumerate(analysis.get("forms") or [], start=1):
        _seeds_for_form(b, form, i)

    links = analysis.get("links") or []
    internal = [lk for lk in links if lk.get("kind") == "link" and lk.get("same_origin")
                and not lk.get("target_blank") and not lk.get("download")]
    if internal:
        b.add("navigation", MEDIUM, f"내부 링크 {len(internal)}개가 모두 정상 응답",
              "각 링크를 열어 4xx/5xx 없이 이동하고 제목/주요 요소가 있는지 확인"
              "(navigate는 HTTP ≥400을 실패로 판정한다). 개수가 많으면 대표 몇 개만.",
              examples=[lk.get("text") or lk.get("href") for lk in internal[:5]])
    blank = [lk for lk in links if lk.get("target_blank")]
    if blank:
        b.add("navigation", LOW, f"새 탭으로 열리는 링크 {len(blank)}개",
              "expect_popup으로 클릭 후 올바른 URL이 열리는지 확인한다.",
              examples=[lk.get("text") or lk.get("href") for lk in blank[:5]])
    downloads = [lk for lk in links if lk.get("download")]
    if downloads:
        b.add("navigation", MEDIUM, f"다운로드 링크 {len(downloads)}개",
              "expect_download로 파일명/확장자/최소 크기를 확인한다.",
              examples=[lk.get("text") or lk.get("href") for lk in downloads[:5]])

    for t in analysis.get("tables") or []:
        name = t.get("caption") or t.get("testid") or "표"
        b.add("state", LOW, f"[{name}] 표 헤더·행 수 확인",
              f"헤더 {t.get('headers')} 와 데이터 행 {t.get('rows')}건이 기대와 같은지 "
              "(assert count)·빈 상태 문구가 있는지 확인.")

    modals = [d for d in analysis.get("dialogs") or []]
    if modals:
        b.add("state", MEDIUM, f"모달/다이얼로그 {len(modals)}개 열기·닫기",
              "여는 동작 → 내용 확인 → 닫기(버튼/ESC/바깥 클릭) 후 배경이 다시 "
              "조작 가능한지 확인.")
    if analysis.get("iframes"):
        b.add("state", MEDIUM, f"iframe {len(analysis['iframes'])}개 내부 동작",
              "이 분석은 iframe 안을 보지 못한다 — switch_frame으로 들어가 다시 "
              "analyze_page를 호출한다.", examples=[
                  f.get("src") or f.get("name") or f.get("id") for f in analysis["iframes"][:3]])

    sig = analysis.get("load_signals") or {}
    if sig.get("console_errors") or sig.get("network_errors"):
        b.add("health", HIGH, "페이지 로드 시점의 콘솔/네트워크 에러",
              "분석 중 이미 관측된 에러가 있다 — 재현 조건과 영향(기능이 깨지는지)을 "
              "확인하고 get_console_logs/get_network_errors로 증거를 수집한다.",
              examples=[str(e)[:80] for e in
                        (sig.get("console_errors") or [])[:2]
                        + (sig.get("network_errors") or [])[:2]])
    imgs = analysis.get("images") or {}
    if imgs.get("missing_alt"):
        b.add("health", LOW, f"alt 없는 이미지 {imgs['missing_alt']}개",
              "접근성 결함 — 리포트의 a11y 발견사항으로 남기거나 단언한다.")
    b.add("health", LOW, "새로고침/뒤로가기 후 화면 상태 유지",
          "주요 동작 후 reload·뒤로가기 → 화면이 깨지거나 입력/상태가 의도와 다르게 "
          "남지 않는지 확인.")

    order = {HIGH: 0, MEDIUM: 1, LOW: 2}
    seeds = sorted(b.seeds, key=lambda s: order.get(s["priority"], 3))  # stable
    seeds = seeds[:_MAX_SEEDS]
    for n, s in enumerate(seeds, start=1):
        s["id"] = f"TC-{n:02d}"
    return seeds


def summarize_seeds(seeds: list[dict]) -> dict[str, Any]:
    by_cat: dict[str, int] = {}
    by_pri: dict[str, int] = {}
    for s in seeds:
        by_cat[s["category"]] = by_cat.get(s["category"], 0) + 1
        by_pri[s["priority"]] = by_pri.get(s["priority"], 0) + 1
    return {"total": len(seeds), "by_category": by_cat, "by_priority": by_pri,
            "truncated": len(seeds) >= _MAX_SEEDS}
