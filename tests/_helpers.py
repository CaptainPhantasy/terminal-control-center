"""Shared helpers for TCC tests: server-lifecycle, auth, polling, artifact paths."""

from __future__ import annotations

import os
import pathlib
import subprocess
import time
from typing import Optional
from urllib.parse import urlparse

import httpx


REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
ARTIFACTS_DIR = REPO_ROOT / "tests" / "artifacts"
ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)

DEFAULT_BASE = os.environ.get("TCC_BASE", "http://localhost:9527")
LAUNCHD_LABEL = "com.legacyai.tcc"

# Auth gate (see tcc_auth.py). The PIN lives next to server.py in a gitignored file; anything
# that talks to the API — httpx calls and Playwright browser contexts alike — must present the
# HMAC-signed session cookie, or every endpoint answers 401.
COOKIE_NAME = "tcc_session"
PIN_FILE = REPO_ROOT / ".tcc-pin"

_session_cookie: Optional[str] = None


def base_url() -> str:
    return DEFAULT_BASE


def is_server_up(timeout: float = 1.5) -> bool:
    try:
        r = httpx.get(f"{DEFAULT_BASE}/api/health", timeout=timeout)
        return r.status_code == 200 and r.json().get("status") == "ok"
    except Exception:
        return False


# ---- Authentication --------------------------------------------------------


def read_pin() -> Optional[str]:
    """Return the PIN the server under test expects.

    Precedence: TCC_PIN env var, then `.tcc-pin` beside this checkout's server.py. Use
    TCC_PIN when pointing the suite at a server whose PIN file is not in this tree.
    """
    env_pin = os.environ.get("TCC_PIN", "").strip()
    if env_pin:
        return env_pin
    try:
        file_pin = PIN_FILE.read_text().strip()
    except (FileNotFoundError, OSError):
        return None
    return file_pin or None


def unlock(timeout: float = 10.0) -> str:
    """Redeem the PIN at POST /auth/pin once and return the session cookie value.

    Cached for the life of the process so the suite unlocks once, not once per test. This is
    the same path a human takes in the lock screen — no test-only bypass exists in the app.
    """
    global _session_cookie
    if _session_cookie:
        return _session_cookie

    pin = read_pin()
    if not pin:
        raise RuntimeError(
            f"no TCC PIN found: set TCC_PIN, or place the PIN in {PIN_FILE} "
            "(the file the server itself reads)"
        )
    with httpx.Client(base_url=DEFAULT_BASE, timeout=timeout) as anon:
        r = anon.post("/auth/pin", json={"pin": pin})
    if r.status_code != 200:
        raise RuntimeError(f"TCC unlock failed: HTTP {r.status_code} — {r.text[:200]}")
    jar_cookie = r.cookies.get(COOKIE_NAME)
    if not jar_cookie:
        raise RuntimeError("TCC unlock succeeded but returned no session cookie")
    _session_cookie = jar_cookie
    return jar_cookie


def session_cookies() -> dict[str, str]:
    """Cookie jar for an authenticated httpx client."""
    return {COOKIE_NAME: unlock()}


def client(timeout: float = 10.0, authed: bool = True) -> httpx.Client:
    """httpx client bound to the server under test.

    authed=True (the default) carries the session cookie; authed=False is how a
    browser with no session looks, and is what the 401 assertions use.
    """
    kwargs: dict = {"base_url": DEFAULT_BASE, "timeout": timeout}
    if authed:
        kwargs["cookies"] = session_cookies()
    return httpx.Client(**kwargs)


def install_browser_auth(context) -> None:
    """Give a Playwright browser context the same session cookie the HTTP tests use.

    Without it the SPA never loads — the gate serves the PIN screen — and every UI test
    would fail on a missing `#agent-list`, which has nothing to do with what it tests.
    """
    parsed = urlparse(DEFAULT_BASE)
    host = parsed.hostname or "localhost"
    context.add_cookies(
        [
            {
                "name": COOKIE_NAME,
                "value": unlock(),
                "domain": host,
                "path": "/",
                "httpOnly": True,
                "secure": parsed.scheme == "https",
                "sameSite": "Lax",
            }
        ]
    )


def wait_for_server(timeout: float = 30.0, poll: float = 0.4) -> bool:
    """Block until /api/health responds or timeout. Returns True on success."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if is_server_up():
            return True
        time.sleep(poll)
    return False


def restart_launchd_tcc(timeout: float = 30.0) -> bool:
    """Cleanly bounce the launchd-managed TCC.

    Uses `launchctl kickstart -k` which kills the running instance and relaunches it from the
    same plist. Returns True once /api/health is up again.
    """
    uid = os.getuid()
    target = f"gui/{uid}/{LAUNCHD_LABEL}"
    subprocess.run(
        ["launchctl", "kickstart", "-k", target],
        capture_output=True,
        check=False,
        timeout=10,
    )
    return wait_for_server(timeout=timeout)


def list_agents() -> list[dict]:
    with client(timeout=5) as c:
        r = c.get("/api/agents")
    r.raise_for_status()
    return r.json()


def find_floyd_agent(preferred: str = "FLOYD-STABILITY") -> Optional[dict]:
    """Return the agent dict for the named floyd agent (or first floyd-tagged one)."""
    agents = list_agents()
    for a in agents:
        if a.get("name") == preferred:
            return a
    for a in agents:
        if "floyd" in (a.get("tags") or []):
            return a
    return None


def run_llm_do(action: str, **kwargs) -> dict:
    """Convenience wrapper for the LLM API endpoint."""
    payload = {"action": action, **{k: v for k, v in kwargs.items() if v is not None}}
    with client(timeout=30) as c:
        r = c.post("/api/llm/do", json=payload)
    r.raise_for_status()
    return r.json()


def kill_agent_processes(agent_name_substring: str) -> int:
    """Stop any running TCC-managed processes whose agent name contains the substring.

    Uses /api/llm/do action=stop for graceful shutdown. Returns count stopped.
    """
    stopped = 0
    for a in list_agents():
        if agent_name_substring.lower() in a.get("name", "").lower():
            if a.get("status") == "running":
                try:
                    run_llm_do("stop", agent=a["name"])
                    stopped += 1
                except Exception:
                    pass
    return stopped
