from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.test import TestCase

from .dedup import dedup_key
from .importing import foreign_part, import_rows
from .models import BankExportFiles, BankSource, PlaceCategoryMapping, Transaction
from .tasks import process_statement_import
from .testing import create_account, create_category, create_currency, create_transaction, create_user

DAY = date(2026, 10, 20)


class ImportRowsTests(TestCase):
    def setUp(self):
        self.user = create_user()
        self.aud = create_currency('AUD')
        self.usd = create_currency('USD')
        self.kzt = create_currency('KZT')
        self.account = create_account(self.user, self.aud)
        self.account.account_number = 'AU01'
        self.account.save()
        self.usd_account = create_account(self.user, self.usd, name='USD card')
        self.usd_account.account_number = 'US01'
        self.usd_account.save()
        self.food = create_category(self.user, 'Еда')
        source = BankSource.objects.create(code='test', name='Test bank')
        self.statement = BankExportFiles.objects.create(user=self.user, source=source, s3_file_key='statement/x')

    def row(self, amount, description='Shop', on=DAY, **extra):
        return {
            'real_date': on, 'trans_date': on, 'account_id': 'AU01', 'place': '', 'description': description,
            'amount': amount, 'type': 'income' if amount and amount > 0 else 'expense', **extra,
        }

    def run_import(self, *rows):
        return import_rows(self.statement, {}, list(rows))

    def test_rows_become_transactions_in_the_account_currency(self):
        result = self.run_import(self.row(-10), self.row(500))
        spent, earned = Transaction.objects.order_by('amount')
        self.assertEqual((result.created, result.skipped, result.errors), (2, 0, []))
        self.assertEqual((spent.amount, spent.transaction_type, spent.comment, spent.statement_import),
                         (Decimal('-10'), 'expense', 'Shop', self.statement))
        self.assertEqual((earned.amount, earned.transaction_type), (Decimal('500'), 'income'))

    def test_second_import_of_the_same_file_adds_nothing(self):
        rows = [self.row(-10), self.row(-12)]
        self.run_import(*rows)
        result = self.run_import(*rows)
        self.assertEqual((result.created, result.skipped, result.errors, Transaction.objects.count()), (0, 2, [], 2))

    def test_two_equal_rows_are_two_transactions(self):
        self.run_import(self.row(-10), self.row(-10))
        self.run_import(self.row(-10), self.row(-10), self.row(-10))   # a longer file with the same day
        self.assertEqual(Transaction.objects.count(), 3)

    def test_a_row_entered_by_hand_is_adopted(self):
        by_hand = create_transaction(self.account, -10, DAY - timedelta(days=5), category=self.food)
        result = self.run_import(self.row(-10))
        by_hand.refresh_from_db()
        self.assertEqual((result.adopted, result.created, Transaction.objects.count()), (1, 0, 1))
        self.assertEqual((by_hand.dedup_key, by_hand.statement_import, by_hand.category),
                         (dedup_key(DAY, DAY, Decimal('-10'), 'Shop'), self.statement, self.food))

    def test_nothing_is_adopted_when_the_choice_is_not_obvious(self):
        create_transaction(self.account, -10, DAY)
        create_transaction(self.account, -10, DAY - timedelta(days=1))
        self.assertEqual(self.run_import(self.row(-10)).created, 1)

    def test_a_row_outside_the_window_is_not_adopted(self):
        create_transaction(self.account, -10, DAY - timedelta(days=6))
        self.assertEqual(self.run_import(self.row(-10)).created, 1)

    def test_a_row_left_for_the_owner_is_not_adopted(self):
        unsorted = create_transaction(self.account, -10, DAY)
        Transaction.objects.filter(pk=unsorted.pk).update(legacy_state='manual:currency')
        result = self.run_import(self.row(-10))
        self.assertEqual((result.created, result.adopted, Transaction.objects.count()), (1, 0, 2))

    def test_nothing_is_imported_before_the_history_is_migrated(self):
        old = create_transaction(self.account, -10, DAY)
        Transaction.objects.filter(pk=old.pk).update(legacy_state=None)
        with self.assertRaisesMessage(ValueError, 'run migrate_ledger first'):
            self.run_import(self.row(-10))
        self.assertEqual(Transaction.objects.count(), 1)

    def test_unmigrated_history_of_another_user_does_not_block_the_import(self):
        stranger = create_account(create_user('other'), self.aud)
        old = create_transaction(stranger, -10, DAY)
        Transaction.objects.filter(pk=old.pk).update(legacy_state=None)
        self.assertEqual(self.run_import(self.row(-10)).created, 1)

    def test_row_without_date_or_amount_goes_to_errors(self):
        result = self.run_import(self.row(-10, on=None), self.row(None), self.row(-12))
        self.assertEqual((result.created, result.skipped, len(result.errors)), (1, 2, 2))

    def test_row_for_an_unknown_account_goes_to_errors(self):
        result = self.run_import(self.row(-10, account_id='nope'))
        self.assertEqual((result.created, len(result.errors)), (0, 1))

    def test_purchase_in_another_currency_keeps_the_merchant_amount(self):
        self.run_import(self.row(-65, account_id='US01', currency='AUD-USD', rate=Decimal('0.65')))
        tx = Transaction.objects.get()
        self.assertEqual((tx.account, tx.amount, tx.foreign_amount, tx.foreign_currency),
                         (self.usd_account, Decimal('-65'), Decimal('-100.00'), self.aud))

    def test_unusable_rate_leaves_foreign_empty(self):
        for rate in (None, 0, 'x'):
            self.assertEqual(foreign_part(Decimal('-65'), 'AUD-USD', rate, self.usd), (None, None))
        self.assertEqual(foreign_part(Decimal('-65'), None, Decimal('1'), self.usd), (None, None))
        self.assertEqual(foreign_part(Decimal('-65'), 'USD-USD', Decimal('1'), self.usd), (None, None))
        self.assertEqual(foreign_part(Decimal('-65'), 'AUD-KZT', Decimal('300'), self.kzt), (None, None))
        self.assertEqual(foreign_part(Decimal('-45000'), 'USD-KZT', Decimal('0.002'), self.kzt),
                         (Decimal('-90.00'), self.usd))

    def test_transfer_row_becomes_a_transfer_in_transit(self):
        self.run_import(self.row(-100, type='transfer', to_account='KZ00'))
        tx = Transaction.objects.get()
        self.assertEqual((tx.transaction_type, tx.transfer.legs.count(), tx.transfer.note),
                         ('transfer', 1, 'на счёт KZ00'))

    def test_category_rule_applies_to_expenses_only(self):
        PlaceCategoryMapping.objects.create(user=self.user, place_keyword='Shop', category=self.food)
        self.run_import(self.row(-10, place='Shop'), self.row(10, place='Shop'))
        self.assertEqual([tx.category for tx in Transaction.objects.order_by('amount')], [self.food, None])

    def test_settlement_in_another_currency_than_the_account_leaves_foreign_empty(self):
        self.assertEqual(foreign_part(Decimal('-45000'), 'AUD-USD', Decimal('0.65'), self.kzt), (None, None))

    def test_amounts_are_rounded_to_cents_before_equal_lines_are_numbered(self):
        result = self.run_import(self.row(Decimal('-10.001')), self.row(Decimal('-10.002')))
        self.assertEqual((result.created, result.skipped, Transaction.objects.count()), (2, 0, 2))

    def test_incoming_transfer_names_the_source_account(self):
        self.run_import(self.row(100, type='transfer', to_account='KZ00'))
        self.assertEqual(Transaction.objects.get().transfer.note, 'со счёта KZ00')

    def test_a_row_dated_after_the_line_is_adopted_within_the_window(self):
        create_transaction(self.account, -10, DAY + timedelta(days=5))
        create_transaction(self.account, -12, DAY + timedelta(days=6))
        result = self.run_import(self.row(-10), self.row(-12))
        self.assertEqual((result.adopted, result.created), (1, 1))

    def test_task_loads_rows_of_the_header_account_and_writes_the_note(self):
        BankSource.objects.filter(pk=self.statement.source_id).update(parser='Fake')
        rows = [self.row(-10), self.row(-12)]
        for row in rows:
            del row['account_id']
        header = {'account_number': 'AU01', 'currency': 'AUD'}
        parser = mock.Mock(return_value=mock.Mock(parse=lambda: {'header': header, 'transactions': rows}))
        with (mock.patch('money.tasks.get_s3_client'),
              mock.patch.dict('money.tasks.PARSER_MAP', {'Fake': parser}),
              mock.patch('money.tasks.start_categorization')):
            process_statement_import.apply(args=['bucket', self.statement.id])
        self.statement.refresh_from_db()
        self.assertEqual(self.account.transaction_set.count(), 2)
        self.assertEqual(self.statement.notes,
                         'New transactions: 2. Matched to existing: 0. Skipped duplicates: 0.')
