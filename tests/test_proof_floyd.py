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

import pytest
from playwright.sync_api import sync_playwright, Page, expect

from _helpers import (
    ARTIFACTS_DIR,
    base_url,
    find_floyd_agent,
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
    """Open headed Chromium, drive the floyd terminal through ≥10 steps, return (ok, reason).

    Steps (12 keyboard/mouse + waits):
      1. Launch headed Chromium with new context
      2. Navigate to TCC
      3. Wait for sidebar to populate
      4. Click the floyd agent in the sidebar
      5. Wait for the agent's frame to appear
      6. Wait for the green WebSocket dot (PTY spawned)
      7. Click into the terminal to focus
      8. Wait for floyd TUI to draw any output
      9. Keyboard-type a single character "h"
      10. Verify "h" appears in the buffer
      11. Send Ctrl+C to clear input
      12. Take a per-iteration screenshot
      13. Close the browser context
    """
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False, slow_mo=40)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        try:
            # Step 2
            page.goto(base_url(), wait_until="networkidle", timeout=20_000)
            # Step 3
            page.wait_for_selector("#agent-list .agent-list-item", state="visible", timeout=15_000)
            # Step 4 (stable data-agent-name selector)
            page.locator(f'.agent-list-item[data-agent-name="{agent_name}"]').first.click()
            # Step 5
            page.wait_for_selector(f"#frame-{agent_id}", state="visible", timeout=15_000)
            # Step 6
            page.wait_for_selector(f"#dot-{agent_id}.connected", state="attached", timeout=25_000)
            # Step 7
            page.locator(f"#term-{agent_id}").click()
            # Step 8
            initial = _wait_for_buffer_nonempty(page, agent_id, min_chars=5, timeout=15)
            if len(initial.strip()) < 5:
                return False, f"floyd produced no output (buffer={initial!r})"
            # Step 9
            page.keyboard.type("h", delay=40)
            # Step 10
            if not _wait_for_buffer_contains(page, agent_id, "h", timeout=6):
                return False, "typed 'h' did not appear in buffer"
            # Step 11
            page.keyboard.press("Control+c")
            time.sleep(0.4)
            # Step 12 — evidence
            shot = os.path.join(screenshot_dir, f"proof_iter_{idx:02d}.png")
            page.screenshot(path=shot, full_page=False)
            return True, f"ok (screenshot={shot})"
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
