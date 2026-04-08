import asyncio
import fcntl
import json
import logging
import os
import pty
import shlex
import struct
import termios
import time
import uuid
from contextlib import asynccontextmanager
from typing import Dict, List, Literal, Optional, Set

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, field_validator
import uvicorn

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("tcc")


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

LAUNCHD_TYPES = {"none", "timer", "hook", "keepalive"}


class AgentCreate(BaseModel):
    name: str
    directory: str
    command: str
    env: Optional[Dict[str, str]] = None
    order: int = 0
    tags: Optional[List[str]] = None
    auto_start: bool = False
    pinned: bool = False
    launchd_type: Literal["none", "timer", "hook", "keepalive"] = "none"
    launchd_interval: int = 3600
    launchd_watchpath: str = ""

    @field_validator("launchd_type")
    @classmethod
    def validate_launchd_type(cls, v: str) -> str:
        if v not in LAUNCHD_TYPES:
            raise ValueError(f"launchd_type must be one of {LAUNCHD_TYPES}")
        return v

    @field_validator("directory")
    @classmethod
    def directory_must_exist(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("directory must not be empty")
        if not os.path.isdir(v):
            raise ValueError(f"directory does not exist: {v}")
        return v

    @field_validator("command")
    @classmethod
    def command_must_parse(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("command must not be empty")
        try:
            shlex.split(v)
        except ValueError as e:
            raise ValueError(f"command is not parseable: {e}")
        return v


class AgentUpdate(BaseModel):
    name: Optional[str] = None
    directory: Optional[str] = None
    command: Optional[str] = None
    env: Optional[Dict[str, str]] = None
    order: Optional[int] = None
    tags: Optional[List[str]] = None
    auto_start: Optional[bool] = None
    pinned: Optional[bool] = None
    launchd_type: Optional[Literal["none", "timer", "hook", "keepalive"]] = None
    launchd_interval: Optional[int] = None
    launchd_watchpath: Optional[str] = None

    @field_validator("launchd_type")
    @classmethod
    def validate_launchd_type(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        if v not in LAUNCHD_TYPES:
            raise ValueError(f"launchd_type must be one of {LAUNCHD_TYPES}")
        return v

    @field_validator("directory")
    @classmethod
    def directory_must_exist(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = v.strip()
        if not v:
            raise ValueError("directory must not be empty")
        if not os.path.isdir(v):
            raise ValueError(f"directory does not exist: {v}")
        return v

    @field_validator("command")
    @classmethod
    def command_must_parse(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = v.strip()
        if not v:
            raise ValueError("command must not be empty")
        try:
            shlex.split(v)
        except ValueError as e:
            raise ValueError(f"command is not parseable: {e}")
        return v


class Agent(BaseModel):
    id: str
    name: str
    directory: str
    command: str
    env: Optional[Dict[str, str]] = None
    order: int = 0
    tags: Optional[List[str]] = None
    auto_start: bool = False
    pinned: bool = False
    launchd_type: str = "none"
    launchd_interval: int = 3600
    launchd_watchpath: str = ""


class ResizePayload(BaseModel):
    cols: int
    rows: int


class BroadcastPayload(BaseModel):
    agent_ids: List[str]
    input: str


class TemplateCreate(BaseModel):
    name: str
    directory: str
    command: str
    env: Optional[Dict[str, str]] = None
    tags: Optional[List[str]] = None


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

AGENTS_FILE = "agents.json"
TEMPLATES_FILE = "templates.json"


def load_agents() -> Dict[str, dict]:
    if not os.path.exists(AGENTS_FILE):
        with open(AGENTS_FILE, "w") as f:
            json.dump({}, f)
    with open(AGENTS_FILE, "r") as f:
        try:
            return json.load(f)
        except json.JSONDecodeError:
            return {}


def save_agents(agents: Dict[str, dict]):
    with open(AGENTS_FILE, "w") as f:
        json.dump(agents, f, indent=2)


def load_templates() -> Dict[str, dict]:
    if not os.path.exists(TEMPLATES_FILE):
        with open(TEMPLATES_FILE, "w") as f:
            json.dump({}, f)
    with open(TEMPLATES_FILE, "r") as f:
        try:
            return json.load(f)
        except json.JSONDecodeError:
            return {}


def save_templates(templates: Dict[str, dict]):
    with open(TEMPLATES_FILE, "w") as f:
        json.dump(templates, f, indent=2)


# ---------------------------------------------------------------------------
# Launchd Automation Helpers
# ---------------------------------------------------------------------------
import shutil
import subprocess

def _get_plist_path(agent_id: str) -> str:
    return os.path.expanduser(f"~/Library/LaunchAgents/com.legacyai.tcc.{agent_id}.plist")

def _generate_launchd_plist(agent_id: str, agent: dict):
    try:
        plist_path = _get_plist_path(agent_id)
        out_log = f"/tmp/tcc_agent_{agent_id}.out.log"
        err_log = f"/tmp/tcc_agent_{agent_id}.err.log"

        # Touch logs to ensure they exist for tail
        open(out_log, 'a').close()
        open(err_log, 'a').close()

        l_type = agent.get("launchd_type", "none")
        if l_type == "none":
            return

        # Validate working directory exists
        directory = agent.get("directory", "")
        if not os.path.isdir(directory):
            logger.warning("launchd plist skipped: directory %s does not exist", directory)
            return

        cmd_args = shlex.split(agent["command"])
        # Resolve to absolute paths for launchd
        resolved_cmd = shutil.which(cmd_args[0]) if cmd_args else None
        if resolved_cmd:
            cmd_args[0] = resolved_cmd

        # Build ProgramArguments XML
        args_xml = ""
        for arg in cmd_args:
            args_xml += f"        <string>{arg}</string>\n"

        trigger_xml = ""
        if l_type == "timer":
            trigger_xml = f"    <key>StartInterval</key>\n    <integer>{agent.get('launchd_interval', 3600)}</integer>"
        elif l_type == "hook":
            watchpath = agent.get("launchd_watchpath", "")
            if watchpath and not os.path.exists(watchpath):
                logger.warning("launchd watch path does not exist: %s", watchpath)
            trigger_xml = f"    <key>WatchPaths</key>\n    <array>\n        <string>{watchpath}</string>\n    </array>"
        elif l_type == "keepalive":
            trigger_xml = "    <key>KeepAlive</key>\n    <true/>\n    <key>RunAtLoad</key>\n    <true/>"

        plist_content = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.legacyai.tcc.{agent_id}</string>
    <key>WorkingDirectory</key>
    <string>{os.path.abspath(directory)}</string>
    <key>ProgramArguments</key>
    <array>
{args_xml}    </array>
    <key>StandardOutPath</key>
    <string>{out_log}</string>
    <key>StandardErrorPath</key>
    <string>{err_log}</string>
{trigger_xml}
</dict>
</plist>"""
        os.makedirs(os.path.dirname(plist_path), exist_ok=True)
        with open(plist_path, "w") as f:
            f.write(plist_content)

        # Unload if loaded previously, then load
        subprocess.run(["launchctl", "unload", plist_path], capture_output=True)
        result = subprocess.run(["launchctl", "load", plist_path], capture_output=True)
        if result.returncode != 0:
            logger.error("launchctl load failed: %s", result.stderr.decode(errors="replace"))
        else:
            logger.info("launchd plist loaded for agent %s", agent_id)
    except Exception:
        logger.exception("Failed to generate launchd plist for agent %s", agent_id)


def _remove_launchd_plist(agent_id: str):
    try:
        plist_path = _get_plist_path(agent_id)
        subprocess.run(["launchctl", "unload", plist_path], capture_output=True)
        if os.path.exists(plist_path):
            os.remove(plist_path)
            logger.info("Removed launchd plist for agent %s", agent_id)
    except Exception:
        logger.exception("Failed to remove launchd plist for agent %s", agent_id)

# ---------------------------------------------------------------------------
# Process registry — PTY processes persist independently of WebSocket clients
# ---------------------------------------------------------------------------

class ProcessHandle:
    """Holds a running PTY process and its connected WebSocket clients."""
    __slots__ = ("process", "master_fd", "websockets", "pty_reader_task",
                 "scrollback", "scrollback_limit", "started_at", "restart_count",
                 "fd_closed")

    def __init__(self, process: asyncio.subprocess.Process, master_fd: int):
        self.process = process
        self.master_fd = master_fd
        self.websockets: List[WebSocket] = []
        self.pty_reader_task: Optional[asyncio.Task] = None
        self.scrollback: bytearray = bytearray()
        self.scrollback_limit: int = 64 * 1024  # 64 KB ring
        self.started_at: float = time.time()
        self.restart_count: int = 0
        self.fd_closed: bool = False

    def close_fd(self):
        """Close master_fd exactly once. Safe to call multiple times."""
        if not self.fd_closed:
            self.fd_closed = True
            try:
                os.close(self.master_fd)
            except OSError:
                pass

    def append_scrollback(self, data: bytes):
        self.scrollback.extend(data)
        if len(self.scrollback) > self.scrollback_limit:
            self.scrollback = self.scrollback[-self.scrollback_limit:]

    def get_clean_scrollback(self) -> bytes:
        if not self.scrollback:
            return b""
        reset = b"\x1b[H\x1b[2J\x1b[3J"
        buf = bytes(self.scrollback)
        min_keep = min(len(buf), 32 * 1024)
        search_start = len(buf) - min_keep
        if search_start > 0:
            nl_pos = buf.find(ord("\n"), search_start)
            if nl_pos != -1 and nl_pos < len(buf) - 1:
                buf = buf[nl_pos + 1:]
        return reset + buf

    def get_raw_scrollback(self) -> bytes:
        """Return raw scrollback for export (strip ANSI escape sequences)."""
        import re
        raw = bytes(self.scrollback).decode("utf-8", errors="replace")
        # Strip ANSI escape sequences
        cleaned = re.sub(r'\x1b\[[0-9;]*[a-zA-Z]', '', raw)
        cleaned = re.sub(r'\x1b\][^\x07]*\x07', '', cleaned)  # OSC sequences
        cleaned = re.sub(r'\x1b[()][0-9A-B]', '', cleaned)
        return cleaned.encode("utf-8")

    @property
    def alive(self) -> bool:
        return self.process.returncode is None


running_processes: Dict[str, ProcessHandle] = {}
# Track metrics that persist across restarts
agent_metrics: Dict[str, dict] = {}  # id -> {restart_count, total_uptime, last_started}


async def broadcast_to_clients(handle: ProcessHandle, data: bytes):
    dead: List[WebSocket] = []
    for ws in handle.websockets:
        try:
            await ws.send_bytes(data)
        except Exception:
            dead.append(ws)
    for ws in dead:
        handle.websockets.remove(ws)


async def pty_reader_loop(agent_id: str, handle: ProcessHandle):
    """Read PTY output using event-loop add_reader (non-blocking).

    This avoids the thread-executor approach which deadlocks on macOS when
    the fd is closed while a thread is blocked in os.read().
    """
    loop = asyncio.get_running_loop()
    fd = handle.master_fd
    queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    # Set fd to non-blocking so os.read never blocks the event loop.
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    fcntl.fcntl(fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

    def _on_readable():
        try:
            data = os.read(fd, 65536)
            if not data:
                queue.put_nowait(None)
                return
            queue.put_nowait(data)
        except BlockingIOError:
            pass  # Spurious wake, no data yet
        except OSError:
            queue.put_nowait(None)

    loop.add_reader(fd, _on_readable)
    try:
        while True:
            data = await queue.get()
            if data is None:
                break
            handle.append_scrollback(data)
            await broadcast_to_clients(handle, data)
    except asyncio.CancelledError:
        pass
    except Exception:
        pass
    finally:
        try:
            loop.remove_reader(fd)
        except Exception:
            pass
        await _cleanup_process(agent_id, handle)


async def _cleanup_process(agent_id: str, handle: ProcessHandle):
    for ws in list(handle.websockets):
        try:
            await ws.send_json({"type": "status", "status": "exited"})
        except Exception:
            pass
    handle.close_fd()
    # Update metrics
    if agent_id in agent_metrics:
        agent_metrics[agent_id]["total_uptime"] += time.time() - handle.started_at
    if running_processes.get(agent_id) is handle:
        running_processes.pop(agent_id, None)


async def spawn_process(agent_id: str, agent: dict) -> ProcessHandle:
    command_str = agent["command"]
    directory = agent["directory"]
    agent_env = agent.get("env")

    cmd_args = shlex.split(command_str)
    master_fd, slave_fd = pty.openpty()
    winsize = struct.pack("HHHH", 24, 80, 0, 0)
    fcntl.ioctl(master_fd, termios.TIOCSWINSZ, winsize)

    proc_env = os.environ.copy()
    proc_env["TERM"] = "xterm-256color"
    if agent_env:
        proc_env.update(agent_env)

    process = await asyncio.create_subprocess_exec(
        *cmd_args,
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        cwd=directory,
        env=proc_env,
        close_fds=True,
    )
    os.close(slave_fd)

    handle = ProcessHandle(process, master_fd)

    # Carry over restart count from metrics
    if agent_id not in agent_metrics:
        agent_metrics[agent_id] = {"restart_count": 0, "total_uptime": 0.0, "last_started": time.time()}
    else:
        agent_metrics[agent_id]["last_started"] = time.time()
    handle.restart_count = agent_metrics[agent_id]["restart_count"]

    running_processes[agent_id] = handle
    handle.pty_reader_task = asyncio.create_task(pty_reader_loop(agent_id, handle))
    return handle


async def kill_process(agent_id: str):
    _remove_launchd_plist(agent_id)
    handle = running_processes.pop(agent_id, None)
    if handle is None:
        return
    # Update metrics before killing
    if agent_id in agent_metrics:
        agent_metrics[agent_id]["total_uptime"] += time.time() - handle.started_at
    # 1. Remove the fd from the event loop and close it.  This stops the
    #    add_reader callback and causes the reader coroutine's queue.get()
    #    to receive None on the next (or current) _on_readable call.
    loop = asyncio.get_running_loop()
    try:
        loop.remove_reader(handle.master_fd)
    except Exception:
        pass
    handle.close_fd()
    # 2. Cancel the reader task — unblocks queue.get() immediately.
    if handle.pty_reader_task and not handle.pty_reader_task.done():
        handle.pty_reader_task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(handle.pty_reader_task), timeout=1.0)
        except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
            pass
    # 3. Terminate/kill the child process.
    try:
        handle.process.terminate()
        await asyncio.wait_for(handle.process.wait(), timeout=2.0)
    except (ProcessLookupError, asyncio.TimeoutError):
        try:
            handle.process.kill()
        except ProcessLookupError:
            pass
    # 4. Notify WebSocket clients.
    for ws in list(handle.websockets):
        try:
            await ws.send_json({"type": "status", "status": "disconnected"})
            await ws.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Auto-start agents marked as auto_start
    agents = load_agents()
    for agent_id, agent in agents.items():
        if agent.get("auto_start", False):
            try:
                await spawn_process(agent_id, agent)
            except Exception:
                pass
    yield
    for agent_id in list(running_processes):
        await kill_process(agent_id)


app = FastAPI(lifespan=lifespan)

STATIC_DIR = "static"
os.makedirs(STATIC_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ---------------------------------------------------------------------------
# Agent CRUD
# ---------------------------------------------------------------------------

@app.get("/api/agents")
async def get_agents():
    agents = load_agents()
    result = list(agents.values())
    for a in result:
        aid = a["id"]
        if aid in running_processes:
            h = running_processes[aid]
            a["status"] = "running" if h.alive else "exited"
            a["uptime"] = time.time() - h.started_at
            a["restart_count"] = agent_metrics.get(aid, {}).get("restart_count", 0)
        else:
            a["status"] = "stopped"
            a["uptime"] = 0
            a["restart_count"] = agent_metrics.get(aid, {}).get("restart_count", 0)
    result.sort(key=lambda a: (-a.get("pinned", False), a.get("order", 0)))
    return result


@app.post("/api/agents")
async def create_agent(agent_in: AgentCreate):
    agents = load_agents()
    agent_id = str(uuid.uuid4())
    new_agent = Agent(
        id=agent_id,
        name=agent_in.name,
        directory=agent_in.directory,
        command=agent_in.command,
        env=agent_in.env,
        order=agent_in.order,
        tags=agent_in.tags or [],
        auto_start=agent_in.auto_start,
        pinned=agent_in.pinned,
        launchd_type=agent_in.launchd_type,
        launchd_interval=agent_in.launchd_interval,
        launchd_watchpath=agent_in.launchd_watchpath,
    )
    agents[agent_id] = new_agent.model_dump()
    save_agents(agents)
    return new_agent


@app.put("/api/agents/{agent_id}")
async def update_agent(agent_id: str, updates: AgentUpdate):
    agents = load_agents()
    if agent_id not in agents:
        raise HTTPException(status_code=404, detail="Agent not found")
    agent = agents[agent_id]
    for field, value in updates.model_dump(exclude_none=True).items():
        agent[field] = value
    agents[agent_id] = agent
    save_agents(agents)
    return agent


@app.delete("/api/agents/{agent_id}")
async def delete_agent(agent_id: str):
    agents = load_agents()
    if agent_id not in agents:
        raise HTTPException(status_code=404, detail="Agent not found")
    await kill_process(agent_id)
    del agents[agent_id]
    save_agents(agents)
    agent_metrics.pop(agent_id, None)
    return {"ok": True}


@app.get("/api/agents/{agent_id}/status")
async def agent_status(agent_id: str):
    agents = load_agents()
    if agent_id not in agents:
        raise HTTPException(status_code=404, detail="Agent not found")
    if agent_id in running_processes:
        h = running_processes[agent_id]
        status = "running" if h.alive else "exited"
        uptime = time.time() - h.started_at
    else:
        status = "stopped"
        uptime = 0
    metrics = agent_metrics.get(agent_id, {})
    return {"id": agent_id, "status": status, "uptime": uptime,
            "restart_count": metrics.get("restart_count", 0)}


@app.post("/api/agents/{agent_id}/restart")
async def restart_agent(agent_id: str):
    agents = load_agents()
    if agent_id not in agents:
        raise HTTPException(status_code=404, detail="Agent not found")
    await kill_process(agent_id)
    # Increment restart count
    if agent_id not in agent_metrics:
        agent_metrics[agent_id] = {"restart_count": 0, "total_uptime": 0.0, "last_started": 0}
    agent_metrics[agent_id]["restart_count"] += 1
    return {"id": agent_id, "restarted": True}


@app.post("/api/agents/{agent_id}/resize")
async def resize_terminal(agent_id: str, payload: ResizePayload):
    handle = running_processes.get(agent_id)
    if handle is None:
        raise HTTPException(status_code=404, detail="No running process for agent")
    try:
        winsize = struct.pack("HHHH", payload.rows, payload.cols, 0, 0)
        fcntl.ioctl(handle.master_fd, termios.TIOCSWINSZ, winsize)
    except OSError as e:
        raise HTTPException(status_code=500, detail=str(e))
    return {"ok": True}


# ---------------------------------------------------------------------------
# Terminal output capture/export
# ---------------------------------------------------------------------------

@app.get("/api/agents/{agent_id}/scrollback")
async def get_scrollback(agent_id: str):
    """Download the current scrollback buffer as plain text."""
    agents = load_agents()
    if agent_id not in agents:
        raise HTTPException(status_code=404, detail="Agent not found")
    handle = running_processes.get(agent_id)
    if handle is None:
        return Response(content=b"", media_type="text/plain")
    content = handle.get_raw_scrollback()
    name = agents[agent_id].get("name", agent_id).replace(" ", "_")
    return Response(
        content=content,
        media_type="text/plain",
        headers={"Content-Disposition": f'attachment; filename="{name}_output.txt"'},
    )


# ---------------------------------------------------------------------------
# Bulk operations
# ---------------------------------------------------------------------------

@app.post("/api/bulk/restart")
async def bulk_restart():
    """Restart all running agents."""
    agents = load_agents()
    restarted = []
    for agent_id in list(running_processes):
        if agent_id in agents:
            await kill_process(agent_id)
            if agent_id not in agent_metrics:
                agent_metrics[agent_id] = {"restart_count": 0, "total_uptime": 0.0, "last_started": 0}
            agent_metrics[agent_id]["restart_count"] += 1
            restarted.append(agent_id)
    return {"restarted": restarted}


@app.post("/api/bulk/stop")
async def bulk_stop():
    """Stop all running agents."""
    stopped = []
    for agent_id in list(running_processes):
        await kill_process(agent_id)
        stopped.append(agent_id)
    return {"stopped": stopped}


@app.post("/api/bulk/start")
async def bulk_start():
    """Start all agents that are not running."""
    agents = load_agents()
    started = []
    for agent_id, agent in agents.items():
        if agent_id not in running_processes:
            try:
                await spawn_process(agent_id, agent)
                started.append(agent_id)
            except Exception:
                pass
    return {"started": started}


# ---------------------------------------------------------------------------
# Broadcast — send same input to multiple agents
# ---------------------------------------------------------------------------

@app.post("/api/broadcast")
async def broadcast_input(payload: BroadcastPayload):
    """Send the same input string to multiple agent PTYs."""
    sent_to = []
    for agent_id in payload.agent_ids:
        handle = running_processes.get(agent_id)
        if handle and handle.alive:
            try:
                os.write(handle.master_fd, payload.input.encode("utf-8"))
                sent_to.append(agent_id)
            except OSError:
                pass
    return {"sent_to": sent_to}


# ---------------------------------------------------------------------------
# Templates (presets)
# ---------------------------------------------------------------------------

@app.get("/api/templates")
async def get_templates():
    return list(load_templates().values())


@app.post("/api/templates")
async def create_template(tmpl: TemplateCreate):
    templates = load_templates()
    tmpl_id = str(uuid.uuid4())
    data = {"id": tmpl_id, "name": tmpl.name, "directory": tmpl.directory,
            "command": tmpl.command, "env": tmpl.env, "tags": tmpl.tags or []}
    templates[tmpl_id] = data
    save_templates(templates)
    return data


@app.delete("/api/templates/{template_id}")
async def delete_template(template_id: str):
    templates = load_templates()
    if template_id not in templates:
        raise HTTPException(status_code=404, detail="Template not found")
    del templates[template_id]
    save_templates(templates)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Agent import/export (backup/restore)
# ---------------------------------------------------------------------------

@app.get("/api/export")
async def export_agents():
    """Export all agent configs as JSON for backup."""
    agents = load_agents()
    return Response(
        content=json.dumps(list(agents.values()), indent=2),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="agents_backup.json"'},
    )


@app.post("/api/import")
async def import_agents(agent_list: List[dict]):
    """Import agents from a backup. Skips agents with duplicate names."""
    agents = load_agents()
    existing_names = {a["name"] for a in agents.values()}
    imported = []
    for a in agent_list:
        name = a.get("name", "")
        if name in existing_names:
            continue
        agent_id = str(uuid.uuid4())
        new_agent = {
            "id": agent_id,
            "name": name,
            "directory": a.get("directory", "/tmp"),
            "command": a.get("command", "bash"),
            "env": a.get("env"),
            "order": a.get("order", 0),
            "tags": a.get("tags", []),
            "auto_start": a.get("auto_start", False),
            "pinned": a.get("pinned", False),
        }
        agents[agent_id] = new_agent
        existing_names.add(name)
        imported.append(agent_id)
    save_agents(agents)
    return {"imported": imported, "count": len(imported)}


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------

@app.get("/api/tags")
async def get_tags():
    """Return all unique tags used across agents."""
    agents = load_agents()
    tags = set()
    for a in agents.values():
        for t in a.get("tags", []):
            tags.add(t)
    return sorted(tags)


# ---------------------------------------------------------------------------
# WebSocket terminal
# ---------------------------------------------------------------------------

@app.websocket("/ws/{agent_id}")
async def websocket_endpoint(websocket: WebSocket, agent_id: str):
    await websocket.accept()
    agents = load_agents()
    if agent_id not in agents:
        await websocket.send_json({"type": "status", "status": "error", "message": "Agent not found"})
        await websocket.close()
        return

    agent = agents[agent_id]

    handle = running_processes.get(agent_id)
    if handle and handle.alive:
        handle.websockets.append(websocket)
        await websocket.send_json({"type": "status", "status": "connected", "reconnect": True})
        clean = handle.get_clean_scrollback()
        if clean:
            try:
                await websocket.send_bytes(clean)
            except Exception:
                pass
    else:
        try:
            handle = await spawn_process(agent_id, agent)
            handle.websockets.append(websocket)
            await websocket.send_json({"type": "status", "status": "connected", "reconnect": False})
        except Exception as e:
            await websocket.send_json({"type": "status", "status": "error", "message": str(e)})
            await websocket.close()
            return

    try:
        while True:
            msg = await websocket.receive()
            if msg["type"] == "websocket.receive":
                if "text" in msg:
                    text = msg["text"]
                    if text.startswith('{"type":"resize"'):
                        try:
                            payload = json.loads(text)
                            if payload.get("type") == "resize":
                                cols = int(payload["cols"])
                                rows = int(payload["rows"])
                                winsize = struct.pack("HHHH", rows, cols, 0, 0)
                                fcntl.ioctl(handle.master_fd, termios.TIOCSWINSZ, winsize)
                        except (json.JSONDecodeError, KeyError, OSError):
                            pass
                        continue
                    os.write(handle.master_fd, text.encode("utf-8"))
                elif "bytes" in msg:
                    os.write(handle.master_fd, msg["bytes"])
            elif msg["type"] == "websocket.disconnect":
                break
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        if websocket in handle.websockets:
            handle.websockets.remove(websocket)
        try:
            await websocket.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Health & Launchd Status
# ---------------------------------------------------------------------------

@app.get("/api/health")
async def health_check():
    return {"status": "ok"}


@app.get("/api/agents/{agent_id}/launchd")
async def agent_launchd_status(agent_id: str):
    agents = load_agents()
    if agent_id not in agents:
        raise HTTPException(status_code=404, detail="Agent not found")
    agent = agents[agent_id]
    plist_path = _get_plist_path(agent_id)
    plist_exists = os.path.exists(plist_path)
    loaded = False
    if plist_exists:
        try:
            result = subprocess.run(
                ["launchctl", "list", f"com.legacyai.tcc.{agent_id}"],
                capture_output=True,
            )
            loaded = result.returncode == 0
        except Exception:
            pass
    return {
        "agent_id": agent_id,
        "launchd_type": agent.get("launchd_type", "none"),
        "plist_exists": plist_exists,
        "loaded": loaded,
    }


# ---------------------------------------------------------------------------
# Frontend
# ---------------------------------------------------------------------------

@app.get("/")
async def serve_index():
    return FileResponse("index.html")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=3000)
