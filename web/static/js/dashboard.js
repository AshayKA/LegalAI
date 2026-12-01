// Catalyst Legal AI - Dashboard (Clients list + quick upload)

(function () {
  // ------------------------------------------------------ helpers
  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function showEl(el, flex) {
    el.classList.remove('hidden');
    if (flex) el.classList.add('flex');
  }
  function hideEl(el) {
    el.classList.add('hidden');
    el.classList.remove('flex');
  }

  // ------------------------------------------------------ quick upload
  const quickZone   = document.getElementById('quick-drop-zone');
  const quickInput  = document.getElementById('quick-file-input');
  const quickStatus = document.getElementById('quick-status');
  const quickStatusText = document.getElementById('quick-status-text');
  const quickProgressBar = document.getElementById('quick-progress-bar');
  const quickStages = document.getElementById('quick-stages');
  const quickError  = document.getElementById('quick-error');

  function quickUpload(file) {
    if (!file || !window.LegalAIUpload) return;
    window.LegalAIUpload.run(file, {
      matterId: null,
      statusEl: quickStatus,
      statusTextEl: quickStatusText,
      errorEl: quickError,
      progressBarEl: quickProgressBar,
      stagesEl: quickStages,
      onDone: (j) => { window.location.href = '/doc/' + j.doc_id; },
    });
  }

  if (quickZone) {
    ['dragenter', 'dragover'].forEach(ev => quickZone.addEventListener(ev, e => {
      e.preventDefault(); quickZone.classList.add('dragging');
    }));
    ['dragleave', 'drop'].forEach(ev => quickZone.addEventListener(ev, e => {
      e.preventDefault(); quickZone.classList.remove('dragging');
    }));
    quickZone.addEventListener('drop', e => {
      // Several photos dropped together = pages of one document.
      const fs = e.dataTransfer.files;
      if (fs && fs.length) quickUpload(fs.length > 1 ? Array.from(fs) : fs[0]);
    });
  }
  if (quickInput) {
    quickInput.addEventListener('change', () => {
      const fs = quickInput.files;
      if (fs && fs.length) quickUpload(fs.length > 1 ? Array.from(fs) : fs[0]);
    });
  }

  // ------------------------------------------------------ client search
  const search = document.getElementById('client-search');
  let searchTimer = null;
  if (search) {
    search.addEventListener('input', () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(refreshClients, 200);
    });
  }

  async function refreshClients() {
    const q = search ? search.value.trim() : '';
    try {
      const res = await fetch('/api/clients?q=' + encodeURIComponent(q));
      const data = await res.json();
      const wrap = document.getElementById('clients-list');
      if (wrap) {
        wrap.innerHTML = renderClients(data.clients || []);
        if (window.lucide) window.lucide.createIcons();
        attachDeleteHandlers();
      }
    } catch (e) {
      console.error('refreshClients', e);
    }
  }

  function renderClients(clients) {
    if (!clients.length) {
      return `<div class="p-10 text-center text-slate-500">
        <div class="inline-flex w-10 h-10 items-center justify-center rounded-full bg-slate-100 mb-3">
          <i data-lucide="briefcase" class="w-5 h-5"></i>
        </div>
        <p class="text-sm">No projects match.</p>
      </div>`;
    }
    const rows = clients.map(c => {
      const iconBg = c.kind === 'company' ? 'bg-violet-50 text-brand-dark'
                   : c.kind === 'individual' ? 'bg-violet-50 text-violet-700'
                   : 'bg-slate-100 text-slate-500';
      const iconName = c.kind === 'company' ? 'building-2'
                     : c.kind === 'individual' ? 'user'
                     : 'folder';
      const matterCount = c.matter_count || 0;
      const docCount = c.document_count || 0;
      const trash = c.client_id === 'unassigned' ? '' : `
        <button class="delete-client-btn text-slate-400 hover:text-red-600"
                data-id="${c.client_id}" data-name="${escapeHtml(c.name)}" title="Delete project">
          <i data-lucide="trash-2" class="w-4 h-4"></i>
        </button>`;
      return `<li class="px-5 py-3 hover:bg-slate-50 flex items-center justify-between">
        <a href="/client/${c.client_id}" class="flex items-center gap-3 min-w-0 flex-1">
          <span class="inline-flex w-9 h-9 items-center justify-center rounded-md ${iconBg}">
            <i data-lucide="${iconName}" class="w-4 h-4"></i>
          </span>
          <div class="min-w-0">
            <div class="text-sm font-medium text-slate-800 truncate">${escapeHtml(c.name)}</div>
            <div class="text-xs text-slate-500">
              ${matterCount} matter${matterCount !== 1 ? 's' : ''}
              · ${docCount} document${docCount !== 1 ? 's' : ''}
            </div>
          </div>
        </a>
        ${trash}
      </li>`;
    }).join('');
    return `<ul class="divide-y divide-slate-100">${rows}</ul>`;
  }

  // ------------------------------------------------------ delete client
  function attachDeleteHandlers() {
    document.querySelectorAll('.delete-client-btn').forEach(btn => {
      btn.addEventListener('click', async () => {
        const id = btn.dataset.id;
        const name = btn.dataset.name;
        if (!id) return;
        if (!confirm(`Delete project "${name}" and ALL its matters + documents? This cannot be undone.`)) return;
        const res = await fetch('/api/clients/' + id, { method: 'DELETE' });
        if (res.ok) refreshClients();
      });
    });
  }
  attachDeleteHandlers();

  // ------------------------------------------------------ new-client modal
  const modal = document.getElementById('new-client-modal');
  const newBtn = document.getElementById('new-client-btn');
  const form = document.getElementById('new-client-form');

  function openModal() { modal.classList.remove('hidden'); modal.classList.add('flex'); }
  function closeModal() { modal.classList.add('hidden'); modal.classList.remove('flex'); }

  if (newBtn) newBtn.addEventListener('click', openModal);
  document.querySelectorAll('#new-client-modal .modal-close').forEach(b => b.addEventListener('click', closeModal));
  if (modal) modal.addEventListener('click', e => { if (e.target === modal) closeModal(); });

  if (form) {
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = new FormData(form);
      const body = JSON.stringify({
        name: fd.get('name'),
        kind: fd.get('kind') || null,
      });
      const res = await fetch('/api/clients', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.error) {
        alert(data.error || 'Failed to create project');
        return;
      }
      closeModal();
      form.reset();
      window.location.href = '/client/' + data.client_id;
    });
  }
})();
