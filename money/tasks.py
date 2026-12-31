# finance/tasks.py
import logging

import anthropic
import requests
import tempfile
import os
from celery import shared_task
from django.conf import settings
from django.utils import timezone
from django.db import transaction as db_transaction

from datetime import date, datetime, timedelta
from .models import BankExportFiles, User, GptLog, BankSource
from .categorization import UnusableAnswer, ask, build_request, save_answers, waiting
# _find_category_for_place is imported from here by the apply_category_rules command and the tests
from .importing import _find_category_for_place, import_rows  # noqa: F401
from .parsers.bcc_parser import BccStatementParser
from .parsers.ff_parser import FFStatementParser
from .parsers.commbank_parser import CommbankStatementParser
from .utils.s3_utils import get_s3_client
from .utils.exchange_rates import sync_exchange_rates
from .utils.frankfurter_api import is_transient_error

PARSER_MAP = {
    'BccStatementParser': BccStatementParser,
    'FFStatementParser': FFStatementParser,
    'CommbankStatementParser': CommbankStatementParser,
}

logger = logging.getLogger(__name__)

@shared_task(bind=True, max_retries=3, default_retry_delay=60) # bind=True для доступа к self (для retry)
def upload_files(self, user_id, filename, bucket_name, signed_url=None, file_path=None, source_code='bcc'):
    """
    Uploads a file to S3. The file can be sourced from a URL or a local file path.
    The task is responsible for cleaning up any temporary files it creates or is given.
    """
    if not signed_url and not file_path:
        raise ValueError("Either signed_url or file_path must be provided.")

    # This will hold the path to the file that needs to be uploaded and then deleted.
    path_to_process = None
    try:
        user = User.objects.get(username="Egor") if user_id is None else User.objects.get(id=user_id) # Получаем объект пользователя по ID
        source_obj = BankSource.objects.get(code=source_code)
        s3_client = get_s3_client()

        if signed_url:
            # Case 1: Download from URL into a temporary file.
            response = requests.get(signed_url, stream=True, timeout=60)
            response.raise_for_status()

            with tempfile.NamedTemporaryFile(delete=False) as tmp:
                for chunk in response.iter_content(chunk_size=8192):
                    tmp.write(chunk)
                path_to_process = tmp.name
        else:
            # Case 2: A path to a local (temporary) file was provided.
            path_to_process = file_path

        full_s3_path = f'statement/{filename}'

        with open(path_to_process, 'rb') as data_file:
            s3_client.upload_fileobj(data_file, bucket_name, full_s3_path)

        # Creating an import record
        lookup_params = {
            'user': user,
            's3_file_key': full_s3_path,
            'source': source_obj,
        }
        defaults_params = {
            'status': BankExportFiles.Status.PENDING
        }
        bank_export_file_instance, created = BankExportFiles.objects.get_or_create(**lookup_params, defaults=defaults_params)

        if created:
            return f'File imported successfully and new record created. ID: {bank_export_file_instance.id}'
        else:
            return f'File record already exists. ID: {bank_export_file_instance.id}'
    except Exception as e:
        raise self.retry(exc=e) # Повторить задачу в случае ошибки
    finally:
        # Cleanup: remove the temporary file if its path was set.
        if path_to_process and os.path.exists(path_to_process):
            os.remove(path_to_process)

@shared_task(bind=True, max_retries=3, default_retry_delay=60) # bind=True для доступа к self (для retry)
def process_statement_import(self, bucket_name, object_key):
    try:
        bank_statement = BankExportFiles.objects.get(id=object_key)
        bank_statement.status = BankExportFiles.Status.PROCESSING
        bank_statement.save()

        s3_client = get_s3_client()

        response = s3_client.get_object(Bucket=bucket_name, Key=bank_statement.s3_file_key)
        file_content = response['Body'].read().decode('utf-8')

        # Вызываем наш парсер
        #parser = BccStatementParser(html_content)
        parser_name = bank_statement.source.parser
        parser_class = PARSER_MAP.get(parser_name)
        if not parser_class:
            raise ValueError(f"Parser '{parser_name}' not found in PARSER_MAP for source '{bank_statement.source.code}'")
        
        parser = parser_class(file_content)
        parsed_data = parser.parse()

        header = parsed_data['header']
        transactions_data = parsed_data['transactions']
        errors = parsed_data.get('errors', [])

        with db_transaction.atomic():
            result = import_rows(bank_statement, header, transactions_data)
        errors += result.errors

        # Обновляем статус импорта
        bank_statement.status = BankExportFiles.Status.COMPLETED
        bank_statement.processed_at = timezone.now()
        notes = (f"New transactions: {result.created}. Matched to existing: {result.adopted}. "
                 f"Skipped duplicates: {result.skipped}.")
        if errors:
            notes += "\n\nErrors during processing:\n" + "\n".join(errors)
        bank_statement.notes = notes
        bank_statement.save()

    except Exception as e:
        # В случае любой ошибки, помечаем задачу как проваленную и записываем ошибку
        if 'bank_statement' in locals():
            bank_statement.status = BankExportFiles.Status.FAILED
            bank_statement.notes = str(e)
            bank_statement.processed_at = timezone.now()
            bank_statement.save()
        raise self.retry(exc=e) # Повторить задачу в случае ошибки

    try:
        start_categorization(bank_statement.user)
    except Exception:
        # The statement itself is loaded; the expenses stay in the review queue
        logger.exception('Could not start categorization after statement %s', bank_statement.id)


