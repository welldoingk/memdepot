"""Tests for the web UI: bilingual coverage of every reason/code/state and real-browser user flows."""
from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from browser import CHROME, Browser
from memdepot import check, checker, desk, errors, steps, tools, web
from memdepot.client import Client
from test_web import opened

SOURCE = Path(__file__).parents[1] / "src/memdepot"
I18N_PATH = web.PAGE / "i18n.js"
ELSEWHERE = {"cli.py", "mcp.py", "store/postgres.py"}


def _all_reasons() -> set[str]:
    """Every reason code emitted by MemdepotError or Said across the server modules."""
    out: set[str] = set()
    for path in sorted(SOURCE.rglob("*.py")):
        where = path.relative_to(SOURCE).as_posix()
        if where in ELSEWHERE | {"errors.py"}:
            continue
        for call in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(call, ast.Call):
                continue
            name = getattr(call.func, "id", getattr(call.func, "attr", ""))
            place = {"MemdepotError": 2, "Said": 1}.get(name)
            if place is None or len(call.args) <= place:
                continue
            if where == "client.py" and isinstance(call.args[0], ast.Subscript):
                continue
            reason = call.args[place]
            for node in [reason.body, reason.orelse] if isinstance(reason, ast.IfExp) else [reason]:
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value:
                    out.add(node.value)
    return out


def _extract_js_block(text: str, const_name: str, lang: str) -> dict[str, str]:
    """Parse a flat double-quoted key/value language object from i18n.js."""
    start = text.index(f"const {const_name} = {{")
    lang_marker = f"\n    {lang}: {{"
    at = text.index(lang_marker, start) + len(lang_marker)
    end = text.index("\n    },", at)
    body = text[at:end]
    found: dict[str, str] = {}
    for m in re.finditer(r'^\s*"([^"]+)":\s*"((?:\\.|[^"\\])*)"\s*,?\s*$', body, re.M):
        found[m.group(1)] = json.loads(f'"{m.group(2)}"')
    return found


def test_every_reason_code_has_korean_and_english_sentences():
    """Every reason code, error code, checker state, and step/event has non-empty Korean and English copy."""
    text = I18N_PATH.read_text(encoding="utf-8")
    reasons = _all_reasons() | {"not_built_yet"}
    assert len(reasons) >= 130

    for lang in ("ko", "en"):
        got_reasons = _extract_js_block(text, "REASONS", lang)
        missing = sorted(reasons - set(got_reasons))
        assert not missing, f"{lang} missing reason codes: {missing}"
        empty = sorted(k for k in reasons if not got_reasons[k].strip())
        assert not empty, f"{lang} empty reason sentences: {empty}"

        got_codes = _extract_js_block(text, "CODES", lang)
        assert errors.CODES <= set(got_codes), f"{lang} missing error codes: {sorted(errors.CODES - set(got_codes))}"

        got_checker = _extract_js_block(text, "CHECKER_STATES", lang)
        want_checker = {"works", "untried", *check.CHECK_WHY}
        assert want_checker <= set(got_checker), f"{lang} missing checker states: {sorted(want_checker - set(got_checker))}"

    ko_reasons = _extract_js_block(text, "REASONS", "ko")
    en_reasons = _extract_js_block(text, "REASONS", "en")
    same = sorted(k for k in reasons if ko_reasons[k] == en_reasons[k])
    assert not same, f"Korean and English reason text must differ: {same}"
    for key in reasons:
        assert re.search(r"[가-힣]", ko_reasons[key]), f"Korean sentence for {key} should contain Hangul"

    # I8: Korean external checker disclosure explicitly states the question itself is sent
    assert "질문 그대로" in text and "your question and" in text

    # Also verify all setup steps, check events, and restore events are translated in both ko and en UI blocks
    for lang in ("ko", "en"):
        ui_start = text.index("const UI = {")
        lang_marker = f"\n    {lang}: {{"
        at = text.index(lang_marker, ui_start) + len(lang_marker)
        end = text.index("\n    },", at)
        ui_block = text[at:end]
        for step in steps.STEPS:
            assert f"setup_step_{step}:" in ui_block, f"{lang} missing setup_step_{step}"
        for ev in steps.STEP_OF:
            assert f"check_ev_{ev}:" in ui_block, f"{lang} missing check_ev_{ev}"
        for ev in ("stopping", "unpacked", "compared", "kept", "done"):
            assert f"restore_ev_{ev}:" in ui_block, f"{lang} missing restore_ev_{ev}"


