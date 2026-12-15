"""Shared pytest fixtures for TCC tests."""

from __future__ import annotations

import os
import pytest

from _helpers import (
    ARTIFACTS_DIR,
    base_url,
    client,
    is_server_up,
    session_cookies,
    unlock,
)


@pytest.fixture(scope="session", autouse=True)
def _ensure_server_up():
    """Skip the entire suite if the server isn't already running.

    Tests do NOT start the server themselves — they assume a live launchd-managed instance on
    port 9527. This avoids accidentally killing the user's daily-driver session.
    """
    if not is_server_up(timeout=2.0):
        pytest.skip(f"TCC server not reachable at {base_url()} — start it before running tests")


@pytest.fixture(scope="session", autouse=True)
def _ensure_authed(_ensure_server_up):
    """Unlock once per session; the whole suite runs as an authenticated user.

    Runs after the server check so an unreachable server still reports "skip", not a PIN
    error. The app's auth gate stays fully in force — this redeems the PIN exactly as the
    lock screen does and reuses the signed cookie for every test.
    """
    try:
        unlock()
    except Exception as exc:  # noqa: BLE001 — surface the real reason, do not mask as a test failure
        pytest.exit(f"cannot authenticate to TCC at {base_url()}: {exc}", returncode=1)


@pytest.fixture(scope="session")
def cookies() -> dict:
    """Session cookie jar for tests that build their own httpx client."""
    return session_cookies()


@pytest.fixture
def api() -> "object":
    """Authenticated httpx client, closed at teardown."""
    with client(timeout=15.0) as c:
        yield c


@pytest.fixture
def anon_api():
    """Unauthenticated httpx client — a browser with no session. Used to prove the gate holds."""
    with client(timeout=15.0, authed=False) as c:
        yield c


@pytest.fixture(scope="session")
def tcc_base() -> str:
    return base_url()


@pytest.fixture(scope="session")
def headed() -> bool:
    return os.environ.get("HEADED", "0") == "1"


@pytest.fixture
def artifacts_dir(request) -> str:
    """Per-test artifacts directory. Cleaned at fixture teardown only on success."""
    name = request.node.name.replace("[", "_").replace("]", "").replace("/", "_")
    target = ARTIFACTS_DIR / name
    target.mkdir(parents=True, exist_ok=True)
    return str(target)
