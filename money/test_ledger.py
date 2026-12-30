from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

from django.core.management import CommandError, call_command
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase

from .dedup import dedup_key
from .ledger_migration import migrate
from .models import BankExportFiles, BankSource, ExchangeRate, IncomeCategory, Transaction, Transfer
from .testing import create_account, create_category, create_currency, create_transaction, create_user
from .transfers import TransferError, link, mark, unlink

DAY = date(2026, 10, 20)


class LedgerTestCase(TestCase):
    def setUp(self):
        self.user = create_user()
        self.aud = create_currency('AUD')
        self.account = create_account(self.user, self.aud)
        self.savings = create_account(self.user, self.aud, name='Savings')


class SchemaTests(LedgerTestCase):

    def test_dedup_key_is_unique_per_account_and_empty_keys_do_not_collide(self):
        first = create_transaction(self.account, -10, DAY)
        second = create_transaction(self.account, -11, DAY)
        other = create_transaction(self.savings, -10, DAY)
        Transaction.objects.filter(pk__in=[first.pk, other.pk]).update(dedup_key='k')  # different accounts: allowed
        with self.assertRaises(IntegrityError), transaction.atomic():
            Transaction.objects.filter(pk=second.pk).update(dedup_key='k')

    def test_account_with_transactions_cannot_be_deleted(self):
        create_transaction(self.account, -10, DAY)
        with self.assertRaises(ProtectedError):
            self.account.delete()


class DedupKeyTests(TestCase):
    def test_key_is_stable_and_depends_on_every_part(self):
        key = dedup_key(DAY, DAY, Decimal('-10.5'), 'Shop')
        self.assertEqual(len(key), 64)
        self.assertEqual(key, dedup_key(DAY, DAY, Decimal('-10.50'), 'Shop'))
        self.assertEqual(key, dedup_key(DAY, DAY, Decimal('-10.5'), 'Shop', nth=1))
        others = [dedup_key(DAY + timedelta(1), DAY, Decimal('-10.5'), 'Shop'), dedup_key(DAY, DAY + timedelta(1), Decimal('-10.5'), 'Shop'),
                  dedup_key(DAY, DAY, Decimal('-10.51'), 'Shop'), dedup_key(DAY, DAY, Decimal('-10.5'), 'Shop 2'),
                  dedup_key(DAY, DAY, Decimal('-10.5'), 'Shop', nth=2)]
        self.assertEqual(len({key, *others}), 6)

    def test_a_description_cannot_imitate_a_repeat(self):
        self.assertNotEqual(dedup_key(DAY, DAY, Decimal('-10.5'), 'Shop#2'), dedup_key(DAY, DAY, Decimal('-10.5'), 'Shop', nth=2))
        self.assertNotEqual(dedup_key(DAY, DAY, Decimal('-10.5'), '2|Shop'), dedup_key(DAY, DAY, Decimal('-10.5'), 'Shop', nth=2))


class TransferTests(LedgerTestCase):
    def setUp(self):
        super().setUp()
        self.food = create_category(self.user, 'Food')

    def test_link_makes_one_transfer_of_two_legs(self):
        out = create_transaction(self.account, -100, DAY, category=self.food)
        into = create_transaction(self.savings, 100, DAY, transaction_type='income')
        transfer = link(out, into)
        self.assertEqual(list(transfer.legs.order_by('amount')), [out, into])
        for leg in transfer.legs.all():
            self.assertEqual((leg.transaction_type, leg.category, leg.income_category), ('transfer', None, None))

    def test_link_reuses_a_transfer_in_transit(self):
        out = create_transaction(self.account, -100, DAY)
        waiting = mark(out)
        self.assertEqual(link(out, create_transaction(self.savings, 100, DAY)), waiting)
        self.assertEqual(Transfer.objects.count(), 1)

    def test_link_keeps_the_outgoing_transfer_of_two_in_transit(self):
        out, into = create_transaction(self.account, -100, DAY), create_transaction(self.savings, 100, DAY)
        kept = mark(out)
        mark(into)
        self.assertEqual(link(out, into), kept)
        self.assertEqual(list(Transfer.objects.all()), [kept])
        self.assertEqual(kept.legs.count(), 2)

    def test_link_refuses_wrong_pairs(self):
        out, into = create_transaction(self.account, -100, DAY), create_transaction(self.savings, 100, DAY)
        cases = [(into, out), (out, create_transaction(self.account, 100, DAY)),
                 (out, create_transaction(create_account(create_user('other'), self.aud), 100, DAY))]
        for pair in cases:
            with self.assertRaises(TransferError):
                link(*pair)
        link(out, into)
        with self.assertRaises(TransferError):
            link(out, create_transaction(self.savings, 101, DAY))
        with self.assertRaises(TransferError):
            mark(out)

    def test_unlink_returns_types_by_sign(self):
        out, into = create_transaction(self.account, -100, DAY), create_transaction(self.savings, 100, DAY)
        unlink(link(out, into))
        out.refresh_from_db()
        into.refresh_from_db()
        self.assertEqual((out.transaction_type, into.transaction_type, out.transfer, Transfer.objects.count()),
                         ('expense', 'income', None, 0))


