from run_onec_sync import backup_changes


def test_unchanged_exchange_does_not_create_another_full_backup():
    snapshot = {'products': {1: {'id': 1, 'price_opt': 200}}, 'stocks': {}}
    assert backup_changes(snapshot, snapshot) == {}


def test_backup_captures_old_values_and_new_ids_without_copying_unchanged_rows():
    before = {'stocks': {1: {'id':1,'quantity':7}, 2: {'id':2,'quantity':3}}}
    after = {'stocks': {1: {'id':1,'quantity':4}, 2: {'id':2,'quantity':3}, 3: {'id':3,'quantity':1}}}
    assert backup_changes(before, after) == {'stocks': {
        'before':[{'id':1,'quantity':7}], 'created_ids':[3]}}
