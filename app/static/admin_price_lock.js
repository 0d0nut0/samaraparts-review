// Progressive enhancement: normal POST still works without JavaScript.
document.addEventListener('submit', async (event) => {
  const form = event.target.closest('form[data-price-lock]');
  if (!form) return;
  event.preventDefault();
  const button = form.querySelector('[data-price-lock-button]');
  if (!button || button.disabled) return;
  button.disabled = true;
  try {
    const response = await fetch(form.action, {
      method: 'POST',
      body: new FormData(form),
      credentials: 'same-origin',
      headers: {'Accept': 'application/json'}
    });
    if (!response.ok || response.redirected) throw new Error('HTTP ' + response.status);
    const data = await response.json();
    button.textContent = data.locked ? '🔒 Защищено' : '🔓 Автообновление';
    button.title = data.message;
    button.setAttribute('aria-label', data.locked ? 'Разблокировать цены' : 'Защитить цены');
  } catch (error) {
    alert('Замок не переключился. Обновите страницу и попробуйте снова.');
  } finally {
    button.disabled = false;
  }
});
