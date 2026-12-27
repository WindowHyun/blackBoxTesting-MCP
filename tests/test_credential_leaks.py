"""A password the model never typed must not come back to it.

Three ways it did, found by reading every place page content is turned into text:

- the a11y snapshot prints a field's current value, and only fields with a
  credential-like NAME were masked, so an unlabeled or oddly labeled password
  field (prefilled, autofilled) showed its value;
- axe names a node by its value: ``input[value="hunter2"]``;
- Playwright quotes the element, and the text being typed, in error messages,
  which reach tool replies and saved reports.

Each leak test has a negative control: ordinary values stay readable.
"""
from __future__ import annotations

import json

import pytest

from blackbox_mcp import cli
from blackbox_mcp.config import CONFIG
from blackbox_mcp.testing import a11y, export, recorder, report, runner, secrets
from blackbox_mcp.tools import _registry
from blackbox_mcp.tools.a11y import check_accessibility
from blackbox_mcp.tools.analyze import analyze_page
from blackbox_mcp.tools.assertion import assert_
from blackbox_mcp.tools.generate import generate_scenario
from blackbox_mcp.tools.interact import interact
from blackbox_mcp.tools.request import assert_request
from blackbox_mcp.tools.snapshot import snapshot

SECRET = "Zq7-never-shown"


# ── quoted elements in error text (pure) ─────────────────────────────────
@pytest.mark.parametrize("tag", [
    f'<input type="password" value="{SECRET}"/>',
    f'<input id="pw" type="password" name="p" value="{SECRET}">',
    f'<input type="hidden" name="csrf" value="{SECRET}"/>',
    f'<input autocomplete="current-password" value="{SECRET}"/>',
    f'<input name="api_key" value="{SECRET}"/>',
    f'<input aria-label="비밀번호" value="{SECRET}"/>',
    f'<div data-token="{SECRET}">…</div>',
    # Nothing in a preview is escaped, and long previews are cut off.
    f'<input type="password" value="a"b>c/{SECRET}"/>',
    f'<input type="password" value="{SECRET}…',
])
def test_a_quoted_credential_element_is_masked(tag):
    message = f"Call log:\n  - waiting for locator(\"#x\")\n    - locator resolved to {tag}"
    out = secrets.scrub(message)
    assert SECRET not in out and "***" in out
    assert "waiting for locator(\"#x\")" in out


@pytest.mark.parametrize("text", [
    '<input type="text" name="q" value="shoes"/>',
    '<input id="zip" value="06236"/>',
    '<a href="/docs" data-testid="help">password help</a>',
    'the value="x" of a < b is not markup',
    "",
])
def test_ordinary_text_is_left_exactly_as_it_was(text):
    assert secrets.redact_markup(text) is text


@pytest.mark.parametrize("preview", [
    f"locator resolved to <textarea>{SECRET}</textarea>",
    f'locator resolved to <textarea id="t" disabled name="x">{SECRET}↵more</textarea>',
    f'1) <textarea disabled>{SECRET}</textarea> aka get_by_text("{SECRET}")',
    f'1) <textarea id="q"q">{SECRET}',                      # a tag nothing can parse
    f'1) <section>…</section> aka get_by_text("Keys{SECRET}")',
    f'2) <div>…</div> aka locator("div").filter(has_text="API key{SECRET}")',
])
def test_a_quoted_textarea_never_shows_its_content(preview):
    assert SECRET not in secrets.redact_markup(preview)


@pytest.mark.parametrize("text", [
    '<textarea id="t" disabled></textarea>',
    '<textareas name="q">custom element</textareas>',
    '2) <h2>Keys</h2> aka get_by_role("heading", name="Keys")',
    '3) <p class="w">x</p> aka get_by_text("x")',
])
def test_previews_with_nothing_to_hide_are_unchanged(text):
    assert secrets.redact_markup(text) is text


