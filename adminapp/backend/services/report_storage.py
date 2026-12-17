from contextlib import asynccontextmanager
from datetime import timedelta
import asyncio
import hashlib
import os
import re
from urllib.parse import quote
from uuid import uuid4

from sqlalchemy import delete, func, insert, select, text, update

from backend.core.report_presentation_contract import (
    CONTRACT_VERSION, DEFAULT_LIMITS, OUTPUT_MIME, MissingConfirmation,
    owner_from_authenticated_user,
)
from backend.core.report_presentation_generator import _validate_package
from backend.core.report_presentation_template import TEMPLATE_VERSION
from backend.core.report_runtime_contract import report_filename
from backend.repository.report_storage_schema import (
    STORAGE_LOCK, report_download_leases as leases, report_files as files,
)
from backend.services.report_private_files import PrivateFiles, StorageError, storage_id


TERMINAL = frozenset({'failed', 'cancelled', 'expired', 'missing'})
PENDING = ('queued', 'processing', 'awaiting_confirmation', 'publishing')


async def file_io(operation, *arguments):
    task = asyncio.create_task(asyncio.to_thread(operation, *arguments))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


def validate_artifact(content):
    _validate_package(content, expected_slides=None)


class ReportStorage:
    def __init__(self, sessions, root, limits=DEFAULT_LIMITS, clock=None):
        self.sessions = sessions
        self.files = PrivateFiles(root)
        self.limits = limits
        self.clock = clock

    def close(self):
        self.files.close()

    @asynccontextmanager
    async def transaction(self):
        async with self.sessions() as session:
            async with session.begin():
                await session.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': STORAGE_LOCK})
                yield session

    async def now(self, session):
        return self.clock() if self.clock else await session.scalar(select(func.clock_timestamp()))

    async def row(self, session, identifier, user=None):
        storage_id(identifier)
        row = (await session.execute(select(files).where(files.c.storage_id == identifier))).mappings().first()
        if row is None:
            raise StorageError('storage_unavailable')
        if user is not None:
            owner = owner_from_authenticated_user(user)
            if (row['owner_type'], row['owner_id']) != (owner.user_type, owner.acct_uuid):
                raise StorageError('storage_unavailable')
        return row

    async def capacity(self, session, owner_type, owner_id, additional):
        total = await session.scalar(select(func.coalesce(func.sum(files.c.reserved_bytes), 0)))
        owned = await session.scalar(select(func.coalesce(func.sum(files.c.reserved_bytes), 0)).where(
            files.c.owner_type == owner_type, files.c.owner_id == owner_id))
        usage = await file_io(self.files.usage)
        disk = os.fstatvfs(self.files.fd)
        if (max(total, usage) + additional > self.limits.storage_bytes
                or owned + additional > self.limits.owner_storage_bytes
                or disk.f_bavail * disk.f_frsize < additional):
            raise StorageError('storage_capacity')

    async def create_upload(self, user, content, *, register=None, admit=None, filename='report.docx'):
        owner = owner_from_authenticated_user(user)
        if not isinstance(content, bytes) or len(content) > self.limits.upload_bytes:
            raise StorageError('resource_limit')
        identifier = str(uuid4())
        async with self.transaction() as session:
            if admit is not None:
                await admit(session)
            pending = await session.scalar(select(func.count()).select_from(files).where(
                files.c.owner_type == owner.user_type, files.c.owner_id == owner.acct_uuid,
                files.c.state.in_(PENDING)))
            if pending >= self.limits.owner_pending_jobs:
                raise StorageError('pending_limit')
            await self.capacity(session, owner.user_type, owner.acct_uuid, len(content))
            now = await self.now(session)
            await file_io(self.files.create, identifier)
            handle = self.files.lock(identifier)
            try:
                await file_io(handle.write, 'source.docx', content)
                await session.execute(insert(files).values(
                    storage_id=identifier, owner_type=owner.user_type, owner_id=owner.acct_uuid,
                    original_filename=report_filename(filename), display_name=report_filename(filename)[:-5],
                    state='queued', source_size=len(content), source_sha256=hashlib.sha256(content).hexdigest(),
                    reserved_bytes=len(content), created_at=now, queued_at=now, updated_at=now))
                if register is not None:
                    await register(session, identifier, now)
            finally:
                handle.close()
        return identifier

    async def status(self, user, identifier):
        owner_from_authenticated_user(user)
        async with self.transaction() as session:
            row = await self.row(session, identifier, user)
            now = await self.now(session)
            available = row['state'] == 'ready' and row['expires_at'] is not None and now < row['expires_at']
            source_available = False
            if available:
                try:
                    handle = self.files.lock(identifier, shared=True)
                    try:
                        available = await file_io(handle.digest, 'artifact.pptx') == (row['artifact_size'], row['artifact_sha256'])
                        try:
                            source_available = await file_io(handle.digest, 'source.docx') == (row['source_size'], row['source_sha256'])
                        except (OSError, StorageError):
                            source_available = False
                    finally:
                        handle.close()
                except (OSError, StorageError):
                    available = False
                    source_available = False
            return {'storage_id': identifier, 'state': row['state'], 'downloadable': available,
                    'source_downloadable': source_available,
                    'expires_at': row['expires_at'], 'confirmation_expires_at': row['confirmation_expires_at']}

    async def claim(self, identifier):
        handle = None
        try:
            async with self.transaction() as session:
                worker = await self.claim_in_transaction(session, identifier)
                handle = worker.handle
            return worker
        except BaseException:
            if handle is not None:
                handle.close()
            raise

    async def claim_in_transaction(self, session, identifier):
        row = await self.row(session, identifier)
        if row['state'] != 'queued':
            raise StorageError('invalid_storage_state')
        now = await self.now(session)
        if row['queued_at'] + timedelta(seconds=self.limits.confirmation_seconds) <= now:
            raise StorageError('queue_expired')
        handle = self.files.lock(identifier)
        try:
            if await file_io(handle.digest, 'source.docx') != (row['source_size'], row['source_sha256']):
                raise StorageError('source_integrity')
            token = str(uuid4())
            await session.execute(update(files).where(files.c.storage_id == identifier).values(
                state='processing', worker_token=token,
                worker_expires_at=now + timedelta(seconds=self.limits.wall_seconds), updated_at=now))
            return WorkerLease(self, identifier, token, handle)
        except BaseException:
            handle.close()
            raise

    async def worker_row(self, session, worker):
        row = await self.row(session, worker.identifier)
        now = await self.now(session)
        if (row['worker_token'] != worker.token or row['state'] not in ('processing', 'publishing')
                or row['worker_expires_at'] is None or row['worker_expires_at'] <= now):
            raise StorageError('stale_worker')
        if row['cancel_requested_at'] is not None:
            raise StorageError('cancel_requested')
        return row, now

    async def heartbeat(self, worker):
        async with self.transaction() as session:
            _, now = await self.worker_row(session, worker)
            await session.execute(update(files).where(files.c.storage_id == worker.identifier).values(
                worker_expires_at=now + timedelta(seconds=self.limits.wall_seconds), updated_at=now))

    async def wait_for_confirmation(self, worker, parse_revision, missing_items):
        storage_id(parse_revision)
        safe = []
        allowed_reasons = {'not_found', 'empty', 'placeholder', 'ambiguous', 'ambiguous_structure',
                           'unsupported_structure', 'empty_row', 'caption_number_mismatch',
                           'external_image', 'unsupported_image', 'unsupported_image_effect', 'unsupported_image_layout'}
        for item in missing_items:
            target_pattern = (r'(?:customer_name|project_name|doc_name|start_date|end_date|mtmpl_count|'
                              r'person_count|total_mail_count|mail_rows|mail\.\d+(?:\.[0-4])?|'
                              r'(?:people_rates|message_rates)\.(?:access|click|file)\.'
                              r'(?:percentage|numerator|denominator)|figures\.(?:[1-9]|1[0-2]))')
            if not re.fullmatch(target_pattern, item.target) or item.reason not in allowed_reasons:
                raise StorageError('invalid_missing_items')
            safe.append({'target': item.target, 'reason': item.reason})
        if not safe:
            raise StorageError('invalid_missing_items')
        async with self.transaction() as session:
            _, now = await self.worker_row(session, worker)
            await session.execute(update(files).where(files.c.storage_id == worker.identifier).values(
                state='awaiting_confirmation', parse_revision=parse_revision, missing_items=safe,
                confirmation_expires_at=now + timedelta(seconds=self.limits.confirmation_seconds),
                confirmation_accepted_at=None, worker_token=None, worker_expires_at=None, updated_at=now))

    async def confirm(self, user, identifier, confirmation: MissingConfirmation, *, on_confirm=None):
        owner_from_authenticated_user(user)
        async with self.transaction() as session:
            row = await self.row(session, identifier, user)
            now = await self.now(session)
            expected = [{'target': item.target, 'reason': item.reason} for item in confirmation.missing_items]
            if (not confirmation.accepted or confirmation.source_sha256 != row['source_sha256']
                    or confirmation.parse_revision != row['parse_revision'] or expected != row['missing_items']):
                raise StorageError('missing_confirmation_required')
            if row['confirmation_accepted_at'] is not None:
                return False
            if (row['state'] != 'awaiting_confirmation' or row['confirmation_expires_at'] is None
                    or row['confirmation_expires_at'] <= now):
                raise StorageError('confirmation_expired')
            await session.execute(update(files).where(files.c.storage_id == identifier).values(
                state='queued', confirmation_accepted_at=now, confirmation_expires_at=None,
                queued_at=now, updated_at=now))
            if on_confirm is not None:
                await on_confirm(session, identifier, now)
            return True

    async def cancel(self, user, identifier):
        owner_from_authenticated_user(user)
        async with self.transaction() as session:
            row = await self.row(session, identifier, user)
            now = await self.now(session)
            if row['state'] in TERMINAL or row['state'] == 'ready':
                return row['state']
            state = row['state'] if row['state'] in ('processing', 'publishing') else 'cancelled'
            await session.execute(update(files).where(files.c.storage_id == identifier).values(
                state=state, cancel_requested_at=now, updated_at=now))
        if state == 'cancelled':
            await self.cleanup()
        return 'cancel_requested' if state in ('processing', 'publishing') else state

    async def prepare_publish(self, worker, generated):
        if generated.intermediate or generated.template_version != TEMPLATE_VERSION:
            raise StorageError('invalid_artifact')
        content = generated.content
        if len(content) > self.limits.owner_storage_bytes:
            raise StorageError('storage_capacity')
        await file_io(validate_artifact, content)
        async with self.transaction() as session:
            row, now = await self.worker_row(session, worker)
            if row['state'] != 'processing':
                raise StorageError('invalid_storage_state')
            warnings = [{'target': item.target, 'reason': item.reason} for item in generated.warnings]
            if (warnings != (row['missing_items'] or [])
                    or warnings and row['confirmation_accepted_at'] is None):
                raise StorageError('missing_confirmation_required')
            await self.capacity(session, row['owner_type'], row['owner_id'], len(content))
            await file_io(worker.handle.write, 'artifact.part', content)
            await session.execute(update(files).where(files.c.storage_id == worker.identifier).values(
                state='publishing', artifact_size=len(content), artifact_sha256=hashlib.sha256(content).hexdigest(),
                template_version=generated.template_version, contract_version=CONTRACT_VERSION,
                reserved_bytes=row['reserved_bytes'] + len(content), updated_at=now))

    async def finish_publish(self, worker):
        async with self.transaction() as session:
            row, now = await self.worker_row(session, worker)
            if row['state'] != 'publishing':
                raise StorageError('invalid_storage_state')
            if await file_io(worker.handle.digest, 'artifact.part') != (row['artifact_size'], row['artifact_sha256']):
                raise StorageError('artifact_integrity')
            await file_io(worker.handle.publish)
            await self.mark_ready(session, row, now)

    async def mark_ready(self, session, row, now):
        await session.execute(update(files).where(files.c.storage_id == row['storage_id']).values(
            state='ready', reserved_bytes=row['artifact_size'] + row['source_size'], worker_token=None, worker_expires_at=None,
            pdf_exports={kind: {'state': 'queued'} for kind in ('source', 'presentation')} if getattr(self, 'pdf_enabled', False) else {},
            published_at=now, expires_at=now + timedelta(seconds=self.limits.artifact_seconds), updated_at=now))

    async def release_worker(self, worker):
        try:
            async with self.transaction() as session:
                row = await self.row(session, worker.identifier)
                if row['worker_token'] == worker.token:
                    now = await self.now(session)
                    state = 'cancelled' if row['cancel_requested_at'] else 'failed'
                    await session.execute(update(files).where(files.c.storage_id == worker.identifier).values(
                        state=row['state'] if row['state'] == 'publishing' and not row['cancel_requested_at'] else state,
                        worker_expires_at=now, updated_at=now))
        finally:
            worker.handle.close()
        await self.cleanup()

    @asynccontextmanager
    async def download(self, user, identifier, *, source=False, pdf=None):
        owner_from_authenticated_user(user)
        handle = None
        stream = None
        download = None
        registered = False
        lease_id = str(uuid4())
        try:
            async with self.transaction() as session:
                row = await self.row(session, identifier, user)
                now = await self.now(session)
                if row['state'] != 'ready' or row['expires_at'] is None or now >= row['expires_at']:
                    raise StorageError('artifact_unavailable')
                name = 'source.docx' if source else 'artifact.pptx'
                size = row['source_size'] if source else row['artifact_size']
                digest = row['source_sha256'] if source else row['artifact_sha256']
                if pdf is not None:
                    if pdf not in ('source', 'presentation'):
                        raise StorageError('artifact_unavailable')
                    export = (row['pdf_exports'] or {}).get(pdf, {})
                    if export.get('state') != 'ready':
                        raise StorageError('artifact_unavailable')
                    name, size, digest = pdf + '.pdf', export['size'], export['sha256']
                try:
                    handle = self.files.lock(identifier, shared=True)
                    if await file_io(handle.digest, name) != (size, digest):
                        raise StorageError('artifact_unavailable')
                    stream = handle.open(name)
                except (OSError, StorageError):
                    raise StorageError('artifact_unavailable') from None
                await session.execute(insert(leases).values(
                    lease_id=lease_id, storage_id=identifier, started_at=now, heartbeat_at=now,
                    expires_at=now + timedelta(seconds=self.limits.download_seconds)))
            registered = True
            filename = report_filename(row['original_filename'])
            filename = filename if source else row['output_filename'] or filename[:-5] + '.pptx'
            if pdf is not None:
                filename = (report_filename(row['original_filename'])[:-5] if pdf == 'source'
                            else (row['output_filename'] or report_filename(row['original_filename'])[:-5] + '.pptx')[:-5]) + ('_doc.pdf' if pdf == 'source' else '_ppt.pdf')
            download = DownloadLease(self, lease_id, stream, handle, size,
                                     filename, source=source, pdf=pdf is not None)
            yield download
        finally:
            if download is not None:
                download.close()
            else:
                if stream is not None:
                    stream.close()
                if handle is not None:
                    handle.close()
            if registered:
                async with self.transaction() as session:
                    await session.execute(delete(leases).where(leases.c.lease_id == lease_id))

    async def cleanup(self):
        result = {'cleaned': 0, 'recovered': 0, 'busy': 0, 'warnings': []}
        async with self.transaction() as session:
            now = await self.now(session)
            await session.execute(delete(leases).where(
                (leases.c.expires_at <= now)
                | (leases.c.heartbeat_at <= now - timedelta(seconds=self.limits.download_idle_seconds))))
            rows = (await session.execute(select(files))).mappings().all()
            known = {row['storage_id'] for row in rows}
            for row in rows:
                identifier = row['storage_id']
                handle = None
                try:
                    handle = self.files.lock(identifier)
                    state = row['state']
                    if state in ('processing', 'publishing'):
                        if row['worker_expires_at'] is not None and row['worker_expires_at'] > now:
                            continue
                        if state == 'publishing' and row['cancel_requested_at'] is None:
                            recovered = False
                            for name in ('artifact.pptx', 'artifact.part'):
                                try:
                                    valid = await file_io(handle.digest, name) == (row['artifact_size'], row['artifact_sha256'])
                                except FileNotFoundError:
                                    continue
                                if valid:
                                    if name == 'artifact.part':
                                        await file_io(handle.publish)
                                    await file_io(handle.unlink, 'artifact.part')
                                    await self.mark_ready(session, row, now)
                                    result['recovered'] += 1
                                    recovered = True
                                    break
                            if recovered:
                                continue
                        state = 'cancelled' if row['cancel_requested_at'] else 'failed'
                    elif state == 'awaiting_confirmation':
                        if row['confirmation_expires_at'] is None or row['confirmation_expires_at'] > now:
                            continue
                        state = 'expired'
                    elif state == 'queued':
                        if row['queued_at'] + timedelta(seconds=self.limits.confirmation_seconds) > now:
                            continue
                        state = 'expired'
                    elif state == 'ready':
                        try:
                            valid = await file_io(handle.digest, 'artifact.pptx') == (row['artifact_size'], row['artifact_sha256'])
                        except FileNotFoundError:
                            valid = False
                        if not valid:
                            state = 'missing'
                        elif row['expires_at'] > now:
                            await file_io(handle.unlink, 'artifact.part')
                            for name in ('source.pdf.part', 'presentation.pdf.part'):
                                await file_io(handle.unlink, name)
                            continue
                        else:
                            state = 'expired'
                    if state in TERMINAL:
                        await file_io(handle.remove)
                        await session.execute(delete(leases).where(leases.c.storage_id == identifier))
                        exports = {kind: {'state': 'expired'} for kind in (row['pdf_exports'] or {})}
                        await session.execute(update(files).where(files.c.storage_id == identifier).values(
                            state=state, reserved_bytes=0, pdf_exports=exports, worker_token=None, worker_expires_at=None, updated_at=now))
                        result['cleaned'] += 1
                except BlockingIOError:
                    result['busy'] += 1
                except FileNotFoundError:
                    state = row['state'] if row['state'] in TERMINAL else 'missing'
                    await session.execute(update(files).where(files.c.storage_id == identifier).values(
                        state=state, reserved_bytes=0, pdf_exports={kind: {'state': 'expired'} for kind in (row['pdf_exports'] or {})},
                        worker_token=None, worker_expires_at=None, updated_at=now))
                except (OSError, StorageError):
                    result['warnings'].append('storage_cleanup_failed')
                finally:
                    if handle is not None:
                        handle.close()
            for name in os.listdir(self.files.fd):
                if name in known:
                    continue
                handle = None
                try:
                    storage_id(name)
                    info = os.stat(name, dir_fd=self.files.fd, follow_symlinks=False)
                    age = now.timestamp() - info.st_mtime
                    if age < self.limits.cleanup_interval_seconds:
                        continue
                    handle = self.files.lock(name)
                    await file_io(handle.remove)
                    result['cleaned'] += 1
                except BlockingIOError:
                    result['busy'] += 1
                except (OSError, StorageError):
                    result['warnings'].append('storage_orphan_cleanup_failed')
                finally:
                    if handle is not None:
                        handle.close()
        return result


