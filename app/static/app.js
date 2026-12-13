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
  const cancelRunBtn = $('cancel-run-btn');
  const metaRunId = $('meta-run-id');
  const metaBranch = $('meta-branch');
  const metaSandbox = $('meta-sandbox');
  const metaRepo = $('meta-repo');
  const runLinks = $('run-links');
  const runBranchWrap = $('run-branch-wrap');
  const metaFixBranch = $('meta-fix-branch');
  const runPrLink = $('run-pr-link');
  const repoUrlInput = $('repo-url');
  const repoHint = $('repo-hint');
  const baseBranchInput = $('base-branch');
  const branchOptions = $('branch-options');
  const branchHint = $('branch-hint');
  const refreshRepoBtn = $('refresh-repo-btn');
  const useExistingIssue = $('use-existing-issue');
  const issuePicker = $('issue-picker');
  const issueSelect = $('issue-select');
  const issuePickerHint = $('issue-picker-hint');
  const issueText = $('issue-text');
  const apiTokenInput = $('api-token');

  const TOKEN_KEY = 'sbci_api_token';
  const TERMINAL = new Set(['succeeded', 'failed', 'cancelled']);

  let activeRunId = null;
  let eventSource = null;
  let knownRuns = [];
  let repoInfo = null;
  let repoInfoUrl = '';
  let repoLoadToken = 0;
  let issueCache = new Map();
  let repoDebounce = null;
  let defaultRepoUrl = '';
  // Events are replayed by SSE after the snapshot is rendered; track IDs so
  // each event is shown exactly once.
  const renderedEventIds = new Set();

  // ---------------------------------------------------------------- utilities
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

  function storedToken() {
    return (localStorage.getItem(TOKEN_KEY) || '').trim();
  }

  function apiHeaders(extra) {
    const headers = { ...(extra || {}) };
    const token = storedToken();
    if (token) headers['X-API-Token'] = token;
    return headers;
  }

  async function apiFetch(url, options = {}) {
    const res = await fetch(url, { ...options, headers: apiHeaders(options.headers) });
    if (res.status === 401) {
      throw new Error('Unauthorized — set the API token under "API access".');
    }
    return res;
  }

  function setStatusBadge(status) {
    const s = (status || 'idle').toLowerCase();
    runStatusBadge.textContent = s;
    runStatusBadge.className = `status-badge status-${s}`;
    cancelRunBtn.classList.toggle('hidden', !(s === 'queued' || s === 'running'));
  }

  function setProviderPill(state, text) {
    providerPill.className = `pill ${state}`;
    providerPill.querySelector('.pill-text').textContent = text;
  }

  // --------------------------------------------------------------- repo info
  function resetRepoInfo() {
    repoInfo = null;
    repoInfoUrl = '';
    issueCache = new Map();
    branchOptions.innerHTML = '';
    issueSelect.innerHTML = '<option value="">Select an issue…</option>';
    issuePickerHint.textContent = 'Load open GitHub issues';
    repoHint.textContent = 'Public GitHub repo (or any git URL the sandbox can clone).';
    branchHint.textContent = 'The fix branch and pull request target this branch. Leave on auto to use the repository default.';
  }

  function applyRepoInfo(info) {
    const defaultBranch = info.default_branch || '';
    const names = (info.branches || []).map((b) => b && b.name).filter(Boolean);
    if (defaultBranch && !names.includes(defaultBranch)) names.unshift(defaultBranch);
    branchOptions.innerHTML = names
      .map((name) => `<option value="${escapeHtml(name)}"></option>`)
      .join('');

    const provider = info.provider === 'github' ? 'GitHub' : 'Git';
    repoHint.textContent = defaultBranch
      ? `${provider} repository · default branch: ${defaultBranch}`
      : `${provider} repository`;
    branchHint.textContent = defaultBranch
      ? `Leave empty for the repository default (${defaultBranch}). Pick another branch to fix it instead.`
      : 'Leave empty to use the repository default, or type a branch name.';

    const issues = info.issues || [];
    issueCache = new Map(issues.map((issue) => [String(issue.number), issue]));
    issueSelect.innerHTML = '<option value="">Select an issue…</option>' +
      issues.map((issue) => `<option value="${issue.number}">#${issue.number} ${escapeHtml(issue.title)}</option>`).join('');
    issuePickerHint.textContent = issues.length
      ? `${issues.length} open issue${issues.length === 1 ? '' : 's'} loaded`
      : (info.provider === 'github' ? 'No open issues found' : 'Issues are only available for GitHub repos');

    if (info.warnings && info.warnings.length) {
      repoHint.textContent += ` · ${info.warnings[0]}`;
    }
  }

  async function loadRepoInfo({ force = false } = {}) {
    const url = repoUrlInput.value.trim();
    if (!url) {
      resetRepoInfo();
      return;
    }
    if (!force && repoInfo && repoInfoUrl === url) {
      applyRepoInfo(repoInfo);
      return;
    }
    const token = ++repoLoadToken;
    repoHint.textContent = 'Loading branches and issues…';
    try {
      const res = await apiFetch(`/api/repos/info?repo_url=${encodeURIComponent(url)}`);
      const data = await res.json();
      if (token !== repoLoadToken) return;
      if (!res.ok) throw new Error(data.detail || 'Could not load repository info');
      repoInfo = data;
      repoInfoUrl = url;
      applyRepoInfo(data);
    } catch (e) {
      if (token !== repoLoadToken) return;
      repoHint.textContent = `Could not load repo info: ${e.message}`;
      branchHint.textContent = 'You can still type a branch name, or leave it empty for the default.';
    }
  }

  // ------------------------------------------------------------------ config
  async function loadConfig() {
    try {
      const res = await apiFetch('/api/config');
      const cfg = await res.json();
      if (cfg.default_repo_url) defaultRepoUrl = cfg.default_repo_url;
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
      if (cfg.auth_required) {
        apiTokenInput.placeholder = 'Required by this server';
      }
      return cfg;
    } catch (e) {
      setProviderPill('err', e.message || 'Backend not reachable');
      return null;
    }
  }

  // ------------------------------------------------------------------- runs
  function renderRuns() {
    runsCount.textContent = `${knownRuns.length} run${knownRuns.length === 1 ? '' : 's'}`;
    if (!knownRuns.length) {
      runsList.innerHTML = '<div class="empty-state small">No runs yet. Start one above.</div>';
      return;
    }
    runsList.innerHTML = knownRuns.slice().reverse().map((r) => {
      const active = r.id === activeRunId ? 'active' : '';
      const repo = r.repo_url || '—';
      const branch = r.base_branch ? `@${r.base_branch}` : '';
      const cmd = r.command || '';
      return `
        <div class="run-item ${active}" data-run-id="${escapeHtml(r.id)}">
          <div class="run-item-top">
            <span class="run-item-id">${escapeHtml(r.id)}</span>
            <span class="status-dot ${escapeHtml(r.status || 'queued')}">${escapeHtml(r.status || 'queued')}</span>
          </div>
          <div class="run-item-repo" title="${escapeHtml(repo)}">${escapeHtml(repo)}</div>
          <div class="run-item-meta mono" title="${escapeHtml(cmd)}">${escapeHtml(branch)} $ ${escapeHtml(cmd)}</div>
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
      const res = await apiFetch('/api/runs');
      const data = await res.json();
      knownRuns = data.runs || [];
      renderRuns();
      const active = knownRuns.find((r) => r.id === activeRunId);
      if (active) {
        setStatusBadge(active.status);
        if (active.base_branch) metaBranch.textContent = active.base_branch;
      }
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

  function renderRunLinks(run) {
    const fixBranch = (run.result && (run.result.fix_branch || run.result.published_branch)) || '';
    const prUrl = run.pr_url || (run.result && run.result.pr_url) || '';
    runBranchWrap.classList.toggle('hidden', !fixBranch);
    metaFixBranch.textContent = fixBranch || '—';
    runPrLink.classList.toggle('hidden', !prUrl);
    if (prUrl) runPrLink.href = prUrl;
    runLinks.classList.toggle('hidden', !(fixBranch || prUrl));
  }

  async function selectRun(runId) {
    activeRunId = runId;
    renderRuns();
    closeEventSource();
    clearTimeline();

    // Load snapshot first (includes history).
    try {
      const res = await apiFetch(`/api/runs/${encodeURIComponent(runId)}`);
      if (!res.ok) throw new Error('Run not found');
      const run = await res.json();
      runTitle.textContent = `Run ${run.id}`;
      const issue = (run.issue_text || '').trim();
      runSubtitle.textContent = issue || 'Reproduce and diagnose the reported issue in an isolated sandbox.';
      runSubtitle.classList.toggle('issue-text', Boolean(issue));
      metaRunId.textContent = run.id;
      metaBranch.textContent = run.base_branch || 'detecting…';
      metaSandbox.textContent = run.sandbox_id || 'provisioning...';
      metaRepo.textContent = run.repo_url || '—';
      setStatusBadge(run.status);
      renderRunLinks(run);

      const events = run.events || [];
      if (events.length === 0) {
        ensureTimelineReady();
        appendEvent({ level: 'info', step: 'status', message: 'No events yet. Waiting for agent...', ts: new Date().toISOString() });
      } else {
        for (const e of events) appendEvent(e);
      }

      // If terminal, no need to open SSE.
      if (TERMINAL.has(run.status)) return;
    } catch (e) {
      appendEvent({ level: 'error', step: 'error', message: `Failed to load run: ${e.message}`, ts: new Date().toISOString() });
      return;
    }

    // Subscribe for live updates.
    const sseToken = storedToken();
    const eventsUrl = `/api/runs/${encodeURIComponent(runId)}/events${sseToken ? `?token=${encodeURIComponent(sseToken)}` : ''}`;
    const source = new EventSource(eventsUrl);
    eventSource = source;
    source.onmessage = (e) => {
      if (eventSource !== source) return; // superseded by a newer run selection
      try {
        const evt = JSON.parse(e.data);
        appendEvent(evt);
        if (evt.data && evt.data.sandbox_id) {
          metaSandbox.textContent = evt.data.sandbox_id;
        }
        if (evt.data && evt.data.base_branch) {
          metaBranch.textContent = evt.data.base_branch;
        }
        if (evt.data && evt.data.branch) {
          metaFixBranch.textContent = evt.data.branch;
          runBranchWrap.classList.remove('hidden');
          runLinks.classList.remove('hidden');
        }
        if (evt.data && evt.data.pr_url) {
          runPrLink.href = evt.data.pr_url;
          runPrLink.classList.remove('hidden');
          runLinks.classList.remove('hidden');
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
      await refreshRuns();
      if (eventSource !== source) return;
      const active = knownRuns.find((r) => r.id === activeRunId);
      if (active && TERMINAL.has(active.status)) closeEventSource();
    };
  }

  async function createRun(payload) {
    runBtn.disabled = true;
    runBtn.innerHTML = '<span class="btn-icon">…</span><span>Starting...</span>';
    try {
      const res = await apiFetch('/api/runs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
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

  // ----------------------------------------------------------------- events
  repoUrlInput.addEventListener('input', () => {
    const url = repoUrlInput.value.trim();
    if (url !== repoInfoUrl) {
      repoInfo = null;
      repoInfoUrl = url;
      issueCache = new Map();
      baseBranchInput.value = '';
      issueSelect.innerHTML = '<option value="">Select an issue…</option>';
      repoHint.textContent = 'Public GitHub repo (or any git URL the sandbox can clone).';
      branchHint.textContent = 'The fix branch and pull request target this branch. Leave on auto to use the repository default.';
    }
    clearTimeout(repoDebounce);
    repoDebounce = setTimeout(() => loadRepoInfo(), 650);
  });
  repoUrlInput.addEventListener('change', () => loadRepoInfo());
  refreshRepoBtn.addEventListener('click', () => loadRepoInfo({ force: true }));

  useExistingIssue.addEventListener('change', async () => {
    issuePicker.classList.toggle('hidden', !useExistingIssue.checked);
    if (useExistingIssue.checked) {
      await loadRepoInfo();
      issuePickerHint.textContent = issueCache.size
        ? `${issueCache.size} open issue${issueCache.size === 1 ? '' : 's'} loaded`
        : 'No open issues found; write a report below instead';
    }
  });

  issueSelect.addEventListener('change', () => {
    const issue = issueCache.get(issueSelect.value);
    if (!issue) return;
    issueText.value = [
      `Issue #${issue.number}: ${issue.title}`,
      issue.body || '',
      issue.url,
    ].filter(Boolean).join('\n\n');
  });

  runForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    const repoUrl = repoUrlInput.value.trim();
    if (!repoUrl) return;
    const selectedIssue = useExistingIssue.checked ? issueCache.get(issueSelect.value) : null;
    await createRun({
      repo_url: repoUrl,
      issue_text: issueText.value.trim(),
      command: $('command').value.trim() || 'python3 -m pytest -q',
      base_branch: baseBranchInput.value.trim(),
      issue_number: selectedIssue ? selectedIssue.number : null,
      issue_url: selectedIssue ? selectedIssue.url : null,
      issue_title: selectedIssue ? selectedIssue.title : '',
    });
  });

  cancelRunBtn.addEventListener('click', async () => {
    if (!activeRunId) return;
    cancelRunBtn.disabled = true;
    try {
      const res = await apiFetch(`/api/runs/${encodeURIComponent(activeRunId)}/cancel`, { method: 'POST' });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Cancel failed');
      await refreshRuns();
    } catch (e) {
      alert(`Could not cancel: ${e.message}`);
    } finally {
      cancelRunBtn.disabled = false;
    }
  });

  demoBtn.addEventListener('click', async () => {
    // Demo against the bundled test repo. Prefer a seeded bug branch so the
    // run actually reproduces a failure instead of passing on main.
    repoUrlInput.value = defaultRepoUrl || repoUrlInput.value;
    issueText.value = 'Demo run against the bundled test repository. The selected bug branch fails its tests; the agent should reproduce the failure, apply a fix, verify it, and publish a pull request.';
    $('command').value = 'python3 -m pytest -q';
    baseBranchInput.value = '';
    useExistingIssue.checked = false;
    issuePicker.classList.add('hidden');
    await loadRepoInfo({ force: true });
    const branches = ((repoInfo && repoInfo.branches) || [])
      .map((branch) => branch && branch.name)
      .filter(Boolean);
    const bugBranch = branches.find((name) => name.startsWith('bug/'));
    if (bugBranch) baseBranchInput.value = bugBranch;
    repoUrlInput.focus();
  });

  apiTokenInput.addEventListener('input', () => {
    localStorage.setItem(TOKEN_KEY, apiTokenInput.value.trim());
  });

  testSandboxBtn.addEventListener('click', async () => {
    testSandboxBtn.disabled = true;
    testSandboxBtn.textContent = 'Testing...';
    try {
      const res = await apiFetch('/api/sandbox/test', {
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
  (async () => {
    apiTokenInput.value = storedToken();
    const cfg = await loadConfig();
    if (cfg && cfg.default_repo_url && !repoUrlInput.value.trim()) {
      repoUrlInput.value = cfg.default_repo_url;
    }
    // Populate the base-branch datalist for the preloaded repository.
    loadRepoInfo();
    refreshRuns();
    setInterval(refreshRuns, 4000);
  })();
})();
