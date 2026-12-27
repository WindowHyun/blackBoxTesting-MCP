"""CI entrypoint — run saved scenarios without any MCP client.

`ui-blackbox run <scenario ...>` executes library scenarios (or step-JSON
files) with the same runner/report engine the MCP tools use, prints a summary,
and exits non-zero on failure so pipelines can gate on it. Unlike the MCP
server, stdout here is ours — printing is fine.

    ui-blackbox run smoke_login                      # library scenario
    ui-blackbox run ./steps.json --format all        # step file
    ui-blackbox run a b c --junit results.xml        # suite + JUnit for CI
    ui-blackbox run a b c --parallel 3 --junit r.xml # one subprocess each, merged JUnit
    ui-blackbox run --all --tag smoke                # library scenarios with a 'smoke' step tag
    ui-blackbox run --all --priority high --priority critical
    ui-blackbox list --tag 'JIRA-*'                  # preview what a filter selects
    ui-blackbox validate smoke_login ./steps.json    # lint steps, run nothing
    ui-blackbox run smoke_login --strict             # refuse to run on ANY issue
    ui-blackbox doctor                               # environment self-check
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

EXIT_OK, EXIT_FAILED, EXIT_ERROR = 0, 1, 2


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version("ui-blackbox-mcp")
    except PackageNotFoundError:  # editable/odd installs
        return "unknown"


def _load_steps(ref: str) -> tuple[str, list[dict]]:
    """Resolve a scenario reference: a .json step file path, or a library name."""
    path = Path(ref)
    if path.suffix == ".json" and path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        steps = data.get("steps", data) if isinstance(data, dict) else data
        if not isinstance(steps, list):
            raise ValueError(f"{ref}: expected a steps array or {{'steps': [...]}}")
        name = data.get("name", path.stem) if isinstance(data, dict) else path.stem
        return name, steps
    from .testing import library
    return ref, library.load(ref)


def _error_line(exc: Exception) -> str:
    """An exception as it may be printed or written into a report."""
    from .testing import secrets
    return secrets.scrub(f"{type(exc).__name__}: {exc}")


def _errored_result(name: str, exc: Exception) -> dict:
    """A synthetic failed result so one scenario blowing up (browser launch,
    disk-full save…) doesn't discard the whole suite's aggregate/JUnit."""
    line = _error_line(exc)
    return {"name": name, "meta": {},
            "summary": {"total": 1, "passed": 0, "failed": 1, "skipped": 0,
                        "pass_rate": 0.0},
            "steps": [{"step": 1, "action": "run", "passed": False,
                       "actual": line,
                       "severity": "error", "ai_reason": "scenario raised",
                       "ai_suggestion": line.partition(": ")[2][:160], "duration_ms": 0}]}


async def _isolate() -> None:
    """Wipe context state (cookies/storage/mocks/emulation) between scenarios.

    Sequential runs share one browser session, so without this scenario A's
    login/localStorage leaked into B — and `--parallel`, which forks a process
    per scenario, did NOT leak. The same suite therefore reached different
    verdicts depending on a flag that is supposed to affect only scheduling,
    and the leaky one was the default. Best-effort: a reset that fails must not
    abort the suite (the run below surfaces any real browser problem).
    """
    from .browser.session import get_session

    try:
        session = await get_session()
        if not session._owns_context():
            print("  warn: a real browser (CDP / saved profile) is not wiped between "
                  "scenarios — cookies/storage carry over", file=sys.stderr)
        # Device/viewport emulation deliberately survives reset(), so a
        # set_viewport step would otherwise carry into the next scenario.
        await session.clear_emulation()
        await session.reset()
    except Exception as exc:
        print(f"  warn: session reset failed ({type(exc).__name__}: {exc})",
              file=sys.stderr)


async def _run_all(items: list[tuple[str, list[dict]]], args) -> list[dict]:
    """Run scenarios sequentially in one browser session; always clean up.
    A scenario that raises is recorded as an errored result and the suite
    continues — completed results and JUnit are never lost to one failure.

    Each scenario starts from a clean context (see _isolate) unless
    --share-session asks for the old chained behavior.
    """
    from .browser.session import close_session
    from .testing import report, runner

    results: list[dict] = []
    try:
        for i, (name, steps) in enumerate(items):
            if i and not args.share_session:
                await _isolate()
            print(f"▶ {name} ({len(steps)} steps)")
            try:
                res = await runner.run(steps, name=name,
                                       continue_on_fail=args.continue_on_fail,
                                       screenshot_each=args.screenshot_each,
                                       trace_on_failure=args.trace_on_failure,
                                       fail_on_js_error=args.fail_on_js_error,
                                       a11y_each_page=args.a11y_each_page or None)
                _print_issues((res.get("validation") or {}).get("issues") or [])
                if res.get("trace"):
                    print(f"  trace: {res['trace']}  (playwright show-trace로 열기)")
                files = report.save(res, formats=args.format)
                s = res["summary"]
                mark = "PASS" if s["failed"] == 0 else "FAIL"
                print(f"  {mark} {s['passed']}/{s['total']} "
                      f"(pass_rate {s['pass_rate']:.0%})")
                for fmt, p in files.items():
                    print(f"  report[{fmt}]: {p}")
                results.append(res)
            except Exception as exc:
                print(f"  ERROR {_error_line(exc)}", file=sys.stderr)
                results.append(_errored_result(name, exc))
    finally:
        await close_session()
    return results


# Chars illegal in XML 1.0 text (all C0 controls except tab/LF/CR).
_XML_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _xml_safe(value) -> str:
    """Strip control chars so page-captured text (ANSI escapes, NUL) can't
    produce XML that strict JUnit parsers reject. (ET already escapes &<>".)"""
    return _XML_ILLEGAL.sub("", str(value))


def _junit_suites(results: list[dict]):
    """JUnit ``<testsuites>`` element: one ``<testsuite>`` per scenario."""
    import xml.etree.ElementTree as ET

    suites = ET.Element("testsuites")
    for res in results:
        s = res["summary"]
        suite = ET.SubElement(
            suites, "testsuite", name=_xml_safe(res.get("name", "scenario")),
            tests=str(s["total"]), failures=str(s["failed"]),
            skipped=str(s.get("skipped", 0)),
            time=f"{res.get('meta', {}).get('duration_ms', 0) / 1000:.3f}")
        for step in res.get("steps", []):
            tag = f" [{step['tag']}]" if step.get("tag") else ""
            case = ET.SubElement(
                suite, "testcase",
                name=_xml_safe(f"step{step['step']} {step.get('action')}{tag}"),
                time=f"{step.get('duration_ms', 0) / 1000:.3f}")
            if step.get("skipped"):
                # Native JUnit skip — CI dashboards show "not run", not "failed".
                ET.SubElement(case, "skipped",
                              message=_xml_safe(step.get("actual") or "not run"))
            elif not step.get("passed"):
                fail = ET.SubElement(case, "failure",
                                     message=_xml_safe(step.get("actual") or "failed"))
                fail.text = _xml_safe(f"severity={step.get('severity')}\n"
                                      f"reason={step.get('ai_reason')}\n"
                                      f"suggestion={step.get('ai_suggestion')}")
    return suites


def _write_junit(results: list[dict], path: str) -> None:
    """JUnit XML (one testsuite per scenario) — natively parsed by CI systems."""
    import xml.etree.ElementTree as ET
    ET.ElementTree(_junit_suites(results)).write(path, encoding="unicode",
                                                 xml_declaration=True)
    print(f"  junit: {path}")


def _merge_junit(parts: list[tuple[str, str, int]], out_path: str) -> None:
    """Merge per-child JUnit files into one ``<testsuites>`` document.

    ``parts`` is ``(scenario ref, child junit path, child exit code)``. A child
    that died before writing its file (timeout kill, OOM, import error) gets a
    synthetic failed suite — a merged report that silently omitted it would show
    CI green for a scenario that never ran.
    """
    import xml.etree.ElementTree as ET

    merged = ET.Element("testsuites")
    for ref, path, code in parts:
        suites = None
        try:
            suites = ET.parse(path).getroot()
        except (OSError, ET.ParseError):
            pass
        found = list(suites.iter("testsuite")) if suites is not None else []
        if found:
            merged.extend(found)
            continue
        why = ("watchdog timeout / killed" if code == EXIT_ERROR
               else f"exit code {code}, no JUnit written")
        merged.extend(_junit_suites([_errored_result(
            ref, RuntimeError(f"scenario process produced no results ({why})"))]))
    ET.ElementTree(merged).write(out_path, encoding="unicode", xml_declaration=True)
    print(f"  junit: {out_path}")


# ── scenario selection (--tag / --priority / --all) ──────────────────────
def _labels(steps: list[dict]) -> tuple[set[str], set[str]]:
    """The (tags, priorities) a scenario's steps carry, lower-cased."""
    tags: set[str] = set()
    prios: set[str] = set()
    for st in steps:
        if not isinstance(st, dict):
            continue
        if st.get("tag"):
            tags.add(str(st["tag"]).strip().lower())
        if st.get("priority"):
            prios.add(str(st["priority"]).strip().lower())
    return tags, prios


def _matches(steps: list[dict], tags: list[str] | None, prios: list[str] | None) -> bool:
    """A scenario is selected when ANY step matches ANY requested tag (glob
    patterns allowed: ``JIRA-*``) AND any step matches ANY requested priority.
    Whole scenarios, not steps: steps depend on each other (login → act → assert),
    so running a tagged subset of them would fail for the wrong reason."""
    from fnmatch import fnmatchcase
    have_tags, have_prios = _labels(steps)
    if tags and not any(fnmatchcase(t, w.strip().lower())
                        for t in have_tags for w in tags):
        return False
    if prios and not any(p == w.strip().lower() for p in have_prios for w in prios):
        return False
    return True


def _filter_note(args) -> str:
    bits = []
    if getattr(args, "tag", None):
        bits.append("tag=" + ",".join(args.tag))
    if getattr(args, "priority", None):
        bits.append("priority=" + ",".join(args.priority))
    return " ".join(bits)


def _collect(args) -> list[tuple[str, str, list[dict]]] | None:
    """Resolve refs (+ ``--all``), load them and apply the filters →
    ``[(ref, name, steps)]``; None (message already printed) on a usage/load error."""
    refs = list(args.scenario)
    if getattr(args, "all", False):
        from .testing import library
        refs += [s["name"] for s in library.listing() if s["name"] not in refs]
    if not refs:
        print("error: give scenario name(s)/file(s), or --all for the whole library",
              file=sys.stderr)
        return None
    try:
        loaded = [(ref, *_load_steps(ref)) for ref in refs]
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return None
    if args.tag or args.priority:
        kept = [x for x in loaded if _matches(x[2], args.tag, args.priority)]
        print(f"filter [{_filter_note(args)}]: {len(kept)}/{len(loaded)} "
              "scenario(s) selected")
        if not kept:
            # pytest-style: a typo'd tag must not turn the gate silently green.
            print("error: no scenario matches the filter — nothing was run "
                  "(see: ui-blackbox list)", file=sys.stderr)
            return None
        return kept
    return loaded


def _print_issues(issues: list[dict], indent: str = "  ", file=None) -> None:
    """Schema issues, one per line (errors and warnings both). ``file`` lets a
    failure path keep the list on the same stream as its error header."""
    from .testing import schema
    for issue in issues:
        print(f"{indent}{schema.format_issue(issue)}", file=file or sys.stdout)


def _cmd_list(args) -> int:
    """Show library scenarios with the tags/priorities their steps carry, after
    applying --tag/--priority — i.e. exactly what `run --all` with the same flags
    would execute."""
    from .testing import library
    rows = []
    for meta in library.listing():
        try:
            steps = library.load(meta["name"])
        except Exception:
            continue
        if _matches(steps, args.tag, args.priority):
            have_tags, have_prios = _labels(steps)
            rows.append((meta["name"], len(steps), sorted(have_tags), sorted(have_prios)))
    if not rows:
        print("(no scenarios" + (f" match [{_filter_note(args)}]" if args.tag or args.priority
                                  else " saved") + ")")
        return EXIT_OK
    for name, n, tags, prios in rows:
        extra = ""
        if tags:
            extra += " tags=" + ",".join(tags)
        if prios:
            extra += " priority=" + ",".join(prios)
        print(f"{name}  ({n} steps){extra}")
    return EXIT_OK


def _cmd_validate(args) -> int:
    """Lint scenarios without launching a browser.

    Exit 0 = no errors (warnings allowed unless --strict), 1 = problems found,
    2 = a scenario could not be loaded at all.
    """
    from .testing import schema
    bad = False
    for ref in args.scenario:
        try:
            name, steps = _load_steps(ref)
        except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_ERROR
        issues = schema.validate_steps(steps)
        c = schema.counts(issues)
        failing = c["errors"] or (args.strict and c["warnings"])
        bad = bad or bool(failing)
        mark = "FAIL" if failing else ("WARN" if issues else "OK")
        print(f"{mark} {name} ({len(steps)} steps · {c['errors']} error(s) · "
              f"{c['warnings']} warning(s))")
        _print_issues(issues)
    return EXIT_FAILED if bad else EXIT_OK


def _norm_exit(code: int) -> int:
    """Map a child process return code to our exit taxonomy. A signal death
    (negative code, e.g. OOM-killed browser = -9) or any unexpected value is an
    ERROR, never a silent PASS."""
    return code if code in (EXIT_OK, EXIT_FAILED, EXIT_ERROR) else EXIT_ERROR


def _run_parallel(refs: list[str], args) -> int:
    """Fan out one subprocess per scenario (each gets its own browser/session
    singleton — no shared-state refactor needed). Concurrency-capped.

    Children run with retention disabled (REPORT_RETENTION=0) so siblings can't
    race-delete each other's reports; the parent prunes once at the end."""
    import os
    import tempfile

    child_env = {**os.environ, "REPORT_RETENTION": "0"}
    junit_dir = tempfile.TemporaryDirectory(prefix="ui-blackbox-junit-") if args.junit else None
    junit_paths = [os.path.join(junit_dir.name, f"{i}.xml") if junit_dir else ""
                   for i in range(len(refs))]
    # A list, not a ref-keyed dict: the same scenario passed twice must not
    # shadow its sibling's process and dodge the kill-on-interrupt cleanup.
    procs: list = []

    async def _go() -> list[int]:
        sem = asyncio.Semaphore(args.parallel)

        async def one(idx: int, ref: str) -> int:
            async with sem:
                cmd = [sys.executable, "-m", "blackbox_mcp.cli", "run", ref,
                       "--format", args.format]
                if junit_dir:
                    cmd += ["--junit", junit_paths[idx]]
                if args.continue_on_fail:
                    cmd.append("--continue-on-fail")
                if args.screenshot_each:
                    cmd.append("--screenshot-each")
                if args.trace_on_failure:
                    cmd.append("--trace-on-failure")
                if args.fail_on_js_error:
                    cmd.append("--fail-on-js-error")
                if args.a11y_each_page:
                    cmd.append("--a11y-each-page")
                if args.strict:
                    cmd.append("--strict")
                proc = await asyncio.create_subprocess_exec(*cmd, env=child_env)
                procs.append(proc)
                try:
                    return await asyncio.wait_for(proc.wait(), timeout=args.timeout)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
                    print(f"error: '{ref}' exceeded {args.timeout}s — killed",
                          file=sys.stderr)
                    return EXIT_ERROR

        try:
            return list(await asyncio.gather(*(one(i, r) for i, r in enumerate(refs))))
        finally:
            # KeyboardInterrupt/cancel: don't orphan child browsers.
            for p in procs:
                if p.returncode is None:
                    p.kill()

    try:
        codes = [_norm_exit(c) for c in asyncio.run(_go())]
    except KeyboardInterrupt:
        for p in procs:
            if getattr(p, "returncode", 0) is None:
                p.kill()
        print("interrupted", file=sys.stderr)
        if junit_dir:
            junit_dir.cleanup()
        return EXIT_ERROR

    if junit_dir:
        try:
            _merge_junit(list(zip(refs, junit_paths, codes)), args.junit)
        finally:
            junit_dir.cleanup()
    _parent_prune()
    passed = codes.count(EXIT_OK)
    print(f"parallel done: {passed}/{len(codes)} passed")
    if any(c == EXIT_ERROR for c in codes):
        return EXIT_ERROR
    return EXIT_OK if passed == len(codes) else EXIT_FAILED


def _parent_prune() -> None:
    """Apply retention once, after all parallel children have finished."""
    from .testing.report import prune_now
    prune_now()


def _cmd_run(args) -> int:
    if args.parallel > 1 and args.share_session:
        # Each child is its own process with its own browser — there is no
        # session to share. Refuse rather than silently ignoring a flag the
        # caller chose precisely to control cross-scenario state.
        print("--share-session is not supported with --parallel (each "
              "scenario runs in its own process/browser); drop --parallel "
              "to chain scenarios in one session.", file=sys.stderr)
        return EXIT_ERROR

    selected = _collect(args)
    if selected is None:
        return EXIT_ERROR
    if args.parallel > 1:
        # Selection happened here; each child re-loads its own ref.
        return _run_parallel([ref for ref, _n, _s in selected], args)

    items = [(name, steps) for _ref, name, steps in selected]

    if args.strict:
        from .testing import schema
        dirty = False
        for name, steps in items:
            issues = schema.validate_steps(steps)
            if issues:
                dirty = True
                print(f"error: --strict: '{name}' has {len(issues)} schema issue(s):",
                      file=sys.stderr)
                _print_issues(issues, file=sys.stderr)
        if dirty:
            print("nothing was run.", file=sys.stderr)
            return EXIT_ERROR
    from .bootstrap import ensure_chromium
    ensure_chromium()
    try:
        results = asyncio.run(_run_all(items, args))
    except Exception as exc:
        print(f"error: {_error_line(exc)}", file=sys.stderr)
        return EXIT_ERROR

    if args.junit:
        _write_junit(results, args.junit)
    print(_suite_line(results))
    return (EXIT_OK if sum(r["summary"]["failed"] for r in results) == 0
            else EXIT_FAILED)


def _suite_line(results: list[dict]) -> str:
    """The suite's closing line.

    Sums ``passed`` directly instead of ``total - failed``: skipped steps are
    deliberately kept out of ``failed`` (summarize), so the subtraction counted
    every un-run step as a pass — "3/4 passed" for a run where 1 passed, 1
    failed and 2 never ran. The failed/skipped counts are spelled out because
    this line is what a CI log shows at the end.
    """
    def total_of(key: str) -> int:
        return sum(r["summary"].get(key, 0) for r in results)

    total, passed = total_of("total"), total_of("passed")
    failed, skipped = total_of("failed"), total_of("skipped")
    line = f"total: {passed}/{total} passed"
    if failed:
        line += f" · {failed} failed"
    if skipped:
        line += f" · {skipped} skipped (실행되지 않음)"
    return line


def _cmd_doctor(args) -> int:  # noqa: ARG001
    """Self-check: browser resolvable + output dirs writable + config echo."""
    from .bootstrap import _browser_installed
    from .config import CONFIG, effective_browser, redact_url
    from .testing.report import ensure_dirs

    ok = True
    print(f"ui-blackbox {_version()}")
    print(f"  python: {sys.version.split()[0]}  platform: {sys.platform}")

    if CONFIG.chromium_executable:
        import os
        exists = os.path.exists(CONFIG.chromium_executable)
        ok &= exists
        print(f"  browser: CHROMIUM_EXECUTABLE={CONFIG.chromium_executable} "
              f"{'✓' if exists else '✗ MISSING'}")
    else:
        # Probe the browser the session will actually launch (BROWSER=chrome
        # coerces to chromium) — probing the raw value fails a CI gate that
        # would in fact run fine.
        name = effective_browser(CONFIG.browser)
        installed = _browser_installed(name)
        ok &= installed
        coerced = f" (BROWSER={CONFIG.browser} → {name})" if name != CONFIG.browser else ""
        print(f"  browser: playwright {name}{coerced} "
              f"{'✓ installed' if installed else f'✗ not installed (run: playwright install {name})'}")

    try:
        d = ensure_dirs()
        print(f"  report_dir: {d} ✓ writable")
    except Exception as exc:
        ok = False
        print(f"  report_dir: ✗ {exc}")
    print(f"  scenario_dir: {CONFIG.scenario_dir}")
    from . import guard
    g = guard.summary()
    if any(v not in (None, True) for v in g.values()):
        print("  guardrails:")
        print(f"    allowed_hosts: {', '.join(g['allowed_hosts']) if g['allowed_hosts'] else '-'}")
        print(f"    file URLs: {'allowed' if g['allow_file_urls'] else 'BLOCKED'}")
        print(f"    upload_root: {', '.join(g['upload_roots']) if g['upload_roots'] else '-'}")
        print(f"    env prefixes: {', '.join(g['env_prefixes']) if g['env_prefixes'] else '- (모든 ${VAR} 해석)'}")
        for w in guard.config_warnings():
            print(f"    ⚠ {w}")
    else:
        print("  guardrails: none (모든 호스트·file://·업로드 경로·${VAR} 허용 — "
              "에이전트 사용 시 ALLOWED_HOSTS/UPLOAD_ROOT/SCENARIO_ENV_PREFIXES 권장)")
    from .testing import a11y
    eng = a11y.engine_name()
    print(f"  a11y: {eng}" + ("" if eng != "heuristic" else
          '  (axe-core 없음 — 간이 점검만. pip install "ui-blackbox-mcp[a11y]")'))
    print(f"  headless={CONFIG.headless} channel={CONFIG.browser_channel or '-'} "
          f"cdp={CONFIG.cdp_url or '-'} stealth={CONFIG.stealth}")

    # 사내망 (closed network) posture — the settings that decide whether the
    # browser can reach anything at all. Printed always: "no proxy configured"
    # is itself the answer when an intranet run fails to connect.
    print("  network:")
    print(f"    proxy: {redact_url(CONFIG.proxy_server) or '- (직접 연결)'}"
          f"{' +auth' if CONFIG.proxy_username else ''}")
    if CONFIG.proxy_bypass:
        print(f"    proxy_bypass: {CONFIG.proxy_bypass}")
    print(f"    http_credentials: {'set' if CONFIG.http_username else '-'}")
    print(f"    auth_server_allowlist (NTLM/Kerberos): "
          f"{CONFIG.auth_server_allowlist or '-'}")
    print(f"    ignore_https_errors: {CONFIG.ignore_https_errors}")
    if args is not None and getattr(args, "url", None):
        ok &= _probe_url(args.url)

    print("doctor: OK" if ok else "doctor: PROBLEMS FOUND")
    return EXIT_OK if ok else EXIT_FAILED


def _probe_url(url: str) -> bool:
    """Launch the browser exactly as a run would and try to reach `url`.

    The only check that actually proves an intranet target is reachable with
    the configured proxy/cert/auth settings — everything above is a config
    echo. Failures print the browser's own error (DNS, tunnel, certificate),
    which is what tells a user which knob is wrong.
    """
    async def _go() -> bool:
        from .browser.session import close_session, get_session
        from .tools.navigate import navigate
        try:
            await get_session()
            res = await navigate(url, wait_until="domcontentloaded")
        except Exception as exc:
            print(f"    reach {url}: ✗ {type(exc).__name__}: {exc}")
            return False
        finally:
            await close_session()
        if res.get("error"):
            print(f"    reach {url}: ✗ {res['error']}")
            return False
        status = res.get("status")
        good = status is None or status < 400
        print(f"    reach {url}: {'✓' if good else '✗'} HTTP {status} "
              f"“{res.get('title')}”")
        return good

    return asyncio.run(_go())


def _add_filters(p) -> None:
    p.add_argument("--tag", action="append", metavar="TAG",
                   help="only scenarios having a step with this tag (repeatable = any; "
                        "globs like 'JIRA-*' allowed). Whole scenarios are selected, "
                        "never individual steps")
    p.add_argument("--priority", action="append", metavar="LEVEL",
                   help="only scenarios having a step with this priority (repeatable = any)")


def _tolerant_stdout() -> None:
    """A redirected Windows console encodes with the locale code page (cp1252,
    cp949), which cannot hold "▶", "✓" or — on cp1252 — Korean: substitute what
    it cannot print instead of dying mid-run."""
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(errors="replace")


def main(argv: list[str] | None = None) -> int:
    _tolerant_stdout()
    parser = argparse.ArgumentParser(
        prog="ui-blackbox",
        description="Run ui-blackbox scenarios from the command line (CI-friendly).")
    parser.add_argument("--version", action="version",
                        version=f"ui-blackbox {_version()}")
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="run scenario(s); exit 1 if any step fails")
    run_p.add_argument("scenario", nargs="*",
                       help="library scenario name or path to a steps .json file "
                            "(omit with --all)")
    run_p.add_argument("--all", action="store_true",
                       help="also run every scenario saved in the library")
    _add_filters(run_p)
    run_p.add_argument("--format", default="all",
                       choices=["json", "md", "html", "both", "all"],
                       help="report formats to write (default: all)")
    run_p.add_argument("--continue-on-fail", action="store_true",
                       help="keep executing steps after a failure")
    run_p.add_argument("--screenshot-each", action="store_true",
                       help="screenshot every step, not just failures")
    run_p.add_argument("--trace-on-failure", action="store_true",
                       help="record a Playwright trace; keep the .zip only if "
                            "the scenario fails (open with: playwright show-trace)")
    run_p.add_argument("--fail-on-js-error", action="store_true",
                       help="fail a step whose assertion held but whose page threw "
                            "an uncaught JS exception (always recorded either way)")
    run_p.add_argument("--a11y-each-page", action="store_true",
                       help="run the accessibility audit on every page the scenario lands "
                            "on (default: only the final page; env A11Y_EACH_PAGE=1)")
    run_p.add_argument("--strict", action="store_true",
                       help="refuse to run (exit 2) if scenario validation finds ANY "
                            "issue — unknown keys, wrong types, unset ${VAR}")
    run_p.add_argument("--share-session", action="store_true",
                       help="keep cookies/storage across scenarios instead of "
                            "starting each from a clean context (for suites "
                            "that deliberately chain, e.g. log in once then "
                            "reuse the session)")
    run_p.add_argument("--junit", metavar="PATH",
                       help="also write a JUnit XML report (with --parallel the "
                            "children's suites are merged into this one file)")
    run_p.add_argument("--parallel", type=int, default=1, metavar="N",
                       help="run N scenarios concurrently (one subprocess each)")
    run_p.add_argument("--timeout", type=float, default=600.0, metavar="SEC",
                       help="per-scenario watchdog for --parallel (default 600s)")
    run_p.set_defaults(func=_cmd_run)

    list_p = sub.add_parser("list", help="list library scenarios and their tags/priorities "
                                         "(honours --tag/--priority)")
    _add_filters(list_p)
    list_p.set_defaults(func=_cmd_list)

    val_p = sub.add_parser("validate", help="lint scenario step files (no browser)")
    val_p.add_argument("scenario", nargs="+",
                       help="library scenario name or path to a steps .json file")
    val_p.add_argument("--strict", action="store_true",
                       help="treat warnings (unknown keys, unset ${VAR}) as failures")
    val_p.set_defaults(func=_cmd_validate)

    doc_p = sub.add_parser("doctor", help="check browser/dirs/network/config health")
    doc_p.add_argument("--url", metavar="URL",
                       help="also launch the browser and try to reach this URL "
                            "with the configured proxy/cert/auth settings "
                            "(사내망 연결 확인)")
    doc_p.set_defaults(func=_cmd_doctor)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