def test_a_typed_markup_payload_is_exported_exactly():
    """The step is replayed: masking inside it would change what gets typed."""
    payload = '<input type="password" value="x"> <b data-token="abc">'
    step, _ = export.build_step("interact", {"action": "type", "selector": "#comment",
                                             "value": payload})
    assert step["value"] == payload


def test_a_registered_secret_is_found_in_its_quoted_form(monkeypatch):
    value = 'p@ss "q" \\z'
    monkeypatch.setenv("QUOTED_PW", value)
    secrets.resolve("${QUOTED_PW}")
    try:
        assert secrets.scrub(f"- textbox: {value}") == "- textbox: ${QUOTED_PW}"
        assert secrets.scrub('- textbox: "p@ss \\"q\\" \\\\z"') == '- textbox: "${QUOTED_PW}"'
    finally:
        secrets.clear_registry()


def test_scrub_deep_cleans_quoted_elements_with_nothing_registered():
    secrets.clear_registry()
    out = secrets.scrub_deep({"error": f'<input type="password" value="{SECRET}">', "n": 1})
    assert SECRET not in out["error"] and out["n"] == 1


# ── snapshot field values (pure) ─────────────────────────────────────────
def test_mask_field_values_covers_every_way_a_value_is_printed():
    text = "\n".join([
        "- textbox: Ab1-plain",
        '- textbox "label": Ab1-plain',
        "  - text: Ab1-plain",
        '- textbox: "4821"',
        '- textbox [ref=e3]: "p@ss: \\"q\\""',
        "- textbox: two words",
        "- paragraph: you typed Ab1-plain",
    ])
    out = secrets.mask_field_values(text, {"Ab1-plain", "4821", 'p@ss: "q"', "two   words"},
                                    set())
    for leaked in ("Ab1-plain", "4821", "p@ss", "two words"):
        assert leaked not in out


def test_mask_field_values_only_touches_value_positions_for_named_fields():
    text = "- textbox: Kim\n- heading: Kim's orders\n- text: Kimono"
    out = secrets.mask_field_values(text, set(), {"Kim"})
    assert out == "- textbox: ***\n- heading: Kim's orders\n- text: Kimono"


# ── snapshot (browser) ───────────────────────────────────────────────────
_FIELD_PAGES = {
    "unlabeled": f"<input type=password value='{SECRET}'>",
    "hint": f"<input type=password placeholder='6+ characters' value='{SECRET}'>",
    "labeled": f"<label>Secret phrase<input type=password placeholder=h value='{SECRET}'></label>",
    "autocomplete": f"<input autocomplete=new-password value='{SECRET}'>",
    "revealed": f"<input name=password value='{SECRET}'>",       # "show password" turned on
    "textarea": f"<textarea name=api_key>{SECRET}</textarea>",
    "in a form": f"<form><textarea id=client_secret>{SECRET}</textarea></form>",
    "shadow": "<div id=h></div><script>h.attachShadow({mode:'open'}).innerHTML="
              f"'<input type=password value={SECRET}>'</script>",
    "iframe": f"<iframe srcdoc='<input type=password value={SECRET}>'></iframe>",
}


@pytest.mark.parametrize("mode, depth", [("a11y", None), ("a11y", 20), ("dom", None)],
                         ids=["a11y", "ai", "dom"])
@pytest.mark.parametrize("case", list(_FIELD_PAGES))
async def test_no_snapshot_prints_a_credential_field_value(session, case, mode, depth):
    await session.page.set_content(_FIELD_PAGES[case])
    if case == "iframe":
        await session.page.frames[1].wait_for_selector("input")
    text = await snapshot(mode=mode, depth=depth)
    assert SECRET not in text


async def test_ordinary_values_beside_a_password_stay_visible(session):
    await session.page.set_content(
        f"<input aria-label=City value=Busan><input type=password value='{SECRET}'>")
    text = await snapshot(mode="a11y")
    assert '"City": Busan' in text and SECRET not in text


