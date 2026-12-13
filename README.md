# SandBoxed-CI

**Autonomous CI debugging in a disposable sandbox.**

SandBoxed-CI takes a Git repository, a failing command, and an optional issue
report. It provisions an isolated sandbox, installs the project, reproduces the
failure, asks an LLM for a minimal source fix, applies it, re-runs the tests, and
pushes a fix branch — streaming every step to a live dashboard.

Built for the [Agent Stack 48 hackathon](https://lablab.build/ai-hackathons/agent-stack-48-ai-agents-hackathon).

---

## Why

CI failures are slow to debug and often impossible to reproduce locally. Instead
of a developer manually rebuilding the environment, SandBoxed-CI automates the
whole loop:

1. **Reproduce** the failure in a clean, disposable sandbox.
2. **Diagnose** it with an LLM using focused repository context.
3. **Fix** it with ordinary shell commands inside that sandbox.
4. **Verify** the fix by re-running the same command.
5. **Publish** the result as a fix branch for review.

The run is observable end to end — no black-box agent.

## Features

- **Live dashboard** — sandbox provisioning, commands, output, diff, and
  verification stream over Server-Sent Events.
- **Swappable sandbox provider** — a small `SandboxProvider` protocol with a real
  [Sandcovery](https://www.sandcovery.com) implementation and a mock provider for
  credit-free demos.
- **Three agent capabilities only** — clone a repo, run a shell command, and
  publish a branch. File inspection and editing use standard shell tooling inside
  the sandbox; there is no custom file-edit protocol.
- **Provider-agnostic LLM client** — minimal REST client with retries, automatic
  fallback to lighter models when the primary is rate-limited, and the default
  model defined in code.
- **Safe defaults** — secrets stay in `.env`, are redacted from all output, and
  sandboxes are destroyed when a run finishes.
- **Zero external services for demos** — `DEMO_MODE=true` runs the full flow
  against an in-process mock sandbox.

## How it works

```text
Browser (static dashboard)
   │  POST /api/runs                         SSE /api/runs/{id}/events
   ▼                                                ▲
FastAPI  ──►  RunManager  ──►  background run task ─┘
                   │
                   ▼
          SandboxProvider (protocol)
             ├── SandcoveryProvider  → real sandbox VM over REST
             └── MockSandboxProvider → local simulation for demos
                   │
                   ▼
          clone ─► install deps ─► reproduce ─► analyze ─► fix ─► verify ─► publish
```

Each run executes the following pipeline:

| Step | What happens |
| --- | --- |
| `provision` | Create a sandbox through the configured provider. |
| `setup` | Install `git` if missing; report tool versions. |
| `clone` | Clone the repository (token-authenticated for GitHub when configured). |
| `deps` | Install dependencies heuristically (`requirements.txt`, `pyproject.toml`, or `package.json`). |
| `reproduce` | Run the reproduction command. If it passes, the run succeeds with nothing to fix. |
| `analyze` | Collect focused source/test context from the sandbox. |
| `fix` | Ask the LLM for a minimal fix expressed as shell commands; apply them. |
| `verify` | Re-run the command and confirm the failure is gone. |
| `publish` | Commit the diff and push a `sandboxed-ci/…` branch (best effort). |
| `cleanup` | Destroy the sandbox. |

The default reproduction command is `python3 -m pytest -q`, which works without
requiring the `pytest` executable to be on `PATH`.

## Project layout

```text
app/
  main.py                # FastAPI app, API routes, static dashboard
  config.py              # Environment settings (pydantic-settings)
  agent/
    events.py            # RunEvent + EventBus (SSE pub/sub, bounded history)
    llm.py               # LLM REST client, default model, fallback chain
    service.py           # RunManager + execution/fix/verify/publish loop
  sandbox/
    base.py              # SandboxProvider protocol + result models
    sandcovery.py        # Sandcovery REST implementation
    mock.py              # Local mock provider (demo mode)
    factory.py           # Provider selection
  static/
    index.html           # Dashboard
    styles.css
    app.js               # UI logic + SSE client
tests/
  test_units.py          # Unit tests for run lifecycle/config/LLM helpers
```

## Quick start

### 1. Install

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure

```bash
cp .env.example .env
# Edit .env and add your keys.
```

Real sandbox runs require `SANDCOVERY_API_KEY`. The fix loop requires `API_KEY`.
Without `SANDCOVERY_API_KEY` (or with `DEMO_MODE=true`) the app uses the mock
sandbox, so you can try the full flow without external calls.

### 3. Run

```bash
python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open **http://localhost:8000**.

> Use the virtualenv's Python. A system `uvicorn` may point at a different
> interpreter and fail to import the app's dependencies.

### 4. Start a run

Fill in the repository URL, the issue/reproduction notes, and the command (the
default is `python3 -m pytest -q`), then watch the timeline.

Via the API:

```bash
curl -X POST http://localhost:8000/api/runs \
  -H 'Content-Type: application/json' \
  -d '{
    "repo_url": "https://github.com/owner/repo.git",
    "issue_text": "add() subtracts instead of adding; python3 -m pytest -q fails.",
    "command": "python3 -m pytest -q"
  }'
```

## Configuration

All settings are read from `.env` (and the process environment). See
`.env.example` for a template.

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `SANDCOVERY_API_KEY` | For real runs | — | Sandcovery API key. Missing key → mock sandbox. |
| `SANDCOVERY_BASE_URL` | No | `https://www.sandcovery.com/api/v1` | Sandcovery API base URL. |
| `SANDCOVERY_SLUG` | No | `sandcovery/2x4:cheapest` | Sandbox image/profile. |
| `SANDCOVERY_TTL_SECONDS` | No | `600` | Sandbox time-to-live. |
| `SANDBOX_PROVIDER` | No | `sandcovery` | `sandcovery` or `mock`. |
| `API_KEY` | For the fix loop | — | LLM API key. |
| `MODEL` | No | client default | Optional model override. The default is `DEFAULT_MODEL` in `app/agent/llm.py`. |
| `GITHUB_TOKEN` | For push | — | Used for cloning and pushing fix branches (needs `contents: write`). |
| `APP_HOST` | No | `0.0.0.0` | Bind host. |
| `APP_PORT` | No | `8000` | Bind port. |
| `DEMO_MODE` | No | `false` | Force the mock sandbox. |

Never commit `.env`. It is gitignored, and secrets are redacted from command
output, events, run results, and logs.

## API

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/health`, `/api/health` | Health and non-secret config summary. |
| `GET` | `/api/config` | Provider/model flags. |
| `POST` | `/api/sandbox/test` | Create → exec → destroy smoke test. |
| `POST` | `/api/runs` | Start a run (`repo_url`, `issue_text`, `command`). |
| `GET` | `/api/runs` | List runs. |
| `GET` | `/api/runs/{id}` | Run details, result, and event history. |
| `GET` | `/api/runs/{id}/events` | SSE stream of live events. |

A `POST /api/runs` response looks like:

```json
{ "run_id": "run_439272794d", "status": "queued" }
```

A completed run result includes the reproduction status, the chosen model, the
LLM's analysis and commands, verification output, and the published branch (when
push succeeds).

## Sandbox providers

Agent code depends only on the protocol in `app/sandbox/base.py`:

```python
class SandboxProvider(Protocol):
    async def create(self, *, ttl_seconds: int | None = None) -> SandboxInfo: ...
    async def exec(self, sandbox_id: str, command: str, *, timeout_seconds: int | None = None) -> ExecResult: ...
    async def destroy(self, sandbox_id: str) -> None: ...
    async def get(self, sandbox_id: str) -> SandboxInfo: ...
```

To add a provider (Docker, Firecracker, another cloud sandbox):

1. Implement `SandboxProvider` in `app/sandbox/`.
2. Return `SandboxInfo` / `ExecResult` from `app/sandbox/base.py`.
3. Register it in `app/sandbox/factory.py`.

No agent logic changes are required.

## Testing

```bash
pip install -r requirements-dev.txt
python3 -m pytest -q tests
```

For an end-to-end check without credits:

```bash
DEMO_MODE=true python3 -m uvicorn app.main:app --port 8010
```

## Reliability and guardrails

- **Provider setup failures** are caught and mark the run `failed` instead of
  leaving it stuck in `running`.
- **Background tasks** are strongly referenced and log unexpected exceptions.
- **LLM retries** handle transient `5xx` responses and empty outputs; `404`/`429`
  move to the next model in `FALLBACK_MODELS`.
- **Bounded memory** — event history and the run registry are capped.
- **Secret redaction** is applied to commands, output, errors, and results.
- **Repo URL validation** accepts only HTTP(S), SSH, `git://`, and `git@` forms.
- **Sandbox cleanup** runs after success, failure, and cancellation of the run
  body.
- **SSE streams close** on `stream_end`, so finished runs do not reconnect
  forever.

## Limitations

- Runs are kept in memory; restarting the server clears history.
- A successful fix pushes a branch but does not open a pull request yet.
- The fix loop is single-shot per run (no multi-iteration repair loop).
- Repository context is collected heuristically (no full project index).
- There is no authentication or rate limiting on the API — bind to localhost or
  put it behind an authenticated proxy before exposing it.
- The API has no overall run timeout or cancel endpoint yet.
- LLM free-tier quotas can be tight; the fallback chain mitigates this but does
  not remove it.

## Roadmap

- Automatic pull request creation with a root-cause summary and issue link.
- Persistent run history (SQLite) and resumable runs.
- Cancel/overall timeout controls.
- Safer command policy and sandbox egress restrictions.
- Multi-iteration repair with targeted test selection.

## License

This project was built for the Agent Stack 48 hackathon. Add a license before
redistributing.
