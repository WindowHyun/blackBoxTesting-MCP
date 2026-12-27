"""Credential handling (PRD constraint: credentials externalized + masked).

Scenario steps may reference ``${ENV_VAR}``; values are injected from the
environment at run time and never persisted. The same values are masked before
they reach logs or reports, and any *resolved* sensitive value is scrubbed from
derived strings (URLs, error messages) via :func:`scrub`.
"""
from __future__ import annotations

import json
import logging
import os
import re

from .. import guard

log = logging.getLogger(__name__)

_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

# Shortest resolved value that may be globally substituted out of derived text.
#
# scrub() replaces the value ANYWHERE it appears, so a short one is not a
# secret, it is a common substring: PIN="1" rewrote "?page=1 · 12 rows" into
# "?page=${PIN} · ${PIN}2 rows", and TOKEN="dev" turned "#dev-banner on
# dev.corp" into "#${TOKEN}-banner on ${TOKEN}.corp". The report stops being
# usable as evidence — which is the same reason masking is targeted rather
# than unconditional (CLAUDE.md). Values below this are still masked by FIELD
# NAME (mask_step / interact._display_value); only the derived-text scrub is
# skipped, and it is logged so the choice is visible rather than silent.
_MIN_SCRUBBABLE = 6
_warned_short: set[str] = set()

# Keywords (field names, selectors, env-var names, query/JSON keys) that mark a
# value as sensitive. Matching runs on a COMPACT form of the name — lower-cased
# with "-", "_" and spaces removed — so "api-key", "X_Api_Key" and "apiKey" all
# hit the one needle "apikey". Short tokens ("pw", "otp", "pin") are matched as
# whole words to avoid false hits inside ordinary words ("shipping", "classname").
_SENSITIVE_SUBSTR = {"password", "passwd", "pwd", "token", "secret",
                     "credential", "apikey", "auth",
                     # Header/param spellings that carry a credential but contain
                     # none of the words above (found by the P0 review probe).
                     "accesskey", "privatekey", "sessionid", "sessid", "jwt",
                     "bearer", "passcode", "pincode", "cardnumber", "cvv", "cvc",
                     "signature"}
_SENSITIVE_TOKENS = {"pw", "otp", "pin", "pass", "ssn"}
# Names too short/ambiguous to match inside a longer one ("key" ⊂ "keyboard",
# "sort_key"): sensitive only when they ARE the whole name — e.g. `?key=AIza…`
# or `{"session": …}`.
_SENSITIVE_EXACT = {"key", "session", "sess", "sid", "sig"}
# Korean field/selector names commonly used for credentials.
_SENSITIVE_KO = ("비밀번호", "패스워드", "암호", "인증번호")

_TOKEN_SPLIT = re.compile(r"[^a-z0-9]+")
_SEPARATORS = re.compile(r"[\s_\-]+")

# Resolved values of sensitive ${VAR}s substituted during this process —
# value → placeholder, used by scrub() to clean derived text before reporting.
_RESOLVED_SECRETS: dict[str, str] = {}


def is_sensitive_name(name: str) -> bool:
    """True if a field/selector/env-var name looks credential-bearing."""
    if not name:
        return False
    low = str(name).lower()
    compact = _SEPARATORS.sub("", low)
    if compact in _SENSITIVE_EXACT:
        return True
    if any(k in compact for k in _SENSITIVE_SUBSTR):
        return True
    if any(k in str(name) for k in _SENSITIVE_KO):
        return True
    return any(t in _SENSITIVE_TOKENS for t in _TOKEN_SPLIT.split(low))


# "auth" inside "author" and "token" inside "tokenizer" are accidents of spelling.
_ACCIDENTS = re.compile(r"author(?!i[sz])|tokeni[sz]")


def names_a_credential(name: str | None) -> bool:
    """:func:`is_sensitive_name` for where a false positive costs something (a
    replayed URL or step): only the accidental letters are set aside, so
    "author" does not count and "author_token" still does."""
    return is_sensitive_name(_ACCIDENTS.sub("", str(name or "").lower()))


