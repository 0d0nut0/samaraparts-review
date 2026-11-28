(() => {
  const selector = document.getElementById('price-source-mode');
  if (!selector) return;
  const update = () => document.querySelectorAll('[data-price-source]').forEach(group => {
    const active = group.dataset.priceSource === selector.value;
    group.hidden = !active;
    group.querySelectorAll('input').forEach(input => { input.disabled = !active; });
  });
  selector.addEventListener('change', update);
  update();
})();
