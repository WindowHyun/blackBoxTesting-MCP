"""check_accessibility — audit the CURRENT page for accessibility defects.

Uses axe-core (WCAG 2.x rules: contrast, labels, names, ARIA…) when the optional
extra ``ui-blackbox-mcp[a11y]`` (or ``AXE_JS``) is present; otherwise a small
three-rule heuristic, and the result says so. Read-only observation — not
recorded as a flow step; the final report's accessibility section is produced
by ``save_report``/``run_scenario`` regardless.
"""
from __future__ import annotations

from ..browser import get_session
from ..testing import a11y
from ._registry import tool

_IMPACTS = ("critical", "serious", "moderate", "minor")
_MATCHES_JS = "s => { try { return !!document.querySelector(s) } catch (e) { return false } }"


@tool(description="Audit the current page for accessibility defects (WCAG 2.x via axe-core "
                  "when installed: contrast, form labels, image alt, link/button names, "
                  "ARIA…). selector (CSS) scopes the audit to part of the page; tags overrides "
                  "the rule set (e.g. ['wcag2a','wcag2aa','best-practice']). Returns "
                  "findings worst-first with impact, rule id, target element and a help "
                  "URL. Findings are informational — they never fail a test by themselves.")
async def check_accessibility(selector: str | None = None,
                              tags: list[str] | None = None) -> dict:
    session = await get_session()
    # axe throws on such a selector and the audit would fall back to another scope.
    if selector and not await session.page.evaluate(_MATCHES_JS, selector):
        return {"ok": False, "error": f"selector '{selector}'에 맞는 요소가 없습니다 (CSS 선택자만 됩니다)."}
    findings, engine = await a11y.audit(session.page, tags=tags, selector=selector)
    by_impact = {k: sum(1 for f in findings if f.get("impact") == k) for k in _IMPACTS}
    out: dict = {"ok": True, "engine": engine, "url": session.page.url,
                 "total": len(findings),
                 "by_impact": {k: v for k, v in by_impact.items() if v},
                 "findings": findings}
    if engine == "heuristic":
        out["note"] = ("axe-core가 없어 간이 점검(3개 규칙)만 실행했습니다 — 대비·ARIA·랜드마크 등은 "
                       "검사되지 않았으므로 '발견 0건'이 '접근성 문제 없음'을 뜻하지 않습니다. "
                       "pip install \"ui-blackbox-mcp[a11y]\" 또는 AXE_JS=<axe.min.js 경로>")
    elif session.page.url.startswith("about:"):
        out["note"] = "빈 페이지(about:blank)라 점검하지 않았습니다 — 먼저 navigate 하세요"
    return out
