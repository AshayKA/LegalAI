/* Catalyst LegalAI — reusable Share component.
 *
 * Any element with [data-share] becomes a share trigger. Supported data-* attrs:
 *   data-share-title   Title used for the native share sheet
 *   data-share-text    Message text (WhatsApp / email / native)
 *   data-share-file    URL of a downloadable file (PDF/DOCX) — enables Download + native file share
 *   data-share-name    Suggested filename for downloads
 *   data-share-link-api  URL returning {url:"..."} — a view-only link minted on demand
 *
 * On phones the native sheet lets users send the actual file to WhatsApp, Gmail, etc.
 * On desktop we fall back to a small menu: Download · WhatsApp · Email · Copy link.
 */
(function () {
  let pop = null;
  let currentLink = null;

  function ensurePop() {
    if (pop) return pop;
    pop = document.createElement('div');
    pop.id = 'cShareMenu';
    pop.className = 'hidden fixed z-[60] w-60 bg-white rounded-xl shadow-xl border border-slate-100 py-1.5 text-sm';
    document.body.appendChild(pop);
    document.addEventListener('click', (e) => {
      if (!pop.classList.contains('hidden') && !pop.contains(e.target) && !e.target.closest('[data-share]')) hide();
    });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape') hide(); });
    window.addEventListener('resize', hide);
    return pop;
  }
  function hide() { if (pop) pop.classList.add('hidden'); }

  function itemHTML(act, icon, label) {
    return `<button data-act="${act}" class="w-full flex items-center gap-2.5 px-3.5 py-2 hover:bg-slate-50 text-left text-slate-700">
      <i data-lucide="${icon}" class="w-4 h-4 text-slate-400"></i><span>${label}</span></button>`;
  }

  async function getLink(d) {
    if (currentLink) return currentLink;
    if (d.shareLink) { currentLink = d.shareLink; return currentLink; }
    if (d.shareLinkApi) {
      try {
        const r = await fetch(d.shareLinkApi);
        const j = await r.json();
        if (j && j.url) { currentLink = j.url; return currentLink; }
      } catch (e) { /* ignore */ }
    }
    return null;
  }

  async function nativeShare(d) {
    const title = d.shareTitle || 'Catalyst LegalAI';
    const text = d.shareText || '';
    try {
      if (d.shareFile && navigator.canShare) {
        const res = await fetch(d.shareFile);
        const blob = await res.blob();
        const file = new File([blob], d.shareName || 'document.pdf', { type: blob.type || 'application/pdf' });
        if (navigator.canShare({ files: [file] })) {
          await navigator.share({ files: [file], title, text });
          return;
        }
      }
      const link = await getLink(d);
      if (navigator.share) await navigator.share({ title, text, url: link || location.href });
    } catch (e) { /* user cancelled — no-op */ }
  }

  function toast(msg) {
    const t = document.createElement('div');
    t.className = 'fixed bottom-5 left-1/2 -translate-x-1/2 z-[70] bg-slate-900 text-white text-sm px-4 py-2 rounded-lg shadow-lg';
    t.textContent = msg;
    document.body.appendChild(t);
    setTimeout(() => t.remove(), 1800);
  }

  async function doAct(act, d) {
    if (act === 'native') return nativeShare(d);
    if (act === 'download') {
      const a = document.createElement('a');
      a.href = d.shareFile; a.download = d.shareName || ''; document.body.appendChild(a); a.click(); a.remove();
      return;
    }
    if (act === 'whatsapp') {
      const link = await getLink(d);
      const msg = (d.shareText ? d.shareText + ' ' : '') + (link || '');
      window.open('https://wa.me/?text=' + encodeURIComponent(msg.trim()), '_blank', 'noopener');
      return;
    }
    if (act === 'email') {
      const link = await getLink(d);
      const body = (d.shareText ? d.shareText + '\n\n' : '') + (link || '');
      window.location.href = 'mailto:?subject=' + encodeURIComponent(d.shareTitle || 'Catalyst LegalAI') +
        '&body=' + encodeURIComponent(body);
      return;
    }
    if (act === 'copy') {
      const link = await getLink(d);
      if (!link) { toast('Could not create link'); return; }
      try { await navigator.clipboard.writeText(link); toast('Link copied'); }
      catch (e) { toast(link); }
    }
  }

  function openMenu(anchor, d) {
    currentLink = null;
    ensurePop();
    const canLink = !!(d.shareLink || d.shareLinkApi);
    let html = '';
    if (navigator.share) html += itemHTML('native', 'share-2', 'Share…');
    if (d.shareFile) html += itemHTML('download', 'download', 'Download');
    html += itemHTML('whatsapp', 'message-circle', 'Share on WhatsApp');
    html += itemHTML('email', 'mail', 'Email');
    if (canLink) html += itemHTML('copy', 'link', 'Copy view-only link');
    pop.innerHTML = html;
    if (window.lucide) lucide.createIcons();
    pop.querySelectorAll('button[data-act]').forEach((b) => {
      b.addEventListener('click', () => { hide(); doAct(b.dataset.act, d); });
    });
    // position under the trigger, kept within the viewport
    const r = anchor.getBoundingClientRect();
    pop.classList.remove('hidden');
    const w = pop.offsetWidth || 240;
    let left = Math.min(r.left, window.innerWidth - w - 8);
    left = Math.max(8, left);
    pop.style.left = left + 'px';
    pop.style.top = (r.bottom + 6) + 'px';
  }

  document.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-share]');
    if (!btn) return;
    e.preventDefault();
    e.stopPropagation();
    if (!pop || pop.classList.contains('hidden')) openMenu(btn, btn.dataset);
    else hide();
  });

  // Programmatic API for callers that need to build the file/link on demand
  // (e.g. the Document Builder, where the draft is edited before sharing).
  window.CatalystShare = { openMenu: openMenu, hide: hide };
})();
