"""analyze_page — read the screen's STRUCTURE and CONSTRAINTS, then seed test cases.

Why this tool exists: ``generate_scenario`` lists clickable/typable elements, but
a tester designs cases from what the page *declares* — which fields are required,
what format they enforce, their length/number limits, the select options, what
links and tables are there, whether a modal or an iframe is hiding more UI. This
collects exactly that (read-only: it never types, clicks or submits, and never
reads field values, so nothing a user typed — or a password — is returned).

The server has no LLM, so it stops at **case seeds** (see ``testing/casegen``):
deterministic "what happens when this constraint is violated?" prompts. The host
LLM turns them into steps and expected results — the ``/ui-explore`` prompt
drives that flow, including asking the user to approve the case list first.

Scope: the current frame (``switch_frame`` first for iframe content); open shadow
roots are not traversed.
"""
from __future__ import annotations

from ..browser import get_session
from ..testing import casegen
from ..testing.secrets import mask_value, names_a_credential
from ._dom import TEXT_OF_JS
from ._registry import tool
from .generate import _suggest_selector
from .navigate import navigate

_ANALYZE_JS = """
(body, limit) => {""" + TEXT_OF_JS + """
  const doc = body.ownerDocument, win = doc.defaultView;
  const txt = (s) => (s || '').replace(/\\s+/g, ' ').trim();
  const cut = (s, n) => { s = txt(s); return s.length > n ? s.slice(0, n - 1) + '…' : s; };
  const visible = (el) => {
    const st = win.getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 || r.height > 0;
  };
  const labelOf = (el) => {
    const aria = el.getAttribute('aria-label'); if (aria) return cut(aria, 60);
    const by = el.getAttribute('aria-labelledby');
    if (by) {
      const t = by.split(/\\s+/).map(i => doc.getElementById(i)).filter(Boolean)
        .map(textOf).join(' ');
      if (txt(t)) return cut(t, 60);
    }
    if (el.id) {
      const l = doc.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (l) return cut(textOf(l), 60);
    }
    const wrap = el.closest('label'); if (wrap) return cut(textOf(wrap), 60);
    return '';
  };
  const num = (v) => (v === null || v === '' || isNaN(Number(v))) ? null : Number(v);
  const SKIP = new Set(['hidden', 'submit', 'button', 'reset', 'image']);
  const fieldOf = (el) => {
    const tag = el.tagName.toLowerCase();
    const type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '';
    const f = {
      tag, type: type || (tag === 'textarea' ? 'textarea' : ''), id: el.id || null,
      name: el.getAttribute('name') || null, testid: el.getAttribute('data-testid') || null,
      label: labelOf(el), placeholder: el.getAttribute('placeholder') || null,
      required: el.required === true || el.getAttribute('aria-required') === 'true',
      disabled: el.disabled === true, readonly: el.readOnly === true,
      pattern: el.getAttribute('pattern'), autocomplete: el.getAttribute('autocomplete'),
      minlength: num(el.getAttribute('minlength')), maxlength: num(el.getAttribute('maxlength')),
      min: el.getAttribute('min'), max: el.getAttribute('max'), step: el.getAttribute('step'),
      accept: el.getAttribute('accept'), multiple: el.multiple === true,
    };
    if (tag === 'select')
      f.options = [...el.options].slice(0, 20).map(o => ({value: o.value, text: cut(o.text, 40)}));
    if (type === 'checkbox' || type === 'radio') f.checked = el.checked;
    return f;
  };
  const fieldsIn = (root) => [...root.querySelectorAll('input, select, textarea')]
    .filter(el => !SKIP.has((el.getAttribute('type') || '').toLowerCase()) && visible(el))
    .slice(0, limit).map(fieldOf);
  const submitsIn = (root) => [...root.querySelectorAll(
      'button:not([type=button]):not([type=reset]), input[type=submit]')]
    .filter(visible).slice(0, 5).map(b => ({
      text: cut(b.textContent || b.value || b.getAttribute('aria-label'), 40),
      testid: b.getAttribute('data-testid') || null, disabled: b.disabled === true}));

  const formEls = [...doc.querySelectorAll('form')].filter(visible);
  const forms = formEls.slice(0, 10).map(f => ({
    id: f.id || null, name: f.getAttribute('name') || null,
    testid: f.getAttribute('data-testid') || null,
    action: f.getAttribute('action'), method: (f.getAttribute('method') || 'get').toLowerCase(),
    fields: fieldsIn(f), submit: submitsIn(f)}));
  const loose = [...doc.querySelectorAll('input, select, textarea')]
    .filter(el => !el.closest('form') && !SKIP.has((el.getAttribute('type') || '').toLowerCase())
      && visible(el)).slice(0, limit).map(fieldOf);

  const btnSel = 'button, [role=button], input[type=button], input[type=submit]';
  const buttons = [...doc.querySelectorAll(btnSel)].filter(b => !b.closest('form') && visible(b))
    .slice(0, limit).map(b => ({
      text: cut(b.textContent || b.value || b.getAttribute('aria-label'), 40),
      testid: b.getAttribute('data-testid') || null, id: b.id || null, disabled: b.disabled === true}));

  const links = [...doc.querySelectorAll('a[href]')].filter(visible).slice(0, limit).map(a => {
    const raw = a.getAttribute('href') || '';
    const kind = raw.startsWith('#') ? 'anchor' : /^javascript:/i.test(raw) ? 'js'
      : /^(mailto|tel):/i.test(raw) ? 'contact' : 'link';
    let same = false; try { same = a.origin === win.location.origin; } catch (e) {}
    return {text: cut(a.textContent || a.getAttribute('aria-label') ||
                      (a.querySelector('img') || {}).alt, 50),
            href: raw.slice(0, 120), kind, same_origin: same,
            target_blank: a.target === '_blank', download: a.hasAttribute('download'),
            testid: a.getAttribute('data-testid') || null};
  });

  const headings = [...doc.querySelectorAll('h1,h2,h3,h4,h5,h6')].filter(visible)
    .slice(0, limit).map(h => ({level: Number(h.tagName[1]), text: cut(h.textContent, 80)}));
  const tables = [...doc.querySelectorAll('table')].filter(visible).slice(0, 10).map(t => ({
    caption: t.caption ? cut(t.caption.textContent, 60) : null,
    testid: t.getAttribute('data-testid') || null,
    headers: [...t.querySelectorAll('th')].slice(0, 12).map(h => cut(h.textContent, 30)),
    rows: t.querySelectorAll('tbody tr').length || Math.max(t.querySelectorAll('tr').length - 1, 0)}));
  const dialogs = [...doc.querySelectorAll(
      'dialog, [role=dialog], [role=alertdialog], [aria-modal=true]')].slice(0, 10).map(d => ({
    tag: d.tagName.toLowerCase(), role: d.getAttribute('role'), visible: visible(d),
    label: labelOf(d) || cut(d.querySelector('h1,h2,h3,h4')?.textContent, 50)}));
  const iframes = [...doc.querySelectorAll('iframe')].slice(0, 10).map(f => ({
    src: (f.getAttribute('src') || '').slice(0, 100), name: f.getAttribute('name') || null,
    id: f.id || null}));
  const imgs = [...doc.querySelectorAll('img')];

  return {
    lang: doc.documentElement.lang || null,
    headings, forms, loose_fields: loose, buttons, links, tables, dialogs, iframes,
    landmarks: {nav: !!doc.querySelector('nav, [role=navigation]'),
                main: !!doc.querySelector('main, [role=main]'),
                header: !!doc.querySelector('header, [role=banner]'),
                footer: !!doc.querySelector('footer, [role=contentinfo]')},
    images: {total: imgs.length, missing_alt: imgs.filter(i => !i.hasAttribute('alt')).length},
    text_excerpt: cut(body.innerText || '', 1500),
  };
}
"""


