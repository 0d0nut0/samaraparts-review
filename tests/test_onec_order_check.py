from app.services.onec_order_check import match_order_headers, reconcile_lines


def test_exact_site_order_marker_never_matches_another_order_number():
    headers = [{'Комментарий':'Заказ с сайта #50. Город: Самара'},
               {'Комментарий':'Заказ с сайта #5. Город: Самара'},
               {'Комментарий':'Заказ с сайта #5.', 'DeletionMark':True}]
    assert match_order_headers(headers, 5) == [headers[1]]


def test_quantity_sum_and_missing_prices_are_independent():
    expected = [dict(onec_id='goods', quantity=2, price=100)]
    result = reconcile_lines(expected, [{'Номенклатура_Key':'goods', 'Количество':2,
                                        'Цена':'0', 'Сумма':0}])
    assert result['quantity_mismatches'] == 0
    assert result['amount_mismatches'] == 1
    assert result['missing_prices'] == 1


def test_discount_and_extra_goods_are_reported():
    result = reconcile_lines([dict(onec_id='goods',quantity=2,price=100)], [
        {'Номенклатура_Key':'goods', 'Количество':2, 'Цена':100, 'Сумма':180},
        {'Номенклатура_Key':'other', 'Количество':1, 'Цена':10, 'Сумма':10}])
    assert result['quantity_mismatches'] == 1
    assert result['amount_mismatches'] == 2
