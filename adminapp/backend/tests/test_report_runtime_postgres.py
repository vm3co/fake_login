import asyncio
import base64
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI, HTTPException, Request
from sqlalchemy import select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api.report_presentation_api import get_router
from backend.core.report_presentation_contract import DEFAULT_LIMITS, MissingConfirmation, MissingItem
from backend.core.report_presentation_generator import generate_presentation
from backend.core.report_runtime_contract import ReportRuntimeConfig
from backend.repository.report_runtime_schema import migrate_report_runtime, report_jobs, runtime_settings
from backend.repository.report_operations_schema import migrate_report_operations
from backend.repository.report_storage_schema import DOCUMENT_VERSION, OUTPUT_NAME_VERSION, PDF_VERSION, migrate_report_documents, migrate_report_pdf, migrate_report_storage, report_files
from backend.services.report_private_files import StorageError
from backend.services.report_queue import ReportQueue
from backend.services.report_runtime import ReportRuntime
from backend.services.report_executor import ReportExecutor
from backend.services.report_storage import ReportStorage
from backend.services.report_bootstrap import start_report_runtime, stop_report_runtime
from backend.tests.test_report_docx_parser import synthetic_document, document_bytes
from backend.tests.test_report_docx_results import add_statistics, add_figures
from backend.tests.test_report_presentation_generator import synthetic_report


TEST_URL = os.environ.get('DPT_STORAGE_TEST_DATABASE_URL')


