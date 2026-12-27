"""analyze_page + case seeds + /ui-explore.

Pure seed-rule tests run in the fast lane; the collection tests drive a real
browser against tests/fixtures/analyze_form.html (auto-marked via ``session``).
"""
from __future__ import annotations

import json

from conftest import fixture_url

from blackbox_mcp.testing import casegen


def _field(**kw):
    base = {"tag": "input", "type": "text", "label": "필드", "required": False,
            "disabled": False, "suggested_selector": "role=textbox name=필드"}
    base.update(kw)
    return base


def _seeds(*forms, **extra):
    return casegen.derive_case_seeds({"forms": list(forms), **extra})


def _titles(seeds):
    return [s["title"] for s in seeds]


# ── seed rules (pure) ────────────────────────────────────────────────────
def test_required_fields_yield_missing_cases_with_selectors():
    form = {"name": "f", "fields": [_field(label="이메일", type="email", required=True,
                                           suggested_selector="testid=email")],
            "submit": [{"text": "가입"}]}
    seeds = _seeds(form)
    cats = {s["category"] for s in seeds}
    assert {"happy_path", "required", "format"} <= cats
    miss = [s for s in seeds if "'이메일'만 비우고" in s["title"]][0]
    assert miss["priority"] == "high" and miss["selector"] == "testid=email"
    assert any("모두 비우고" in t for t in _titles(seeds))


def test_no_required_means_no_required_cases():
    seeds = _seeds({"name": "f", "fields": [_field()], "submit": []})
    assert not [s for s in seeds if s["category"] == "required"]


def test_boundary_seeds_carry_concrete_examples():
    form = {"name": "f", "submit": [], "fields": [
        _field(label="나이", type="number", min="14", max="120"),
        _field(label="코드", maxlength=5, minlength=2),
        _field(label="우편", pattern="[0-9]{5}")]}
    seeds = {s["title"]: s for s in _seeds(form)}
    age = next(s for t, s in seeds.items() if "범위 경계" in t)
    assert age["examples"] == ["13 (min-1)", "14 (min)", "120 (max)", "121 (max+1)"]
    assert any("최대 길이 5자" in t for t in seeds)
    assert any("최소 길이 2자" in t for t in seeds)
    assert any("pattern 위반" in t for t in seeds)


def test_login_form_gets_bad_credentials_but_signup_gets_password_policy():
    login = {"name": "login", "submit": [], "fields": [
        _field(label="아이디"), _field(label="비번", type="password")]}
    signup = {"name": "signup", "submit": [], "fields": [
        _field(label="아이디"), _field(label="이메일", type="email"),
        _field(label="비번", type="password"), _field(label="비번 확인", type="password")]}
    assert any("잘못된 자격증명" in t for t in _titles(_seeds(login)))
    assert not any("비밀번호 정책" in t for t in _titles(_seeds(login)))
    s = _seeds(signup)
    assert not any("잘못된 자격증명" in t for t in _titles(s))
    pol = [x for x in s if "비밀번호 정책" in x["title"]][0]
    assert "확인 칸" in pol["hint"]        # two password fields → mismatch hint


def test_secret_hint_is_about_env_vars():
    form = {"name": "l", "submit": [], "fields": [_field(type="password")]}
    happy = [s for s in _seeds(form) if s["category"] == "happy_path"][0]
    assert "${ENV_VAR}" in happy["hint"]


def test_select_with_blank_first_option_and_file_input():
    form = {"name": "f", "submit": [], "fields": [
        _field(tag="select", type="", label="도시",
               options=[{"value": "", "text": "선택"}, {"value": "a", "text": "A"}]),
        _field(type="file", label="증빙", accept=".pdf")]}
    t = _titles(_seeds(form))
    assert any("도시' 기본(미선택)" in x for x in t)
    assert any("각 옵션 선택" in x for x in t)
    up = [s for s in _seeds(form) if "업로드" in s["title"]][0]
    assert ".pdf" in up["hint"]


def test_free_text_special_char_cases_are_aggregated_not_per_field():
    form = {"name": "f", "submit": [], "fields": [
        _field(label="a"), _field(label="b"), _field(label="c")]}
    s = [x for x in _seeds(form) if "공백만/특수문자" in x["title"]]
    assert len(s) == 1 and "3개" in s[0]["title"]


