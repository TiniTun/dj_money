"""The key that tells two readings of one statement line from two different operations."""
from datetime import date
from decimal import Decimal
from hashlib import sha256


def dedup_key(date_processing: date, on: date, amount: Decimal, description: str, nth: int = 1) -> str:
    """`nth` numbers equal lines of one account; it is hashed too, so the key stays 64 characters long."""
    source = f'{date_processing:%Y-%m-%d}|{on:%Y-%m-%d}|{amount:.2f}|{description}'
    if nth >= 2:
        source += f'#{nth}'
    return sha256(source.encode()).hexdigest()
