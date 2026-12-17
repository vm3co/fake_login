from dataclasses import replace
import asyncio
import os
import signal
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from backend.api.report_presentation_api import authenticated_report_owner
from backend.core.report_presentation_contract import ParsedReport, MissingItem
from backend.core.report_runtime_contract import ReportRuntimeConfig, bind_accepted_confirmation, report_database_url, report_filename, report_display_name
from backend.services.report_bootstrap import start_report_runtime
from backend.services.report_executor import ReportExecutor
from backend.services.report_private_files import StorageError
from backend.services.report_storage import file_io


class RuntimeContractTests(unittest.TestCase):
    def test_document_names_are_safe_and_display_names_validated(self):
        self.assertEqual(report_filename('C:\\uploads\\年度 報告.DOCX'), '年度 報告.docx')
        self.assertEqual(report_filename('../../name\r\nInjected.docx'), 'nameInjected.docx')
        self.assertEqual(report_filename('a:b?.docx'), 'a_b_.docx')
        self.assertEqual(report_display_name('  自訂工作名稱  '), '自訂工作名稱')
        for name in ('', '   ', 'x' * 201, 'a\nb', 'a\x00b'):
            with self.assertRaisesRegex(ValueError, 'invalid_report_name'):
                report_display_name(name)

    def test_linux_limits_memory_cpu_and_no_new_privileges_are_enforced(self):
        probe = '''
import ctypes, json, resource
from backend.scripts.report_convert_child import apply_limits
apply_limits()
try:
    bytearray(2 * 1024**3)
except MemoryError:
    memory_blocked = True
else:
    memory_blocked = False
print(json.dumps({'cpu': resource.getrlimit(resource.RLIMIT_CPU),
                  'memory': resource.getrlimit(resource.RLIMIT_AS),
                  'core': resource.getrlimit(resource.RLIMIT_CORE),
                  'privileges': ctypes.CDLL(None).prctl(39, 0, 0, 0, 0),
                  'memory_blocked': memory_blocked}), flush=True)
resource.setrlimit(resource.RLIMIT_CPU, (1, 1))
while True:
    pass
'''
        import json
        result = subprocess.run([sys.executable, '-c', probe], capture_output=True, timeout=10)
        values = json.loads(result.stdout)
        self.assertEqual(values['cpu'], [60, 60])
        self.assertEqual(values['memory'], [1024**3, 1024**3])
        self.assertEqual(values['core'], [0, 0])
        self.assertEqual(values['privileges'], 1)
        self.assertTrue(values['memory_blocked'])
        self.assertEqual(result.returncode, -signal.SIGKILL)

    def test_default_disabled_single_conversion(self):
        config = ReportRuntimeConfig.from_environment({})
        self.assertFalse(config.enabled)
        self.assertFalse(config.auto_setup)
        self.assertEqual(config.concurrency, 1)

    def test_auto_setup_database_defaults_and_encoded_credentials(self):
        with self.assertRaises(ValueError):
            report_database_url({})
        environment = {'REPORT_PRESENTATION_AUTO_SETUP': 'true'}
        self.assertEqual(report_database_url(environment).host, 'postgres-db')
        self.assertEqual(report_database_url(environment).database, 'mydatabase')
        environment.update(POSTGRES_USER='user@name', POSTGRES_PASSWORD='a@b:/?#%')
        url = report_database_url(environment)
        from sqlalchemy.engine import make_url
        self.assertEqual(make_url(url.render_as_string(hide_password=False)).password, 'a@b:/?#%')
        environment['REPORT_STORAGE_DATABASE_URL'] = 'postgresql+asyncpg://other:secret@isolated:5432/explicit'
        self.assertEqual(report_database_url(environment).database, 'explicit')
        environment['REPORT_STORAGE_DATABASE_URL'] = 'sqlite:///wrong'
        with self.assertRaises(ValueError):
            report_database_url(environment)
        self.assertTrue(ReportRuntimeConfig.from_environment({'REPORT_PRESENTATION_AUTO_SETUP': 'true'}).auto_setup)

    def test_configurable_two_and_invalid_values(self):
        config = ReportRuntimeConfig.from_environment({'REPORT_PRESENTATION_ENABLED': 'true',
                                                       'REPORT_PRESENTATION_CONCURRENCY': '2'})
        self.assertTrue(config.enabled)
        self.assertEqual(config.concurrency, 2)
        for environment in ({'REPORT_PRESENTATION_CONCURRENCY': '0'},
                            {'REPORT_PRESENTATION_CONCURRENCY': '3'},
                            {'REPORT_PRESENTATION_CONCURRENCY': 'invalid'},
                            {'REPORT_PRESENTATION_ENABLED': 'yes'},
                            {'REPORT_PRESENTATION_AUTO_SETUP': 'yes'},
                            {'REPORT_STORAGE_ROOT': '../outside'}):
            with self.subTest(environment=environment), self.assertRaises(ValueError):
                ReportRuntimeConfig.from_environment(environment)

    def test_only_matching_source_version_and_missing_list_can_bind(self):
        missing = (MissingItem('figures.7', 'not_found'),)
        report = ParsedReport('hash', 'new-revision', {}, missing)
        saved = {'source_sha256': 'hash', 'contract_version': 1, 'parse_revision': 'accepted-revision',
                 'confirmation_accepted_at': True,
                 'missing_items': [{'target': 'figures.7', 'reason': 'not_found'}]}
        bound, confirmation = bind_accepted_confirmation(report, saved)
        self.assertEqual(bound.parse_revision, 'accepted-revision')
        self.assertTrue(confirmation.accepted)
        for changed in (replace(report, source_sha256='different'),
                        replace(report, contract_version=2), replace(report, missing_items=())):
            self.assertIsNone(bind_accepted_confirmation(changed, saved)[1])
        self.assertIsNone(bind_accepted_confirmation(report, {**saved, 'confirmation_accepted_at': None})[1])


class RuntimeAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_customer_owner_is_unique_not_shared_parent_and_revoked_rejected(self):
        async def lookup(parent, username):
            self.assertEqual(parent, 'shared-parent')
            return [SimpleNamespace(customer_uuid=username + '-uuid', is_active=username != 'revoked')]
        first = await authenticated_report_owner({'user_type': 'customer', 'acct_uuid': 'shared-parent', 'username': 'first'}, lookup)
        second = await authenticated_report_owner({'user_type': 'customer', 'acct_uuid': 'shared-parent', 'username': 'second'}, lookup)
        self.assertNotEqual(first['acct_uuid'], second['acct_uuid'])
        for user in ({'user_type': 'customer', 'acct_uuid': 'shared-parent', 'username': 'revoked'},
                     {'user_type': 'platform_admin', 'acct_uuid': 'platform'},
                     {'user_type': 'unknown', 'acct_uuid': 'unknown'}, {}):
            with self.assertRaises(HTTPException) as caught:
                await authenticated_report_owner(user, lookup)
            self.assertEqual(caught.exception.status_code, 403)
        for kind in ('admin', 'user'):
            user = {'user_type': kind, 'acct_uuid': 'id', 'admin_role': False}
            self.assertEqual(await authenticated_report_owner(user, lookup), user)

    async def test_disabled_bootstrap_never_opens_database_or_storage(self):
        app = SimpleNamespace(state=SimpleNamespace())
        with patch.dict(os.environ, {'REPORT_PRESENTATION_ENABLED': 'false', 'REPORT_PRESENTATION_AUTO_SETUP': 'true'}, clear=True), \
                patch('backend.services.report_bootstrap.create_async_engine') as engine:
            self.assertIsNone(await start_report_runtime(app))
            engine.assert_not_called()
        with patch.dict(os.environ, {'REPORT_PRESENTATION_ENABLED': 'invalid'}, clear=True):
            self.assertIsNone(await start_report_runtime(app))

    async def test_file_io_cancellation_waits_before_releasing_caller(self):
        started = threading.Event()
        finish = threading.Event()
        def operation():
            started.set()
            finish.wait(5)
        task = asyncio.create_task(file_io(operation))
        await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        finish.set()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def run_executor(self, executor, cancelled):
        self.process = None
        create_process = asyncio.create_subprocess_exec
        async def spawn(*args, **kwargs):
            self.assertNotIn('REPORT_STORAGE_DATABASE_URL', kwargs['env'])
            self.assertTrue(kwargs['start_new_session'])
            self.assertTrue(kwargs['pass_fds'])
            self.process = await create_process(*args, **kwargs)
            return self.process
        with tempfile.TemporaryFile() as source_lock, patch('backend.services.report_executor.asyncio.create_subprocess_exec', spawn):
            return await executor.run(b'bad document', None, lock_fd=source_lock.fileno(), cancelled=cancelled)

    async def test_real_executor_timeout_kills_process_group(self):
        async def cancelled():
            return False
        with self.assertRaisesRegex(StorageError, 'conversion_timeout'):
            await self.run_executor(ReportExecutor(0.001), cancelled)
        self.assertIsNotNone(self.process.returncode)
        with self.assertRaises(ProcessLookupError):
            os.killpg(self.process.pid, 0)

    async def test_real_executor_cancellation_kills_process_group(self):
        async def cancelled():
            return True
        with self.assertRaisesRegex(StorageError, 'cancel_requested'):
            await self.run_executor(ReportExecutor(), cancelled)
        self.assertIsNotNone(self.process.returncode)
        with self.assertRaises(ProcessLookupError):
            os.killpg(self.process.pid, 0)

    async def test_executor_timeout_kills_spawned_descendant(self):
        create_process = asyncio.create_subprocess_exec
        with tempfile.TemporaryDirectory() as root:
            pid_file = os.path.join(root, 'descendant')
            probe = ('import os,signal; child=os.fork(); '
                     f'open({pid_file!r},"w").write(str(child)) if child else None; signal.pause()')
            async def spawn(*arguments, **keywords):
                return await create_process(sys.executable, '-c', probe, **keywords)
            async def cancelled():
                return False
            with tempfile.TemporaryFile() as source_lock, patch('backend.services.report_executor.asyncio.create_subprocess_exec', spawn):
                with self.assertRaisesRegex(StorageError, 'conversion_timeout'):
                    await ReportExecutor(1).run(b'x', None, lock_fd=source_lock.fileno(), cancelled=cancelled)
            with open(pid_file) as stream:
                child = int(stream.read())
            try:
                with open(f'/proc/{child}/stat') as stream:
                    self.assertEqual(stream.read().split()[2], 'Z')
            except FileNotFoundError:
                pass