def resolve(value: str) -> str:
    """Substitute ${VAR} references from the environment.

    Sensitive-named vars have their resolved value remembered so scrub() can
    remove them from any derived string (URL, error text) later.
    """
    if not isinstance(value, str):
        return value

    def _sub(m: re.Match) -> str:
        var = m.group(1)
        if not guard.env_allowed(var):          # SCENARIO_ENV_PREFIXES: stay literal
            return m.group(0)
        val = os.getenv(var)
        if val is None:
            return m.group(0)
        if val and is_sensitive_name(var):
            if len(val) >= _MIN_SCRUBBABLE:
                _RESOLVED_SECRETS[val] = "${" + var + "}"
            elif var not in _warned_short:
                _warned_short.add(var)
                log.warning(
                    "%s resolves to a value shorter than %d chars — it is masked "
                    "by field name but NOT scrubbed from derived report text "
                    "(too short to substitute without corrupting unrelated text).",
                    var, _MIN_SCRUBBABLE)
        return val

    return _VAR.sub(_sub, value)


def unresolved_vars(value: str) -> list[str]:
    """${VAR} references with no matching environment variable (names the
    prefix guardrail blocks are reported by blocked_vars, not here)."""
    if not isinstance(value, str):
        return []
    return [m.group(1) for m in _VAR.finditer(value)
            if guard.env_allowed(m.group(1)) and os.getenv(m.group(1)) is None]


def blocked_vars(value: str) -> list[str]:
    """${VAR} references refused by SCENARIO_ENV_PREFIXES (left literal)."""
    if not isinstance(value, str):
        return []
    return [m.group(1) for m in _VAR.finditer(value) if not guard.env_allowed(m.group(1))]


def clear_registry() -> None:
    """Drop all remembered resolved-secret values.

    Called when a recording flow ends (recorder.reset) and between tests —
    bounds per-process growth and stops scenario A's placeholders from
    rewriting scenario B's report text. Values re-register on the next
    resolve(), so clearing between flows never weakens scrubbing.
    """
    _RESOLVED_SECRETS.clear()


def scrub(text):
    """Clean derived text (page URLs, exception messages, network entries):
    resolved secret values become their ${VAR} placeholder, and credential
    values inside quoted element previews are masked (:func:`redact_markup`)."""
    if not isinstance(text, str) or not text:
        return text
    return redact_markup(unresolve(text))


def unresolve(text: str) -> str:
    """Put ${VAR} placeholders back where a resolved secret value appears.

    Only that: for data that will be replayed (a saved scenario step), where
    masking anything else would change what the replay does."""
    # Longest value first: when one secret is a prefix/substring of another
    # (PW="abc", TOKEN="abcdef"), replacing the short one first would mangle
    # the long one into "${PW}def" and leak its tail.
    for val, placeholder in sorted(_RESOLVED_SECRETS.items(),
                                   key=lambda kv: len(kv[0]), reverse=True):
        # Also as quoted text prints it (YAML, JSON, a Playwright call log).
        for form in (val, val.replace("\\", "\\\\").replace('"', '\\"')):
            if form in text:
                text = text.replace(form, placeholder)
    return text


def scrub_deep(obj):
    """:func:`scrub` every string inside a tool result.

    The one place that keeps a resolved ``${VAR}`` secret from reaching the model
    through a READ tool: the page can echo what was typed anywhere — console
    text, a failed request's URL, a dialog, a tab title or URL, an assertion's
    ``actual`` — and each of those tools used to hand it straight back. Applied
    to dict values and list/tuple items only; ``Image`` and any other object
    pass through untouched. Returns ``obj`` itself (no copy) when nothing in it
    needed cleaning.
    """
    if isinstance(obj, str):
        return scrub(obj)
    if isinstance(obj, dict):
        cleaned = {k: scrub_deep(v) for k, v in obj.items()}
        return obj if all(cleaned[k] is v for k, v in obj.items()) else cleaned
    if isinstance(obj, (list, tuple)):
        items = [scrub_deep(v) for v in obj]
        if all(new is old for new, old in zip(items, obj)):
            return obj
        return items if isinstance(obj, list) else tuple(items)
    return obj


