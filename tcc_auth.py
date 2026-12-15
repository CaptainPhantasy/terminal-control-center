"""Local auth gate for Terminal Control Center.

Locks the UI + REST API + WebSocket behind a macOS LocalAuthentication unlock
(Mac password, or Touch ID with a signed helper) via bin/tcc-auth. The session is a
stdlib HMAC-signed cookie — no external dependencies. Pairs with binding to 127.0.0.1.
"""

import asyncio
import hashlib
import hmac
import os
import secrets
import subprocess
import time
from pathlib import Path

from fastapi import WebSocket
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.requests import Request

ROOT = Path(__file__).resolve().parent
SECRET_FILE = ROOT / ".tcc-secret"
AUTH_BIN = ROOT / "bin" / "tcc-auth"
COOKIE = "tcc_session"
TTL = 8 * 3600  # session lifetime: 8 hours

PIN_FILE = ROOT / ".tcc-pin"
OPEN_PATHS = {"/health", "/api/health", "/auth/unlock", "/auth/pin", "/favicon.ico"}


def _secret() -> bytes:
    try:
        data = SECRET_FILE.read_bytes()
        if len(data) >= 32:
            return data
    except FileNotFoundError:
        pass
    data = secrets.token_bytes(32)
    SECRET_FILE.write_bytes(data)
    os.chmod(SECRET_FILE, 0o600)
    return data


def _sign(expiry: int) -> str:
    mac = hmac.new(_secret(), str(expiry).encode(), hashlib.sha256).hexdigest()
    return f"{expiry}.{mac}"


def _valid(token: str | None) -> bool:
    if not token:
        return False
    try:
        exp_str, mac = token.split(".", 1)
        expiry = int(exp_str)
    except ValueError:
        return False
    if expiry < int(time.time()):
        return False
    expect = hmac.new(_secret(), exp_str.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(mac, expect)


def ws_authed(websocket: WebSocket) -> bool:
    return _valid(websocket.cookies.get(COOKIE))


LOCK_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>Terminal Control Center \u2014 Locked</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
 body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;
   background:#0d1b2a;color:#e8eef5;font:16px -apple-system,system-ui,sans-serif}
 .card{text-align:center;padding:40px 48px;border:1px solid #2a3f5a;border-radius:14px;background:#11233a;max-width:340px;width:90vw}
 h1{font-size:18px;margin:0 0 4px;color:#ff9128}
 p{color:#7a90a8;margin:0 0 20px;font-size:13px}
 input{font:inherit;text-align:center;width:100%;box-sizing:border-box;color:#e8eef5;
   background:#0d1b2a;border:1px solid #2a3f5a;border-radius:9px;padding:12px 16px;margin-bottom:12px;letter-spacing:8px;font-size:20px}
 input:focus{outline:none;border-color:#ff9128}
 button{font:inherit;font-weight:600;color:#0d1b2a;background:#ff9128;border:0;border-radius:9px;
   padding:12px 24px;cursor:pointer;width:100%}
 button:disabled{opacity:.5;cursor:default}
 .err{color:#eb5b5b;font-size:13px;margin-top:12px;min-height:18px}
 .alt{margin-top:16px;font-size:12px;color:#4a6080}
 .alt a{color:#5a7090;text-decoration:none;cursor:pointer}
</style></head>
<body><div class="card">
 <h1>Terminal Control Center</h1>
 <p>Enter PIN to unlock</p>
 <form onsubmit="return pinUnlock(event)">
   <input id="pin" type="password" inputmode="numeric" pattern="[0-9]*" placeholder="\u2022\u2022\u2022\u2022" autocomplete="off" autofocus>
   <button id="u" type="submit">Unlock</button>
 </form>
 <div class="err" id="e"></div>
 <div class="alt">At this Mac? <a onclick="localUnlock()">Use system auth</a></div>
</div>
<script>
async function pinUnlock(ev){
 ev.preventDefault();
 const b=document.getElementById('u'),e=document.getElementById('e'),pin=document.getElementById('pin').value;
 b.disabled=true;e.textContent='';
 try{const r=await fetch('/auth/pin',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({pin})});
   if(r.ok){location.reload();return;}
   e.textContent='Wrong PIN.';}
 catch(_){e.textContent='Unlock error.';}
 b.disabled=false;}
async function localUnlock(){
 const e=document.getElementById('e');
 e.textContent='Check the system prompt\u2026';
 try{const r=await fetch('/auth/unlock',{method:'POST'});
   if(r.ok){location.reload();return;}
   e.textContent='System auth failed or cancelled.';}
 catch(_){e.textContent='Unlock error.';}}
</script></body></html>"""


def install_auth(app) -> None:
    @app.middleware("http")
    async def _gate(request: Request, call_next):
        path = request.url.path
        if (
            request.method == "OPTIONS"
            or path in OPEN_PATHS
            or path.startswith("/auth/")
            or _valid(request.cookies.get(COOKIE))
        ):
            return await call_next(request)
        if path.startswith("/api") or path.startswith("/ws"):
            return JSONResponse({"ok": False, "error": "locked"}, status_code=401)
        return HTMLResponse(LOCK_HTML)

    @app.post("/auth/unlock")
    async def _unlock() -> JSONResponse:
        if not AUTH_BIN.exists():
            return JSONResponse({"ok": False, "error": "auth helper missing"}, status_code=500)
        # The helper blocks on the macOS authentication prompt for as long as the user takes
        # (up to the 120s cap). Run it off the event loop so PTY readers, WebSocket input and
        # other API calls — including a PIN unlock from a phone — keep working meanwhile.
        try:
            proc = await asyncio.get_running_loop().run_in_executor(
                None, lambda: subprocess.run([str(AUTH_BIN)], timeout=120)
            )
        except subprocess.TimeoutExpired:
            return JSONResponse({"ok": False, "error": "timeout"}, status_code=408)
        if proc.returncode == 0:
            expiry = int(time.time()) + TTL
            resp = JSONResponse({"ok": True})
            resp.set_cookie(COOKIE, _sign(expiry), max_age=TTL, httponly=True, samesite="lax", path="/")
            return resp
        return JSONResponse({"ok": False, "error": "authentication failed"}, status_code=401)

    @app.post("/auth/pin")
    async def _pin_unlock(payload: dict) -> JSONResponse:
        try:
            stored_pin = PIN_FILE.read_text().strip()
        except FileNotFoundError:
            return JSONResponse({"ok": False, "error": "pin not configured"}, status_code=500)
        submitted = (payload.get("pin") or "").strip()
        if submitted and hmac.compare_digest(submitted, stored_pin):
            expiry = int(time.time()) + TTL
            resp = JSONResponse({"ok": True})
            resp.set_cookie(COOKIE, _sign(expiry), max_age=TTL, httponly=True, samesite="lax", path="/")
            return resp
        return JSONResponse({"ok": False, "error": "invalid pin"}, status_code=401)
