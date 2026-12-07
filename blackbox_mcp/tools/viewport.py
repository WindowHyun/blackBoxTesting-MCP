"""set_viewport — responsive / mobile testing without leaving the session.

Three modes (exactly one per call):

* ``width`` + ``height`` — resize the page. Works in every browser mode.
* ``device="iPhone 13"`` — emulate a Playwright device descriptor (user agent,
  viewport, device-scale factor, touch, is_mobile). Those are context-level, so the
  context is recreated: cookies/localStorage survive (login is kept), the page
  does NOT (navigate again) and ``mock_route`` rules are dropped. Chromium stays
  the engine — this is emulation, not Safari.
* ``reset=True`` — back to the configured default.

``device="list"`` returns every available device name.
"""
from __future__ import annotations

import difflib

from ..browser import get_session
from ._registry import tool

_MIN, _MAX = 100, 8000


def _info(session) -> dict:
    vs = session.viewport_size()
    return {"viewport": vs}


@tool(description="Change the viewport for responsive/mobile checks. Give width+height "
                  "(resize), OR device='iPhone 13'/'Pixel 7'/… (emulate UA+viewport+touch; "
                  "recreates the context — login cookies kept, page and mocks dropped, so "
                  "set it BEFORE navigate), OR reset=True. device='list' lists device names. "
                  "Note: a page with no <meta name=viewport> renders at 980px in mobile "
                  "emulation, exactly like a real phone.")
async def set_viewport(width: int | None = None, height: int | None = None,
                       device: str | None = None, reset: bool = False) -> dict:
    modes = sum([bool(reset), device is not None, width is not None or height is not None])
    if modes != 1:
        return {"ok": False,
                "error": "정확히 하나를 지정하세요: width+height, device, 또는 reset=True"}

    session = await get_session()

    if reset:
        await session.clear_emulation()
        return {"ok": True, "mode": "reset", **_info(session)}

    if device is not None:
        names = sorted(session._pw.devices)
        if device == "list":
            return {"ok": True, "devices": names, "count": len(names)}
        if device not in session._pw.devices:
            near = difflib.get_close_matches(device, names, n=8, cutoff=0.5)
            return {"ok": False, "error": f"알 수 없는 device '{device}'",
                    "did_you_mean": near, "hint": "device='list'로 전체 목록 확인"}
        try:
            desc = await session.apply_device(device)
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "mode": "device", "device": device,
                "is_mobile": bool(desc.get("is_mobile")),
                "has_touch": bool(desc.get("has_touch")),
                "device_scale_factor": desc.get("device_scale_factor"),
                **_info(session),
                "note": "컨텍스트를 재생성했습니다 — 쿠키/localStorage는 유지, 페이지는 "
                        "about:blank(다시 navigate), mock_route는 해제됨"}

    if width is None or height is None:
        return {"ok": False, "error": "width와 height를 함께 지정하세요"}
    try:
        w, h = int(width), int(height)
    except (TypeError, ValueError):
        return {"ok": False, "error": f"width/height는 정수여야 합니다: {width!r}, {height!r}"}
    if not (_MIN <= w <= _MAX and _MIN <= h <= _MAX):
        return {"ok": False, "error": f"width/height는 {_MIN}~{_MAX} 범위여야 합니다"}
    await session.apply_viewport(w, h)
    return {"ok": True, "mode": "size", **_info(session)}
