"""JavaScript shared by the tools that read the page."""
from __future__ import annotations

# textContent without what a textarea holds: its child text IS its value (often
# prefilled — a key, a token), and every ancestor's textContent includes it.
TEXT_OF_JS = """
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
"""
