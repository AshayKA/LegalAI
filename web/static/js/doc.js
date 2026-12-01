// Catalyst LegalAI - Document page
// - Tab switching Report ↔ PDF
// - Page jumps from citations + page-jump buttons
// - Streaming chat with citation rendering, reply-language picker
// - ELI15 (Explain to Client) modal
// - Language switcher (intercepts to show loading overlay)

(function () {
  const DOC_ID = window.LEGALAI_DOC_ID;
  const DOC_EXT = window.LEGALAI_DOC_EXT;
  if (!DOC_ID) return;

  // ─────────────────────────────────────────────────── Language switcher overlay
  // Intercept language-picker links so the user sees a loading state while
  // the server translates (8-15 s first time, instant after caching).
  document.querySelectorAll('a[href^="?lang="]').forEach(a => {
    a.addEventListener('click', (e) => {
      // Allow ctrl/cmd-click to open in new tab as normal
      if (e.metaKey || e.ctrlKey || e.shiftKey) return;
      // Show a quick overlay; the browser navigation will replace it.
      const overlay = document.createElement('div');
      overlay.className = 'lang-loading-overlay';
      overlay.innerHTML = `
        <div class="bg-white border border-slate-200 rounded-xl px-6 py-5 shadow-xl flex items-center gap-3">
          <i data-lucide="loader" class="w-5 h-5 animate-spin text-brand"></i>
          <div>
            <div class="font-medium text-slate-900">Translating report…</div>
            <div class="text-xs text-slate-500">First switch can take a few seconds. After that it's instant.</div>
          </div>
        </div>`;
      document.body.appendChild(overlay);
      if (window.lucide) window.lucide.createIcons();
    });
  });

  // ─────────────────────────────────────────────────── helpers
  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  // ─────────────────────────────────────────────────── tab switching
  const tabs = document.querySelectorAll('.view-tab');
  const panes = document.querySelectorAll('.view-pane');

  function activateView(view) {
    tabs.forEach(t => {
      const isActive = t.dataset.view === view;
      t.classList.toggle('active', isActive);
      t.classList.toggle('border-brand', isActive);
      t.classList.toggle('text-brand-dark', isActive);
      t.classList.toggle('border-transparent', !isActive);
      t.classList.toggle('text-slate-500', !isActive);
    });
    panes.forEach(p => {
      p.classList.toggle('hidden', p.id !== 'view-' + view);
    });
  }
  tabs.forEach(t => t.addEventListener('click', () => activateView(t.dataset.view)));

  // ─────────────────────────────────────────────────── PDF page jumps
  function jumpToPage(pageNum) {
    if (DOC_EXT !== '.pdf') return;
    activateView('pdf');
    const iframe = document.getElementById('pdf-iframe');
    if (!iframe) return;
    // Re-load the iframe with the page fragment — works in Chrome, Edge,
    // Firefox built-in viewers. (We use #page= which all PDF viewers honour.)
    const base = '/api/doc/' + DOC_ID + '/file';
    iframe.src = base + '#page=' + pageNum + '&toolbar=1&navpanes=0';
  }

  document.querySelectorAll('.page-jump').forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.preventDefault();
      const page = parseInt(btn.dataset.page, 10);
      if (page) jumpToPage(page);
    });
  });

  // ─────────────────────────────────────────────────── section nav (smooth scroll)
  document.querySelectorAll('.section-nav-link').forEach(a => {
    a.addEventListener('click', (e) => {
      e.preventDefault();
      const id = a.getAttribute('href');
      const target = document.querySelector(id);
      if (target) {
        // Make sure we're on the Report tab
        activateView('report');
        target.scrollIntoView({ behavior: 'smooth', block: 'start' });
        // Briefly highlight the section so it's obvious where you landed.
        document.querySelectorAll('.section-flash').forEach(el => el.classList.remove('section-flash'));
        void target.offsetWidth;               // restart the animation if re-clicked
        target.classList.add('section-flash');
        setTimeout(() => target.classList.remove('section-flash'), 2200);
        // Mark the active item in the nav.
        document.querySelectorAll('.section-nav-link').forEach(x => x.classList.remove('nav-active'));
        a.classList.add('nav-active');
      }
    });
  });

  // ─────────────────────────────────────────────────── chat
  const chatLog = document.getElementById('chat-log');
  const chatForm = document.getElementById('chat-form');
  const chatInput = document.getElementById('chat-input');
  const deepToggle = document.getElementById('deep-toggle');

  // Reply language picker
  let replyLang = 'en';
  const replyLangBtns = document.querySelectorAll('.reply-lang-btn');
  replyLangBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      replyLang = btn.dataset.lang;
      replyLangBtns.forEach(b => {
        const active = b === btn;
        b.classList.toggle('bg-brand', active);
        b.classList.toggle('text-white', active);
        b.classList.toggle('text-slate-700', !active);
        b.classList.toggle('hover:bg-slate-100', !active);
      });
    });
  });

  function renderAnswerHtml(text) {
    // Render [p. N] / [p. N, M] citations as clickable chips that jump the PDF.
    return escapeHtml(text).replace(
      /\[\s*p\.?\s*(\d+(?:\s*[,;]\s*\d+)*)\s*\]/gi,
      (m, nums) => {
        // First number drives the jump
        const first = parseInt(nums.split(/[,;]/)[0].trim(), 10);
        return `<button class="pageref-chip" data-page="${first}">p. ${nums}</button>`;
      }
    );
  }

  function attachChipHandlers(rootEl) {
    rootEl.querySelectorAll('.pageref-chip').forEach(b => {
      b.addEventListener('click', () => {
        const p = parseInt(b.dataset.page, 10);
        if (p) jumpToPage(p);
      });
    });
  }

  function appendUserMsg(text) {
    const row = document.createElement('div');
    row.className = 'chat-row user';
    row.innerHTML = `<div class="chat-msg-user">${escapeHtml(text)}</div>`;
    chatLog.appendChild(row);
    chatLog.scrollTop = chatLog.scrollHeight;
  }

  function appendAiMsg() {
    const row = document.createElement('div');
    row.className = 'chat-row ai';
    row.innerHTML = `
      <div class="chat-msg-ai"><span class="ai-text"></span></div>
      <div class="chat-citation"></div>
    `;
    chatLog.appendChild(row);
    chatLog.scrollTop = chatLog.scrollHeight;
    return {
      msgEl: row.querySelector('.chat-msg-ai'),
      textEl: row.querySelector('.ai-text'),
      citationEl: row.querySelector('.chat-citation'),
    };
  }

  async function ask(question) {
    if (!question.trim()) return;
    appendUserMsg(question);
    const { msgEl, textEl, citationEl } = appendAiMsg();
    textEl.innerHTML = '<i data-lucide="loader" class="w-3 h-3 animate-spin inline-block"></i> Thinking…';
    if (window.lucide) window.lucide.createIcons();

    try {
      const res = await fetch('/api/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          doc_id: DOC_ID,
          question,
          deep: deepToggle && deepToggle.checked,
          reply_lang: replyLang,
        }),
      });
      if (!res.ok || !res.body) {
        const t = await res.text().catch(() => '');
        textEl.innerHTML = '<span class="text-red-600">Request failed: ' + escapeHtml(t || res.status) + '</span>';
        return;
      }

      let buffer = '';
      let answerText = '';
      const reader = res.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let started = false;

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split('\n\n');
        buffer = lines.pop() || '';
        for (const line of lines) {
          if (!line.startsWith('data: ')) continue;
          const payload = line.slice(6);
          let event;
          try { event = JSON.parse(payload); } catch { continue; }

          if (event.event === 'token') {
            if (!started) {
              textEl.innerHTML = '';
              started = true;
            }
            answerText += event.text;
            textEl.innerHTML = renderAnswerHtml(answerText);
            attachChipHandlers(msgEl);
            chatLog.scrollTop = chatLog.scrollHeight;
          } else if (event.event === 'done') {
            const c = event.citation;
            if (c) {
              const cls = c.confidence;
              citationEl.classList.add(cls);
              const icon = cls === 'high' ? 'shield-check'
                         : cls === 'medium' ? 'shield-alert'
                         : 'shield-x';
              citationEl.innerHTML = `
                <span class="inline-flex items-center gap-1">
                  <i data-lucide="${icon}" class="w-3 h-3"></i>
                  ${cls.charAt(0).toUpperCase() + cls.slice(1)} confidence
                  ${c.cited_pages && c.cited_pages.length ? ' — cited p. ' + c.cited_pages.join(', ') : ''}
                </span>`;
              if (window.lucide) window.lucide.createIcons();
            }
          }
        }
      }
    } catch (err) {
      textEl.innerHTML = '<span class="text-red-600">' + escapeHtml(String(err)) + '</span>';
    }
  }

  if (chatForm) {
    chatForm.addEventListener('submit', e => {
      e.preventDefault();
      const q = chatInput.value;
      chatInput.value = '';
      ask(q);
    });
  }

  // ─────────────────────────────────────────────────── Click-to-ask shortcuts
  document.querySelectorAll('.ask-shortcut').forEach(el => {
    el.addEventListener('click', () => {
      const q = el.dataset.q;
      if (q && chatInput) {
        chatInput.value = q;
        chatInput.focus();
      }
    });
  });

  // ─────────────────────────────────────────────────── ELI15 modal
  const modal = document.getElementById('eli15-modal');
  const modalBody = document.getElementById('eli15-body');
  const modalClose = document.getElementById('eli15-close');

  function openEli15(text) {
    modal.classList.remove('hidden');
    modal.classList.add('flex');
    modalBody.innerHTML = '<div class="text-slate-500 inline-flex items-center gap-2"><i data-lucide="loader" class="w-4 h-4 animate-spin"></i> Rewriting…</div>';
    if (window.lucide) window.lucide.createIcons();
    fetch('/api/eli15', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    })
      .then(r => r.json())
      .then(d => {
        if (d.error) {
          modalBody.innerHTML = '<span class="text-red-600">' + escapeHtml(d.error) + '</span>';
        } else {
          modalBody.innerText = d.rewritten || '';
        }
      })
      .catch(err => {
        modalBody.innerHTML = '<span class="text-red-600">' + escapeHtml(String(err)) + '</span>';
      });
  }

  function closeEli15() {
    modal.classList.add('hidden');
    modal.classList.remove('flex');
  }

  if (modalClose) modalClose.addEventListener('click', closeEli15);
  if (modal) modal.addEventListener('click', e => { if (e.target === modal) closeEli15(); });
  document.querySelectorAll('.eli15-btn').forEach(b => {
    b.addEventListener('click', () => openEli15(b.dataset.text || ''));
  });
})();
