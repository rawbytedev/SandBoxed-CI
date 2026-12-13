# SandBoxed-CI

**Autonomous CI debugging in a disposable sandbox.**

SandBoxed-CI takes a Git repository, a failing command, and an optional issue
report. It provisions an isolated sandbox, installs the project, reproduces the
failure, asks an LLM for a minimal source fix, applies it, re-runs the tests, and
opens a pull request — streaming every step to a live dashboard.

Built for the [Agent Stack 48 hackathon](https://lablab.build/ai-hackathons/agent-stack-48-ai-agents-hackathon).

> **Note for judges** — The dashboard is preloaded with
> [`rawbytedev/SandBoxed-CI-Test`](https://github.com/rawbytedev/SandBoxed-CI-Test)
> and its seeded `bug/*` branches, so you can start a run immediately. The
> bundled `GITHUB_TOKEN` was generated for that repository only, so cloning,
> pushing fix branches, opening pull requests, and commenting on issues work
> **only against that repo**. Other public repositories can still be cloned and
> reproduced, but publishing will fail unless you supply a token with access to
> them.

---

## Why

CI failures are slow to debug and often impossible to reproduce locally. Instead
of a developer manually rebuilding the environment, SandBoxed-CI automates the
whole loop:

1. **Reproduce** the failure in a clean, disposable sandbox.
2. **Diagnose** it with an LLM using focused repository context.
3. **Fix** it with ordinary shell commands inside that sandbox.
4. **Verify** the fix by re-running the same command.
5. **Publish** the result as a fix branch and pull request.

The run is observable end to end — no black-box agent.

## Features

- **Live dashboard** — sandbox provisioning, commands, output, diff, and
  verification stream over Server-Sent Events.
- **Branch-aware** — pick the base branch to fix, or leave it on auto and the
  repository's default branch (`main`, `master`, …) is detected and shown.
- **Issue picker** — load open GitHub issues and fill the report with one click;
  the resulting PR links back to the issue.
- **Automatic pull requests** — after a verified fix is pushed, a PR is opened
  against the selected base branch in the same repository.
- **Swappable sandbox provider** — a small `SandboxProvider` protocol with a real
  [Sandcovery](https://www.sandcovery.com) implementation and a mock provider for
  credit-free demos.
- **Three agent capabilities only** — clone a repo, run a shell command, and
  publish a branch. File inspection and editing use standard shell tooling inside
  the sandbox; there is no custom file-edit protocol.
- **Provider-agnostic LLM client** — minimal REST client with retries, automatic
  fallback to lighter models when the primary is rate-limited, and the default
  model defined in code.
- **Persistent history** — runs and their event streams are stored in SQLite and
  reloaded after a restart.
- **Run controls** — cancel a run from the dashboard, with an overall run timeout
  as a backstop.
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
   │               │
   │               ├──► RunStore (SQLite: runs + events)
   │               └──► GitHub API (branches, issues, pull requests)
   ▼
SandboxProvider (protocol)
   ├── SandcoveryProvider  → real sandbox VM over REST
   └── MockSandboxProvider → local simulation for demos
         │
         ▼
clone ─► install deps ─► reproduce ─► analyze ─► fix ─► verify ─► publish PR
```

Each run executes the following pipeline:

| Step | What happens |
| --- | --- |
| `provision` | Create a sandbox through the configured provider. |
| `setup` | Install `git` if missing; report tool versions. |
| `clone` | Clone the selected base branch (token-authenticated for GitHub when configured). |
| `deps` | Install dependencies heuristically (`requirements.txt`, `pyproject.toml`, or `package.json`). |
| `reproduce` | Run the reproduction command. If it passes, the run succeeds with nothing to fix. |
| `analyze` | Collect focused source/test context from the sandbox. |
| `fix` | Ask the LLM for a minimal fix expressed as shell commands; apply them. |
| `verify` | Re-run the command and confirm the failure is gone. |
| `publish` | Commit the diff, push `sandboxed-fix/<base>-<run>` and open a PR against the base branch. |
| `cleanup` | Destroy the sandbox. |

The default reproduction command is `python3 -m pytest -q`, which works without
requiring the `pytest` executable to be on `PATH`.

## Project layout

```text
app/
  main.py                # FastAPI app, API routes, auth/rate limiting, static dashboard
  config.py              # Environment settings (pydantic-settings)
  github_api.py          # Repository/branch/issue discovery, PRs, issue comments
  agent/
    events.py            # RunEvent + EventBus (SSE pub/sub, bounded history)
    llm.py               # LLM REST client, default model, fallback chain
    service.py           # RunManager + execution/fix/verify/publish loop
    store.py             # SQLite persistence for runs and events
  sandbox/
    base.py              # SandboxProvider protocol + result models
    sandcovery.py        # Sandcovery REST implementation
    mock.py              # Local mock provider (demo mode)
    factory.py           # Provider selection
  static/
    index.html           # Dashboard
    styles.css
    app.js               # UI logic + SSE client
deploy/
  sandboxed-ci.service   # Example systemd unit
run.sh                   # Convenience launcher (uses .venv)
tests/
  test_units.py          # Unit + mock-provider integration tests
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
Pushing branches and opening pull requests requires `GITHUB_TOKEN` with
`contents: write` and `pull_requests: write` (add `issues: write` to comment on
the source issue). Without `SANDCOVERY_API_KEY` (or with `DEMO_MODE=true`) the
app uses the mock sandbox, so you can try the full flow without external calls.

### 3. Run

```bash
./run.sh
```

or explicitly:

```bash
python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open **http://localhost:8000**.

> Use the virtualenv's Python. A system `uvicorn` may point at a different
> interpreter and fail to import the app's dependencies.

To run it as a service, copy `deploy/sandboxed-ci.service` to
`/etc/systemd/system/`, adjust the user and paths, then:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now sandboxed-ci
```

### 4. Start a run

The repository field is already filled with the demo repository above. Pick a
seeded `bug/*` base branch (or press **Load demo scenario**), then start the run
and watch the timeline. The base branch field autocompletes from the repository;
leave it empty to use the detected default. The issue picker loads open GitHub
issues and fills in the report text.

Via the API:

```bash
curl -X POST http://localhost:8000/api/runs \
  -H 'Content-Type: application/json' \
  -d '{
    "repo_url": "https://github.com/owner/repo.git",
    "issue_text": "first_n([1,2,3,4], 2) returns [1,2,3]; python3 -m pytest -q fails.",
    "command": "python3 -m pytest -q",
    "base_branch": "bug/off-by-one",
    "issue_number": 2,
    "issue_title": "Bug: first_n returns one item too many"
  }'
```

A successful run pushes `sandboxed-fix/<base>-<run_id>` and opens a pull request
against `<base>`. The PR URL, fix branch, and base branch are shown in the
dashboard and returned by `GET /api/runs/{id}`.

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
| `GITHUB_TOKEN` | For push/PR | — | Clone/push/PR token (`contents: write`, `pull_requests: write`, optional `issues: write`). The bundled token is scoped to the demo repo. |
| `DEFAULT_REPO_URL` | No | `https://github.com/rawbytedev/SandBoxed-CI-Test.git` | Preloaded repository and fallback for `POST /api/runs` when `repo_url` is omitted. |
| `APP_HOST` | No | `0.0.0.0` | Bind host. |
| `APP_PORT` | No | `8000` | Bind port. |
| `DEMO_MODE` | No | `false` | Force the mock sandbox. |
| `STATE_DB_PATH` | No | `data/runs.db` | SQLite file for run/event persistence. |
| `RUN_TIMEOUT_SECONDS` | No | `900` | Overall run timeout; `0` disables it. |
| `API_TOKEN` | No | — | When set, `/api` calls require `X-API-Token` or a Bearer token. |
| `RATE_LIMIT_PER_MINUTE` | No | `5` | Per-IP limit for run creation (0 disables). |

Never commit `.env`. It is gitignored, and secrets are redacted from command
output, events, run results, and logs.

## API

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/health`, `/api/health` | Health and non-secret config summary. |
| `GET` | `/api/config` | Provider/model flags and limits. |
| `GET` | `/api/repos/info?repo_url=…` | Default branch, branches, and open GitHub issues. |
| `POST` | `/api/sandbox/test` | Create → exec → destroy smoke test. |
| `POST` | `/api/runs` | Start a run (repo, issue, command, base branch, issue link). `repo_url` defaults to `DEFAULT_REPO_URL`. |
| `POST` | `/api/runs/{id}/cancel` | Request cancellation of a queued/running run. |
| `GET` | `/api/runs` | List runs (newest first). |
| `GET` | `/api/runs/{id}` | Run details, result, and event history. |
| `GET` | `/api/runs/{id}/events` | SSE stream of live events. |

`repo_url` may be omitted to run against `DEFAULT_REPO_URL` (the preloaded demo
repository). In the example above, `base_branch` is a seeded bug branch, which
is why the run reproduces a failure.

A `POST /api/runs` response looks like:

```json
{ "run_id": "run_daea130225", "status": "queued", "base_branch": "bug/off-by-one" }
```

A completed run result includes the reproduction status, the chosen model, the
LLM's analysis and commands, verification output, the published branch, and the
PR URL when publishing succeeds.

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

The suite includes an end-to-end run against the mock provider with a stubbed
LLM, so it needs no network access or API credits.

For a manual check without credits:

```bash
DEMO_MODE=true python3 -m uvicorn app.main:app --port 8010
```

## Reliability and guardrails

- **Persistence** — runs and events are written to SQLite and reloaded on
  startup; runs interrupted by a restart are marked failed.
- **Timeout and cancellation** — each run has an overall timeout, and
  `POST /api/runs/{id}/cancel` (or the dashboard button) stops it cleanly.
- **Provider setup failures** are caught and mark the run `failed` instead of
  leaving it stuck in `running`.
- **Background tasks** are strongly referenced and log unexpected exceptions.
- **LLM retries** handle transient `5xx` responses and empty outputs; `404`/`429`
  move to the next model in `FALLBACK_MODELS`.
- **Bounded memory** — event history and the run registry are capped.
- **Secret redaction** is applied to commands, output, errors, and results.
- **Repo URL and branch validation** reject unsafe values before they reach a
  shell.
- **Optional auth and rate limiting** protect the API when exposed.
- **Sandbox cleanup** runs after success, failure, and cancellation of the run
  body.
- **SSE streams close** on `stream_end`, so finished runs do not reconnect
  forever.

## Limitations

- The fix loop is single-shot per run (no multi-iteration repair loop).
- Repository context is collected heuristically (no full project index).
- Repository discovery and pull requests use the GitHub REST API; other Git
  hosts can be cloned but do not get issue/PR automation.
- LLM free-tier quotas can be tight; the fallback chain mitigates this but does
  not remove it.
- SQLite stores local history only; it is not a multi-node job queue.

## Roadmap

- Multi-iteration repair with targeted test selection.
- Safer command policy and sandbox egress restrictions.
- Support for GitLab/Bitbucket merge requests.

## License

MIT — see [LICENSE](LICENSE).
