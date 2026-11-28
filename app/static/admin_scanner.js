/* Keyboard-wedge scanner: scan+Enter only looks up a product.
 * Confirming receipt or writeoff always requires a separate human action.
 */
(() => {
  "use strict";

  function setup(form) {
    const scan = form.querySelector("[data-scan-code]");
    const lookup = form.querySelector("[data-scan-lookup]");
    const result = form.querySelector("[data-scan-result]");
    const article = form.querySelector('input[name="article"]');
    const city = form.querySelector('select[name="city_id"]');
    const quantity = form.querySelector('input[name="quantity"]');
    if (!scan || !lookup || !result || !article || !city) return;

    let current = 0;
    function message(text) {
      result.textContent = text;
    }
    scan.addEventListener("input", () => {
      ++current;
      article.value = "";
      message("Код ещё не проверен");
    });

    async function verify() {
      const code = scan.value.trim();
      const requestId = ++current;
      article.value = "";
      if (!code || code.length > 100) {
        message("Отсканируйте код товара (до 100 символов)");
        return;
      }
      message("Проверяем товар…");
      lookup.disabled = true;
      try {
        const params = new URLSearchParams({code, city_id: city.value});
        const response = await fetch("/admin/api/scan?" + params, {
          credentials: "same-origin", cache: "no-store",
          headers: {"Accept": "application/json"},
        });
        const data = await response.json();
        if (requestId !== current || scan.value.trim() !== code) return;
        if (!response.ok || !data.ok) {
          message(data.error || "Товар не найден");
          scan.focus();
          return;
        }
        article.value = data.sku;
        message(data.name + " · Артикул " + data.sku + " · На выбранном складе: " + data.stock + " шт. Проверьте товар и подтвердите операцию вручную.");
        if (quantity) quantity.focus();
      } catch (_) {
        if (requestId === current) message("Не удалось связаться с сайтом. Повторите поиск.");
      } finally {
        lookup.disabled = false;
      }
    }

    scan.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        event.stopPropagation();
        verify();
      }
    });
    lookup.addEventListener("click", verify);
    city.addEventListener("change", () => {
      if (article.value) {
        article.value = "";
        message("Склад изменился. Отсканируйте или проверьте товар ещё раз.");
      }
    });
  }

  document.querySelectorAll("form[data-scanner-form]").forEach(setup);
})();
