# Учёт переводов, этап 1 (схема и история): план

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `amount` каждой записи лежит в валюте её счёта, переводы хранятся как `Transfer` из одной или двух записей, импорт узнаёт дубли по `dedup_key`, а старые поля сумм и валют удалены.

**Architecture:** Три выката. А добавляет новые поля и модели рядом со старыми и команду `migrate_ledger`; поведение не меняется, владелец смотрит `--dry-run` на живой базе. Б переводит весь код на новые поля и в то же окно обслуживания переносит историю. В удаляет старые поля после того, как список «разобрать вручную» опустел. Временное поле `Transaction.legacy_state` отмечает, какие записи перенесены, и уходит вместе со старыми полями.

**Tech Stack:** Django 5.2, PostgreSQL 17, Celery, django-ninja. Фронтенд не меняется: форма ответов API прежняя.

**Spec:** `docs/superpowers/specs/2026-12-30-transfers-ledger-design.md`, раздел «Этапы», этап 1. Исполнитель читает и план, и документ.

## Global Constraints

- Репозиторий публичный: в коде, тестах и коммитах нет реальных сумм, мест, имён и номеров счетов.
- Суммы считаются в `Decimal`. `float` в расчётах сумм не используется.
- `amount` всегда в валюте счёта и со знаком: минус списание, плюс зачисление.
- `foreign_amount` и `foreign_currency` заполнены оба или пусты оба; знак `foreign_amount` тот же, что у `amount`.
- Миграция истории не меняет суммы молча и не теряет строки: всё, что не подошло под правила, получает `legacy_state='manual:…'` и попадает в отчёт.
- Окно сопоставления и «усыновления» записей: 5 дней включительно (`timedelta(days=5)`).
- CI запускает `python manage.py makemigrations --check --dry-run` и `python manage.py test`: каждая правка моделей идёт со своей миграцией.
- Тесты пишутся через фабрики `money/testing.py`, файлы тестов лежат рядом: `money/test_*.py`.
- Комментарии в коде по-английски, строки для владельца по-русски, как в остальном проекте.
- В рабочем дереве есть чужие незакоммиченные правки `README.md` и каталог `.claude/`: в коммиты плана они не входят (`git add` только названных файлов).
- В этап не входят: `TransferRule`, `BalanceCheckpoint`, `RejectedPair`, `candidates()`, новый формат парсеров, все строки BCC, вкладка «Переводы». Это этапы 2 и 3.

## Review Focus

- Строка выписки без даты или суммы (парсер CommBank отдаёт `None` при плохой дате): строка уходит в ошибки импорта, остальные загружаются. Тест в Task 6.
- На счёте две записи без ключа с той же суммой в пределах 5 дней: импорт не выбирает наугад, создаёт новую запись. Тест в Task 6.
- Курс в строке BCC не разобрался или равен нулю: запись создаётся с `amount`, `foreign_*` пустые, подстановки 1.55 нет. Тест в Task 6.
- `migrate_ledger` запущена второй раз: ни одна запись не меняется, встречные записи не удваиваются. Тест в Task 3.
- Два старых перевода на одну сумму в один день и один доход на счёте получателя: доход связывается один раз, второму переводу создаётся своя встречная запись. Тест в Task 3.

## Структура файлов

| Файл | Ответственность |
|---|---|
| `money/models.py` | схема |
| `money/dedup.py` (новый) | ключ дедупликации |
| `money/transfers.py` (новый) | создание и разбор переводов, инварианты |
| `money/ledger_migration.py` (новый, удаляется в Task 8) | правила переноса истории и отчёт |
| `money/management/commands/migrate_ledger.py` (новый, удаляется в Task 8) | запуск переноса, `--dry-run`, `--check` |
| `money/importing.py` (новый) | строки парсера → записи; вынесено из `money/tasks.py` |
| `money/test_ledger.py` (новый) | тесты `dedup`, `transfers`, переноса истории |
| `money/test_import.py` (новый) | тесты импорта |

До Task 5 в базе действует старый уникальный ключ записей, а старый `Transaction.save()` требует `to_account` у переводов. Поэтому в Task 1–3 тесты не создают две записи, одинаковые по всем полям старого ключа, а код переводов и переноса пишет через `QuerySet.update()` и `bulk_create`.

---

## Выкат А: рядом со старым

### Task 1: схема

**Files:** `money/models.py`, `money/admin.py`, `money/migrations/0034_ledger_expand.py`, `money/test_ledger.py`.

**Produces:**

- `Institution`: `name` `CharField(255)`, `country` `CharField(2)`; `__str__` отдаёт `name`.
- `Account`: `institution` (FK, `null`, `blank`, `SET_NULL`), `has_statements` (`BooleanField`, `default=True`), `is_active` (`BooleanField`, `default=True`). `balance` пока остаётся.
- `Transfer`: `user` (FK, `CASCADE`), `note` (`TextField`, `blank`), `created_at` (`auto_now_add`).
- `Transaction`:
  - `amount` становится `DecimalField(max_digits=14, decimal_places=2)`;
  - `account` получает `on_delete=PROTECT`;
  - `foreign_amount` `DecimalField(14, 2, null, blank)`, `foreign_currency` (FK на `Currency`, `null`, `blank`, `PROTECT`, `related_name='+'`);
  - `transfer` (FK на `Transfer`, `null`, `blank`, `SET_NULL`, `related_name='legs'`);
  - `dedup_key` `CharField(64, null, blank)` и `UniqueConstraint(fields=['account', 'dedup_key'], name='unique_dedup_key_per_account')`;
  - `legacy_state` `CharField(20, null, blank, default=None)`. Значения: `None` (не перенесена), `'done'`, `'manual:currency'`, `'manual:sign'`, `'manual:zero'`, `'manual:transfer'`, `'manual:duplicate'`.
- Старые поля, `unique_together` и `save()` не трогаются.

- [ ] **Step 1: тест** в `money/test_ledger.py`, класс `SchemaTests` (в `setUp` пользователь, валюта AUD, счета `self.account` и `self.savings`; `DAY = date(2026, 10, 20)`):

