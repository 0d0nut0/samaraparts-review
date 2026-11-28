/* Progressive enhancements: every link and form also works without JavaScript. */
(() => {
    const desktop = matchMedia('(min-width: 768px)');
    document.querySelectorAll('[data-filter-panel]').forEach(panel => {
        const adapt = () => { panel.open = desktop.matches || panel.dataset.active === 'true'; };
        adapt();
        desktop.addEventListener('change', adapt);
    });

    const menus = [...document.querySelectorAll('[data-catalog-menu]')];
    document.addEventListener('pointerdown', event => {
        menus.forEach(menu => { if (!menu.contains(event.target)) menu.open = false; });
    });
    document.addEventListener('keydown', event => {
        if (event.key !== 'Escape') return;
        menus.forEach(menu => {
            if (menu.open) { menu.open = false; menu.querySelector('summary').focus(); }
        });
    });
    menus.forEach(menu => menu.querySelectorAll('a').forEach(link => {
        link.addEventListener('click', () => { menu.open = false; });
    }));

    const dialog = document.querySelector('[data-photo-dialog]');
    if (!dialog || typeof dialog.showModal !== 'function') return;
    let opener;
    document.querySelectorAll('[data-gallery-link]').forEach(link => {
        link.addEventListener('click', event => {
            event.preventDefault();
            opener = link;
            dialog.querySelector('img').src = link.href;
            dialog.showModal();
        });
    });
    dialog.addEventListener('click', event => { if (event.target === dialog) dialog.close(); });
    dialog.addEventListener('close', () => { if (opener) opener.focus(); });
})();