def start_categorization(user=None):
    """Queues requests to Claude about the expenses of one user, or of all users. Returns the task ids."""
    if not settings.ANTHROPIC_API_KEY:
        return []
    task_ids = []
    for owner in [user] if user else User.objects.order_by('id'):
        ids = list(waiting(owner).values_list('id', flat=True))
        for start in range(0, len(ids), settings.BATCH_CATEGORIZATION_SIZE):
            batch = ids[start:start + settings.BATCH_CATEGORIZATION_SIZE]
            task_ids.append(categorize_transactions_batch.delay(owner.id, batch).id)
    return task_ids


@shared_task(bind=True, max_retries=3, default_retry_delay=60)
def categorize_transactions_batch(self, user_id, transaction_ids):
    user = User.objects.get(id=user_id)
    expenses = list(waiting(user).filter(id__in=transaction_ids).select_related('account__currency', 'currency', 'foreign_currency'))
    if not expenses:
        return 'No transactions to categorize in this batch (they might have been processed already).'

    request = build_request(user, expenses)
    # A retry has the same task id, so it continues the same log
    log, _ = GptLog.objects.update_or_create(celery_task_id=self.request.id, defaults={
        'model_name': settings.CATEGORIZATION_MODEL,
        'prompt': f'{request.system}\n\n{request.text}',
        'status': GptLog.Status.PENDING,
        'error_message': '',
    })
    try:
        log.result, log.model_name = ask(request)
        saved = save_answers(request, log.result, log)
    except Exception as e:
        log.status = GptLog.Status.FAILED
        log.error_message = str(e) or repr(e)
        log.save()
        if _is_temporary(e):
            raise self.retry(exc=e)
        if isinstance(e, (anthropic.APIError, UnusableAnswer)):
            return f'Claude gave no categories, the expenses stay in the queue: {log.error_message}'
        raise
    log.status = GptLog.Status.SUCCESS
    log.save()
    return f'Claude answered about {saved} of {len(expenses)} transactions.'


def _is_temporary(error):
    if isinstance(error, anthropic.APIStatusError):
        return error.status_code == 429 or error.status_code >= 500
    return isinstance(error, anthropic.APIConnectionError)


@shared_task(bind=True, max_retries=3, default_retry_delay=180)
def upload_exchange_rates_task(self, start_date_str=None, end_date_str=None, extra_currency=None, only_extra=False):
    """
    Fetches exchange rates for a given date range in the background.
    """
    try:
        start_date = date.fromisoformat(start_date_str) if start_date_str else date.today()
        end_date = date.fromisoformat(end_date_str) if end_date_str else date.today()

        # By default all currencies known to the app are fetched; only_extra narrows it to one
        symbols = [extra_currency] if only_extra else None
        count = sync_exchange_rates(start_date, end_date, symbols=symbols)
        return f"Saved {count} exchange rates from {start_date.isoformat()} to {end_date.isoformat()}."
    except Exception as e:
        if is_transient_error(e):
            raise self.retry(exc=e)
        raise


@shared_task(bind=True, max_retries=3, default_retry_delay=600)
def update_exchange_rates_daily(self, days_back=7):
    """
    Refreshes the last few days of rates, so a missed run or a late publication is caught up next time.
    Scheduled in CELERY_BEAT_SCHEDULE.
    """
    try:
        end_date = date.today()
        start_date = end_date - timedelta(days=days_back)
        count = sync_exchange_rates(start_date, end_date)
        return f"Saved {count} exchange rates from {start_date.isoformat()} to {end_date.isoformat()}."
    except Exception as e:
        if is_transient_error(e):
            raise self.retry(exc=e)
        raise