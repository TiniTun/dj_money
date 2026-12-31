"""The queue of expenses without a category, and the owner's choices in it."""
import math
import re
from collections import defaultdict

from django.contrib.auth.models import User
from django.db import transaction as db_transaction
from django.db.models import Case, F, QuerySet, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from money.models import CategorySuggestion, ExpenseCategory, PlaceCategoryMapping, Transaction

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


def awaiting_check(user: User) -> QuerySet[Transaction]:
    """Expenses with a category from Claude that the owner has neither confirmed nor changed, also in the admin."""
    return expenses(user).filter(
        suggestion__status=CategorySuggestion.Status.APPLIED, category=F('suggestion__category'),
    ).order_by('-date', '-id')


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
        self.categories = {c.id: c for c in ExpenseCategory.objects.filter(
            user=user, for_categorized=True).select_related('parent_category').order_by('id')}
        self.purchases = defaultdict(list)  # place in lower case -> [(category id, amount, currency id, code)]
        self.names = {}  # place in lower case -> as the bank writes it
        # Unchecked answers of Claude are not the user's choices, so it must not learn from them
        rows = (
            expenses(user).filter(category__in=self.categories).exclude(place__isnull=True).exclude(place='')
            .exclude(pk__in=awaiting_check(user)).order_by('date', 'id')
        )
        # The amount and currency as Transaction.shown gives them
        for place, *purchase in rows.values_list(
            'place', 'category_id', Coalesce('foreign_amount', 'amount'),
            Coalesce('foreign_currency_id', 'account__currency_id'),
            Coalesce('foreign_currency__code', 'account__currency__code'),
        ):
            self.purchases[place.lower()].append(purchase)
            self.names.setdefault(place.lower(), place)
        self.words = {place: place_words(name) for place, name in self.names.items()}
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
        shown_amount, shown_currency = tx.shown
        for place, similarity in places.items():
            for category_id, amount, currency_id, _ in self.purchases[place]:
                closeness = OTHER_CURRENCY_WEIGHT
                if currency_id == shown_currency.id and amount and shown_amount:
                    closeness = math.exp(-abs(math.log(abs(shown_amount / amount))))
                scores[category_id] += similarity * closeness
        return sorted(scores, key=lambda category_id: (-scores[category_id], category_id))

    def similar(self, place: str) -> dict[str, float]:
        """Other places that share enough words with this one -> how similar they are."""
        words = place_words(place)
        return {
            other: similarity for other, other_words in self.words.items()
            if other != place.lower() and (similarity := self._similarity(words, other_words)) >= SIMILAR_FROM
        }

    def hints(self, tx: Transaction) -> list[ExpenseCategory]:
        suggestion = getattr(tx, 'suggestion', None)
        ranked = []
        if suggestion and suggestion.status == CategorySuggestion.Status.PENDING:
            ranked.append(suggestion.category_id)
        if tx.place:
            same = tx.place.lower()
            if same in self.purchases:
                ranked += self._ranked({same: 1}, tx)
            ranked += self._ranked(self.similar(tx.place), tx)
        found = [self.categories[category_id] for category_id in dict.fromkeys(ranked) if category_id in self.categories]
        return found[:MAX_HINTS]

    def is_mixed(self, place: str | None) -> bool:
        return len({category_id for category_id, *_ in self.purchases.get((place or '').lower(), [])}) > 1


@db_transaction.atomic
def choose(user: User, tx: Transaction, category: ExpenseCategory, remember: bool) -> list[int]:
    """Sets the owner's category, over any earlier one. Returns the expenses that got it."""
    expenses(user).filter(pk=tx.pk).update(category=category)
    updated = [tx.pk]
    if remember:
        rules = PlaceCategoryMapping.objects.filter(user=user, place_keyword__iexact=tx.place)
        rules.filter(match_type=PlaceCategoryMapping.MatchType.EXACT).delete()
        # A "contains" rule with the same text and category would break the unique constraint
        PlaceCategoryMapping.objects.update_or_create(
            user=user, place_keyword=tx.place, category=category,
            defaults={'match_type': PlaceCategoryMapping.MatchType.EXACT, 'ask_claude': False},
        )
        same_place = list(queue(user).filter(place__iexact=tx.place).values_list('id', flat=True))
        expenses(user).filter(pk__in=same_place).update(category=category)
        updated += same_place
    CategorySuggestion.objects.filter(transaction__in=updated).update(
        status=Case(
            When(category=category, then=Value(CategorySuggestion.Status.CONFIRMED)),
            default=Value(CategorySuggestion.Status.CHANGED),
        ),
        resolved_at=timezone.now(),
    )
    return updated


def confirm(user: User, ids: list[int]) -> list[int]:
    """The owner agrees with Claude's categories. Returns the expenses that were still waiting for that."""
    confirmed = list(awaiting_check(user).filter(pk__in=ids).values_list('id', flat=True))
    CategorySuggestion.objects.filter(
        transaction__in=confirmed, status=CategorySuggestion.Status.APPLIED,
    ).update(status=CategorySuggestion.Status.CONFIRMED, resolved_at=timezone.now())
    return confirmed