def mask_value(value: str) -> str:
    return "***" if value else value


# Assertion kinds whose `actual`/`expected` ARE the page URL.
_URL_KINDS = ("url_is", "url_contains")
# Step fields that hold a URL as authored (shown in the report's `raw`).
_URL_STEP_KEYS = ("url", "expect_url")
_LOCATION_TAIL = re.compile(r"^(.*?)((?::\d+){1,2})$")


def url_field(value):
    """``redact_url`` for an optional URL-valued report field (None / "" pass through)."""
    return redact_url(value) if isinstance(value, str) and value else value


def redact_location(loc):
    """A console message's ``location`` is ``url:line[:col]`` — redact the URL,
    keep the position (redact_url alone would read ``…?token=x:8`` as the value
    ``x:8``)."""
    if not isinstance(loc, str) or not loc:
        return loc
    m = _LOCATION_TAIL.match(loc)
    return redact_url(m.group(1)) + m.group(2) if m else redact_url(loc)


def scrub_record(record: dict) -> dict:
    """Scrub a finished step record in place: derived text fields plus the
    console/network entries attributed to the step may embed resolved secrets
    (e.g. a token that was part of a navigated URL).

    URL-bearing fields get the NAME-based redaction on top (``redact_url``): the
    page URL, a failed request's URL and a console message's location routinely
    carry a token the APP made up — an OAuth ``#access_token=``, a session id —
    which no ``${VAR}`` registry has ever heard of."""
    for key in ("expected", "actual", "ai_reason", "ai_suggestion"):
        record[key] = scrub(record.get(key))
    record["page_url"] = url_field(record.get("page_url"))
    if (record.get("raw") or {}).get("kind") in _URL_KINDS:
        record["actual"] = url_field(record["actual"])
        record["expected"] = redact_fragment(url_field(record["expected"]))  # may be a piece
    # The evidence entries are the live buffers' own dicts (``__dict__``): copy
    # them first, or the read tools start answering with the report's text.
    for key in ("console_errors", "network_errors", "dialogs"):
        record[key] = [dict(entry) for entry in record.get(key) or []]
    for entry in record["console_errors"]:
        entry["text"] = scrub(entry.get("text"))
        entry["location"] = redact_location(entry.get("location"))
    for entry in record["network_errors"]:
        entry["url"] = url_field(entry.get("url"))
    for entry in record["dialogs"]:
        # A prompt's message can echo back a value the flow just typed.
        entry["message"] = scrub(entry.get("message"))
    return record


def secret_expectation(step: dict, sensitive: bool = False) -> bool:
    """True when an assertion step's ``expected`` holds a credential: it compares
    the value of a credential field, so it is that credential (or a guess at it).

    ``sensitive`` is the runtime's verdict about the element; the names alone
    decide when the element was never found."""
    kind, expected = step.get("kind"), str(step.get("expected") or "")
    target = str(step.get("target", ""))
    if kind == "value_is":
        return sensitive or is_sensitive_name(target)
    if kind == "attribute" and "=" in expected:          # "name" alone holds no value
        name = expected.partition("=")[0].strip()
        return (sensitive or is_sensitive_name(name)
                or (name.lower() == "value" and is_sensitive_name(target)))
    return False


