# terminal-control-center — FLOYD.md
**Version:** 1.0.0
**Initialized:** 2026-04-09
**Governance:** .supercache/ v1.0.0

---

## Agent Contract

You are working on **terminal-control-center**, a Legacy AI project.

### Before You Start
1. Read this file completely.
2. Read `.supercache/READONLY` — you MUST NOT write to .supercache/.
3. Check `SSOT/README.md` for current project state.
4. Check `Issues/README.md` for open issues.

### Governance Location
```
.supercache/ → /Volumes/SanDisk1Tb/.supercache
```

This directory contains global templates, contracts, manifests, and routing config. It is **READ-ONLY**. Do not create, modify, or delete any file there.

### Where You Write
- `SSOT/` — project status, decisions, findings
- `Issues/` — bugs, blockers, tasks
- `.floyd/` — agent working state, session logs, runtime cache
- Project source files — your actual work

### Execution Contract
Before claiming any task complete, provide:
1. Exact action taken
2. Direct evidence (file/line/command/output)
3. Verification result
4. Status only after proof

See `.supercache/contracts/execution-contract.md` for full details.

### Model Routing
See `.supercache/manifests/model-routing.yaml` for which LLM to use for which task type.

### Available Services
See `.supercache/manifests/resource-manifest.yaml` for all available infrastructure.

---

## Project-Specific Context

<!-- Add project-specific information below this line -->
<!-- This section is the ONLY part of FLOYD.md that should be customized per project -->

**Purpose:** Web-based multi-terminal manager for running, monitoring, and controlling multiple agent processes from a single browser tab.

**Tech Stack:** Python 3.14 / FastAPI / uvicorn / Pydantic / vanilla JS / xterm.js / WebSocket PTY

**Key Files:**
- `server.py` — FastAPI backend, 1007 lines, PTY management, launchd integration, WebSocket terminals
- `index.html` — Zero-build frontend, xterm.js grid/tab layouts, command palette, drag-and-drop
- `agents.json` — Persisted agent configurations
- `Makefile` — venv, run, dev targets

**Port:** 9527 (claimed in `/Volumes/SanDisk1Tb/SSOT/port-registry.json`)

**Current Phase:** Operational — port migrated from 3000 to 9527, venv created, launchd plist deployed

---

## Mandatory execution contract
For EACH requested item:
1) Show exact action taken
2) Show direct evidence (file/line/command/output)
3) Show verification result
4) Mark status only after proof

## Forbidden behaviors
- Declaring "done" without evidence
- Collapsing multiple requested items into one vague summary
- Skipping failed steps without explicit blocker report

## Required output structure
A) Requested items checklist
B) Per-item evidence ledger
C) Verification receipts
D) Completeness matrix (item -> done/blocked -> evidence)

## Hard gate
If any requested item has no evidence row, final status MUST be INCOMPLETE.