@pytest.mark.slow
@pytest.mark.skipif(CHROME is None, reason="there is no Chrome here")
def test_setup_and_admin_flows_in_chrome(computer, tmp_path):
    """End-to-end interactive UI test: language/theme switch, setup steps, save, detail, forget+undo, trash+purge, closed state."""
    computer.install()
    client = Client(computer.home, "test")
    client.save("Deploy on Fridays.", "chat", project="website", decision_key="deploy.day")
    second = client.save("Deploy on Tuesdays, never on Friday.", "chat", project="website", decision_key="deploy.day")["id"]
    client.close()

    with opened(computer.home, "setup") as door:
        chrome = Browser(tmp_path / "profile")
        try:
            chrome.tab("Page.navigate", url=door.address)
            # Database already exists (two memories were saved above), so setup starts at next='tools'
            chrome.until("document.getElementById('step-tools') !== null")

            # Go back to step 1 (database) and verify Team storage slot is present and disabled
            chrome.js("document.getElementById('step-nav-database').click()")
            chrome.until("document.getElementById('step-database') !== null && document.querySelector('.storage-option.is-disabled') !== null")

            # Language toggle switches between ko and en cleanly
            start_lang = chrome.js("document.documentElement.lang")
            chrome.js("document.getElementById('nav-lang-btn').click()")
            chrome.until(f"document.documentElement.lang !== {json.dumps(start_lang)}")
            other_lang = chrome.js("document.documentElement.lang")
            assert {start_lang, other_lang} == {"ko", "en"}

            # Theme toggle switches data-theme
            chrome.js("document.getElementById('nav-theme-btn').click()")
            theme1 = chrome.js("document.documentElement.dataset.theme")
            assert theme1 in ("light", "dark")
            chrome.js("document.getElementById('nav-theme-btn').click()")
            theme2 = chrome.js("document.documentElement.dataset.theme")
            assert {theme1, theme2} == {"light", "dark"}

            # Step 1 database apply -> advances to tools
            chrome.until("document.getElementById('db-apply-btn') !== null")
            chrome.js("document.getElementById('db-apply-btn').click()")
            chrome.until("document.getElementById('step-tools') !== null")

            # Skip optional tools step -> advances to model
            chrome.js("document.getElementById('step-skip-tools').click()")
            chrome.until("document.getElementById('step-model') !== null")

            # Skip optional model step -> advances to checker
            chrome.js("document.getElementById('step-skip-model').click()")
            chrome.until("document.getElementById('step-checker') !== null")

            # Checker is off by default; opening form uses password field and clears on send
            chrome.until("document.getElementById('checker-open-enable-btn') !== null")
            chrome.js("document.getElementById('checker-open-enable-btn').click()")
            chrome.until("document.getElementById('checker-key-input') !== null")
            assert chrome.js("document.getElementById('checker-key-input').type") == "password"
            chrome.js("document.getElementById('checker-key-input').value = 'bad key with spaces'")
            chrome.js("document.getElementById('checker-save-on-btn').click()")
            chrome.until("document.getElementById('checker-key-input').value === ''")

            # Keep checker off (skip) -> backups -> mark done -> try
            chrome.js("document.getElementById('step-skip-checker').click()")
            chrome.until("document.getElementById('step-backups') !== null")
            chrome.js("document.getElementById('backups-done-btn').click()")
            chrome.until("document.getElementById('step-try') !== null")

            # Switch to Admin -> Memories: save, inspect versions, forget + undo, forget + purge
            chrome.js("document.getElementById('nav-mode-admin').click()")
            chrome.until("document.getElementById('admin-nav-memories') !== null")
            chrome.js("document.getElementById('admin-nav-memories').click()")
            chrome.until("document.getElementById('mem-new-btn') !== null")

            # Save a new memory
            chrome.js("document.getElementById('mem-new-btn').click()")
            chrome.until("document.getElementById('save-text-input') !== null")
            chrome.js("document.getElementById('save-text-input').value = 'Photo backup starts at 04:15.'")
            chrome.js("document.getElementById('save-project-input').value = 'photos'")
            chrome.js("document.getElementById('save-submit-btn').click()")
            chrome.until("document.getElementById('modal-root').hidden === true")
            chrome.until("document.getElementById('memory-list').textContent.includes('Photo backup starts at 04:15.')")

            # Verify browse cards hide short id (n-...) while detail view shows it
            assert not re.search(r"\bn-[0-9a-z]{6,}\b", chrome.js("document.getElementById('memory-list').textContent"))

            # Open decision detail and verify versions list appears and short id is shown there
            chrome.js(f"document.querySelector('[data-memory-id={json.dumps(second)}]').click()")
            chrome.until("document.querySelectorAll('.version-row').length >= 2")
            assert re.fullmatch(r"n-[0-9a-z]{6,}", chrome.js("document.querySelector('#memory-detail-body code').textContent"))

            # Forget with preview -> confirm -> move to trash
            chrome.js("document.getElementById('detail-forget-btn').click()")
            chrome.until("document.getElementById('forget-confirm-btn') !== null && !document.getElementById('forget-confirm-btn').disabled")
            chrome.js("document.getElementById('forget-confirm-btn').click()")
            chrome.until("document.getElementById('modal-root').hidden === true")

            # Settings > storage: when already in use, no primary apply button; quiet change-location button instead
            chrome.js("document.getElementById('admin-nav-settings').click()")
            chrome.until("document.getElementById('db-edit-btn') !== null")
            assert chrome.js("document.getElementById('db-apply-btn') === null")

            # Go to Trash -> open Purge confirmation -> must check confirmation box before enabled
            chrome.js("document.getElementById('admin-nav-trash').click()")
            chrome.until("document.querySelector('.batch-card') !== null")
            chrome.js("document.querySelector('.batch-card .btn-danger-outline').click()")
            chrome.until("document.getElementById('purge-confirm-checkbox') !== null")
            assert chrome.js("document.getElementById('purge-confirm-btn').disabled") is True
            chrome.js("document.getElementById('purge-confirm-checkbox').click()")
            assert chrome.js("document.getElementById('purge-confirm-btn').disabled") is False
            chrome.js("document.getElementById('purge-confirm-btn').click()")
            chrome.until("document.getElementById('modal-root').hidden === true")
            chrome.until("document.querySelector('.empty-state') !== null")

            # Verify zero runtime JS errors across all flows
            exceptions = [e for e in chrome.events if e["method"] == "Runtime.exceptionThrown"]
            assert not exceptions, exceptions
        finally:
            chrome.close()