def mask_step(step: dict, *, sensitive_value: bool = False) -> dict:
    """Return a copy of a step with sensitive values masked for reporting.

    ``sensitive_value`` is the verdict the RUNTIME reached about the target
    field (interact inspects the resolved element). Name matching alone reads
    only the selector text, so an opaque one — "#p" on <input type="password">
    — let the plaintext through into the report.
    """
    out = dict(step)
    for key in list(out.keys()):
        if is_sensitive_name(key) and isinstance(out[key], str):
            out[key] = mask_value(out[key])
    for key in _URL_STEP_KEYS:                  # ?token= / #access_token= in an authored URL
        if key in out:
            out[key] = url_field(out[key])
    # Mask a 'value' field when the runtime said so, or the target field name
    # looks sensitive.
    if "value" in out and (sensitive_value
                           or is_sensitive_name(str(out.get("selector", "")))):
        out["value"] = mask_value(str(out["value"]))
    for key in ("url_contains", "body_contains"):    # assert_request's filters
        if key in out:
            out[key] = redact_fragment(out[key])
    if out.get("kind") in _URL_KINDS and out.get("expected"):
        out["expected"] = redact_fragment(out["expected"])
    if out.get("expected") and secret_expectation(out, sensitive_value):
        out["expected"] = mask_value(str(out["expected"]))
    return out


# ── request URL / body redaction ─────────────────────────────────────────
# A login POST body or a ?token= query is exactly what a request assertion
# looks at — and exactly what must not be copied into a report in clear.
#
# Redaction is by NAME (a credential-named key/param), never by guessing at
# values, and it rewrites only what it masks: a URL or body with nothing
# sensitive in it is shown exactly as sent, so the evidence stays readable.
_BODY_MAX_SHOWN = 300
_MASK = "***"


# ── element previews quoted in error text ────────────────────────────────
# Playwright quotes the element it was waiting on into its error messages —
#   locator resolved to <input id="pw" type="password" value="hunter2"/>
# — and that text reaches the model and the report. Nothing in the preview is
# escaped (a quote or ">" inside a value is copied raw) and long previews are
# cut with "…", so there is no closing quote to rely on: from the sensitive
# attribute, mask to the end of the line.
_TAG_OPEN = re.compile(r"<[A-Za-z][\w:-]*(?=\s)")
_TAG_ATTR = re.compile(r'\s([\w:-]+)="')
_CREDENTIAL_TAG = re.compile(r'\stype="(?:password|hidden)"|\sautocomplete="[^"]*password',
                             re.IGNORECASE)
_TAG_LABELS = re.compile(r'\s(?:name|id|aria-label|placeholder|data-testid)="([^"]*)"')
# A textarea's preview shows its CONTENT, which is its value — and often nothing
# in the tag says what kind of value, so all of it is masked.
_TEXTAREA = re.compile(r"<textarea(?=[\s>])")
_TEXTAREA_OPEN = re.compile(r'<textarea(?:\s+[\w:-]+(?:="[^"]*")?)*\s*>')


def _redact_textarea(line: str) -> str:
    tag = _TEXTAREA.search(line)
    if tag is None:
        return line
    opening = _TEXTAREA_OPEN.match(line, tag.start())
    if opening is None:                 # an odd or cut-off tag: nothing after it is safe
        return line[:tag.end()] + " " + _MASK + "…"
    end = opening.end()
    if end == len(line) or line.startswith("</textarea>", end):
        return line
    return line[:end] + _MASK + "…"


# A container's preview hides its children ("…"), but the locator Playwright
# suggests beside it quotes their text — textarea contents included.
_TEXT_HINT = re.compile(r'(>…</[\w:-]+> aka .*?(?:get_by_text\(|has_text=))".*"')


def _redact_tag_line(line: str) -> str:
    line = _redact_textarea(_TEXT_HINT.sub(rf'\1"{_MASK}"', line))
    tag = _TAG_OPEN.search(line)
    if tag is None:
        return line
    rest = line[tag.start():]
    credential = bool(_CREDENTIAL_TAG.search(rest)) or any(
        is_sensitive_name(label) for label in _TAG_LABELS.findall(rest))
    for attr in _TAG_ATTR.finditer(line, tag.start()):
        name = attr.group(1).lower()
        if (credential and name == "value") or (name != "value" and is_sensitive_name(name)):
            return line[:attr.end()] + _MASK + '"…'
    return line


def redact_markup(text: str) -> str:
    """Mask credential values in any HTML element quoted inside ``text``."""
    if "<" not in text or not ('="' in text or "<textarea" in text or ">…</" in text):
        return text
    lines = text.split("\n")
    redacted = [_redact_tag_line(line) for line in lines]
    return text if redacted == lines else "\n".join(redacted)