# ── accessibility findings ───────────────────────────────────────────────
def test_axe_selectors_lose_field_values_and_url_tokens():
    out = a11y._clean_target(f'input[value="{SECRET}"] a[href="/cb?token={SECRET}"] '
                             f'div[data-token="{SECRET}"] li[data-id="7"]')
    assert SECRET not in out
    assert out == ('input[value="***"] a[href="/cb?token=***"] '
                   'div[data-token="***"] li[data-id="7"]')


async def test_accessibility_findings_do_not_carry_a_password(session):
    await session.page.set_content(
        f"<input type=password value='{SECRET}'><input type=password value=other>")
    result = await check_accessibility()
    assert result["findings"], "the unlabeled fields should be reported"
    assert SECRET not in json.dumps(result, ensure_ascii=False)


# ── errors ───────────────────────────────────────────────────────────────
@pytest.fixture
def short_timeout(monkeypatch):
    monkeypatch.setattr("blackbox_mcp.tools.interact.CONFIG",
                        type(CONFIG)(**{**vars(CONFIG), "selector_timeout_ms": 700}))


@pytest.mark.parametrize("action, value", [("click", None), ("type", "Typed-Literal-9"),
                                           ("type_keys", "Typed-Literal-9")])
async def test_a_failed_action_quotes_no_password(session, short_timeout, action, value):
    await session.page.set_content(f"<input id=f2 type=password value='{SECRET}' disabled>")
    result = await interact(action, "#f2", value)
    assert result["ok"] is False and "Timeout" in result["error"]
    assert SECRET not in result["error"] and "Typed-Literal-9" not in result["error"]


async def test_a_failed_action_on_an_ordinary_field_still_quotes_it(session, short_timeout):
    await session.page.set_content("<input id=q name=q value=shoes disabled>")
    result = await interact("type", "#q", "Typed-Literal-9")
    assert "Typed-Literal-9" in result["error"] and "shoes" in result["error"]


_KEY_FORM = (f"<section><label>API key<textarea name=api_key disabled>{SECRET}</textarea>"
             "</label></section><section><textarea></textarea></section>")


@pytest.mark.parametrize("selector", ["css=textarea[name=api_key]", "css=section"])
async def test_a_failed_action_quotes_no_textarea_content(session, short_timeout, selector):
    await session.page.set_content(_KEY_FORM)
    result = await interact("check", selector)
    assert result["ok"] is False
    assert SECRET[:8] not in result["error"]


async def test_page_readers_leave_textarea_content_out(session, tmp_path):
    page = tmp_path / "keys.html"
    page.write_text(f"<meta charset=utf-8><main>{_KEY_FORM}<button>Save</button></main>",
                    encoding="utf-8")
    kit = await generate_scenario("save a key", page.as_uri())
    analysis = await analyze_page()
    outline = await snapshot(mode="dom")
    for out in (kit, analysis, outline):
        assert SECRET not in json.dumps(out, ensure_ascii=False)
    assert "API key" in json.dumps(analysis, ensure_ascii=False)     # the label survives


@pytest.mark.parametrize("name, hidden", [("api_key", True), ("author", False)])
async def test_analyze_keeps_back_option_values_of_a_credential_select(session, name, hidden):
    """An option's value is not on screen, so only analyze_page would hand it over."""
    await session.page.set_content(
        f"<form><select name={name}><option value=''>Choose</option>"
        "<option value='opt-value-9931'>Production</option></select></form>")
    analysis = await analyze_page()
    options = analysis["forms"][0]["fields"][0]["options"]
    assert [o["text"] for o in options] == ["Choose", "Production"]
    assert options[0]["value"] == ""                      # "nothing chosen" stays visible
    assert options[1]["value"] == ("***" if hidden else "opt-value-9931")
    assert ("opt-value-9931" in json.dumps(analysis)) is (not hidden)


@pytest.mark.parametrize("markup", [
    f"<input id=f name=password value='{SECRET}'>",       # "show password" turned on
    f"<textarea id=f name=api_key>{SECRET}</textarea>",
])
@pytest.mark.parametrize("kind, expected", [("value_is", "x"), ("attribute", "value=x")])
async def test_an_assertion_masks_a_field_named_like_a_credential(session, markup, kind,
                                                                  expected):
    await session.page.set_content(markup)
    result = await assert_(kind=kind, target="css=#f", expected=expected)
    assert result["passed"] is False and SECRET not in json.dumps(result)


