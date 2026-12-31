from datetime import date, timedelta
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase

from .dedup import dedup_key
from .models import Transaction, Transfer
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

    def test_half_of_the_foreign_pair_is_refused(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            create_transaction(self.account, -10, DAY, foreign_currency=self.aud)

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
