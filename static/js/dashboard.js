// Creator dashboard: range picker, product search, remove confirm, menu dismissal.
(() => {
  document.querySelectorAll('select[data-autosubmit]').forEach((sel) => {
    sel.addEventListener('change', () => sel.form.submit());
  });

  const search = document.getElementById('cd-search');
  const rows = Array.from(document.querySelectorAll('#cd-products tbody tr'));
  const none = document.getElementById('cd-no-match');
  if (search && rows.length) {
    search.addEventListener('input', () => {
      const q = search.value.trim().toLowerCase();
      let shown = 0;
      rows.forEach((row) => {
        const hit = !q || row.dataset.title.includes(q);
        row.hidden = !hit;
        if (hit) shown += 1;
      });
      if (none) none.hidden = shown > 0;
    });
  }

  document.querySelectorAll('form[data-confirm]').forEach((form) => {
    form.addEventListener('submit', (e) => {
      if (!window.confirm(form.dataset.confirm)) e.preventDefault();
    });
  });

  // Mobile nav drawer.
  const side = document.getElementById('cd-side');
  const backdrop = document.querySelector('.cd-backdrop');
  const burger = document.querySelector('[data-nav-open]');
  const setNav = (open) => {
    if (!side) return;
    side.classList.toggle('is-open', open);
    if (backdrop) backdrop.hidden = !open;
    document.body.classList.toggle('cd-nav-open', open);
    if (burger) burger.setAttribute('aria-expanded', String(open));
    if (open) { const first = side.querySelector('a'); if (first) first.focus(); } else if (burger && burger.offsetParent) burger.focus();
  };
  document.querySelectorAll('[data-nav-open]').forEach((b) => b.addEventListener('click', () => setNav(true)));
  document.querySelectorAll('[data-nav-close]').forEach((b) => b.addEventListener('click', () => setNav(false)));
  if (side) side.querySelectorAll('a').forEach((a) => a.addEventListener('click', () => setNav(false)));
  window.matchMedia('(min-width: 1101px)').addEventListener('change', (e) => { if (e.matches) setNav(false); });

  // Close any open dropdown when clicking elsewhere or pressing Escape.
  const menus = () => document.querySelectorAll('.cd-user[open], .cd-row-menu[open]');
  document.addEventListener('click', (e) => {
    menus().forEach((m) => { if (!m.contains(e.target)) m.removeAttribute('open'); });
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { setNav(false); menus().forEach((m) => m.removeAttribute('open')); }
  });
})();