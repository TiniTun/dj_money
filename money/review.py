"""The queue of expenses without a category, and the owner's choices in it."""
import math
import re
from collections import defaultdict

from django.contrib.auth.models import User
from django.db import transaction as db_transaction
from django.db.models import QuerySet

from money.models import ExpenseCategory, PlaceCategoryMapping, Transaction

PAGE_SIZE = 50
MAX_HINTS = 3
SIMILAR_FROM = 0.3
OTHER_CURRENCY_WEIGHT = 0.1
MAX_KEYWORD = PlaceCategoryMapping._meta.get_field('place_keyword').max_length

# Payment systems, legal forms and countries: they say nothing about the business
NOISE = frozenset('sq sp zlr dbs paypal pty ltd inc llc www com net org the of and to au aus usa gbr'.split())


def expenses(user: User) -> QuerySet[Transaction]:
    return Transaction.objects.filter(user=user, transaction_type='expense')


def queue(user: User) -> QuerySet[Transaction]:
    return expenses(user).filter(category__isnull=True).order_by('-date', '-id')


def can_remember(tx: Transaction) -> bool:
    return bool(tx.place) and len(tx.place) <= MAX_KEYWORD


def place_words(place: str) -> frozenset[str]:
    """Words that identify the business, e.g. {'golden', 'bakery'} for 'AUS, SPRINGFIELD, SQ *GOLDEN BAKERY'."""
    parts = place.split(', ', 2)
    if len(parts) == 3 and re.fullmatch('[A-Z]{3}', parts[0]):  # country, city, name
        place = parts[2]
    return frozenset(re.findall(r'[^\W\d_]{2,}', place.lower())) - NOISE


class PlaceHistory:
    """Which categories the user chose before, by place."""

    def __init__(self, user: User):
        self.categories = {c.id: c for c in ExpenseCategory.objects.filter(user=user, for_categorized=True)}
        self.purchases = defaultdict(list)  # place in lower case -> [(category id, amount, currency id)]
        rows = expenses(user).filter(category__in=self.categories).exclude(place__isnull=True).exclude(place='')
        for place, *purchase in rows.values_list('place', 'category_id', 'amount', 'currency_id'):
            self.purchases[place.lower()].append(purchase)
        self.words = {}
        for place in rows.values_list('place', flat=True).distinct():  # in the original case, for place_words
            self.words.setdefault(place.lower(), place_words(place))
        frequency = defaultdict(int)
        for words in self.words.values():
            for word in words:
                frequency[word] += 1
        # Rare words identify a business better than common ones such as a suburb
        self.rarity = {word: math.log(1 + len(self.words) / count) for word, count in frequency.items()}
        self.unknown_rarity = math.log(1 + len(self.words))

    def _weight(self, words) -> float:
        return sum(self.rarity.get(word, self.unknown_rarity) for word in words)

    def _similarity(self, a: frozenset[str], b: frozenset[str]) -> float:
        common = a & b
        return self._weight(common) / self._weight(a | b) if common else 0

    def _ranked(self, places: dict[str, float], tx: Transaction) -> list[int]:
        """Category ids by how close the past purchases are to this one: in the place and in the amount."""
        scores = defaultdict(float)
        for place, similarity in places.items():
            for category_id, amount, currency_id in self.purchases[place]:
                closeness = OTHER_CURRENCY_WEIGHT
                if currency_id == tx.currency_id and amount and tx.amount:
                    closeness = math.exp(-abs(math.log(abs(tx.amount / amount))))
                scores[category_id] += similarity * closeness
        return sorted(scores, key=lambda category_id: (-scores[category_id], category_id))

    def hints(self, tx: Transaction) -> list[ExpenseCategory]:
        if not tx.place:
            return []
        same = tx.place.lower()
        ranked = self._ranked({same: 1}, tx) if same in self.purchases else []
        if len(ranked) < MAX_HINTS:
            words = place_words(tx.place)
            similar = {
                place: similarity for place, other in self.words.items()
                if place != same and (similarity := self._similarity(words, other)) >= SIMILAR_FROM
            }
            ranked += [category_id for category_id in self._ranked(similar, tx) if category_id not in ranked]
        return [self.categories[category_id] for category_id in ranked[:MAX_HINTS]]

    def is_mixed(self, place: str | None) -> bool:
        return len({category_id for category_id, *_ in self.purchases.get((place or '').lower(), [])}) > 1


@db_transaction.atomic
def choose(user: User, tx: Transaction, category: ExpenseCategory, remember: bool) -> list[int]:
    """Sets the owner's category, over any earlier one. Returns the expenses that got it."""
    # update() skips Transaction.save, which recomputes exchange rates
    expenses(user).filter(pk=tx.pk).update(category=category)
    updated = [tx.pk]
    if remember:
        rules = PlaceCategoryMapping.objects.filter(user=user, place_keyword__iexact=tx.place)
        rules.filter(match_type=PlaceCategoryMapping.MatchType.EXACT).delete()
        # A "contains" rule with the same text and category would break the unique constraint
        PlaceCategoryMapping.objects.update_or_create(
            user=user, place_keyword=tx.place, category=category,
            defaults={'match_type': PlaceCategoryMapping.MatchType.EXACT},
        )
        same_place = list(queue(user).filter(place__iexact=tx.place).values_list('id', flat=True))
        expenses(user).filter(pk__in=same_place).update(category=category)
        updated += same_place
    return updated
