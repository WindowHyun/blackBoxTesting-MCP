"""Credential redaction of request URLs / bodies and of field names (pure — no browser).

These are the cases the P0 review probe found leaking: a credential hiding in a
nested/array JSON value, a multipart or XML body, an inline GraphQL literal, a
body cut off at the capture limit, or a URL's fragment / userinfo / path
parameter — plus the spellings (`api-key`, `session_id`, `jwt` …) the name
matcher did not know. Each leak test is paired with a negative control: the
masking is targeted, so ordinary evidence must stay readable.
"""
from __future__ import annotations

import json

import pytest

from blackbox_mcp.browser.listeners import ConsoleEntry, DialogEntry, NetworkEntry
from blackbox_mcp.testing import secrets

LEAK = "hunter2zz"


def _red(body: str) -> str:
    return secrets.redact_body(body, limit=5000)


# ── field-name matching ──────────────────────────────────────────────────
@pytest.mark.parametrize("name", [
    "password", "user-pw", "OTP_CODE", "비밀번호", "x-api-key", "X-Api-Key", "apiKey",
    "access_key", "accessKey", "private-key", "sessionId", "JSESSIONID", "session_id",
    "jwt", "Bearer", "cvv", "ssn", "card_number", "passcode", "pincode", "X-Amz-Signature",
    "key", "session", "sid",
])
def test_credential_spellings_are_sensitive(name):
    assert secrets.is_sensitive_name(name), name


@pytest.mark.parametrize("name", [
    "email", "username", "title", "css=#topspin", "shipping", "classname", "keyboard",
    "sort_key", "#session-list", "monkey", "sidebar", "design",
])
def test_ordinary_names_are_not_sensitive(name):
    assert not secrets.is_sensitive_name(name), name


# ── JSON bodies ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("body", [
    {"user": "a", "password": LEAK},
    {"credentials": {"user": "a", "pass": LEAK}},          # sensitive key holding an object
    {"tokens": [LEAK, "b"]},                               # … or an array
    {"users": [{"name": "a", "password": LEAK}]},          # nested in an array of objects
    {"x-api-key": LEAK},                                   # hyphenated header-style key
    {"query": 'mutation{login(user:"a", password:"%s"){token}}' % LEAK},   # GraphQL in a string
])
def test_json_bodies_do_not_leak(body):
    out = _red(json.dumps(body))
    assert LEAK not in out
    assert "***" in out


def test_json_keeps_non_secret_fields_and_empty_credentials_readable():
    out = json.loads(_red('{"title":"x","shipping":"y","password":"","token":null,"n":3}'))
    assert out == {"title": "x", "shipping": "y", "password": "", "token": None, "n": 3}


def test_a_body_cut_off_at_the_capture_limit_is_still_masked():
    """RequestEntry keeps only 4000 chars, so a long JSON login body is not valid
    JSON any more — it must not fall through unmasked."""
    cut = '{"filler":"' + "x" * 50 + '","password":"%s","rest":"' % LEAK + "y" * 30
    out = _red(cut)
    assert LEAK not in out and '"password":"***"' in out


# ── non-JSON bodies ──────────────────────────────────────────────────────
def test_form_multipart_xml_graphql_and_kv_lines():
    multipart = ('--B\r\nContent-Disposition: form-data; name="password"\r\n\r\n%s\r\n'
                 '--B\r\nContent-Disposition: form-data; name="u"\r\n\r\nalice\r\n--B--' % LEAK)
    out = _red(multipart)
    assert LEAK not in out and "alice" in out

    out = _red("<login><user>a</user><password>%s</password></login>" % LEAK)
    assert out == "<login><user>a</user><password>***</password></login>"

    out = _red('mutation { login(user: "a", password: "%s") { token } }' % LEAK)
    assert LEAK not in out and 'user: "a"' in out

    out = _red("user=a\npassword: %s\nnote=ok" % LEAK)
    assert LEAK not in out and "note=ok" in out and "user=a" in out

    assert _red("u=a&password=%s&x=1" % LEAK) == "u=a&password=***&x=1"


