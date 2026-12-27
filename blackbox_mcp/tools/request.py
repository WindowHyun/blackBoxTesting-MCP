"""CT-12: assert_request / get_requests — verify what the page SENT.

``get_network_errors`` only knows failures. A black-box test of a form is not
done when the success banner shows: it must also show that the right request
went out ("submitting POSTed /api/orders with qty=2 and got 201") — or that
**none** did (a rejected form must not hit the server).

Window: by default only requests issued since the last ``navigate``/``interact``
(``scope="action"``) are considered, so an earlier step's request cannot satisfy
a later assertion. ``scope="all"`` widens it to the whole session.

Reports never carry credentials: URLs/bodies shown here go through
``redact_url``/``redact_body`` (credential-named query/JSON/form keys → ``***``,
resolved ``${VAR}`` secrets scrubbed).
"""
from __future__ import annotations

import asyncio
import json
from urllib.parse import unquote_plus

from ..browser import get_session
from ..testing.secrets import redact_body, redact_fragment, redact_url
from ._registry import tool

_SCOPES = ("action", "all")
_POLL_S = 0.25
_MAX_TIMEOUT_MS = 60_000
_SAMPLES = 3


def _body_matches(body: str | None, needle: str) -> bool:
    """Substring on the raw body, its compact-JSON form and its url-decoded form —
    so ``"qty":2`` matches ``{"qty": 2}`` and ``name=홍길동`` matches ``%ED%99%8D…``."""
    if not body:
        return False
    if needle in body:
        return True
    try:
        compact = json.dumps(json.loads(body), separators=(",", ":"), ensure_ascii=False)
        if needle in compact:
            return True
    except (ValueError, TypeError):
        pass
    return needle in unquote_plus(body)


def _window(session, scope: str):
    buf = session.buffers
    return buf.requests[buf.request_mark:] if scope == "action" else list(buf.requests)


def _filter(entries, url_contains, method, status, body_contains):
    out = []
    for e in entries:
        if url_contains and url_contains not in e.url:
            continue
        if method and e.method.upper() != method.upper():
            continue
        if status is not None and e.status != int(status):
            continue
        if body_contains and not _body_matches(e.post_data, body_contains):
            continue
        out.append(e)
    return out


def _show(e, *, with_body: bool = False) -> dict:
    d: dict = {"method": e.method, "url": redact_url(e.url)}
    if e.status is not None:
        d["status"] = e.status
    if e.failure:
        d["failure"] = e.failure
    if with_body and e.post_data:
        d["body"] = redact_body(e.post_data)
    return d


@tool(name="assert_request",
      description="Assert the page SENT a request: url_contains (substring), optional "
                  "method / status (response code) / body_contains (request body, also "
                  "matches compact JSON & url-decoded form). count=N demands exactly N "
                  "matches (count=0 → 'no such request was sent', e.g. an invalid form "
                  "must not POST); omitted = at least one. scope='action' (default) "
                  "looks only at requests since the last navigate/interact, 'all' at "
                  "the whole session. timeout_ms > 0 waits for the request to appear.")
async def assert_request(url_contains: str, method: str | None = None,
                         status: int | None = None, body_contains: str | None = None,
                         count: int | None = None, scope: str = "action",
                         timeout_ms: int = 0) -> dict:
    # Echoed back and recorded: the filters themselves may hold a password.
    base = {"url_contains": redact_fragment(url_contains), "method": method, "status": status,
            "body_contains": redact_fragment(body_contains), "count": count, "scope": scope}
    if scope not in _SCOPES:
        return {**base, "passed": False, "actual": f"unknown scope; expected {list(_SCOPES)}"}
    try:
        want = None if count is None else int(count)
    except (TypeError, ValueError):
        return {**base, "passed": False, "actual": f"count must be an int: {count!r}"}

    session = await get_session()
    budget = max(0, min(int(timeout_ms or 0), _MAX_TIMEOUT_MS)) / 1000
    loop = asyncio.get_running_loop()
    start = loop.time()
    deadline = start + budget
    attempts = 0
    while True:
        attempts += 1
        window = _window(session, scope)
        hits = _filter(window, url_contains, method, status, body_contains)
        passed = (len(hits) >= 1) if want is None else (len(hits) == want)
        remaining = deadline - loop.time()
        # count=0 can only be judged at the END of the budget (a request may
        # still be on its way); everything else passes as soon as it holds.
        if remaining <= 0 or (passed and want != 0):
            break
        await asyncio.sleep(min(_POLL_S, remaining))

    need = "1건 이상" if want is None else f"{want}건"
    actual: str = f"{len(hits)}건 일치 (기대 {need})"
    out = {**base, "passed": passed, "matched": len(hits), "actual": actual,
           "samples": [_show(e, with_body=bool(body_contains)) for e in hits[:_SAMPLES]]}
    if not passed:
        # Diagnostics: what WAS sent, so the author can fix the filter.
        recent = [e for e in window if e.resource_type in ("fetch", "xhr", "document", "")][-5:]
        out["recent_requests"] = [_show(e) for e in recent]
        if scope == "action":
            wider = _filter(_window(session, "all"), url_contains, method, status,
                            body_contains)
            if wider and not hits:
                out["hint"] = (f"세션 전체에는 {len(wider)}건이 있습니다 — 이 단언 이전 "
                               "액션에서 발생한 요청이면 scope='all'을 사용하세요")
    if budget:
        out["waited_ms"] = int((loop.time() - start) * 1000)
        out["attempts"] = attempts
    return out


@tool(description="List the requests the page made (successes included — "
                  "get_network_errors only has failures), newest last. Filters: "
                  "url_contains, method, scope ('action'=since the last navigate/"
                  "interact, 'all'). Use it to discover the endpoint a button calls "
                  "before writing assert_request. Credentials in URLs/bodies are masked.")
async def get_requests(url_contains: str | None = None, method: str | None = None,
                       scope: str = "all", limit: int = 50,
                       include_static: bool = False) -> dict:
    if scope not in _SCOPES:
        return {"ok": False, "error": f"unknown scope; expected {list(_SCOPES)}"}
    session = await get_session()
    entries = _window(session, scope)
    if not include_static:
        entries = [e for e in entries
                   if e.resource_type in ("fetch", "xhr", "document", "")]
    entries = _filter(entries, url_contains, method, None, None)
    limit = max(1, min(int(limit), 200))
    shown = entries[-limit:]
    return {"ok": True, "total": len(entries), "returned": len(shown),
            "requests": [_show(e, with_body=e.method.upper() not in ("GET", "HEAD"))
                         for e in shown]}