class LedgerMigrationTests(TestCase):
    def setUp(self):
        self.user = create_user()
        self.usd_cur, self.aud_cur, self.kzt_cur = (create_currency(code) for code in ('USD', 'AUD', 'KZT'))
        self.usd = create_account(self.user, self.usd_cur, name='usd')
        self.aud = create_account(self.user, self.aud_cur, name='aud')
        self.kzt = create_account(self.user, self.kzt_cur, name='kzt')
        self.kzt2 = create_account(self.user, self.kzt_cur, name='kzt2')
        self.salary = IncomeCategory.objects.create(user=self.user, name='Salary')
        self.statement = BankExportFiles.objects.create(
            user=self.user, source=BankSource.objects.create(name='Bank', code='bank'))

    def old(self, account, amount, currency, original_amount, original_currency, on=DAY, **fields):
        """A row as the old code left it; bulk_create skips save(), which would recompute the amounts."""
        values = {'transaction_type': 'expense', 'comment': '', **fields}
        return Transaction.objects.bulk_create([Transaction(
            user=account.user, account=account, date=on, date_processing=on, amount=amount, currency=currency,
            original_amount=original_amount, original_currency=original_currency, **values)])[0]

    def state(self, tx):
        tx = Transaction.objects.get(pk=tx.pk)
        return tx.amount, tx.foreign_amount, tx.foreign_currency, tx.legacy_state

    def test_rule_1_keeps_the_amount(self):
        tx = self.old(self.kzt, -4500, self.kzt_cur, Decimal('-10'), self.usd_cur)
        report = migrate()
        self.assertEqual(self.state(tx), (Decimal('-4500'), None, None, 'done'))
        self.assertEqual(report.rules['rule1'], 1)
        self.assertEqual(report.balances[self.kzt.id], ('kzt', Decimal('-4500'), Decimal('-4500')))

    def test_rule_2_moves_the_merchant_amount_to_foreign(self):
        tx = self.old(self.usd, -100, self.aud_cur, Decimal('65'), self.usd_cur)   # 100 AUD cost 65 USD
        migrate()
        self.assertEqual(self.state(tx), (Decimal('-65'), Decimal('-100'), self.aud_cur, 'done'))

    def test_rule_2_with_zero_merchant_amount_leaves_foreign_empty(self):
        tx = self.old(self.kzt, 0, self.aud_cur, Decimal('-3000'), self.kzt_cur)
        migrate()
        self.assertEqual(self.state(tx), (Decimal('-3000'), None, None, 'done'))

    def test_rule_3_is_left_for_the_owner(self):
        tx = self.old(self.usd, -100, self.aud_cur, Decimal('-30000'), self.kzt_cur)
        report = migrate()
        self.assertEqual(self.state(tx), (Decimal('-100'), None, None, 'manual:currency'))
        self.assertEqual(report.manual, [(tx.id, 'manual:currency')])

    def test_wrong_signs_are_left_for_the_owner(self):
        refund = self.old(self.aud, 30, self.aud_cur, Decimal('30'), self.aud_cur)
        plus_transfer = self.old(self.aud, 30, self.aud_cur, Decimal('30'), self.aud_cur,
                                 transaction_type='transfer', to_account=self.usd)
        migrate()
        self.assertEqual(self.state(refund)[3], 'manual:sign')
        self.assertEqual(self.state(plus_transfer)[3], 'manual:sign')
        self.assertEqual(Transaction.objects.get(pk=plus_transfer.pk).transfer.legs.count(), 1)

    def test_transfer_with_currency_change_gets_a_counter_leg(self):
        out = self.old(self.kzt, -45000, self.kzt_cur, Decimal('-100'), self.usd_cur,
                       transaction_type='transfer', to_account=self.usd, comment='to usd')
        report = migrate()
        into = Transaction.objects.get(account=self.usd)
        self.assertEqual((into.amount, into.date, into.comment, into.transaction_type, into.dedup_key, into.transfer),
                         (Decimal('100'), out.date, 'to usd', 'transfer', None, Transaction.objects.get(pk=out.pk).transfer))
        self.assertEqual((report.transfers, report.created_legs, report.linked_incomes), (1, 1, 0))

    def test_transfer_in_one_currency_uses_the_amount(self):
        self.old(self.kzt, -5000, self.kzt_cur, Decimal('-11'), self.usd_cur, transaction_type='transfer', to_account=self.kzt2)
        migrate()
        self.assertEqual(Transaction.objects.get(account=self.kzt2).amount, Decimal('5000'))

    def test_income_on_the_other_account_becomes_the_counter_leg(self):
        out = self.old(self.kzt, -45000, self.kzt_cur, Decimal('-100'), self.usd_cur, transaction_type='transfer', to_account=self.usd)
        income = self.old(self.usd, 100, self.usd_cur, Decimal('100'), self.usd_cur, on=DAY + timedelta(days=5),
                          transaction_type='income', income_category=self.salary)
        late = self.old(self.usd, 100, self.usd_cur, Decimal('100'), self.usd_cur, on=DAY + timedelta(days=6), transaction_type='income')
        report = migrate()
        income.refresh_from_db(); late.refresh_from_db()
        self.assertEqual((income.transaction_type, income.income_category, income.transfer_id),
                         ('transfer', None, Transaction.objects.get(pk=out.pk).transfer_id))
        self.assertEqual((late.transaction_type, report.linked_incomes, report.created_legs), ('income', 1, 0))

    def test_one_income_is_linked_only_once(self):
        for comment in ('first', 'second'):   # the old unique key forbids two equal rows
            self.old(self.kzt, -45000, self.kzt_cur, Decimal('-100'), self.usd_cur,
                     transaction_type='transfer', to_account=self.usd, comment=comment)
        self.old(self.usd, 100, self.usd_cur, Decimal('100'), self.usd_cur, transaction_type='income')
        report = migrate()
        self.assertEqual((report.linked_incomes, report.created_legs, Transaction.objects.filter(account=self.usd).count()), (1, 1, 2))

    def test_transfer_without_a_usable_counter_amount_stays_single(self):
        unknown = self.old(self.kzt, -45000, self.kzt_cur, Decimal('-100'), self.usd_cur, transaction_type='transfer', to_account=self.aud)
        to_itself = self.old(self.kzt, -1, self.kzt_cur, Decimal('-1'), self.kzt_cur, transaction_type='transfer', to_account=self.kzt)
        migrate()
        for tx in (unknown, to_itself):
            self.assertEqual(self.state(tx)[3], 'manual:transfer')
            self.assertEqual(Transaction.objects.get(pk=tx.pk).transfer.legs.count(), 1)

    def test_statement_rows_get_keys_and_twins_get_numbers(self):
        # original_amount differs only to get past the old unique key; it is not part of the new one
        first = self.old(self.aud, -10, self.aud_cur, Decimal('-10'), self.aud_cur, statement_import=self.statement, comment='Shop')
        twin = self.old(self.aud, -10, self.aud_cur, Decimal('-10.01'), self.aud_cur, statement_import=self.statement, comment='Shop')
        by_hand = self.old(self.aud, -10, self.aud_cur, Decimal('-10.02'), self.aud_cur, comment='Shop')
        migrate()
        keys = [Transaction.objects.get(pk=tx.pk).dedup_key for tx in (first, twin, by_hand)]
        self.assertEqual(keys, [dedup_key(DAY, DAY, Decimal('-10'), 'Shop'), dedup_key(DAY, DAY, Decimal('-10'), 'Shop', 2), None])

    def test_dry_run_reports_and_changes_nothing(self):
        tx = self.old(self.usd, -100, self.aud_cur, Decimal('65'), self.usd_cur)
        report = migrate(dry_run=True)
        self.assertEqual(report.rules['rule2'], 1)
        self.assertEqual(report.balances[self.usd.id], ('usd', Decimal('-100'), Decimal('-65')))
        self.assertEqual(self.state(tx), (Decimal('-100'), None, None, None))

    def test_second_run_changes_nothing(self):
        self.old(self.usd, -100, self.aud_cur, Decimal('65'), self.usd_cur)
        self.old(self.kzt, -45000, self.kzt_cur, Decimal('-100'), self.usd_cur, transaction_type='transfer', to_account=self.usd)
        migrate()
        before = list(Transaction.objects.order_by('id').values())
        report = migrate()
        self.assertEqual(list(Transaction.objects.order_by('id').values()), before)
        self.assertEqual((sum(report.rules.values()), report.transfers, report.keys), (0, 0, 0))

    def test_check_fails_until_the_owner_has_sorted_the_list(self):
        tx = self.old(self.usd, -100, self.aud_cur, Decimal('-30000'), self.kzt_cur)
        call_command('migrate_ledger', stdout=StringIO())
        with self.assertRaises(CommandError):
            call_command('migrate_ledger', '--check', stdout=StringIO())
        Transaction.objects.filter(pk=tx.pk).update(legacy_state='done')
        call_command('migrate_ledger', '--check', stdout=StringIO())

    # Cases beyond the plan

    def test_rule_2_row_without_a_currency_is_left_for_the_owner(self):
        tx = self.old(self.usd, -100, None, Decimal('65'), self.usd_cur)  # -100 of what is not known
        migrate()
        self.assertEqual(self.state(tx), (Decimal('-100'), None, None, 'manual:currency'))

    def test_rows_that_are_zero_or_not_understood_are_reported_in_id_order(self):
        transfer = self.old(self.usd, -100, self.aud_cur, Decimal('-30000'), self.kzt_cur,
                            transaction_type='transfer', to_account=self.aud)
        zero = self.old(self.usd, 0, self.usd_cur, Decimal('0'), self.usd_cur)
        report = migrate()
        self.assertEqual(report.manual, [(transfer.id, 'manual:currency'), (zero.id, 'manual:zero')])
        self.assertEqual((dict(report.rules), report.transfers, report.created_legs), ({'manual': 1, 'rule1': 1}, 1, 0))

    def test_nearest_income_wins_then_the_smaller_id(self):
        self.old(self.kzt, -45000, self.kzt_cur, Decimal('-100'), self.usd_cur, transaction_type='transfer', to_account=self.usd)
        far, near, twin = (self.old(self.usd, 100, self.usd_cur, Decimal('100'), self.usd_cur, on=DAY + timedelta(days=days),
                                    transaction_type='income', comment=comment)
                           for days, comment in ((-3, 'far'), (2, 'near'), (-2, 'twin')))
        migrate()
        self.assertEqual(list(Transaction.objects.filter(account=self.usd, transfer__isnull=False)), [near])

    def test_zero_counter_amount_is_not_used(self):
        # The importer wrote 0 as original_amount when the statement had one amount only
        zero = self.old(self.kzt, -5000, self.kzt_cur, Decimal('0'), self.usd_cur, transaction_type='transfer', to_account=self.usd)
        same = self.old(self.kzt, -5000, self.kzt_cur, Decimal('0'), self.kzt_cur, transaction_type='transfer', to_account=self.kzt2)
        migrate()
        self.assertEqual(self.state(zero)[3], 'manual:transfer')
        self.assertEqual(self.state(same)[3], 'done')
        self.assertEqual(Transaction.objects.get(account=self.kzt2).amount, Decimal('5000'))

    def test_a_later_run_does_not_give_out_a_taken_key(self):
        self.old(self.aud, -10, self.aud_cur, Decimal('-10'), self.aud_cur, statement_import=self.statement, comment='Shop')
        migrate()
        later = self.old(self.aud, -10, self.aud_cur, Decimal('-10.01'), self.aud_cur, statement_import=self.statement, comment='Shop')
        self.assertEqual(migrate().keys, 1)
        self.assertEqual(Transaction.objects.get(pk=later.pk).dedup_key, dedup_key(DAY, DAY, Decimal('-10'), 'Shop', 2))

    def test_command_prints_one_report_with_and_without_dry_run(self):
        wrong_sign = self.old(self.usd, 100, self.aud_cur, Decimal('65'), self.usd_cur)
        self.old(self.kzt, -45000, self.kzt_cur, Decimal('-100'), self.usd_cur, transaction_type='transfer', to_account=self.usd)
        self.old(self.aud, -10, self.aud_cur, Decimal('-7'), self.usd_cur, statement_import=self.statement)
        dry, real = StringIO(), StringIO()
        call_command('migrate_ledger', '--dry-run', stdout=dry)
        self.assertFalse(Transaction.objects.filter(legacy_state__isnull=False).exists())
        call_command('migrate_ledger', stdout=real)
        *dry_lines, last = dry.getvalue().splitlines()
        self.assertEqual(dry_lines, real.getvalue().splitlines()[:-1])
        self.assertIn('ничего не сохранено', last)
        self.assertIn(f'{wrong_sign.id} · 2026-10-20 · usd · 65.00 USD · manual:sign', real.getvalue())
        self.assertIn('usd: 100.00 USD → 165.00 USD', real.getvalue())
        self.assertNotIn('kzt: ', real.getvalue())  # unchanged balances are not listed

    def test_rule_2_keeps_the_old_columns(self):
        tx = self.old(self.usd, -100, self.aud_cur, Decimal('65'), self.usd_cur)
        migrate()
        tx.refresh_from_db()
        self.assertEqual((tx.amount, tx.currency, tx.original_amount, tx.original_currency),
                         (Decimal('-65'), self.aud_cur, Decimal('65'), self.usd_cur))

    def test_rows_the_old_key_would_merge_are_left_for_the_owner(self):
        first = self.old(self.usd, -100, self.aud_cur, Decimal('65'), self.usd_cur)
        second = self.old(self.usd, -101, self.aud_cur, Decimal('65'), self.usd_cur)
        report = migrate()
        self.assertEqual(self.state(first), (Decimal('-65'), Decimal('-100'), self.aud_cur, 'done'))
        self.assertEqual(self.state(second), (Decimal('-101'), None, None, 'manual:duplicate'))
        self.assertEqual(report.manual, [(second.id, 'manual:duplicate')])
        self.assertEqual(report.rules, {'rule2': 1, 'manual': 1})

    def test_transfer_the_old_key_blocks_is_left_as_it_was(self):
        out = self.old(self.aud, -100, self.usd_cur, Decimal('-150'), self.aud_cur, transaction_type='transfer', to_account=self.usd)
        income = self.old(self.usd, 100, self.usd_cur, Decimal('100'), self.usd_cur, transaction_type='income')
        # As a transfer the income would equal this row
        blocker = self.old(self.usd, 100, self.usd_cur, Decimal('100'), self.usd_cur, transaction_type='transfer', to_account=self.aud)
        report = migrate()
        self.assertEqual(self.state(out), (Decimal('-100'), None, None, 'manual:duplicate'))
        self.assertEqual(report.manual, [(out.id, 'manual:duplicate'), (blocker.id, 'manual:sign')])
        for tx in (out, income, blocker):
            tx.refresh_from_db()
        self.assertEqual((out.transfer, income.transfer, income.transaction_type), (None, None, 'income'))
        self.assertEqual(list(Transfer.objects.all()), [blocker.transfer])
        self.assertEqual((report.transfers, report.linked_incomes, report.created_legs), (1, 0, 0))

    def test_transfer_through_rule_2_uses_the_old_values(self):
        out = self.old(self.usd, -100, self.aud_cur, Decimal('65'), self.usd_cur, transaction_type='transfer', to_account=self.aud)
        migrate()
        legs = Transaction.objects.get(pk=out.pk).transfer.legs.order_by('amount')
        self.assertEqual([(leg.account, leg.amount) for leg in legs], [(self.usd, Decimal('-65')), (self.aud, Decimal('100'))])

    def test_key_of_a_rule_2_statement_row_uses_the_converted_amount(self):
        tx = self.old(self.usd, -100, self.aud_cur, Decimal('65'), self.usd_cur, statement_import=self.statement, comment='Shop')
        migrate()
        self.assertEqual(Transaction.objects.get(pk=tx.pk).dedup_key, dedup_key(DAY, DAY, Decimal('-65'), 'Shop'))

    def test_rows_left_for_the_owner_get_no_key(self):
        unknown = self.old(self.usd, -100, self.aud_cur, Decimal('-30000'), self.kzt_cur, statement_import=self.statement)
        self.old(self.usd, -100, self.aud_cur, Decimal('65'), self.usd_cur, statement_import=self.statement)
        duplicate = self.old(self.usd, -101, self.aud_cur, Decimal('65'), self.usd_cur, statement_import=self.statement)
        self.assertEqual(migrate().keys, 1)
        for tx in (unknown, duplicate):
            self.assertIsNone(Transaction.objects.get(pk=tx.pk).dedup_key)

    def test_command_prints_amounts_in_the_currency_they_are_in(self):
        self.old(self.usd, -100, self.aud_cur, Decimal('65'), self.usd_cur)
        self.old(self.usd, -101, self.aud_cur, Decimal('65'), self.usd_cur)
        self.old(self.usd, 50, self.aud_cur, Decimal('30'), self.usd_cur)
        out = StringIO()
        call_command('migrate_ledger', stdout=out)
        self.assertIn('-101.00 AUD · manual:duplicate (совпадает с другой записью по старому ключу)', out.getvalue())
        self.assertIn('30.00 USD · manual:sign', out.getvalue())

    def add_rates(self):
        """1 USD = 1.5 AUD = 500 KZT."""
        for currency, rate in ((self.aud_cur, '1.5'), (self.kzt_cur, '500')):
            ExchangeRate.objects.create(source_currency=self.usd_cur, target_currency=currency, exchange_rate=Decimal(rate), date=DAY)

    def test_rule_2_far_from_the_market_rate_is_doubtful(self):
        self.add_rates()
        self.old(self.usd, -150, self.aud_cur, Decimal('109'), self.usd_cur)  # 9% over the market
        over = self.old(self.usd, -150, self.aud_cur, Decimal('111'), self.usd_cur)  # 11% over
        absurd = self.old(self.usd, -150, self.aud_cur, Decimal('10'), self.usd_cur)
        report = migrate()
        self.assertEqual(report.doubtful, [(over.id, 'rate'), (absurd.id, 'rate')])
        self.assertEqual(self.state(absurd), (Decimal('-10'), Decimal('-150'), self.aud_cur, 'done'))

    def test_cross_currency_transfer_far_from_the_market_rate_is_doubtful(self):
        self.add_rates()
        fields = {'transaction_type': 'transfer', 'to_account': self.usd}
        self.old(self.kzt, -50000, self.kzt_cur, Decimal('-100'), self.usd_cur, **fields)
        created = self.old(self.kzt, -50000, self.kzt_cur, Decimal('-1000'), self.usd_cur, **fields)
        linked = self.old(self.kzt, -50000, self.kzt_cur, Decimal('-7'), self.usd_cur, **fields)
        self.old(self.usd, 7, self.usd_cur, Decimal('7'), self.usd_cur, transaction_type='income')
        report = migrate()
        self.assertEqual(report.doubtful, [(created.id, 'rate'), (linked.id, 'rate')])
        self.assertEqual((report.created_legs, report.linked_incomes), (2, 1))
        self.assertEqual(self.state(created), (Decimal('-50000'), None, None, 'done'))
        self.assertTrue(Transaction.objects.filter(account=self.usd, amount=1000, legacy_state='done').exists())

    def test_rule_2_transfer_is_listed_once_per_reason(self):
        self.add_rates()
        tx = self.old(self.usd, -150, self.aud_cur, Decimal('10'), self.usd_cur, transaction_type='transfer', to_account=self.aud)
        self.old(self.aud, 151, self.aud_cur, Decimal('151'), self.aud_cur, transaction_type='income')
        self.assertEqual(migrate().doubtful, [(tx.id, 'income'), (tx.id, 'rate')])

    def test_without_a_rate_nothing_is_doubtful(self):
        self.old(self.usd, -150, self.aud_cur, Decimal('1'), self.usd_cur)
        self.old(self.kzt, -50000, self.kzt_cur, Decimal('-1'), self.usd_cur, transaction_type='transfer', to_account=self.usd)
        self.assertEqual(migrate().doubtful, [])

    def test_comparisons_without_a_rate_are_counted(self):
        self.old(self.usd, -150, self.aud_cur, Decimal('100'), self.usd_cur)
        out = StringIO()
        call_command('migrate_ledger', '--dry-run', stdout=out)
        self.assertIn('Проверьте: 0\n  Не проверено по курсу: 1 (нет курса на дату)\n', out.getvalue())
        report = migrate(dry_run=True)
        self.assertEqual((report.unchecked, report.doubtful), (1, []))
        self.add_rates()
        report = migrate()
        self.assertEqual((report.unchecked, report.doubtful), (0, []))

    def test_created_leg_next_to_a_similar_income_is_doubtful(self):
        fields = {'transaction_type': 'transfer', 'to_account': self.kzt2}
        similar = self.old(self.kzt, -1000, self.kzt_cur, Decimal('-2'), self.usd_cur, **fields)
        self.old(self.kzt, -2000, self.kzt_cur, Decimal('-4'), self.usd_cur, **fields)  # its income is equal
        self.old(self.kzt, -3000, self.kzt_cur, Decimal('-6'), self.usd_cur, **fields)  # its income is 6% less
        self.old(self.kzt, -4000, self.kzt_cur, Decimal('-8'), self.usd_cur, **fields)  # its income is too late
        for amount, days in ((970, 2), (2000, 2), (2820, 2), (3990, 6)):
            self.old(self.kzt2, amount, self.kzt_cur, Decimal(amount), self.kzt_cur, on=DAY + timedelta(days=days), transaction_type='income')
        report = migrate()
        self.assertEqual(report.doubtful, [(similar.id, 'income')])
        self.assertEqual((report.linked_incomes, report.created_legs), (1, 3))
        self.assertEqual(self.state(similar), (Decimal('-1000'), None, None, 'done'))
        self.assertEqual(Transaction.objects.get(amount=970).transaction_type, 'income')

    def test_command_prints_the_doubtful_rows(self):
        self.add_rates()
        absurd = self.old(self.usd, -150, self.aud_cur, Decimal('10'), self.usd_cur)
        similar = self.old(self.kzt, -1000, self.kzt_cur, Decimal('-2'), self.usd_cur, transaction_type='transfer', to_account=self.kzt2)
        self.old(self.kzt2, 970, self.kzt_cur, Decimal('970'), self.kzt_cur, transaction_type='income')
        for args in (['--dry-run'], []):
            out = StringIO()
            call_command('migrate_ledger', *args, stdout=out)
            self.assertIn(
                'Проверьте: 2\n'
                '  Не проверено по курсу: 0 (нет курса на дату)\n'
                f'  {absurd.id} · 2026-10-20 · usd · -10.00 USD · курс сильно отличается от рыночного\n'
                f'  {similar.id} · 2026-10-20 · kzt · -1000.00 KZT · рядом есть похожий доход на счёте получателя\n',
                out.getvalue())

    def test_transfer_of_one_leg_remembers_its_destination(self):
        fields = {'transaction_type': 'transfer'}
        wrong_sign = self.old(self.aud, 30, self.aud_cur, Decimal('30'), self.aud_cur, to_account=self.usd, **fields)
        to_itself = self.old(self.kzt, -1, self.kzt_cur, Decimal('-1'), self.kzt_cur, to_account=self.kzt, **fields)
        unknown_amount = self.old(self.kzt, -2, self.kzt_cur, Decimal('-1'), self.usd_cur, to_account=self.aud, **fields)
        nowhere = self.old(self.kzt, -3, self.kzt_cur, Decimal('-1'), self.usd_cur, **fields)
        migrate()
        notes = [Transaction.objects.get(pk=tx.pk).transfer.note for tx in (wrong_sign, to_itself, unknown_amount, nowhere)]
        self.assertEqual(notes, ['на счёт usd', 'на счёт kzt', 'на счёт aud', ''])

    def test_zero_row_gets_no_key(self):
        zero = self.old(self.usd, 0, self.usd_cur, Decimal('0'), self.usd_cur, statement_import=self.statement)
        self.assertEqual(migrate().keys, 0)
        self.assertEqual((self.state(zero)[3], Transaction.objects.get(pk=zero.pk).dedup_key), ('manual:zero', None))

    def test_transfer_to_another_user_stays_single(self):
        theirs = create_account(create_user('other'), self.usd_cur, name='theirs')
        tx = self.old(self.usd, -100, self.usd_cur, Decimal('-100'), self.usd_cur, transaction_type='transfer', to_account=theirs)
        migrate()
        transfer = Transaction.objects.get(pk=tx.pk).transfer
        self.assertEqual((self.state(tx)[3], transfer.legs.count(), transfer.note), ('manual:transfer', 1, 'на счёт theirs'))
        self.assertFalse(Transaction.objects.filter(account=theirs).exists())
