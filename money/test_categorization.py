import json
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import mock

import anthropic
import httpx2
from django.test import TestCase, override_settings

from .categorization import build_request, mask, waiting
from .models import BankExportFiles, BankSource, CategorySuggestion, GptLog, PlaceCategoryMapping, Transaction
from .review import PlaceHistory, choose
from .tasks import (
    _find_category_for_place, categorize_transactions_batch, process_statement_import, start_categorization,
)
from .testing import create_account, create_category, create_currency, create_transaction, create_user

TODAY = date(2026, 10, 21)
SHOP = 'AUS, SPRINGFIELD, FURNITURE WORLD'
EXACT, CONTAINS = PlaceCategoryMapping.MatchType.EXACT, PlaceCategoryMapping.MatchType.CONTAINS


def answer(*results, stop_reason='end_turn', model='test-model'):
    text = json.dumps({'results': [dict(zip(('n', 'category_id', 'confidence'), result)) for result in results]})
    return SimpleNamespace(stop_reason=stop_reason, model=model, content=[
        SimpleNamespace(type='thinking', thinking=''), SimpleNamespace(type='text', text=text),
    ])


def api_error(cls, status):
    request = httpx2.Request('POST', 'https://api.example.com')
    return cls('error', response=httpx2.Response(status, request=request), body=None)


@override_settings(ANTHROPIC_API_KEY='test', CATEGORIZATION_MODEL='test-model', CATEGORIZATION_MASK_WORDS=[])
class CategorizationTestCase(TestCase):
    def setUp(self):
        self.user = create_user()
        self.aud = create_currency('AUD')
        self.account = create_account(self.user, self.aud)
        self.eating = create_category(self.user, 'Еда вне дома')
        self.cafe = create_category(self.user, 'Кафе', parent=self.eating)
        self.home = create_category(self.user, 'Для дома')
        patcher = mock.patch('money.categorization.anthropic.Anthropic')
        self.create = patcher.start().return_value.beta.messages.create
        self.addCleanup(patcher.stop)

    def spend(self, amount=-10, place='Kiosk', category=None, user=None, **kwargs):
        account = create_account(user, self.aud) if user else self.account
        tx = create_transaction(account, amount, TODAY, place=place, category=category, **kwargs)
        # The place is not in the unique key of transactions, so equal amounts need different dates here
        Transaction.objects.filter(pk=tx.pk).update(date_processing=TODAY - timedelta(days=tx.pk))
        return tx

    def run_batch(self, *txs):
        return categorize_transactions_batch.apply(args=[self.user.id, [tx.id for tx in txs]])

    def category_of(self, tx):
        return Transaction.objects.get(pk=tx.pk).category