# ── field values printed by an accessibility snapshot ────────────────────
def _as_snapshot_shows(value: str) -> str:
    # The accessibility tree drops zero-width characters and collapses whitespace.
    return " ".join(value.replace("\u200b", "").replace("\u00ad", "").split())


def mask_field_values(text: str, passwords: set[str], named: set[str]) -> str:
    """Hide what credential fields hold wherever an accessibility snapshot
    printed it.

    ``passwords`` are values of password inputs: masked where the snapshot
    prints a value and, when long enough to be unambiguous, anywhere else.
    ``named`` are values of fields that merely have a credential-like name:
    masked only where a value is printed.
    """
    slots: set[str] = set()
    for value in passwords | named:
        shown = _as_snapshot_shows(value)
        if shown:
            quoted = shown.replace("\\", "\\\\").replace('"', '\\"')
            slots |= {shown, f'"{quoted}"'}       # YAML quotes some values
    if not slots:
        return text
    lines = text.split("\n")
    for i, line in enumerate(lines):
        for slot in sorted(slots, key=len, reverse=True):
            if line.endswith(": " + slot):
                lines[i] = line[:-len(slot)] + _MASK
                break
    text = "\n".join(lines)
    for value in sorted(map(_as_snapshot_shows, passwords), key=len, reverse=True):
        if len(value) >= _MIN_SCRUBBABLE:
            text = text.replace(value, _MASK)
    return text


