# SandBoxed-CI

**SandBoxed-CI** is an autonomous CI debugging agent for the [Agent Stack 48 hackathon](https://lablab.build/ai-hackathons/agent-stack-48-ai-agents-hackathon).

It takes a repository + a reproduction command (and optional bug report), spins up an isolated **Sandcovery** sandbox, clones the repo, installs dependencies, runs the reproduction command, and (when an LLM API key is configured) asks the LLM for a minimal fix, applies it in the sandbox, and re-runs tests. Progress is streamed live to a web UI.

## What works now (MVP)

- **FastAPI backend** with a run manager and per-run event stream (SSE)
- **Provider-agnostic sandbox interface** (`app/sandbox/base.py`) with:
  - `SandcoveryProvider` (real Sandcovery REST API)
  - `MockSandboxProvider` (local/demo mode, no external calls)
- **Live dashboard UI** to start runs and watch sandbox logs/commands in real time
- **Sandbox connectivity test** endpoint/button (create → exec → destroy)
- **Core agent flow**: provision sandbox → install git if needed → clone repo → detect/install deps → run reproduction command → collect context → LLM-proposed fix commands → re-run tests → cleanup

## Architecture

```text
Browser UI (static)  --POST /api/runs-->  FastAPI RunManager
       ^                                         |
       |  SSE /api/runs/{id}/events              | background task
       +-----------------------------------------+
                                                 |
                                                 v
                                      SandboxProvider (abstract)
                                         /               \
                          SandcoveryProvider (REST)     MockSandboxProvider
                                         |
                                         v
                                 Sandcovery sandbox VM
                            (git clone / install / test / patch)
```

## Project layout

```text
app/
  main.py                # FastAPI app + API routes + static UI serving
  config.py              # env settings (pydantic-settings)
  agent/
    events.py            # RunEvent + EventBus (SSE pub/sub)
    llm.py               # LLM REST client + DEFAULT_MODEL
    service.py           # RunManager + agent execution/fix loop
  sandbox/
    base.py              # SandboxProvider protocol + result models
    sandcovery.py        # Sandcovery REST implementation
    mock.py              # Local mock provider
    factory.py           # Provider selection
  static/
    index.html           # Dashboard UI
    styles.css           # Styling
    app.js               # UI logic + SSE client
```

## Setup

### 1) Python env

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

> Note: this project uses `pydantic-settings` (declared in `requirements.txt`). Install deps inside the venv before running the app.

### 2) Configure environment

```bash
cp .env.example .env
# edit .env with your keys
```

Required for real sandbox runs:

- `SANDCOVERY_API_KEY` (from https://www.sandcovery.com)

Optional / required for the fix loop:

- `API_KEY` — LLM API key used by the fix loop (provider-agnostic name)
- `MODEL` — *optional* override. The default model (`DEFAULT_MODEL`) is defined
  directly in `app/agent/llm.py`, so you normally do not set this.
- `GITHUB_TOKEN` — push the fix branch / open a PR (needs contents: write)

If no `SANDCOVERY_API_KEY` is set, the app falls back to **demo mode** (mock sandbox) so the UI/flow can be developed without consuming credits.

### 3) Run the app

Use the **venv** Python/uvicorn (recommended):

```bash
source .venv/bin/activate
python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
# or
.venv/bin/uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Open http://localhost:8000

### 4) Tests

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q tests
```

## Why `uvicorn ...` may fail but `python -m uvicorn ...` works

If `uvicorn` resolves to a system binary (e.g. `/usr/bin/uvicorn`), that script may use the system Python and ignore your venv/user site packages (on this machine it is shebanged as `#!/usr/bin/python3 -sP`). The app's dependencies (`fastapi`, `pydantic-settings`, etc.) are installed in `.venv`, so the system uvicorn cannot import them.

`python -m uvicorn ...` works when `python` is the venv interpreter (after `source .venv/bin/activate`) because module resolution uses that interpreter's environment. To be explicit, run `.venv/bin/python -m uvicorn ...` or `.venv/bin/uvicorn ...`.

## Sandcovery notes (from live API test)

Validated against Sandcovery API (Dec 2026):

- `POST /api/v1/sandboxes` creates a sandbox (example: `sandcovery/2x4:cheapest`, EC2-backed)
- `POST /api/v1/sandboxes/{id}/exec` runs shell commands and returns `exit_code/stdout/stderr`
- `DELETE /api/v1/sandboxes/{id}` destroys the sandbox
- The tested Amazon Linux sandbox had `python3`, `curl`, `tar` preinstalled but **not** `git`
  - the agent bootstraps git with `yum install -y git` when missing

## API

- `GET /api/health` — health/config summary
- `GET /api/config` — non-secret config flags
- `POST /api/sandbox/test` — create+exec+destroy smoke test
- `POST /api/runs` — start a run (`repo_url`, `issue_text`, `command`)
- `GET /api/runs` — list runs
- `GET /api/runs/{id}` — run details + event history
- `GET /api/runs/{id}/events` — SSE live event stream

## Next milestones

1. **Harden LLM fix loop**: better file targeting, multi-iteration retries, safer command guardrails
2. **GitHub PR creation**: branch, commit, push, open PR with root-cause summary
3. **Better repo understanding**: targeted file reads/diffs via shell commands (no custom file-edit tool reinvented)
4. **Demo hardening**: curated failing-repo scenario + recorded fallback demo