def _decorate_field(f: dict) -> dict:
    """Attach the D2 selector suggestion (same logic generate_scenario uses)."""
    # An option's value is not on screen, and behind a credential name it can be
    # the credential itself. Its text stays: the screen shows that.
    if names_a_credential(f.get("name")) or names_a_credential(f.get("id")):
        for option in f.get("options") or []:
            option["value"] = mask_value(option["value"])
    name = f.get("label") or f.get("placeholder") or f.get("name") or ""
    f["suggested_selector"] = _suggest_selector({
        "tag": f.get("tag"), "type": f.get("type") or None, "role": None,
        "testid": f.get("testid"), "id": f.get("id"), "name": name})
    return f


@tool(description="화면을 분석해 테스트케이스 설계 재료를 돌려준다(읽기 전용 — 입력/클릭/제출 "
                  "안 함, 입력값은 읽지 않음). 폼 필드의 제약(required·type·pattern·"
                  "min/max/maxlength·select 옵션), 제목 구조, 링크, 표, 모달, iframe, 로드 "
                  "시점 콘솔/네트워크 에러, 화면 문구 발췌와 함께 '케이스 시드'(제약 위반 시 "
                  "무슨 일이 생기나 — 정상/필수/형식/경계/상태/이동/건전성)를 우선순위·ID와 "
                  "함께 준다. url을 주면 먼저 이동한다. 시드는 실행 가능한 스텝이 아니다 — "
                  "기대결과는 실제 화면 문구에 근거해 정한다. 테스트 전에 이걸로 범위를 "
                  "잡고, 케이스 목록을 사용자에게 보여 승인받은 뒤 run_scenario로 실행하라.")