@pytest.mark.slow
@pytest.mark.skipif(CHROME is None, reason="there is no Chrome here")
def test_closed_state_and_responsive_widths_in_chrome(computer, tmp_path):
    """Responsive layout has no horizontal overflow at 360/768/1440 px, and a dropped server ends the page permanently."""
    computer.install()
    chrome = Browser(tmp_path / "profile")
    try:
        with opened(computer.home, "admin") as door:
            chrome.tab("Page.navigate", url=door.address)
            chrome.until("document.getElementById('admin-shell') !== null")

            for width in (360, 768, 1440):
                chrome.tab("Emulation.setDeviceMetricsOverride", width=width, height=900, deviceScaleFactor=1, mobile=(width < 600))
                overflow = chrome.js("document.documentElement.scrollWidth - window.innerWidth")
                assert overflow <= 1, f"horizontal overflow at {width}px: {overflow}px"

        # Door is now closed; clicking another tab must trigger the closed-window state and never ask again
        before_count = sum(1 for e in chrome.events if e["method"] == "Network.requestWillBeSent")
        chrome.js("document.getElementById('admin-nav-memories').click()")
        chrome.until("document.querySelector('.closed-card') !== null && document.getElementById('mode-nav').children.length === 0")
        after_fail = sum(1 for e in chrome.events if e["method"] == "Network.requestWillBeSent")
        assert after_fail == before_count + 1
    finally:
        chrome.close()


