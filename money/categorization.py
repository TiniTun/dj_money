"""Asks Claude for categories of expenses that no rule covers."""
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

import anthropic
from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction as db_transaction
from django.db.models import QuerySet

from money.models import CategorySuggestion, GptLog, Transaction
from money.review import PlaceHistory, queue

RULES = (Path(__file__).parent / 'prompts' / 'categorize.md').read_text(encoding='utf-8')
MAX_PLACES = 4
MAX_AMOUNTS = 8
MAX_EXAMPLES = 5
# The SDK also retries twice; together it must fit into CELERY_TASK_TIME_LIMIT
TIMEOUT_SECONDS = 180

LONG_NUMBER = re.compile(r'\d(?:[ -]?\d){6,}')
TRANSFER_RECIPIENT = re.compile(r'\b(transfer (?:to|from)|перевод)\b.*', re.IGNORECASE)


class UnusableAnswer(Exception):
    """Claude answered, but there is nothing to save."""


@dataclass
class Request:
    expenses: list[Transaction]
    category_ids: list[int]
    system: str
    text: str


def mask(text: str) -> str:
    """Hides account and card numbers, transfer recipients and the words from the settings."""
    text = ' '.join(text.split())
    text = TRANSFER_RECIPIENT.sub(r'\1 #', LONG_NUMBER.sub('#', text))
    for word in filter(None, settings.CATEGORIZATION_MASK_WORDS):
        text = re.sub(re.escape(word), '#', text, flags=re.IGNORECASE)
    return text


def waiting(user: User) -> QuerySet[Transaction]:
    """Expenses that Claude has not been asked about yet."""
    return queue(user).filter(suggestion__isnull=True).exclude(place__isnull=True).exclude(place='')


def _history_text(history: PlaceHistory, tx: Transaction) -> str:
    same = tx.place.lower()
    places = [same] if same in history.purchases else []
    similar = history.similar(tx.place)
    places += sorted(similar, key=lambda place: (-similar[place], place))
    blocks = []
    for place in places[:MAX_PLACES]:
        amounts = defaultdict(list)
        for category_id, amount, _, currency in history.purchases[place]:
            amounts[category_id].append(f'{abs(amount):.2f} {currency or "?"}')
        lines = [
            f'{category_id} {escape(history.categories[category_id].name)}: {len(values)} purchases, '
            f'latest amounts {", ".join(values[-MAX_AMOUNTS:])}'
            for category_id, values in sorted(amounts.items(), key=lambda item: -len(item[1]))
        ]
        match = 'same' if place == same else 'similar'
        merchant = quoteattr(mask(history.names[place]))
        blocks.append(f'<history match="{match}" merchant={merchant}>\n' + '\n'.join(lines) + '\n</history>')
    return '\n'.join(blocks) or '<history>none</history>'


def _categories_text(history: PlaceHistory) -> str:
    places = defaultdict(Counter)
    for place, purchases in history.purchases.items():
        for category_id, *_ in purchases:
            places[category_id][mask(history.names[place])] += 1
    lines = []
    for category in history.categories.values():
        parent = f'{category.parent_category.name} / ' if category.parent_category else ''
        examples = '; '.join(place for place, _ in places[category.id].most_common(MAX_EXAMPLES))
        lines.append(f'{category.id}: {parent}{category.name}' + (f' (e.g. {examples})' if examples else ''))
    return '\n'.join(lines)


def build_request(user: User, expenses: list[Transaction]) -> Request:
    history = PlaceHistory(user)
    text = '\n'.join(
        f'<expense n="{n}" merchant={quoteattr(mask(tx.place))} '
        f'amount="{abs(tx.amount):.2f} {tx.currency.code if tx.currency else "?"}" date="{tx.date}">\n'
        f'{_history_text(history, tx)}\n</expense>'
        for n, tx in enumerate(expenses, 1)
    )
    return Request(expenses, list(history.categories), RULES + _categories_text(history), text)


def ask(request: Request) -> tuple[str, str]:
    """Claude's answer as JSON text and the model that gave it. Raises UnusableAnswer or an anthropic.APIError."""
    client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY, timeout=TIMEOUT_SECONDS)
    answer = {
        'type': 'object',
        'properties': {
            'n': {'type': 'integer'},
            'category_id': {'type': 'integer', 'enum': request.category_ids},
            'confidence': {'type': 'string', 'enum': CategorySuggestion.Confidence.values},
        },
        'required': ['n', 'category_id', 'confidence'],
        'additionalProperties': False,
    }
    response = client.beta.messages.create(
        model=settings.CATEGORIZATION_MODEL,
        # If a safety filter declines the request by mistake, the API asks another model by itself
        betas=['server-side-fallback-2026-07-01'],
        fallbacks='default',
        max_tokens=16000,
        # The rules and categories repeat in every batch of an import
        system=[{'type': 'text', 'text': request.system, 'cache_control': {'type': 'ephemeral'}}],
        messages=[{'role': 'user', 'content': request.text}],
        output_config={
            'effort': 'medium',
            'format': {'type': 'json_schema', 'schema': {
                'type': 'object',
                'properties': {'results': {'type': 'array', 'items': answer}},
                'required': ['results'],
                'additionalProperties': False,
            }},
        },
    )
    # A refusal, a cut-off or a broken schema: the text can't be trusted to be complete
    if response.stop_reason != 'end_turn':
        raise UnusableAnswer(f'Claude stopped with "{response.stop_reason}"')
    texts = [block.text for block in response.content if block.type == 'text']
    if not texts:
        raise UnusableAnswer('Claude returned no text')
    return texts[-1], response.model


def save_answers(request: Request, text: str, log: GptLog) -> int:
    """Saves the usable answers and returns their number. Confident ones also become the category."""
    try:
        answers = {}
        for result in json.loads(text)['results']:
            answers.setdefault(result['n'], (result['category_id'], result['confidence']))
    except (ValueError, KeyError, TypeError) as error:
        raise UnusableAnswer(f'Unexpected answer: {error!r}') from error

    usable = [
        (tx, *answers[n]) for n, tx in enumerate(request.expenses, 1)
        if n in answers and answers[n][0] in request.category_ids
        and answers[n][1] in CategorySuggestion.Confidence.values
    ]
    if not usable:
        raise UnusableAnswer('No usable answers for the expenses that were sent')
    return sum(_save_answer(tx, category_id, confidence, log) for tx, category_id, confidence in usable)


@db_transaction.atomic
def _save_answer(tx: Transaction, category_id: int, confidence: str, log: GptLog) -> bool:
    # The lock makes a simultaneous choice of the owner wait, so it is always applied last
    if not Transaction.objects.select_for_update().filter(pk=tx.pk, category__isnull=True).first():
        return False
    is_sure = confidence == CategorySuggestion.Confidence.HIGH
    _, created = CategorySuggestion.objects.get_or_create(transaction=tx, defaults={
        'category_id': category_id,
        'confidence': confidence,
        'status': CategorySuggestion.Status.APPLIED if is_sure else CategorySuggestion.Status.PENDING,
        'model_name': log.model_name,
        'gpt_log': log,
    })
    if created and is_sure:
        # update() skips Transaction.save, which recomputes exchange rates
        Transaction.objects.filter(pk=tx.pk).update(category_id=category_id)
    return created
