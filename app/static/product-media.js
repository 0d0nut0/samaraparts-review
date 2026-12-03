(() => {
  'use strict';
  document.querySelectorAll('[data-product-gallery]').forEach(gallery => {
    const image = gallery.querySelector('[data-product-main-image]');
    if (!image) return;
    const missing = () => {
      gallery.classList.add('is-empty');
      image.closest('[data-gallery-link]').hidden = true;
      gallery.querySelector('[data-photo-caption]').hidden = true;
      gallery.querySelector('[data-photo-fallback]').hidden = false;
    };
    image.addEventListener('error', missing, {once:true});
    if (image.complete && !image.naturalWidth) missing();
  });
  document.querySelectorAll('[data-product-thumbnail-image]').forEach(image => {
    const missing = () => { image.closest('li').hidden = true; };
    image.addEventListener('error', missing, {once:true});
    if (image.complete && !image.naturalWidth) missing();
  });
})();
