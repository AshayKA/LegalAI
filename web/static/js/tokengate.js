/* Catalyst LegalAI — token pre-flight gate.
 *
 * Before an AI action, call:
 *   if (!(await TokenGate.confirm('review'))) return;      // flat cost
 *   if (!(await TokenGate.confirm('ocr', {pages: 3}))) return;
 *   if (!(await TokenGate.confirm('translate', {words: 2500}))) return;
 *
 * Shows the estimate popup ("Proceed (X tokens)"), or an "Add Credits" prompt
 * if the balance is too low. Unlimited accounts pass straight through.
 * After a successful action, update the header with TokenGate.setBalance(n).
 */
(function () {
  var T = window.TOKENS || { costs: {}, balance: 0, unlimited: true, low: 15 };

  function cost(feature, opts) {
    opts = opts || {};
    var c = T.costs || {};
    // Callers that already know the exact figure (the Vault works it out from
    // how many pages actually need AI) can pass it straight through.
    if (typeof opts.tokens === 'number') return opts.tokens;
    if (feature === 'ocr') return Math.max(1, opts.pages || 1) * (c.ocr_per_page || 4);
    if (feature === 'clone') return Math.max(1, opts.pages || 1) * (c.clone_per_page || 15);
    if (feature === 'vault') return Math.max(1, opts.docs || 1) * (c.vault_index || 3)
      + Math.max(0, opts.ocrPages || 0) * (c.vault_ocr_per_page || 4);
    if (feature === 'translate') return Math.max(1, Math.ceil((opts.words || 500) / 1000)) * (c.translate_per_1000_words || 10);
    return c[feature] || 0;
  }
  function fmt(n) { return n + ' token' + (n === 1 ? '' : 's'); }

  var resolver = null;
  function els() {
    return {
      modal: document.getElementById('tokenModal'),
      title: document.getElementById('tkTitle'),
      body: document.getElementById('tkBody'),
      proceed: document.getElementById('tkProceed'),
      cancel: document.getElementById('tkCancel'),
    };
  }
  function close(v) {
    var e = els();
    if (e.modal) { e.modal.classList.add('hidden'); e.modal.classList.remove('flex'); }
    if (resolver) { var r = resolver; resolver = null; r(v); }
  }

  window.TokenGate = {
    cost: cost,
    setBalance: function (n) {
      if (typeof n !== 'number') return;
      T.balance = n;
      var a = document.getElementById('sbBalanceNum'); if (a) a.textContent = n;
      var m = document.getElementById('mBalanceNum'); if (m) m.textContent = n;
    },
    confirm: function (feature, opts) {
      opts = opts || {};
      return new Promise(function (resolve) {
        if (T.unlimited) { resolve(true); return; }
        var need = cost(feature, opts);
        if (need <= 0) { resolve(true); return; }
        var e = els();
        if (!e.modal) { resolve(true); return; }
        resolver = resolve;
        e.cancel.onclick = function () { close(false); };
        var approx = (feature === 'ocr' || feature === 'translate' || feature === 'vault');
        if (T.balance < need) {
          e.title.textContent = 'Not enough tokens';
          e.body.innerHTML = 'This action needs <b>' + fmt(need) + '</b>, but you have <b>' + fmt(T.balance) + '</b>.<br>Add credits to continue.';
          e.proceed.innerHTML = '<i data-lucide="plus" class="w-4 h-4"></i> Add Credits';
          e.proceed.onclick = function () { window.location.href = '/wallet'; };
        } else {
          e.title.textContent = 'Estimated credit usage';
          e.body.innerHTML = 'This action will use ' + (approx ? 'approximately ' : '') + '<b>' + fmt(need) + '</b>.<br>'
            + (opts.note ? '<span class="text-slate-400">' + opts.note + '</span><br>' : '')
            + '<span class="text-slate-400">Balance: ' + fmt(T.balance) + (approx ? ' · actual may vary slightly by size' : '') + '</span>';
          e.proceed.innerHTML = '<i data-lucide="check" class="w-4 h-4"></i> Proceed (' + need + ' tokens)';
          e.proceed.onclick = function () { close(true); };
        }
        e.modal.classList.remove('hidden'); e.modal.classList.add('flex');
        if (window.lucide) lucide.createIcons();
      });
    }
  };
})();
