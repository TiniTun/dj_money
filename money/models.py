from datetime import timedelta
from decimal import Decimal

from django.db import models
from django.contrib.auth.models import User
from .validators import validate_file_extension

# Rates are refreshed daily, so an older one means the daily update has stopped working
STALE_RATE_AFTER = timedelta(days=7)


class ExpenseCategory(models.Model):
    name = models.CharField(max_length=255)
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    parent_category = models.ForeignKey('self', null=True, blank=True, on_delete=models.CASCADE)
    for_categorized = models.BooleanField(default=True, help_text="Use this category for categorization of transactions")
    is_spending = models.BooleanField(default=True, help_text='Учитывать в тратах на дашборде')

    def __str__(self):
        return self.name

class IncomeCategory(models.Model):
    name = models.CharField(max_length=255)
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    parent_category = models.ForeignKey('self', null=True, blank=True, on_delete=models.CASCADE)


    def __str__(self):
        return self.name
    
class Currency(models.Model):
    code = models.CharField(max_length=3)
    name = models.CharField(max_length=255)

    def __str__(self):
        return f"{self.name} ({self.code})"

class ExchangeRate(models.Model):
    source_currency = models.ForeignKey(Currency, related_name='source_currency', on_delete=models.CASCADE)
    target_currency = models.ForeignKey(Currency, related_name='target_currency', on_delete=models.CASCADE)
    exchange_rate = models.DecimalField(max_digits=18, decimal_places=6)
    date = models.DateField()

    class Meta:
        unique_together = ('source_currency', 'target_currency', 'date')

    def __str__(self):
        return f"{self.date}: 1 {self.source_currency.code} = {self.exchange_rate} {self.target_currency.code}"

