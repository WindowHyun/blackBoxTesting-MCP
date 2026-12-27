"""snapshot must not hand the model a credential it was never shown.

A scenario types ``${PASSWORD}``; the model sees only the placeholder. But the
a11y snapshot prints a field's current value (``- textbox "비밀번호": <value>``) and
the dom outline printed ``input: <value>`` — so a snapshot taken between typing and
submitting returned the real password into the model's context (review P1).
"""
from __future__ import annotations

import re

import pytest
from conftest import fixture_url

from blackbox_mcp.testing import secrets
from blackbox_mcp.tools.interact import interact
from blackbox_mcp.tools.navigate import navigate
from blackbox_mcp.tools.snapshot import _protect, snapshot

PW = "Sup3r-secret-pw"


@pytest.fixture
async def form(session):
    await navigate(fixture_url("analyze_form.html"), "load")
    yield session
    secrets.clear_registry()


@pytest.mark.parametrize("mode", ["a11y", "dom"])
async def test_resolved_secret_never_appears_in_a_snapshot(form, monkeypatch, mode):
    monkeypatch.setenv("SNAP_PW", PW)
    assert (await interact("type", "input[type=password]", "${SNAP_PW}"))["ok"]
    text = await snapshot(mode=mode)
    assert PW not in text


async def test_a11y_masks_a_credential_named_field_even_when_unregistered(form):
    """A short literal typed into a `비밀번호` field is below the scrub threshold —
    it is hidden by the field's accessible name instead."""
    await interact("type", "input[type=password]", "ab12")
    text = await snapshot(mode="a11y")
    assert "ab12" not in text
    # Newer Playwright prints states between the name and the value ("[required]").
    assert re.search(r'- textbox "비밀번호"[^:\n]*: \*\*\*', text), text


async def test_dom_never_prints_a_password_inputs_value(form):
    await interact("type", "input[type=password]", "ab12")
    assert "ab12" not in await snapshot(mode="dom")


async def test_dom_skips_hidden_input_values(form):
    """The fixture carries <input type=hidden name=csrf value=SECRET-TOKEN-123>."""
    assert "SECRET-TOKEN-123" not in await snapshot(mode="dom")


async def test_ordinary_field_values_stay_visible(form):
    """Targeted, not blanket: a typed value is checked in the a11y snapshot, so an
    ordinary field's value must survive there. The dom outline is a structural map
    and prints no typed value at all."""
    await interact("type", "#zip", "06236")
    assert '"우편번호": "06236"' in await snapshot(mode="a11y")
    assert "06236" not in await snapshot(mode="dom")


def test_protect_is_pure_and_precise():
    text = '- textbox "이메일": a@b.c\n- textbox "API token" [required]: tok-123\n- link "x"'
    out = _protect(text)
    assert "a@b.c" in out and "tok-123" not in out and '"API token" [required]: ***' in out
