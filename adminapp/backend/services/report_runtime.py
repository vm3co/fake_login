import asyncio
import base64
import logging
import time

from backend.core.report_presentation_contract import MissingItem
from backend.core.report_presentation_generator import GeneratedPresentation
from backend.services.report_executor import ReportExecutor
from backend.services.report_private_files import StorageError
from backend.services.report_queue import ReportQueue


SAFE_ERRORS = frozenset({
    'conversion_failed', 'conversion_timeout', 'resource_limit', 'cancel_requested',
    'unsupported_document', 'encrypted_document', 'corrupt_document', 'source_integrity',
    'text_overflow', 'layout_font_unavailable', 'template_unavailable', 'confirmation_changed',
    'storage_capacity', 'missing_confirmation_required', 'stale_worker', 'invalid_artifact',
})
logger = logging.getLogger(__name__)


class ReportRuntime:
    def __init__(self, store, config, executor=None):
        self.store = store
        self.config = config
        self.queue = ReportQueue(store, config.concurrency)
        self.executor = executor or ReportExecutor(store.limits.wall_seconds)
        self.tasks = set()
        self.loop_task = None
        self.stop_event = asyncio.Event()
        self.wake_event = asyncio.Event()
        self.pdf = None

    async def start(self):
        self.store.pdf_enabled = False
        await self.queue.initialize()
        await self.store.cleanup()
        await self.queue.reconcile()
        self.loop_task = asyncio.create_task(self._loop())
        if self.config.pdf_enabled:
            try:
                from backend.services.report_pdf import ReportPdfCoordinator
                self.pdf = ReportPdfCoordinator(self.store, self.config.pdf_exchange_root)
                await self.pdf.start()
                self.store.pdf_enabled = True
            except Exception:
                self.pdf = None
                logger.warning('Report PDF disabled: private exchange unavailable')

    def wake(self):
        self.wake_event.set()

    async def stop(self):
        self.stop_event.set()
        self.wake()
        if self.loop_task:
            await self.loop_task
        if self.pdf is not None:
            await self.pdf.stop()
            self.pdf = None
        for task in tuple(self.tasks):
            task.cancel()
        await asyncio.gather(*tuple(self.tasks), return_exceptions=True)

    async def _loop(self):
        last_cleanup = time.monotonic()
        while not self.stop_event.is_set():
            try:
                if time.monotonic() - last_cleanup >= self.store.limits.cleanup_interval_seconds:
                    result = await self.store.cleanup()
                    if result['warnings']:
                        logger.warning('Report storage reconciliation warning')
                    await self.queue.reconcile()
                    last_cleanup = time.monotonic()
                while len(self.tasks) < self.config.concurrency and not self.stop_event.is_set():
                    claimed = await self.queue.claim_next()
                    if claimed is None:
                        break
                    task = asyncio.create_task(self._run(*claimed))
                    self.tasks.add(task)
                    task.add_done_callback(self.tasks.discard)
                    task.add_done_callback(lambda _: self.wake())
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning('Report worker temporarily unavailable')
            try:
                await asyncio.wait_for(self.wake_event.wait(), 1)
            except asyncio.TimeoutError:
                pass
            self.wake_event.clear()

    async def _run(self, job_id, worker, saved):
        code = None
        try:
            async with worker:
                source = await worker.read_source()
                accepted = None
                if saved['confirmation_accepted_at'] is not None:
                    accepted = {key: saved[key] for key in ('source_sha256', 'parse_revision', 'missing_items', 'contract_version')}
                    accepted['confirmation_accepted_at'] = True
                last_heartbeat = time.monotonic()

                async def cancelled():
                    nonlocal last_heartbeat
                    async with self.store.transaction() as session:
                        row = await self.store.row(session, worker.identifier)
                        stopped = row['cancel_requested_at'] is not None or row['worker_token'] != worker.token
                    if not stopped and time.monotonic() - last_heartbeat > 15:
                        await worker.heartbeat()
                        last_heartbeat = time.monotonic()
                    return stopped

                async def stage(value):
                    await self.queue.stage(job_id, value)

                result = await self.executor.run(source, accepted, lock_fd=worker.handle.lock_fd,
                                                 cancelled=cancelled, stage=stage)
                if result['state'] == 'awaiting_confirmation':
                    await worker.wait_for_confirmation(result['revision'], tuple(MissingItem(**item) for item in result['missing_items']))
                elif result['state'] == 'failed':
                    raise StorageError(result.get('code', 'conversion_failed'))
                else:
                    await self.queue.stage(job_id, 'publishing')
                    generated = GeneratedPresentation(base64.b64decode(result['content'], validate=True),
                        tuple(MissingItem(**item) for item in result['warnings']), result['template_version'], False)
                    await worker.publish(generated)
        except asyncio.CancelledError:
            code = 'worker_interrupted'
        except Exception as error:
            code = str(error) if str(error) in SAFE_ERRORS else 'conversion_failed'
        finally:
            try:
                await self.queue.reconcile(job_id, code)
            except Exception:
                logger.warning('Report completion reconciliation required')