/* Native forms and URLs remain the source of truth; no framework or duplicate cart. */
(() => {
  const root = document.documentElement;
  const read = (key, fallback) => { try { return localStorage.getItem(key) || fallback; } catch (_) { return fallback; } };
  const setView = value => {
    root.dataset.catalogView = value === 'list' ? 'list' : 'grid';
    document.querySelectorAll('[data-catalog-view]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.catalogView === root.dataset.catalogView)));
  };
  setView(read('parts:catalog-view', 'grid'));
  document.querySelectorAll('[data-catalog-view]').forEach(button => button.addEventListener('click', () => {
    setView(button.dataset.catalogView);
    try { localStorage.setItem('parts:catalog-view', root.dataset.catalogView); } catch (_) {}
  }));
  document.querySelectorAll('[data-submit-filter]').forEach(input => input.addEventListener('change', () => input.form.requestSubmit()));
  const panel = document.querySelector('.facet-panel');
  const opener = document.querySelector('[data-open-filters]');
  const backdrop = document.querySelector('.filter-backdrop');
  let previousFocus;
  const mobile = () => matchMedia('(max-width: 899px)').matches;
  const closeFilters = () => {
    document.body.classList.remove('filters-open');
    opener?.setAttribute('aria-expanded', 'false');
    panel?.removeAttribute('aria-modal');
    panel?.removeAttribute('role');
    if (backdrop) backdrop.hidden = true;
    if (previousFocus && document.contains(previousFocus)) previousFocus.focus();
  };
  opener?.addEventListener('click', () => {
    if (!mobile()) {
      document.body.classList.toggle('filters-collapsed');
      opener.setAttribute('aria-expanded', String(!document.body.classList.contains('filters-collapsed')));
      return;
    }
    previousFocus = document.activeElement;
    document.body.classList.add('filters-open');
    opener.setAttribute('aria-expanded', 'true');
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-modal', 'true');
    backdrop.hidden = false;
    panel.querySelector('button').focus();
  });
  document.querySelectorAll('[data-close-filters]').forEach(button => button.addEventListener('click', closeFilters));
  document.addEventListener('keydown', event => {
    if (!document.body.classList.contains('filters-open')) return;
    if (event.key === 'Escape') closeFilters();
    if (event.key === 'Tab') {
      const controls = [...panel.querySelectorAll('a,button,input,select,summary')].filter(e => !e.disabled && e.getClientRects().length);
      const first = controls[0], last = controls.at(-1);
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    }
  });
  matchMedia('(max-width: 899px)').addEventListener('change', closeFilters);
  if (document.querySelector('[data-product-grid]')) {
    document.querySelectorAll('[data-product-card] a[href^="/catalog/"]').forEach(link => link.addEventListener('click', () => {
      try {
        sessionStorage.setItem('parts:catalog-return', location.pathname + location.search);
        sessionStorage.setItem('parts:catalog-scroll', JSON.stringify({url:location.pathname + location.search, y:scrollY}));
      } catch (_) {}
    }));
    try {
      const saved = JSON.parse(sessionStorage.getItem('parts:catalog-scroll') || 'null');
      if (sessionStorage.getItem('parts:returning') === '1' && saved?.url === location.pathname + location.search) {
        sessionStorage.removeItem('parts:returning');
        requestAnimationFrame(() => requestAnimationFrame(() => scrollTo(0, saved.y)));
      }
    } catch (_) {}
  }
  document.querySelectorAll('[data-catalog-return]').forEach(link => {
    try {
      const url = sessionStorage.getItem('parts:catalog-return');
      if (url && /^\/catalog(?:\?|$)/.test(url)) {
        link.href = url;
        link.textContent = 'К результатам';
        link.addEventListener('click', () => sessionStorage.setItem('parts:returning','1'));
      }
    } catch (_) {}
  });
  document.addEventListener('htmx:configRequest', event => {
    if (!event.detail.elt.matches('[data-add-to-cart]')) return;
    const quantity = event.detail.elt.closest('.product-purchase')?.querySelector('input[name="qty"]');
    if (quantity && !quantity.checkValidity()) { event.preventDefault(); quantity.reportValidity(); }
  });
})();
