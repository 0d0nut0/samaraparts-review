# Фотографии стёкол Remax — 16 ноября 2026

Обработаны исходные фотографии реальной упаковки и защитного покрытия. Использован встроенный редактор image_gen: увеличение детализации и размера товара в кадре, белый фон, удаление надписей с моделью телефона. Это обработанные фотографии, а не исходные снимки производителя без изменений. Исходники сохранены отдельно; заводские серии и исполнение не заменяются.

| Серия / исполнение | Товаров | Общий снимок |
| --- | ---: | --- |
| GL-27 Clear | 39 | Обычное прозрачное стекло, сине-красная упаковка |
| GL-27 Privacy | 19 | Антишпион, зелёная упаковка из пользовательского примера |
| GL-83 | 15 | Corning HD, оранжевая упаковка |
| GL-86 | 10 | AR, зелёно-белая упаковка |
| GL-35 Private Emperor | 2 | Чёрно-золотая упаковка с львом |
| YT-01 / UT-01 | 5 | Naked 001, чёрное покрытие с голубой маркировкой |
| WL-03 | 1 | Future Privacy, белая упаковка NANO |
| **Всего** | **91** | **7 отдельных файлов** |

## Привязки и источники

Все привязки заданы явно по артикулу в `deploy/catalog_photos.json`. Поля `family`, `series`, `variant` разделяют обычное стекло, антишпион и остальные серии. `device: null` означает, что само изображение не привязано к телефону; название и совместимость товара сохраняются в карточке. Замена файла одного семейства не меняет соседние серии. Новые фотографии находятся в `app/static/images/catalog/` и имеют имена по контрольной сумме содержимого.

Источники и контрольные суммы исходных снимков записаны в каждой привязке. В частности:

