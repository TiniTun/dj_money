from datetime import date, timedelta
from decimal import Decimal

from django.test import Client, TestCase

from .models import CategorySuggestion, PlaceCategoryMapping, Transaction
from .review import PlaceHistory
from .testing import create_account, create_category, create_currency, create_transaction, create_user

TODAY = date(2026, 10, 21)
SHOP = 'AUS, SPRINGFIELD, FURNITURE WORLD'
EXACT, CONTAINS = PlaceCategoryMapping.MatchType.EXACT, PlaceCategoryMapping.MatchType.CONTAINS


class ReviewTestCase(TestCase):
    def setUp(self):
        self.user = create_user()
        self.client.force_login(self.user)
        self.aud = create_currency('AUD')
        self.account = create_account(self.user, self.aud)
        self.eating = create_category(self.user, 'Еда вне дома')
        self.cafe = create_category(self.user, 'Кафе', parent=self.eating)
        self.food = create_category(self.user, 'Продукты')
        self.home = create_category(self.user, 'Для дома')
        self.sport = create_category(self.user, 'Спорт')

    def spend(self, amount=-10, place='Kiosk', category=None, on=TODAY, **kwargs):
        return create_transaction(self.account, amount, on, place=place, category=category, **kwargs)

    def get(self, query=''):
        response = self.client.get(f'/api/review{query}')
        self.assertEqual(response.status_code, 200)
        return response.json()

    def choose(self, tx, category, remember=False, client=None, **kwargs):
        return (client or self.client).post(
            f'/api/review/{tx.id}', {'category_id': category.id, 'remember': remember},
            content_type='application/json', **kwargs,
        )

    def category_of(self, tx):
        return Transaction.objects.get(pk=tx.pk).category


class ReviewQueueTests(ReviewTestCase):
    def test_requires_login(self):
        tx = self.spend()
        self.client.logout()
        self.assertEqual(self.client.get('/api/review').status_code, 401)
        self.assertEqual(self.client.get('/api/review/categories').status_code, 401)
        self.assertEqual(self.choose(tx, self.cafe).status_code, 401)

    def test_only_own_expenses_without_a_category_newest_first(self):
        old = self.spend(on=TODAY - timedelta(days=300))
        first, second = self.spend(), self.spend(-11)
        self.spend(category=self.cafe)
        self.spend(transaction_type='income')
        create_transaction(create_account(create_user('other'), self.aud), -10, TODAY, place='Чужое')
        body = self.get()
        self.assertEqual(body['totals'], {'pending': 3, 'applied': 0})
        self.assertEqual([item['id'] for item in body['items']], [second.id, first.id, old.id])

    def test_card_shows_the_merchant_amount(self):
        self.spend(-65, foreign_amount=Decimal('-100'), foreign_currency=create_currency('TRY'))
        item = self.get()['items'][0]
        self.assertEqual((item['amount'], item['currency']), (100.0, 'TRY'))

    def test_card_of_an_unsorted_history_row_shows_its_old_currency(self):
        tx = self.spend(-100)
        Transaction.objects.filter(pk=tx.pk).update(legacy_state='manual:currency', currency=create_currency('KZT'))
        item = self.get()['items'][0]
        self.assertEqual((item['amount'], item['currency']), (100.0, 'KZT'))

    def test_item_fields(self):
        tx = self.spend(-38, SHOP)
        self.assertEqual(self.get()['items'], [{
            'id': tx.id, 'date': '2026-10-21', 'title': SHOP, 'account': 'Card', 'amount': 38.0, 'currency': 'AUD',
            'hints': [], 'can_remember': True, 'mixed': False, 'same_place': 0,
            'category': None,
        }])

    def test_same_place_counts_the_other_queued_expenses(self):
        for amount in (-1, -2, -3):
            self.spend(amount, SHOP)
        self.spend(-4, SHOP, category=self.home)
        self.assertEqual([item['same_place'] for item in self.get()['items']], [2, 2, 2])

    def test_place_whose_lower_case_differs_between_python_and_postgres(self):
        self.spend(place='İSTANBUL CAFE')
        self.assertEqual(self.get()['items'][0]['same_place'], 0)

    def test_expense_without_a_place_shows_the_comment_and_cannot_be_remembered(self):
        for place in ('', None):
            tx = self.spend(place=place)
            Transaction.objects.filter(pk=tx.pk).update(comment='Комиссия')
        for item in self.get()['items']:
            self.assertEqual((item['title'], item['can_remember'], item['same_place']), ('Комиссия', False, 0))

    def test_place_longer_than_a_rule_cannot_be_remembered(self):
        tx = self.spend(place='x' * 256)
        self.assertFalse(self.get()['items'][0]['can_remember'])
        self.assertEqual(self.choose(tx, self.cafe, remember=True).status_code, 400)
        self.assertIsNone(self.category_of(tx))

    def test_next_page_continues_after_a_card_even_if_it_has_been_categorized(self):
        txs = [self.spend(-n) for n in range(1, 53)][::-1]
        body = self.get()
        self.assertEqual([item['id'] for item in body['items']], [tx.id for tx in txs[:50]])
        self.assertTrue(body['has_more'])
        self.choose(txs[49], self.cafe)
        body = self.get(f'?after={txs[49].id}')
        self.assertEqual((body['totals']['pending'], [item['id'] for item in body['items']]), (51, [tx.id for tx in txs[50:]]))
        self.assertFalse(body['has_more'])

    def test_after_must_be_an_own_expense(self):
        other = create_transaction(create_account(create_user('other'), self.aud), -10, TODAY)
        self.assertEqual(self.client.get(f'/api/review?after={other.id}').status_code, 404)

    def test_categories_have_parents_and_skip_hidden_and_foreign_ones(self):
        self.eating.for_categorized = False
        self.eating.save()
        create_category(create_user('other'), 'Чужая')
        self.assertEqual(self.client.get('/api/review/categories').json(), [
            {'id': self.home.id, 'name': 'Для дома', 'parent': None},
            {'id': self.cafe.id, 'name': 'Кафе', 'parent': 'Еда вне дома'},
            {'id': self.food.id, 'name': 'Продукты', 'parent': None},
            {'id': self.sport.id, 'name': 'Спорт', 'parent': None},
        ])

    def test_status_counts_the_whole_queue(self):
        self.spend(on=TODAY - timedelta(days=300))
        self.spend()
        self.assertEqual(self.client.get('/api/dashboard/status').json()['uncategorized'], {'count': 2, 'level': 'warn'})


