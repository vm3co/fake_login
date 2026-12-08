import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import os
import socket
from pathlib import Path
import tempfile
import time
from uuid import uuid4
from zipfile import ZipFile, ZIP_STORED

from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
import uvicorn
from uvicorn.protocols.http.h11_impl import H11Protocol

from backend.api.report_presentation_api import get_router
from backend.core.report_presentation_contract import DEFAULT_LIMITS
from backend.core.report_presentation_generator import GeneratedPresentation, generate_presentation
from backend.core.report_runtime_contract import ReportRuntimeConfig
from backend.repository.report_storage_schema import migrate_report_documents, migrate_report_pdf, migrate_report_storage
from backend.repository.report_runtime_schema import migrate_report_runtime
from backend.repository.report_operations_schema import migrate_report_operations
from backend.services.report_runtime import ReportRuntime
from backend.services.report_storage import ReportStorage
from backend.tests.test_report_presentation_generator import synthetic_report


async def main():
    address = os.environ['DPT_STORAGE_TEST_DATABASE_URL']
    url = make_url(address)
    if url.host != 'dpt011-postgres' or url.database != 'dpt_storage_test':
        raise RuntimeError('Refusing non-test database')
    schema = 'dpt_deadline_' + uuid4().hex
    engine = create_async_engine(address, connect_args={'server_settings': {'search_path': schema}})
    async with engine.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        await migrate_report_storage(connection)
        await migrate_report_runtime(connection)
        await migrate_report_operations(connection)
        await migrate_report_documents(connection)
        await migrate_report_pdf(connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    base = generate_presentation(synthetic_report())
    stream = BytesIO()
    with ZipFile(BytesIO(base.content)) as original, ZipFile(stream, 'w', ZIP_STORED) as archive:
        for entry in original.infolist():
            archive.writestr(entry, original.read(entry))
        archive.writestr('acceptance/padding.bin', b'x' * (96 * 1024**2))
    artifact = GeneratedPresentation(stream.getvalue(), (), base.template_version, False)
    with tempfile.TemporaryDirectory(prefix='dpt011-deadlines-') as directory:
        store = ReportStorage(sessions, directory)
        runtime = ReportRuntime(store, ReportRuntimeConfig())
        await runtime.queue.initialize()
        users = [{'user_type': 'user', 'acct_uuid': name} for name in ('idle', 'absolute')]
        jobs = []
        for user in users:
            job = await runtime.queue.submit(user, b'test source')
            _, worker, _ = await runtime.queue.claim_next()
            async with worker:
                await worker.publish(artifact)
            await runtime.queue.reconcile()
            jobs.append(job)
        async def authenticate(request):
            return users[0] if request.headers.get('authorization') == 'idle' else users[1]
        from fastapi import Request
        authenticate.__annotations__['request'] = Request
        app = FastAPI()
        app.state.report_runtime = runtime
        app.include_router(get_router(authenticate), prefix='/api')
        class SmallBufferProtocol(H11Protocol):
            def connection_made(self, transport):
                transport.set_write_buffer_limits(high=8192, low=4096)
                transport.get_extra_info('socket').setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8192)
                super().connection_made(transport)

        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=18092, access_log=False,
            log_level='critical', lifespan='off', http=SmallBufferProtocol, timeout_graceful_shutdown=2))
        serving = asyncio.create_task(server.serve())
        async def connect(job, owner):
            reader, writer = await asyncio.open_connection('127.0.0.1', 18092, limit=16384)
            writer.write(f'GET /api/report-presentations/{job}/download HTTP/1.1\r\nHost: test\r\nAuthorization: {owner}\r\nConnection: close\r\n\r\n'.encode())
            await writer.drain()
            header = await reader.readuntil(b'\r\n\r\n')
            assert header.startswith(b'HTTP/1.1 200')
            return reader, writer
        async def live(owner):
            async with sessions() as session:
                rows = (await session.execute(text('SELECT storage_id FROM report_files WHERE owner_id=:owner'), {'owner': owner})).scalars().all()
                leases = await session.scalar(text('SELECT count(*) FROM report_download_leases l JOIN report_files f USING(storage_id) WHERE f.owner_id=:owner'), {'owner': owner})
            return rows[0], leases
        writers = []
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    await asyncio.sleep(0.01)
            idle_reader, idle_writer = await connect(jobs[0], 'idle')
            absolute_reader, absolute_writer = await connect(jobs[1], 'absolute')
            writers.extend((idle_writer, absolute_writer))
            start = time.monotonic()
            idle_closed = None
            absolute_closed = None
            consumed = 0
            next_report = 0
            while time.monotonic() - start < DEFAULT_LIMITS.download_seconds + 15:
                elapsed = time.monotonic() - start
                consumed += len(await asyncio.wait_for(absolute_reader.read(131072), 10))
                for owner in ('idle', 'absolute'):
                    identifier, leases = await live(owner)
                    try:
                        handle = store.files.lock(identifier)
                    except BlockingIOError:
                        unlocked = False
                    else:
                        handle.close()
                        unlocked = True
                    if owner == 'idle' and unlocked and idle_closed is None:
                        idle_closed = elapsed
                        assert elapsed >= DEFAULT_LIMITS.download_idle_seconds - 2, elapsed
                    if owner == 'absolute' and unlocked and absolute_closed is None:
                        absolute_closed = elapsed
                        assert elapsed >= DEFAULT_LIMITS.download_seconds - 2, elapsed
                if elapsed >= next_report:
                    print(json.dumps({'elapsed_seconds': round(elapsed, 1), 'idle_closed_at': idle_closed,
                                      'absolute_closed_at': absolute_closed, 'consumed_bytes': consumed}), flush=True)
                    next_report += 60
                if absolute_closed is not None:
                    break
                await asyncio.sleep(5)
            assert idle_closed is not None and idle_closed <= 80, idle_closed
            assert absolute_closed is not None and absolute_closed <= DEFAULT_LIMITS.download_seconds + 15, absolute_closed
            for writer in (idle_writer, absolute_writer):
                writer.close()
                await writer.wait_closed()
            result = {'idle_seconds': idle_closed, 'absolute_seconds': absolute_closed,
                      'consumed_bytes': consumed, 'artifact_bytes': len(artifact.content),
                      'limits_unchanged': {'idle': DEFAULT_LIMITS.download_idle_seconds, 'absolute': DEFAULT_LIMITS.download_seconds}}
            Path('/results/deadlines.json').write_text(json.dumps(result, indent=2))
            print('PASS REAL SOCKET DEADLINES', json.dumps(result), flush=True)
        finally:
            for writer in writers:
                writer.transport.abort()
            server.should_exit = True
            await serving
            store.close()
    async with engine.begin() as connection:
        await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    await engine.dispose()


if __name__ == '__main__':
    asyncio.run(main())