class RequestTests(CategorizationTestCase):
    def test_mask(self):
        self.assertEqual(mask('Shop 1234567 x'), 'Shop # x')
        self.assertEqual(mask('Card 1111 2222 3333 4444'), 'Card #')
        self.assertEqual(mask('Kiosk 123456'), 'Kiosk 123456')
        self.assertEqual(mask('Fast Transfer To Some Person\nApp'), 'Fast Transfer To #')
        with override_settings(CATEGORIZATION_MASK_WORDS=['Surname', '']):
            self.assertEqual(mask('SURNAME A.B. Rent'), '# A.B. Rent')

    def test_history_groups_amounts_by_category(self):
        self.spend(-12, SHOP, self.cafe)
        self.spend(-18, SHOP, self.cafe)
        self.spend(-300, SHOP, self.home)
        self.spend(-7, 'FURNITURE WORLD SHELBYVILLE', self.home, currency=create_currency('KZT'))
        tx = self.spend(-15, SHOP)
        self.assertEqual(build_request(self.user, [tx]).text, (
            f'<expense n="1" merchant="{SHOP}" amount="15.00 AUD" date="2026-10-21">\n'
            f'<history match="same" merchant="{SHOP}">\n'
            f'{self.cafe.id} Кафе: 2 purchases, latest amounts 12.00 AUD, 18.00 AUD\n'
            f'{self.home.id} Для дома: 1 purchases, latest amounts 300.00 AUD\n'
            '</history>\n'
            '<history match="similar" merchant="FURNITURE WORLD SHELBYVILLE">\n'
            f'{self.home.id} Для дома: 1 purchases, latest amounts 7.00 KZT\n'
            '</history>\n'
            '</expense>'
        ))

    def test_history_is_limited(self):
        for n in range(1, 11):
            self.spend(-n, SHOP, self.home)
        for city in ('AA', 'BB', 'CC', 'DD', 'EE'):
            self.spend(-1, f'FURNITURE WORLD {city}', self.home)
        text = build_request(self.user, [self.spend(-15, SHOP)]).text
        self.assertEqual(text.count('<history'), 4)
        self.assertIn('10 purchases, latest amounts 3.00 AUD', text)

    def test_private_data_is_not_sent(self):
        self.spend(-10, 'Transfer to Some Person', self.home)
        tx = self.spend(-15, 'Shop <b> & "Co" 12345678')
        Transaction.objects.filter(pk=tx.pk).update(comment='secret comment')
        tx.refresh_from_db()
        request = build_request(self.user, [tx])
        sent = request.system + request.text
        for private in ('Some Person', '12345678', 'secret comment'):
            self.assertNotIn(private, sent)
        self.assertIn('Transfer to #', request.system)
        self.assertIn('merchant=\'Shop &lt;b&gt; &amp; "Co" #\'', request.text)

    def test_categories_are_the_owners_and_open_for_categorization(self):
        self.home.for_categorized = False
        self.home.save()
        create_category(create_user('other'), 'Чужая')
        request = build_request(self.user, [self.spend()])
        self.assertCountEqual(request.category_ids, [self.eating.id, self.cafe.id])
        self.assertIn(f'{self.cafe.id}: Еда вне дома / Кафе', request.system)

    def test_unchecked_answers_are_not_in_the_history(self):
        tx = self.spend(-15, SHOP)
        self.create.return_value = answer((1, self.cafe.id, 'high'))
        self.run_batch(tx)
        self.assertEqual(PlaceHistory(self.user).purchases, {})
        choose(self.user, tx, self.cafe, remember=False)
        self.assertEqual(list(PlaceHistory(self.user).purchases), [SHOP.lower()])

    def test_category_changed_in_the_admin_is_the_owners_choice(self):
        tx = self.spend(-15, SHOP)
        self.create.return_value = answer((1, self.cafe.id, 'high'))
        self.run_batch(tx)
        Transaction.objects.filter(pk=tx.pk).update(category=self.home)
        self.assertEqual(list(PlaceHistory(self.user).purchases), [SHOP.lower()])


