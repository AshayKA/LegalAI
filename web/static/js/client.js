// Catalyst Legal AI - Client profile (new matter + delete matter)

(function () {
  const modal = document.getElementById('new-matter-modal');
  const newBtn = document.getElementById('new-matter-btn');
  const form = document.getElementById('new-matter-form');

  function openModal() { modal.classList.remove('hidden'); modal.classList.add('flex'); }
  function closeModal() { modal.classList.add('hidden'); modal.classList.remove('flex'); }

  if (newBtn) newBtn.addEventListener('click', openModal);
  document.querySelectorAll('#new-matter-modal .modal-close').forEach(b => b.addEventListener('click', closeModal));
  if (modal) modal.addEventListener('click', e => { if (e.target === modal) closeModal(); });

  if (form) {
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = new FormData(form);
      const body = JSON.stringify({
        client_id: fd.get('client_id'),
        name: fd.get('name'),
        matter_type: fd.get('matter_type') || null,
      });
      const res = await fetch('/api/matters', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.error) {
        alert(data.error || 'Failed to create matter');
        return;
      }
      window.location.href = '/matter/' + data.matter_id;
    });
  }

  document.querySelectorAll('.delete-matter-btn').forEach(btn => {
    btn.addEventListener('click', async () => {
      const id = btn.dataset.id;
      const name = btn.dataset.name;
      if (!id) return;
      if (!confirm(`Delete matter "${name}"? Documents in it will move to Inbox.`)) return;
      const res = await fetch('/api/matters/' + id, { method: 'DELETE' });
      if (res.ok) window.location.reload();
    });
  });
})();
