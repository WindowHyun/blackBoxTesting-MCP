"""CT-02: snapshot — page understanding for Claude.

a11y mode uses locator.aria_snapshot() (YAML); accessibility.snapshot() is
deprecated. dom mode returns a brief tag/role/text outline.

Q1 finding (Phase 1, measured against synthetic DOM on Playwright 1.60):
- Plain ``aria_snapshot()`` is already concise and is the default.
- ``depth`` only takes effect when paired with ``mode="ai"``; on its own it is
  ignored. So when a caller passes ``depth`` we switch to the AI-mode snapshot
  (which also carries element refs useful for follow-up interaction) and trim by
  depth. Example: a 30-section DOM was 2317 chars by default vs 684 chars at
  ``mode="ai", depth=1``.
- ``_MAX_CHARS`` remains a final safety net regardless of mode.
Use ``focus`` to scope to a subtree when a page is large.
"""
from __future__ import annotations

import asyncio
import re

from ..browser import get_session
from ..testing.secrets import is_sensitive_name, mask_field_values, scrub
from ._registry import tool

# Final safety net against context-blowing snapshots (chars).
_MAX_CHARS = 20000

# dom mode: a compact structural/interactive outline (tag[testid]{role}: text).
_DOM_OUTLINE_JS = """
(el, maxNodes) => {
  const TAGS = new Set(['h1','h2','h3','h4','h5','h6','button','a','input','select',
    'textarea','nav','main','header','footer','form','label','section','article','li','img']);
  const lines = []; let count = 0;
  // e.value is a LABEL on submit/button/reset but USER DATA on every other
  // field, so reading it unconditionally put whatever had been typed — a
  // password, an email, an account number — straight into the outline handed
  // to the LLM. placeholder describes an input without disclosing its content.
  const LABEL_VALUE = new Set(['submit', 'button', 'reset']);
  const valueOf = (e) => {
    if (e.tagName === 'TEXTAREA') return e.getAttribute('placeholder') || '';
    if (e.tagName !== 'INPUT') return '';
    const t = (e.getAttribute('type') || '').toLowerCase();
    return LABEL_VALUE.has(t) ? (e.value || '') : (e.getAttribute('placeholder') || '');
  };
  // A textarea's textContent is its prefilled VALUE, and every ancestor's
  // textContent includes it, so it is skipped on the way down as well.
  const textOf = (e) => {
    if (e.tagName === 'TEXTAREA') return '';
    if (!e.querySelector('textarea')) return e.textContent;
    let s = '';
    for (const n of e.childNodes) {
      if (n.nodeType === 3) s += n.nodeValue;
      else if (n.nodeType === 1) s += textOf(n);
    }
    return s;
  };
  const txt = (e) => (e.getAttribute('aria-label') || valueOf(e) || textOf(e) ||
    e.getAttribute('alt') || '').trim().replace(/\\s+/g, ' ').slice(0, 50);
  function walk(node, depth) {
    if (count >= maxNodes) return;
    const tag = node.tagName ? node.tagName.toLowerCase() : '';
    let nextDepth = depth;
    if (TAGS.has(tag)) {
      const tid = node.getAttribute('data-testid'); const role = node.getAttribute('role');
      let line = '  '.repeat(Math.min(depth, 8)) + tag;
      if (tid) line += '[testid=' + tid + ']';
      if (role) line += '{role=' + role + '}';
      const t = txt(node); if (t) line += ': ' + t;
      lines.push(line); count++; nextDepth = depth + 1;
    }
    for (const c of node.children) walk(c, nextDepth);
  }
  walk(el, 0);
  return lines.join('\\n');
}
"""


# a11y mode prints a field's CURRENT value: `- textbox "비밀번호": hunter2`. A role/name
# is all the YAML offers (no input type), so a credential-named field is masked by name,
# the same signal interact uses.
_A11Y_FIELD_VALUE = re.compile(
    r'^(\s*-\s+(?:textbox|searchbox|combobox|spinbutton)\s+"([^"]*)"[^:\n]*:\s+)(.+)$',
    re.MULTILINE)


# Every filled text field, open shadow roots included. The snapshot YAML does not
# say which textbox is a password, so that is asked of the DOM.
_FIELDS_JS = """
() => {
  const out = [];
  const walk = (root) => {
    for (const e of root.querySelectorAll('*')) {
      if (e.shadowRoot) walk(e.shadowRoot);
      if ((e.tagName === 'INPUT' || e.tagName === 'TEXTAREA') && e.value) {
        out.push([e.value, e.type || '', e.getAttribute('autocomplete') || '',
                  e.getAttribute('name') || '', e.id || '']);
      }
    }
  };
  walk(document);
  return out;
}
"""
_FIELD_READ_TIMEOUT_S = 2.0


async def _credential_values(session) -> tuple[set[str], set[str]]:
    """What credential fields hold right now, in every frame of the page:
    (password inputs, other fields with a credential-like name or id)."""
    passwords: set[str] = set()
    named: set[str] = set()
    for frame in session.page.frames:
        try:
            fields = await asyncio.wait_for(frame.evaluate(_FIELDS_JS), _FIELD_READ_TIMEOUT_S)
        except Exception:
            continue    # detached or mid-navigation: it has no field to report
        for value, kind, autocomplete, name, ident in fields:
            if kind == "password" or "password" in autocomplete.lower():
                passwords.add(value)
            elif is_sensitive_name(name) or is_sensitive_name(ident):
                named.add(value)
    return passwords, named


def _protect(text: str) -> str:
    """Keep credentials out of what the model reads back: a credential-named
    field's value is masked, and any resolved ${VAR} secret still showing (any
    field, any mode) is swapped back for its placeholder."""
    text = _A11Y_FIELD_VALUE.sub(
        lambda m: m.group(1) + "***" if is_sensitive_name(m.group(2)) else m.group(0), text)
    return scrub(text)


@tool(description="Return a textual snapshot of the page. mode='a11y' yields the "
                  "ARIA (accessibility) tree as YAML; mode='dom' a brief outline. "
                  "focus=<css> scopes to a subtree; depth=<n> trims deep trees.")
async def snapshot(mode: str = "a11y", focus: str | None = None,
                   depth: int | None = None) -> str:
    session = await get_session()
    root = session.root
    # .first: a focus that matches several nodes (e.g. "section") would trip
    # Playwright strict mode on aria_snapshot/evaluate and crash the tool.
    target = (root.locator(focus).first if focus else root.locator("body"))

    if mode == "dom":
        text = _protect(await target.evaluate(_DOM_OUTLINE_JS, 200))
    else:
        # Read the fields before AND after: a page may fill one (autofill, a
        # script) or clear one while the tree is being taken.
        passwords, named = await _credential_values(session)
        if depth is not None:
            # depth requires AI mode to have any effect (Q1 finding).
            text = await target.aria_snapshot(mode="ai", depth=depth)
        else:
            text = await target.aria_snapshot()
        later_passwords, later_named = await _credential_values(session)
        text = mask_field_values(_protect(text), passwords | later_passwords,
                                 named | later_named)
    if len(text) > _MAX_CHARS:
        text = text[:_MAX_CHARS] + (
            f"\n... [truncated at {_MAX_CHARS} chars — narrow with focus= or depth=]"
        )
    return text
