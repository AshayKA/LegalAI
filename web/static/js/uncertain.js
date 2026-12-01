/* Catalyst LegalAI — renders OCR / translation text that may contain
 * ⟦uncertain⟧ markers (words the AI wasn't sure it read correctly).
 *
 * mount(rawText, {view, textarea, legend, editBtn}) sets up:
 *   - view:     read-only div showing the text with uncertain words highlighted
 *   - textarea: editable plain text (no markers) — the source of truth for copy/download
 *   - legend:   shown only when there is at least one uncertain word
 *   - editBtn:  toggles between the highlighted view and the editable box
 */
window.Uncertain = (function () {
  function parse(raw) {
    raw = raw || '';
    const esc = s => s.replace(/[&<>]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c]));
    let has = false;
    const html = esc(raw).replace(/⟦([^⟧]*)⟧/g, (m, w) => { has = true; return '<mark class="unc">' + w + '</mark>'; });
    const plain = raw.replace(/[⟦⟧]/g, '');
    return { plain: plain, hasUncertain: has, html: html };
  }

  function mount(raw, els) {
    const p = parse(raw);
    els.view.innerHTML = p.html;
    els.textarea.value = p.plain;
    els.view.classList.remove('hidden');
    els.textarea.classList.add('hidden');
    if (els.legend) els.legend.classList.toggle('hidden', !p.hasUncertain);

    if (els.editBtn) {
      els.editBtn.dataset.mode = 'view';
      els.editBtn.innerHTML = '<i data-lucide="pencil" class="w-4 h-4"></i> Edit';
      els.editBtn.onclick = function () {
        if (els.editBtn.dataset.mode === 'view') {
          els.view.classList.add('hidden');
          els.textarea.classList.remove('hidden');
          els.textarea.focus();
          els.editBtn.dataset.mode = 'edit';
          els.editBtn.innerHTML = '<i data-lucide="check" class="w-4 h-4"></i> Done';
        } else {
          // back to a (plain) view of the edited text — highlights/legend cleared
          els.view.textContent = els.textarea.value;
          els.view.classList.remove('hidden');
          els.textarea.classList.add('hidden');
          if (els.legend) els.legend.classList.add('hidden');
          els.editBtn.dataset.mode = 'view';
          els.editBtn.innerHTML = '<i data-lucide="pencil" class="w-4 h-4"></i> Edit';
        }
        if (window.lucide) lucide.createIcons();
      };
    }
    if (window.lucide) lucide.createIcons();
    return p;
  }

  return { parse: parse, mount: mount };
})();
