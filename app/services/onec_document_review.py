"""Inventory command review only. This module has no transport or register writer.

Binding to actual UT metadata, draft creation, posting and ledger verification
remain separate acceptance work. A valid plan is never permission to post it.
"""
import hashlib
import json
from decimal import Decimal

from app.services.excel_prices import guid, barcode, money

FIELDS = {'operation', 'organization_id', 'warehouse_from', 'warehouse_to', 'basis', 'lines'}
LINE_FIELDS = {'sku', 'onec_id', 'barcode', 'quantity', 'unit_cost'}
OPERATIONS = {'receipt', 'transfer', 'write_off'}


def review(command, products):
    if not isinstance(command, dict) or set(command) - FIELDS:
        raise ValueError('Команда содержит неподдерживаемые поля; прямые остатки и HTTP-методы запрещены')
    operation = command.get('operation')
    if operation not in OPERATIONS:
        raise ValueError('Разрешён предпросмотр поступления, перемещения или списания')
    organization = guid(command.get('organization_id'))
    warehouse_from = guid(command.get('warehouse_from')) if operation in ('transfer', 'write_off') else None
    warehouse_to = guid(command.get('warehouse_to')) if operation in ('transfer', 'receipt') else None
    if warehouse_from and warehouse_from == warehouse_to:
        raise ValueError('Склады отправления и назначения должны различаться')
    if operation == 'receipt' and command.get('warehouse_from'):
        raise ValueError('У поступления нет склада отправления')
    if operation == 'write_off' and command.get('warehouse_to'):
        raise ValueError('У списания нет склада назначения')
    basis = command.get('basis')
    if not isinstance(basis, str) or not basis.strip() or len(basis) > 500:
        raise ValueError('Укажите проверенный документ-основание и причину')
    lines = command.get('lines')
    if not isinstance(lines, list) or not 1 <= len(lines) <= 500:
        raise ValueError('В документе должно быть 1–500 строк')
    checked, seen, seen_guids = [], set(), set()
    for line in lines:
        if not isinstance(line, dict) or set(line) - LINE_FIELDS:
            raise ValueError('Неизвестные поля строки документа')
        sku = line.get('sku')
        p = products.get(sku) if isinstance(sku, str) else None
        key = guid(line.get('onec_id'))
        if not p or not p.is_active or key != guid(p.onec_id) or sku in seen or key in seen_guids:
            raise ValueError('Номенклатура не найдена, неактивна или неоднозначна')
        seen.add(sku); seen_guids.add(key)
        code = barcode(line.get('barcode'))
        quantity = line.get('quantity')
        if isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= 100000:
            raise ValueError('Количество: целое число от 1 до 100 000 базовых единиц')
        if operation != 'receipt' and line.get('unit_cost') is not None:
            raise ValueError('Стоимость для перемещения/списания рассчитывает 1С')
        cost = str(money(line.get('unit_cost'), 'Закупка поступления')) if operation == 'receipt' else None
        checked.append(dict(sku=sku, onec_id=key, barcode=code, quantity=quantity, unit_cost=cost))
    plan = dict(operation=operation, organization_id=organization, warehouse_from=warehouse_from,
                warehouse_to=warehouse_to, basis=basis, lines=checked)
    digest = hashlib.sha256(json.dumps(plan, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return dict(plan=plan, digest=digest, executable=False, status='metadata_review_required',
                required_checks=['GUID организации и складов в 1С', 'Штрихкоды и базовые единицы 1С',
                    'Реквизиты и табличные части документа из метаданных тестовой базы',
                    'Права, версия и повторное чтение черновика',
                    'Отдельное подтверждение проведения и сверка движений регистра'])
