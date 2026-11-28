from app.services.brand_names import public_name


def test_refurbishment_label_is_replaced_with_or():
    assert public_name('Дисплей iPhone 11 OR (заменили тач и стекло)') == 'Дисплей iPhone 11 OR'
    assert public_name('Дисплей (заменен тач и стекло)') == 'Дисплей OR'
    assert public_name('Тачскрин и стекло для iPhone') == 'Тачскрин и стекло для iPhone'
