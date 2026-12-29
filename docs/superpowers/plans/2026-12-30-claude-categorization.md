# Категоризация через Claude, этап 2: план

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Claude предлагает категории расходам без правила, уверенные ответы записывает сам, владелец проверяет их на отдельной вкладке.

**Architecture:** `money/categorization.py` собирает запрос, вызывает Claude и сохраняет ответы; `money/tasks.py` запускает это после импорта и по адресу `run_batch_categorization`. История мест общая с подсказками экрана: `PlaceHistory` в `money/review.py`.

**Tech Stack:** `anthropic` 2.25, Django 5.2, Celery, React 19.

**Spec:** `docs/superpowers/specs/2026-12-29-review-screen-design.md`, раздел «Порядок работ», этап 2.

## Global Constraints

- Репозиторий публичный: в промпте, коде и тестах нет реальных мест, сумм и имён.
- Без `ANTHROPIC_API_KEY` Claude не вызывается, экран работает как раньше.
- До 25 расходов в запросе; модель из `CATEGORIZATION_MODEL`, по умолчанию `claude-opus-5-6`.
- Claude пишет категорию, только если её ещё нет.
- Не отправляются `comment`, последовательности от 7 цифр, получатели переводов, слова из `CATEGORIZATION_MASK_WORDS`.

## Review Focus

- Владелец выбрал категорию, пока Claude думал: выбор владельца остаётся.
- Повтор задачи Celery: запись в `GptLog` обновляется, а не падает на уникальном id.
- Claude пропустил расход, повторил номер или назвал чужую категорию: плохая строка отбрасывается, остальные сохраняются.
- Брокер недоступен после импорта: выписка остаётся успешно загруженной.
- Владелец переключил вкладку до конца 5 секунд: выбор всё равно отправляется.

## Task 1: данные

**Files:** `money/models.py`, `money/admin.py`, `money/review.py`, `money/tasks.py`, две миграции.

- `CategorySuggestion`, `PlaceCategoryMapping.ask_claude`
- Правило с `ask_claude`, если оно сработало первым, категорию не ставит
- `awaiting_check(user)`: ответы Claude, которые владелец не подтвердил; в историю не входят
- `choose()` закрывает ответ Claude: `confirmed` или `changed`; `confirm(user, ids) -> list[int]`
- Категория-заглушка прежнего кода получает `for_categorized=False`

- [x] Тесты, реализация

## Task 2: Claude

**Files:** `money/categorization.py`, `money/prompts/categorize.md`, `money/tasks.py`, `money/views.py`, `dj_money/settings.py`, `money/test_categorization.py`.

- `mask(text) -> str`, `waiting(user) -> QuerySet`, `build_request(user, expenses) -> Request`, `ask(request) -> str`, `save_answers(request, text, log) -> int`
- `start_categorization(user=None) -> list[str]`: id задач Celery

- [x] Тесты с подменённым клиентом, реализация

## Task 3: старые провайдеры

**Files:** `requirements.txt`, `dj_money/settings.py`, `.github/workflows/ci.yml`, `deploy/gcp/env.example`, `README.md`.

- [x] Удалить YandexGPT и OpenAI; переменные `YANDEX_*` для хранилища оставить

## Task 4: экран

**Files:** `money/api.py`, `money/schemas.py`, `frontend/src/api/*`, `frontend/src/components/review/*`.

- `GET /api/review?tab=pending|applied` → `totals {pending, applied}`, у карточки `category`
- `POST /api/review/confirm` `{ids}` → `{updated}`

- [x] Тесты, реализация, `openapi.json`, `npm run check`

## Task 5: проверка целиком

- [ ] Все тесты, `makemigrations --check`, сборка продакшен-образа
- [ ] Проход в браузере на временной базе с подменённым ответом Claude
