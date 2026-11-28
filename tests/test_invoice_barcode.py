from app.services.invoice import order_barcode


def test_order_code_has_quiet_zones_and_encodes_real_id():
    barcode=order_barcode(280)
    assert barcode['value']=='00000280'
    bars=barcode['bars']
    assert len(bars)==50  # eight digits + start/stop, five bars each
    assert bars[0][0]>=10
    assert barcode['width']-(bars[-1][0]+bars[-1][1])>=10
    assert all(width in (1,3) for _,width in bars)
    assert all(x+w<nx for (x,w),(nx,_) in zip(bars,bars[1:]))


def test_unknown_or_html_order_numbers_do_not_create_barcode():
    for value in ['ОБРАЗЕЦ','<script>', '１２３', '-1', '1'*13]:
        assert order_barcode(value) is None