@unittest.skipUnless(TEST_URL, 'requires isolated dpt_storage_test PostgreSQL')
class RuntimePostgresTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        if make_url(TEST_URL).database != 'dpt_storage_test':
            raise RuntimeError('Refusing non-test database')
        cls.artifact = generate_presentation(synthetic_report())

    async def asyncSetUp(self):
        self.schema = 'dpt_' + uuid4().hex
        self.engine = create_async_engine(TEST_URL, connect_args={'server_settings': {'search_path': self.schema}})
        async with self.engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{self.schema}"'))
            await migrate_report_storage(connection)
            await migrate_report_runtime(connection)
            await migrate_report_operations(connection)
            await migrate_report_documents(connection)
            await migrate_report_pdf(connection)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'reports'
        self.time = datetime(2030, 1, 1, tzinfo=timezone.utc)
        self.store = ReportStorage(self.sessions, self.root, clock=lambda: self.time)
        self.queue = ReportQueue(self.store)
        await self.queue.initialize()
        self.user = {'user_type': 'customer', 'acct_uuid': str(uuid4())}
        self.other = {'user_type': 'customer', 'acct_uuid': str(uuid4())}
        self.runtime = None

    async def asyncTearDown(self):
        if self.runtime:
            await self.runtime.stop()
        self.store.close()
        self.temp.cleanup()
        async with self.engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))
        await self.engine.dispose()

    async def test_atomic_submit_and_fifo_cross_worker_single(self):
        first = await self.queue.submit(self.user, b'first')
        second = await self.queue.submit(self.other, b'second')
        self.assertEqual((await self.queue.status(self.other, second))['queue_position'], 2)
        other_queue = ReportQueue(self.store)
        claimed = await asyncio.gather(self.queue.claim_next(), other_queue.claim_next())
        live = [item for item in claimed if item]
        self.assertEqual(len(live), 1)
        self.assertEqual(live[0][0], first)
        self.assertIsNone((await self.queue.status(self.user, first))['queue_position'])
        self.assertEqual((await self.queue.status(self.other, second))['queue_position'], 1)
        await live[0][1].__aexit__()
        await self.queue.reconcile()
        async with self.store.transaction() as session:
            names = (await session.execute(text('SELECT tablename FROM pg_tables WHERE schemaname=:schema'),
                                           {'schema': self.schema})).scalars().all()
        self.assertNotIn('job_runs', names)
        self.assertEqual(len(names), 6)

    async def test_two_global_slots_and_explicit_reconfiguration(self):
        await self.queue.configure(2)
        with self.assertRaisesRegex(StorageError, 'runtime_configuration_mismatch'):
            await self.queue.claim_next()
        first_queue = ReportQueue(self.store, 2)
        second_queue = ReportQueue(self.store, 2)
        await first_queue.initialize()
        for owner in (self.user, self.other, {'user_type': 'admin', 'acct_uuid': 'admin'}):
            await first_queue.submit(owner, b'source')
        claimed = await asyncio.gather(first_queue.claim_next(), second_queue.claim_next())
        self.assertTrue(all(claimed))
        self.assertIsNone(await second_queue.claim_next())
        with self.assertRaisesRegex(StorageError, 'runtime_busy'):
            await self.queue.configure(1)
        for item in claimed:
            await item[1].__aexit__()

    async def test_confirmation_requeues_last_and_is_idempotent(self):
        first = await self.queue.submit(self.user, b'first')
        second = await self.queue.submit(self.other, b'second')
        _, worker, _ = await self.queue.claim_next()
        missing = (MissingItem('customer_name', 'empty'),)
        revision = str(uuid4())
        async with worker:
            await worker.wait_for_confirmation(revision, missing)
        await self.queue.reconcile()
        status = await self.queue.status(self.user, first)
        self.assertEqual(status['status'], 'awaiting_confirmation')
        self.assertIsNone(status['queue_position'])
        self.assertEqual((await self.queue.status(self.other, second))['queue_position'], 1)
        confirmation = MissingConfirmation(status['source_sha256'], revision, missing, True)
        self.assertTrue(await self.queue.confirm(self.user, first, confirmation))
        self.assertFalse(await self.queue.confirm(self.user, first, confirmation))
        self.assertEqual((await self.queue.status(self.user, first))['queue_position'], 2)
        with self.assertRaisesRegex(StorageError, 'missing_confirmation_required'):
            await self.queue.confirm(self.user, first, replace(confirmation, source_sha256='wrong'))

    async def test_bad_source_does_not_starve_fifo(self):
        first = await self.queue.submit(self.user, b'first')
        second = await self.queue.submit(self.other, b'second')
        identifier = await self.queue.identifier(self.user, first)
        handle = self.store.files.lock(identifier)
        try:
            handle.unlink('source.docx')
            handle.write('source.docx', b'tampered')
        finally:
            handle.close()
        self.assertIsNone(await self.queue.claim_next())
        self.assertEqual((await self.queue.status(self.user, first))['status'], 'failed')
        item = await self.queue.claim_next()
        self.assertEqual(item[0], second)
        await item[1].__aexit__()

    async def test_cancel_queued_and_recover_stale_running(self):
        first = await self.queue.submit(self.user, b'first')
        self.assertEqual(await self.queue.cancel(self.user, first), 'cancelled')
        async with self.store.transaction() as session:
            await session.execute(update(report_jobs).where(report_jobs.c.job_id == first).values(error_code='cancel_requested'))
        self.assertIsNone((await self.queue.status(self.user, first))['error_code'])
        await self.queue.reconcile(first, 'cancel_requested')
        async with self.store.transaction() as session:
            self.assertIsNone(await session.scalar(select(report_jobs.c.error_code).where(report_jobs.c.job_id == first)))
        second = await self.queue.submit(self.other, b'second')
        _, worker, _ = await self.queue.claim_next()
        worker.handle.close()
        self.time += timedelta(seconds=121)
        await self.store.cleanup()
        await self.queue.reconcile()
        self.assertEqual((await self.queue.status(self.other, second))['status'], 'failed')
        self.assertIsNone(await self.queue.claim_next())

    async def test_runtime_timeout_terminal_and_no_automatic_retry(self):
        self.runtime = ReportRuntime(self.store, ReportRuntimeConfig(), ReportExecutor(0.001))
        await self.runtime.start()
        job = await self.runtime.queue.submit(self.user, b'source')
        self.runtime.wake()
        async with asyncio.timeout(10):
            while (await self.queue.status(self.user, job))['status'] != 'failed':
                await asyncio.sleep(0.02)
        status = await self.queue.status(self.user, job)
        self.assertEqual(status['error_code'], 'conversion_timeout')
        self.assertIsNone(await self.queue.claim_next())
        identifier = await self.queue.identifier(self.user, job)
        self.assertFalse((self.root / identifier).exists())

    async def test_running_cancellation_and_api_responsiveness(self):
        started = asyncio.Event()
        class WaitingExecutor:
            async def run(self, source, accepted, **arguments):
                started.set()
                while not await arguments['cancelled']():
                    await asyncio.sleep(0.01)
                raise StorageError('cancel_requested')
        self.runtime = ReportRuntime(self.store, ReportRuntimeConfig(), WaitingExecutor())
        await self.runtime.start()
        job = await self.runtime.queue.submit(self.user, b'source')
        self.runtime.wake()
        await asyncio.wait_for(started.wait(), 5)
        async with await self.client(self.runtime) as client:
            async with asyncio.timeout(2):
                response = await client.get(f'/api/report-presentations/{job}', headers={'authorization': 'owner'})
            self.assertEqual(response.json()['status'], 'running')
            response = await client.post(f'/api/report-presentations/{job}/cancel', headers={'authorization': 'owner'})
            self.assertEqual(response.json()['status'], 'cancel_requested')
        await self.wait_status(job, 'cancelled')
        self.assertIsNone((await self.queue.status(self.user, job))['error_code'])

    async def test_migrations_idempotent_and_upload_registration_rollback(self):
        async with self.engine.begin() as connection:
            await migrate_report_runtime(connection)
            self.assertEqual(await connection.scalar(text('SELECT count(*) FROM report_storage_schema_versions')), 6)
        async def fail_registration(*arguments):
            raise RuntimeError('simulated database registration failure')
        with self.assertRaises(RuntimeError):
            await self.store.create_upload(self.user, b'source', register=fail_registration)
        async with self.store.transaction() as session:
            self.assertEqual(await session.scalar(text('SELECT count(*) FROM report_files')), 0)
            self.assertEqual(await session.scalar(text('SELECT count(*) FROM report_jobs')), 0)
        self.time += timedelta(seconds=301)
        self.assertEqual((await self.store.cleanup())['cleaned'], 1)

    async def test_bootstrap_explicit_schema_gate_and_shutdown(self):
        app = SimpleNamespace(state=SimpleNamespace())
        environment = {'REPORT_PRESENTATION_ENABLED': 'true',
                       'REPORT_STORAGE_DATABASE_URL': TEST_URL,
                       'REPORT_STORAGE_ROOT': str(self.root)}
        with patch.dict(os.environ, environment), \
                patch('backend.services.report_bootstrap.create_async_engine', return_value=self.engine):
            runtime = await start_report_runtime(app)
            self.assertIsNotNone(runtime)
            self.assertIs(app.state.report_runtime, runtime)
            await stop_report_runtime(app)
            self.assertIsNone(app.state.report_runtime)
            async with self.engine.begin() as connection:
                await connection.execute(text('DELETE FROM report_storage_schema_versions WHERE version LIKE :version'),
                                         {'version': '%report_pdf_v1'})
            self.assertIsNone(await start_report_runtime(app))
        self.assertIsNone(app.state.report_runtime)

    async def test_bootstrap_auto_setup_first_start_conversion_and_readonly_restart(self):
        async with self.engine.begin() as connection:
            await connection.execute(text('DROP TABLE report_operations, report_jobs, report_runtime_settings, '
                                          'report_download_leases, report_files, report_storage_schema_versions CASCADE'))
        app = SimpleNamespace(state=SimpleNamespace())
        environment = {'REPORT_PRESENTATION_ENABLED': 'true', 'REPORT_PRESENTATION_AUTO_SETUP': 'true',
                       'REPORT_PRESENTATION_CONCURRENCY': '2',
                       'PYTHONPATH': os.environ.get('PYTHONPATH', ''),
                       'REPORT_STORAGE_DATABASE_URL': TEST_URL, 'REPORT_STORAGE_ROOT': str(self.root)}
        with patch.dict(os.environ, environment, clear=True), \
                patch('backend.services.report_bootstrap.create_async_engine', return_value=self.engine):
            self.runtime = await start_report_runtime(app)
            self.assertIsNotNone(self.runtime)
            self.assertEqual((await self.runtime.queue.operation_status())['concurrency'], 2)
            document = synthetic_document()
            add_statistics(document)
            add_figures(document)
            job = await self.runtime.queue.submit(self.user, document_bytes(document))
            self.runtime.wake()
            await self.wait_status(job, 'completed')
            async with await self.client(self.runtime) as client:
                response = await client.get(f'/api/report-presentations/{job}/download', headers={'authorization': 'owner'})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.content.startswith(b'PK'))
            await self.runtime.queue.set_mode('drain')
            await self.runtime.queue.set_mode('readonly')
            await stop_report_runtime(app)
            self.runtime = await start_report_runtime(app)
            self.assertIsNotNone(self.runtime)
            self.assertEqual((await self.runtime.queue.operation_status())['mode'], 'readonly')
            self.assertEqual((await self.queue.status(self.user, job))['status'], 'completed')
            await stop_report_runtime(app)
            self.runtime = None

    async def test_bootstrap_auto_setup_refuses_legacy_schema_without_upgrading(self):
        from backend.repository.report_runtime_schema import RUNTIME_VERSION
        async with self.engine.begin() as connection:
            await connection.execute(text('DROP TABLE report_operations'))
            await connection.execute(text("DELETE FROM report_storage_schema_versions WHERE version LIKE '%report_operations_v1'"))
            await connection.execute(text('DELETE FROM report_storage_schema_versions WHERE version=:version'), {'version': DOCUMENT_VERSION})
            await connection.execute(text('DELETE FROM report_storage_schema_versions WHERE version=:version'), {'version': OUTPUT_NAME_VERSION})
            await connection.execute(text('DELETE FROM report_storage_schema_versions WHERE version=:version'), {'version': PDF_VERSION})
            await connection.execute(update(runtime_settings).values(schema_version=RUNTIME_VERSION))
        app = SimpleNamespace(state=SimpleNamespace())
        environment = {'REPORT_PRESENTATION_ENABLED': 'true', 'REPORT_PRESENTATION_AUTO_SETUP': 'true',
                       'REPORT_STORAGE_DATABASE_URL': TEST_URL, 'REPORT_STORAGE_ROOT': str(self.root)}
        with patch.dict(os.environ, environment, clear=True), \
                patch('backend.services.report_bootstrap.create_async_engine', return_value=self.engine):
            self.assertIsNone(await start_report_runtime(app))
        async with self.engine.begin() as connection:
            self.assertIsNone(await connection.scalar(text("SELECT to_regclass('report_operations')")))
            self.assertEqual(await connection.scalar(text('SELECT schema_version FROM report_runtime_settings')), RUNTIME_VERSION)

    async def test_bootstrap_auto_setup_refuses_unknown_version_without_changes(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("INSERT INTO report_storage_schema_versions(version) VALUES ('future_version')"))
        app = SimpleNamespace(state=SimpleNamespace())
        environment = {'REPORT_PRESENTATION_ENABLED': 'true', 'REPORT_PRESENTATION_AUTO_SETUP': 'true',
                       'REPORT_STORAGE_DATABASE_URL': TEST_URL, 'REPORT_STORAGE_ROOT': str(self.root)}
        with patch.dict(os.environ, environment, clear=True), \
                patch('backend.services.report_bootstrap.create_async_engine', return_value=self.engine):
            self.assertIsNone(await start_report_runtime(app))
        async with self.engine.begin() as connection:
            self.assertEqual(await connection.scalar(text('SELECT count(*) FROM report_storage_schema_versions')), 7)
            self.assertEqual(await connection.scalar(text('SELECT mode FROM report_operations')), 'active')

    async def test_global_drain_readonly_and_atomic_admission(self):
        first = await self.queue.submit(self.user, b'first')
        second = await self.queue.submit(self.other, b'second')
        await self.queue.set_mode('drain')
        other_queue = ReportQueue(self.store)
        with self.assertRaisesRegex(StorageError, 'report_not_accepting'):
            await other_queue.submit({'user_type': 'user', 'acct_uuid': 'new'}, b'new')
        with self.assertRaisesRegex(StorageError, 'runtime_busy'):
            await self.queue.set_mode('readonly')
        claimed = await other_queue.claim_next()
        self.assertEqual(claimed[0], first)
        async with claimed[1]:
            await claimed[1].wait_for_confirmation(str(uuid4()), (MissingItem('customer_name', 'empty'),))
        await self.queue.reconcile()
        waiting = await self.queue.status(self.user, first)
        confirmation = MissingConfirmation(waiting['source_sha256'], waiting['parse_revision'],
                                          (MissingItem('customer_name', 'empty'),), True)
        with self.assertRaisesRegex(StorageError, 'report_not_accepting'):
            await self.queue.confirm(self.user, first, confirmation)
        self.assertEqual((await self.queue.status(self.user, first))['status'], 'awaiting_confirmation')
        claimed = await other_queue.claim_next()
        self.assertEqual(claimed[0], second)
        async with claimed[1]:
            await claimed[1].publish(self.artifact)
        await self.queue.reconcile()
        await self.queue.set_mode('readonly')
        self.assertIsNone(await other_queue.claim_next())
        self.assertEqual((await other_queue.status(self.other, second))['service_mode'], 'readonly')
        async with self.store.download(self.other, await self.queue.identifier(self.other, second)) as lease:
            self.assertTrue(await lease.read())
        self.assertEqual(await other_queue.cancel(self.user, first), 'cancelled')
        await self.store.cleanup()
        await self.queue.set_mode('active')
        self.assertIsInstance(await other_queue.submit(self.user, b'resumed'), str)

    async def test_readonly_requires_drain_and_migration_is_idempotent(self):
        with self.assertRaisesRegex(StorageError, 'report_drain_required'):
            await self.queue.set_mode('readonly')
        async with self.engine.begin() as connection:
            await migrate_report_operations(connection)
        self.assertEqual((await self.queue.operation_status())['mode'], 'active')

    async def test_operations_migration_blocks_old_worker_and_unknown_upgrade(self):
        async with self.store.transaction() as session:
            await session.execute(update(runtime_settings).values(schema_version='unknown_future_version'))
        with self.assertRaisesRegex(ValueError, 'runtime_configuration_mismatch'):
            async with self.engine.begin() as connection:
                await migrate_report_operations(connection)
        async with self.store.transaction() as session:
            await session.execute(update(runtime_settings).values(schema_version=DOCUMENT_VERSION))
        await self.queue.initialize()
        async with self.engine.begin() as connection:
            self.assertEqual(await connection.scalar(text('SELECT schema_version FROM report_runtime_settings WHERE id=1')), DOCUMENT_VERSION)

    async def test_document_upgrade_preserves_legacy_jobs_mode_and_deadlines(self):
        from backend.repository.report_operations_schema import OPERATIONS_VERSION
        from backend.services.report_bootstrap import prepare_report_schema
        job = await self.queue.submit(self.user, b'legacy')
        before = await self.queue.status(self.user, job)
        await self.queue.cancel(self.user, job)
        await self.queue.set_mode('drain')
        await self.queue.set_mode('readonly')
        async with self.engine.begin() as connection:
            await connection.execute(text('DELETE FROM report_storage_schema_versions WHERE version=:version'), {'version': DOCUMENT_VERSION})
            await connection.execute(text('DELETE FROM report_storage_schema_versions WHERE version=:version'), {'version': OUTPUT_NAME_VERSION})
            await connection.execute(text('DELETE FROM report_storage_schema_versions WHERE version=:version'), {'version': PDF_VERSION})
            await connection.execute(text('ALTER TABLE report_files DROP COLUMN original_filename, DROP COLUMN display_name'))
            await connection.execute(update(runtime_settings).values(schema_version=OPERATIONS_VERSION))
            await prepare_report_schema(connection, 1)
            await prepare_report_schema(connection, 1)
            self.assertEqual(await connection.scalar(text('SELECT count(*) FROM report_storage_schema_versions')), 6)
            self.assertEqual(await connection.scalar(text('SELECT mode FROM report_operations')), 'readonly')
            self.assertEqual(await connection.scalar(text('SELECT created_at FROM report_jobs WHERE job_id=:job'), {'job': job}), before['created_at'])
            self.assertIsNone(await connection.scalar(text('SELECT original_filename FROM report_files')))

    async def test_document_upgrade_refuses_running_old_worker(self):
        from backend.repository.report_operations_schema import OPERATIONS_VERSION
        job = await self.queue.submit(self.user, b'legacy')
        async with self.engine.begin() as connection:
            await connection.execute(text('DELETE FROM report_storage_schema_versions WHERE version=:version'), {'version': DOCUMENT_VERSION})
            await connection.execute(text('DELETE FROM report_storage_schema_versions WHERE version=:version'), {'version': OUTPUT_NAME_VERSION})
            await connection.execute(text('DELETE FROM report_storage_schema_versions WHERE version=:version'), {'version': PDF_VERSION})
            await connection.execute(update(runtime_settings).values(schema_version=OPERATIONS_VERSION))
            await connection.execute(update(report_files).values(state='processing'))
        with self.assertRaisesRegex(ValueError, 'runtime_busy'):
            async with self.engine.begin() as connection:
                await migrate_report_documents(connection)
        async with self.engine.begin() as connection:
            self.assertEqual(await connection.scalar(text('SELECT schema_version FROM report_runtime_settings')), OPERATIONS_VERSION)
            await connection.execute(update(runtime_settings).values(schema_version=DOCUMENT_VERSION))
            await connection.execute(update(report_files).values(state='queued'))
        await self.queue.cancel(self.user, job)

    async def test_http_mode_rejection_preserves_owner_download_and_confirmation_deadline(self):
        runtime = ReportRuntime(self.store, ReportRuntimeConfig())
        job = await self.queue.submit(self.user, b'source')
        claimed = await self.queue.claim_next()
        async with claimed[1]:
            await claimed[1].wait_for_confirmation(str(uuid4()), (MissingItem('customer_name', 'empty'),))
        await self.queue.reconcile()
        waiting = await self.queue.status(self.user, job)
        await self.queue.set_mode('drain')
        body = {key: waiting[key] for key in ('source_sha256', 'parse_revision', 'missing_items')}
        body['accepted'] = True
        async with await self.client(runtime) as client:
            headers = {'authorization': 'owner'}
            response = await client.post('/api/report-presentations', headers=headers, files={'file': ('report.docx', b'source')})
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()['detail'], 'report_not_accepting')
            response = await client.post(f'/api/report-presentations/{job}/confirm', headers=headers, json=body)
            self.assertEqual(response.status_code, 503)
        current = await self.queue.status(self.user, job)
        self.assertEqual(current['confirmation_expires_at'], waiting['confirmation_expires_at'])
        await self.queue.set_mode('readonly')
        await self.queue.set_mode('active')
        self.assertTrue(await self.queue.confirm(self.user, job, MissingConfirmation(
            waiting['source_sha256'], waiting['parse_revision'], (MissingItem('customer_name', 'empty'),), True)))

    async def client(self, runtime=None):
        async def authenticate(request: Request):
            token = request.headers.get('authorization')
            if token == 'owner':
                return self.user
            if token == 'other':
                return self.other
            if token == 'admin':
                return {'user_type': 'admin', 'acct_uuid': 'admin'}
            raise HTTPException(401)
        app = FastAPI()
        app.include_router(get_router(authenticate), prefix='/api')
        if runtime is not None:
            app.state.report_runtime = runtime
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')

    async def test_api_disabled_upload_bounds_and_owner_isolation(self):
        async with await self.client() as client:
            self.assertEqual((await client.get('/api/report-presentations/unknown', headers={'authorization': 'owner'})).status_code, 503)
        runtime = ReportRuntime(self.store, ReportRuntimeConfig())
        async with await self.client(runtime) as client:
            headers = {'authorization': 'owner'}
            for name, content, expected in [('report.docm', b'x', 422), ('report.docx', b'', 422)]:
                response = await client.post('/api/report-presentations', headers=headers, files={'file': (name, content)})
                self.assertEqual(response.status_code, expected, response.text)
            oversized = await client.post('/api/report-presentations', headers={**headers, 'content-length': str(22 * 1024**2)}, content=b'x')
            self.assertEqual(oversized.status_code, 413)
            response = await client.post('/api/report-presentations', headers=headers, files={'file': ('private.docx', b'source')})
            self.assertEqual(response.status_code, 202, response.text)
            job = response.json()['job_id']
            self.assertNotIn('private.docx', response.text)
            for token in ('other', 'admin'):
                for path in (f'/{job}', f'/{job}/download'):
                    self.assertEqual((await client.get('/api/report-presentations' + path, headers={'authorization': token})).status_code, 404)
                for action in ('cancel', 'confirm'):
                    body = {'source_sha256': '0' * 64, 'parse_revision': str(uuid4()), 'missing_items': [], 'accepted': False}
                    response = await client.post(f'/api/report-presentations/{job}/{action}', headers={'authorization': token}, json=body)
                    self.assertEqual(response.status_code, 404, response.text)
            self.assertEqual((await client.get(f'/api/report-presentations/{job}')).status_code, 401)
            self.assertEqual((await client.get(f'/api/report-presentations/{job}/download', headers=headers)).status_code, 410)

    async def wait_status(self, job, state):
        async with asyncio.timeout(30):
            while True:
                status = await self.queue.status(self.user, job)
                if status['status'] == state:
                    return status
                if status['status'] == 'failed':
                    self.fail(str(status))
                await asyncio.sleep(0.02)

    async def test_real_child_upload_status_download(self):
        document = synthetic_document()
        add_statistics(document)
        add_figures(document)
        self.runtime = ReportRuntime(self.store, ReportRuntimeConfig())
        await self.runtime.start()
        async with await self.client(self.runtime) as client:
            headers = {'authorization': 'owner'}
            response = await client.post('/api/report-presentations', headers=headers,
                                        files={'file': ('report.docx', document_bytes(document))})
            self.assertEqual(response.status_code, 202, response.text)
            job = response.json()['job_id']
            status = await self.wait_status(job, 'completed')
            self.assertTrue(status['downloadable'])
            response = await client.get(f'/api/report-presentations/{job}/download', headers=headers)
            self.assertEqual(response.status_code, 200, response.text[:100])
            self.assertTrue(response.content.startswith(b'PK'))
            self.assertIn('report.pptx', response.headers['content-disposition'])
            self.assertEqual(response.headers['cache-control'], 'no-store')
            async with self.store.transaction() as session:
                self.assertEqual(await session.scalar(text('SELECT count(*) FROM report_download_leases')), 0)

    async def test_document_names_rename_and_original_download_owner_expiry(self):
        from urllib.parse import quote
        source = b'exact original document bytes'
        name = '年度 測試報告.docx'
        job = await self.queue.submit(self.user, source, filename=name)
        _, worker, _ = await self.queue.claim_next()
        async with worker:
            await worker.publish(self.artifact)
        await self.queue.reconcile()
        runtime = ReportRuntime(self.store, ReportRuntimeConfig())
        async with await self.client(runtime) as client:
            headers = {'authorization': 'owner'}
            status = (await client.get(f'/api/report-presentations/{job}', headers=headers)).json()
            self.assertEqual(status['display_name'], name[:-5])
            self.assertEqual(status['original_filename'], name)
            async with self.store.transaction() as session:
                await session.execute(update(report_files).values(display_name=name))
            self.assertEqual((await self.queue.status(self.user, job))['display_name'], name[:-5])
            self.assertTrue(status['source_downloadable'])
            expires = status['expires_at']
            for token in ('other', 'admin'):
                self.assertEqual((await client.patch(f'/api/report-presentations/{job}', headers={'authorization': token}, json={'display_name': 'other'})).status_code, 404)
                self.assertEqual((await client.get(f'/api/report-presentations/{job}/source', headers={'authorization': token})).status_code, 404)
            for invalid in ('', ' ', 'x' * 201, 'line\nbreak'):
                self.assertEqual((await client.patch(f'/api/report-presentations/{job}', headers=headers, json={'display_name': invalid})).status_code, 422)
            await self.queue.set_mode('drain')
            await self.queue.set_mode('readonly')
            self.assertEqual((await client.patch(f'/api/report-presentations/{job}', headers=headers, json={'display_name': '可辨識的工作名稱'})).status_code, 200)
            status = (await client.get(f'/api/report-presentations/{job}', headers=headers)).json()
            self.assertEqual(status['display_name'], '可辨識的工作名稱')
            self.assertEqual(status['expires_at'], expires)
            for action, expected_name in [('download', '年度 測試報告.pptx'), ('source', name)]:
                response = await client.get(f'/api/report-presentations/{job}/{action}', headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertIn("filename*=UTF-8''" + quote(expected_name, safe=''), response.headers['content-disposition'])
                self.assertEqual(response.content, source if action == 'source' else self.artifact.content)
            identifier = await self.queue.identifier(self.user, job)
            async with self.store.transaction() as session:
                self.assertEqual(await session.scalar(text('SELECT reserved_bytes FROM report_files')), len(source) + len(self.artifact.content))
                self.assertEqual(await session.scalar(text('SELECT count(*) FROM report_download_leases')), 0)
            async with self.store.download(self.user, identifier, source=True) as lease:
                self.time += timedelta(hours=24)
                self.assertEqual((await self.store.cleanup())['busy'], 1)
                self.assertTrue((self.root / identifier / 'source.docx').exists())
            self.assertEqual((await client.get(f'/api/report-presentations/{job}/source', headers=headers)).status_code, 410)
            self.assertEqual((await self.store.cleanup())['cleaned'], 1)
            self.assertFalse((self.root / identifier).exists())

    async def test_legacy_missing_source_is_not_fabricated(self):
        job = await self.queue.submit(self.user, b'old')
        _, worker, _ = await self.queue.claim_next()
        async with worker:
            await worker.publish(self.artifact)
        identifier = await self.queue.identifier(self.user, job)
        (self.root / identifier / 'source.docx').unlink()
        async with self.store.transaction() as session:
            await session.execute(update(report_files).values(original_filename=None, display_name=None))
        await self.queue.reconcile()
        status = await self.queue.status(self.user, job)
        self.assertTrue(status['downloadable'])
        self.assertFalse(status['source_downloadable'])
        self.assertIsNone(status['original_filename'])
        with self.assertRaisesRegex(StorageError, 'artifact_unavailable'):
            async with self.store.download(self.user, identifier, source=True):
                self.fail('legacy source must not be fabricated')

    async def test_output_filename_independent_persistent_and_owner_only(self):
        from urllib.parse import quote
        job = await self.queue.submit(self.user, b'original', filename='source.docx')
        _, worker, _ = await self.queue.claim_next()
        async with worker:
            await worker.publish(self.artifact)
        await self.queue.reconcile()
        before = await self.queue.status(self.user, job)
        runtime = ReportRuntime(self.store, ReportRuntimeConfig())
        async with await self.client(runtime) as client:
            path = f'/api/report-presentations/{job}/output-name'
            for token in ('other', 'admin'):
                self.assertEqual((await client.patch(path, headers={'authorization': token}, json={'output_filename': 'other'})).status_code, 404)
            for name in (' ', '../escape', 'bad/name', 'bad\\name', 'a\nb', 'x'*181):
                self.assertEqual((await client.patch(path, headers={'authorization': 'owner'}, json={'output_filename': name})).status_code, 422)
            response = await client.patch(path, headers={'authorization': 'owner'}, json={'output_filename': '年度 簡報'})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['output_filename'], '年度 簡報.pptx')
            after = await self.queue.status(self.user, job)
            self.assertEqual(after['original_filename'], before['original_filename'])
            self.assertEqual(after['display_name'], before['display_name'])
            self.assertEqual(after['expires_at'], before['expires_at'])
            response = await client.get(f'/api/report-presentations/{job}/download', headers={'authorization': 'owner'})
            self.assertIn(quote('年度 簡報.pptx'), response.headers['content-disposition'])
            response = await client.get(f'/api/report-presentations/{job}/source', headers={'authorization': 'owner'})
            self.assertIn('source.docx', response.headers['content-disposition'])

    async def test_output_upgrade_from_document_schema_retains_existing_values(self):
        from backend.services.report_bootstrap import prepare_report_schema
        job = await self.queue.submit(self.user, b'old', filename='old.docx')
        await self.queue.cancel(self.user, job)
        await self.queue.set_mode('drain')
        await self.queue.set_mode('readonly')
        async with self.engine.begin() as connection:
            await connection.execute(text('DELETE FROM report_storage_schema_versions WHERE version=:version'), {'version': OUTPUT_NAME_VERSION})
            await connection.execute(text('DELETE FROM report_storage_schema_versions WHERE version=:version'), {'version': PDF_VERSION})
            await connection.execute(text('ALTER TABLE report_files DROP COLUMN output_filename'))
            await prepare_report_schema(connection, 1)
            await prepare_report_schema(connection, 1)
        status = await self.queue.status(self.user, job)
        self.assertEqual(status['original_filename'], 'old.docx')
        self.assertEqual(status['output_filename'], 'old.pptx')
        self.assertEqual(status['service_mode'], 'readonly')

    async def test_pdf_automatic_pair_owner_download_expiry_and_failure_independence(self):
        from backend.services.report_pdf import ReportPdfCoordinator
        from pypdf import PdfWriter
        from io import BytesIO
        import hashlib
        import json
        self.store.pdf_enabled = True
        job = await self.queue.submit(self.user, b'original', filename='source.docx')
        _, worker, _ = await self.queue.claim_next()
        async with worker:
            await worker.publish(self.artifact)
        await self.queue.reconcile()
        coordinator = ReportPdfCoordinator(self.store, str(Path(self.temp.name) / 'exchange'))
        identifier = await self.queue.identifier(self.user, job)
        async def renderer_result(kind, success=True):
            async with self.store.transaction() as session:
                row = await self.store.row(session, identifier)
            export = row['pdf_exports'][kind]
            handle = coordinator.exchange.lock(export['token'])
            try:
                if success:
                    writer = PdfWriter()
                    writer.add_blank_page(width=600, height=400)
                    output = BytesIO()
                    writer.write(output)
                    content = output.getvalue()
                    handle.write('result.pdf', content)
                    handle.write('result.json', json.dumps({'state': 'ready', 'size': len(content),
                        'sha256': hashlib.sha256(content).hexdigest(), 'renderer': 'test'}).encode())
                else:
                    handle.write('result.json', b'{"state":"failed","code":"pdf_conversion_failed"}')
            finally:
                handle.close()
        try:
            await coordinator.tick()
            identifier = await self.queue.identifier(self.user, job)
            async with self.store.transaction() as session:
                row = await self.store.row(session, identifier)
                self.assertEqual(row['pdf_exports']['presentation']['state'], 'rendering', row['pdf_exports'])
                self.assertEqual(row['pdf_exports']['source']['state'], 'queued')
                first = row['pdf_exports']['presentation']['token']
                self.assertTrue((Path(self.temp.name) / 'exchange' / first / 'input.pptx').is_file())
            await coordinator.tick()
            self.assertEqual(len(os.listdir(coordinator.exchange.fd)), 1)
            await renderer_result('presentation', False)
            await coordinator.tick()
            await renderer_result('source')
            await coordinator.tick()
            status = await self.queue.status(self.user, job)
            self.assertEqual(status['status'], 'completed')
            self.assertEqual(status['pdf_exports']['source']['state'], 'ready')
            self.assertEqual(status['pdf_exports']['presentation']['state'], 'failed')
            self.assertNotIn('token', str(status['pdf_exports']))
            self.assertFalse((Path(self.temp.name) / 'exchange' / first).exists())
            runtime = ReportRuntime(self.store, ReportRuntimeConfig())
            async with await self.client(runtime) as client:
                route = f'/api/report-presentations/{job}/pdf/source'
                self.assertEqual((await client.get(route, headers={'authorization': 'other'})).status_code, 404)
                response = await client.get(route, headers={'authorization': 'owner'})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.content.startswith(b'%PDF-'))
                self.assertEqual(response.headers['content-type'], 'application/pdf')
                self.assertIn('source_doc.pdf', response.headers['content-disposition'])
                self.assertEqual((await client.get(f'/api/report-presentations/{job}/download', headers={'authorization': 'owner'})).status_code, 200)
            await self.queue.retry_pdf(self.user, job, 'presentation')
            await coordinator.tick()
            await renderer_result('presentation')
            await coordinator.tick()
            status = await self.queue.status(self.user, job)
            self.assertTrue(all(export['state'] == 'ready' for export in status['pdf_exports'].values()))
            async with self.store.download(self.user, identifier, pdf='presentation') as lease:
                self.assertIn('source_ppt.pdf', lease.content_disposition)
            await self.queue.rename_output(self.user, job, 'custom-name')
            async with self.store.download(self.user, identifier, pdf='presentation') as lease:
                self.assertIn('custom-name_ppt.pdf', lease.content_disposition)
            self.time += timedelta(hours=24)
            with self.assertRaisesRegex(StorageError, 'artifact_unavailable'):
                async with self.store.download(self.user, identifier, pdf='source'):
                    pass
            await self.store.cleanup()
            self.assertFalse((self.root / identifier).exists())
        finally:
            coordinator.exchange.close()

    async def test_pdf_dispatch_waits_for_pptx_worker_lock(self):
        from backend.services.report_pdf import ReportPdfCoordinator
        from pypdf import PdfWriter
        from io import BytesIO
        import hashlib
        import json
        self.store.pdf_enabled = True
        job = await self.queue.submit(self.user, b'original')
        identifier = await self.queue.identifier(self.user, job)
        _, worker, _ = await self.queue.claim_next()
        coordinator = ReportPdfCoordinator(self.store, str(Path(self.temp.name) / 'exchange'))
        base_size = len(b'original') + len(self.artifact.content)
        try:
            async with worker:
                await worker.publish(self.artifact)
                await coordinator.tick()
                async with self.store.transaction() as session:
                    row = await self.store.row(session, identifier)
                self.assertEqual(row['pdf_exports'], {kind: {'state': 'queued'} for kind in ('source', 'presentation')})
                self.assertEqual(row['reserved_bytes'], base_size)
                self.assertEqual(os.listdir(coordinator.exchange.fd), [])
            await self.queue.reconcile()
            writer = PdfWriter()
            writer.add_blank_page(width=600, height=400)
            stream = BytesIO()
            writer.write(stream)
            content = stream.getvalue()
            await coordinator.tick()
            for kind in ('presentation', 'source'):
                async with self.store.transaction() as session:
                    row = await self.store.row(session, identifier)
                self.assertEqual(row['pdf_exports'][kind]['state'], 'rendering')
                handle = coordinator.exchange.lock(row['pdf_exports'][kind]['token'])
                try:
                    handle.write('result.pdf', content)
                    handle.write('result.json', json.dumps({'state': 'ready', 'size': len(content),
                        'sha256': hashlib.sha256(content).hexdigest()}).encode())
                finally:
                    handle.close()
                await coordinator.tick()
            status = await self.queue.status(self.user, job)
            self.assertEqual(status['status'], 'completed')
            self.assertTrue(all(export['state'] == 'ready' for export in status['pdf_exports'].values()))
            async with self.store.transaction() as session:
                row = await self.store.row(session, identifier)
            self.assertEqual(row['reserved_bytes'], base_size + len(content) * 2)
            self.assertEqual(os.listdir(coordinator.exchange.fd), [])
        finally:
            coordinator.exchange.close()

    async def test_pdf_timeout_restart_and_drain_preserve_artifacts_and_reservations(self):
        from backend.services.report_pdf import ReportPdfCoordinator
        self.store.pdf_enabled = True
        job = await self.queue.submit(self.user, b'original')
        _, worker, _ = await self.queue.claim_next()
        async with worker:
            await worker.publish(self.artifact)
        await self.queue.reconcile()
        identifier = await self.queue.identifier(self.user, job)
        root = str(Path(self.temp.name) / 'exchange')
        coordinator = ReportPdfCoordinator(self.store, root)
        await self.queue.set_mode('drain')
        try:
            await coordinator.tick()
            async with self.store.transaction() as session:
                row = await self.store.row(session, identifier)
                token = row['pdf_exports']['presentation']['token']
                self.assertGreater(row['reserved_bytes'], len(b'original') + len(self.artifact.content))
            with self.assertRaisesRegex(StorageError, 'runtime_busy'):
                await self.queue.set_mode('readonly')
            coordinator.exchange.close()
            coordinator = ReportPdfCoordinator(self.store, root)
            await coordinator.tick()
            self.assertEqual(len(os.listdir(coordinator.exchange.fd)), 1)
            handle = coordinator.exchange.lock(token)
            self.time += timedelta(seconds=241)
            await coordinator.tick()
            self.assertTrue((Path(root) / token / 'cancel').exists())
            handle.close()
            await coordinator.tick()
            status = await self.queue.status(self.user, job)
            self.assertEqual(status['pdf_exports']['presentation']['code'], 'pdf_timeout')
            self.assertTrue(status['downloadable'])
            self.time += timedelta(seconds=241)
            await coordinator.tick()
            await self.queue.set_mode('readonly')
            async with self.store.transaction() as session:
                row = await self.store.row(session, identifier)
                self.assertEqual(row['reserved_bytes'], len(b'original') + len(self.artifact.content))
            with self.assertRaisesRegex(StorageError, 'report_not_accepting'):
                await self.queue.retry_pdf(self.user, job, 'source')
        finally:
            coordinator.exchange.close()

    async def test_pdf_validation_does_not_hold_report_transaction_or_delete_live_download(self):
        from backend.services.report_pdf import ReportPdfCoordinator
        from pypdf import PdfWriter
        from io import BytesIO
        import hashlib
        import json
        import threading
        self.store.pdf_enabled = True
        job = await self.queue.submit(self.user, b'original')
        _, worker, _ = await self.queue.claim_next()
        async with worker:
            await worker.publish(self.artifact)
        await self.queue.reconcile()
        identifier = await self.queue.identifier(self.user, job)
        coordinator = ReportPdfCoordinator(self.store, str(Path(self.temp.name) / 'exchange'))
        entered = threading.Event()
        release = threading.Event()
        ticking = None
        try:
            await coordinator.tick()
            async with self.store.transaction() as session:
                row = await self.store.row(session, identifier)
            handle = coordinator.exchange.lock(row['pdf_exports']['presentation']['token'])
            writer = PdfWriter()
            writer.add_blank_page(width=600, height=400)
            stream = BytesIO()
            writer.write(stream)
            content = stream.getvalue()
            handle.write('result.pdf', content)
            handle.write('result.json', json.dumps({'state': 'ready', 'size': len(content),
                'sha256': hashlib.sha256(content).hexdigest()}).encode())
            handle.close()
            def validate(payload):
                entered.set()
                if not release.wait(5):
                    raise AssertionError('Validation test gate timed out')
                return 1
            with patch('backend.services.report_pdf.validate_pdf', validate):
                ticking = asyncio.create_task(coordinator.tick())
                self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                await asyncio.wait_for(self.queue.status(self.user, job), 2)
                async with self.store.download(self.user, identifier):
                    release.set()
                    await ticking
                    self.assertEqual((await self.queue.status(self.user, job))['pdf_exports']['presentation']['state'], 'rendering')
            await coordinator.tick()
            self.assertEqual((await self.queue.status(self.user, job))['pdf_exports']['presentation']['state'], 'ready')
        finally:
            release.set()
            if ticking is not None:
                await asyncio.gather(ticking, return_exceptions=True)
            coordinator.exchange.close()

    async def test_pdf_ready_results_survive_deadline_and_restart_while_downloading(self):
        from backend.services.report_pdf import ReportPdfCoordinator
        from pypdf import PdfWriter
        from io import BytesIO
        import hashlib
        import json
        self.store.pdf_enabled = True
        job = await self.queue.submit(self.user, b'original')
        _, worker, _ = await self.queue.claim_next()
        async with worker:
            await worker.publish(self.artifact)
        await self.queue.reconcile()
        identifier = await self.queue.identifier(self.user, job)
        expires_at = (await self.queue.status(self.user, job))['expires_at']
        root = str(Path(self.temp.name) / 'exchange')
        coordinator = ReportPdfCoordinator(self.store, root)
        writer = PdfWriter()
        writer.add_blank_page(width=600, height=400)
        stream = BytesIO()
        writer.write(stream)
        content = stream.getvalue()
        digest = hashlib.sha256(content).hexdigest()
        base_size = len(b'original') + len(self.artifact.content)
        try:
            await coordinator.tick()
            for index, kind in enumerate(('presentation', 'source')):
                with self.subTest(kind=kind):
                    async with self.store.transaction() as session:
                        row = await self.store.row(session, identifier)
                    export = row['pdf_exports'][kind]
                    handle = coordinator.exchange.lock(export['token'])
                    try:
                        handle.write('result.pdf', content)
                        handle.write('result.json', json.dumps({'state': 'ready', 'size': len(content),
                            'sha256': digest}).encode())
                    finally:
                        handle.close()
                    async with self.store.download(self.user, identifier, source=kind == 'source') as lease:
                        for _ in range(5):
                            self.time += timedelta(seconds=50)
                            self.assertTrue(await lease.read(1))
                            await coordinator.tick()
                        self.assertGreater(self.time.timestamp(), export['deadline'])
                        async with self.store.transaction() as session:
                            row = await self.store.row(session, identifier)
                        self.assertEqual(row['pdf_exports'][kind], export)
                        self.assertEqual(row['reserved_bytes'], base_size + len(content) * index + export['reservation'])
                        self.assertTrue((Path(root) / export['token'] / 'result.pdf').exists())
                        coordinator.exchange.close()
                        coordinator = ReportPdfCoordinator(self.store, root)
                        await coordinator.tick()
                        async with self.store.transaction() as session:
                            row = await self.store.row(session, identifier)
                        self.assertEqual(row['pdf_exports'][kind], export)
                    await coordinator.tick()
                    async with self.store.download(self.user, identifier, pdf=kind) as lease:
                        self.assertEqual(await lease.read(), content)
                    self.assertFalse((Path(root) / export['token']).exists())
            status = await self.queue.status(self.user, job)
            self.assertEqual(status['status'], 'completed')
            self.assertEqual(status['expires_at'], expires_at)
            self.assertTrue(all(export['state'] == 'ready' for export in status['pdf_exports'].values()))
            async with self.store.transaction() as session:
                row = await self.store.row(session, identifier)
            self.assertEqual(row['reserved_bytes'], base_size + len(content) * 2)
            self.assertEqual(os.listdir(coordinator.exchange.fd), [])
        finally:
            coordinator.exchange.close()

    async def test_pdf_completed_exchange_is_discarded_when_artifact_expires(self):
        from backend.services.report_pdf import ReportPdfCoordinator
        from pypdf import PdfWriter
        from io import BytesIO
        import hashlib
        import json
        self.store.pdf_enabled = True
        job = await self.queue.submit(self.user, b'original')
        _, worker, _ = await self.queue.claim_next()
        async with worker:
            await worker.publish(self.artifact)
        await self.queue.reconcile()
        identifier = await self.queue.identifier(self.user, job)
        coordinator = ReportPdfCoordinator(self.store, str(Path(self.temp.name) / 'exchange'))
        try:
            await coordinator.tick()
            async with self.store.transaction() as session:
                row = await self.store.row(session, identifier)
            handle = coordinator.exchange.lock(row['pdf_exports']['presentation']['token'])
            try:
                writer = PdfWriter()
                writer.add_blank_page(width=600, height=400)
                stream = BytesIO()
                writer.write(stream)
                content = stream.getvalue()
                handle.write('result.pdf', content)
                handle.write('result.json', json.dumps({'state': 'ready', 'size': len(content),
                    'sha256': hashlib.sha256(content).hexdigest()}).encode())
            finally:
                handle.close()
            self.time += timedelta(hours=24)
            await coordinator.tick()
            self.assertEqual(os.listdir(coordinator.exchange.fd), [])
            self.assertFalse((self.root / identifier / 'presentation.pdf').exists())
            async with self.store.transaction() as session:
                row = await self.store.row(session, identifier)
            self.assertEqual(row['reserved_bytes'], len(b'original') + len(self.artifact.content))
            self.assertEqual(row['pdf_exports']['presentation']['state'], 'failed')
            with self.assertRaisesRegex(StorageError, 'artifact_unavailable'):
                async with self.store.download(self.user, identifier):
                    pass
            await self.store.cleanup()
            self.assertFalse((self.root / identifier).exists())
        finally:
            coordinator.exchange.close()

    async def test_pdf_schema_upgrade_preserves_existing_metadata_and_refuses_unknown(self):
        from backend.services.report_bootstrap import prepare_report_schema
        job = await self.queue.submit(self.user, b'original', filename='existing.docx')
        await self.queue.cancel(self.user, job)
        await self.queue.set_mode('drain')
        await self.queue.set_mode('readonly')
        async with self.engine.begin() as connection:
            await connection.execute(text('DELETE FROM report_storage_schema_versions WHERE version=:version'), {'version': PDF_VERSION})
            await connection.execute(text('ALTER TABLE report_files DROP COLUMN pdf_exports'))
            await prepare_report_schema(connection, 1)
            await prepare_report_schema(connection, 1)
        status = await self.queue.status(self.user, job)
        self.assertEqual(status['original_filename'], 'existing.docx')
        self.assertEqual(status['service_mode'], 'readonly')
        self.assertEqual(status['pdf_exports'], {})
        async with self.engine.begin() as connection:
            await connection.execute(text("INSERT INTO report_storage_schema_versions(version) VALUES ('future_pdf_schema')"))
        with self.assertRaisesRegex(ValueError, 'report_schema_requires_explicit_migration'):
            async with self.engine.begin() as connection:
                await migrate_report_pdf(connection)

    async def test_real_child_missing_confirmation_and_resume(self):
        document = synthetic_document()
        add_statistics(document)
        add_figures(document)
        document.tables[0].cell(0, 0).paragraphs[0].text = ''
        self.runtime = ReportRuntime(self.store, ReportRuntimeConfig())
        await self.runtime.start()
        job = await self.runtime.queue.submit(self.user, document_bytes(document))
        self.runtime.wake()
        status = await self.wait_status(job, 'awaiting_confirmation')
        self.assertEqual(status['missing_items'], [{'target': 'customer_name', 'reason': 'empty'}])
        async with await self.client(self.runtime) as client:
            body = {key: status[key] for key in ('source_sha256', 'parse_revision', 'missing_items')}
            response = await client.post(f'/api/report-presentations/{job}/confirm', headers={'authorization': 'owner'}, json={**body, 'accepted': True})
            self.assertEqual(response.status_code, 200, response.text)
        completed = await self.wait_status(job, 'completed')
        self.assertEqual(completed['missing_items'], status['missing_items'])

    async def test_asgi_download_disconnect_waits_for_lease_cleanup(self):
        job = await self.queue.submit(self.user, b'source')
        _, worker, _ = await self.queue.claim_next()
        async with worker:
            await worker.publish(self.artifact)
        await self.queue.reconcile()
        runtime = ReportRuntime(self.store, ReportRuntimeConfig())
        async with await self.client(runtime) as client:
            app = client._transport.app
            original = self.store.download
            finished = asyncio.Event()
            streamed = asyncio.Event()

            @asynccontextmanager
            async def delayed_cleanup(*arguments):
                async with original(*arguments) as lease:
                    try:
                        yield lease
                    finally:
                        await asyncio.sleep(0.01)
                finished.set()

            async def receive():
                await streamed.wait()
                return {'type': 'http.disconnect'}

            async def send(message):
                if message['type'] == 'http.response.body' and message.get('body'):
                    streamed.set()
                    await asyncio.sleep(0.01)

            scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.0'},
                     'http_version': '1.1', 'method': 'GET', 'scheme': 'http',
                     'path': f'/api/report-presentations/{job}/download', 'root_path': '',
                     'query_string': b'', 'headers': [(b'authorization', b'owner')],
                     'server': ('test', 80), 'client': ('test', 1)}
            with patch.object(self.store, 'download', delayed_cleanup):
                await app(scope, receive, send)
            self.assertTrue(finished.is_set())
        async with self.store.transaction() as session:
            self.assertEqual(await session.scalar(text('SELECT count(*) FROM report_download_leases')), 0)
        handle = self.store.files.lock(await self.queue.identifier(self.user, job))
        handle.close()

    async def test_malformed_not_confirmable_and_safe_error(self):
        self.runtime = ReportRuntime(self.store, ReportRuntimeConfig())
        await self.runtime.start()
        job = await self.runtime.queue.submit(self.user, b'not a zip; private text')
        self.runtime.wake()
        async with asyncio.timeout(10):
            while (await self.queue.status(self.user, job))['status'] != 'failed':
                await asyncio.sleep(0.02)
        status = await self.queue.status(self.user, job)
        self.assertEqual(status['error_code'], 'unsupported_document')
        self.assertNotIn('private text', str(status))