"""SL-01: generate_scenario — authoring kit.

The MCP server has no LLM. So this tool navigates + inspects the page and returns
a deterministic "authoring kit": the interactive elements with D2-resolved stable
selectors, the step JSON schema, and a worked example. Claude (the host) composes
the actual steps from the kit + the natural-language description, then calls
save_scenario.

There is deliberately no MCP-sampling path (asking the client's LLM to write the
steps server-side): Anthropic documents Claude clients as not supporting sampling,
and the 2026-07-28 spec revision deprecates it (SEP-2577). Sources: DESIGN §13.
"""
from __future__ import annotations

from ..browser import get_session
from ..tools.navigate import navigate
from ._dom import TEXT_OF_JS
from ._registry import tool

# Roles implied by tag/type, used to suggest a role-based selector.
_TAG_ROLE = {"button": "button", "a": "link", "select": "combobox", "textarea": "textbox"}

# ARIA role implied by <input type=...>. Text-like types map to textbox; the
# rest have their own role, so blindly calling every input a textbox produces a
# selector that matches nothing (a submit button is role=button, not textbox).
_INPUT_TYPE_ROLE = {
    "submit": "button", "button": "button", "reset": "button", "image": "button",
    "checkbox": "checkbox", "radio": "radio",
    "range": "slider", "number": "spinbutton",
    "search": "searchbox",
    "email": "textbox", "tel": "textbox", "url": "textbox",
    "password": "textbox", "text": "textbox", "": "textbox",
}

_COLLECT_JS = """
() => {""" + TEXT_OF_JS + """
  const sel = 'button, a[href], input, select, textarea, [role=button], [role=link], [role=textbox]';
  // el.value is a LABEL on submit/button/reset (<input type=submit value="로그인">)
  // but USER DATA everywhere else. Reading it unconditionally put whatever was
  // already typed into a field — a password, an email, an account number —
  // into the kit handed to the host LLM, and into the suggested selector with
  // it. Only the label-bearing input types contribute their value.
  const LABEL_VALUE = new Set(['submit', 'button', 'reset']);
  return [...document.querySelectorAll(sel)].slice(0, 100).map(el => {
    const type = (el.getAttribute('type') || '').toLowerCase();
    const valueLabel = (el.tagName === 'INPUT' && LABEL_VALUE.has(type))
      ? (el.value || '') : '';
    const name = (el.getAttribute('aria-label') || textOf(el) ||
                  el.getAttribute('placeholder') || valueLabel || '').trim().slice(0, 60);
    return {
      tag: el.tagName.toLowerCase(),
      type: el.getAttribute('type') || null,
      role: el.getAttribute('role') || null,
      testid: el.getAttribute('data-testid') || null,
      id: el.id || null,
      name: name,
    };
  });
}
"""

_STEP_SCHEMA = {
    "navigate": {"action": "navigate", "url": "<url>", "wait_until": "load"},
    "interact": {"action": "interact",
                 "type": "click|type|type_keys|hover|select|press",
                 "selector": "<D2 selector>",
                 "value": "<for type/type_keys/select/press>",
                 "_note": "type=한 번에 값 설정(빠름, key 이벤트 없음) · "
                          "type_keys=실제 키 입력(자동완성/글자수/키 필터용)"},
    "assert": {"action": "assert", "kind": "text_visible|element_visible|url_is|"
                                           "url_contains|count|text_equals|value_is|"
                                           "enabled|disabled|checked|unchecked|attribute|"
                                           "text_hidden|element_hidden", "target": "<...>",
               "expected": "<count 숫자 · text_equals/value_is 문자열 · attribute 'name=value'>",
               "timeout_ms": "<선택: 통과할 때까지 재확인(ms)>"},
}


def _suggest_selector(el: dict) -> str:
    if el.get("testid"):
        return f"testid={el['testid']}"
    if el.get("tag") == "input" and (el.get("type") or "").lower() == "file":
        # <input type=file> exposes NO ARIA role (measured on Chromium: role=textbox
        # matches 0), so a role-based suggestion would never find it.
        return f"css=#{el['id']}" if el.get("id") else "css=input[type=file]"
    role = el.get("role") or _TAG_ROLE.get(el.get("tag") or "")
    if el.get("tag") == "input" and not el.get("role"):
        # Derive from type; unknown/hidden types keep textbox as a sane default.
        role = _INPUT_TYPE_ROLE.get((el.get("type") or "").lower(), "textbox")
    if role and el.get("name"):
        return f"role={role} name={el['name']}"
    if el.get("name"):
        return f"text={el['name']}"
    if el.get("id"):
        return f"css=#{el['id']}"
    return f"css={el.get('tag')}"


@tool(description="Inspect a page for a natural-language test goal and return an "
                  "authoring kit (interactive elements + D2-resolved selectors + step "
                  "schema + example) for composing a scenario.")
async def generate_scenario(description: str, url: str) -> dict:
    session = await get_session()
    await navigate(url)
    raw = await session.page.evaluate(_COLLECT_JS)

    elements = []
    for el in raw:
        if not (el.get("name") or el.get("testid") or el.get("id")):
            continue
        elements.append({**el, "suggested_selector": _suggest_selector(el)})

    kit = {
        "description": description,
        "url": url,
        "interactive_elements": elements,
        "step_schema": _STEP_SCHEMA,
        "example": [
            {"action": "navigate", "url": url, "wait_until": "load"},
            {"action": "interact", "type": "type", "selector": "testid=email", "value": "u@x.com"},
            {"action": "interact", "type": "click", "selector": "role=button name=로그인"},
            {"action": "assert", "kind": "url_contains", "target": "/dashboard"},
        ],
        "instructions": "Compose a steps[] array using suggested_selector values, "
                        "then call save_scenario(name, steps).",
    }

    return {"mode": "kit", "kit": kit}
