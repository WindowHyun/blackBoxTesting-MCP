"""Accessibility audit — axe-core when available, a small heuristic otherwise.

axe-core (Deque, MPL-2.0) is the de-facto rule engine (WCAG 2.x, ~100 rules:
contrast, labels, names, ARIA validity, landmarks…). It is NOT bundled here: it
comes from the optional extra ``pip install "ui-blackbox-mcp[a11y]"`` (the
``axe-playwright-python`` wheel ships ``axe.min.js``) or from a file named by
``AXE_JS`` (사내망: vendored copy). Without either, the old three-rule heuristic
runs and the report says so — an absent engine must never read as "no problems".

Findings (informational — they never fail a step)::

    {type: <rule id>, tag: <element>, name: <help text>, impact, target,
     nodes, help_url, page_url, source: "axe" | "heuristic"}

``A11yCollector`` accumulates findings across the pages one flow visits
(deduped by rule+target+page), used by both the scenario runner and the
interactive recorder.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..config import CONFIG
from . import secrets

_MAX_FINDINGS = 50
_IMPACT_ORDER = {"critical": 0, "serious": 1, "moderate": 2, "minor": 3, None: 4}
_TAG_RE = re.compile(r"<\s*([a-zA-Z][a-zA-Z0-9-]*)")
_VERSION_RE = re.compile(r"axe v(\d+\.\d+\.\d+)")

_script_cache: dict[str, str | None] = {}


def axe_path() -> Path | None:
    """The axe.min.js to inject: ``AXE_JS`` first, then the optional extra."""
    if CONFIG.axe_js:
        p = Path(CONFIG.axe_js).expanduser()
        return p if p.is_file() else None
    try:
        import axe_playwright_python
    except ImportError:
        return None
    p = Path(axe_playwright_python.__file__).parent / "axe.min.js"
    return p if p.is_file() else None


def axe_script() -> str | None:
    path = axe_path()
    if path is None:
        return None
    key = str(path)
    if key not in _script_cache:
        try:
            _script_cache[key] = path.read_text(encoding="utf-8")
        except OSError:
            _script_cache[key] = None
    return _script_cache[key]


def engine_name() -> str:
    """``"axe-core 4.14.1"`` or ``"heuristic"`` (what an audit would use now)."""
    script = axe_script()
    if script is None:
        return "heuristic"
    m = _VERSION_RE.search(script[:300])
    return f"axe-core {m.group(1)}" if m else "axe-core"


_HEURISTIC_JS = """
(scope) => {
  const out = [];
  const roots = scope ? [...document.querySelectorAll(scope)] : null;
  const all = (css) => [...document.querySelectorAll(css)].filter(
    e => !roots || roots.some(r => r.contains(e)));
  // Which element it is (tags and ids only): two alike controls are two findings.
  const where = (e) => {
    const path = [];
    for (let n = e; n && n !== document.body; n = n.parentElement) {
      if (n.id && document.querySelectorAll('#' + CSS.escape(n.id)).length === 1) {
        path.unshift('#' + CSS.escape(n.id));
        break;
      }
      const same = n.parentElement
        ? [...n.parentElement.children].filter(c => c.tagName === n.tagName) : [n];
      path.unshift(n.tagName.toLowerCase() +
        (same.length > 1 ? ':nth-of-type(' + (same.indexOf(n) + 1) + ')' : ''));
    }
    return path.join(' > ');
  };
  const add = (type, e, more) => out.push(
    {type, tag: e.tagName.toLowerCase(), target: where(e), ...more});
  const named = (e) => e.getAttribute('aria-label') || e.getAttribute('title') ||
    (e.getAttribute('aria-labelledby') || '').split(/\\s+/).some(
      id => ((document.getElementById(id) || {}).textContent || '').trim());
  // A <label> counts for its own words, not for the options of a select it wraps.
  const labelled = (e) => [...e.labels].some(label => {
    let words = label.textContent;
    label.querySelectorAll('select, textarea').forEach(
      c => { words = words.replace(c.textContent, ''); });
    return words.trim() || label.querySelector('img[alt]:not([alt=""])');
  });
  // The query of an image address may hold a token: keep the path only.
  all('img:not([alt])').forEach(e => add('img-missing-alt', e,
    {info: (e.getAttribute('src') || '').split(/[?#]/)[0].slice(-40)}));
  all('button, a[href], input[type=button], input[type=image]').forEach(e => {
    const own = e.tagName === 'INPUT' ? (e.type === 'image' ? e.alt : e.value)
      : e.textContent.trim() || e.querySelector('img[alt]:not([alt=""])');
    if (!own && !named(e)) add('no-accessible-name', e);
  });
  // submit/reset/button/image inputs need no <label>: they are named by other means.
  all('input:not([type=hidden]):not([type=submit]):not([type=reset])' +
      ':not([type=button]):not([type=image]), select, textarea').forEach(e => {
    if (!labelled(e) && !named(e) && !e.getAttribute('placeholder'))
      add('control-missing-label', e, {name: e.name || null});
  });
  return out.slice(0, 50);
}
"""

_AXE_RUN_JS = """
([ctx, opts]) => axe.run(ctx || document, opts).then(r => ({
  violations: r.violations.map(v => ({
    id: v.id, impact: v.impact, help: v.help, helpUrl: v.helpUrl,
    nodes: v.nodes.map(n => ({target: n.target, html: (n.html || '').slice(0, 80)}))
  }))
}))
"""


# axe identifies a node with whatever attribute tells it apart, the value of a
# filled field included: `input[value="hunter2"]`.
_ATTR_SELECTOR = re.compile(r'\[([\w:-]+)([~|^$*]?=)"((?:\\.|[^"\\])*)"\]')
_URL_ATTRS = {"href", "src", "action", "formaction"}


def _clean_target(target: str) -> str:
    """A selector fit for a report: no field values, no tokens in URLs."""
    def clean(m: re.Match) -> str:
        name, op, value = m.group(1), m.group(2), m.group(3)
        low = name.lower()
        if low == "value" or secrets.is_sensitive_name(low):
            value = "***"
        elif low in _URL_ATTRS:
            value = secrets.redact_url(value)
        return f'[{name}{op}"{value}"]'
    return secrets.scrub(_ATTR_SELECTOR.sub(clean, target))


def _normalise_axe(violations: list[dict], page_url: str) -> list[dict]:
    out = []
    for v in violations:
        nodes = v.get("nodes") or []
        first = nodes[0] if nodes else {}
        target = first.get("target")
        if isinstance(target, list):                 # axe nests shadow/iframe hops
            target = " ".join(str(t) if not isinstance(t, list) else " ".join(map(str, t))
                              for t in target)
        m = _TAG_RE.match(first.get("html") or "")
        out.append({
            "type": v.get("id"),
            "tag": (m.group(1).lower() if m else None),
            "name": secrets.scrub(v.get("help") or ""),
            "impact": v.get("impact"),
            "target": _clean_target(target) if target else None,
            "nodes": len(nodes),
            "help_url": v.get("helpUrl"),
            "page_url": secrets.redact_url(page_url),
            "source": "axe",
        })
    return out


async def audit(page, *, tags: tuple[str, ...] | list[str] | None = None,
                selector: str | None = None) -> tuple[list[dict], str]:
    """Audit ``page`` → ``(findings, engine)``. Never raises: an engine failure
    (CSP-hostile page, navigation mid-run) falls back to the heuristic and, if
    that fails too, returns ``([], engine)``."""
    try:
        url = page.url or ""
    except Exception:
        url = ""
    if not url:
        return [], engine_name()
    if url.startswith("about:"):
        # about:blank with an empty body is "nothing loaded" (a failed/not-yet-done
        # navigation), and axe would flag the missing <title>/lang of a page that
        # does not exist. A page filled via set_content is real content.
        try:
            if await page.evaluate("!document.body || document.body.childElementCount === 0"):
                return [], engine_name()
        except Exception:
            return [], engine_name()

    script = axe_script()
    if script is not None:
        try:
            await page.evaluate(script)
            opts: dict[str, Any] = {"resultTypes": ["violations"]}
            use = list(tags) if tags else list(CONFIG.a11y_tags)
            if use:
                opts["runOnly"] = {"type": "tag", "values": use}
            res = await page.evaluate(_AXE_RUN_JS, [selector, opts])
            found = _normalise_axe(res.get("violations") or [], url)
            found.sort(key=lambda f: (_IMPACT_ORDER.get(f["impact"], 4), f["type"] or ""))
            return found[:_MAX_FINDINGS], engine_name()
        except Exception:
            pass                           # fall through to the heuristic
    try:
        raw = await page.evaluate(_HEURISTIC_JS, selector)
    except Exception:
        return [], "heuristic"
    for f in raw:
        f["source"] = "heuristic"
        f["target"] = _clean_target(f["target"])
        f["page_url"] = secrets.redact_url(url)
    return raw[:_MAX_FINDINGS], "heuristic"


class A11yCollector:
    """Findings accumulated over one flow, optionally auditing every page the
    flow lands on (URL change) instead of only the final state."""

    def __init__(self, each_page: bool | None = None) -> None:
        self.each_page = CONFIG.a11y_each_page if each_page is None else each_page
        self.engine = ""          # set by the first audit (avoids file I/O at import)
        self._seen: dict[tuple, dict] = {}
        self._last_url: str | None = None

    def reset(self) -> None:
        self._seen.clear()
        self._last_url = None
        self.engine = ""

    def _merge(self, findings: list[dict]) -> None:
        for f in findings:
            key = (f.get("type"), f.get("target") or f.get("info") or f.get("name"),
                   f.get("page_url"))
            self._seen.setdefault(key, f)

    async def after_step(self, page) -> None:
        """Audit when the URL changed since the last audit (cheap no-op otherwise)."""
        if not self.each_page:
            return
        try:
            url = page.url
        except Exception:
            return
        if url == self._last_url or url.startswith("about:"):
            return
        self._last_url = url
        found, self.engine = await audit(page)
        self._merge(found)

    async def finish(self, page) -> list[dict]:
        """Final-state audit + everything collected on the way, worst first."""
        found, self.engine = await audit(page)
        self._merge(found)
        out = sorted(self._seen.values(),
                     key=lambda f: (_IMPACT_ORDER.get(f.get("impact"), 4),
                                    str(f.get("type"))))
        return out[:_MAX_FINDINGS]