```python
def test_dedup_key_is_unique_per_account_and_empty_keys_do_not_collide(self):
    first = create_transaction(self.account, -10, DAY)
    second = create_transaction(self.account, -11, DAY)
    other = create_transaction(self.savings, -10, DAY)
    Transaction.objects.filter(pk__in=[first.pk, other.pk]).update(dedup_key='k')  # different accounts: allowed
    with self.assertRaises(IntegrityError), transaction.atomic():
        Transaction.objects.filter(pk=second.pk).update(dedup_key='k')

def test_account_with_transactions_cannot_be_deleted(self):
    create_transaction(self.account, -10, DAY)
    with self.assertRaises(ProtectedError):
        self.account.delete()
```

- [ ] **Step 2:** `python manage.py test money.test_ledger` падает: поля `dedup_key` нет.
- [ ] **Step 3:** модели по блоку Produces; `python manage.py makemigrations money --name ledger_expand`.
- [ ] **Step 4:** в `money/admin.py` зарегистрировать `Institution` и `Transfer`; у `TransferAdmin` `list_display = ('id', 'created_at', 'note', 'user')`.
- [ ] **Step 5:** `python manage.py makemigrations --check --dry-run && python manage.py test money` проходит.
- [ ] **Step 6:** коммит `Add ledger fields and models next to the old ones`.

### Task 2: ключ дедупликации и модуль переводов

**Files:** `money/dedup.py`, `money/transfers.py`, `money/test_ledger.py`.

**Produces:**

```python
# money/dedup.py
def dedup_key(date_processing: date, on: date, amount: Decimal, description: str, nth: int = 1) -> str

# money/transfers.py
class TransferError(ValueError): ...
def link(out: Transaction, into: Transaction, note: str = '') -> Transfer
def mark(tx: Transaction, note: str = '') -> Transfer
def unlink(transfer: Transfer) -> None
```

`dedup_key`: шестнадцатеричный `sha256` от строки `f'{date_processing:%Y-%m-%d}|{on:%Y-%m-%d}|{amount:.2f}|{nth}|{description}'`. Номер стоит внутри хэша отдельным полем перед описанием и есть всегда (1 у первой строки): поле ключа длиной 64 знака, а суффикс после описания можно было бы спутать с описанием вида `Shop#2` (решение автора плана: документ описывает суффикс, но не его место).

`link`: `out.amount < 0`, `into.amount > 0`, счета разные, пользователь один, ни одна из записей не входит в перевод из двух записей; иначе `TransferError`. Если у `out` или `into` уже есть перевод из одной записи, он используется (при двух оставляется перевод `out`, второй удаляется). Обе записи получают `transaction_type='transfer'`, пустые `category` и `income_category`. Всё в одной транзакции БД.

`mark`: перевод из одной записи любого знака; тип и категории как в `link`. Запись с переводом даёт `TransferError`.

`unlink`: записи теряют `transfer`, тип ставится по знаку (`amount < 0` это `expense`, иначе `income`), `Transfer` удаляется.

Все три функции пишут записи через `QuerySet.update()` и выставляют те же значения на переданных объектах.

- [ ] **Step 1: тесты** `DedupKeyTests` и `TransferTests` (в `setUp` дополнительно категория `self.food`):

```python
def test_key_is_stable_and_depends_on_every_part(self):
    key = dedup_key(DAY, DAY, Decimal('-10.5'), 'Shop')
    self.assertEqual(len(key), 64)
    self.assertEqual(key, dedup_key(DAY, DAY, Decimal('-10.50'), 'Shop'))
    self.assertEqual(key, dedup_key(DAY, DAY, Decimal('-10.5'), 'Shop', nth=1))
    others = [dedup_key(DAY + timedelta(1), DAY, Decimal('-10.5'), 'Shop'), dedup_key(DAY, DAY + timedelta(1), Decimal('-10.5'), 'Shop'),
              dedup_key(DAY, DAY, Decimal('-10.51'), 'Shop'), dedup_key(DAY, DAY, Decimal('-10.5'), 'Shop 2'),
              dedup_key(DAY, DAY, Decimal('-10.5'), 'Shop', nth=2)]
    self.assertEqual(len({key, *others}), 6)

def test_link_makes_one_transfer_of_two_legs(self):
    out = create_transaction(self.account, -100, DAY, category=self.food)
    into = create_transaction(self.savings, 100, DAY, transaction_type='income')
    transfer = link(out, into)
    self.assertEqual(list(transfer.legs.order_by('amount')), [out, into])
    for leg in transfer.legs.all():
        self.assertEqual((leg.transaction_type, leg.category, leg.income_category), ('transfer', None, None))

def test_link_reuses_a_transfer_in_transit(self):
    out = create_transaction(self.account, -100, DAY)
    waiting = mark(out)
    self.assertEqual(link(out, create_transaction(self.savings, 100, DAY)), waiting)
    self.assertEqual(Transfer.objects.count(), 1)

def test_link_refuses_wrong_pairs(self):
    out, into = create_transaction(self.account, -100, DAY), create_transaction(self.savings, 100, DAY)
    cases = [(into, out), (out, create_transaction(self.account, 100, DAY)),
             (out, create_transaction(create_account(create_user('other'), self.aud), 100, DAY))]
    for pair in cases:
        with self.assertRaises(TransferError):
            link(*pair)
    link(out, into)
    with self.assertRaises(TransferError):
        link(out, create_transaction(self.savings, 101, DAY))
    with self.assertRaises(TransferError):
        mark(out)

def test_unlink_returns_types_by_sign(self):
    out, into = create_transaction(self.account, -100, DAY), create_transaction(self.savings, 100, DAY)
    unlink(link(out, into))
    out.refresh_from_db(); into.refresh_from_db()
    self.assertEqual((out.transaction_type, into.transaction_type, out.transfer, Transfer.objects.count()),
                     ('expense', 'income', None, 0))
```

- [ ] **Step 2:** тесты падают: модулей нет.
- [ ] **Step 3:** написать `money/dedup.py` и `money/transfers.py`.
- [ ] **Step 4:** `python manage.py test money.test_ledger` проходит.
- [ ] **Step 5:** коммит `Add the dedup key and transfer linking`.

### Task 3: перенос истории