@pytest.mark.slow
@pytest.mark.skipif(CHROME is None, reason="there is no Chrome here")
def test_browse_count_and_saved_check_events_in_chrome(computer, tmp_path):
    """Items 1 & 2: filtered browse shows total matching count (count), and reloaded try/overview show why check failed."""
    computer.install()
    client = Client(computer.home, "test")
    for i in range(53):
        client.save(f"Alpha item number {i}.", "chat", project="alpha")
    for i in range(4):
        client.save(f"Beta item number {i}.", "chat", project="beta")
    client.close()

    # Record a failed check with persisted events so a fresh browser load sees why it failed
    steps.mark(
        computer.home,
        "try",
        "failed",
        wrong=["model"],
        events=[{
            "what": "models",
            "ok": False,
            "tool": None,
            "said": {"reason": "model_files_wrong", "values": {"model": "demo/meaning"}, "text": "model files are damaged"},
            "fix": "memdepot setup --model",
            "step": "model",
        }],
    )

    with opened(computer.home, "admin") as door:
        chrome = Browser(tmp_path / "profile")
        try:
            chrome.tab("Page.navigate", url=door.address)
            chrome.until("document.getElementById('ov-last-check-reasons') !== null")
            # Item 2 (Overview): last_check shows the specific failed event reason after load/reload
            ov_reasons = chrome.js("document.getElementById('ov-last-check-reasons').textContent")
            assert "demo/meaning" in ov_reasons

            # Item 1 (Memories browse count): filtering shows total matching count (53), not only page size (50)
            chrome.js("document.getElementById('admin-nav-memories').click()")
            chrome.until("document.getElementById('flt-project') !== null && document.querySelectorAll('.memory-card').length === 50")
            chrome.js("{ const s = document.getElementById('flt-project'); s.value = 'alpha'; s.dispatchEvent(new Event('change')); }")
            chrome.until("document.getElementById('mem-count-bar').textContent.includes('53') && document.getElementById('mem-count-bar').textContent.includes('50')")
            chrome.js("{ const s = document.getElementById('flt-project'); s.value = 'beta'; s.dispatchEvent(new Event('change')); }")
            chrome.until("document.getElementById('mem-matched-count').textContent.includes('4') && document.querySelectorAll('.memory-card').length === 4")

            # Item 2 (Setup try step): persisted check events are shown after load/reload
            chrome.js("document.getElementById('nav-mode-setup').click()")
            chrome.until("document.getElementById('step-nav-try') !== null")
            chrome.js("document.getElementById('step-nav-try').click()")
            chrome.until("document.getElementById('saved-check-events') !== null")
            assert "demo/meaning" in chrome.js("document.getElementById('saved-check-events').textContent")
            assert chrome.js("document.getElementById('check-fix-btn') !== null")

            exceptions = [e for e in chrome.events if e["method"] == "Runtime.exceptionThrown"]
            assert not exceptions, exceptions
        finally:
            chrome.close()


@pytest.mark.slow
@pytest.mark.skipif(CHROME is None, reason="there is no Chrome here")
def test_hello_trouble_shows_plain_reason_and_close_only(computer, tmp_path):
    """Item 3: unreadable settings.json shows plain reason, guidance, and Close, with no broken navigation."""
    settings_file = computer.home.folder / "settings.json"
    computer.home.folder.mkdir(parents=True, exist_ok=True)
    settings_file.write_text("{not valid json", encoding="utf-8")
    settings_file.chmod(0o600)

    try:
        with opened(computer.home, "admin") as door:
            chrome = Browser(tmp_path / "profile")
            try:
                chrome.tab("Page.navigate", url=door.address)
                chrome.until("document.getElementById('hello-trouble-card') !== null")
                assert chrome.js("document.getElementById('mode-nav').children.length") == 0
                assert chrome.js("document.getElementById('admin-shell')") is None
                assert chrome.js("document.getElementById('setup-shell')") is None
                card_text = chrome.js("document.getElementById('hello-trouble-card').textContent")
                assert "settings.json" in card_text
                chrome.js("document.getElementById('trouble-close-btn').click()")
                chrome.until("document.querySelector('.closed-card') !== null")
                assert door.ending.is_set()
            finally:
                chrome.close()
    finally:
        settings_file.unlink(missing_ok=True)


@pytest.mark.slow
@pytest.mark.skipif(CHROME is None, reason="there is no Chrome here")
def test_admin_without_database_leads_to_setup_and_database_errors(computer, tmp_path):
    """Items 4 & 5: admin without database leads to setup; invalid path shows inline beside field; failed database.use shows real reason."""
    computer.install()
    locked_dir = tmp_path / "locked_parent"
    locked_dir.mkdir()
    if sys.platform == "win32":                # chmod means nothing there; a folder that everybody may open is refused
        subprocess.run(["icacls", str(locked_dir), "/grant", "*S-1-1-0:(OI)(CI)F"], check=True, capture_output=True)
    locked_dir.chmod(0o555)
    try:
        with opened(computer.home, "admin") as door:
            chrome = Browser(tmp_path / "profile")
            try:
                chrome.tab("Page.navigate", url=door.address)
                # Item 4: admin leads to first setup instead of showing a red error
                chrome.until("document.getElementById('admin-needs-setup') !== null")
                assert chrome.js("document.querySelector('.callout-danger')") is None
                chrome.js("document.getElementById('admin-go-setup-btn').click()")
                chrome.until("document.getElementById('step-database') !== null && document.getElementById('db-edit-btn') !== null")

                # Item 5a: argument_wrong(argument='path') appears inline beside the path field
                chrome.js("document.getElementById('db-edit-btn').click()")
                chrome.until("document.getElementById('db-path-input') !== null && !document.getElementById('db-path-input').closest('.field-group').hidden")
                chrome.js("document.getElementById('db-path-input').value = '~no-such-memdepot-user-xyz/memory.db'")
                chrome.js("document.getElementById('db-check-path-btn').click()")
                chrome.until("document.getElementById('db-path-error') !== null && !document.getElementById('db-path-error').hidden")
                assert chrome.js("document.getElementById('db-path-input').getAttribute('aria-invalid')") == "true"

                # Item 5b: failed database.use shows the real reason (folder_refused)
                bad_target = str(locked_dir / "memory.db" if sys.platform == "win32" else locked_dir / "nested" / "memory.db")
                chrome.js(f"document.getElementById('db-path-input').value = {json.dumps(bad_target)}")
                chrome.js("document.getElementById('db-check-path-btn').click()")
                chrome.until("document.getElementById('db-apply-btn') !== null")
                chrome.js("document.getElementById('db-apply-btn').click()")
                chrome.until("document.querySelector('#panel-database .callout-danger') !== null")
                err_text = chrome.js("document.querySelector('#panel-database .callout-danger').textContent")
                assert "folder_refused" in err_text or "locked_parent" in err_text

                exceptions = [e for e in chrome.events if e["method"] == "Runtime.exceptionThrown"]
                assert not exceptions, exceptions
            finally:
                chrome.close()
    finally:
        locked_dir.chmod(0o755)


