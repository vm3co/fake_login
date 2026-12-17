import asyncio
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

from sqlalchemy import select, update

from backend.repository.report_storage_schema import report_files as files
from backend.services.report_private_files import PrivateFiles, StorageError
from backend.services.report_storage import file_io


PDF_MAX_BYTES = 50 * 1024**2
EXCHANGE_RESERVATION = 600 * 1024**2
PDF_TIMEOUT_SECONDS = 240
EXCHANGE_NAMES = frozenset({'request.json', 'request.json.part', 'input.docx', 'input.pptx',
                            'result.json', 'result.json.part', 'result.pdf', 'result.pdf.part', 'cancel'})
PDF_ERRORS = frozenset({'pdf_timeout', 'pdf_conversion_failed', 'pdf_output_limit', 'pdf_source_integrity',
                        'pdf_cancelled', 'storage_capacity', 'source_unavailable', 'invalid_pdf'})


def validate_pdf(content):
    if not 8 <= len(content) <= PDF_MAX_BYTES or not content.startswith(b'%PDF-') or b'%%EOF' not in content[-1024:]:
        raise StorageError('invalid_pdf')
    with tempfile.TemporaryFile() as stream:
        stream.write(content)
        stream.seek(0)
        try:
            result = subprocess.run([sys.executable, '-m', 'backend.scripts.report_pdf_validate', str(stream.fileno())],
                pass_fds=(stream.fileno(),), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15,
                env={key: value for key, value in os.environ.items() if key in ('PATH', 'LANG', 'LC_ALL', 'PYTHONPATH')})
        except subprocess.TimeoutExpired:
            raise StorageError('invalid_pdf') from None
    if result.returncode or len(result.stdout) > 1024:
        raise StorageError('invalid_pdf')
    return json.loads(result.stdout)['pages']


