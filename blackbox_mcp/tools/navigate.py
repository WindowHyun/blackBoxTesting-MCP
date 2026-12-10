"""CT-01: navigate."""
from __future__ import annotations

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from ..browser import get_session
from .. import guard
from ..config import CONFIG
from ..testing.secrets import redact_url, scrub
from ._registry import tool


def _failure_text(exc: Exception, url: str) -> str:
    """The goto error, with the credential parts of the URL masked. Playwright
    quotes the target verbatim — twice ("at <url>" and the call log's
    'navigating to "<url>"') — so a ``user:pass@`` password, ``?token=`` or
    ``;jsessionid=`` would otherwise travel into the report and back to the model."""
    text = f"{type(exc).__name__}: {exc}"
    safe = redact_url(url)
    return scrub(text.replace(url, safe) if url and safe != url else text)


@tool(description="Navigate to a URL and wait for the page to settle. "
                  "wait_until ∈ load|domcontentloaded|networkidle|commit. Real "
                  "sites that never reach networkidle fall back to "
                  "domcontentloaded instead of hanging.")
async def navigate(url: str, wait_until: str | None = None) -> dict:
    session = await get_session()
    session.buffers.mark_requests()      # assert_request's default window starts here
    # A top-level navigation invalidates any iframe we'd switched into.
    session.set_frame(None)
    session._guard_reason = None          # a stale verdict must not fail this navigation
    wu = wait_until or CONFIG.default_wait_until

    blocked = guard.check_url(url)
    if blocked:
        # Same shape as a DNS/refused failure so the runner marks the step failed.
        return {"title": None, "url": session.page.url, "status": None,
                "settled": False, "wait_until": wu, "error": f"blocked: {blocked}"}

    settled = True
    try:
        response = await session.page.goto(
            url, wait_until=wu, timeout=CONFIG.nav_timeout_ms
        )
    except PlaywrightTimeoutError:
        # The navigation almost certainly committed (DOM is there); only the
        # "settled" condition (e.g. networkidle on an ad-heavy page) timed out.
        # Proceed with the current page state rather than failing the step.
        response = None
        settled = False
    except Exception as exc:
        # A hard navigation failure — DNS, refused connection, bad certificate,
        # proxy tunnel error: exactly the class of problem a closed corporate
        # network produces. Returning it as data (rather than raising) gives the
        # caller the reason and lets the runner mark the step failed; raising
        # here surfaced as an opaque MCP tool error with no page context.
        return {
            "title": None,
            "url": session.page.url,
            "status": None,
            "settled": False,
            "wait_until": wu,
            "error": _failure_text(exc, url),
        }

    forbidden = await session.enforce_navigation_policy() if guard.active() else None
    if forbidden:
        # Server-side redirect to a forbidden host: undone, and reported as a failure.
        return {"title": None, "url": session.page.url, "status": None,
                "settled": False, "wait_until": wu,
                "error": f"blocked: 리다이렉트 결과가 허용되지 않음 — {forbidden}"}

    return {
        "title": await session.page.title(),
        "url": session.page.url,
        "status": response.status if response else None,
        "settled": settled,
        "wait_until": wu,
        "error": None,
    }