async def test_an_assertion_still_shows_an_ordinary_value(session):
    await session.page.set_content("<input id=f name=city value=Busan>")
    result = await assert_(kind="value_is", target="css=#f", expected="Seoul")
    assert result["actual"] == "Busan"


# A field can say it is a credential only through its own name or id: the selector
# says nothing and it is not a password input.
@pytest.mark.parametrize("markup", [
    "<input id=k name=api_key>",
    "<textarea id=k name=client_secret></textarea>",
    "<input id=k name=author_token>",
])
async def test_typing_into_a_field_named_like_a_credential_is_never_saved(session, markup):
    await session.page.set_content(markup)
    await recorder.run_and_record("interact", interact, (), {
        "action": "type", "selector": "css=#k", "value": "sk-live-Literal-7"})
    steps, _ = recorder.scenario_steps(include_failed=True)
    assert "sk-live-Literal-7" not in json.dumps([steps, recorder.steps()], ensure_ascii=False)
    assert "${" in steps[0]["value"]


@pytest.mark.parametrize("key, saved, shown", [
    ("Q", "${SECRET}", "***"),        # one character is typed into the field
    ("Tab", "Tab", "Tab"),            # a named key is not
])
async def test_a_key_pressed_into_a_credential_field(session, key, saved, shown):
    await session.page.set_content("<input id=k name=api_key>")
    await recorder.run_and_record("interact", interact, (), {
        "action": "press", "selector": "css=#k", "value": key})
    assert recorder.scenario_steps(include_failed=True)[0][0]["value"] == saved
    assert recorder.steps()[0]["raw"]["value"] == shown


@pytest.mark.parametrize("name, saved, shown", [
    ("api_key", "${SECRET}", "***"),
    ("author", "opt-value-9931", "opt-value-9931"),
])
async def test_an_option_picked_in_a_credential_select_is_not_saved(session, name, saved, shown):
    await session.page.set_content(
        f"<select id=k name={name}><option value=''>Choose</option>"
        "<option value='opt-value-9931'>Production</option></select>")
    await recorder.run_and_record("interact", interact, (), {
        "action": "select", "selector": "css=#k", "value": "opt-value-9931"})
    assert recorder.scenario_steps(include_failed=True)[0][0]["value"] == saved
    assert recorder.steps()[0]["raw"]["value"] == shown
    assert await session.page.locator("#k").input_value() == "opt-value-9931"


async def test_typing_into_an_author_field_is_saved_as_typed(session):
    """ "auth" inside "author" must not make the replay demand a variable."""
    await session.page.set_content("<input id=k name=author>")
    await recorder.run_and_record("interact", interact, (), {
        "action": "type", "selector": "css=#k", "value": "Kim Writer"})
    assert recorder.scenario_steps(include_failed=True)[0][0]["value"] == "Kim Writer"


# An assertion carries its expected value, and on a password field that value IS
# the password (or a guess at it).
_PW_PAGE = "<meta charset=utf-8><input id=f type=password>"
_EXPECTATIONS = [("value_is", "Expected-Literal-7"), ("attribute", "value=Expected-Literal-7")]


@pytest.mark.parametrize("kind, expected", _EXPECTATIONS)
async def test_a_password_expectation_is_masked_in_the_report(session, tmp_path, monkeypatch,
                                                              kind, expected):
    monkeypatch.setattr(report, "CONFIG",
                        type(CONFIG)(**{**vars(CONFIG), "report_dir": tmp_path}))
    page = tmp_path / "pw.html"
    page.write_text(_PW_PAGE, encoding="utf-8")
    result = await runner.run([
        {"action": "navigate", "url": page.as_uri()},
        {"action": "assert", "kind": kind, "target": "#f", "expected": expected},
    ], name="leak")
    files = report.save(result, formats="all")
    saved = "".join(p.read_text(encoding="utf-8") for p in map(type(tmp_path), files.values()))
    assert result["summary"]["failed"] == 1
    assert "Expected-Literal-7" not in saved + json.dumps(result, ensure_ascii=False)