class BankCard(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    card_number = models.CharField(max_length=19)  # XXXX-XXXX-XXXX-XXXX
    card_number_last = models.CharField(max_length=4)
    card_name = models.CharField(max_length=255)
    bank_name = models.CharField(max_length=255)

    def __str__(self):
        return f"{self.card_name} ({self.card_number})"



class AccountType(models.Model):
    name = models.CharField(max_length=255)

    def __str__(self):
        return self.name

class Institution(models.Model):
    """A bank or another organisation that holds accounts."""
    name = models.CharField('название', max_length=255)
    country = models.CharField('страна', max_length=2)

    class Meta:
        verbose_name = 'организация'
        verbose_name_plural = 'организации'

    def __str__(self):
        return self.name

class Account(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    name = models.CharField(max_length=255)
    account_type = models.ForeignKey(AccountType, on_delete=models.CASCADE)
    currency = models.ForeignKey(Currency, on_delete=models.CASCADE, default=1)
    bank_card = models.ForeignKey(BankCard, null=True, blank=True, on_delete=models.SET_NULL)
    default = models.BooleanField(default=False)
    account_number = models.CharField(max_length=255, default='')
    balance = models.DecimalField(max_digits=10, decimal_places=2)
    institution = models.ForeignKey(
        Institution, verbose_name='организация', on_delete=models.SET_NULL, null=True, blank=True,
    )
    has_statements = models.BooleanField('есть выписки', default=True)
    is_active = models.BooleanField('действующий', default=True)

    def __str__(self):
        return self.name

class BankSource(models.Model):
    """Represents a source of a bank statement, e.g., a bank."""
    name = models.CharField(max_length=100, unique=True, help_text="Human-readable name of the bank (e.g., 'Halyk Bank').")
    code = models.SlugField(max_length=20, unique=True, help_text="A unique code for programmatic access (e.g., 'halyk').")
    parser = models.CharField(max_length=255, null=True, blank=True, help_text="Name parser's Class")

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

class BankExportFiles(models.Model):
    class Status(models.TextChoices):
        PENDING = 'PENDING', 'В ожидании'
        PROCESSING = 'PROCESSING', 'В обработке'
        COMPLETED = 'COMPLETED', 'Завершено'
        FAILED = 'FAILED', 'Ошибка'

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='statement_imports') 
    description = models.CharField(max_length=255, blank=True)
    document = models.FileField(upload_to='files/', validators=[validate_file_extension], null=True, blank=True)
    source = models.ForeignKey(BankSource, on_delete=models.PROTECT, help_text="Source bank")
    uploaded_at = models.DateTimeField(auto_now_add=True, help_text="Date and time of file upload")
    processed_at = models.DateTimeField(null=True, blank=True)
    s3_file_key = models.CharField(max_length=1024, help_text="Files key in S3", blank=True, null=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    notes = models.TextField(blank=True, help_text="Notes or comments about the import process")

    class Meta:
        unique_together = ('user', 's3_file_key', 'source')
        ordering = ['-uploaded_at']

    def __str__(self):
        return f"Import {self.id} to {self.uploaded_at.strftime('%Y-%m-%d %H:%M')} - {self.status}"

class Transfer(models.Model):
    """Links the legs of one movement of money between the owner's accounts."""
    user = models.ForeignKey(User, verbose_name='пользователь', on_delete=models.CASCADE)
    note = models.TextField('заметка', blank=True)
    created_at = models.DateTimeField('создан', auto_now_add=True)

    class Meta:
        verbose_name = 'перевод'
        verbose_name_plural = 'переводы'

    def __str__(self):
        return f'Перевод {self.pk}'

class Transaction(models.Model):
    TRANSACTION_TYPE = (
        ('expense', 'Расход'),
        ('income', 'Доход'),
        ('transfer', 'Перевод'),
    )

    user = models.ForeignKey(User, on_delete=models.CASCADE)
    category = models.ForeignKey(ExpenseCategory, on_delete=models.SET_NULL, null=True, blank=True)
    income_category = models.ForeignKey(IncomeCategory, on_delete=models.SET_NULL, null=True, blank=True)
    transaction_type = models.CharField(max_length=10, choices=TRANSACTION_TYPE)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.ForeignKey(Currency, default=1, on_delete=models.SET_NULL, null=True, blank=True)
    original_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    original_currency = models.ForeignKey(Currency, default=1, on_delete=models.SET_NULL, related_name='%(class)s_original_currency', null=True, blank=True)
    exchange_rate = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    date = models.DateField()
    date_processing = models.DateField(default=None)
    comment = models.TextField(blank=True)
    place = models.TextField(blank=True, null=True)
    account = models.ForeignKey(Account, on_delete=models.PROTECT, default=1)
    to_account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name='%(class)s_to_account', null=True, blank=True)
    statement_import = models.ForeignKey(BankExportFiles, on_delete=models.SET_NULL, null=True, blank=True, related_name='transactions')
    # The amount in the currency of the purchase, when it differs from the account currency
    foreign_amount = models.DecimalField('сумма в иностранной валюте', max_digits=14, decimal_places=2, null=True, blank=True)
    foreign_currency = models.ForeignKey(
        Currency, verbose_name='иностранная валюта', on_delete=models.PROTECT, related_name='+', null=True, blank=True,
    )
    transfer = models.ForeignKey(
        Transfer, verbose_name='перевод', on_delete=models.SET_NULL, related_name='legs', null=True, blank=True,
    )
    # Identifies a statement line within its account; NULL means no key and never collides
    dedup_key = models.CharField('ключ дедупликации', max_length=64, null=True, blank=True)
    # NULL: not migrated to the ledger yet; otherwise 'done', 'manual:currency', 'manual:sign',
    # 'manual:zero' or 'manual:transfer'
    legacy_state = models.CharField('состояние переноса', max_length=20, null=True, blank=True, default='done')

    class Meta:
        ordering = ['-date']
        constraints = [
            models.UniqueConstraint(fields=['account', 'dedup_key'], name='unique_dedup_key_per_account'),
            models.CheckConstraint(
                condition=models.Q(foreign_amount__isnull=True, foreign_currency__isnull=True)
                | models.Q(foreign_amount__isnull=False, foreign_currency__isnull=False),
                name='foreign_pair_both_or_neither',
                violation_error_message='Сумма и валюта у продавца заполняются вместе',
            ),
        ]

    def __str__(self):
        return f"{self.user} - {self.transaction_type} - {self.amount}"

    @property
    def amount_currency(self) -> Currency:
        """The currency `amount` is in."""
        # Temporary: a row without a sum in the account currency, or not migrated yet, keeps the old one.
        # Goes away with the old columns once the history is migrated and sorted.
        if self.legacy_state in (None, 'manual:currency') and self.currency_id:
            return self.currency
        return self.account.currency

    @property
    def shown(self) -> tuple[Decimal, Currency]:
        """What the owner saw when paying: the merchant amount if there is one, else `amount`."""
        if self.foreign_currency_id:
            return self.foreign_amount, self.foreign_currency
        return self.amount, self.amount_currency

class TransactionCashback(models.Model):
    transaction = models.ForeignKey(Transaction, on_delete=models.CASCADE)
    real_amount = models.DecimalField(max_digits=10, decimal_places=2)
    cashback = models.DecimalField(max_digits=10, decimal_places=2)
    
    def __str__(self):
        return f'{self.transaction.date}: {self.transaction.amount} {self.transaction.account.currency.code}, {self.real_amount}, {self.cashback}'

class GptLog(models.Model):
    """Model for logging requests to GPT models."""
    class Status(models.TextChoices):
        PENDING = 'PENDING', 'В ожидании'
        SUCCESS = 'SUCCESS', 'Успешно'
        FAILED = 'FAILED', 'Ошибка'

    celery_task_id = models.CharField(max_length=255, unique=True, db_index=True, help_text="Celery task ID")
    model_name = models.CharField(max_length=100, help_text="The name of the model used")
    prompt = models.TextField(help_text="The full prompt sent to the model")
    result = models.TextField(blank=True, help_text="The full result received from the model")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Log for task {self.celery_task_id} - {self.status}"
    
class TransactionCategoryLog(models.Model):
    """Model for logging categories assigned to GPT models."""
    transaction = models.ForeignKey(Transaction, on_delete=models.CASCADE)
    category_log = models.CharField(max_length=255)
    gpt_log = models.ForeignKey(GptLog, on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.created_at} - {self.transaction.id} - {self.category_log}'


class CategorySuggestion(models.Model):
    """Claude's answer about one expense and what the owner decided about it."""
    class Confidence(models.TextChoices):
        HIGH = 'high', 'Уверен'
        LOW = 'low', 'Не уверен'

    class Status(models.TextChoices):
        PENDING = 'pending', 'Ждёт владельца'
        APPLIED = 'applied', 'Записан Claude'
        CONFIRMED = 'confirmed', 'Подтверждён'
        CHANGED = 'changed', 'Исправлен'

    transaction = models.OneToOneField(Transaction, on_delete=models.CASCADE, related_name='suggestion')
    category = models.ForeignKey(ExpenseCategory, on_delete=models.CASCADE)
    confidence = models.CharField(max_length=10, choices=Confidence.choices)
    status = models.CharField(max_length=10, choices=Status.choices)
    model_name = models.CharField(max_length=100)
    gpt_log = models.ForeignKey(GptLog, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True, help_text='When the owner decided')

    def __str__(self):
        return f'{self.transaction_id} - {self.category} - {self.status}'


class PlaceCategoryMapping(models.Model):
    """A dictionary to automatically map a place/keyword to a category."""
    class MatchType(models.TextChoices):
        EXACT = 'EXACT', 'Точное совпадение'
        CONTAINS = 'CONTAINS', 'Содержит'

    user = models.ForeignKey(User, on_delete=models.CASCADE, help_text="The user this rule belongs to.")
    place_keyword = models.CharField(max_length=255, db_index=True, help_text="Keyword to match in the transaction's place/comment.")
    category = models.ForeignKey(ExpenseCategory, on_delete=models.CASCADE, help_text="The category to assign if a match is found.")
    match_type = models.CharField(max_length=10, choices=MatchType.choices, default=MatchType.CONTAINS)
    ask_claude = models.BooleanField(
        'решает Claude', default=False,
        help_text='Не ставить категорию по этому правилу, а спросить Claude: для мест, где продают разное.',
    )

    class Meta:
        unique_together = ('user', 'place_keyword', 'category')
        ordering = ['-id']

    def __str__(self):
        return f"'{self.place_keyword}' -> '{self.category.name}' for {self.user.username}"