import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from sqlalchemy import insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.core.report_presentation_contract import DEFAULT_LIMITS, MissingConfirmation, MissingItem
from backend.core.report_presentation_generator import generate_presentation
from backend.repository.report_storage_schema import (
    MIGRATION_VERSION, migrate_report_storage, report_files as files,
    report_download_leases as leases, schema_versions,
)
from backend.services.report_private_files import StorageError
from backend.services.report_storage import ReportStorage
from backend.tests.test_report_presentation_generator import synthetic_report


TEST_URL = os.environ.get('DPT_STORAGE_TEST_DATABASE_URL')


@unittest.skipUnless(TEST_URL, 'requires isolated dpt_storage_test PostgreSQL')
class StoragePostgresTests(unittest.IsolatedAsyncioTestCase):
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
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'reports'
        self.time = datetime(2030, 1, 1, tzinfo=timezone.utc)
        self.store = ReportStorage(self.sessions, self.root, clock=lambda: self.time)
        self.user = {'user_type': 'customer', 'acct_uuid': str(uuid4())}
        self.other = {'user_type': 'user', 'acct_uuid': str(uuid4())}

    async def asyncTearDown(self):
        self.store.close()
        self.temp.cleanup()
        async with self.engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))
        await self.engine.dispose()

    async def ready(self):
        identifier = await self.store.create_upload(self.user, b'synthetic DOCX bytes')
        async with await self.store.claim(identifier) as worker:
            self.assertEqual(await worker.read_source(), b'synthetic DOCX bytes')
            await worker.publish(self.artifact)
        return identifier

    async def test_migration_idempotent_and_independent(self):
        async with self.engine.begin() as connection:
            await migrate_report_storage(connection)
            rows = (await connection.execute(select(schema_versions.c.version))).scalars().all()
            self.assertEqual(rows, [MIGRATION_VERSION])
            names = (await connection.execute(text(
                'SELECT tablename FROM pg_tables WHERE schemaname=:schema'), {'schema': self.schema})).scalars().all()
            self.assertEqual(set(names), {'report_files', 'report_download_leases', 'report_storage_schema_versions'})

    async def test_owner_only_download_and_source_retained(self):
        identifier = await self.ready()
        status = await self.store.status(self.user, identifier)
        self.assertTrue(status['downloadable'])
        self.assertEqual(status['expires_at'], self.time + timedelta(hours=24))
        self.assertTrue(status['source_downloadable'])
        self.assertTrue((self.root / identifier / 'source.docx').exists())
        async with self.store.download(self.user, identifier, source=True) as download:
            self.assertEqual(await download.read(), b'synthetic DOCX bytes')
        async with self.store.download(self.user, identifier) as download:
            content = bytearray()
            while chunk := await download.read():
                content.extend(chunk)
            self.assertEqual(bytes(content), self.artifact.content)
            self.assertEqual(download.content_type, 'application/vnd.openxmlformats-officedocument.presentationml.presentation')
            self.assertNotIn('\n', download.content_disposition)
        for user in (self.other, {'user_type': 'admin', 'acct_uuid': 'admin'}):
            with self.subTest(user_type=user['user_type']), self.assertRaises(StorageError):
                async with self.store.download(user, identifier):
                    self.fail('unauthorized')
            with self.assertRaises(StorageError):
                await self.store.status(user, identifier)
            with self.assertRaises(StorageError):
                async with self.store.download(user, identifier, source=True):
                    self.fail('unauthorized source')

    async def test_platform_unknown_and_missing_identity_rejected(self):
        for user in ({}, {'user_type': 'platform_admin', 'acct_uuid': 'platform_admin'},
                     {'user_type': 'unknown', 'acct_uuid': str(uuid4())}):
            with self.subTest(user=user), self.assertRaises(PermissionError):
                await self.store.create_upload(user, b'data')

    async def test_expiry_boundary_and_cleanup_idempotent(self):
        identifier = await self.ready()
        self.time += timedelta(hours=24)
        self.assertFalse((await self.store.status(self.user, identifier))['downloadable'])
        with self.assertRaisesRegex(StorageError, 'artifact_unavailable'):
            async with self.store.download(self.user, identifier):
                pass
        with self.assertRaisesRegex(StorageError, 'artifact_unavailable'):
            async with self.store.download(self.user, identifier, source=True):
                pass
        result = await self.store.cleanup()
        self.assertEqual(result['cleaned'], 1)
        self.assertFalse((self.root / identifier).exists())
        await self.store.cleanup()
        self.assertEqual((await self.store.status(self.user, identifier))['state'], 'expired')

    async def test_download_lock_prevents_expiry_cleanup(self):
        identifier = await self.ready()
        self.time += timedelta(hours=24, seconds=-1)
        async with self.store.download(self.user, identifier) as download:
            self.time += timedelta(seconds=2)
            result = await self.store.cleanup()
            self.assertEqual(result['busy'], 1)
            self.assertTrue((self.root / identifier / 'artifact.pptx').exists())
            self.assertTrue(await download.read())
        self.assertEqual((await self.store.cleanup())['cleaned'], 1)

    async def test_download_idle_and_absolute_timeouts(self):
        identifier = await self.ready()
        async with self.store.download(self.user, identifier) as download:
            self.time += timedelta(seconds=self.store.limits.download_idle_seconds)
            with self.assertRaisesRegex(StorageError, 'download_expired'):
                await download.read()
        async with self.store.download(self.user, identifier) as download:
            self.time += timedelta(seconds=self.store.limits.download_seconds)
            with self.assertRaisesRegex(StorageError, 'download_expired'):
                await download.read()

    async def test_busy_worker_not_removed_even_if_lease_expired(self):
        identifier = await self.store.create_upload(self.user, b'data')
        worker = await self.store.claim(identifier)
        self.time += timedelta(seconds=121)
        result = await self.store.cleanup()
        self.assertEqual(result['busy'], 1)
        self.assertTrue((self.root / identifier / 'source.docx').exists())
        with self.assertRaisesRegex(StorageError, 'stale_worker'):
            await worker.read_source()
        worker.handle.close()
        self.assertEqual((await self.store.cleanup())['cleaned'], 1)
        self.assertEqual((await self.store.status(self.user, identifier))['state'], 'failed')

    async def test_restart_recovers_prepared_and_renamed_artifact(self):
        for rename in (False, True):
            identifier = await self.store.create_upload(self.user, b'data')
            worker = await self.store.claim(identifier)
            await self.store.prepare_publish(worker, self.artifact)
            if rename:
                worker.handle.publish()
            worker.handle.close()
            self.time += timedelta(seconds=121)
            reopened = ReportStorage(self.sessions, self.root, clock=lambda: self.time)
            try:
                self.assertEqual((await reopened.cleanup())['recovered'], 1)
                self.assertTrue((await reopened.status(self.user, identifier))['downloadable'])
                self.assertTrue((self.root / identifier / 'source.docx').exists())
            finally:
                reopened.close()

    async def test_cancel_processing_blocks_publish_and_releases_source(self):
        identifier = await self.store.create_upload(self.user, b'data')
        async with await self.store.claim(identifier) as worker:
            self.assertEqual(await self.store.cancel(self.user, identifier), 'cancel_requested')
            with self.assertRaisesRegex(StorageError, 'cancel_requested'):
                await worker.publish(self.artifact)
        self.assertFalse((self.root / identifier).exists())
        self.assertEqual((await self.store.status(self.user, identifier))['state'], 'cancelled')

    async def test_confirmation_owner_version_idempotency_and_expiry(self):
        identifier = await self.store.create_upload(self.user, b'data')
        revision = str(uuid4())
        missing = (MissingItem('figures.7', 'not_found'),)
        async with await self.store.claim(identifier) as worker:
            await worker.wait_for_confirmation(revision, missing)
        async with self.sessions() as session:
            row = (await session.execute(select(files).where(files.c.storage_id == identifier))).mappings().one()
        confirmation = MissingConfirmation(row['source_sha256'], revision, missing, True)
        with self.assertRaises(StorageError):
            await self.store.confirm(self.other, identifier, confirmation)
        with self.assertRaisesRegex(StorageError, 'missing_confirmation_required'):
            await self.store.confirm(self.user, identifier, replace(confirmation, parse_revision=str(uuid4())))
        self.assertTrue(await self.store.confirm(self.user, identifier, confirmation))
        self.assertFalse(await self.store.confirm(self.user, identifier, confirmation))
        await self.store.cancel(self.user, identifier)
        await self.store.cleanup()
        second = await self.store.create_upload(self.user, b'data')
        async with await self.store.claim(second) as worker:
            await worker.wait_for_confirmation(str(uuid4()), missing)
        self.time += timedelta(hours=24)
        await self.store.cleanup()
        self.assertEqual((await self.store.status(self.user, second))['state'], 'expired')

    async def test_pending_capacity_and_atomic_global_reservation(self):
        await self.store.create_upload(self.user, b'data')
        await self.store.create_upload(self.user, b'data')
        with self.assertRaisesRegex(StorageError, 'pending_limit'):
            await self.store.create_upload(self.user, b'data')
        constrained = ReportStorage(self.sessions, self.root, replace(DEFAULT_LIMITS, storage_bytes=12), clock=lambda: self.time)
        try:
            outcomes = await asyncio.gather(
                constrained.create_upload(self.other, b'abcd'),
                constrained.create_upload(self.other, b'abcd'), return_exceptions=True)
            self.assertEqual(sum(isinstance(outcome, str) for outcome in outcomes), 1)
            self.assertEqual(sum(isinstance(outcome, StorageError) for outcome in outcomes), 1)
        finally:
            constrained.close()

    async def test_missing_artifact_never_downloadable(self):
        identifier = await self.ready()
        (self.root / identifier / 'artifact.pptx').unlink()
        self.assertFalse((await self.store.status(self.user, identifier))['downloadable'])
        with self.assertRaises((OSError, StorageError)):
            async with self.store.download(self.user, identifier):
                pass
        await self.store.cleanup()
        self.assertEqual((await self.store.status(self.user, identifier))['state'], 'missing')

    async def test_orphan_cleanup_and_active_lock(self):
        identifier = str(uuid4())
        self.store.files.create(identifier)
        handle = self.store.files.lock(identifier)
        handle.write('source.docx', b'orphan')
        os.utime(self.root / identifier, (0, 0))
        self.assertEqual((await self.store.cleanup())['busy'], 1)
        handle.close()
        self.assertEqual((await self.store.cleanup())['cleaned'], 1)
        self.assertFalse((self.root / identifier).exists())

    async def test_symlink_cannot_be_read_or_cleaned_outside_root(self):
        identifier = await self.store.create_upload(self.user, b'data')
        source = self.root / identifier / 'source.docx'
        source.unlink()
        outside = Path(self.temp.name) / 'outside'
        outside.write_bytes(b'untouched')
        source.symlink_to(outside)
        await self.store.cancel(self.user, identifier)
        result = await self.store.cleanup()
        self.assertIn('storage_cleanup_failed', result['warnings'])
        self.assertEqual(outside.read_bytes(), b'untouched')

    async def test_intermediate_artifact_rejected(self):
        identifier = await self.store.create_upload(self.user, b'data')
        async with await self.store.claim(identifier) as worker:
            with self.assertRaisesRegex(StorageError, 'invalid_artifact'):
                await worker.publish(replace(self.artifact, intermediate=True))

    async def test_confirmed_job_gets_new_queue_deadline(self):
        identifier = await self.store.create_upload(self.user, b'data')
        revision = str(uuid4())
        missing = (MissingItem('figures.7', 'not_found'),)
        async with await self.store.claim(identifier) as worker:
            await worker.wait_for_confirmation(revision, missing)
        self.time += timedelta(hours=23)
        async with self.sessions() as session:
            row = (await session.execute(select(files).where(files.c.storage_id == identifier))).mappings().one()
        await self.store.confirm(self.user, identifier, MissingConfirmation(row['source_sha256'], revision, missing, True))
        self.time += timedelta(hours=2)
        await self.store.cleanup()
        self.assertEqual((await self.store.status(self.user, identifier))['state'], 'queued')
        self.assertTrue((self.root / identifier / 'source.docx').exists())

    async def test_prepared_artifact_tampering_is_never_ready(self):
        identifier = await self.store.create_upload(self.user, b'data')
        worker = await self.store.claim(identifier)
        await self.store.prepare_publish(worker, self.artifact)
        (self.root / identifier / 'artifact.part').write_bytes(b'tampered')
        with self.assertRaisesRegex(StorageError, 'artifact_integrity'):
            await self.store.finish_publish(worker)
        await self.store.release_worker(worker)
        self.assertFalse((await self.store.status(self.user, identifier))['downloadable'])
        self.assertFalse((self.root / identifier).exists())

    async def test_source_tamper_and_missing_metadata_not_authorized(self):
        identifier = await self.store.create_upload(self.user, b'data')
        (self.root / identifier / 'source.docx').write_bytes(b'changed')
        with self.assertRaisesRegex(StorageError, 'source_integrity'):
            await self.store.claim(identifier)
        with self.assertRaisesRegex(StorageError, '^storage_unavailable$'):
            await self.store.status(self.other, identifier)
        with self.assertRaisesRegex(StorageError, '^storage_unavailable$'):
            await self.store.status(self.other, str(uuid4()))

    async def test_owner_capacity_and_upload_size(self):
        limited = ReportStorage(self.sessions, self.root,
                                replace(DEFAULT_LIMITS, owner_storage_bytes=6, upload_bytes=5), clock=lambda: self.time)
        try:
            await limited.create_upload(self.user, b'abcd')
            with self.assertRaisesRegex(StorageError, 'storage_capacity'):
                await limited.create_upload(self.user, b'abc')
            with self.assertRaisesRegex(StorageError, 'resource_limit'):
                await limited.create_upload(self.other, b'abcdef')
            await limited.create_upload(self.other, b'abcd')
        finally:
            limited.close()

    async def test_failed_write_is_not_registered_or_downloadable(self):
        from unittest.mock import patch
        with patch('backend.services.report_private_files.FileLease.write', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                await self.store.create_upload(self.user, b'data')
        async with self.sessions() as session:
            self.assertEqual(len((await session.execute(select(files))).all()), 0)
        for directory in self.root.iterdir():
            os.utime(directory, (0, 0))
        await self.store.cleanup()
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_idle_download_closes_descriptor_without_another_read(self):
        identifier = await self.ready()
        limited = ReportStorage(self.sessions, self.root,
                                replace(DEFAULT_LIMITS, download_idle_seconds=0.01), clock=lambda: self.time)
        try:
            async with limited.download(self.user, identifier) as download:
                event = asyncio.Event()
                loop = asyncio.get_running_loop()
                callback = loop.call_later(0.03, event.set)
                try:
                    await asyncio.wait_for(event.wait(), 1)
                finally:
                    callback.cancel()
                self.assertTrue(download.closed)
                handle = limited.files.lock(identifier)
                handle.close()
                with self.assertRaisesRegex(StorageError, 'download_expired'):
                    await download.read()
        finally:
            limited.close()

    async def test_stale_download_receipt_reclaimed_after_crash(self):
        identifier = await self.ready()
        async with self.sessions.begin() as session:
            await session.execute(insert(leases).values(
                lease_id=str(uuid4()), storage_id=identifier,
                started_at=self.time - timedelta(hours=1), expires_at=self.time - timedelta(minutes=30),
                heartbeat_at=self.time - timedelta(hours=1)))
        await self.store.cleanup()
        async with self.sessions() as session:
            self.assertEqual(len((await session.execute(select(leases))).all()), 0)
        self.assertTrue((await self.store.status(self.user, identifier))['downloadable'])

    async def test_cancel_during_publishing_does_not_recover_as_success(self):
        identifier = await self.store.create_upload(self.user, b'data')
        worker = await self.store.claim(identifier)
        await self.store.prepare_publish(worker, self.artifact)
        await self.store.cancel(self.user, identifier)
        await self.store.release_worker(worker)
        self.assertEqual((await self.store.status(self.user, identifier))['state'], 'cancelled')
        self.assertFalse((self.root / identifier).exists())

    async def test_finalize_database_failure_recovers_renamed_file(self):
        from unittest.mock import patch
        identifier = await self.store.create_upload(self.user, b'data')
        worker = await self.store.claim(identifier)
        await self.store.prepare_publish(worker, self.artifact)
        with patch.object(self.store, 'mark_ready', side_effect=RuntimeError('simulated DB failure')):
            with self.assertRaises(RuntimeError):
                await self.store.finish_publish(worker)
        self.assertTrue((self.root / identifier / 'artifact.pptx').exists())
        self.assertFalse((await self.store.status(self.user, identifier))['downloadable'])
        worker.handle.close()
        self.time += timedelta(seconds=121)
        self.assertEqual((await self.store.cleanup())['recovered'], 1)
        self.assertTrue((await self.store.status(self.user, identifier))['downloadable'])

    async def test_expired_download_receipt_cannot_override_active_file_lock(self):
        identifier = await self.ready()
        async with self.store.download(self.user, identifier) as download:
            self.time += timedelta(hours=25)
            result = await self.store.cleanup()
            self.assertEqual(result['busy'], 1)
            self.assertTrue((self.root / identifier / 'artifact.pptx').exists())
            with self.assertRaisesRegex(StorageError, 'download_expired'):
                await download.read()
        self.assertEqual((await self.store.cleanup())['cleaned'], 1)

    async def test_same_identifier_different_account_type_cannot_access(self):
        identifier = await self.store.create_upload(self.user, b'data')
        user = {'user_type': 'user', 'acct_uuid': self.user['acct_uuid']}
        for operation in (self.store.status, self.store.cancel):
            with self.assertRaisesRegex(StorageError, '^storage_unavailable$'):
                await operation(user, identifier)

    async def test_confirmation_rejects_raw_content_as_target(self):
        identifier = await self.store.create_upload(self.user, b'data')
        async with await self.store.claim(identifier) as worker:
            with self.assertRaisesRegex(StorageError, 'invalid_missing_items'):
                await worker.wait_for_confirmation(str(uuid4()), (MissingItem('report private text', 'not_found'),))

    async def test_pending_cancellation_removes_source_immediately(self):
        identifier = await self.store.create_upload(self.user, b'data')
        self.assertEqual(await self.store.cancel(self.user, identifier), 'cancelled')
        self.assertFalse((self.root / identifier).exists())

    async def test_invalid_artifact_does_not_get_published(self):
        identifier = await self.store.create_upload(self.user, b'data')
        async with await self.store.claim(identifier) as worker:
            with self.assertRaises(Exception):
                await worker.publish(replace(self.artifact, content=b'not a pptx'))
        self.assertFalse((await self.store.status(self.user, identifier))['downloadable'])

    async def test_expired_queue_cannot_be_claimed_before_cleanup(self):
        identifier = await self.store.create_upload(self.user, b'data')
        self.time += timedelta(hours=24)
        with self.assertRaisesRegex(StorageError, 'queue_expired'):
            await self.store.claim(identifier)
        await self.store.cleanup()
        self.assertEqual((await self.store.status(self.user, identifier))['state'], 'expired')

    async def test_publishing_missing_results_requires_matching_owner_confirmation(self):
        missing = (MissingItem('figures.7', 'not_found'),)
        identifier = await self.store.create_upload(self.user, b'data')
        revision = str(uuid4())
        async with await self.store.claim(identifier) as worker:
            with self.assertRaisesRegex(StorageError, 'missing_confirmation_required'):
                await worker.publish(replace(self.artifact, warnings=missing))
            await worker.wait_for_confirmation(revision, missing)
        async with self.sessions() as session:
            row = (await session.execute(select(files).where(files.c.storage_id == identifier))).mappings().one()
        await self.store.confirm(self.user, identifier, MissingConfirmation(row['source_sha256'], revision, missing, True))
        async with await self.store.claim(identifier) as worker:
            with self.assertRaisesRegex(StorageError, 'missing_confirmation_required'):
                await worker.publish(self.artifact)
            with self.assertRaisesRegex(StorageError, 'missing_confirmation_required'):
                await worker.publish(replace(self.artifact, warnings=(MissingItem('figures.8', 'not_found'),)))
            await worker.publish(replace(self.artifact, warnings=missing))
        self.assertTrue((await self.store.status(self.user, identifier))['downloadable'])