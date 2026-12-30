from typing import Literal

from django.conf import settings
from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import Count, Q
from django.db.models.functions import Lower
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import NinjaAPI
from ninja.errors import HttpError
from ninja.security import django_auth

from money.dashboard.categories import CategoryTree
from money.dashboard.currency import BASE_CODE, RateBook, available_currencies
from money.dashboard.periods import (
    Period, dashboard_today, month_to_date, previous_month_to_date, week_to_date,
)
from money.dashboard.spending import recent, spending_transactions, spent, total_for, totals_by_category
from money.dashboard.status import (
    account_freshness, failed_imports, rates_status, stuck_pending_count,
)
from money.models import ExpenseCategory
from money.review import PAGE_SIZE, PlaceHistory, awaiting_check, can_remember, choose, confirm, expenses, queue
from money.schemas import (
    AccountStatusOut, CategoriesOut, CategoryOut, FailedImportOut, MeOut, RatesOut, RecentOut,
    RecentTransactionOut, ReviewCategoryOut, ReviewChoiceIn, ReviewChoiceOut, ReviewConfirmIn, ReviewItemOut,
    ReviewOut, StatusOut, SummaryOut, UncategorizedOut,
)

api = NinjaAPI(title='dj_money', auth=django_auth, docs_decorator=staff_member_required, urls_namespace='api')


def money(value) -> float:
    return round(float(value), 2)


def checked_currency(currency: str) -> str:
    if currency not in available_currencies():
        raise HttpError(400, 'Неизвестная валюта')
    return currency


def user_context(request):
    """What every dashboard endpoint starts from: today, the user's spending, and the rates."""
    today = dashboard_today()
    tree = CategoryTree(request.user)
    book = RateBook(available_currencies(), until=today)
    return today, tree, book, spending_transactions(request.user, tree)


@api.get('/me', response=MeOut)
def me(request):
    get_token(request)  # sets the CSRF cookie that the frontend needs for POST requests
    currencies = available_currencies()
    default = settings.DASHBOARD_DEFAULT_CURRENCY
    return {
        'username': request.user.get_username(),
        'default_currency': default if default in currencies else BASE_CODE,
        'currencies': currencies,
    }


@api.get('/dashboard/summary', response=SummaryOut)
def summary(request, currency: str = settings.DASHBOARD_DEFAULT_CURRENCY):
    currency = checked_currency(currency)
    today, tree, book, transactions = user_context(request)
    week_period, month_period = week_to_date(today), month_to_date(today)
    # The week can start in the previous month, so the unconverted count covers both periods.
    uncounted = total_for(transactions, Period(min(week_period.start, month_period.start), today), currency, book)
    return {
        'currency': currency,
        'as_of': today,
        'today': money(total_for(transactions, Period(today, today), currency, book).amount),
        'week': money(total_for(transactions, week_period, currency, book).amount),
        'month': money(total_for(transactions, month_period, currency, book).amount),
        'previous_month_to_date': money(total_for(transactions, previous_month_to_date(today), currency, book).amount),
        'unconverted': uncounted.unconverted,
    }


@api.get('/dashboard/categories', response=CategoriesOut)
def categories(request, currency: str = settings.DASHBOARD_DEFAULT_CURRENCY,
               period: Literal['week', 'month'] = 'month'):
    currency = checked_currency(currency)
    today, tree, book, transactions = user_context(request)
    bounds = week_to_date(today) if period == 'week' else month_to_date(today)
    totals = totals_by_category(transactions, bounds, currency, book, tree)
    return {
        'currency': currency,
        'period': period,
        'start': bounds.start,
        'end': bounds.end,
        'items': [CategoryOut(id=total.category_id, name=total.name, amount=money(total.amount)) for total in totals],
    }