class WorkerLease:
    def __init__(self, store, identifier, token, handle):
        self.store, self.identifier, self.token, self.handle = store, identifier, token, handle

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await self.store.release_worker(self)

    async def read_source(self):
        async with self.store.transaction() as session:
            row, _ = await self.store.worker_row(session, self)
            if await file_io(self.handle.digest, 'source.docx') != (row['source_size'], row['source_sha256']):
                raise StorageError('source_integrity')
            with self.handle.open('source.docx') as stream:
                return await file_io(stream.read, self.store.limits.upload_bytes + 1)

    async def heartbeat(self):
        await self.store.heartbeat(self)

    async def wait_for_confirmation(self, revision, missing_items):
        await self.store.wait_for_confirmation(self, revision, missing_items)

    async def publish(self, generated):
        await self.store.prepare_publish(self, generated)
        await self.store.finish_publish(self)


class DownloadLease:
    content_type = OUTPUT_MIME

    def __init__(self, store, lease_id, stream, handle, size, filename='report.pptx', *, source=False, pdf=False):
        self.store, self.lease_id, self.stream, self.size = store, lease_id, stream, size
        self.handle = handle
        self.closed = False
        self.deadline = asyncio.get_running_loop().time() + store.limits.download_seconds
        self.timer = None
        self.refresh_timer()
        self.content_type = 'application/pdf' if pdf else 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' if source else OUTPUT_MIME
        fallback = 'report.pdf' if pdf else 'report.docx' if source else 'report.pptx'
        self.content_disposition = 'attachment; filename="' + fallback + '"; filename*=UTF-8\'\'' + quote(filename, safe='')

    def refresh_timer(self):
        if self.timer is not None:
            self.timer.cancel()
        loop = asyncio.get_running_loop()
        seconds = min(self.store.limits.download_idle_seconds, max(0, self.deadline - loop.time()))
        self.timer = loop.call_later(seconds, self.close)

    def close(self):
        if not self.closed:
            self.closed = True
            self.timer.cancel()
            self.stream.close()
            self.handle.close()

    async def read(self, size=65536):
        if self.closed:
            raise StorageError('download_expired')
        if not isinstance(size, int) or not 1 <= size <= 1024 * 1024:
            raise StorageError('invalid_chunk_size')
        async with self.store.transaction() as session:
            row = (await session.execute(select(leases).where(leases.c.lease_id == self.lease_id))).mappings().first()
            now = await self.store.now(session)
            if (row is None or row['expires_at'] <= now
                    or row['heartbeat_at'] + timedelta(seconds=self.store.limits.download_idle_seconds) <= now):
                self.close()
                raise StorageError('download_expired')
            await session.execute(update(leases).where(leases.c.lease_id == self.lease_id).values(heartbeat_at=now))
        if self.closed:
            raise StorageError('download_expired')
        self.refresh_timer()
        return self.stream.read(size)