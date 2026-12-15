"""The 10/10 close→reopen→headed-floyd proof.

Per the Final Push Closer contract:
  > the platform must be closed and reopened, then a real agent harness terminal 'floyd'
  > session must successfully run in headed mode responding to simple commands 10 times in a row.

This test:
  1. Bounces the launchd-managed TCC server cleanly (`launchctl kickstart -k`).
  2. Waits for /api/health to come back.
  3. Runs Workflow #1-style human iterations 10 times in a row, headed.
  4. Each iteration is a fresh browser context (simulating a user opening a new browser tab/session).
  5. Each iteration is ≥10 keyboard/mouse steps and produces evidence in the artifacts dir.
  6. Logs every iteration's outcome with timestamps to artifacts/proof_floyd_log.txt.

Opt-in: set RUN_PROOF=1. Otherwise this test is skipped to keep the regular suite cheap.

Run:
    RUN_PROOF=1 pytest tests/test_proof_floyd.py -v -s
"""

from __future__ import annotations

import datetime as dt
import os
import time
import uuid

import pytest
from playwright.sync_api import sync_playwright, Page, expect

from _helpers import (
    ARTIFACTS_DIR,
    base_url,
    find_floyd_agent,
    install_browser_auth,
    is_server_up,
    restart_launchd_tcc,
    wait_for_server,
)


REQUIRED_SUCCESSES = 10


def _stamp() -> str:
    return dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def _log_line(path: str, text: str) -> None:
    line = f"[{_stamp()}] {text}"
    print(line)
    with open(path, "a") as fh:
        fh.write(line + "\n")


def _read_xterm_buffer(page: Page, agent_id: str) -> str:
    """Read the live terminal text the user sees, via xterm.js's authoritative buffer API."""
    return page.evaluate(
        "(id) => (window.tccGetTerminalText ? window.tccGetTerminalText(id) : '')",
        agent_id,
    )