@pytest.mark.parametrize("kind, expected", _EXPECTATIONS)
def test_a_recorded_password_expectation_is_exported_as_a_placeholder(kind, expected):
    step, _ = export.build_step("assert_", {"kind": kind, "target": "#f", "expected": expected},
                                sensitive=True)
    assert "Expected-Literal-7" not in step["expected"] and "${" in step["expected"]
    if kind == "attribute":
        assert step["expected"].startswith("value=${")


async def test_the_recorder_flow_keeps_a_password_expectation_out_of_both_files(
        session, tmp_path, monkeypatch):
    await session.page.set_content(_PW_PAGE)
    for kind, expected in _EXPECTATIONS:
        await recorder.run_and_record(
            "assert_", assert_, (), {"kind": kind, "target": "#f", "expected": expected})
    steps, _ = recorder.scenario_steps(include_failed=True)
    records = recorder.steps()
    assert len(steps) == 2 and len(records) == 2
    assert "Expected-Literal-7" not in json.dumps([steps, records], ensure_ascii=False)


@pytest.mark.parametrize("step", [
    {"kind": "value_is", "target": "#city", "expected": "Busan"},
    {"kind": "attribute", "target": "#f", "expected": "type=password"},
    {"kind": "text_equals", "target": "#password-help", "expected": "8 characters or more"},
])
def test_ordinary_expectations_stay_readable(step):
    assert secrets.mask_step(step)["expected"] == step["expected"]
    exported, _ = export.build_step("assert_", step)
    assert exported["expected"] == step["expected"]


# assert_request's filters are written down as well, and a login assertion
# naturally carries the password it expects (or must not see).
_REQUEST_FILTERS = [
    ("body_contains", '"password":"Expected-Literal-7"'),
    ("body_contains", "user=a&pw=Expected-Literal-7"),
    ("url_contains", "password=Expected-Literal-7"),
    ("url_contains", "http://h/login?password=Expected-Literal-7"),
]


@pytest.mark.parametrize("key, fragment", _REQUEST_FILTERS)
def test_a_password_in_a_request_filter_is_masked_and_exported_as_a_placeholder(key, fragment):
    call = {"url_contains": "/login", key: fragment}
    assert "Expected-Literal-7" not in secrets.mask_step(call)[key]
    step, _ = export.build_step("assert_request", call)
    assert "Expected-Literal-7" not in step[key] and "${" in step[key]


@pytest.mark.parametrize("key, fragment", [
    ("body_contains", '"qty":2'),
    ("body_contains", '"password":"${PASSWORD}"'),
    ("body_contains", "password="),
    ("url_contains", "/api/orders?page=2"),
    # A URL parser normalises these; that alone must not read as a credential.
    ("url_contains", "/search?"),
    ("url_contains", "/app#"),
    ("url_contains", "HTTP://h/api"),
    ("url_contains", "?"),
])
def test_ordinary_request_filters_are_written_as_given(key, fragment):
    call = {"url_contains": "/login", key: fragment}
    assert secrets.mask_step(call)[key] == fragment
    step, _ = export.build_step("assert_request", call)
    assert step[key] == fragment


def test_a_placeholder_already_in_a_filter_survives_next_to_a_literal():
    export.reset()
    step, _ = export.build_step("assert_request", {
        "url_contains": "/login", "body_contains": "user=a&password=${PW}&token=Expected-Literal-7"})
    assert step["body_contains"] == "user=a&password=${PW}&token=${TOKEN}"


