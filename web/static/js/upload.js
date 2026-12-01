// Shared upload + live progress polling for Catalyst LegalAI.
//
// Usage:
//   LegalAIUpload.run(file, {
//     matterId: 'm_xxx' | null,         // null/omitted → Inbox
//     statusEl, statusTextEl, errorEl,  // DOM nodes for status banner
//     progressBarEl,                    // optional <div> whose width is set to N%
//     stagesEl,                          // optional <ul> for the 4-stage list
//     onDone: ({doc_id, ...}) => {...},
//   });

(function () {
  const STAGE_KEYS = ['extracting', 'chunking', 'indexing', 'analyzing'];
  const STAGE_LABELS = {
    extracting: 'Extracting text',
    chunking:   'Identifying sections',
    indexing:   'Indexing for search',
    analyzing:  'Analyzing document',
  };
  const STAGE_ORDER = { queued: -1, extracting: 0, chunking: 1, indexing: 2, analyzing: 3, done: 4, error: 99 };

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function renderStages(stagesEl, stage) {
    if (!stagesEl) return;
    const order = STAGE_ORDER[stage] ?? -1;
    stagesEl.innerHTML = STAGE_KEYS.map((key, i) => {
      let icon, color;
      if (i < order) {
        icon = 'check-circle'; color = 'text-emerald-600';
      } else if (i === order) {
        icon = 'loader';       color = 'text-brand animate-spin';
      } else {
        icon = 'circle';       color = 'text-slate-300';
      }
      return `<li class="flex items-center gap-2 text-sm">
        <i data-lucide="${icon}" class="w-4 h-4 ${color}"></i>
        <span class="${i <= order ? 'text-slate-800' : 'text-slate-500'}">${STAGE_LABELS[key]}</span>
      </li>`;
    }).join('');
    if (window.lucide) window.lucide.createIcons();
  }

  async function pollJob(jobId, opts) {
    const { statusEl, statusTextEl, errorEl, progressBarEl, stagesEl, onDone } = opts;
    const tick = async () => {
      try {
        const res = await fetch('/api/jobs/' + jobId);
        if (!res.ok) {
          showError('Lost track of upload job (HTTP ' + res.status + ').', opts);
          return;
        }
        const j = await res.json();
        if (statusTextEl) {
          statusTextEl.textContent = j.label + (j.detail ? ' — ' + j.detail : '');
        }
        if (progressBarEl) progressBarEl.style.width = (j.percent || 0) + '%';
        renderStages(stagesEl, j.stage);

        if (j.stage === 'done') {
          if (onDone) onDone(j);
          return;
        }
        if (j.stage === 'error' || j.error) {
          showError(j.error || 'Pipeline failed.', opts);
          return;
        }
        setTimeout(tick, 600);
      } catch (e) {
        showError(String(e), opts);
      }
    };
    tick();
  }

  function showStatus(opts) {
    if (opts.statusEl) {
      opts.statusEl.classList.remove('hidden');
      opts.statusEl.classList.add('flex');
    }
    if (opts.errorEl) opts.errorEl.classList.add('hidden');
  }
  function showError(msg, opts) {
    if (opts.statusEl) {
      opts.statusEl.classList.add('hidden');
      opts.statusEl.classList.remove('flex');
    }
    if (opts.errorEl) {
      opts.errorEl.classList.remove('hidden');
      opts.errorEl.classList.add('flex');
      opts.errorEl.textContent = msg;
    }
  }

  async function run(file, opts) {
    // `file` may be a single File or a list of photos forming one document.
    const list = (file && file.length !== undefined && !(file instanceof File))
      ? Array.from(file) : (file ? [file] : []);
    if (!list.length) return;
    // Wallet pre-flight: show the estimated token cost and let the user confirm.
    if (window.TokenGate && !(await window.TokenGate.confirm('review'))) return;
    showStatus(opts);
    const label = list.length > 1 ? list.length + ' pages' : list[0].name;
    if (opts.statusTextEl) opts.statusTextEl.textContent = 'Uploading ' + label + '…';
    if (opts.progressBarEl) opts.progressBarEl.style.width = '5%';
    renderStages(opts.stagesEl, 'queued');

    const fd = new FormData();
    if (list.length > 1) list.forEach(f => fd.append('files', f));
    else fd.append('file', list[0]);
    if (opts.matterId) fd.append('matter_id', opts.matterId);

    try {
      const res = await fetch('/api/upload', { method: 'POST', body: fd });
      const data = await res.json().catch(() => ({ error: 'Server error' }));
      if (res.status === 402 || data.error === 'free_limit_reached') {
        if (opts.onLimit) { opts.onLimit(data); }
        else if (window.LegalAILimit) { window.LegalAILimit(data); }
        else { showError(data.message || 'Free document limit reached.', opts); }
        return;
      }
      if (!res.ok || data.error) {
        showError(data.error || ('Upload failed (HTTP ' + res.status + ')'), opts);
        return;
      }
      if (!data.job_id) {
        // Backwards compat — synchronous response (e.g. tests)
        if (opts.onDone) opts.onDone(data);
        return;
      }
      pollJob(data.job_id, opts);
    } catch (err) {
      showError(String(err), opts);
    }
  }

  window.LegalAIUpload = { run };
})();