class BatchTests(CategorizationTestCase):
    def test_sure_answer_is_saved_and_unsure_one_waits_for_the_owner(self):
        unsure, sure = self.spend(-10, 'Thing One'), self.spend(-20, 'Cafe Two')
        # The queue goes from new to old: "sure" is number 1. Answers are matched by number, not by order.
        self.create.return_value = answer((2, self.home.id, 'low'), (1, self.cafe.id, 'high'))
        self.run_batch(unsure, sure)
        self.assertEqual(self.create.call_args.kwargs['model'], 'test-model')
        self.assertEqual(self.category_of(sure), self.cafe)
        self.assertIsNone(self.category_of(unsure))
        log = GptLog.objects.get()
        self.assertEqual((log.status, log.model_name), ('SUCCESS', 'test-model'))
        self.assertIn('Cafe Two', log.prompt)
        self.assertEqual(
            list(CategorySuggestion.objects.order_by('transaction_id').values_list(
                'transaction', 'category', 'confidence', 'status', 'model_name', 'gpt_log')),
            [(unsure.id, self.home.id, 'low', 'pending', 'test-model', log.id),
             (sure.id, self.cafe.id, 'high', 'applied', 'test-model', log.id)],
        )

    def test_answer_does_not_recompute_the_exchange_rate(self):
        tx = self.spend()
        Transaction.objects.filter(pk=tx.pk).update(exchange_rate='1.2345')
        self.create.return_value = answer((1, self.cafe.id, 'high'))
        self.run_batch(tx)
        self.assertEqual(str(Transaction.objects.get(pk=tx.pk).exchange_rate), '1.2345')

    def test_owners_choice_made_while_claude_was_thinking_stays(self):
        tx = self.spend()

        def think(**kwargs):
            choose(self.user, tx, self.home, remember=False)
            return answer((1, self.cafe.id, 'high'))

        self.create.side_effect = think
        self.run_batch(tx)
        self.assertEqual(self.category_of(tx), self.home)
        self.assertFalse(CategorySuggestion.objects.exists())

    def test_wrong_lines_are_skipped(self):
        first, second, third = self.spend(-1), self.spend(-2), self.spend(-3)
        foreign = create_category(create_user('other'), 'Чужая')
        self.create.return_value = answer(
            (1, self.cafe.id, 'high'), (1, self.home.id, 'high'), (2, foreign.id, 'high'), (9, self.cafe.id, 'high'))
        self.run_batch(first, second, third)
        self.assertEqual([self.category_of(tx) for tx in (third, second, first)], [self.cafe, None, None])
        self.assertEqual(list(waiting(self.user)), [second, first])

    def test_unusable_answers_leave_the_queue_as_it_was(self):
        tx = self.spend()
        broken, no_text = answer(), answer()
        broken.content[1].text = '{"results": [{"n": 1'
        no_text.content = []
        for response in (answer((1, self.cafe.id, 'high'), stop_reason='refusal'), broken, no_text, answer()):
            self.create.return_value = response
            self.assertTrue(self.run_batch(tx).successful())
            log = GptLog.objects.latest('id')
            self.assertEqual(log.status, 'FAILED')
            self.assertTrue(log.error_message)
        self.assertIsNone(self.category_of(tx))
        self.assertEqual(list(waiting(self.user)), [tx])

    def test_wrong_key_is_not_retried(self):
        self.create.side_effect = api_error(anthropic.AuthenticationError, 401)
        self.assertTrue(self.run_batch(self.spend()).successful())
        self.assertEqual(self.create.call_count, 1)
        self.assertEqual(GptLog.objects.get().status, 'FAILED')

    def test_temporary_failures_are_retried_with_the_same_log(self):
        tx = self.spend()
        self.create.side_effect = [
            api_error(anthropic.RateLimitError, 429),
            api_error(anthropic.InternalServerError, 529),
            anthropic.APIConnectionError(request=httpx2.Request('POST', 'https://api.example.com')),
            answer((1, self.cafe.id, 'high')),
        ]
        self.run_batch(tx)
        self.assertEqual(self.create.call_count, 4)
        self.assertEqual(self.category_of(tx), self.cafe)
        log = GptLog.objects.get()
        self.assertEqual((log.status, log.error_message), ('SUCCESS', ''))

    def test_retries_end(self):
        self.create.side_effect = api_error(anthropic.InternalServerError, 500)
        self.assertFalse(self.run_batch(self.spend()).successful())
        self.assertEqual(self.create.call_count, 4)
        self.assertEqual(GptLog.objects.get().status, 'FAILED')

    def test_expense_is_asked_about_once(self):
        tx = self.spend()
        self.create.return_value = answer((1, self.home.id, 'low'))
        self.run_batch(tx)
        self.run_batch(tx)
        self.assertEqual(self.create.call_count, 1)
        self.assertEqual(GptLog.objects.count(), 1)

    def test_model_that_answered_is_recorded(self):
        self.create.return_value = answer((1, self.cafe.id, 'high'), model='fallback-model')
        self.run_batch(self.spend())
        self.assertEqual(GptLog.objects.get().model_name, 'fallback-model')
        self.assertEqual(CategorySuggestion.objects.get().model_name, 'fallback-model')

    def test_other_users_expenses_are_ignored(self):
        self.run_batch(self.spend(user=create_user('other')))
        self.create.assert_not_called()