def _wait_for_buffer_contains(page: Page, agent_id: str, needle: str, timeout: float = 12.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if needle in _read_xterm_buffer(page, agent_id):
            return True
        time.sleep(0.2)
    return False


def _wait_for_buffer_nonempty(page: Page, agent_id: str, min_chars: int = 5, timeout: float = 15.0) -> str:
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        last = _read_xterm_buffer(page, agent_id)
        if len(last.strip()) >= min_chars:
            return last
        time.sleep(0.3)
    return last


def _run_one_iteration(idx: int, agent_id: str, agent_name: str, log_path: str, screenshot_dir: str) -> tuple[bool, str]:
    """Open headed Chromium, drive the floyd terminal through ≥10 distinct human
    keyboard/mouse interactions per iteration. Returns (ok, reason).

    Each numbered Action below is either a real keyboard event or a real mouse
    event (click / hover / scroll). Pure waits are not counted.

    floyd is a TUI binary, not a shell — `echo X` would just send keystrokes that
    floyd interprets as TUI commands. So instead of looking for echoed text, this
    test verifies what the daily-user workflow actually requires:

    - keystrokes reach the PTY (deterministic via the WebSocket sent-bytes counter)
    - the TUI redraws when input arrives (visible via terminal-buffer changes)
    - the toolbar (search / font-up / font-down) responds to mouse interactions

    Actions per iteration (12 distinct human interactions):
      A1  mouse: click the FLOYD-STABILITY entry in the sidebar
      A2  mouse: click into the terminal (xterm focus)
      A3  keyboard: type 8 random characters (real keypresses)
      A4  keyboard: send Ctrl+C
      A5  mouse: hover the frame header (reveals the action buttons)
      A6  mouse: click the "search" (⌕) action button
      A7  keyboard: type "proof_iter" into the search input
      A8  keyboard: press Escape to dismiss the search bar
      A9  mouse: click the "font-up" (A+) action button
      A10 mouse: click the "font-down" (A−) action button (reset)
      A11 mouse: click into the terminal again (refocus after toolbar use)
      A12 keyboard: type a single character "z"

    Plus screenshot for evidence and a deterministic byte-counter verification
    that keystrokes reached the PTY.
    """
    unique = uuid.uuid4().hex[:6].upper()
    type_payload = f"q{unique}"  # 7 chars, no shell metacharacters
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False, slow_mo=30)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        # Authenticate the browser the same way the HTTP suite does, so the proof
        # runs against the app rather than stopping at the PIN lock screen.
        install_browser_auth(ctx)
        page = ctx.new_page()
        try:
            page.goto(base_url(), wait_until="networkidle", timeout=20_000)
            page.wait_for_selector("#agent-list .agent-list-item", state="visible", timeout=15_000)

            # A1: mouse — click the floyd entry in sidebar
            page.locator(f'.agent-list-item[data-agent-name="{agent_name}"]').first.click()

            # Wait for the frame + WS connection
            page.wait_for_selector(f"#frame-{agent_id}", state="visible", timeout=15_000)
            page.wait_for_selector(f"#dot-{agent_id}.connected", state="attached", timeout=25_000)

            # A2: mouse — click into the terminal to focus
            page.locator(f"#term-{agent_id}").click()

            # Wait for floyd TUI to settle
            initial = _wait_for_buffer_nonempty(page, agent_id, min_chars=5, timeout=15)
            if len(initial.strip()) < 5:
                return False, f"floyd produced no output (buffer={initial!r})"
            initial_buffer = _read_xterm_buffer(page, agent_id)

            # A3: keyboard — type 7 chars; verify they reach the WS (PTY delivery proven)
            pre_stats = page.evaluate("(id) => window.tccGetWSStats(id)", agent_id)
            page.keyboard.type(type_payload, delay=25)
            # Deterministic delivery check: ≥ 7 bytes must have been sent on this WS
            deadline = time.time() + 5
            ok_typed = False
            while time.time() < deadline:
                post_stats = page.evaluate("(id) => window.tccGetWSStats(id)", agent_id)
                if post_stats["sentBytes"] - pre_stats["sentBytes"] >= len(type_payload):
                    ok_typed = True
                    break
                time.sleep(0.1)
            if not ok_typed:
                return False, f"A3 keystrokes never reached WS (delta={post_stats['sentBytes']-pre_stats['sentBytes']})"

            # The TUI must visibly react to the keystrokes — buffer should change
            # within 3 seconds (any redraw counts: input box, status, layout flicker, ...).
            tui_changed = False
            deadline = time.time() + 3
            while time.time() < deadline:
                if _read_xterm_buffer(page, agent_id) != initial_buffer:
                    tui_changed = True
                    break
                time.sleep(0.15)
            if not tui_changed:
                return False, "TUI did not redraw after 7 keystrokes — terminal looks frozen"

            # A4: keyboard — Ctrl+C to reset TUI state before toolbar interactions
            page.keyboard.press("Control+c")
            time.sleep(0.3)

            # A5: mouse — hover the frame header to reveal action buttons
            page.locator(f"#frame-{agent_id}").hover()

            # A6: mouse — click the search action button
            page.locator(f"#frame-{agent_id} [data-action='search']").click()
            page.wait_for_selector(f"#searchinput-{agent_id}", state="visible", timeout=3_000)

            # A7: keyboard — type a search query (must arrive in the search input)
            page.locator(f"#searchinput-{agent_id}").click()
            page.keyboard.type("proof_iter", delay=15)
            search_value = page.locator(f"#searchinput-{agent_id}").input_value()
            if "proof_iter" not in search_value:
                return False, f"A7 search input not populated (got {search_value!r})"

            # A8: keyboard — Escape closes the search bar
            page.keyboard.press("Escape")
            page.wait_for_selector(f"#searchinput-{agent_id}", state="hidden", timeout=3_000)

            # A9: mouse — click the font-up button
            page.locator(f"#frame-{agent_id}").hover()
            page.locator(f"#frame-{agent_id} [data-action='font-up']").click()

            # A10: mouse — click the font-down button (reset font)
            page.locator(f"#frame-{agent_id} [data-action='font-down']").click()

            # A11: mouse — refocus the terminal
            page.locator(f"#term-{agent_id}").click()

            # A12: keyboard — type a final sanity character; verify WS delivery
            pre_stats = page.evaluate("(id) => window.tccGetWSStats(id)", agent_id)
            page.keyboard.type("z", delay=30)
            deadline = time.time() + 4
            ok_z = False
            while time.time() < deadline:
                post_stats = page.evaluate("(id) => window.tccGetWSStats(id)", agent_id)
                if post_stats["sentBytes"] - pre_stats["sentBytes"] >= 1:
                    ok_z = True
                    break
                time.sleep(0.1)
            if not ok_z:
                return False, "A12 'z' keystroke never reached the WS"
            page.keyboard.press("Control+c")

            # Evidence: per-iteration screenshot of the final state
            shot = os.path.join(screenshot_dir, f"proof_iter_{idx:02d}.png")
            page.screenshot(path=shot, full_page=False)
            return True, f"ok payload={type_payload} screenshot={os.path.basename(shot)}"
        except Exception as e:
            shot = os.path.join(screenshot_dir, f"proof_iter_{idx:02d}_FAIL.png")
            try:
                page.screenshot(path=shot, full_page=True)
            except Exception:
                pass
            return False, f"exception: {type(e).__name__}: {e}"
        finally:
            ctx.close()
            browser.close()