**Files:** `money/ledger_migration.py`, `money/management/commands/migrate_ledger.py`, `money/test_ledger.py`.

**Consumes:** `dedup_key`, `link`, `mark`.

**Produces:**

```python
# money/ledger_migration.py
WINDOW = timedelta(days=5)

@dataclass
class Report:
    rules: Counter                                     # 'rule1', 'rule2', 'manual'
    manual: list[tuple[int, str]]                      # (transaction id, legacy_state)
    transfers: int                                     # Transfer objects created
    linked_incomes: int
    created_legs: int
    keys: int
    balances: dict[int, tuple[str, Decimal, Decimal]]  # account id -> (name, sum of amounts before, after)

def migrate(dry_run: bool = False) -> Report
def pending() -> QuerySet[Transaction]                 # legacy_state is null or starts with 'manual'
```

Команда: `migrate_ledger` печатает отчёт и сохраняет; `--dry-run` печатает тот же отчёт и откатывает (`migrate` работает внутри `transaction.atomic()` и при `dry_run` вызывает `transaction.set_rollback(True)`); `--check` ничего не меняет, печатает записи из `pending()` и завершается `CommandError`, если они есть.

Алгоритм `migrate`. Обрабатываются только записи с `legacy_state IS NULL`, в порядке `id`. Старые значения `amount`, `currency`, `original_amount`, `original_currency` каждой записи запоминаются до правок: шаг 2 читает их.

Шаг 1, все записи:

1. `currency` равна валюте счёта: `amount` не меняется (`rule1`).
2. Иначе `original_currency` равна валюте счёта и `original_amount` не ноль (`rule2`):
   - `amount` = `|original_amount|` со знаком старого `amount`; если старый `amount` ноль, знак берётся у `original_amount`;
   - если старый `amount` не ноль: `foreign_amount` = `|старый amount|` с тем же знаком, что новый `amount`, `foreign_currency` = старая `currency`;
   - старые поля, включая `currency`, не переписываются: повторный запуск узнаёт перенесённые записи по `legacy_state`, а старые значения остаются как свидетельство до Task 8.
3. Иначе состояние `manual:currency`, суммы не трогаются (`manual`).
4. Запись, прошедшая правило 1 или 2, получает `manual:zero` при `amount == 0`, `manual:sign` при расходе с плюсом, доходе с минусом или переводе с плюсом, иначе `done`.

Шаг 2, записи типа `transfer` из этого запуска:

5. Состояние не `done`: `mark(tx)`, больше ничего.
6. `to_account` пуст или равен `account`: `mark(tx)`, состояние `manual:transfer`.
7. Сумма встречной записи: `|старый original_amount|`, если старая `original_currency` равна валюте `to_account`; иначе `|старый amount|`, если старая `currency` равна валюте `to_account`; иначе `mark(tx)` и `manual:transfer`.
8. На `to_account` ищется запись типа `income` без перевода, в состоянии `done`, с `amount`, равным сумме из п. 7, и `date` в пределах `WINDOW` от даты перевода; из нескольких берётся ближайшая по дате, затем с меньшим `id`. Нашлась: `link(tx, income)`. Не нашлась: через `bulk_create` создаётся запись на `to_account` (`amount` из п. 7 с плюсом, те же `user`, `date`, `date_processing`, `comment`, тип `transfer`, `currency` = валюта `to_account`, `legacy_state='done'`, ключа нет) и `link(tx, она)`.

Правка каждой записи в шаге 1 и работа с каждым переводом в шаге 2 идут в своей точке сохранения. Если старый уникальный ключ не даёт записать результат (две записи стали одинаковыми по его полям), правка этой записи откатывается, запись получает `manual:duplicate` и попадает в отчёт. Такое возможно только до выката Б, то есть в пробном запуске Task 4: к настоящему запуску старого ключа уже нет.

Шаг 3: каждой записи с `statement_import` и без ключа, кроме записей в состоянии `manual:currency` и `manual:duplicate` (их сумма ещё не в валюте счёта), ставится `dedup_key(date_processing, date, amount, comment, nth)`. `nth` считается по счёту в порядке `id`: первая запись с такими четырьмя значениями получает 1, следующая 2.

- [ ] **Step 1: тесты**, класс `LedgerMigrationTests`. В `setUp`: пользователь; валюты `self.usd_cur`, `self.aud_cur`, `self.kzt_cur`; счета `self.usd`, `self.aud`, `self.kzt`, `self.kzt2` с именами `'usd'`, `'aud'`, `'kzt'`, `'kzt2'`; `self.salary` (`IncomeCategory`); `self.statement` (`BankExportFiles`). Помощник `old(account, amount, currency, original_amount, original_currency, on=DAY, **fields)` создаёт запись фабрикой и через `update()` выставляет старые поля и `fields` ровно как передано (фабрика пересчитывает их в `save()`). `self.state(tx)` читает запись заново и отдаёт `(amount, foreign_amount, foreign_currency, legacy_state)`.

