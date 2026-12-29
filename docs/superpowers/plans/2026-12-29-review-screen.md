# Экран «Разобрать», этап 1: план

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Страница `/review`, где владелец в одно касание выбирает категорию расходам без категории.

**Architecture:** Логика очереди и подсказок в `money/review.py`, тонкие адреса в `money/api.py`. Фронтенд: страница `Review` со списком карточек, карточка сама держит 5-секундную отмену. Модели и миграции не меняются.

**Tech Stack:** Django 5.2, django-ninja, React 19, TanStack Query, openapi-fetch, vitest.

**Spec:** `docs/superpowers/specs/2026-12-29-review-screen-design.md`, раздел «Порядок работ», этап 1. Вкладки «Проверить за Claude», `CategorySuggestion` и `ask_claude` относятся к этапу 2.

## Global Constraints

- Репозиторий публичный: в коде и тестах только вымышленные места и суммы.
- API видит только операции, категории и правила текущего пользователя.
- Категория пишется через `update()`, а не `save()`.
- 50 карточек за раз, до 3 подсказок, отмена 5 секунд, порог похожести 0.3.
- Интерфейс на русском.

## Review Focus

- Два расхода из одного места выбраны подряд, один с «Всегда так»: явный выбор второго не теряется.
- Место длиннее 255 символов не помещается в правило: галочки нет, сервер отвечает 400.
- Сумма 0 или нет валюты: подсказки считаются без ошибки.
- Уже есть точное правило с другой категорией: заменяется, а не дублируется.
- Сессия закончилась на `/review`: после входа владелец возвращается на `/review`.

## Task 1: очередь и подсказки

**Files:** Create `money/review.py`, `money/test_review.py`. Modify `money/api.py`, `money/schemas.py`, `money/dashboard/status.py`, `money/test_dashboard.py`.

**Interfaces, produces:**
- `queue(user) -> QuerySet[Transaction]`: расходы без категории, порядок `-date, -id`
- `PlaceHistory(user).hints(tx) -> list[ExpenseCategory]`, `.is_mixed(place) -> bool`
- `can_remember(tx) -> bool`
- `GET /api/review?after={id}` → `{total, has_more, items[{id, date, title, account, amount, currency, hints[{id, name}], can_remember, mixed, same_place}]}`
- `GET /api/review/categories` → `[{id, name, parent}]`

Подсказки: сначала категории того же места, затем похожих. Внутри группы вес покупки `exp(-|ln(сумма / прошлая сумма)|)`, для другой валюты 0.1: ближе по сумме значит важнее.

- [x] Тесты `ReviewQueueTests`, `HintTests`; запуск падает
- [x] Реализация; `python manage.py test money` проходит

## Task 2: выбор и «Всегда так»

**Files:** Modify те же файлы бэкенда, `frontend/openapi.json`, `frontend/src/api/schema.d.ts`.

**Interfaces, produces:**
- `choose(user, tx, category, remember) -> list[int]`: id расходов, получивших категорию
- `POST /api/review/{id}` `{category_id, remember}` → `{updated}`; 404 не расход владельца, 400 чужая категория или место нельзя запомнить
- `GET /api/me` выставляет cookie `csrftoken`

- [x] Тесты `ChoiceTests`, включая CSRF; запуск падает
- [x] Реализация, экспорт схемы, `npm run gen:api`; тесты проходят

## Task 3: страница

**Files:** Create `frontend/src/components/review/{Review,ReviewCard}.tsx`, `Review.test.tsx`. Modify `App.tsx`, `StatusChips.tsx`, `api/{client,queries,redirect}.ts` и тесты.

**Interfaces, produces:** `<Review />`; `<ReviewCard item categories onChoose />`, где `onChoose(categoryId, remember) => Promise<void>`.

- [x] Тесты: выбор уходит через 5 секунд, отмена, ошибка возвращает карточку, поиск, «Всегда так», пустая очередь, «Показать ещё», ссылка с чипа; запуск падает
- [x] Реализация; `npm run check` и `npm run lint` проходят

## Task 4: проверка целиком

- [x] Все тесты бэкенда и фронтенда, `makemigrations --check`, сборка
- [x] Проход по экрану в браузере на отдельной тестовой базе, ширина телефона и компьютера
