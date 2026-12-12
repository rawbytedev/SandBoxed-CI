# SandBoxed-CI

**SandBoxed-CI** is an autonomous CI debugging agent for the [Agent Stack 48 hackathon](https://lablab.build/ai-hackathons/agent-stack-48-ai-agents-hackathon).

It takes a repository + a reproduction command (and optional bug report), spins up an isolated **Sandcovery** sandbox, clones the repo, installs dependencies, runs the reproduction command, and streams live progress to a web UI. The next milestone adds an LLM-driven patch/fix loop and automatic GitHub PR creation.

## What works now (MVP scaffold)

- **FastAPI backend** with a run manager and per-run event stream (SSE)
- **Provider-agnostic sandbox interface** (`app/sandbox/base.py`) with:
  - `SandcoveryProvider` (real Sandcovery REST API)
  - `MockSandboxProvider` (local/demo mode, no external calls)
- **Live dashboard UI** to start runs and watch sandbox logs/commands in real time
- **Sandbox connectivity test** endpoint/button (create → exec → destroy)
- **Core agent flow**: provision sandbox → install git if needed → clone repo → detect/install deps → run reproduction command → cleanup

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
                            (git clone / install / test)
```

## Project layout

```text
app/
  main.py                # FastAPI app + API routes + static UI serving
  config.py              # env settings
  agent/
    events.py            # RunEvent + EventBus (SSE pub/sub)
    service.py           # RunManager + agent execution flow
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

### 2) Configure environment

```bash
cp .env.example .env
# edit .env with your keys
```

Required for real sandbox runs:

- `SANDCOVERY_API_KEY` (from https://www.sandcovery.com)

Optional (for upcoming milestones):

- `GEMINI_API_KEY` (LLM patch generation)
- `GITHUB_TOKEN` (push branch / open PR)

If no `SANDCOVERY_API_KEY` is set, the app falls back to **demo mode** (mock sandbox) so the UI/flow can be developed without consuming credits.

### 3) Run the app

```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Open http://localhost:8000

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

1. **LLM fix loop**: feed failure logs + relevant files to Gemini, propose patch, apply in sandbox, re-run tests
2. **GitHub PR creation**: branch, commit, push, open PR with root-cause summary
3. **Better repo understanding**: file browsing/search tools (or `run_shell_command`-only strategy) for targeted patches
4. **Demo hardening**: curated failing-repo scenario + recorded fallback demo

## Hackathon track fit

- **Track:** Specialized AI Agents / Tools & Toolkits
- **Sponsor tech:** Sandcovery (ephemeral sandbox execution)
- **Value:** safe, reproducible, automated CI bug diagnosis with auditable command logs