```python
def test_rule_1_keeps_the_amount(self):
    tx = self.old(self.kzt, -4500, self.kzt_cur, Decimal('-10'), self.usd_cur)
    report = migrate()
    self.assertEqual(self.state(tx), (Decimal('-4500'), None, None, 'done'))
    self.assertEqual(report.rules['rule1'], 1)
    self.assertEqual(report.balances[self.kzt.id], ('kzt', Decimal('-4500'), Decimal('-4500')))

def test_rule_2_moves_the_merchant_amount_to_foreign(self):
    tx = self.old(self.usd, -100, self.aud_cur, Decimal('65'), self.usd_cur)   # 100 AUD cost 65 USD
    migrate()
    self.assertEqual(self.state(tx), (Decimal('-65'), Decimal('-100'), self.aud_cur, 'done'))

def test_rule_2_with_zero_merchant_amount_leaves_foreign_empty(self):
    tx = self.old(self.kzt, 0, self.aud_cur, Decimal('-3000'), self.kzt_cur)
    migrate()
    self.assertEqual(self.state(tx), (Decimal('-3000'), None, None, 'done'))

def test_rule_3_is_left_for_the_owner(self):
    tx = self.old(self.usd, -100, self.aud_cur, Decimal('-30000'), self.kzt_cur)
    report = migrate()
    self.assertEqual(self.state(tx), (Decimal('-100'), None, None, 'manual:currency'))
    self.assertEqual(report.manual, [(tx.id, 'manual:currency')])

def test_wrong_signs_are_left_for_the_owner(self):
    refund = self.old(self.aud, 30, self.aud_cur, Decimal('30'), self.aud_cur)
    plus_transfer = self.old(self.aud, 30, self.aud_cur, Decimal('30'), self.aud_cur,
                             transaction_type='transfer', to_account=self.usd)
    migrate()
    self.assertEqual(self.state(refund)[3], 'manual:sign')
    self.assertEqual(self.state(plus_transfer)[3], 'manual:sign')
    self.assertEqual(Transaction.objects.get(pk=plus_transfer.pk).transfer.legs.count(), 1)

def test_transfer_with_currency_change_gets_a_counter_leg(self):
    out = self.old(self.kzt, -45000, self.kzt_cur, Decimal('-100'), self.usd_cur,
                   transaction_type='transfer', to_account=self.usd, comment='to usd')
    report = migrate()
    into = Transaction.objects.get(account=self.usd)
    self.assertEqual((into.amount, into.date, into.comment, into.transaction_type, into.dedup_key, into.transfer),
                     (Decimal('100'), out.date, 'to usd', 'transfer', None, Transaction.objects.get(pk=out.pk).transfer))
    self.assertEqual((report.transfers, report.created_legs, report.linked_incomes), (1, 1, 0))

def test_transfer_in_one_currency_uses_the_amount(self):
    self.old(self.kzt, -5000, self.kzt_cur, Decimal('-11'), self.usd_cur, transaction_type='transfer', to_account=self.kzt2)
    migrate()
    self.assertEqual(Transaction.objects.get(account=self.kzt2).amount, Decimal('5000'))

def test_income_on_the_other_account_becomes_the_counter_leg(self):
    out = self.old(self.kzt, -45000, self.kzt_cur, Decimal('-100'), self.usd_cur, transaction_type='transfer', to_account=self.usd)
    income = self.old(self.usd, 100, self.usd_cur, Decimal('100'), self.usd_cur, on=DAY + timedelta(days=5),
                      transaction_type='income', income_category=self.salary)
    late = self.old(self.usd, 100, self.usd_cur, Decimal('100'), self.usd_cur, on=DAY + timedelta(days=6), transaction_type='income')
    report = migrate()
    income.refresh_from_db(); late.refresh_from_db()
    self.assertEqual((income.transaction_type, income.income_category, income.transfer_id),
                     ('transfer', None, Transaction.objects.get(pk=out.pk).transfer_id))
    self.assertEqual((late.transaction_type, report.linked_incomes, report.created_legs), ('income', 1, 0))

def test_one_income_is_linked_only_once(self):
    for comment in ('first', 'second'):   # the old unique key forbids two equal rows
        self.old(self.kzt, -45000, self.kzt_cur, Decimal('-100'), self.usd_cur,
                 transaction_type='transfer', to_account=self.usd, comment=comment)
    self.old(self.usd, 100, self.usd_cur, Decimal('100'), self.usd_cur, transaction_type='income')
    report = migrate()
    self.assertEqual((report.linked_incomes, report.created_legs, Transaction.objects.filter(account=self.usd).count()), (1, 1, 2))

def test_transfer_without_a_usable_counter_amount_stays_single(self):
    unknown = self.old(self.kzt, -45000, self.kzt_cur, Decimal('-100'), self.usd_cur, transaction_type='transfer', to_account=self.aud)
    to_itself = self.old(self.kzt, -1, self.kzt_cur, Decimal('-1'), self.kzt_cur, transaction_type='transfer', to_account=self.kzt)
    migrate()
    for tx in (unknown, to_itself):
        self.assertEqual(self.state(tx)[3], 'manual:transfer')
        self.assertEqual(Transaction.objects.get(pk=tx.pk).transfer.legs.count(), 1)

def test_statement_rows_get_keys_and_twins_get_numbers(self):
    # original_amount differs only to get past the old unique key; it is not part of the new one
    first = self.old(self.aud, -10, self.aud_cur, Decimal('-10'), self.aud_cur, statement_import=self.statement, comment='Shop')
    twin = self.old(self.aud, -10, self.aud_cur, Decimal('-10.01'), self.aud_cur, statement_import=self.statement, comment='Shop')
    by_hand = self.old(self.aud, -10, self.aud_cur, Decimal('-10.02'), self.aud_cur, comment='Shop')
    migrate()
    keys = [Transaction.objects.get(pk=tx.pk).dedup_key for tx in (first, twin, by_hand)]
    self.assertEqual(keys, [dedup_key(DAY, DAY, Decimal('-10'), 'Shop'), dedup_key(DAY, DAY, Decimal('-10'), 'Shop', 2), None])

def test_dry_run_reports_and_changes_nothing(self):
    tx = self.old(self.usd, -100, self.aud_cur, Decimal('65'), self.usd_cur)
    report = migrate(dry_run=True)
    self.assertEqual(report.rules['rule2'], 1)
    self.assertEqual(report.balances[self.usd.id], ('usd', Decimal('-100'), Decimal('-65')))
    self.assertEqual(self.state(tx), (Decimal('-100'), None, None, None))

def test_second_run_changes_nothing(self):
    self.old(self.usd, -100, self.aud_cur, Decimal('65'), self.usd_cur)
    self.old(self.kzt, -45000, self.kzt_cur, Decimal('-100'), self.usd_cur, transaction_type='transfer', to_account=self.usd)
    migrate()
    before = list(Transaction.objects.order_by('id').values())
    report = migrate()
    self.assertEqual(list(Transaction.objects.order_by('id').values()), before)
    self.assertEqual((sum(report.rules.values()), report.transfers, report.keys), (0, 0, 0))

def test_check_fails_until_the_owner_has_sorted_the_list(self):
    tx = self.old(self.usd, -100, self.aud_cur, Decimal('-30000'), self.kzt_cur)
    call_command('migrate_ledger', stdout=StringIO())
    with self.assertRaises(CommandError):
        call_command('migrate_ledger', '--check', stdout=StringIO())
    Transaction.objects.filter(pk=tx.pk).update(legacy_state='done')
    call_command('migrate_ledger', '--check', stdout=StringIO())
```

