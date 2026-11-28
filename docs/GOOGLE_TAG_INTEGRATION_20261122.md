# Google tag on Parts.Site

- Google tag ID supplied by the site owner: `GTM-N9WWQGT2`.
- Single shared snippet: `app/templates/_google_tag.html`.
- Loaded directly after `<head>` by `base.html` (storefront, checkout, account, and admin pages) and `tg_app.html` (Telegram Mini App redirect).
- Deliberately **not** included in the printable `invoice.html`, which can contain personal and payment details.
- Do not insert the same Google tag in child templates or again through another global script.
- `app/main.py` CSP explicitly allows the Google tag loader and Google Analytics network endpoints. No other CSP permissions are widened.

## Acceptance check after deployment

1. Fetch the public homepage and `/catalog` and verify that each HTML document has exactly **one** `gtm.js?id=GTM-N9WWQGT2` script in its head.
2. Check the response CSP includes `www.googletagmanager.com` in `script-src` and Google Analytics hosts in `connect-src`.
3. Visit [Google Tag Assistant](https://tagassistant.google.com/) and connect `https://samaraparts.com/` to verify the tag fires.
4. In Google Tag Manager / Google Analytics, ensure this container is linked to the intended GA4 web data stream (Google Analytics destination). Installing a tag in the HTML by itself does not prove that data is reaching the intended Analytics property.
5. Do not place user-identifying data, order data, or prices into the `dataLayer` without a separate privacy review.
