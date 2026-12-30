"""Linking transactions into transfers between the owner's accounts, and unlinking them."""
from django.db import transaction as db_transaction

from money.models import Transaction, Transfer


class TransferError(ValueError):
    """These transactions cannot make a transfer."""


@db_transaction.atomic
def link(out: Transaction, into: Transaction, note: str = '') -> Transfer:
    """One transfer of money that left one account and arrived at another."""
    if not (out.amount < 0 < into.amount):
        raise TransferError('A transfer needs money going out of one account and into another')
    if out.account_id == into.account_id:
        raise TransferError('The two legs of a transfer are on different accounts')
    if out.user_id != into.user_id:
        raise TransferError('The two legs of a transfer belong to one user')
    waiting = _transfers_of(out, into)
    if any(t.legs.count() > 1 for t in waiting.values()):
        raise TransferError('The transaction already belongs to a transfer of two legs')
    transfer = waiting.pop(out.pk, None) or waiting.pop(into.pk, None) or Transfer.objects.create(user_id=out.user_id)
    if note:
        transfer.note = note
        transfer.save(update_fields=['note'])
    _attach(transfer, out, into)
    for spare in waiting.values():  # `into` waited in a transfer of its own, which is now empty
        spare.delete()
    return transfer


@db_transaction.atomic
def mark(tx: Transaction, note: str = '') -> Transfer:
    """A transfer in transit: the other leg is not known."""
    if _transfers_of(tx):
        raise TransferError('The transaction already belongs to a transfer')
    transfer = Transfer.objects.create(user_id=tx.user_id, note=note)
    _attach(transfer, tx)
    return transfer


@db_transaction.atomic
def unlink(transfer: Transfer) -> None:
    """Legs become an expense or an income again, by the sign of their amount."""
    for leg in transfer.legs.all():
        _write(leg, transfer=None, transaction_type='expense' if leg.amount < 0 else 'income')
    transfer.delete()


def _transfers_of(*txs: Transaction) -> dict[int, Transfer]:
    """Transaction id -> its transfer, as the database has it now; the rows stay locked until commit."""
    rows = Transaction.objects.select_for_update().filter(pk__in=[tx.pk for tx in txs])
    return {row.pk: row.transfer for row in rows if row.transfer_id}


def _attach(transfer: Transfer, *legs: Transaction) -> None:
    for leg in legs:
        _write(leg, transfer=transfer, transaction_type='transfer', category=None, income_category=None)


def _write(tx: Transaction, **values) -> None:
    # Not tx.save(): the old save() demands to_account for a transfer and recomputes the exchange rate
    Transaction.objects.filter(pk=tx.pk).update(**values)
    for name, value in values.items():
        setattr(tx, name, value)