def test_disabled_fields_are_ignored():
    form = {"name": "f", "submit": [], "fields": [_field(required=True, disabled=True)]}
    assert _seeds(form) == [x for x in _seeds(form) if x["category"] == "health"]


def test_pseudo_form_skips_duplicate_submit():
    pseudo = {"name": "(form 밖 입력)", "pseudo": True, "submit": [],
              "fields": [_field(type="search", label="검색")]}
    t = _titles(_seeds(pseudo))
    assert not any("연타" in x for x in t)
    assert any("동작" in x for x in t)
    real = {"name": "f", "submit": [{"text": "저장"}], "fields": [_field()]}
    assert any("연타" in x for x in _titles(_seeds(real)))


def test_non_form_seeds_from_links_tables_modals_iframes_signals():
    seeds = _seeds(
        links=[{"kind": "link", "same_origin": True, "text": "약관", "href": "/t"},
               {"kind": "link", "same_origin": False, "target_blank": True, "text": "외부"},
               {"kind": "link", "same_origin": True, "download": True, "text": "PDF"},
               {"kind": "anchor", "same_origin": True, "text": "top"}],
        tables=[{"caption": "주문", "headers": ["a"], "rows": 2}],
        dialogs=[{"tag": "dialog"}], iframes=[{"src": "/w"}],
        load_signals={"console_errors": ["boom"], "network_errors": []},
        images={"total": 2, "missing_alt": 1})
    t = " | ".join(_titles(seeds))
    for needle in ("내부 링크 1개", "새 탭", "다운로드 링크", "[주문] 표", "모달", "iframe 1개",
                   "콘솔/네트워크", "alt 없는"):
        assert needle in t, needle
    boom = [s for s in seeds if "콘솔" in s["title"]][0]
    assert boom["priority"] == "high" and "boom" in boom["examples"][0]


def test_ordering_ids_and_summary():
    form = {"name": "f", "fields": [_field(label="이메일", type="email", required=True)],
            "submit": [{"text": "s"}]}
    seeds = _seeds(form, images={"missing_alt": 1})
    assert [s["id"] for s in seeds] == [f"TC-{i:02d}" for i in range(1, len(seeds) + 1)]
    order = {"high": 0, "medium": 1, "low": 2}
    pri = [order[s["priority"]] for s in seeds]
    assert pri == sorted(pri)                     # high → medium → low
    summ = casegen.summarize_seeds(seeds)
    assert summ["total"] == len(seeds) and summ["by_priority"]["high"] >= 1


def test_seed_count_is_capped():
    fields = [_field(label=f"f{i}", required=True, maxlength=3, type="email")
              for i in range(40)]
    seeds = _seeds({"name": "big", "fields": fields, "submit": []})
    assert len(seeds) == 60 and casegen.summarize_seeds(seeds)["truncated"] is True


def test_empty_analysis_still_returns_baseline_health_seed():
    assert [s["category"] for s in _seeds()] == ["health"]


# ── analyze_page against a real page ─────────────────────────────────────
async def test_analyze_page_collects_constraints_and_seeds(session):
    from blackbox_mcp.tools.analyze import analyze_page

    r = await analyze_page(fixture_url("analyze_form.html"))
    assert r["ok"] and r["title"] == "회원가입" and r["lang"] == "ko"

    signup = next(f for f in r["forms"] if f.get("id") == "signup")
    by = {f["label"]: f for f in signup["fields"] if f["label"]}
    assert by["이메일"]["required"] and by["이메일"]["type"] == "email"
    assert by["이메일"]["suggested_selector"] == "testid=email"
    pw = by["비밀번호"]
    assert pw["minlength"] == 8 and pw["maxlength"] == 20 and pw["type"] == "password"
    assert by["나이"]["min"] == "14" and by["나이"]["max"] == "120"
    assert by["우편번호"]["pattern"] == "[0-9]{5}"
    assert [o["value"] for o in by["도시"]["options"]] == ["", "seoul", "busan"]
    assert by["증빙"]["accept"] == ".pdf,.png"
    assert by["약관에 동의합니다"]["required"]
    assert signup["submit"][0]["text"] == "가입하기"

    assert r["tables"][0]["headers"] == ["번호", "상품"] and r["tables"][0]["rows"] == 2
    assert [h["text"] for h in r["headings"]][:2] == ["회원가입", "기본 정보"]
    assert r["iframes"][0]["name"] == "widget"
    assert r["dialogs"][0]["visible"] is False
    kinds = {l["text"]: l for l in r["links"]}
    assert kinds["외부"]["target_blank"] and not kinds["외부"]["same_origin"]
    assert kinds["가이드 PDF"]["download"] and kinds["맨 위로"]["kind"] == "anchor"
    assert r["images"] == {"total": 2, "missing_alt": 1}
    assert r["landmarks"] == {"nav": True, "main": True, "header": True, "footer": True}
    assert any("초기화 실패" in e for e in r["load_signals"]["console_errors"])
    assert "회원가입" in r["text_excerpt"]

    # fields outside any <form> are analysed as a pseudo-form
    assert any(f.get("pseudo") for f in r["forms"])
    assert r["seed_summary"]["total"] == len(r["case_seeds"]) > 10
    assert any("비밀번호 정책" in s["title"] for s in r["case_seeds"])