async def analyze_page(url: str | None = None, max_items: int = 40) -> dict:
    session = await get_session()
    if url:
        nav = await navigate(url)
        if nav.get("error"):
            return {"ok": False, "error": nav["error"], "url": url}
    limit = max(5, min(int(max_items), 100))
    raw = await session.root.locator("body").evaluate(_ANALYZE_JS, limit)

    for form in raw.get("forms", []):
        for f in form.get("fields", []):
            _decorate_field(f)
    for f in raw.get("loose_fields", []):
        _decorate_field(f)
    # Fields outside any <form> (SPA-style) still deserve cases: treat them as
    # one pseudo-form so the same constraint rules apply.
    if raw.get("loose_fields"):
        raw["forms"].append({"id": None, "name": "(form 밖 입력)", "pseudo": True,
                             "testid": None,
                             "action": None, "method": None,
                             "fields": raw["loose_fields"],
                             "submit": raw["buttons"][:1]})

    # Evidence already on the page: errors seen while loading. Same buffers the
    # recorder/report slice, so this adds nothing new to any report.
    console = [f"{c.text}" for c in session.buffers.console if c.level == "error"][-5:]
    network = [f"{n.method} {n.url} → {n.status or n.failure}"
               for n in session.buffers.network][-5:]
    raw["load_signals"] = {"console_errors": console, "network_errors": network}

    try:
        title = await session.page.title()
    except Exception:
        title = None
    seeds = casegen.derive_case_seeds(raw)
    return {
        "ok": True, "url": session.page.url, "title": title, "frame": session._frame_selector,
        **{k: raw[k] for k in ("lang", "headings", "forms", "buttons", "links", "tables",
                               "dialogs", "iframes", "landmarks", "images",
                               "load_signals", "text_excerpt")},
        "case_seeds": seeds,
        "seed_summary": casegen.summarize_seeds(seeds),
        "next": "case_seeds를 바탕으로 케이스 목록(ID·분류·입력·기대결과·우선순위)을 만들어 "
                "사용자에게 보여 승인받고 → validate_scenario → run_scenario(스텝 tag에 케이스 "
                "ID) → save_scenario. 기대결과는 먼저 관찰(snapshot)한 실제 문구로 확정한다.",
    }
