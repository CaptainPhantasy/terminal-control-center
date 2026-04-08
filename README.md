# Terminal Control Center

A web-based multi-terminal manager for running, monitoring, and controlling
multiple processes from a single browser tab. Built with a Python FastAPI
backend and a zero-build vanilla JavaScript frontend using xterm.js.

## Features

- **Multi-terminal grid** — run multiple processes side-by-side with auto, 1×1, 2×1, 3×1, and 2×2 layouts
- **Tab view** — switch between terminals in a tabbed interface
- **WebSocket PTY** — full interactive terminal sessions over WebSocket with xterm.js
- **Scrollback & search** — 10 000-line scrollback buffer with in-terminal search (Ctrl+F)
- **Broadcast mode** — type once, send input to all terminals simultaneously
- **Agent persistence** — agent configs saved to `agents.json`; processes survive page reloads
- **Auto-start** — mark agents to launch automatically when the server starts
- **Pinned agents** — pin important agents to the top of the list
- **Tag filtering** — organize agents with tags and filter the sidebar
- **Bulk operations** — multi-select agents for batch restart or delete
- **Drag-and-drop reorder** — rearrange terminal panels by dragging headers
- **Import / Export** — backup and restore agent configurations as JSON
- **Quick presets** — one-click creation of bash, python3, node, zsh, or htop sessions
- **Command palette** — VS Code-style command palette (Ctrl+K)
- **macOS launchd integration** — schedule agents as timers, folder hooks, or keep-alive daemons
- **Light & dark themes** — toggle with the theme button in the sidebar
- **Font size control** — per-terminal font size adjustment (A+ / A− buttons)
- **Scrollback export** — download terminal output as plain text
- **Context menu** — right-click terminals for copy, paste, clear, search, fullscreen
- **WebGL rendering** — hardware-accelerated terminal rendering when available

## Prerequisites

- Python 3.10+
- pip

## Installation

```bash
git clone <repo-url> terminal-control-center
cd terminal-control-center
pip install -r requirements.txt
```

## Usage

```bash
# Start the server (default: http://localhost:3000)
python server.py

# Or use the Makefile
make run
```

Open `http://localhost:3000` in your browser.

## Keyboard Shortcuts

| Shortcut | Action |
|----------|--------|
| `Ctrl+K` | Open command palette |
| `Ctrl+N` | Focus the "Add Agent" form |
| `Ctrl+B` | Toggle sidebar |
| `Ctrl+F` | Search in focused terminal |
| `Ctrl+1`–`9` | Focus terminal by position |
| `Escape` | Exit fullscreen / close palette / close search |

## Architecture

```
┌─────────────────────────────────────────────────┐
│  Browser (index.html)                           │
│  ┌──────────┐ ┌──────────┐ ┌──────────┐        │
│  │ xterm.js │ │ xterm.js │ │ xterm.js │  ...    │
│  └────┬─────┘ └────┬─────┘ └────┬─────┘        │
│       │ WebSocket   │            │              │
└───────┼─────────────┼────────────┼──────────────┘
        │             │            │
┌───────┴─────────────┴────────────┴──────────────┐
│  FastAPI server (server.py)                     │
│  ┌────────────────────────────────────────────┐ │
│  │ /ws/{id}   — WebSocket ↔ PTY bridge       │ │
│  │ /api/*     — REST CRUD for agents         │ │
│  │ /          — serves index.html            │ │
│  └────────────────────────────────────────────┘ │
│  PTY processes (asyncio subprocess + pty)       │
│  agents.json (persistence)                      │
└─────────────────────────────────────────────────┘
```

- **Frontend:** Single `index.html` file — no build step, no npm, no bundler.
  Loads xterm.js and addons from CDN.
- **Backend:** Single `server.py` file — FastAPI with async PTY management.
  Each agent gets a pseudo-terminal; output is streamed to all connected
  WebSocket clients. Processes persist independently of browser connections.
- **Persistence:** Agent definitions stored in `agents.json` (gitignored).

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/agents` | List all agents with status |
| POST | `/api/agents` | Create a new agent |
| PUT | `/api/agents/{id}` | Update an agent |
| DELETE | `/api/agents/{id}` | Delete an agent and kill its process |
| POST | `/api/agents/{id}/restart` | Restart an agent |
| POST | `/api/agents/{id}/resize` | Resize terminal (cols, rows) |
| GET | `/api/agents/{id}/scrollback` | Download scrollback as text |
| GET | `/api/agents/{id}/status` | Get agent run status |
| GET | `/api/agents/{id}/launchd` | Get launchd plist status |
| POST | `/api/broadcast` | Send input to multiple agents |
| POST | `/api/bulk/start` | Start all stopped agents |
| POST | `/api/bulk/stop` | Stop all running agents |
| POST | `/api/bulk/restart` | Restart all running agents |
| GET | `/api/templates` | List templates |
| POST | `/api/templates` | Create a template |
| DELETE | `/api/templates/{id}` | Delete a template |
| GET | `/api/export` | Export agent configs as JSON |
| POST | `/api/import` | Import agent configs from JSON |
| GET | `/api/tags` | List all unique tags |
| GET | `/api/health` | Health check |
| WS | `/ws/{id}` | Terminal WebSocket connection |

## License

MIT