def test_tool_refused_strips_ansi_escape_codes(computer):
    """S12: ANSI color sequences from AI tool stderr/stdout are stripped on the server side."""
    computer.install()
    (computer.bin / "how.json").write_text(json.dumps({"fail": "add", "message": "\x1b[31mno add today\x1b[0m"}))
    plan = tools.plan_connect(computer.home, "claude-code")
    with pytest.raises(errors.MemdepotError) as exc:
        tools.connect(computer.home, plan)
    assert exc.value.message.reason == "tool_refused"
    assert "\x1b" not in exc.value.message.values["said"] and "[31m" not in exc.value.message.values["said"]
    assert "no add today" in exc.value.message.values["said"]


@pytest.mark.slow
@pytest.mark.skipif(CHROME is None, reason="there is no Chrome here")
def test_checker_i4_i5_and_s14_in_chrome(computer, tmp_path, monkeypatch):
    """I4/S14: changing URL/model refreshes plan instead of enabling default service, preserves key in field only; I5: step 4 when ON offers Keep-on, never Keep-off."""
    computer.install()
    client = Client(computer.home, "test")
    client.save("Backup runs at 04:15.", "chat")
    client.close()

    asked: list[tuple[str, dict]] = []
    real_answer = desk.Desk.answer

    def spy(self, name, given):
        if name != "job":
            asked.append((name, dict(given) if isinstance(given, dict) else given))
        return real_answer(self, name, given)

    monkeypatch.setattr(desk.Desk, "answer", spy)

    with opened(computer.home, "setup") as door:
        chrome = Browser(tmp_path / "profile")
        try:
            chrome.tab("Page.navigate", url=door.address)
            chrome.until("document.getElementById('step-nav-checker') !== null")
            chrome.js("document.getElementById('step-nav-checker').click()")
            chrome.until("document.getElementById('checker-open-enable-btn') !== null")
            chrome.js("document.getElementById('checker-open-enable-btn').click()")
            chrome.until("document.getElementById('checker-key-input') !== null")

            # Type custom URL, model, and key, then press big button directly without pressing the small refresh button
            chrome.js("document.querySelector('#panel-checker details').open = true")
            chrome.js("document.getElementById('checker-url-input').value = 'https://other.example/v1'")
            chrome.js("document.getElementById('checker-model-input').value = 'custom-model'")
            chrome.js("document.getElementById('checker-key-input').value = 'secret-for-other-service'")
            asked.clear()
            chrome.js("document.getElementById('checker-save-on-btn').click()")
            chrome.until(
                "document.querySelector('#panel-checker .callout-warn') !== null"
                " && document.getElementById('checker-key-input') !== null"
                " && document.querySelector('#panel-checker .disclosure-box')?.textContent.includes('other.example')"
            )

            # I4: checker.set was NOT called; checker.plan was fetched for the typed URL instead
            assert not any(n == "checker.set" for n, _ in asked), asked
            assert any(n == "checker.plan" and g.get("url") == "https://other.example/v1" for n, g in asked), asked
            # S14 + Rule 6: typed key stays in password field, never in page text or storage
            assert chrome.js("document.getElementById('checker-key-input').value") == "secret-for-other-service"
            assert "secret-for-other-service" not in chrome.js("document.body.textContent")
            assert "secret-for-other-service" not in chrome.js("JSON.stringify([localStorage, sessionStorage])")
            assert computer.home.settings().get("check") is None

            # I5: turn checker ON for real, then revisit step 4 — must NOT offer "끄고 계속하기"
            plan = checker.plan_checker(computer.home, True)
            checker.set_checker(computer.home, plan, "valid-demo-key")
            chrome.js("document.getElementById('step-nav-backups').click()")
            chrome.until("document.getElementById('step-backups') !== null")
            chrome.js("document.getElementById('step-nav-checker').click()")
            chrome.until("document.getElementById('checker-keep-on-btn') !== null")
            assert chrome.js("document.getElementById('step-skip-checker')") is None
            asked.clear()
            chrome.js("document.getElementById('checker-keep-on-btn').click()")
            chrome.until("document.getElementById('step-backups') !== null")
            assert not any(n == "setup.mark" and g.get("as") == "skipped" for n, g in asked)
            assert computer.home.settings().get("check") is not None
        finally:
            chrome.close()