# A credential can sit in the address itself, and the saved scenario keeps it.
_URLS = [
    ("http://h/login?password=Expected-Literal-7", "http://h/login?password=${PASSWORD}"),
    ("http://admin:Expected-Literal-7@h/x?page=2", "http://admin:${PASSWORD}@h/x?page=2"),
    ("http://h/#access_token=Expected-Literal-7", "http://h/#access_token=${TOKEN}"),
    ("http://h/#/reset?token=Expected-Literal-7&lang=ko", "http://h/#/reset?token=${TOKEN}&lang=ko"),
]


@pytest.mark.parametrize("url, saved", _URLS)
def test_a_credential_in_a_url_is_saved_as_a_placeholder(url, saved):
    for tool, args, field in (
            ("navigate", {"url": url}, "url"),
            ("expect_popup", {"trigger": "#open", "expect_url": url}, "expect_url"),
            ("assert_", {"kind": "url_is", "target": "", "expected": url}, "expected")):
        export.reset()
        step, _ = export.build_step(tool, args)
        assert step[field] == saved, tool


@pytest.mark.parametrize("url", [
    "http://h/search?q=busan&page=2", "http://user@h/", "http://h/a?", "HTTP://h/a#",
    "file:///tmp/a.html", "${BASE_URL}/login?password=${PASSWORD}",
])
def test_ordinary_urls_are_saved_as_given(url):
    export.reset()
    assert export.build_step("navigate", {"url": url})[0]["url"] == url


# A url_contains expectation is a PIECE of an address, which URL redaction
# alone does not recognise.
@pytest.mark.parametrize("expected, shown", [
    ("token=Expected-Literal-7", "token=***"),
    ("password=Expected-Literal-7&next=1", "password=***&next=1"),
    ("http://h/?token=Expected-Literal-7", "http://h/?token=***"),
    ("page=2", "page=2"),
])
def test_a_url_fragment_expectation_is_masked_in_the_report(expected, shown):
    raw = secrets.mask_step({"kind": "url_contains", "target": "", "expected": expected})
    record = secrets.scrub_record({"raw": raw, "expected": expected, "actual": "http://h/"})
    assert raw["expected"] == shown and record["expected"] == shown


def test_a_resolved_secret_in_a_url_keeps_its_own_variable(monkeypatch):
    monkeypatch.setenv("API_TOKEN", "Resolved-Literal-8")
    secrets.resolve("${API_TOKEN}")
    step, _ = export.build_step("navigate", {"url": "http://h/?token=Resolved-Literal-8"})
    assert step["url"] == "http://h/?token=${API_TOKEN}"


# Reports mask these out of caution ("author" contains "auth"); a saved scenario
# must not, or the replay starts demanding a variable for ordinary data.
@pytest.mark.parametrize("tool, field, value", [
    ("navigate", "url", "http://h/s?author=kim"),
    ("navigate", "url", "http://h/s?authority=x&tokenizer=bpe"),
    ("assert_request", "body_contains", '"author":"kim"'),
    ("assert_request", "url_contains", "author=kim"),
])
def test_names_that_only_contain_a_credential_word_are_saved_as_given(tool, field, value):
    export.reset()
    assert export.build_step(tool, {"url_contains": "/s", field: value})[0][field] == value


@pytest.mark.parametrize("name", ["key", "sid", "session", "authorization",
                                  "author_token", "author_password"])
def test_names_that_can_hold_a_key_or_session_id_are_placeholders(name):
    export.reset()
    step, _ = export.build_step("navigate", {"url": f"http://h/s?{name}=Expected-Literal-7"})
    assert "Expected-Literal-7" not in step["url"] and f"?{name}=${{" in step["url"]


def test_an_everyday_name_does_not_shield_the_password_beside_it():
    export.reset()
    step, _ = export.build_step("navigate", {"url": "http://h/s?author=kim&password=Expected-Literal-7"})
    assert step["url"] == "http://h/s?author=kim&password=${PASSWORD}"