class StartTests(CategorizationTestCase):
    def start(self, user=None):
        with mock.patch('money.tasks.categorize_transactions_batch.delay') as delay:
            delay.side_effect = lambda *args: SimpleNamespace(id=str(delay.call_count))
            return start_categorization(user), [call.args for call in delay.call_args_list]

    def test_only_waiting_expenses_with_a_place_split_by_user(self):
        ids = [self.spend(-n).id for n in range(1, 27)][::-1]
        self.spend(place='')
        Transaction.objects.filter(pk=self.spend(-50).pk).update(place=None)
        self.spend(category=self.cafe)
        self.spend(transaction_type='income')
        other = create_user('other')
        foreign = self.spend(user=other)
        batches = [(self.user.id, ids[:25]), (self.user.id, ids[25:])]
        self.assertEqual(self.start(), (['1', '2', '3'], batches + [(other.id, [foreign.id])]))
        self.assertEqual(self.start(self.user)[1], batches)

    @override_settings(ANTHROPIC_API_KEY='')
    def test_nothing_is_started_without_a_key(self):
        self.spend()
        self.assertEqual(self.start(), ([], []))

    @override_settings(DOWNLOAD_API_TOKEN='token')
    def test_address_for_starting_by_hand(self):
        self.spend()
        with mock.patch('money.tasks.categorize_transactions_batch.delay', return_value=SimpleNamespace(id='task')):
            response = self.client.post(
                '/money/api/run_batch_categorization/', headers={'Authorization': 'Token token'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['results']['celery_task_ids'], ['task'])


class ImportTests(CategorizationTestCase):
    def run_import(self):
        source = BankSource.objects.update_or_create(code='bcc', defaults={'name': 'BCC', 'parser': 'Fake'})[0]
        file = BankExportFiles.objects.create(user=self.user, source=source, s3_file_key='statement/x')
        parser = mock.Mock(return_value=mock.Mock(parse=lambda: {'header': {}, 'transactions': []}))
        with (mock.patch('money.tasks.get_s3_client'),
              mock.patch.dict('money.tasks.PARSER_MAP', {'Fake': parser})):
            process_statement_import.apply(args=['bucket', file.id])
        file.refresh_from_db()
        return file.status

    def test_import_starts_categorization(self):
        with mock.patch('money.tasks.start_categorization') as start:
            self.assertEqual(self.run_import(), 'COMPLETED')
        start.assert_called_once_with(self.user)

    def test_import_stays_successful_when_categorization_cannot_start(self):
        with (mock.patch('money.tasks.start_categorization', side_effect=ConnectionError),
              self.assertLogs('money.tasks', 'ERROR')):
            self.assertEqual(self.run_import(), 'COMPLETED')


class RuleTests(CategorizationTestCase):
    def rule(self, keyword, category, match_type=CONTAINS, ask_claude=False):
        return PlaceCategoryMapping.objects.create(
            user=self.user, place_keyword=keyword, category=category, match_type=match_type, ask_claude=ask_claude)

    def test_rule_marked_for_claude_gives_no_category(self):
        self.rule('WORLD', self.home)
        self.rule('FURNITURE WORLD', self.home, ask_claude=True)
        # The most specific rule decides, a broader one does not step in
        self.assertIsNone(_find_category_for_place(SHOP, self.user))
        self.rule(SHOP, self.cafe, EXACT)
        self.assertEqual(_find_category_for_place(SHOP, self.user), self.cafe)

    def test_exact_rule_marked_for_claude_gives_no_category(self):
        self.rule('FURNITURE WORLD', self.home)
        self.rule(SHOP, self.cafe, EXACT, ask_claude=True)
        self.assertIsNone(_find_category_for_place(SHOP, self.user))

    def test_always_takes_the_decision_back_from_claude(self):
        self.rule(SHOP, self.cafe, CONTAINS, ask_claude=True)
        choose(self.user, self.spend(-10, SHOP), self.cafe, remember=True)
        self.assertEqual(_find_category_for_place(SHOP, self.user), self.cafe)