@pytest.mark.slow
@pytest.mark.skipif(CHROME is None, reason="there is no Chrome here")
def test_i6_failure_and_changed_notices_stay_visible_in_chrome(computer, tmp_path, monkeypatch):
    """I6: model download failure alert and `changed` notice remain visible after the plan reloads."""
    computer.install()
    client = Client(computer.home, "test")
    note_id = client.save("Garden shed key is in the kitchen drawer.", "chat")["id"]
    client.close()

    from memdepot import download

    def broken_get(*_args, **_kwargs):
        raise errors.MemdepotError("download_failed", "connection keeps dropping", "line_breaks", host="example.test")

    monkeypatch.setattr(download, "get_models", broken_get)
    spoil_forget = [True]
    real_answer = desk.Desk.answer

    def spy(self, name, given):
        if name == "forget" and spoil_forget[0]:
            spoil_forget[0] = False
            given = {**given, "approval": "0" * 32}
        return real_answer(self, name, given)

    monkeypatch.setattr(desk.Desk, "answer", spy)

    with opened(computer.home, "setup") as door:
        chrome = Browser(tmp_path / "profile")
        try:
            chrome.tab("Page.navigate", url=door.address)
            chrome.until("document.getElementById('step-nav-model') !== null")
            chrome.js("document.getElementById('step-nav-model').click()")
            chrome.until("document.getElementById('model-download-btn') !== null")
            chrome.js("document.getElementById('model-download-btn').click()")
            chrome.until("document.querySelector('#panel-model [role=\"alert\"]') !== null && document.getElementById('model-download-btn') !== null")
            assert "example.test" in chrome.js("document.querySelector('#panel-model [role=\"alert\"]').textContent")

            # Now test `changed` notice staying visible on forget modal
            chrome.js("document.getElementById('nav-mode-admin').click()")
            chrome.until("document.getElementById('admin-nav-memories') !== null")
            chrome.js("document.getElementById('admin-nav-memories').click()")
            chrome.until(f"document.querySelector('[data-memory-id={json.dumps(note_id)}]') !== null")
            chrome.js(f"document.querySelector('[data-memory-id={json.dumps(note_id)}]').click()")
            chrome.until("document.getElementById('detail-forget-btn') !== null")
            chrome.js("document.getElementById('detail-forget-btn').click()")
            chrome.until("document.getElementById('forget-confirm-btn') !== null && !document.getElementById('forget-confirm-btn').disabled")
            chrome.js("document.getElementById('forget-confirm-btn').click()")
            chrome.until("document.querySelector('#modal-root .callout-warn') !== null && !document.getElementById('forget-confirm-btn').disabled")
            warn_text = chrome.js("document.querySelector('#modal-root .callout-warn').textContent")
            assert "달라졌습니다" in warn_text or "changed" in warn_text.lower()
        finally:
            chrome.close()


