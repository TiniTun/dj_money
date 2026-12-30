"""The key that tells two readings of one statement line from two different operations."""
from datetime import date
from decimal import Decimal
from hashlib import sha256


def dedup_key(date_processing: date, on: date, amount: Decimal, description: str, nth: int = 1) -> str:
    """`nth` numbers equal lines of one account, from 1.

    It is hashed, so the key stays 64 characters long, and it goes before the description:
    the description is free text and must not be able to imitate the number.
    """
    source = f'{date_processing:%Y-%m-%d}|{on:%Y-%m-%d}|{amount:.2f}|{nth}|{description}'
    return sha256(source.encode()).hexdigest()