class HintTests(ReviewTestCase):
    def hints(self, tx):
        return [category.name for category in PlaceHistory(self.user).hints(tx)]

    def test_amount_decides_between_categories_of_the_same_place(self):
        self.spend(-20, SHOP, self.cafe)
        self.spend(-30, SHOP, self.cafe)
        for amount in (-300, -400, -500):
            self.spend(amount, SHOP, self.home)
        self.assertEqual(self.hints(self.spend(-25, SHOP)), ['Кафе', 'Для дома'])
        self.assertEqual(self.hints(self.spend(-350, SHOP)), ['Для дома', 'Кафе'])

    def test_amount_in_another_currency_is_not_compared(self):
        self.spend(-25, SHOP, self.cafe, foreign_amount=-25, foreign_currency=create_currency('KZT'))
        self.spend(-60, SHOP, self.home)
        self.assertEqual(self.hints(self.spend(-25, SHOP)), ['Для дома', 'Кафе'])

    def test_same_place_goes_before_similar_places(self):
        self.spend(-500, SHOP, self.home)
        self.spend(-10, 'FURNITURE WORLD SHELBYVILLE', self.cafe)
        self.assertEqual(self.hints(self.spend(-10, SHOP)), ['Для дома', 'Кафе'])

    def test_similar_place_ignores_country_city_and_payment_prefix(self):
        self.spend(-10, 'AUS, SPRINGFIELD, SQ *GOLDEN BAKERY', self.food)
        self.assertEqual(self.hints(self.spend(-10, 'GOLDEN BAKERY PTY LTD')), ['Продукты'])
        self.assertEqual(self.hints(self.spend(-10, 'AUS, SPRINGFIELD, TENNIS CLUB')), [])

    def test_at_most_three_different_hints(self):
        for category in (self.cafe, self.food, self.home, self.sport, self.cafe):
            self.spend(-10, SHOP, category)
        hints = self.hints(self.spend(-10, SHOP))
        self.assertEqual((len(hints), len(set(hints))), (3, 3))

    def test_hidden_categories_and_other_users_are_not_suggested(self):
        self.home.for_categorized = False
        self.home.save()
        self.spend(-10, SHOP, self.home)
        other = create_user('other')
        create_transaction(create_account(other, self.aud), -10, TODAY, place=SHOP,
                           category=create_category(other, 'Чужая'))
        self.assertEqual(self.hints(self.spend(-10, SHOP)), [])

    def test_zero_amount(self):
        self.spend(0, SHOP, self.cafe)
        tx = self.spend(-10, SHOP)
        Transaction.objects.filter(pk=tx.pk).update(amount=0)
        item = self.get()['items'][0]
        self.assertEqual((item['amount'], item['currency']), (0, 'AUD'))
        self.assertEqual([hint['name'] for hint in item['hints']], ['Кафе'])

    def test_mixed_marks_places_with_several_categories(self):
        self.spend(-10, SHOP, self.cafe)
        self.spend(-10, SHOP)
        self.assertFalse(self.get()['items'][0]['mixed'])
        self.spend(-10, SHOP.lower(), self.home)
        self.assertTrue(self.get()['items'][0]['mixed'])


