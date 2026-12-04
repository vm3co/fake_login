from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, insert, select, text, update

from backend.core.report_presentation_contract import owner_from_authenticated_user
from backend.core.report_runtime_contract import report_filename, report_display_name, report_output_filename
from backend.repository.report_runtime_schema import report_jobs as jobs, runtime_settings
from backend.repository.report_operations_schema import report_operations
from backend.repository.report_storage_schema import DOCUMENT_VERSION, report_files as files
from backend.services.report_private_files import StorageError, storage_id


class ReportQueue:
    def __init__(self, store, concurrency=1):
        self.store = store
        self.concurrency = concurrency
        self.worker_id = str(uuid4())

    async def initialize(self):
        async with self.store.transaction() as session:
            setting = (await session.execute(select(runtime_settings))).mappings().first()
            if setting is None:
                await self.mode(session)
                await session.execute(insert(runtime_settings).values(
                    id=1, concurrency=self.concurrency, schema_version=DOCUMENT_VERSION))
            elif setting['concurrency'] != self.concurrency or setting['schema_version'] != DOCUMENT_VERSION:
                raise StorageError('runtime_configuration_mismatch')
            else:
                await self.mode(session)

    async def mode(self, session):
        value = await session.scalar(select(report_operations.c.mode).where(report_operations.c.id == 1))
        if value not in ('active', 'drain', 'readonly'):
            raise StorageError('runtime_configuration_mismatch')
        return value

    async def admit(self, session):
        if await self.mode(session) != 'active':
            raise StorageError('report_not_accepting')

    async def set_mode(self, mode):
        if mode not in ('active', 'drain', 'readonly'):
            raise StorageError('invalid_report_configuration')
        async with self.store.transaction() as session:
            previous = await self.mode(session)
            if mode == 'readonly' and previous != 'readonly':
                if previous != 'drain':
                    raise StorageError('report_drain_required')
                now = await self.store.now(session)
                active = await session.scalar(select(func.count()).select_from(files).where(
                    (files.c.state.in_(('processing', 'publishing')))
                    | ((files.c.state == 'queued') & (files.c.queued_at > now - timedelta(seconds=self.store.limits.confirmation_seconds)))))
                if active:
                    raise StorageError('runtime_busy')
                exports = (await session.execute(select(files.c.pdf_exports).where(files.c.state == 'ready', files.c.expires_at > now))).scalars().all()
                if any(value.get('state') in ('queued', 'rendering') for export in exports for value in (export or {}).values()):
                    raise StorageError('runtime_busy')
            await session.execute(update(report_operations).where(report_operations.c.id == 1).values(
                mode=mode, updated_at=await self.store.now(session)))
        return mode

    async def operation_status(self):
        async with self.store.transaction() as session:
            mode = await self.mode(session)
            setting = (await session.execute(select(runtime_settings))).mappings().first()
            counts = (await session.execute(select(files.c.state, func.count()).group_by(files.c.state))).all()
            return {'mode': mode, 'concurrency': setting['concurrency'] if setting else None,
                    'schema_version': setting['schema_version'] if setting else None, 'states': dict(counts)}

    async def configure(self, concurrency):
        if concurrency not in (1, 2):
            raise StorageError('invalid_report_configuration')
        async with self.store.transaction() as session:
            active = await session.scalar(select(func.count()).select_from(files).where(
                files.c.state.in_(('processing', 'publishing'))))
            if active:
                raise StorageError('runtime_busy')
            setting = (await session.execute(select(runtime_settings))).mappings().first()
            if setting is None:
                await session.execute(insert(runtime_settings).values(
                    id=1, concurrency=concurrency, schema_version=DOCUMENT_VERSION))
            else:
                if setting['schema_version'] != DOCUMENT_VERSION:
                    raise StorageError('runtime_configuration_mismatch')
                await session.execute(update(runtime_settings).where(runtime_settings.c.id == 1).values(
                    concurrency=concurrency))

    async def submit(self, user, content, filename='report.docx'):
        job_id = str(uuid4())

        async def register(session, identifier, now):
            await session.execute(insert(jobs).values(job_id=job_id, storage_id=identifier,
                                                      created_at=now, updated_at=now))

        await self.store.create_upload(user, content, register=register, admit=self.admit, filename=report_filename(filename))
        return job_id

    async def owned(self, session, user, job_id):
        owner = owner_from_authenticated_user(user)
        storage_id(job_id)
        row = (await session.execute(select(jobs, files.c.original_filename, files.c.display_name, files.c.output_filename, files.c.pdf_exports, files.c.source_sha256, files.c.parse_revision,
                    files.c.missing_items, files.c.confirmation_accepted_at, files.c.contract_version,
                    files.c.template_version)
                    .join(files, files.c.storage_id == jobs.c.storage_id)
                    .where(jobs.c.job_id == job_id, files.c.owner_type == owner.user_type,
                           files.c.owner_id == owner.acct_uuid))).mappings().first()
        if row is None:
            raise StorageError('storage_unavailable')
        return row

    async def status(self, user, job_id):
        async with self.store.transaction() as session:
            row = await self.owned(session, user, job_id)
            now = await self.store.now(session)
            position = None
            if row['state'] == 'queued':
                position = await session.scalar(select(func.count()).select_from(jobs.join(files)).where(
                    jobs.c.state == 'queued', files.c.state == 'queued',
                    files.c.queued_at > now - timedelta(seconds=self.store.limits.confirmation_seconds),
                    jobs.c.queue_sequence <= row['queue_sequence']))
            result = {'job_id': job_id, 'status': row['state'], 'stage': row['stage'],
                      'original_filename': row['original_filename'],
                      'display_name': (report_filename(row['original_filename'])[:-5]
                                       if row['original_filename'] and row['display_name'] in (None, row['original_filename'])
                                       else row['display_name']),
                      'output_filename': row['output_filename'] or report_filename(row['original_filename'])[:-5] + '.pptx',
                      'pdf_exports': {kind: {key: value for key, value in export.items() if key in ('state', 'code', 'pages')}
                                      for kind, export in (row['pdf_exports'] or {}).items()},
                      'service_mode': await self.mode(session),
                      'error_code': None if row['state'] == 'cancelled' else row['error_code'], 'queue_position': position,
                      'ahead_count': position - 1 if position else None,
                      'contract_version': row['contract_version'], 'template_version': row['template_version'],
                      'created_at': row['created_at'], 'updated_at': row['updated_at'],
                      'missing_items': row['missing_items'] or [],
                      'source_sha256': row['source_sha256'] if row['state'] == 'awaiting_confirmation' else None,
                      'parse_revision': row['parse_revision'] if row['state'] == 'awaiting_confirmation' else None}
        artifact = await self.store.status(user, row['storage_id'])
        result.update({key: artifact[key] for key in ('downloadable', 'source_downloadable', 'expires_at', 'confirmation_expires_at')})
        return result

    async def rename(self, user, job_id, name):
        name = report_display_name(name)
        async with self.store.transaction() as session:
            row = await self.owned(session, user, job_id)
            await session.execute(update(files).where(files.c.storage_id == row['storage_id']).values(display_name=name))
        return {'job_id': job_id, 'display_name': name}

    async def rename_output(self, user, job_id, filename):
        filename = report_output_filename(filename)
        async with self.store.transaction() as session:
            row = await self.owned(session, user, job_id)
            await session.execute(update(files).where(files.c.storage_id == row['storage_id']).values(output_filename=filename))
        return {'job_id': job_id, 'output_filename': filename}

    async def retry_pdf(self, user, job_id, kind):
        if kind not in ('source', 'presentation'):
            raise StorageError('artifact_unavailable')
        async with self.store.transaction() as session:
            await self.admit(session)
            job = await self.owned(session, user, job_id)
            row = await self.store.row(session, job['storage_id'], user)
            now = await self.store.now(session)
            if row['state'] != 'ready' or row['expires_at'] <= now:
                raise StorageError('artifact_unavailable')
            exports = dict(row['pdf_exports'] or {})
            if exports.get(kind, {}).get('state') != 'failed':
                raise StorageError('pdf_not_retryable')
            exports[kind] = {'state': 'queued'}
            await session.execute(update(files).where(files.c.storage_id == row['storage_id']).values(pdf_exports=exports))
        return {'state': 'queued'}

    async def identifier(self, user, job_id):
        async with self.store.transaction() as session:
            return (await self.owned(session, user, job_id))['storage_id']

    async def confirm(self, user, job_id, confirmation):
        identifier = await self.identifier(user, job_id)

        async def requeue(session, storage_identifier, now):
            await self.admit(session)
            await session.execute(update(jobs).where(jobs.c.job_id == job_id,
                jobs.c.storage_id == storage_identifier).values(state='queued', stage='queued',
                queue_sequence=text("nextval(pg_get_serial_sequence('report_jobs','queue_sequence'))"),
                claimed_by=None, error_code=None, updated_at=now))

        return await self.store.confirm(user, identifier, confirmation, on_confirm=requeue)

    async def cancel(self, user, job_id):
        result = await self.store.cancel(user, await self.identifier(user, job_id))
        await self.reconcile()
        return result

    async def claim_next(self):
        worker = None
        try:
            async with self.store.transaction() as session:
                setting = (await session.execute(select(runtime_settings))).mappings().one()
                if setting['concurrency'] != self.concurrency or setting['schema_version'] != DOCUMENT_VERSION:
                    raise StorageError('runtime_configuration_mismatch')
                if await self.mode(session) == 'readonly':
                    return None
                active = await session.scalar(select(func.count()).select_from(jobs).where(jobs.c.state == 'running'))
                if active >= setting['concurrency']:
                    return None
                now = await self.store.now(session)
                row = (await session.execute(select(jobs).join(files).where(
                    jobs.c.state == 'queued', files.c.state == 'queued',
                    files.c.queued_at > now - timedelta(seconds=self.store.limits.confirmation_seconds))
                    .order_by(jobs.c.queue_sequence).limit(1))).mappings().first()
                if row is None:
                    return None
                try:
                    worker = await self.store.claim_in_transaction(session, row['storage_id'])
                except BlockingIOError:
                    return None
                except (OSError, StorageError):
                    await session.execute(update(files).where(files.c.storage_id == row['storage_id']).values(
                        state='failed', updated_at=now))
                    await session.execute(update(jobs).where(jobs.c.job_id == row['job_id']).values(
                        state='failed', stage='failed', error_code='source_integrity', updated_at=now))
                    return None
                await session.execute(update(jobs).where(jobs.c.job_id == row['job_id']).values(
                    state='running', stage='parsing', claimed_by=self.worker_id, updated_at=now))
                saved = dict(await self.store.row(session, row['storage_id']))
            return row['job_id'], worker, saved
        except BaseException:
            if worker is not None:
                worker.handle.close()
            raise

    async def stage(self, job_id, stage):
        async with self.store.transaction() as session:
            await session.execute(update(jobs).where(jobs.c.job_id == job_id,
                jobs.c.claimed_by == self.worker_id, jobs.c.state == 'running').values(stage=stage))

    async def reconcile(self, job_id=None, error_code=None):
        async with self.store.transaction() as session:
            rows = (await session.execute(select(jobs.c.job_id, jobs.c.state, files.c.state.label('file_state'))
                                          .join(files))).mappings().all()
            for row in rows:
                state = row['file_state']
                if state in ('processing', 'publishing'):
                    continue
                mapped = 'completed' if state == 'ready' else state
                if mapped == 'queued' and row['state'] == 'running':
                    continue
                values = {'state': mapped, 'stage': mapped, 'claimed_by': None,
                          'updated_at': await self.store.now(session)}
                if mapped == 'cancelled':
                    values['error_code'] = None
                elif row['job_id'] == job_id and error_code:
                    values['error_code'] = error_code
                await session.execute(update(jobs).where(jobs.c.job_id == row['job_id']).values(**values))