def _redact_json(obj):
    """Mask the value of every credential-named key — the WHOLE value, so a
    sensitive key holding an object/array (``{"credentials": {"password": …}}``,
    ``{"tokens": ["a", "b"]}``) is masked too. Empty values (null, "", 0, [])
    stay visible: "the password was sent empty" is evidence, not a secret."""
    if isinstance(obj, dict):
        return {k: (_MASK if is_sensitive_name(str(k)) and v else _redact_json(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact_json(v) for v in obj]
    if isinstance(obj, str) and any(c in obj for c in ":=<"):
        # A string can itself carry a document — the usual GraphQL transport is
        # {"query": "mutation { login(password: \"x\") … }"}.
        return _redact_text(obj)
    return obj


def _mask_pairs(qs: str) -> str:
    """``a=1&token=x`` → ``a=1&token=***`` — byte-preserving except the values
    of credential-named pairs (so unrelated encoding is not rewritten)."""
    from urllib.parse import unquote_plus
    out = []
    for seg in qs.split("&"):
        k, eq, v = seg.partition("=")
        out.append(f"{k}={_MASK}" if eq and v and is_sensitive_name(unquote_plus(k)) else seg)
    return "&".join(out)


_PATH_PARAM = re.compile(r";([^;/?#=]+)=([^;/?#]*)")      # ;jsessionid=… (servlet path params)


def _mask_path_params(path: str) -> str:
    return _PATH_PARAM.sub(
        lambda m: f";{m.group(1)}={_MASK}"
        if m.group(2) and is_sensitive_name(m.group(1)) else m.group(0), path)


def redact_url(url: str) -> str:
    """Mask credentials in a URL, then scrub(): the password in ``user:pass@``,
    credential-named query parameters, ``;jsessionid=``-style path parameters,
    and credential-named pairs in the fragment (OAuth implicit flow returns
    ``#access_token=…``; hash routers use ``#/reset?token=…``)."""
    from urllib.parse import urlsplit, urlunsplit
    try:
        parts = urlsplit(url)
        netloc = parts.netloc
        if "@" in netloc:
            userinfo, _, hostport = netloc.rpartition("@")
            user, colon, pw = userinfo.partition(":")
            if colon and pw:
                netloc = f"{user}:{_MASK}@{hostport}"
        url = urlunsplit(parts._replace(
            netloc=netloc,
            path=_mask_path_params(parts.path),
            query=_mask_pairs(parts.query) if parts.query else parts.query,
            fragment=_mask_pairs(parts.fragment) if "=" in parts.fragment else parts.fragment))
    except Exception:
        pass
    return scrub(url)


# Free-text bodies (multipart, XML, GraphQL, truncated JSON, key=value lines).
# `name<sep>value` with the name tested by is_sensitive_name — so GraphQL's
# `login(password: "x")`, JSON cut off at the 4000-char capture limit
# (`"password":"x"` still visible), and `password=x` lines are all masked.
_KV = re.compile(
    r"""(["']?)([A-Za-z0-9_.\-]{1,64})\1(\s*[:=]\s*)"""
    r"""("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'"""
    r"""|(?:\$\{[A-Za-z_][A-Za-z0-9_]*\}|[^\s,;&)}\]"'])+)""")    # ${VAR} stays whole
_MULTIPART = re.compile(
    r"""(Content-Disposition:[^\r\n]*?\bname="([^"]*)"[^\r\n]*\r?\n"""
    r"""(?:[^\r\n]+\r?\n)*\r?\n)(.*?)(?=\r?\n--)""", re.IGNORECASE | re.DOTALL)
_XML_ELEM = re.compile(r"<([A-Za-z_][\w:.\-]*)((?:\s[^<>]*)?)>([^<>]+)</\1\s*>")


def _kv_sub(m: re.Match) -> str:
    quote, name, sep, val = m.groups()
    if not is_sensitive_name(name) or val in ('""', "''"):
        return m.group(0)
    q = val[0] if val[0] in "\"'" else ""
    return f"{quote}{name}{quote}{sep}{q}{_MASK}{q}"


def _redact_text(text: str) -> str:
    text = _MULTIPART.sub(
        lambda m: m.group(1) + _MASK if is_sensitive_name(m.group(2)) and m.group(3).strip()
        else m.group(0), text)
    text = _XML_ELEM.sub(
        lambda m: f"<{m.group(1)}{m.group(2)}>{_MASK}</{m.group(1)}>"
        if is_sensitive_name(m.group(1)) and m.group(3).strip() else m.group(0), text)
    return _KV.sub(_kv_sub, text)


KV_PAIR = _KV      # export swaps a pair's value for a placeholder


def has_literal_credential(text: str) -> bool:
    """True when a URL or request-body fragment carries a credential value in
    clear. ``${VAR}`` placeholders and empty values do not count."""
    bare = _VAR.sub("", text)
    try:
        doc = json.loads(bare)
    except (ValueError, TypeError):
        # Count the masks, don't compare strings: the URL parser also normalises
        # ("/search?" comes back as "/search"), which hides nothing.
        return _redact_text(redact_url(bare)).count(_MASK) > bare.count(_MASK)
    return _redact_json(doc) != doc


def redact_fragment(text):
    """An assert_request filter as it may be written down: exactly as given
    unless it carries a literal credential value."""
    if not isinstance(text, str) or not text or not has_literal_credential(text):
        return text
    try:
        return json.dumps(_redact_json(json.loads(text)), ensure_ascii=False)
    except (ValueError, TypeError):
        return _redact_text(redact_url(text))


def redact_body(body: str | None, limit: int = _BODY_MAX_SHOWN) -> str | None:
    """A request body made safe to show: credential-named JSON keys / form
    fields / multipart parts / XML elements / ``key: value`` pairs masked,
    resolved ${VAR} secrets scrubbed, length capped."""
    if not body:
        return body
    import json
    from urllib.parse import parse_qsl, urlencode
    text = body
    try:
        text = json.dumps(_redact_json(json.loads(body)), ensure_ascii=False)
    except (ValueError, TypeError):
        if "=" in body and "\n" not in body.strip() and "{" not in body:
            try:
                pairs = parse_qsl(body, keep_blank_values=True)
                if pairs:
                    text = urlencode([(k, _MASK if is_sensitive_name(k) and v else v)
                                      for k, v in pairs], safe="*")
            except Exception:
                pass
        text = _redact_text(text)
    text = scrub(text)
    return text if len(text) <= limit else text[:limit] + f"…(+{len(text) - limit}자)"