class ChoiceTests(ReviewTestCase):
    def rules(self):
        return list(PlaceCategoryMapping.objects.order_by('id').values_list('place_keyword', 'category', 'match_type'))

    def test_choice_sets_only_this_expense(self):
        tx, same = self.spend(-10, SHOP), self.spend(-20, SHOP)
        response = self.choose(tx, self.cafe)
        self.assertEqual((response.status_code, response.json()), (200, {'updated': [tx.id]}))
        self.assertEqual(self.category_of(tx), self.cafe)
        self.assertIsNone(self.category_of(same))
        self.assertEqual(self.rules(), [])

    def test_remember_creates_a_rule_and_clears_the_same_place_from_the_queue(self):
        tx, same = self.spend(-10, SHOP), self.spend(-20, SHOP.lower())
        done, elsewhere = self.spend(-30, SHOP, self.home), self.spend(-40, 'Kiosk')
        other = create_transaction(create_account(create_user('other'), self.aud), -10, TODAY, place=SHOP)
        self.assertEqual(self.choose(tx, self.cafe, remember=True).json(), {'updated': [tx.id, same.id]})
        self.assertEqual((self.category_of(tx), self.category_of(same)), (self.cafe, self.cafe))
        self.assertEqual(self.category_of(done), self.home)
        self.assertIsNone(self.category_of(elsewhere))
        self.assertIsNone(self.category_of(other))
        self.assertEqual(self.rules(), [(SHOP, self.cafe.id, EXACT)])

    def test_remember_replaces_the_exact_rule_of_the_place_only(self):
        def rule(user, keyword, category, match_type):
            PlaceCategoryMapping.objects.create(
                user=user, place_keyword=keyword, category=category, match_type=match_type)

        other = create_user('other')
        foreign = create_category(other, 'Чужая')
        rule(self.user, SHOP.lower(), self.home, EXACT)
        rule(self.user, 'FURNITURE', self.home, CONTAINS)
        rule(other, SHOP, foreign, EXACT)
        self.choose(self.spend(-10, SHOP), self.cafe, remember=True)
        self.assertEqual(self.rules(), [
            ('FURNITURE', self.home.id, CONTAINS), (SHOP, foreign.id, EXACT), (SHOP, self.cafe.id, EXACT),
        ])

    def test_remember_works_next_to_a_contains_rule_with_the_same_text(self):
        PlaceCategoryMapping.objects.create(
            user=self.user, place_keyword=SHOP, category=self.cafe, match_type=CONTAINS)
        self.assertEqual(self.choose(self.spend(-10, SHOP), self.cafe, remember=True).status_code, 200)
        self.assertEqual(self.rules(), [(SHOP, self.cafe.id, EXACT)])

    def test_remember_needs_a_place(self):
        tx = self.spend(place='')
        self.assertEqual(self.choose(tx, self.cafe, remember=True).status_code, 400)
        self.assertIsNone(self.category_of(tx))
        self.assertEqual(self.choose(tx, self.cafe).status_code, 200)

    def test_later_choice_of_the_owner_wins(self):
        tx = self.spend(-10, SHOP)
        self.choose(tx, self.cafe)
        self.choose(tx, self.home)
        self.assertEqual(self.category_of(tx), self.home)

    def test_foreign_or_not_an_expense_is_404(self):
        other = create_transaction(create_account(create_user('other'), self.aud), -10, TODAY)
        income = self.spend(transaction_type='income')
        for tx in (other, income):
            self.assertEqual(self.choose(tx, self.cafe).status_code, 404)
            self.assertIsNone(self.category_of(tx))

    def test_foreign_category_is_400(self):
        tx = self.spend()
        self.assertEqual(self.choose(tx, create_category(create_user('other'), 'Чужая')).status_code, 400)
        self.assertIsNone(self.category_of(tx))

    def test_choice_needs_the_csrf_token_that_me_sets(self):
        tx = self.spend()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(self.choose(tx, self.cafe, client=client).status_code, 403)
        client.get('/api/me')
        token = client.cookies['csrftoken'].value
        self.assertEqual(self.choose(tx, self.cafe, client=client, headers={'X-CSRFToken': token}).status_code, 200)


