const cartPage = document.querySelector('#cart-content').parentElement;
cartPage.addEventListener('cartUpdated', () => refreshCartCount());
cartPage.addEventListener('htmx:afterRequest', ({detail}) => {
    if (detail.failed && detail.target?.id === 'cart-content') {
        toast('Не удалось обновить корзину. Попробуйте ещё раз.', null, 'error');
    }
});