@pytest.mark.slow
@pytest.mark.skipif(CHROME is None, reason="there is no Chrome here")
def test_i7_save_draft_protection_and_typing_keepalive_in_chrome(computer, tmp_path, monkeypatch):
    """I7 & S11: save modal focuses textarea, guards Escape/backdrop when text is present, and active typing keeps a short-idle session alive."""
    computer.install()
    client = Client(computer.home, "test")
    client.save("Initial note.", "chat")
    client.close()

    hellos: list[float] = []
    real_answer = desk.Desk.answer

    def spy(self, name, given):
        if name == "hello":
            hellos.append(time.monotonic())
        return real_answer(self, name, given)

    monkeypatch.setattr(desk.Desk, "answer", spy)

    with opened(computer.home, "admin") as door:
        door.desk.idle_seconds = 6
        chrome = Browser(tmp_path / "profile")
        try:
            chrome.tab("Page.navigate", url=door.address)
            chrome.until("document.getElementById('admin-nav-memories') !== null")
            chrome.js("document.getElementById('admin-nav-memories').click()")
            chrome.until("document.getElementById('mem-new-btn') !== null")
            chrome.js("document.getElementById('mem-new-btn').click()")
            chrome.until("document.getElementById('save-text-input') !== null")
            # S11: first focus on opening save modal is the textarea itself
            chrome.until("document.activeElement && document.activeElement.id === 'save-text-input'")

            # S11: Tab stays trapped inside the modal dialog
            for _ in range(15):
                chrome.tab("Input.dispatchKeyEvent", type="keyDown", key="Tab", code="Tab", windowsVirtualKeyCode=9, nativeVirtualKeyCode=9)
                chrome.tab("Input.dispatchKeyEvent", type="keyUp", key="Tab", code="Tab", windowsVirtualKeyCode=9, nativeVirtualKeyCode=9)
                assert chrome.js("!!document.activeElement.closest('#modal-root')"), chrome.js("document.activeElement.tagName")

            # I7: typing past the 6s idle window sends keepalive `hello` and keeps both server and page alive
            chrome.js("document.getElementById('save-text-input').focus()")
            before_hellos = len(hellos)
            start = time.monotonic()
            i = 0
            while time.monotonic() - start < door.desk.idle_seconds + 1.5 or len(hellos) == before_hellos:
                assert time.monotonic() - start < 15, f"typing did not trigger keepalive hello (count={len(hellos) - before_hellos})"
                chrome.tab("Input.insertText", text=f"line {i} ")
                i += 1
                time.sleep(0.4)
            assert len(hellos) > before_hellos
            assert not door.ending.is_set()
            assert chrome.js("document.querySelector('.closed-card') === null && document.getElementById('save-text-input').value.includes('line 0')")

            # I7: Escape does not discard written text without asking
            chrome.tab("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape", windowsVirtualKeyCode=27, nativeVirtualKeyCode=27)
            chrome.tab("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape", windowsVirtualKeyCode=27, nativeVirtualKeyCode=27)
            chrome.until("document.getElementById('save-discard-confirm') !== null")
            assert chrome.js("document.getElementById('modal-root').hidden") is False
            chrome.js("document.getElementById('save-discard-keep-btn').click()")
            chrome.until("document.getElementById('save-discard-confirm') === null")
            assert chrome.js("document.getElementById('save-text-input').value.includes('line 0')")

            # Backdrop click also asks before discarding
            chrome.js("document.querySelector('.modal-backdrop').click()")
            chrome.until("document.getElementById('save-discard-yes-btn') !== null")
            chrome.js("document.getElementById('save-discard-yes-btn').click()")
            chrome.until("document.getElementById('modal-root').hidden === true")
        finally:
            chrome.close()