- [ ] **Step 2:** тесты падают: модуля нет.
- [ ] **Step 3:** `money/ledger_migration.py` по алгоритму выше.
- [ ] **Step 4:** команда. Отчёт: число записей по правилам; сколько переводов создано, сколько доходов связано, сколько встречных записей создано; сколько ключей; таблица остатков счетов до и после (только где изменились); список «разобрать вручную» строками `id · дата · счёт · сумма · причина`. При `--dry-run` последняя строка говорит, что ничего не сохранено.
- [ ] **Step 5:** `python manage.py test money` проходит.
- [ ] **Step 6:** коммит `Add migrate_ledger to move history to account-currency amounts`.

### Task 4: выкат А и отчёт владельцу

Без кода. Это действия на проде: их делает владелец или исполнитель с его согласия.

- [ ] Дамп базы: `deploy/pi/backup.sh`.
- [ ] PR в `main`, после слияния обычное обновление на Pi (как в README), `migrate`.
- [ ] `docker compose -f docker-compose.pi.yml exec -T web python manage.py migrate_ledger --dry-run`, отчёт отдать владельцу. Запускать, когда приложением никто не пользуется и не идёт импорт: на время работы команда держит блокировки записей.
- [ ] Владелец принимает отчёт. Если цифры не сходятся с его ожиданиями, правятся правила в Task 3; к выкату Б не переходить.

---

## Выкат Б: переключение

Task 5 и Task 6 выкатываются вместе: по отдельности импорт и чтение разошлись бы.

### Task 5: чтение на новых полях

**Files:** `money/models.py`, `money/migrations/0035_ledger_switch.py`, `money/testing.py`, `money/dashboard/spending.py`, `money/api.py:104-114,135,146-153`, `money/review.py:63,84-92,122`, `money/categorization.py:93`, `money/tasks.py:297`, `money/admin.py:108-111`, `money/templates/money/tranlist.html`, `money/management/commands/apply_category_rules.py:53`, `money/tests.py`, `money/test_api.py`, `money/test_dashboard.py`, `money/test_review.py`, `money/test_categorization.py`.

**Produces:**

```python
# money/models.py, class Transaction
@property
def shown(self) -> tuple[Decimal, Currency]:
    """What the owner saw when paying: the merchant amount if there is one, else the amount on the account."""
```

Модели и миграция `ledger_switch`:

- `Transaction.save()` удаляется целиком, вместе с закомментированным сигналом `update_account_balance`;
- старый `unique_together` удаляется;
- `legacy_state` получает `default='done'`: всё, что создано после переключения, уже в новой схеме;
- `TransactionCashback.__str__` берёт код валюты из `transaction.account.currency`.
- состояние `manual:duplicate` из Task 3 уходит целиком (ветки `IntegrityError`, точки сохранения, подпись в отчёте): его единственным источником был старый уникальный ключ;
- ограничение `foreign_pair_both_or_neither`: `foreign_amount` и `foreign_currency` заполнены оба или пусты оба;
- свойство `Transaction.amount_currency`: валюта счёта, а для записи в состоянии `manual:currency` старое поле `currency`. Через него читают `shown` и `spent()`, пока владелец не разобрал такие записи; уходит в Task 8.

Фабрика `money/testing.py`:

```python
def create_transaction(account, amount, on, *, transaction_type='expense', category=None, place='',
                       foreign_amount=None, foreign_currency=None)
```

Старые поля фабрика не заполняет, параметры `currency` и `to_account` уходят. В помощник `old()` из Task 3 добавить `legacy_state=None` в его `update()`: после этой задачи новые записи по умолчанию `done`, а тесты переноса проверяют неперенесённые.

Правила чтения:

- `spent(tx, currency, book)`: `None` при `amount == 0`, иначе `book.convert(-tx.amount, tx.account.currency.code, currency, tx.date)`. Возврат (расход с плюсом) получается отрицательным и уменьшает итог. `spending_transactions` делает `select_related('account__currency', 'foreign_currency', 'category')`.
- `GET /dashboard/transactions/recent`: `original_amount` и `original_currency` берутся из `tx.shown` (модуль суммы и код валюты). Схема не меняется.
- `GET /review`: `amount` и `currency` из `tx.shown`; `select_related('account__currency', 'foreign_currency', 'category', 'suggestion')`.
- `PlaceHistory`: в `purchases` кладутся `Coalesce('foreign_amount', 'amount')`, `Coalesce('foreign_currency_id', 'account__currency_id')`, `Coalesce('foreign_currency__code', 'account__currency__code')`; `_ranked` сравнивает с `tx.shown`.
- `build_request`: сумма и валюта расхода из `tx.shown`; в `categorize_transactions_batch` `select_related('account__currency', 'foreign_currency')`.
- Админка: `list_display = ('date', 'date_processing', 'transaction_type', 'category', 'income_category', 'amount', 'account', 'foreign_amount', 'foreign_currency', 'transfer', 'legacy_state', 'place', 'comment')`; в `list_filter` добавить `legacy_state`; старые поля в форме только для чтения (`readonly_fields`), `transfer` через `raw_id_fields`; действие «Разобрано вручную» ставит `legacy_state='done'` только тем выбранным записям, у которых состояние начинается с `manual`.
- `tranlist.html`: колонки `amount`, валюта счёта, `foreign_amount`, `foreign_currency`; колонки `original amount` и `exchange rate` уходят.
- Комментарии «update() skips Transaction.save, which recomputes exchange rates» в `money/review.py:122` и `apply_category_rules.py:53` удаляются: пересчёта больше нет.

Правки существующих тестов:

