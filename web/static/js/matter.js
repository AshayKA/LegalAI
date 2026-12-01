// Catalyst Legal AI - Matter page (per-matter upload + delete doc)

(function () {
  const MATTER_ID = window.LEGALAI_MATTER_ID;
  const dropZone = document.getElementById('drop-zone');
  const fileInput = document.getElementById('file-input');
  const statusEl = document.getElementById('upload-status');
  const statusTextEl = document.getElementById('upload-status-text');
  const progressBarEl = document.getElementById('upload-progress-bar');
  const stagesEl = document.getElementById('upload-stages');
  const errorEl = document.getElementById('upload-error');

  function uploadFile(file) {
    if (!file || !window.LegalAIUpload) return;
    window.LegalAIUpload.run(file, {
      matterId: MATTER_ID,
      statusEl, statusTextEl, errorEl, progressBarEl, stagesEl,
      onDone: (j) => { window.location.href = '/doc/' + j.doc_id; },
    });
  }

  if (dropZone) {
    ['dragenter', 'dragover'].forEach(ev => dropZone.addEventListener(ev, e => {
      e.preventDefault(); dropZone.classList.add('dragging');
    }));
    ['dragleave', 'drop'].forEach(ev => dropZone.addEventListener(ev, e => {
      e.preventDefault(); dropZone.classList.remove('dragging');
    }));
    dropZone.addEventListener('drop', e => {
      const f = e.dataTransfer.files && e.dataTransfer.files[0];
      if (f) uploadFile(f);
    });
  }
  if (fileInput) {
    fileInput.addEventListener('change', () => {
      const f = fileInput.files && fileInput.files[0];
      if (f) uploadFile(f);
    });
  }

  document.querySelectorAll('.delete-doc-btn').forEach(btn => {
    btn.addEventListener('click', async () => {
      const id = btn.dataset.id;
      if (!id) return;
      if (!confirm('Delete this document and its analysis?')) return;
      const res = await fetch('/api/doc/' + id, { method: 'DELETE' });
      if (res.ok) window.location.reload();
    });
  });
})();