class ReportPdfCoordinator:
    def __init__(self, store, root):
        self.store = store
        self.exchange = PrivateFiles(root, EXCHANGE_NAMES)
        self.stopped = asyncio.Event()
        self.task = None

    async def start(self):
        self.task = asyncio.create_task(self.loop())

    async def stop(self):
        self.stopped.set()
        if self.task:
            await self.task
        self.exchange.close()

    async def loop(self):
        while not self.stopped.is_set():
            try:
                await self.tick()
            except Exception:
                import logging
                logging.getLogger(__name__).warning('Report PDF coordinator temporarily unavailable')
            try:
                await asyncio.wait_for(self.stopped.wait(), 0.5)
            except asyncio.TimeoutError:
                pass

    def cancel_exchange(self, identifier):
        directory = os.open(identifier, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.exchange.fd)
        try:
            descriptor = os.open('cancel', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=directory)
            os.close(descriptor)
        finally:
            os.close(directory)

    async def tick(self):
        prepared = await self.prepare_results()
        async with self.store.transaction() as session:
            from backend.repository.report_operations_schema import report_operations

            now = await self.store.now(session)
            mode = await session.scalar(select(report_operations.c.mode).where(report_operations.c.id == 1))
            rows = (await session.execute(select(files).order_by(files.c.published_at))).mappings().all()
            active = False
            known = set()
            for row in rows:
                exports = dict(row['pdf_exports'] or {})
                changed = False
                for kind, export in list(exports.items()):
                    if export.get('state') != 'rendering':
                        continue
                    token = export['token']
                    known.add(token)
                    obsolete = row['state'] != 'ready' or row['expires_at'] <= now
                    timed_out = now.timestamp() >= export['deadline']
                    try:
                        handle = self.exchange.lock(token)
                    except BlockingIOError:
                        if obsolete or timed_out:
                            await file_io(self.cancel_exchange, token)
                        active = True
                        continue
                    except FileNotFoundError:
                        exports[kind] = {'state': 'failed', 'code': 'pdf_conversion_failed'}
                        if export.get('reservation') and row['reserved_bytes']:
                            await session.execute(update(files).where(files.c.storage_id == row['storage_id']).values(
                                reserved_bytes=files.c.reserved_bytes - export['reservation']))
                        changed = True
                        continue
                    try:
                        result_available = 'result.json' in os.listdir(handle.directory)
                        if obsolete or (timed_out and not result_available):
                            exports[kind] = {'state': 'failed', 'code': 'pdf_timeout' if timed_out else 'pdf_cancelled'}
                            changed = True
                        elif not result_available:
                            active = True
                            continue
                        else:
                            try:
                                exports[kind] = await self.import_result(session, row, kind, prepared.get(token))
                            except BlockingIOError:
                                active = True
                                continue
                            changed = True
                        await file_io(handle.remove)
                        reservation = export.get('reservation', 0)
                        if reservation and row['state'] == 'ready':
                            await session.execute(update(files).where(files.c.storage_id == row['storage_id']).values(
                                reserved_bytes=files.c.reserved_bytes - reservation))
                        known.discard(token)
                    finally:
                        handle.close()
                if changed:
                    await session.execute(update(files).where(files.c.storage_id == row['storage_id']).values(pdf_exports=exports))
            await self.cleanup_orphans(known)
            if active or mode == 'readonly':
                return
            rows = (await session.execute(select(files).where(files.c.state == 'ready', files.c.expires_at > now)
                                           .order_by(files.c.published_at))).mappings().all()
            for row in rows:
                exports = dict(row['pdf_exports'] or {})
                if not exports and mode == 'active':
                    exports = {kind: {'state': 'queued'} for kind in ('presentation', 'source')}
                    await session.execute(update(files).where(files.c.storage_id == row['storage_id']).values(pdf_exports=exports))
                for kind in ('presentation', 'source'):
                    if exports.get(kind, {}).get('state') != 'queued':
                        continue
                    try:
                        exports[kind] = await self.dispatch(session, row, kind, now)
                    except BlockingIOError:
                        return
                    except (OSError, StorageError) as error:
                        code = str(error)
                        exports[kind] = {'state': 'failed', 'code': code if code in PDF_ERRORS else 'pdf_conversion_failed'}
                    await session.execute(update(files).where(files.c.storage_id == row['storage_id']).values(pdf_exports=exports))
                    if exports[kind]['state'] == 'rendering':
                        return

    async def dispatch(self, session, row, kind, now):
        name = 'source.docx' if kind == 'source' else 'artifact.pptx'
        expected = (row['source_size'], row['source_sha256']) if kind == 'source' else (row['artifact_size'], row['artifact_sha256'])
        reservation = expected[0] + PDF_MAX_BYTES * 2
        await self.store.capacity(session, row['owner_type'], row['owner_id'], reservation)
        disk = os.fstatvfs(self.exchange.fd)
        if disk.f_bavail * disk.f_frsize < EXCHANGE_RESERVATION:
            raise StorageError('storage_capacity')
        handle = self.store.files.lock(row['storage_id'], shared=True)
        try:
            if await file_io(handle.digest, name) != expected:
                raise StorageError('pdf_source_integrity')
            with handle.open(name) as stream:
                content = await file_io(stream.read, 200 * 1024**2 + 1)
        except FileNotFoundError:
            raise StorageError('source_unavailable') from None
        finally:
            handle.close()
        token = str(uuid4())
        self.exchange.create(token)
        exchange = self.exchange.lock(token)
        try:
            extension = 'docx' if kind == 'source' else 'pptx'
            await file_io(exchange.write, 'input.' + extension, content)
            request = {'kind': extension, 'size': len(content), 'sha256': hashlib.sha256(content).hexdigest()}
            await file_io(exchange.write, 'request.json', json.dumps(request).encode())
        except BaseException:
            await file_io(exchange.remove)
            raise
        finally:
            exchange.close()
        await session.execute(update(files).where(files.c.storage_id == row['storage_id']).values(
            reserved_bytes=files.c.reserved_bytes + reservation))
        return {'state': 'rendering', 'token': token, 'deadline': now.timestamp() + PDF_TIMEOUT_SECONDS,
                'reservation': reservation}

    async def prepare_results(self):
        async with self.store.sessions() as session:
            exports = (await session.execute(select(files.c.pdf_exports))).scalars().all()
        prepared = {}
        for values in exports:
            for export in (values or {}).values():
                if export.get('state') != 'rendering':
                    continue
                handle = None
                try:
                    handle = self.exchange.lock(export['token'])
                    if 'result.json' in os.listdir(handle.directory):
                        prepared[export['token']] = await self.read_result(handle)
                except (OSError, ValueError):
                    continue
                finally:
                    if handle is not None:
                        handle.close()
        return prepared

    async def read_result(self, exchange):
        try:
            with exchange.open('result.json') as stream:
                result = json.loads(await file_io(stream.read, 4097))
            if result.get('state') != 'ready':
                code = result.get('code')
                return {'state': 'failed', 'code': code if code in PDF_ERRORS else 'pdf_conversion_failed'}
            with exchange.open('result.pdf') as stream:
                content = await file_io(stream.read, PDF_MAX_BYTES + 1)
            if len(content) != result['size'] or hashlib.sha256(content).hexdigest() != result['sha256']:
                raise StorageError('invalid_pdf')
            pages = await file_io(validate_pdf, content)
            return {'state': 'ready', 'size': len(content), 'sha256': result['sha256'], 'pages': pages,
                    'renderer': str(result.get('renderer', 'unknown'))[:100], 'content': content}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {'state': 'failed', 'code': 'invalid_pdf'}

    async def import_result(self, session, row, kind, result):
        if result is None:
            raise BlockingIOError()
        if result['state'] != 'ready':
            return result
        content = result['content']
        handle = self.store.files.lock(row['storage_id'])
        try:
            await file_io(handle.unlink, kind + '.pdf.part')
            await file_io(handle.unlink, kind + '.pdf')
            await file_io(handle.write, kind + '.pdf.part', content)
            await file_io(handle.publish, kind + '.pdf.part', kind + '.pdf')
        finally:
            handle.close()
        await session.execute(update(files).where(files.c.storage_id == row['storage_id']).values(
            reserved_bytes=files.c.reserved_bytes + len(content)))
        return {key: value for key, value in result.items() if key != 'content'}

    async def cleanup_orphans(self, known):
        for identifier in os.listdir(self.exchange.fd):
            if identifier in known or identifier == '.renderer.lock':
                continue
            handle = None
            try:
                info = os.stat(identifier, dir_fd=self.exchange.fd, follow_symlinks=False)
                if time.time() - info.st_mtime < PDF_TIMEOUT_SECONDS + 60:
                    continue
                handle = self.exchange.lock(identifier)
                await file_io(handle.remove)
            except BlockingIOError:
                await file_io(self.cancel_exchange, identifier)
            except (OSError, ValueError):
                continue
            finally:
                if handle is not None:
                    handle.close()