| Тест | Что сделать |
|---|---|
| `money/tests.py`, `TransactionExchangeRateTests` | удалить класс: арифметики в `save()` нет |
| `money/tests.py:206-210` | убрать `to_account` и комментарий про уникальный ключ |
| `test_review.py:197`, `test_categorization.py:153` (`…does_not_recompute_the_exchange_rate`) | удалить |
| `test_review.py:27-31`, `test_categorization.py:49-54` (`spend`) | убрать `update(date_processing=…)` и комментарий: одинаковые суммы больше не сталкиваются |
| `test_review.py:140`, `test_categorization.py:75` | `currency=create_currency('KZT')` заменить на `foreign_amount=<та же сумма>, foreign_currency=create_currency('KZT')` |
| `test_review.py:169` (`test_zero_amount_and_missing_currency`) | переименовать в `test_zero_amount`, в `update()` оставить `amount=0`, ожидать `(0, 'AUD')` |
| `test_api.py:72,78` | расход на новом счёте в EUR (курса EUR нет) вместо `currency=` |
| `test_api.py:129-134` | то же; ожидать `('Подарок', None, 10.0, 'EUR')` |
| `test_api.py:136-143` (`…without_currency`) | удалить: валюта есть у каждого счёта |
| `test_dashboard.py:112,195` | убрать `to_account` |
| `test_dashboard.py:115` (`test_positive_expense_counts_as_spending`) | заменить на `test_refund_reduces_spending` ниже |

- [ ] **Step 1: новые тесты.**

```python
# money/test_dashboard.py, SpendingTests
def test_refund_reduces_spending(self):
    create_transaction(self.account, Decimal('-100'), date(2026, 10, 20))
    create_transaction(self.account, Decimal('30'), date(2026, 10, 20))
    self.assertEqual(self.total().amount, Decimal('70'))

def test_purchase_abroad_counts_what_the_bank_took(self):
    create_transaction(self.account, Decimal('-65'), date(2026, 10, 20),
                       foreign_amount=Decimal('-100'), foreign_currency=create_currency('TRY'))  # no TRY rate needed
    self.assertEqual(self.total(), Total(amount=Decimal('65'), unconverted=0))

# money/test_api.py, DashboardApiTests (self.account is in KZT; rates: 450 KZT and 1.5 AUD per USD)
def test_recent_shows_the_merchant_amount_as_original(self):
    create_transaction(self.account, -4500, TODAY, foreign_amount=Decimal('-15'), foreign_currency=self.aud)
    item = self.client.get('/api/dashboard/transactions/recent?currency=AUD').json()['items'][0]
    self.assertEqual((item['amount'], item['original_amount'], item['original_currency']), (15.0, 15.0, 'AUD'))

# money/test_review.py, ReviewQueueTests
def test_card_shows_the_merchant_amount(self):
    self.spend(-65, foreign_amount=Decimal('-100'), foreign_currency=create_currency('TRY'))
    item = self.get()['items'][0]
    self.assertEqual((item['amount'], item['currency']), (100.0, 'TRY'))
```

Тест «перевод не входит в траты» уже есть (`test_only_spending_expenses_are_counted`) и остаётся.

- [ ] **Step 2:** `python manage.py test money` падает на новых тестах.
- [ ] **Step 3:** модели, миграция (`makemigrations money --name ledger_switch`), фабрика.
- [ ] **Step 4:** чтение по списку выше, затем правки тестов по таблице.
- [ ] **Step 5:** `python manage.py makemigrations --check --dry-run && python manage.py test` проходит; `cd frontend && npm test` проходит без правок.
- [ ] **Step 6:** коммит `Read amounts in the account currency`.

### Task 6: импорт на новых полях

**Files:** `money/importing.py`, `money/tasks.py:119-272`, `money/test_import.py`.

**Consumes:** `dedup_key`, `mark`.

**Produces:**

```python
# money/importing.py
ADOPT_WINDOW = timedelta(days=5)

@dataclass
class ImportResult:
    created: int
    adopted: int
    skipped: int
    errors: list[str]

def import_rows(statement: BankExportFiles, header: dict, rows: list[dict]) -> ImportResult
def foreign_part(amount: Decimal, pair: str | None, rate, account_currency: Currency) -> tuple[Decimal | None, Currency | None]
```

Формат строк парсеров в этом этапе прежний (`real_date`, `trans_date`, `amount`, `type`, `description`, `place`, `account_id`, `to_account`, `currency`, `rate`).

`import_rows`, по строке:

1. Счёт ищется как сейчас (`money/tasks.py:149-167`). Нет счёта, `real_date` или `amount`: строка в `errors`, `skipped += 1`.
2. `amount = Decimal(str(row['amount']))`, `date = real_date`, `date_processing = trans_date or real_date`, `comment = description`.
3. Ключ: `dedup_key(date_processing, date, amount, description, nth)`, где `nth` считает одинаковые строки этого файла по счёту.
4. Запись с таким ключом на счёте есть: `skipped += 1`, в `errors` ничего не пишется (повторная загрузка это не ошибка).
5. Иначе на счёте ровно одна запись без ключа в состоянии `done` с тем же `amount` и `date_processing` в пределах `ADOPT_WINDOW`: ей ставятся `dedup_key` и `statement_import`, `adopted += 1`. Кандидатов два и больше: запись создаётся новой.
6. Иначе создаётся запись: тип из `row['type']`; `foreign_*` из `foreign_part`; категория по `_find_category_for_place` только для расхода.
7. Тип `transfer` у новой записи: `mark(tx, note=…)`, заметка `на счёт X` при минусе и `со счёта X` при плюсе. Усыновлённая запись сохраняет тип, который ей дал владелец. Встречная запись появится в этапе 2.

`foreign_part` повторяет прежнюю арифметику BCC на `Decimal`. `pair` это строка `'X-Y'` (X валюта магазина). Возвращает `(None, None)`, если `pair` пуст, Y не равна валюте счёта, X равна валюте счёта, валюты X нет в `Currency`, `rate` не число или ноль, либо ни X, ни Y не USD. Иначе при Y = USD сумма магазина равна `amount / rate`, при X = USD равна `amount * rate`; округление до 2 знаков, знак как у `amount`.

`process_statement_import` оставляет себе S3, выбор парсера, статус и заметку; цикл заменяется вызовом `import_rows` в `db_transaction.atomic()`. Заметка: `New transactions: {created}. Matched to existing: {adopted}. Skipped duplicates: {skipped}.` и ошибки ниже. `print(transactions_data)` на строке 155 удаляется: это суммы и места в логах. Подстановки валюты USD, курса 1.55 и KZT для переводов удаляются.

