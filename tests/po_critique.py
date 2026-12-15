"""Harsh Product Owner critique session.

Drives the live app like a demanding daily user trying to find friction:
health under burst, list under load, scrollback per floyd, bulk no-op,
CRUD stress, invalid input edge cases.

The server is PIN-gated (tcc_auth.py). Every request here goes through the same
authenticated httpx client the pytest suite uses (`_helpers.client()`), which redeems the
PIN once from TCC_PIN / .tcc-pin and carries the signed session cookie. There is no
test-only bypass in the app, so an anonymous request would simply be answered 401.

Run via:
    python3 tests/po_critique.py [TCC_BASE]      # default http://localhost:9527, or $TCC_BASE
"""

from __future__ import annotations

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _helpers import client as make_client, read_pin  # noqa: E402

DEFAULT_BASE = os.environ.get("TCC_BASE", "http://localhost:9527")


def main() -> int:
    if len(sys.argv) > 1:
        base = sys.argv[1].rstrip("/")
    else:
        base = DEFAULT_BASE
    # Point the shared helpers at the requested server before the first unlock.
    import _helpers
    _helpers.DEFAULT_BASE = base

    if not read_pin():
        print(f"no TCC PIN found (set TCC_PIN or create {_helpers.PIN_FILE}) — cannot authenticate", file=sys.stderr)
        return 2

    issues: list[str] = []

    # One authenticated client for the whole session; it carries the session cookie.
    with make_client(timeout=15.0) as c:
        def q(path):
            r = c.get(path)
            return r.status_code, r.content

        def post(path, data):
            r = c.post(path, json=data)
            return r.status_code, r.content

        def delete(path):
            r = c.delete(path)
            return r.status_code

        # 0. The gate: an anonymous request must still be refused, and ours must be let in.
        print("\n=== Gate: anonymous refused, authenticated allowed ===")
        with make_client(timeout=15.0, authed=False) as anon:
            anon_code = anon.get("/api/agents").status_code
        auth_code = c.get("/api/agents").status_code
        print(f"  anonymous /api/agents -> {anon_code}; authenticated -> {auth_code}")
        if anon_code != 401 or auth_code != 200:
            issues.append(f"auth gate unexpected: anon={anon_code}, authed={auth_code}")

        # 1. Health under repeated rapid hits (60 quick pings)
        print("\n=== Stress 1: 60 rapid /api/health pings ===")
        fail = 0
        t0 = time.time()
        for _ in range(60):
            try:
                s, _ = q("/api/health")
                if s != 200:
                    fail += 1
            except Exception:
                fail += 1
        elapsed = time.time() - t0
        print(f"60 hits in {elapsed:.2f}s, {fail} failures")
        if fail > 0:
            issues.append(f"health endpoint dropped {fail}/60 under burst")

        # 2. List + status enrichment cost
        print("\n=== Stress 2: 20 sequential /api/agents calls ===")
        t0 = time.time()
        for _ in range(20):
            q("/api/agents")
        print(f"20 hits in {time.time() - t0:.2f}s")

        # 3. Performance endpoint
        print("\n=== Stress 3: Performance metrics under load ===")
        _, body = q("/api/performance")
        print(json.loads(body))

        # 4. Read scrollback for each floyd
        print("\n=== Stress 4: Scrollback download for each floyd ===")
        agents = json.loads(q("/api/agents")[1])
        for a in agents:
            if "floyd" in (a.get("tags") or []):
                s, body = q(f"/api/agents/{a['id']}/scrollback")
                print(f"  {a['name']:20s} {len(body):6d} bytes (status {s})")

        # 5. Bulk operations don't blow up under no-op
        print("\n=== Stress 5: Bulk start with all already running ===")
        s, body = post("/api/bulk/start", {})
        print(f"  status={s} body={body[:120]!r}")
        if s != 200:
            issues.append(f"bulk/start answered {s}")

        # 6. CRUD round-trip x10
        print("\n=== Stress 6: 10 rapid create/delete round-trips ===")
        t0 = time.time()
        created_fail = deleted_fail = 0
        for i in range(10):
            try:
                s, body = post(
                    "/api/agents",
                    {"name": f"po-stress-{i}", "directory": "/tmp", "command": "bash"},
                )
                if s != 200:
                    created_fail += 1
                    continue
                agent = json.loads(body)
                if delete(f"/api/agents/{agent['id']}") != 200:
                    deleted_fail += 1
            except Exception as e:
                created_fail += 1
                print(f"  iter {i}: {e}")
        print(
            f"  10 cycles in {time.time() - t0:.2f}s, "
            f"create_fail={created_fail}, delete_fail={deleted_fail}"
        )
        if created_fail or deleted_fail:
            issues.append(
                f"CRUD round-trip stress: create_fail={created_fail}, delete_fail={deleted_fail}"
            )

        # 7. Invalid input edge cases
        print("\n=== Stress 7: Invalid agent inputs ===")
        cases = [
            ({"name": "", "directory": "/tmp", "command": "bash"}, "empty name"),
            ({"name": "x" * 200, "directory": "/tmp", "command": "bash"}, "huge name"),
            ({"name": "ok", "directory": "/etc/passwd", "command": "bash"}, "non-dir directory"),
            ({"name": "ok2", "directory": "/tmp", "command": ""}, "empty command"),
            ({"name": "../etc", "directory": "/tmp", "command": "bash"}, "name with traversal"),
        ]
        for body, label in cases:
            r = c.post("/api/agents", json=body)
            print(f"  {label:25s} -> {r.status_code}")
            if r.status_code != 422:
                issues.append(f"invalid input '{label}' was accepted with {r.status_code}")

    print("\n\nFINAL ISSUES:", issues if issues else "(none)")
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
