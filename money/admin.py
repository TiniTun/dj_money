from django.contrib import admin
from django import forms

from .widgets import HierarchicalSelect

from .models import IncomeCategory
from .models import ExpenseCategory
from .models import Currency
from .models import BankCard
from .models import AccountType
from .models import Account
from .models import Transaction
from .models import BankExportFiles
from .models import ExchangeRate
from .models import TransactionCashback
from .models import GptLog
from .models import PlaceCategoryMapping
from .models import BankSource
from .models import TransactionCategoryLog
from .models import CategorySuggestion
from .models import Institution
from .models import Transfer
from .transfers import mark

admin.site.register(Currency)
admin.site.register(BankCard)
admin.site.register(AccountType)
admin.site.register(Account)
admin.site.register(BankExportFiles)
admin.site.register(ExchangeRate)
admin.site.register(TransactionCashback)

def get_hierarchical_choices():
    def add_category(category, choices, level=0):
        choices.append((category.pk, "---" * level + category.name))
        for child_category in ExpenseCategory.objects.filter(parent_category=category):
            add_category(child_category, choices, level + 1)
            
    choices = []
    for root_category in ExpenseCategory.objects.filter(parent_category__isnull=True):
        add_category(root_category, choices)
    return choices

class HierarchicalCategoryFormMixin(forms.ModelForm):
    category = forms.ChoiceField(choices=[("", "---------")], widget=HierarchicalSelect(), required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['category'].choices = [("", "---------")] + get_hierarchical_choices()

    def clean_category(self):
        category_id = self.cleaned_data.get('category')
        if not category_id:
            return None
        else:
            return ExpenseCategory.objects.get(pk=category_id)

class TransactionAdminForm(HierarchicalCategoryFormMixin):
    class Meta:
        model = Transaction
        fields = '__all__'

class PlaceCategoryMappingAdminForm(HierarchicalCategoryFormMixin):
     class Meta:
         model = PlaceCategoryMapping
         fields = '__all__'

@admin.register(PlaceCategoryMapping)
class PlaceCategoryMappingAdmin(admin.ModelAdmin):
    list_display = ('place_keyword', 'category', 'match_type', 'ask_claude', 'user')
    list_filter = ('user', 'match_type', 'ask_claude', 'category')
    search_fields = ('place_keyword', 'category__name')
    list_editable = ('category', 'match_type', 'ask_claude')
    form = PlaceCategoryMappingAdminForm

@admin.register(GptLog)
class GptLogAdmin(admin.ModelAdmin):
    list_display = ('celery_task_id', 'model_name', 'status', 'created_at', 'updated_at')
    list_filter = ('status', 'model_name', 'created_at')
    search_fields = ('celery_task_id', 'prompt', 'result')
    readonly_fields = ('celery_task_id', 'model_name', 'prompt', 'result', 'status', 'error_message', 'created_at', 'updated_at')

@admin.register(TransactionCategoryLog)
class TransactionCategoryLogAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'get_transaction_id', 'transaction__place', 'category_log', 'gpt_log')
    search_fields = ('transaction__id', 'category_log')
    list_select_related = ('transaction', 'gpt_log') # Optimization for performance

    @admin.display(description='Transaction ID', ordering='transaction__id')
    def get_transaction_id(self, obj):
        if obj.transaction:
            return obj.transaction.id
        return None

@admin.register(CategorySuggestion)
class CategorySuggestionAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'transaction__place', 'category', 'confidence', 'status', 'resolved_at', 'model_name')
    list_filter = ('status', 'confidence', 'model_name')
    search_fields = ('transaction__place',)
    raw_id_fields = ('transaction', 'gpt_log')
    list_select_related = ('transaction', 'category')

admin.site.register(Institution)

@admin.register(Transfer)
class TransferAdmin(admin.ModelAdmin):
    list_display = ('id', 'created_at', 'note', 'user')

@admin.register(BankSource)
class BankSourceAdmin(admin.ModelAdmin):
    list_display = ('name', 'code')
    search_fields = ('name', 'code')

class ExpenseCategoryInLine(admin.TabularInline):
    model = ExpenseCategory

class TransactionAdmin(admin.ModelAdmin):
    list_display = ('date', 'date_processing', 'transaction_type', 'category', 'income_category', 'amount', 'amount_currency_code', 'account', 'foreign_amount', 'foreign_currency', 'transfer', 'legacy_state', 'place', 'comment')
    list_filter = ('date', 'transaction_type', 'category', 'income_category', 'account', 'legacy_state')
    list_select_related = (
        'user', 'category', 'income_category', 'account__currency', 'currency', 'foreign_currency', 'transfer',
    )
    # The columns of the old scheme are kept until they are dropped, only to look at
    readonly_fields = ('currency', 'original_amount', 'original_currency', 'exchange_rate', 'to_account')
    raw_id_fields = ('transfer',)
    actions = ['mark_sorted']
    form = TransactionAdminForm

    @admin.display(description='Валюта')
    def amount_currency_code(self, obj):
        return obj.amount_currency.code

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        # A transfer entered by hand is in transit; a row the migration has not reached gets its
        # Transfer there, together with the other leg
        if obj.transaction_type == 'transfer' and not obj.transfer_id and obj.legacy_state is not None:
            mark(obj)

    @admin.action(description='Разобрано вручную')
    def mark_sorted(self, request, queryset):
        # Only rows whose amount is already right: in 'manual:currency' and 'manual:zero' it is yet to be
        # corrected. A row the migration has not reached (NULL) would be skipped by it forever if marked
        changed = queryset.filter(legacy_state__in=('manual:sign', 'manual:transfer')).update(legacy_state='done')
        skipped = queryset.filter(legacy_state__in=('manual:currency', 'manual:zero')).count()
        message = f'Отмечено разобранными записей: {changed}'
        if skipped:
            message += f'. Пропущено: {skipped} — их закрывают в форме записи, после исправления суммы.'
        self.message_user(request, message)

class IncomeCategoryAdmin(admin.ModelAdmin):
    list_display = ('name', 'parent_category', 'user',)
    list_filter = ('name', 'parent_category')

class ParentCategoryFilter(admin.SimpleListFilter):
    # Заголовок, который будет отображаться в админ-панели
    title = 'Is root category'
    # Параметр, который будет использоваться в URL
    parameter_name = 'is_root'

    def lookups(self, request, model_admin):
        # Варианты выбора для фильтра
        return (
            ('yes', 'Yes'),
            ('no', 'No'),
        )

    def queryset(self, request, queryset):
        # Логика фильтрации
        if self.value() == 'yes':
            return queryset.filter(parent_category__isnull=True)
        if self.value() == 'no':
            return queryset.filter(parent_category__isnull=False)

class ExpenseCategoryAdmin(admin.ModelAdmin):
    list_display = ('name', 'parent_category', 'is_spending', 'user',)
    list_filter = (ParentCategoryFilter, 'is_spending', 'user',)

admin.site.register(Transaction, TransactionAdmin)
admin.site.register(IncomeCategory, IncomeCategoryAdmin)
admin.site.register(ExpenseCategory, ExpenseCategoryAdmin)