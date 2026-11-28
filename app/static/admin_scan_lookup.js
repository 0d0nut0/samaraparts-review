const form = document.querySelector('#scan');
const result = document.querySelector('#scan-result');
let requestNumber = 0;
form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const current = ++requestNumber;
    result.textContent = 'Ищем товар…';
    try {
        const query = new URLSearchParams(new FormData(form));
        const response = await fetch('/admin/api/scan?' + query);
        const data = await response.json();
        if (current !== requestNumber) return;
        if (!data.ok) {
            result.textContent = data.error || 'Поиск недоступен';
            return;
        }
        const link = document.createElement('a');
        link.href = '/admin/products/' + data.product_id;
        link.textContent = data.name;
        link.className = 'link font-bold';
        const details = document.createElement('dl');
        for (const [label, value] of [
            ['Артикул', data.sku], ['Остаток', data.stock + ' шт.'],
            ['Закупка', data.purchase], ['ОПТ', data.opt],
            ['СУПЕРОПТ', data.super_opt], ['Розница', data.retail],
            ['Защита цены', data.protected ? 'Да' : 'Нет'],
        ]) {
            const title = document.createElement('dt');
            title.textContent = label;
            const item = document.createElement('dd');
            item.textContent = value ?? '—';
            details.append(title, item);
        }
        result.replaceChildren(link, details);
    } catch (error) {
        if (current === requestNumber) result.textContent = 'Поиск недоступен. Обновите страницу и повторите.';
    } finally {
        if (current === requestNumber) {
            form.elements.code.focus();
            form.elements.code.select();
        }
    }
});