- [ ] **Step 1: тесты** в `money/test_import.py`, класс `ImportRowsTests`. В `setUp`: пользователь; валюты `self.aud`, `self.usd`, `self.kzt`; счета `self.account` (AUD, `account_number='AU01'`) и `self.usd_account` (USD, `account_number='US01'`); категория `self.food`; `self.statement`. `row(amount, description='Shop', on=DAY, **extra)` отдаёт словарь в формате парсера: `real_date` и `trans_date` равны `on`, `account_id='AU01'`, `place=''`, `type` по знаку. `run_import(*rows)` вызывает `import_rows(self.statement, {}, list(rows))`.

```python
def test_rows_become_transactions_in_the_account_currency(self):
    result = self.run_import(self.row(-10), self.row(500))
    spent, earned = Transaction.objects.order_by('amount')
    self.assertEqual((result.created, result.skipped, result.errors), (2, 0, []))
    self.assertEqual((spent.amount, spent.transaction_type, spent.comment, spent.statement_import),
                     (Decimal('-10'), 'expense', 'Shop', self.statement))
    self.assertEqual((earned.amount, earned.transaction_type), (Decimal('500'), 'income'))

def test_second_import_of_the_same_file_adds_nothing(self):
    rows = [self.row(-10), self.row(-12)]
    self.run_import(*rows)
    result = self.run_import(*rows)
    self.assertEqual((result.created, result.skipped, result.errors, Transaction.objects.count()), (0, 2, [], 2))

def test_two_equal_rows_are_two_transactions(self):
    self.run_import(self.row(-10), self.row(-10))
    self.run_import(self.row(-10), self.row(-10), self.row(-10))   # a longer file with the same day
    self.assertEqual(Transaction.objects.count(), 3)

def test_a_row_entered_by_hand_is_adopted(self):
    by_hand = create_transaction(self.account, -10, DAY - timedelta(days=5), category=self.food)
    result = self.run_import(self.row(-10))
    by_hand.refresh_from_db()
    self.assertEqual((result.adopted, result.created, Transaction.objects.count()), (1, 0, 1))
    self.assertEqual((by_hand.dedup_key, by_hand.statement_import, by_hand.category),
                     (dedup_key(DAY, DAY, Decimal('-10'), 'Shop'), self.statement, self.food))

def test_nothing_is_adopted_when_the_choice_is_not_obvious(self):
    create_transaction(self.account, -10, DAY)
    create_transaction(self.account, -10, DAY - timedelta(days=1))
    self.assertEqual(self.run_import(self.row(-10)).created, 1)

def test_a_row_outside_the_window_is_not_adopted(self):
    create_transaction(self.account, -10, DAY - timedelta(days=6))
    self.assertEqual(self.run_import(self.row(-10)).created, 1)

def test_row_without_date_or_amount_goes_to_errors(self):
    result = self.run_import(self.row(-10, on=None), self.row(None), self.row(-12))
    self.assertEqual((result.created, result.skipped, len(result.errors)), (1, 2, 2))

def test_row_for_an_unknown_account_goes_to_errors(self):
    result = self.run_import(self.row(-10, account_id='nope'))
    self.assertEqual((result.created, len(result.errors)), (0, 1))

def test_purchase_in_another_currency_keeps_the_merchant_amount(self):
    self.run_import(self.row(-65, account_id='US01', currency='AUD-USD', rate=Decimal('0.65')))
    tx = Transaction.objects.get()
    self.assertEqual((tx.account, tx.amount, tx.foreign_amount, tx.foreign_currency),
                     (self.usd_account, Decimal('-65'), Decimal('-100.00'), self.aud))

def test_unusable_rate_leaves_foreign_empty(self):
    for rate in (None, 0, 'x'):
        self.assertEqual(foreign_part(Decimal('-65'), 'AUD-USD', rate, self.usd), (None, None))
    self.assertEqual(foreign_part(Decimal('-65'), None, Decimal('1'), self.usd), (None, None))
    self.assertEqual(foreign_part(Decimal('-65'), 'USD-USD', Decimal('1'), self.usd), (None, None))
    self.assertEqual(foreign_part(Decimal('-65'), 'AUD-KZT', Decimal('300'), self.kzt), (None, None))
    self.assertEqual(foreign_part(Decimal('-45000'), 'USD-KZT', Decimal('0.002'), self.kzt), (Decimal('-90.00'), self.usd))

def test_transfer_row_becomes_a_transfer_in_transit(self):
    self.run_import(self.row(-100, type='transfer', to_account='KZ00'))
    tx = Transaction.objects.get()
    self.assertEqual((tx.transaction_type, tx.transfer.legs.count(), tx.transfer.note), ('transfer', 1, 'на счёт KZ00'))

def test_category_rule_applies_to_expenses_only(self):
    PlaceCategoryMapping.objects.create(user=self.user, place_keyword='Shop', category=self.food)
    self.run_import(self.row(-10, place='Shop'), self.row(10, place='Shop'))
    self.assertEqual([tx.category for tx in Transaction.objects.order_by('amount')], [self.food, None])
```

- [ ] **Step 2:** тесты падают: модуля нет.
- [ ] **Step 3:** `money/importing.py`; `process_statement_import` вызывает `import_rows`.
- [ ] **Step 4:** `python manage.py test` проходит (тесты `ImportTests` в `test_categorization.py` идут через задачу целиком и остаются зелёными).
- [ ] **Step 5:** `grep -rnE "original_amount|original_currency|exchange_rate|to_account|\.currency\b" money --include=*.py --include=*.html | grep -v migrations` показывает старые поля только в `money/models.py` (объявления), `money/ledger_migration.py`, `money/test_ledger.py`, `readonly_fields` админки; остальное это `ExchangeRate.exchange_rate`, `account.currency` и входной формат парсеров.
- [ ] **Step 6:** коммит `Import statement rows by a dedup key, in the account currency`.

### Task 7: выкат Б и перенос истории