@pytest.mark.parametrize("body", [
    '{"password":{"value":"Expected-Literal-7"}}',
    '{"credentials":["Expected-Literal-7"]}',
    "<password>Expected-Literal-7</password>",
])
def test_a_shape_that_cannot_be_rewritten_becomes_one_placeholder(body):
    export.reset()
    step, _ = export.build_step("assert_request", {"url_contains": "/login", "body_contains": body})
    assert step["body_contains"] == "${SECRET}"


def test_the_exported_placeholder_is_the_one_the_typed_password_got():
    """One env var replays both the typing and the request check."""
    export.reset()
    typed, _ = export.build_step("interact", {"action": "type", "selector": "#password",
                                              "value": "Expected-Literal-7"}, sensitive=True)
    asserted, _ = export.build_step("assert_request", {
        "url_contains": "/login", "body_contains": '"password":"Expected-Literal-7"'})
    assert typed["value"] == "${PASSWORD}"
    assert asserted["body_contains"] == '"password":"${PASSWORD}"'


async def test_a_request_assertion_does_not_echo_the_password(session, tmp_path, monkeypatch):
    monkeypatch.setattr(report, "CONFIG",
                        type(CONFIG)(**{**vars(CONFIG), "report_dir": tmp_path}))
    filters = {"url_contains": "password=Expected-Literal-7",
               "body_contains": '"password":"Expected-Literal-7"'}
    reply = await assert_request(**filters)
    result = await runner.run([{"action": "assert_request", **filters}], name="leak")
    files = report.save(result, formats="all")
    saved = "".join(p.read_text(encoding="utf-8") for p in map(type(tmp_path), files.values()))
    assert "Expected-Literal-7" not in json.dumps([reply, result], ensure_ascii=False) + saved


async def test_saved_report_of_a_failed_step_holds_no_password(session, short_timeout,
                                                               tmp_path, monkeypatch):
    monkeypatch.setattr(report, "CONFIG",
                        type(CONFIG)(**{**vars(CONFIG), "report_dir": tmp_path}))
    page = tmp_path / "locked.html"
    page.write_text(f"<input id=f2 type=password value='{SECRET}' disabled>", encoding="utf-8")
    result = await runner.run([
        {"action": "navigate", "url": page.as_uri()},
        {"action": "interact", "type": "type", "selector": "#f2", "value": "Typed-Literal-9"},
    ], name="leak")
    files = report.save(result, formats="all")
    saved = "".join(p.read_text(encoding="utf-8") for p in map(type(tmp_path), files.values()))
    assert result["summary"]["failed"] == 1
    for leaked in (SECRET, "Typed-Literal-9"):
        assert leaked not in json.dumps(result, ensure_ascii=False) and leaked not in saved


async def test_an_exception_leaving_a_tool_is_scrubbed():
    async def boom(selector: str) -> dict:
        raise ValueError(f'resolved to <input type="password" value="{SECRET}">')

    async def plain(selector: str) -> dict:
        raise ValueError("nothing to hide")

    with pytest.raises(RuntimeError) as hidden:
        await _registry._with_scrub(boom)("#a")
    assert SECRET not in str(hidden.value) and "ValueError" in str(hidden.value)
    assert hidden.value.__suppress_context__          # the original is not chained on
    with pytest.raises(ValueError, match="nothing to hide"):
        await _registry._with_scrub(plain)("#a")      # untouched errors keep their type


def test_a_scenario_that_blows_up_is_reported_without_the_password():
    result = cli._errored_result("s", RuntimeError(
        f'locator resolved to <input type="password" value="{SECRET}">'))
    assert SECRET not in json.dumps(result, ensure_ascii=False)
    assert "RuntimeError" in result["steps"][0]["actual"]


async def test_a_prefilled_password_stays_out_of_a_generated_scenario(session, tmp_path):
    page = tmp_path / "login.html"
    page.write_text(f"<input id=pw type=password value='{SECRET}'><button>Log in</button>",
                    encoding="utf-8")
    out = await generate_scenario("check the login", page.as_uri())
    assert out["kit"]["interactive_elements"], "the form should have been read"
    assert SECRET not in json.dumps(out, ensure_ascii=False)