class ClaudeAnswersTests(ReviewTestCase):
    def suggest(self, tx, category, status=CategorySuggestion.Status.APPLIED):
        is_applied = status == CategorySuggestion.Status.APPLIED
        if is_applied:
            Transaction.objects.filter(pk=tx.pk).update(category=category)
        return CategorySuggestion.objects.create(
            transaction=tx, category=category, status=status, confidence='high' if is_applied else 'low')

    def status_of(self, suggestion):
        suggestion.refresh_from_db()
        return suggestion.status

    def confirm(self, *txs):
        return self.client.post(
            '/api/review/confirm', {'ids': [tx.id for tx in txs]}, content_type='application/json')

    def test_unsure_answer_is_the_first_hint(self):
        self.spend(-38, SHOP, category=self.cafe)
        self.spend(-38, SHOP, category=self.home)
        tx = self.spend(-38, SHOP)
        self.suggest(tx, self.home, CategorySuggestion.Status.PENDING)
        self.assertEqual([hint['name'] for hint in self.get()['items'][0]['hints']], ['Для дома', 'Кафе'])

    def test_answer_is_a_hint_without_any_history(self):
        self.suggest(self.spend(), self.sport, CategorySuggestion.Status.PENDING)
        self.assertEqual([hint['name'] for hint in self.get()['items'][0]['hints']], ['Спорт'])

    def test_tab_shows_unchecked_answers(self):
        self.spend(-1)
        old, new = self.spend(-2), self.spend(-3)
        for tx in (old, new):
            self.suggest(tx, self.cafe)
        self.spend(-4, category=self.home)
        foreign = create_transaction(create_account(create_user('other'), self.aud), -10, TODAY, place='Чужое')
        self.suggest(foreign, self.cafe)
        body = self.client.get('/api/review?tab=applied').json()
        self.assertEqual(body['totals'], {'pending': 1, 'applied': 2})
        self.assertEqual([item['id'] for item in body['items']], [new.id, old.id])
        self.assertEqual(body['items'][0]['category'], {'id': self.cafe.id, 'name': 'Кафе'})
        page = self.client.get(f'/api/review?tab=applied&after={new.id}').json()
        self.assertEqual([item['id'] for item in page['items']], [old.id])

    def test_confirmed_answers_leave_the_tab_and_keep_the_category(self):
        first, second, waiting = self.spend(-1), self.spend(-2), self.spend(-3)
        suggestion = self.suggest(first, self.cafe)
        self.suggest(second, self.home)
        pending = self.suggest(waiting, self.home, CategorySuggestion.Status.PENDING)
        foreign = create_transaction(create_account(create_user('other'), self.aud), -10, TODAY, place='Чужое')
        others = self.suggest(foreign, self.cafe)
        self.assertEqual(self.confirm(first, waiting, foreign).json(), {'updated': [first.id]})
        self.assertEqual(self.status_of(suggestion), 'confirmed')
        self.assertIsNotNone(suggestion.resolved_at)
        self.assertEqual(self.category_of(first), self.cafe)
        self.assertEqual((self.status_of(pending), self.status_of(others)), ('pending', 'applied'))
        self.assertEqual(
            [item['id'] for item in self.client.get('/api/review?tab=applied').json()['items']], [second.id])

    def test_confirm_requires_login(self):
        self.client.logout()
        self.assertEqual(self.confirm().status_code, 401)

    def test_choice_closes_the_answer(self):
        same, other, unsure = (self.spend(-amount) for amount in (1, 2, 3))
        suggestions = [
            self.suggest(same, self.cafe), self.suggest(other, self.cafe),
            self.suggest(unsure, self.cafe, CategorySuggestion.Status.PENDING),
        ]
        for tx, category in ((same, self.cafe), (other, self.home), (unsure, self.cafe)):
            self.assertEqual(self.choose(tx, category).status_code, 200)
        self.assertEqual([self.status_of(s) for s in suggestions], ['confirmed', 'changed', 'confirmed'])
        self.assertEqual(self.category_of(other), self.home)

    def test_always_closes_the_answers_of_the_whole_place(self):
        first, second = self.spend(-1, SHOP), self.spend(-2, SHOP)
        suggestion = self.suggest(second, self.cafe, CategorySuggestion.Status.PENDING)
        self.choose(first, self.home, remember=True)
        self.assertEqual(self.category_of(second), self.home)
        self.assertEqual(self.status_of(suggestion), 'changed')
