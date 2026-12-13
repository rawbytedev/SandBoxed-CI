(() => {
  const $ = (id) => document.getElementById(id);

  const providerPill = $('provider-pill');
  const testSandboxBtn = $('test-sandbox-btn');
  const runForm = $('run-form');
  const runBtn = $('run-btn');
  const demoBtn = $('demo-btn');
  const runsList = $('runs-list');
  const runsCount = $('runs-count');
  const timeline = $('timeline');
  const runTitle = $('run-title');
  const runSubtitle = $('run-subtitle');
  const runStatusBadge = $('run-status-badge');
  const metaRunId = $('meta-run-id');
  const metaSandbox = $('meta-sandbox');
  const metaRepo = $('meta-repo');

  let activeRunId = null;
  let eventSource = null;
  let knownRuns = [];
  // Events are replayed by SSE after the snapshot is rendered; track IDs so
  // each event is shown exactly once.
  const renderedEventIds = new Set();

  function escapeHtml(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#039;');
  }

  function fmtTime(ts) {
    if (!ts) return '';
    try {
      const d = new Date(ts);
      return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    } catch {
      return '';
    }
  }

  function setStatusBadge(status) {
    const s = (status || 'idle').toLowerCase();
    runStatusBadge.textContent = s;
    runStatusBadge.className = `status-badge status-${s}`;
  }

  function setProviderPill(state, text) {
    providerPill.className = `pill ${state}`;
    providerPill.querySelector('.pill-text').textContent = text;
  }

  async function loadConfig() {
    try {
      const res = await fetch('/api/config');
      const cfg = await res.json();
      const model = cfg.model ? ` · ${cfg.model}` : '';
      if (cfg.demo_mode) {
        setProviderPill('warn', `Demo mode (mock sandbox)${model}`);
      } else if (cfg.sandcovery_configured) {
        setProviderPill('ok', `Sandcovery ready${model}`);
      } else {
        setProviderPill('warn', 'No sandbox key configured');
      }
      if (!cfg.llm_configured) {
        setProviderPill('warn', 'No LLM API key configured');
      }
      return cfg;
    } catch (e) {
      setProviderPill('err', 'Backend not reachable');
      return null;
    }
  }

  function renderRuns() {
    runsCount.textContent = `${knownRuns.length} run${knownRuns.length === 1 ? '' : 's'}`;
    if (!knownRuns.length) {
      runsList.innerHTML = '<div class="empty-state small">No runs yet. Start one above.</div>';
      return;
    }
    runsList.innerHTML = knownRuns.slice().reverse().map((r) => {
      const active = r.id === activeRunId ? 'active' : '';
      const repo = r.repo_url || '—';
      const cmd = r.command || '';
      return `
        <div class="run-item ${active}" data-run-id="${escapeHtml(r.id)}">
          <div class="run-item-top">
            <span class="run-item-id">${escapeHtml(r.id)}</span>
            <span class="status-dot ${escapeHtml(r.status || 'queued')}">${escapeHtml(r.status || 'queued')}</span>
          </div>
          <div class="run-item-repo" title="${escapeHtml(repo)}">${escapeHtml(repo)}</div>
          <div class="run-item-meta mono" title="${escapeHtml(cmd)}">$ ${escapeHtml(cmd)}</div>
        </div>
      `;
    }).join('');

    runsList.querySelectorAll('.run-item').forEach((el) => {
      el.addEventListener('click', () => {
        const id = el.getAttribute('data-run-id');
        if (id) selectRun(id);
      });
    });
  }

  async function refreshRuns() {
    try {
      const res = await fetch('/api/runs');
      const data = await res.json();
      knownRuns = data.runs || [];
      renderRuns();
      // If active run exists, update its status badge from list.
      const active = knownRuns.find(r => r.id === activeRunId);
      if (active) setStatusBadge(active.status);
    } catch (e) {
      // ignore transient errors
    }
  }

  function clearTimeline() {
    renderedEventIds.clear();
    timeline.innerHTML = `
      <div class="timeline-empty">
        <div class="timeline-empty-icon">⌁</div>
        <p class="timeline-empty-title">Waiting for a run</p>
        <p class="timeline-empty-sub">Live agent steps and sandbox output will appear here.</p>
      </div>
    `;
  }

  function ensureTimelineReady() {
    const empty = timeline.querySelector('.timeline-empty');
    if (empty) timeline.innerHTML = '';
  }

  function appendEvent(evt) {
    // Dedupe: the initial snapshot and the SSE history replay overlap.
    if (evt.id) {
      if (renderedEventIds.has(evt.id)) return;
      renderedEventIds.add(evt.id);
    }
    ensureTimelineReady();
    // Skip noisy keepalive/connect duplicates if desired; keep connect.
    const level = (evt.level || 'info').toLowerCase();
    const type = (evt.type || 'log').toLowerCase();
    const step = evt.step || type || 'event';
    const msg = evt.message || '';
    const ts = fmtTime(evt.ts);

    const wrapper = document.createElement('div');
    wrapper.className = `event event-${level}`;
    wrapper.innerHTML = `
      <div class="event-meta">
        <span class="event-step">${escapeHtml(step)}</span>
        <span class="event-time">${escapeHtml(ts)}</span>
        ${evt.data && evt.data.exit_code !== undefined ? `<span class="event-time">exit ${escapeHtml(evt.data.exit_code)}</span>` : ''}
      </div>
      <pre class="event-message">${escapeHtml(msg)}</pre>
    `;
    timeline.appendChild(wrapper);
    timeline.scrollTop = timeline.scrollHeight;
  }

  function closeEventSource() {
    if (eventSource) {
      eventSource.close();
      eventSource = null;
    }
  }

  async function selectRun(runId) {
    activeRunId = runId;
    renderRuns();
    closeEventSource();
    clearTimeline();

    // Load snapshot first (includes history).
    try {
      const res = await fetch(`/api/runs/${encodeURIComponent(runId)}`);
      if (!res.ok) throw new Error('Run not found');
      const run = await res.json();
      runTitle.textContent = `Run ${run.id}`;
      const issueText = (run.issue_text || '').trim();
      runSubtitle.textContent = issueText || 'Reproduce and diagnose the reported issue in an isolated sandbox.';
      runSubtitle.classList.toggle('issue-text', Boolean(issueText));
      metaRunId.textContent = run.id;
      metaSandbox.textContent = run.sandbox_id || 'provisioning...';
      metaRepo.textContent = run.repo_url || '—';
      setStatusBadge(run.status);

      const events = run.events || [];
      if (events.length === 0) {
        ensureTimelineReady();
        appendEvent({ level: 'info', step: 'status', message: 'No events yet. Waiting for agent...', ts: new Date().toISOString() });
      } else {
        for (const e of events) appendEvent(e);
      }

      // If terminal, no need to open SSE.
      if (run.status === 'succeeded' || run.status === 'failed') {
        return;
      }
    } catch (e) {
      appendEvent({ level: 'error', step: 'error', message: `Failed to load run: ${e.message}`, ts: new Date().toISOString() });
      return;
    }

    // Subscribe for live updates.
    const source = new EventSource(`/api/runs/${encodeURIComponent(runId)}/events`);
    eventSource = source;
    source.onmessage = (e) => {
      if (eventSource !== source) return; // superseded by a newer run selection
      try {
        const evt = JSON.parse(e.data);
        appendEvent(evt);
        // Update meta/status opportunistically.
        if (evt.data && evt.data.sandbox_id) {
          metaSandbox.textContent = evt.data.sandbox_id;
        }
        if (evt.type === 'done') {
          refreshRuns();
          if (evt.data && evt.data.status) setStatusBadge(evt.data.status);
        }
        if (evt.type === 'stream_end') {
          // Terminal event: close explicitly. Otherwise EventSource
          // auto-reconnects and replays the finished run forever.
          refreshRuns();
          closeEventSource();
        }
      } catch (err) {
        // ignore parse errors (keepalives are comments, not messages)
      }
    };
    source.onerror = async () => {
      if (eventSource !== source) return;
      // Transient errors reconnect automatically; refresh status while waiting.
      await refreshRuns();
      if (eventSource !== source) return;
      // If the run already finished (e.g. the terminal event was missed),
      // stop the reconnect loop.
      const active = knownRuns.find((r) => r.id === activeRunId);
      if (active && (active.status === 'succeeded' || active.status === 'failed')) {
        closeEventSource();
      }
    };
  }

  async function createRun(repoUrl, issueText, command) {
    runBtn.disabled = true;
    runBtn.innerHTML = '<span class="btn-icon">…</span><span>Starting...</span>';
    try {
      const res = await fetch('/api/runs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ repo_url: repoUrl, issue_text: issueText, command }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Failed to start run');
      await refreshRuns();
      await selectRun(data.run_id);
    } catch (e) {
      alert(`Could not start run: ${e.message}`);
    } finally {
      runBtn.disabled = false;
      runBtn.innerHTML = '<span class="btn-icon">▶</span><span>Run Agent</span>';
    }
  }

  runForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    const repoUrl = $('repo-url').value.trim();
    const issueText = $('issue-text').value.trim();
    const command = $('command').value.trim() || 'python3 -m pytest -q';
    if (!repoUrl) return;
    await createRun(repoUrl, issueText, command);
  });

  demoBtn.addEventListener('click', () => {
    $('repo-url').value = 'https://github.com/octocat/Hello-World.git';
    $('issue-text').value = 'Demo scenario: clone the repository in a sandbox, run a quick command, and show live logs. (Replace with a repo that has a failing test for a full reproduction demo.)';
    $('command').value = "python3 -c \"print('hello from sandbox')\" && ls -la | head";
    $('repo-url').focus();
  });

  testSandboxBtn.addEventListener('click', async () => {
    testSandboxBtn.disabled = true;
    testSandboxBtn.textContent = 'Testing...';
    try {
      const res = await fetch('/api/sandbox/test', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ command: "echo SANDBOX_OK && uname -a && python3 --version && (git --version || echo 'git missing')" }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Sandbox test failed');
      const msg = data.ok
        ? `Sandbox OK (${data.sandbox_id})\n\n${data.stdout || ''}`.trim()
        : `Sandbox command failed (exit ${data.exit_code})\n\n${data.stdout || ''}\n${data.stderr || ''}`.trim();
      alert(msg);
      await loadConfig();
    } catch (e) {
      alert(`Sandbox test error: ${e.message}`);
    } finally {
      testSandboxBtn.disabled = false;
      testSandboxBtn.textContent = 'Test Sandbox';
    }
  });

  // Init
  loadConfig();
  refreshRuns();
  // Poll run list periodically for status updates.
  setInterval(refreshRuns, 4000);
})();