@api.get('/dashboard/transactions/recent', response=RecentOut)
def recent_transactions(request, currency: str = settings.DASHBOARD_DEFAULT_CURRENCY):
    currency = checked_currency(currency)
    today, tree, book, transactions = user_context(request)
    items = []
    for tx in recent(transactions, today):
        converted = spent(tx, currency, book)
        shown_amount, shown_currency = tx.shown
        items.append(RecentTransactionOut(
            id=tx.id,
            date=tx.date,
            title=tx.place or tx.comment,
            category=tx.category.name if tx.category else None,
            amount=None if converted is None else money(converted),
            original_amount=money(abs(shown_amount)),
            original_currency=shown_currency.code,
        ))
    return {'currency': currency, 'items': items}


@api.get('/dashboard/status', response=StatusOut)
def status(request):
    today = dashboard_today()
    rates = rates_status(today)
    uncategorized = queue(request.user).count()
    return {
        'accounts': [AccountStatusOut(**vars(account)) for account in account_freshness(request.user, today)],
        'rates': RatesOut(last_date=rates.last_date, level=rates.level),
        'uncategorized': UncategorizedOut(count=uncategorized, level='warn' if uncategorized else 'ok'),
        'failed_imports': [FailedImportOut(**vars(item)) for item in failed_imports(request.user)],
        'stuck_pending': stuck_pending_count(request.user, timezone.now()),
    }


@api.get('/review', response=ReviewOut)
def review(request, tab: Literal['pending', 'applied'] = 'pending', after: int | None = None):
    """One tab, newest first; `after` is the last expense of the previous page, still in the tab or not."""
    pending, applied = queue(request.user), awaiting_check(request.user)
    page = (applied if tab == 'applied' else pending).select_related(
        'account__currency', 'currency', 'foreign_currency', 'category', 'suggestion')
    if after is not None:
        last = get_object_or_404(expenses(request.user), pk=after)
        page = page.filter(Q(date__lt=last.date) | Q(date=last.date, id__lt=last.id))
    same_place = dict(
        pending.order_by().annotate(key=Lower('place')).values_list('key').annotate(count=Count('id'))
    )
    history = PlaceHistory(request.user)
    items = list(page[:PAGE_SIZE + 1])
    return {
        'totals': {'pending': pending.count(), 'applied': applied.count()},
        'has_more': len(items) > PAGE_SIZE,
        'items': [ReviewItemOut(
            id=tx.id,
            date=tx.date,
            title=tx.place or tx.comment,
            account=tx.account.name,
            amount=money(abs(tx.shown[0])),
            currency=tx.shown[1].code,
            hints=[{'id': category.id, 'name': category.name} for category in history.hints(tx)],
            can_remember=can_remember(tx),
            mixed=history.is_mixed(tx.place),
            # Postgres and Python lower some letters differently, so the place may be missing
            same_place=same_place.get(tx.place.lower(), 1) - 1 if tx.place and tab == 'pending' else 0,
            category={'id': tx.category.id, 'name': tx.category.name} if tx.category else None,
        ) for tx in items[:PAGE_SIZE]],
    }


@api.get('/review/categories', response=list[ReviewCategoryOut])
def review_categories(request):
    categories = ExpenseCategory.objects.filter(user=request.user, for_categorized=True)
    return [
        ReviewCategoryOut(id=c.id, name=c.name, parent=c.parent_category.name if c.parent_category else None)
        for c in categories.select_related('parent_category').order_by('name', 'id')
    ]


@api.post('/review/confirm', response=ReviewChoiceOut)
def review_confirm(request, body: ReviewConfirmIn):
    return {'updated': confirm(request.user, body.ids)}


@api.post('/review/{transaction_id}', response=ReviewChoiceOut)
def review_choice(request, transaction_id: int, choice: ReviewChoiceIn):
    tx = get_object_or_404(expenses(request.user), pk=transaction_id)
    category = ExpenseCategory.objects.filter(user=request.user, pk=choice.category_id).first()
    if category is None:
        raise HttpError(400, 'Неизвестная категория')
    if choice.remember and not can_remember(tx):
        raise HttpError(400, 'Для этого расхода нельзя создать правило')
    return {'updated': choose(request.user, tx, category, choice.remember)}
