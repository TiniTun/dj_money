"""One-off move of the history to amounts in the account currency and to Transfer objects.

Everything is written through QuerySet.update(), bulk_create() and money.transfers: the old
Transaction.save() recomputes amounts with floats. The old columns of a migrated row (currency,
original_amount, original_currency, to_account) stay as they were: legacy_state alone says how to read it.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import NamedTuple

from django.db import IntegrityError
from django.db import transaction as db_transaction
from django.db.models import Q, QuerySet, Sum

from money.dashboard.currency import RateBook
from money.dedup import dedup_key
from money.models import Account, Currency, Transaction
from money.transfers import link, mark

WINDOW = timedelta(days=5)
# Rows in these states keep the old amount, in the old `currency`
UNCONVERTED = ('manual:currency', 'manual:duplicate')
# The owner will change the amount of these rows, and a key made of the present one would go stale
KEYLESS = (*UNCONVERTED, 'manual:zero')
RATE_TOLERANCE = Decimal('0.10')  # of the market value
NEAR_INCOME = Decimal('0.05')  # of the created leg


@dataclass
class Report:
    rules: Counter = field(default_factory=Counter)  # 'rule1', 'rule2', 'manual'
    manual: list[tuple[int, str]] = field(default_factory=list)  # (transaction id, legacy_state)
    transfers: int = 0  # Transfer objects created
    linked_incomes: int = 0
    created_legs: int = 0
    keys: int = 0
    # account id -> (name, sum of amounts before, after)
    balances: dict[int, tuple[str, Decimal, Decimal]] = field(default_factory=dict)
    # The rows of `manual` as the run left them: after a dry run the database has the old ones again
    manual_rows: list[Transaction] = field(default_factory=list)
    # Converted by the rules, but worth a look: (transaction id, 'rate' or 'income')
    doubtful: list[tuple[int, str]] = field(default_factory=list)
    doubtful_rows: list[Transaction] = field(default_factory=list)  # one for each item of `doubtful`
    unchecked: int = 0  # comparisons with the market rate skipped because there is no rate for the date


class Old(NamedTuple):
    """The amounts of a row before the run."""
    amount: Decimal
    currency_id: int | None
    original_amount: Decimal | None
    original_currency_id: int | None


class Pair(NamedTuple):
    """A transfer that got its second leg in this run."""
    out: Transaction
    arrived: Decimal
    created: bool  # False: an income was linked


def pending() -> QuerySet[Transaction]:
    """Rows that are not migrated yet or wait for the owner."""
    return Transaction.objects.filter(Q(legacy_state__isnull=True) | Q(legacy_state__startswith='manual'))


@db_transaction.atomic
def migrate(dry_run: bool = False) -> Report:
    report = Report()
    before = _balances()
    rows = [
        (tx, Old(tx.amount, tx.currency_id, tx.original_amount, tx.original_currency_id))
        for tx in Transaction.objects.filter(legacy_state__isnull=True).order_by('id')
        .select_related('account__currency', 'to_account__currency').select_for_update(of=('self',))
    ]
    # Every amount is converted before the first transfer looks for its income
    for tx, old in rows:
        _convert(tx, old, report)
    pairs = [
        _make_transfer(tx, old, report) for tx, old in rows
        if tx.transaction_type == 'transfer' and not tx.transfer_id
    ]
    _set_keys(report)
    _find_doubtful([tx for tx, _ in rows], [pair for pair in pairs if pair], report)

    report.manual_rows = list(pending().order_by('id').select_related('account__currency', 'currency'))
    report.manual = [(tx.id, tx.legacy_state) for tx in report.manual_rows]
    after = _balances()
    names = Account.objects.filter(id__in=after).order_by('id').values_list('id', 'name')
    report.balances = {pk: (name, before.get(pk, Decimal(0)), after[pk]) for pk, name in names}
    if dry_run:
        db_transaction.set_rollback(True)
    return report


def _balances() -> dict[int, Decimal]:
    return dict(Transaction.objects.order_by().values_list('account_id').annotate(Sum('amount')))


def _convert(tx: Transaction, old: Old, report: Report) -> None:
    """Bring the amount to the account currency, or leave the row to the owner."""
    rule, values = _converted(tx, old)
    try:
        with db_transaction.atomic():
            _update(tx, **values)
    except IntegrityError:  # the old unique key already has such a row
        rule = 'manual'
        _update(tx, legacy_state='manual:duplicate')
    report.rules[rule] += 1


def _converted(tx: Transaction, old: Old) -> tuple[str, dict]:
    """The rule that fits the row and the values it gives."""
    account_currency_id = tx.account.currency_id
    if old.currency_id == account_currency_id:
        return 'rule1', {'legacy_state': _checked_state(tx, old.amount)}
    # A non-zero amount without a currency cannot become a foreign amount, and dropping it would lose it
    foreign_is_clear = old.currency_id is not None or not old.amount
    if old.original_currency_id == account_currency_id and old.original_amount and foreign_is_clear:
        amount = abs(old.original_amount).copy_sign(old.amount or old.original_amount)
        values = {'amount': amount, 'legacy_state': _checked_state(tx, amount)}
        if old.amount:
            values.update(foreign_amount=old.amount, foreign_currency_id=old.currency_id)
        return 'rule2', values
    return 'manual', {'legacy_state': 'manual:currency'}


def _checked_state(tx: Transaction, amount: Decimal) -> str:
    if amount == 0:
        return 'manual:zero'
    if (amount > 0) != (tx.transaction_type == 'income'):
        return 'manual:sign'
    return 'done'


def _make_transfer(tx: Transaction, old: Old, report: Report) -> Pair | None:
    """Give the row its Transfer and, when the arrived amount is known, the other leg."""
    try:
        with db_transaction.atomic():
            pair = _link_or_mark(tx, old)
    except IntegrityError:  # the old unique key does not let the income become a transfer
        # The state means "the amount is the old one", so what rule 2 did is taken back
        _update(tx, amount=old.amount, foreign_amount=None, foreign_currency_id=None, legacy_state='manual:duplicate')
        return None
    report.transfers += 1
    if pair:
        report.created_legs += pair.created
        report.linked_incomes += not pair.created
    return pair


def _link_or_mark(tx: Transaction, old: Old) -> Pair | None:
    # to_account will be dropped, so a transfer of one leg keeps the destination in its note
    note = f'на счёт {tx.to_account.name}' if tx.to_account else ''
    if tx.legacy_state != 'done':
        mark(tx, note=note)
        return None
    arrived = _arrived_amount(tx, old)
    if arrived is None:
        mark(tx, note=note)
        _update(tx, legacy_state='manual:transfer')
        return None
    income = _find_income(tx, arrived)
    if income:
        link(tx, income)
        return Pair(tx, arrived, created=False)
    [leg] = Transaction.objects.bulk_create([Transaction(
        user_id=tx.user_id, account=tx.to_account, transaction_type='transfer', amount=arrived,
        currency_id=tx.to_account.currency_id, original_currency=None, date=tx.date,
        date_processing=tx.date_processing, comment=tx.comment, legacy_state='done',
    )])
    link(tx, leg)
    return Pair(tx, arrived, created=True)


def _arrived_amount(tx: Transaction, old: Old) -> Decimal | None:
    """What arrived at to_account, in its currency; None when the old row does not say."""
    if tx.to_account_id is None or tx.to_account_id == tx.account_id or tx.to_account.user_id != tx.user_id:
        return None
    currency_id = tx.to_account.currency_id
    # The importer wrote 0 as original_amount when it did not know it
    if old.original_currency_id == currency_id and old.original_amount:
        return abs(old.original_amount)
    if old.currency_id == currency_id and old.amount:
        return abs(old.amount)
    return None


def _find_income(tx: Transaction, arrived: Decimal) -> Transaction | None:
    return min(_incomes_near(tx).filter(amount=arrived), key=lambda income: (abs(income.date - tx.date), income.id), default=None)


def _incomes_near(tx: Transaction) -> QuerySet[Transaction]:
    """Free incomes on the destination account around the date of the transfer."""
    return Transaction.objects.filter(
        user_id=tx.user_id, account_id=tx.to_account_id, transaction_type='income', transfer__isnull=True,
        legacy_state='done', date__range=(tx.date - WINDOW, tx.date + WINDOW),
    )


def _find_doubtful(rows: list[Transaction], pairs: list[Pair], report: Report) -> None:
    """List what the rules converted but the owner should look at; nothing is changed."""
    if not rows:
        return
    codes = dict(Currency.objects.values_list('id', 'code'))
    book = RateBook(codes.values(), until=max(tx.date for tx in rows))
    doubts = set()  # a transfer converted by rule 2 can have a wrong rate twice
    # (row, amount, its currency, the same money as the row has it in the other currency, that currency)
    comparisons = [(tx, tx.foreign_amount, codes[tx.foreign_currency_id], tx.amount, tx.account.currency.code)
                   for tx in rows if tx.foreign_amount]
    comparisons += [(tx, -tx.amount, tx.account.currency.code, arrived, tx.to_account.currency.code)
                    for tx, arrived, _ in pairs if tx.account.currency_id != tx.to_account.currency_id]
    for tx, amount, code, actual, actual_code in comparisons:
        market = book.convert(amount, code, actual_code, tx.date)
        if market is None:
            report.unchecked += 1
        elif abs(actual - market) > RATE_TOLERANCE * abs(market):
            doubts.add((tx.id, 'rate'))
    for tx, arrived, created in pairs:
        if created and any(0 < abs(income.amount - arrived) <= NEAR_INCOME * arrived for income in _incomes_near(tx)):
            doubts.add((tx.id, 'income'))
    report.doubtful = sorted(doubts)
    by_id = {tx.id: tx for tx in rows}
    report.doubtful_rows = [by_id[pk] for pk, _ in report.doubtful]


def _set_keys(report: Report) -> None:
    """Number equal statement lines of one account in the order of id, skipping the keys already given out."""
    taken = defaultdict(set)
    for account_id, key in Transaction.objects.filter(dedup_key__isnull=False).values_list('account_id', 'dedup_key'):
        taken[account_id].add(key)
    last_nth = Counter()
    rows = Transaction.objects.filter(statement_import__isnull=False, dedup_key__isnull=True)
    for tx in rows.exclude(legacy_state__in=KEYLESS).order_by('id'):
        line = (tx.date_processing, tx.date, tx.amount, tx.comment)
        while True:
            last_nth[tx.account_id, line] += 1
            key = dedup_key(*line, last_nth[tx.account_id, line])
            if key not in taken[tx.account_id]:
                break
        taken[tx.account_id].add(key)
        _update(tx, dedup_key=key)
        report.keys += 1


def _update(tx: Transaction, **values) -> None:
    Transaction.objects.filter(pk=tx.pk).update(**values)
    for name, value in values.items():
        setattr(tx, name, value)
