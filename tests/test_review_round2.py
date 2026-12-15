"""Regression tests for the four PR #2 review findings (round 2).

Each test reproduces its finding as a user would hit it, and asserts the corrected behaviour.
They run against whatever server TCC_BASE points at and authenticate through the same PIN
gate as every other suite (see _helpers.py). The browser tests drive a real Chromium, the
same way tests/test_workflows_ui.py does.

  1577  After a deliberate Stop, Start All must reconnect the terminal (connected + output).
  1589  Stop All must leave zero processes running, even when the bulk stop takes longer than
        the client's 500 ms reconnect delay.
  504   compute_next_cron must stay in the future across the DST rollback (fold), and land on
        the correct next occurrence in the normal case.
  1108  Renaming the tag that is the active filter must keep the view and move the chip.

Run:
    pytest tests/test_review_round2.py -v
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from _helpers import base_url, client as make_client, install_browser_auth

REPO_ROOT = Path(__file__).resolve().parent.parent
PYBIN = sys.executable

# A realistic "slow to stop" agent: traps SIGTERM, finishes cleanup ~1 s later, then exits.
# Any server-style agent behaves like this, and it makes the sequential bulk stop take
# seconds rather than milliseconds, i.e. longer than the 500 ms client reconnect delay.
# No quotes inside: server.py shlex-splits the command, so inner quotes would be stripped.
_SLOW_AGENT_SCRIPT = (
    "import signal,sys,time\n"
    "signal.signal(signal.SIGTERM, lambda *a: (time.sleep(1.0), sys.exit(0)))\n"
    "sys.stdout.write(sys.argv[1] + chr(10))\n"
    "sys.stdout.flush()\n"
    "while True: time.sleep(0.5)\n"
)

_tok = [0]


# ---- helpers -----------------------------------------------------------------


def _client(timeout: float = 20.0):
    """Authenticated client — the whole API is behind the PIN gate."""
    return make_client(timeout=timeout)


def _create_agent(c, name: str, command: str | None = None, tags=None) -> str:
    if command is None:
        _tok[0] += 1
        command = f"sleep {987000 + _tok[0]}"  # unique argv -> individually greppable
    r = c.post("/api/agents", json={"name": name, "command": command, "directory": "/tmp", "tags": tags or []})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _delete_agent(c, agent_id: str) -> None:
    try:
        c.post(f"/api/agents/{agent_id}/stop")
        c.delete(f"/api/agents/{agent_id}")
    except Exception:
        pass


def _running_names(c) -> set[str]:
    return {a["name"] for a in c.get("/api/agents").json() if a.get("status") == "running"}


def _os_pids_alive(tokens) -> set[str]:
    """Tokens whose process is alive at the OS level (independent of the server's bookkeeping)."""
    alive = set()
    for t in tokens:
        r = subprocess.run(["pgrep", "-f", t], capture_output=True, text=True)
        if r.stdout.strip():
            alive.add(t)
    return alive


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        yield b
        b.close()


@contextmanager
def _open_page(browser):
    """Open the UI AFTER the test's agents exist.

    The SPA builds a terminal per agent when it loads and has no live push for agents
    created later, so a page opened before the agents exist would never show them.
    """
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    install_browser_auth(ctx)
    p = ctx.new_page()
    p.on("dialog", lambda d: d.accept())  # the palette's Stop All asks confirm()
    try:
        p.goto(base_url(), wait_until="networkidle")
        p.wait_for_selector("#agent-list .agent-list-item", state="visible", timeout=15_000)
        yield p
    finally:
        ctx.close()


def _ws(page: Page, agent_id: str) -> dict:
    return page.evaluate(f"window.tccGetWSStats({agent_id!r})")


def _wait_connected(page: Page, agent_id: str, timeout: float = 25.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        s = _ws(page, agent_id)
        if s and s["wsState"] == 1 and s["status"] == "connected":
            return True
        time.sleep(0.2)
    return False


def _palette(page: Page, label: str) -> None:
    """Run a command-palette entry the way a user does: Ctrl+K, type, Enter."""
    page.keyboard.press("Control+k")
    page.wait_for_selector("#cmd-palette-overlay.visible", timeout=5000)
    page.fill("#cmd-palette-input", label)
    sel = page.locator("#cmd-palette-results .cmd-palette-item.selected")
    sel.wait_for(state="visible", timeout=5000)
    assert sel.inner_text().strip().startswith(label), f"palette selected {sel.inner_text()!r}"
    page.keyboard.press("Enter")
    page.wait_for_selector("#cmd-palette-overlay.visible", state="hidden", timeout=5000)


# ---- 1577: Start All reconnects a stopped terminal ---------------------------


def _create_slow_agents(c, prefix: str, token_base: int, n: int = 3):
    """n slow-to-stop agents (SIGTERM trapped, ~1 s to exit). Returns (names, ids, tokens)."""
    names, ids, tokens = [], [], []
    for i in range(n):
        tok = f"{prefix}{token_base + i}"
        nm = f"TCC-{prefix}-{i}-{uuid.uuid4().hex[:4]}"
        names.append(nm)
        tokens.append(tok)
        ids.append(_create_agent(c, nm, command=f"{PYBIN} -c '{_SLOW_AGENT_SCRIPT}' {tok}"))
    return names, ids, tokens


def test_1577_start_all_reconnects_stopped_terminal(browser):
    """After a deliberate Stop, Start All starts the process AND reconnects the terminal."""
    name = f"TCC-1577-{uuid.uuid4().hex[:4]}"
    with _client() as c:
        agent_id = _create_agent(c, name)
        try:
            with _open_page(browser) as page:  # opened after the agent exists
                assert _wait_connected(page, agent_id), "agent never connected initially"

                _palette(page, f"Stop: {name}")
                time.sleep(1.5)
                s = _ws(page, agent_id)
                assert s["status"] == "stopped", f"precondition: agent should be stopped, got {s}"
                assert name not in _running_names(c)

                page.click("#quick-start-btn")
                time.sleep(3.0)
                s = _ws(page, agent_id)
                assert name in _running_names(c), "Start All did not start the server process"
                assert s["wsState"] == 1, f"terminal socket not OPEN after Start All: {s}"
                assert s["status"] == "connected", f"terminal not connected after Start All: {s}"

                # Connected means it can take input and show output.
                page.click(f"#frame-{agent_id} .xterm")
                page.keyboard.type("echo STARTED_OK_1577")
                page.keyboard.press("Enter")
                time.sleep(1.5)
                text = page.evaluate(f"window.tccGetTerminalText({agent_id!r})")
                assert "STARTED_OK_1577" in text, f"terminal shows no output after Start All: {text!r}"
        finally:
            _delete_agent(c, agent_id)


# ---- 1589: Stop All leaves zero processes even when it outruns the reconnect delay ----


def test_1589_stop_all_leaves_zero_processes(browser):
    names, ids, tokens = [], [], []
    with _client() as c:
        try:
            names, ids, tokens = _create_slow_agents(c, "1589", 987000)
            with _open_page(browser) as page:
                for agent_id in ids:
                    assert _wait_connected(page, agent_id), f"{agent_id} never connected"
                assert len(_os_pids_alive(tokens)) == 3, "precondition: 3 processes alive"

                t0 = time.time()
                page.click("#quick-stop-btn")
                deadline = time.time() + 30
                while time.time() < deadline and (_running_names(c) & set(names)):
                    time.sleep(0.3)
                elapsed = time.time() - t0
                # Give any stray reconnect a chance to respawn an agent, then look again.
                time.sleep(5)
                still_running = _running_names(c) & set(names)
                still_alive = _os_pids_alive(tokens)
                ui = {i["name"]: i["status"] for i in page.evaluate("window.tccGetAgentInfo()") if i["name"] in names}
                assert elapsed > 0.5, f"bulk stop finished in {elapsed:.2f}s; the race was not exercised"
                assert not still_running, f"Stop All left processes running behind stopped terminals: {still_running} (UI: {ui})"
                assert not still_alive, f"OS still shows these agent processes alive: {still_alive}"
                assert all(v == "stopped" for v in ui.values()), f"terminals not labelled stopped: {ui}"
        finally:
            for agent_id in ids:
                _delete_agent(c, agent_id)


def test_1589_palette_stop_all_leaves_zero_processes(browser):
    """The palette's Stop All / Start All are the other entry points to the same paths."""
    names, ids, tokens = [], [], []
    with _client() as c:
        try:
            names, ids, tokens = _create_slow_agents(c, "PAL", 987100)
            with _open_page(browser) as page:
                for agent_id in ids:
                    assert _wait_connected(page, agent_id), f"{agent_id} never connected"

                _palette(page, "Stop All Agents")
                deadline = time.time() + 30
                while time.time() < deadline and (_running_names(c) & set(names)):
                    time.sleep(0.3)
                time.sleep(5)
                assert not (_running_names(c) & set(names)), "palette Stop All left processes running"
                assert not _os_pids_alive(tokens), "OS still shows agent processes alive after palette Stop All"

                # And the palette's Start All brings every stopped terminal back.
                _palette(page, "Start All Agents")
                time.sleep(3.0)
                states = page.evaluate(f"{ids!r}.map(i => window.tccGetWSStats(i))")
                assert all(s["wsState"] == 1 and s["status"] == "connected" for s in states), f"not reconnected: {states}"
                assert len(_running_names(c) & set(names)) == 3
        finally:
            for agent_id in ids:
                _delete_agent(c, agent_id)


def test_guard_does_not_block_unexpected_close(browser):
    """A close this page did not ask for (another client stopped the agent) must still reconnect."""
    name = f"TCC-EXT-{uuid.uuid4().hex[:4]}"
    with _client() as c:
        agent_id = _create_agent(c, name)
        try:
            with _open_page(browser) as page:
                assert _wait_connected(page, agent_id), "never connected initially"
                r = c.post(f"/api/agents/{agent_id}/stop")  # "another client"
                assert r.status_code == 200
                deadline = time.time() + 25
                seen_closed, reconnected = False, False
                while time.time() < deadline:
                    s = _ws(page, agent_id)
                    if s["wsState"] != 1 or s["status"] != "connected":
                        seen_closed = True
                    if seen_closed and s["wsState"] == 1 and s["status"] == "connected" and name in _running_names(c):
                        reconnected = True
                        break
                    time.sleep(0.3)
                assert seen_closed, "socket never closed after external stop"
                assert reconnected, "terminal did not auto-reconnect after an unexpected close"
        finally:
            _delete_agent(c, agent_id)


# ---- 504: compute_next_cron across the DST rollback -------------------------


def _load_server_module():
    """Import server.py as a module (for compute_next_cron) without starting the app."""
    sys.path.insert(0, str(REPO_ROOT))
    spec = importlib.util.spec_from_file_location("tcc_server_for_cron_test", REPO_ROOT / "server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def compute_next_cron():
    return _load_server_module().compute_next_cron


def test_504_cron_stays_in_future_across_dst_rollback(compute_next_cron, monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        # The second 01:10 on 2026-11-01 (fold=1). "30 1 * * *" must give the SECOND 01:30.
        since = dt.datetime(2026, 11, 1, 1, 10, 0, fold=1)
        got = compute_next_cron("30 1 * * *", since=since.timestamp())
        assert got is not None
        assert got > since.timestamp(), f"returned a timestamp {since.timestamp() - got:.0f}s in the past"
        assert got == dt.datetime(2026, 11, 1, 1, 30, 0, fold=1).timestamp(), "should be the second 01:30"

        # Normal case: just before the first 01:30 lands on the first 01:30.
        since2 = dt.datetime(2026, 11, 1, 1, 0, 0)
        assert compute_next_cron("30 1 * * *", since=since2.timestamp()) == dt.datetime(2026, 11, 1, 1, 30).timestamp()

        # Every since across the repeated hour yields something strictly after it.
        for minute in range(60):
            for fold in (0, 1):
                s = dt.datetime(2026, 11, 1, 1, minute, 7, fold=fold)
                g = compute_next_cron("30 1 * * *", since=s.timestamp())
                assert g is not None and g > s.timestamp(), f"since={s.isoformat()} fold={fold} -> {g}"

        # Spring forward: 02:30 does not exist on 2026-03-08, so the next run is the day after.
        since3 = dt.datetime(2026, 3, 7, 12, 0)
        assert compute_next_cron("30 2 * * *", since=since3.timestamp()) == dt.datetime(2026, 3, 9, 2, 30).timestamp()

        # An ordinary day is unchanged.
        since4 = dt.datetime(2026, 11, 3, 12, 0)
        assert compute_next_cron("30 1 * * *", since=since4.timestamp()) == dt.datetime(2026, 11, 4, 1, 30).timestamp()
    finally:
        time.tzset()


def test_504_cron_month_jump_does_not_overflow(compute_next_cron):
    """Expressions that never match within a year must return None, not raise."""
    assert compute_next_cron("0 0 30 2 *", since=dt.datetime(2026, 11, 1).timestamp()) is None
    assert compute_next_cron("0 0 1 1 *", since=dt.datetime(9999, 6, 1).timestamp()) is None


# ---- 1108: renaming the active filter tag keeps the view --------------------


def test_1108_renaming_active_filter_tag_keeps_view(browser):
    """Renaming the tag that is the active filter keeps the view and moves the chip."""
    old = f"team-old-{uuid.uuid4().hex[:4]}"
    new = f"team-new-{uuid.uuid4().hex[:4]}"
    ids = []
    with _client() as c:
        try:
            for i in range(2):
                ids.append(_create_agent(c, f"TCC-1108-{i}-{uuid.uuid4().hex[:4]}", tags=[old]))
            with _open_page(browser) as page:
                for agent_id in ids:
                    _wait_connected(page, agent_id)

                page.click(f"#tag-filter .tag-chip:text-is('{old}')")  # activate the filter
                time.sleep(0.5)
                chips = page.evaluate("[...document.querySelectorAll('#tag-filter .tag-chip')].map(c => c.textContent + (c.classList.contains('active') ? '*' : ''))")
                assert any(ch == old + "*" for ch in chips), f"precondition: filter chip not active: {chips}"
                sidebar = page.evaluate("[...document.querySelectorAll('#agent-list .agent-list-item')].map(li => li.dataset.agentName)")
                assert len(sidebar) == 2, f"precondition: both agents listed under filter: {sidebar}"

                # Rename it through the real Manage Tags dialog.
                page.click("#manage-tags-btn")
                page.wait_for_selector("#tag-manager", state="visible", timeout=5000)
                row = page.locator("#tag-manager-body div", has_text=old).first
                row.locator("input").fill(new)
                row.locator("button", has_text="Rename").click()
                time.sleep(1.5)

                frames = page.evaluate("[...document.querySelectorAll('.terminal-frame')].map(f => ({id: f.id, d: f.style.display}))")
                for agent_id in ids:
                    d = next(f["d"] for f in frames if f["id"] == f"frame-{agent_id}")
                    assert d != "none", f"terminal {agent_id} hidden after renaming its active filter tag"
                sidebar = page.evaluate("[...document.querySelectorAll('#agent-list .agent-list-item')].map(li => li.dataset.agentName)")
                assert len(sidebar) == 2, f"sidebar entries vanished after rename: {sidebar}"
                chips = page.evaluate("[...document.querySelectorAll('#tag-filter .tag-chip')].map(c => c.textContent + (c.classList.contains('active') ? '*' : ''))")
                assert any(ch == new + "*" for ch in chips), f"chip does not show the new name as active: {chips}"
        finally:
            for agent_id in ids:
                _delete_agent(c, agent_id)