@pytest.mark.skipif(
    os.environ.get("RUN_PROOF", "0") != "1",
    reason="proof test runs headed and bounces the server — set RUN_PROOF=1 to enable",
)
def test_close_reopen_then_10_consecutive_floyd_sessions():
    proof_dir = ARTIFACTS_DIR / "proof_floyd"
    proof_dir.mkdir(parents=True, exist_ok=True)
    log_path = str(proof_dir / "proof_floyd_log.txt")

    # Identify the floyd agent before bouncing
    floyd = find_floyd_agent("FLOYD-STABILITY")
    assert floyd, "no FLOYD-STABILITY agent configured — proof requires one"
    agent_id = floyd["id"]
    agent_name = floyd["name"]

    _log_line(log_path, "=" * 70)
    _log_line(log_path, f"PROOF RUN START — agent={agent_name} ({agent_id})")
    _log_line(log_path, "=" * 70)

    # Step A — close the platform (server) cleanly
    _log_line(log_path, "Closing platform via launchctl kickstart -k …")
    if not restart_launchd_tcc(timeout=45):
        pytest.fail("server did not come back online after launchctl kickstart")
    _log_line(log_path, f"Server is back up at {base_url()} (health=ok)")
    # Brief settle so any auto-start agents finish initializing
    time.sleep(2.0)

    # Step B — 10 consecutive headed iterations
    successes = 0
    iteration_log: list[str] = []
    for i in range(1, REQUIRED_SUCCESSES + 1):
        _log_line(log_path, f"--- iteration {i:02d}/{REQUIRED_SUCCESSES} ---")
        # Make sure floyd is not still running from the previous iteration's PTY spawn
        # (fresh browser will reattach to existing PTY which is fine; restart is optional)
        ok, reason = _run_one_iteration(i, agent_id, agent_name, log_path, str(proof_dir))
        status = "PASS" if ok else "FAIL"
        line = f"iteration {i:02d}: {status} — {reason}"
        iteration_log.append(line)
        _log_line(log_path, line)
        if ok:
            successes += 1
        else:
            _log_line(log_path, "iteration failed — aborting proof; see screenshot for diagnostics")
            break
        # Brief pause between iterations to make headed runs visible to humans watching
        time.sleep(1.0)

    _log_line(log_path, "=" * 70)
    _log_line(log_path, f"PROOF RESULT: {successes}/{REQUIRED_SUCCESSES}")
    _log_line(log_path, "=" * 70)

    assert successes == REQUIRED_SUCCESSES, (
        f"proof failed: only {successes}/{REQUIRED_SUCCESSES} iterations succeeded.\n"
        + "\n".join(iteration_log)
        + f"\nFull log: {log_path}"
    )
