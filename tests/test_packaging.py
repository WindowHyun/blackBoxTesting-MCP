"""Packaging claims that nothing else exercises.

`pyproject.toml` promises a minimum `mcp` SDK; CI's `oldest` lane is the only thing
that installs exactly that version and runs the suite. These two numbers must move
together, so one test ties them.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from packaging.version import Version

ROOT = Path(__file__).resolve().parent.parent


def _declared_mcp_floor() -> Version:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'"mcp>=([0-9][0-9.]*)\s*,', text)
    assert m, "pyproject.toml: no `mcp>=X,<Y` dependency found"
    return Version(m.group(1))


def test_oldest_lane_pins_the_declared_mcp_floor():
    """A floor nobody installs is a guess: it read `mcp>=1.2.0` while the code needed
    >=1.22 (DESIGN §13). CI's `oldest` lane installs exactly the floor; raising or
    lowering one without the other would make the lane test something the package
    does not promise."""
    ci = ROOT / ".github" / "workflows" / "ci.yml"
    if not ci.exists():
        pytest.skip("not a repository checkout (no .github/workflows/ci.yml)")
    pins = re.findall(r'"mcp==([0-9][0-9.]*)"', ci.read_text(encoding="utf-8"))
    assert len(pins) == 1, f"expected exactly one mcp== pin in ci.yml, found {pins}"
    assert Version(pins[0]) == _declared_mcp_floor()


def test_declared_mcp_floor_is_capped_below_the_next_major():
    """mcp 2.x removed `mcp.server.fastmcp` (DESIGN §13): the cap is what keeps a fresh
    install importable until the port is done."""
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'"mcp>=[0-9][0-9.]*\s*,\s*<\s*2"', text)