- GL-27, GL-83, GL-86 и WL-03: [каталог производителя Remax](https://remaxglo.com/en/products/protection/).
- GL-35: [точная серия Private Emperor у ISA](https://www.isa-access.ru/catalog/iphone_15_pro_max/zashchitnoe_steklo_dlya_iphone_15_pro_max_9d_private_emperor_series_gl_35_remax/), а не другая упаковка с таким же номером.
- YT-01: [фотография Naked 001 у Сотовик-М](https://sotovikm.ru/aksessuary/aksessuary-dlya-mobilnyh/aksessuary-dlya-apple/stekla-protivoudarnye-dlya-apple/stekla-protivoudarnye-dlya-apple-iphone-17/steklo-zaschitnoe-remax-dlya-apple-iphone-17-yt-01-0-15-mm-anti-otpechatki-3d-cvet-prozrachnyy/). Соответствие YT-01 / UT-01 подтверждено [карточкой поставщика MASTER-MOBILE](https://master-mobile.ru/catalog/aksessuary_dlya_telefonov/zashchitnye_plenki_i_stekla_1/86314/); у [производителя](https://remaxglo.com/en/products/protection/1156/) серия названа UT-01. Не смешивается с UT-01 Privacy.

Код цен, 1С, названия, остатки и база товаров не изменяются этой таблицей. Ручная фотография сотрудника сохраняет существующий приоритет над резервной фотографией из таблицы.

## Запросы редактору

Встроенный режим редактирования, локальные исходники переданы как изображения. Промпты приведены полностью для воспроизводимости замысла; повторная генерация не обязана дать побитово тот же файл.

### gl27-privacy

Use case: precise-object-edit. This is a careful restoration/edit of a real manufacturer's product packaging photograph for an online store, NOT a new packaging design. Improve resolution, sharpness, clean edges, neutral lighting and white balance. Center the SINGLE complete package, including its hanging tab, on a clean solid white square canvas; package height about 84% of the frame, comfortable margin on every side. Keep the same real packaging, material, proportions, colours, graphics, Chinese and English lettering and genuine Remax brand exactly as in the reference. Do not invent claims or change the glass type or its series. Remove ONLY ALL phone-specific compatibility information: the phone model, iPhone/iPH model number, Pro/Max/Plus designation and any phone screen size. Inpaint the phone-model sticker/badge with matching plain packaging background, no compatibility text remaining, no ugly smear. Keep GL-27/GL-83/GL-86 series designation intact; that is the glass series, not a phone model. No store watermarks, no extra logos, no labels or captions outside the package. No extra objects or loose glass; this photo is of the package only. Final: a crisp high resolution faithful product photo, suitable for sharing only among phone variants of this exact glass series/subtype.
Image 1 is the user's EDIT TARGET: green Remax GL-27 Privacy / anti-spy Medicine packaging, small in a white field. Image 2 is a higher-resolution photograph of the same authentic GREEN GL-27 Privacy packaging as a DETAIL reference, to recover detail faithfully. Keep the front-on package presentation of Image 1, enlarge its actual product within the canvas, keep all GREEN anti-spy branding. The round phone model badge near the top right must become blank. Do not turn this into red/blue clear-glass packaging.

### gl27-clear

Use case: precise-object-edit. This is a careful restoration/edit of a real manufacturer's product packaging photograph for an online store, NOT a new packaging design. Improve resolution, sharpness, clean edges, neutral lighting and white balance. Center the SINGLE complete package, including its hanging tab, on a clean solid white square canvas; package height about 84% of the frame, comfortable margin on every side. Keep the same real packaging, material, proportions, colours, graphics, Chinese and English lettering and genuine Remax brand exactly as in the reference. Do not invent claims or change the glass type or its series. Remove ONLY ALL phone-specific compatibility information: the phone model, iPhone/iPH model number, Pro/Max/Plus designation and any phone screen size. Inpaint the phone-model sticker/badge with matching plain packaging background, no compatibility text remaining, no ugly smear. Keep GL-27/GL-83/GL-86 series designation intact; that is the glass series, not a phone model. No store watermarks, no extra logos, no labels or captions outside the package. No extra objects or loose glass; this photo is of the package only. Final: a crisp high resolution faithful product photo, suitable for sharing only among phone variants of this exact glass series/subtype.
Image 1 is the EDIT TARGET: BLUE/RED Remax GL-27 CLEAR standard glass package. Keep this exact blue/red clear-glass packaging, not the green Privacy package. Blank the round iPH 16 Pro Max phone-compatibility badge at the top right. Keep the GL-27 series mark at top left, genuine Remax logo and existing packaging graphics.

### gl83

Use case: precise-object-edit. This is a careful restoration/edit of a real manufacturer's product packaging photograph for an online store, NOT a new packaging design. Improve resolution, sharpness, clean edges, neutral lighting and white balance. Center the SINGLE complete package, including its hanging tab, on a clean solid white square canvas; package height about 84% of the frame, comfortable margin on every side. Keep the same real packaging, material, proportions, colours, graphics, Chinese and English lettering and genuine Remax brand exactly as in the reference. Do not invent claims or change the glass type or its series. Remove ONLY ALL phone-specific compatibility information: the phone model, iPhone/iPH model number, Pro/Max/Plus designation and any phone screen size. Inpaint the phone-model sticker/badge with matching plain packaging background, no compatibility text remaining, no ugly smear. Keep GL-27/GL-83/GL-86 series designation intact; that is the glass series, not a phone model. No store watermarks, no extra logos, no labels or captions outside the package. No extra objects or loose glass; this photo is of the package only. Final: a crisp high resolution faithful product photo, suitable for sharing only among phone variants of this exact glass series/subtype.
Image 1 is the EDIT TARGET: ORANGE Remax GL-83 Corning HD package. Keep this exact orange GL-83 packaging and its existing English Corning text. Blank the small round iPH 15 Pro phone-model badge near the top right. Keep GL-83 at top left and Remax branding; no invented glass or phone imagery.

### gl86

Use case: precise-object-edit. This is a careful restoration/edit of a real manufacturer's product packaging photograph for an online store, NOT a new packaging design. Improve resolution, sharpness, clean edges, neutral lighting and white balance. Center the SINGLE complete package, including its hanging tab, on a clean solid white square canvas; package height about 84% of the frame, comfortable margin on every side. Keep the same real packaging, material, proportions, colours, graphics, Chinese and English lettering and genuine Remax brand exactly as in the reference. Do not invent claims or change the glass type or its series. Remove ONLY ALL phone-specific compatibility information: the phone model, iPhone/iPH model number, Pro/Max/Plus designation and any phone screen size. Inpaint the phone-model sticker/badge with matching plain packaging background, no compatibility text remaining, no ugly smear. Keep GL-27/GL-83/GL-86 series designation intact; that is the glass series, not a phone model. No store watermarks, no extra logos, no labels or captions outside the package. No extra objects or loose glass; this photo is of the package only. Final: a crisp high resolution faithful product photo, suitable for sharing only among phone variants of this exact glass series/subtype.
Image 1 is the EDIT TARGET: dark TEAL/GREEN and white Remax GL-86 AR package with the large existing AR symbol. Keep that exact AR package, not the lime-green GL-27 Privacy package. Blank the round iPH 15 Pro phone-model badge near the top right. Keep GL-86 at top left, Remax and large AR branding.

### gl35

Use case: precise-object-edit. Edit the supplied REAL Remax GL-35 Private Emperor 9D product photograph. Create a faithful, sharper high-resolution catalog photograph showing ONLY the actual LEFT black-and-gold retail BOX from the reference, including its hanging tab. Remove all loose glass, wipes, stickers, cloth and accessories outside that box from the composition. Keep the box's slight three-quarter angle and exact proportions; center it on a clean pure WHITE square canvas with the box about 84% of frame height. Preserve the real REMAX branding, the lion graphic, gold typography, GL-35 series mark and existing packaging artwork. Do not change it to the newer Lion King packaging. Remove/blank any phone-specific model/compatibility or inch-size sticker remaining on the BOX by matching the surrounding packaging. GL-35 and 9D are the product series/type and MUST remain. No invented features, no redesigned packaging, no store watermark, no phone, no extra captions. Improve definition, edges, neutral lighting only; retain authentic label text instead of inventing new lettering.

### yt01

Use case: precise-object-edit. Carefully restore/upscale this real Remax Naked 001 ultra-thin glass protective cover/product photograph. Keep the exact single BLACK product/cover with CYAN 001 lettering and small genuine Remax brand panel from the reference; do not turn it into a box or invent a bottle graphic. Improve clarity, lighting and edge definition. Enlarge the complete existing object to about 84% of the height of a pure WHITE square canvas, centered, with comfortable clean margins. Preserve the exact original shape, material, cyan 001 graphic and brand. The large 001 is the product series, NOT a phone number, and MUST remain. Keep the words 'Naked 001 Ultra-Thin High-Definition Tempered Glass' as in the reference. Remove ONLY any small phone-compatibility text at the very bottom/edge, such as an iPhone model, Pro/Max, screen size, by matching the surrounding BLACK material. No phone-specific labels should remain. No additional phone, loose glass, accessories, logos or store watermarks. This is a faithful edit of a real product photo for reuse across the same series, not a new packaging design.

### wl03

Use case: precise-object-edit. Restore and improve this real Remax WL-03 Future Series Privacy screen protector retail package photograph. Keep the exact WHITE and BLACK package with large NANO, 3D, WL-03, PROTECT PRIVACY lettering, all existing original graphics and Remax branding; retain the original slight three-quarter view. Remove ONLY the top-right phone compatibility badge reading iPh15 Pro Max 6.7 (and any other phone model/screen-size label). Inpaint that area with plain matching white packaging; no ugly smear and no model text remaining. WL-03 and 3D are the product series/features and MUST remain. Center one complete real package including hanging tab on a pure WHITE square canvas, about 84% of the frame height. Enhance sharpness, edges, neutral lighting and resolution faithfully. Do not invent labels, product claims, accessories, loose glass, phones, store watermarks or a new package.


## Готовые файлы

- [gl27-clear](../app/static/images/catalog/fb6ade99ddd2b3d4ee458fb8.png) — 1254 × 1254 px.
- [gl27-privacy](../app/static/images/catalog/0e5cb0882d20a794cf93a94b.png) — 1254 × 1254 px.
- [gl35](../app/static/images/catalog/75681f5ad45e9aacffb9de33.png) — 1254 × 1254 px.
- [gl83](../app/static/images/catalog/dcec081c6f946ace63735d79.png) — 1254 × 1254 px.
- [gl86](../app/static/images/catalog/4f3af5d0a22e23828d4c9b21.png) — 1254 × 1254 px.
- [wl03](../app/static/images/catalog/4358ac70d9714ff6c71f0edb.png) — 1254 × 1254 px.
- [yt01](../app/static/images/catalog/02ee22034c1202e9d8df06dd.png) — 1254 × 1254 px.

## Проверка локальной версии

577 автоматических тестов пройдены; один тест POSIX shell пропущен на Windows. На запущенном локальном сайте проверены все 91 страница товара, все 91 карточка фильтра «С фото» на четырёх страницах и семь отдаваемых файлов по контрольным суммам. База товаров, цены и остатки до и после перезапуска совпали по контрольным суммам. Результаты относятся к локальной версии.