async def test_analyze_page_is_read_only_and_never_returns_values(session):
    """Hidden CSRF tokens / typed text must not leak, and nothing is mutated."""
    from blackbox_mcp.tools.analyze import analyze_page

    await session.page.goto(fixture_url("analyze_form.html"))
    await session.page.fill("#em", "typed@secret.test")
    url_before = session.page.url
    r = await analyze_page()                       # no url → analyse current page
    blob = json.dumps(r, ensure_ascii=False)
    assert "SECRET-TOKEN-123" not in blob          # <input type=hidden value=…>
    assert "typed@secret.test" not in blob         # a value the user typed
    assert session.page.url == url_before
    assert await session.page.input_value("#em") == "typed@secret.test"


async def test_file_input_selector_is_not_role_based(session):
    """<input type=file> has no ARIA role (measured), so role=textbox would
    match nothing; the suggestion must be a css selector that does match."""
    from blackbox_mcp.browser.locator import resolve
    from blackbox_mcp.tools.analyze import analyze_page

    r = await analyze_page(fixture_url("analyze_form.html"))
    f = next(x for fm in r["forms"] for x in fm["fields"] if x["type"] == "file")
    assert f["suggested_selector"] == "css=#doc"
    loc, _ = await resolve(session.root, f["suggested_selector"])
    assert await loc.count() == 1


async def test_analyze_page_reports_navigation_failure(session):
    from blackbox_mcp.tools.analyze import analyze_page

    r = await analyze_page("http://127.0.0.1:1/")   # connection refused
    assert r["ok"] is False and r["error"]


async def test_analyze_page_inside_an_iframe(session):
    from blackbox_mcp.tools.analyze import analyze_page

    await session.page.set_content(
        '<iframe name="w" srcdoc="<form><input type=email required aria-label=메일>'
        '<button>go</button></form>"></iframe>')
    session.set_frame("iframe[name=w]")
    r = await analyze_page()
    assert r["frame"] == "iframe[name=w]"
    assert r["forms"][0]["fields"][0]["required"] is True


# ── registration / prompt ────────────────────────────────────────────────
def test_tool_and_prompt_are_registered_and_cross_referenced():
    import blackbox_mcp.tools as tools
    tools._import_all()
    from blackbox_mcp.tools import _prompts
    from blackbox_mcp.tools._registry import _PENDING, _PENDING_PROMPTS

    assert "analyze_page" in {p.name or p.fn.__name__ for p in _PENDING}
    assert "ui-explore" in {p.name for p in _PENDING_PROMPTS}
    assert "analyze_page" in _prompts._only()


def test_ui_explore_prompt_enforces_the_approval_gate():
    import blackbox_mcp.tools as tools
    tools._import_all()
    from blackbox_mcp.tools import _prompts

    ask = _prompts.ui_explore("http://x", focus="가입")
    assert "analyze_page('http://x')" in ask and "가입" in ask
    assert "승인" in ask and "실행하지 마" in ask          # approval gate present
    assert "validate_scenario" in ask and "run_scenario" in ask
    assert "되돌릴 수 없는" in ask                        # irreversible actions excluded
    auto = _prompts.ui_explore("http://x", mode="auto")
    assert "실행하지 마" not in auto and "mode=auto" in auto
    assert "되돌릴 수 없는" in auto                        # still excluded in auto mode
