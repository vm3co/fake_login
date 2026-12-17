import asyncio
import base64
import json
import os
import signal
import sys

from backend.core.report_presentation_contract import DEFAULT_LIMITS
from backend.services.report_private_files import StorageError


class ReportExecutor:
    def __init__(self, timeout=DEFAULT_LIMITS.wall_seconds):
        self.timeout = timeout

    async def run(self, source, accepted, *, lock_fd, cancelled, stage=None):
        environment = {key: value for key, value in os.environ.items()
                       if key in ('PATH', 'LANG', 'LC_ALL', 'PYTHONPATH', 'VIRTUAL_ENV')}
        environment['PYTHONDONTWRITEBYTECODE'] = '1'
        process = await asyncio.create_subprocess_exec(
            sys.executable, '-m', 'backend.scripts.report_convert_child',
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, env=environment,
            start_new_session=True, pass_fds=(lock_fd,),
        )

        async def communicate():
            payload = json.dumps({'source': base64.b64encode(source).decode('ascii'),
                                  'accepted': accepted}, ensure_ascii=True).encode()

            async def write():
                try:
                    process.stdin.write(payload)
                    await process.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    process.stdin.close()

            async def read():
                pending = bytearray()
                total = 0
                while chunk := await process.stdout.read(65536):
                    total += len(chunk)
                    if total > DEFAULT_LIMITS.owner_storage_bytes * 4 // 3 + 65536:
                        raise StorageError('resource_limit')
                    pending.extend(chunk)
                    while b'\n' in pending:
                        message, remainder = pending.split(b'\n', 1)
                        if len(message) > 1024:
                            raise StorageError('conversion_failed')
                        progress = json.loads(message)
                        if progress not in ({'stage': 'parsing'}, {'stage': 'generating'}):
                            raise StorageError('conversion_failed')
                        if stage is not None:
                            await stage(progress['stage'])
                        pending = remainder
                return bytes(pending)

            _, output = await asyncio.gather(write(), read())
            await process.wait()
            if process.returncode:
                raise StorageError('resource_limit' if process.returncode < 0 else 'conversion_failed')
            try:
                result = json.loads(output)
            except (ValueError, UnicodeError):
                raise StorageError('conversion_failed') from None
            if not isinstance(result, dict) or result.get('state') not in ('generated', 'awaiting_confirmation', 'failed'):
                raise StorageError('conversion_failed')
            return result

        async def monitor():
            while True:
                if await cancelled():
                    raise StorageError('cancel_requested')
                await asyncio.sleep(0.2)

        communication = asyncio.create_task(communicate())
        monitoring = asyncio.create_task(monitor())
        try:
            done, _ = await asyncio.wait((communication, monitoring), timeout=self.timeout,
                                          return_when=asyncio.FIRST_COMPLETED)
            if not done:
                raise StorageError('conversion_timeout')
            if monitoring in done:
                await monitoring
            return await communication
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
            for task in (communication, monitoring):
                if not task.done():
                    task.cancel()
            await asyncio.gather(communication, monitoring, return_exceptions=True)