def test_plain_bodies_are_untouched():
    assert _red("plain text body") == "plain text body"
    assert _red("page=1&q=a+b") == "page=1&q=a+b"
    assert secrets.redact_body(None) is None
    assert secrets.redact_body("") == ""


def test_long_body_is_capped():
    out = secrets.redact_body("z" * 1000, limit=300)
    assert out.startswith("z" * 300) and "…(+700자)" in out


# ── URLs ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("url, expected", [
    ("http://h/p?api-key=%s&q=1" % LEAK, "http://h/p?api-key=***&q=1"),
    ("http://h/p?key=%s&q=1" % LEAK, "http://h/p?key=***&q=1"),
    ("http://h/p?session_id=%s" % LEAK, "http://h/p?session_id=***"),
    ("http://h/p?X-Amz-Signature=%s&X-Amz-Expires=60" % LEAK,
     "http://h/p?X-Amz-Signature=***&X-Amz-Expires=60"),
    ("http://h/cb#access_token=%s&state=ok" % LEAK, "http://h/cb#access_token=***&state=ok"),
    ("http://h/#/reset?token=%s" % LEAK, "http://h/#/reset?token=***"),
    ("http://alice:%s@h/p" % LEAK, "http://alice:***@h/p"),
    ("http://h/app;jsessionid=%s?x=1" % LEAK, "http://h/app;jsessionid=***?x=1"),
])
def test_url_credentials_are_masked(url, expected):
    assert secrets.redact_url(url) == expected


@pytest.mark.parametrize("url", [
    "http://h/p?page=1&sort=name&q=a%20b",     # encoding is preserved, not rewritten
    "http://h/p?x=1#section-2",
    "http://h:8080/a/b;v=1?x=1",
    "http://user@h/p",                          # a bare username is not a secret
    "http://h/p?keyboard=us&sort_key=name",
    "file:///tmp/x.html",
    "about:blank",
])
def test_url_without_credentials_is_returned_exactly(url):
    assert secrets.redact_url(url) == url


def test_redact_url_still_scrubs_resolved_secrets(monkeypatch):
    monkeypatch.setenv("MY_TOKEN", "abcdef123456")
    secrets.resolve("${MY_TOKEN}")
    try:
        assert secrets.redact_url("http://h/p/abcdef123456/x") == "http://h/p/${MY_TOKEN}/x"
    finally:
        secrets.clear_registry()


# ── redacting a record must not reach into the live buffers ──────────────
# Step records are built from the buffer entries' own __dict__; rewriting those
# in place made get_network_errors answer with the report's masked URL.
def test_redacting_a_step_record_leaves_the_buffer_entries_alone(monkeypatch):
    monkeypatch.setenv("MY_TOKEN", "abcdef123456")
    secrets.resolve("${MY_TOKEN}")
    url = "http://h/ping?token=" + LEAK
    network = NetworkEntry(url=url, method="GET", failure="x")
    console = ConsoleEntry(level="error", text="typed:abcdef123456", location=url + ":3", ts=0.0)
    dialog = DialogEntry(type="alert", message="dlg:abcdef123456", handled="accept",
                         expected=False, ts=0.0)

    record = secrets.scrub_record({
        "expected": None, "actual": None, "ai_reason": None, "ai_suggestion": None,
        "network_errors": [network.__dict__], "console_errors": [console.__dict__],
        "dialogs": [dialog.__dict__]})

    assert record["network_errors"][0]["url"].endswith("token=***")
    assert record["console_errors"][0]["text"] == "typed:${MY_TOKEN}"
    assert record["dialogs"][0]["message"] == "dlg:${MY_TOKEN}"
    assert network.url == url and console.location == url + ":3"
    assert console.text == "typed:abcdef123456" and dialog.message == "dlg:abcdef123456"
