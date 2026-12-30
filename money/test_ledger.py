from datetime import date

from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase

from .models import Transaction
from .testing import create_account, create_currency, create_transaction, create_user

DAY = date(2026, 10, 20)


class SchemaTests(TestCase):
    def setUp(self):
        self.user = create_user()
        aud = create_currency('AUD')
        self.account = create_account(self.user, aud)
        self.savings = create_account(self.user, aud, name='Savings')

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
