"""Turns the rows of a parsed bank statement into transactions."""
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db.models.functions import Length

from .dedup import dedup_key
from .models import Account, BankExportFiles, Currency, PlaceCategoryMapping, Transaction
from .transfers import mark

# A row entered by hand may be dated this far from the statement line it describes
ADOPT_WINDOW = timedelta(days=5)


@dataclass
class ImportResult:
    created: int = 0
    adopted: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)


def import_rows(statement: BankExportFiles, header: dict, rows: list[dict]) -> ImportResult:
    """Loads the rows; a line that is already in the database is left alone."""
    user = statement.user
    # Unmigrated rows have no dedup keys, so every line already loaded would be added again
    if Transaction.objects.filter(user=user, legacy_state__isnull=True).exists():
        raise ValueError('History is not migrated yet: run migrate_ledger first')
    header_account = None
    if header.get('account_number') and header['account_number'] != 'FROM_CSV':
        header_account = Account.objects.filter(
            user=user, currency__code=header.get('currency'), account_number__startswith=header['account_number'],
        ).first()

    result = ImportResult()
    seen = Counter()  # equal lines of this file, to number them
    for row in rows:
        # CSV rows name their account, other statements name it in the header
        if row.get('account_id'):
            account = Account.objects.filter(user=user, account_number__startswith=row['account_id']).first()
        else:
            account = header_account
        if not account:
            result.errors.append(f'Could not find account for transaction: {row}. Skipping.')
            result.skipped += 1
            continue

        on = row.get('real_date')
        amount = _decimal(row.get('amount'))
        if not on or amount is None:
            result.errors.append(f'No date or amount in transaction: {row}. Skipping.')
            result.skipped += 1
            continue
        # The key, the numbering and the database all see the same value
        amount = amount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

        date_processing = row.get('trans_date') or on
        description = row.get('description') or ''
        line = (account.pk, date_processing, on, amount, description)
        seen[line] += 1
        key = dedup_key(date_processing, on, amount, description, seen[line])

        if Transaction.objects.filter(account=account, dedup_key=key).exists():
            result.skipped += 1
        elif _adopt(statement, account, amount, date_processing, key):
            result.adopted += 1
        else:
            _create(statement, account, row, amount, on, date_processing, description, key)
            result.created += 1
    return result


def foreign_part(amount: Decimal, pair: str | None, rate,
                 account_currency: Currency) -> tuple[Decimal | None, Currency | None]:
    """The amount in the merchant's currency, if the line gives enough to tell it.

    `pair` is 'X-Y', X being the merchant's currency; `rate` is quoted against USD.
    """
    nothing = (None, None)
    codes = pair.split('-') if pair else []
    rate = _decimal(rate)
    if len(codes) != 2 or not rate:
        return nothing
    merchant, settled = codes
    # `amount` is in the account currency, so the pair must have been settled in it
    if settled != account_currency.code or merchant == settled or 'USD' not in codes:
        return nothing
    currency = Currency.objects.filter(code=merchant).first()
    if not currency:
        return nothing
    value = amount / rate if settled == 'USD' else amount * rate
    return value.quantize(Decimal('0.01')).copy_sign(amount), currency


def _decimal(value) -> Decimal | None:
    """None for anything that is not a finite number."""
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _adopt(statement, account, amount, date_processing, key) -> bool:
    """Gives the key to a row entered by hand, when exactly one fits the line."""
    # Rows not yet sorted by the owner are excluded: their amount may be in another currency
    candidates = list(Transaction.objects.filter(
        account=account, dedup_key__isnull=True, legacy_state='done', amount=amount,
        date_processing__range=(date_processing - ADOPT_WINDOW, date_processing + ADOPT_WINDOW),
    )[:2])
    if len(candidates) != 1:
        return False
    [tx] = candidates
    tx.dedup_key = key
    tx.statement_import = statement
    # The type stays as the owner set it, even for a transfer line
    tx.save(update_fields=['dedup_key', 'statement_import'])
    return True


def _create(statement, account, row, amount, on, date_processing, description, key) -> None:
    foreign_amount, foreign_currency = foreign_part(amount, row.get('currency'), row.get('rate'), account.currency)
    category = None
    if row['type'] == 'expense':
        category = _find_category_for_place(row.get('place'), statement.user)
    tx = Transaction.objects.create(
        user=statement.user, account=account, transaction_type=row['type'], amount=amount,
        foreign_amount=foreign_amount, foreign_currency=foreign_currency,
        date=on, date_processing=date_processing, comment=description, place=row.get('place'),
        category=category, statement_import=statement, dedup_key=key,
        # The old columns stay empty: without None their model default would point at currency 1
        currency=None, original_currency=None,
    )
    if row['type'] == 'transfer':
        direction = 'на счёт' if amount < 0 else 'со счёта'
        mark(tx, note=f'{direction} {row["to_account"]}')


def _find_category_for_place(place, user):
    """
    Finds a pre-defined category for a given place based on user's mapping rules.
    The most specific rule decides. If it is marked "ask Claude", there is no category yet.
    """
    if not place:
        return None

    # 1. Check for an exact match first (more specific)
    exact_match = PlaceCategoryMapping.objects.filter(
        user=user,
        place_keyword__iexact=place,
        match_type=PlaceCategoryMapping.MatchType.EXACT
    ).first()
    if exact_match:
        return None if exact_match.ask_claude else exact_match.category

    # 2. Check for 'contains' matches
    # Longer keywords are more specific, so they win over broad ones like "CAFE"
    contains_rules = PlaceCategoryMapping.objects.filter(
        user=user,
        match_type=PlaceCategoryMapping.MatchType.CONTAINS
    ).order_by(Length('place_keyword').desc(), 'id')
    for rule in contains_rules:
        # Case-insensitive check
        if rule.place_keyword.lower() in place.lower():
            return None if rule.ask_claude else rule.category

    return None
