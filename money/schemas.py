from datetime import date, datetime

from ninja import Schema

from money.dashboard.status import Level


class MeOut(Schema):
    username: str
    default_currency: str
    currencies: list[str]


class SummaryOut(Schema):
    currency: str
    as_of: date
    today: float
    week: float
    month: float
    previous_month_to_date: float
    unconverted: int


class CategoryOut(Schema):
    id: int | None
    name: str
    amount: float


class CategoriesOut(Schema):
    currency: str
    period: str
    start: date
    end: date
    items: list[CategoryOut]


class RecentTransactionOut(Schema):
    id: int
    date: date
    title: str
    category: str | None
    amount: float | None
    original_amount: float
    original_currency: str | None


class RecentOut(Schema):
    currency: str
    items: list[RecentTransactionOut]


class AccountStatusOut(Schema):
    name: str
    last_date: date
    days: int
    level: Level


class RatesOut(Schema):
    last_date: date | None
    level: Level


class UncategorizedOut(Schema):
    count: int
    level: Level


class FailedImportOut(Schema):
    source: str
    uploaded_at: datetime


class StatusOut(Schema):
    accounts: list[AccountStatusOut]
    rates: RatesOut
    uncategorized: UncategorizedOut
    failed_imports: list[FailedImportOut]
    stuck_pending: int


class HintOut(Schema):
    id: int
    name: str


class ReviewItemOut(Schema):
    id: int
    date: date
    title: str
    account: str
    amount: float
    currency: str | None
    hints: list[HintOut]
    can_remember: bool
    mixed: bool  # different categories were chosen for this place before
    same_place: int  # other expenses of this place in the queue
    category: HintOut | None  # Claude's answer that waits for a check


class ReviewTotalsOut(Schema):
    pending: int  # without a category
    applied: int  # categorized by Claude, not checked yet


class ReviewOut(Schema):
    totals: ReviewTotalsOut  # whole tabs, not only this page
    has_more: bool
    items: list[ReviewItemOut]


class ReviewCategoryOut(Schema):
    id: int
    name: str
    parent: str | None


class ReviewChoiceIn(Schema):
    category_id: int
    remember: bool = False


class ReviewConfirmIn(Schema):
    ids: list[int]


class ReviewChoiceOut(Schema):
    updated: list[int]  # expenses that the owner's answer was applied to
