from django.core.management.base import BaseCommand, CommandError

from money.ledger_migration import UNCONVERTED, Report, migrate, pending
from money.models import Account, Transaction

REASONS = {
    None: 'ещё не перенесена',
    'manual:currency': 'нет суммы в валюте счёта',
    'manual:sign': 'знак суммы не подходит к типу записи',
    'manual:zero': 'нулевая сумма',
    'manual:transfer': 'неизвестен счёт или сумма встречной записи',
    'manual:duplicate': 'совпадает с другой записью по старому ключу',
}
DOUBTS = {
    'rate': 'курс сильно отличается от рыночного',
    'income': 'рядом есть похожий доход на счёте получателя',
}


class Command(BaseCommand):
    help = 'Move the history to amounts in the account currency and to transfers of one or two legs.'

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument('--dry-run', action='store_true', help='Print the same report and save nothing.')
        mode.add_argument('--check', action='store_true', help='Only list the rows that are not sorted out yet; fail if there are any.')

    def handle(self, *args, **options):
        if options['check']:
            self.check_pending()
            return
        self.print_report(migrate(dry_run=options['dry_run']))
        if options['dry_run']:
            self.stdout.write(self.style.WARNING('Пробный запуск: ничего не сохранено.'))
        else:
            self.stdout.write(self.style.SUCCESS('Изменения сохранены.'))

    def check_pending(self):
        rows = list(pending().order_by('id').select_related('account__currency', 'currency'))
        self.print_rows(rows)
        if rows:
            raise CommandError(f'Не разобрано записей: {len(rows)}.')
        self.stdout.write(self.style.SUCCESS('Все записи перенесены и разобраны.'))

    def print_report(self, report: Report):
        self.stdout.write(f'Обработано записей: {sum(report.rules.values())}')
        self.stdout.write(f'  сумма уже в валюте счёта: {report.rules["rule1"]}')
        self.stdout.write(f'  сумма переведена в валюту счёта: {report.rules["rule2"]}')
        self.stdout.write(f'  суммы не тронуты, нужно решение владельца: {report.rules["manual"]}')
        self.stdout.write(f'Создано переводов: {report.transfers}')
        self.stdout.write(f'  доходов связано с переводами: {report.linked_incomes}')
        self.stdout.write(f'  встречных записей создано: {report.created_legs}')
        self.stdout.write(f'Ключей дедупликации поставлено: {report.keys}')

        codes = dict(Account.objects.filter(id__in=report.balances).values_list('id', 'currency__code'))
        changed = [(*balance, codes[pk]) for pk, balance in report.balances.items() if balance[1] != balance[2]]
        self.stdout.write(f'Остатки счетов, которые изменились (до → после): {len(changed)}')
        if changed:
            self.stdout.write('  (сумма «до» может смешивать валюты, если на счёте были записи в другой валюте)')
        for name, before, after, code in changed:
            self.stdout.write(f'  {name}: {before:.2f} {code} → {after:.2f} {code}')

        self.stdout.write(f'Разобрать вручную: {len(report.manual)}')
        self.print_rows(report.manual_rows)

        self.stdout.write(f'Проверьте: {len(report.doubtful)}')
        self.stdout.write(f'  Не проверено по курсу: {report.unchecked} (нет курса на дату)')
        for (_, reason), tx in zip(report.doubtful, report.doubtful_rows):
            self.stdout.write(f'  {tx.id} · {tx.date} · {tx.account.name} · {tx.amount} {tx.account.currency.code} · {DOUBTS[reason]}')

    def print_rows(self, rows: list[Transaction]):
        for tx in rows:
            # A converted row keeps the old currency column, but its amount is in the account currency
            currency = tx.currency if tx.legacy_state in (None, *UNCONVERTED) else tx.account.currency
            code = currency.code if currency else 'валюта не указана'
            reason = REASONS.get(tx.legacy_state, 'причина не описана')
            state = f'{tx.legacy_state} ({reason})' if tx.legacy_state else reason
            self.stdout.write(f'  {tx.id} · {tx.date} · {tx.account.name} · {tx.amount} {code} · {state}')