Действия на проде, в одно окно. Веб и воркеры в это время остановлены, иначе код на новых полях прочитает неперенесённые суммы.

- [ ] До выката, на копии базы из свежего дампа (не на проде): `migrate`, `migrate_ledger`, затем повторная загрузка старых выписок каждого банка. Каждая новая запись должна быть строкой-близнецом (в файле строка дважды, в базе один раз: вторую отсекал старый уникальный ключ) или строкой, которой в базе нет совсем. Если удваиваются записи, которые в базе есть, к выкату не переходить: ключи истории и импорта расходятся.
- [ ] PR в `main`, слияние.
- [ ] На Pi: остановить `web` и воркеры Celery (`worker`, `beat`). Команду выката из README целиком не запускать: она поднимает сервисы сразу после `migrate`, до переноса истории.
- [ ] `deploy/pi/backup.sh`, затем скопировать дамп под отдельным именем: скрипт называет файл по дате, и следующий запуск в тот же день его перезапишет.
- [ ] Пометить текущий образ отдельной меткой (`docker tag`), чтобы откат не требовал пересборки; обновить код, собрать образ; `run --rm -T web python manage.py migrate --noinput`.
- [ ] `run --rm -T web python manage.py migrate_ledger --dry-run` (`exec` не работает, пока `web` остановлен): отчёт совпадает с принятым в Task 4. Допустимые отличия: новые записи за прошедшие дни. Записей `manual:duplicate` в принятом отчёте не было.
- [ ] `run --rm -T web python manage.py migrate_ledger`.
- [ ] Запустить сервисы (`up -d`, `restart caddy`). Проверить дашборд за текущий месяц и загрузить одну свежую выписку дважды: второй раз `New transactions: 0`.
- [ ] Откат, если что-то не так: остановить сервисы, восстановить дамп, вернуть образ с отдельной меткой. Миграцию `0035` назад не откатывать: после появления строк-близнецов старый уникальный ключ не восстановится.

После выката владелец разбирает список: фильтр `legacy_state` в админке записей, правка `amount` (в валюте счёта) и при необходимости `foreign_*`, затем действие «Разобрано вручную». Действие закрывает только записи `manual:sign` и `manual:transfer`; записи `manual:currency` и `manual:zero` оно пропускает, их закрывают в форме записи: исправить сумму и поставить состояние `done`. Перевод, введённый руками в админке, сразу становится переводом «в пути»; вторую запись того же перевода добавляют с тем же номером перевода. Перевод из одной записи это допустимое состояние «в пути»: его можно отметить разобранным как есть, пару он получит на вкладке «Переводы» в этапе 3. Пока список не разобран, старые выписки повторно не загружаются: у неразобранной записи из выписки нет ключа, импорт её не узнает и создаст дубль. Когда список разобран, `migrate_ledger` запускается ещё раз: исправленные записи из выписок получают ключ дедупликации, остальное она не трогает.

---

## Выкат В: удаление старого

### Task 8: удалить старые поля

Начинать только после того, как на проде `migrate_ledger --check` завершилась без ошибки.

**Files:** `money/models.py`, `money/migrations/0036_ledger_contract.py`, `money/admin.py`, `money/testing.py:17`; удалить `money/ledger_migration.py`, `money/management/commands/migrate_ledger.py`, класс `LedgerMigrationTests` в `money/test_ledger.py`.

- [ ] **Step 1:** из `Transaction` удалить `currency`, `original_amount`, `original_currency`, `exchange_rate`, `to_account`, `legacy_state`; из `Account` удалить `balance`. Убрать их из админки (`readonly_fields`, `list_display`, `list_filter`, действие «Разобрано вручную») и `balance=0` из фабрики.
- [ ] **Step 2:** `makemigrations money --name ledger_contract`. Первой операцией миграции добавить `RunPython`, который бросает `RuntimeError('Run migrate_ledger --check first')`, если есть запись с `legacy_state`, отличным от `'done'` (включая пустое); обратная операция `RunPython.noop`.
- [ ] **Step 3:** удалить модуль переноса, команду и их тесты.
- [ ] **Step 4:** `grep -rnE "original_amount|original_currency|to_account|legacy_state|\.balance\b" money --include=*.py | grep -v migrations` находит только `to_account` во входном формате парсеров и в `money/importing.py`.
- [ ] **Step 5:** `python manage.py makemigrations --check --dry-run && python manage.py test` проходит.
- [ ] **Step 6:** коммит `Drop the old amount and currency fields`. Выкат, не командой из README: пометить текущий образ отдельной меткой; обновить код и удалить на Pi файлы, удалённые в репозитории (`git archive | tar -x` их не убирает: `money/ledger_migration.py`, `money/management/commands/migrate_ledger.py`); собрать образ; остановить `web`, `celery_worker`, `celery_beat`; `deploy/pi/backup.sh` и копия дампа под отдельным именем (после `0036` это единственная запись старых валют и сумм, хранить постоянно); `run --rm -T web python manage.py migrate --noinput`; `up -d`, `restart caddy`. Откат: дамп и образ с меткой, миграция назад не откатывается.

---

## Решения автора плана

Владелец может поправить любое:

- три выката вместо одного, чтобы отчёт `--dry-run` можно было посмотреть на живой базе без остановки сервиса;
- временное поле `legacy_state` и действие «Разобрано вручную» в админке, чтобы повторный запуск команды был безопасен и `--check` знал, что разобрано;
- `TransferRule`, `BalanceCheckpoint` и `RejectedPair` создаются в тех этапах, где начинают использоваться, а не в этом;
- номер одинаковой строки входит в хэш ключа отдельным полем, а не дописывается после него;
- перевод из файла FF в этом этапе становится переводом «в пути», а счёт получателя из файла сохраняется в заметке перевода;
- повторная загрузка строки больше не пишется в ошибки импорта, только в счётчик пропущенных;
- записи с «неправильным» знаком и нулевой суммой получают правило валюты, но остаются в списке «разобрать вручную»;
- при переносе встречным считается доход с точно такой же суммой, из нескольких ближайший по дате;
- сумма магазина для новых строк BCC считается только когда одна из валют USD, как в прежнем коде; остальные случаи закроет новый парсер в этапе 2.