@pytest.mark.slow
@pytest.mark.skipif(CHROME is None, reason="there is no Chrome here")
def test_s9_s10_s11_s12_async_races_focus_and_banner_in_chrome(computer, tmp_path, monkeypatch):
    """S9: filter change during slow browse is not dropped; S10: late overview does not overwrite Trash; S11: step heading focus; S12: stale tool failure banner clears on retry."""
    computer.install()
    client = Client(computer.home, "test")
    client.save("Water tomatoes early.", "chat", project="garden", decision_key="watering.time")
    client.save("Garden hose is on shelf 2.", "chat", project="garden")
    client.save("Deploy on Tuesdays.", "chat", project="website", decision_key="deploy.day")
    client.close()

    # Seed failed tool state for S12
    steps.mark(computer.home, "tools", "failed", error={"code": "tool_failed", "reason": "tool_refused", "values": {"command": "claude mcp add", "said": "no add today"}, "text": "failed"})

    first_browse_entered = threading.Event()
    release_first_browse = threading.Event()
    first_browse_returned = threading.Event()
    second_browse_done = threading.Event()
    gate_overview = [False]
    overview_entered = threading.Event()
    release_overview = threading.Event()
    overview_returned = threading.Event()
    real_answer = desk.Desk.answer

    def gated_answer(self, name, given):
        if name == "browse" and isinstance(given, dict):
            if given.get("project") == "garden" and not given.get("kind") and not first_browse_entered.is_set():
                first_browse_entered.set()
                release_first_browse.wait(timeout=15)
                res = real_answer(self, name, given)
                first_browse_returned.set()
                return res
            if given.get("project") == "garden" and given.get("kind") == "decision":
                res = real_answer(self, name, given)
                second_browse_done.set()
                return res
        if name == "overview" and gate_overview[0]:
            gate_overview[0] = False
            overview_entered.set()
            release_overview.wait(timeout=15)
            res = real_answer(self, name, given)
            overview_returned.set()
            return res
        return real_answer(self, name, given)

    monkeypatch.setattr(desk.Desk, "answer", gated_answer)

    with opened(computer.home, "setup") as door:
        chrome = Browser(tmp_path / "profile")
        try:
            chrome.tab("Page.navigate", url=door.address)
            # S12: step 2 opens with failed banner; wait for the async tools list button too before clicking
            chrome.until(
                "document.getElementById('step-tools') !== null"
                " && document.querySelector('#step-status-banner .callout-danger') !== null"
                " && document.querySelector('[data-action=\"tool-connect\"]') !== null"
            )
            chrome.js("document.querySelector('[data-action=\"tool-connect\"]').click()")
            chrome.until("document.querySelector('[data-action=\"tool-confirm\"]') !== null")
            chrome.js("document.querySelector('[data-action=\"tool-confirm\"]').click()")
            chrome.until("document.querySelector('[data-action=\"tool-disconnect\"]') !== null && document.querySelector('#step-status-banner .callout-danger') === null")

            # S11: switching steps focuses the step heading
            chrome.js("document.getElementById('step-nav-backups').click()")
            chrome.until("document.activeElement && document.activeElement.id === 'step-heading-backups'")

            # S9: second filter changed while first browse is held in-flight is applied and never overwritten by the late first response
            chrome.js("document.getElementById('nav-mode-admin').click()")
            chrome.until("document.getElementById('admin-nav-memories') !== null")
            chrome.js("document.getElementById('admin-nav-memories').click()")
            chrome.until("document.getElementById('flt-project') !== null && document.querySelector('.loading-block') === null && document.querySelectorAll('.memory-card').length === 3")
            browse_before = chrome.js("performance.getEntriesByType('resource').filter(e => e.name.endsWith('/api/browse')).length")
            chrome.js("{ const p = document.getElementById('flt-project'); p.value = 'garden'; p.dispatchEvent(new Event('change')); }")
            assert first_browse_entered.wait(timeout=10), "first browse request did not reach server"
            chrome.js("{ const k = document.getElementById('flt-kind'); k.value = 'decision'; k.dispatchEvent(new Event('change')); }")
            assert second_browse_done.wait(timeout=10), "second browse request was dropped while first was in-flight"
            release_first_browse.set()
            assert first_browse_returned.wait(timeout=10)
            chrome.until(
                f"performance.getEntriesByType('resource').filter(e => e.name.endsWith('/api/browse')).length >= {browse_before + 2}"
                " && document.querySelector('.loading-block') === null"
            )
            chrome.js("window.__s9Tick = false; requestAnimationFrame(() => { window.__s9Tick = true; })")
            chrome.until("window.__s9Tick === true")
            assert chrome.js("document.querySelectorAll('.memory-card').length") == 1
            assert "Water tomatoes early." in chrome.js("document.getElementById('memory-list').textContent")

            # S10: late overview reload held in-flight until after Trash renders does not overwrite Trash tab
            chrome.js("document.getElementById('admin-nav-overview').click()")
            chrome.until("document.getElementById('ov-save-btn') !== null")
            chrome.js("document.getElementById('ov-save-btn').click()")
            chrome.until("document.getElementById('save-text-input') !== null")
            chrome.js("document.getElementById('save-text-input').value = 'Ladder is behind the shed.'")
            ov_before = chrome.js("performance.getEntriesByType('resource').filter(e => e.name.endsWith('/api/overview')).length")
            gate_overview[0] = True
            chrome.js("document.getElementById('save-submit-btn').click()")
            chrome.until("document.getElementById('modal-root').hidden === true")
            assert overview_entered.wait(timeout=10), "overview reload did not reach server"
            chrome.js("document.getElementById('admin-nav-trash').click()")
            chrome.until(
                "document.getElementById('admin-nav-trash').classList.contains('is-active')"
                " && document.querySelector('#admin-content .loading-block') === null"
                " && document.querySelector('#admin-content h2') !== null"
            )
            release_overview.set()
            assert overview_returned.wait(timeout=10)
            chrome.until(f"performance.getEntriesByType('resource').filter(e => e.name.endsWith('/api/overview')).length > {ov_before}")
            chrome.js("window.__s10Tick = false; requestAnimationFrame(() => { window.__s10Tick = true; })")
            chrome.until("window.__s10Tick === true")
            assert chrome.js("document.querySelector('#admin-content h2').textContent") in ("휴지통", "Trash")
        finally:
            release_first_browse.set()
            release_overview.set()
            chrome.close()
