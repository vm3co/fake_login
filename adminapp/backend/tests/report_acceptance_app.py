from contextlib import asynccontextmanager
import os
from pathlib import Path
import tempfile

from sqlalchemy.engine import make_url


address = os.environ.get('DPT_STORAGE_TEST_DATABASE_URL', '')
url = make_url(address)
if url.database != 'dpt_storage_test' or url.host != 'dpt010-postgres':
    raise RuntimeError('Refusing non-acceptance database')
os.environ.update(POSTGRES_HOST=url.host, POSTGRES_DB=url.database, POSTGRES_USER=url.username,
                  POSTGRES_PASSWORD=url.password, JWT_SECRET_KEY='isolated-report-acceptance-key',
                  ADMIN_EMAIL='admin@example.invalid', ADMIN_PASSWORD='synthetic-report-password',
                  PLATFORM_ADMIN_EMAIL='platform@example.invalid', PLATFORM_ADMIN_PASSWORD='synthetic-report-password')

from fastapi import FastAPI, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy import insert, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api import user_api
from backend.api.report_presentation_api import get_router
from backend.core.security import hash_password
from backend.core.report_runtime_contract import ReportRuntimeConfig
from backend.repository import db_controller
from backend.repository.models import Acct, User, CustomerAcct, SystemConfig, LoginLog
from backend.repository.report_runtime_schema import migrate_report_runtime
from backend.repository.report_operations_schema import migrate_report_operations
from backend.repository.report_storage_schema import migrate_report_documents, migrate_report_pdf, migrate_report_storage
from backend.services.db_user import DBUser
from backend.services.report_storage import ReportStorage
from backend.services.report_runtime import ReportRuntime


@asynccontextmanager
async def lifespan(app):
    engine = create_async_engine(address, pool_pre_ping=True, pool_size=4, max_overflow=2,
        connect_args={'server_settings': {'lock_timeout': '5000', 'statement_timeout': '10000'}})
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    db_controller.async_session = sessions
    async with engine.begin() as connection:
        for model in (Acct, User, CustomerAcct, SystemConfig, LoginLog):
            await connection.run_sync(model.__table__.create, checkfirst=True)
        await migrate_report_storage(connection)
        await migrate_report_runtime(connection)
        await migrate_report_operations(connection)
        await migrate_report_documents(connection)
        await migrate_report_pdf(connection)
    async with sessions.begin() as session:
        existing = await session.scalar(select(User.id).limit(1))
        if existing is None:
            password_hash = hash_password('synthetic-report-password')
            await session.execute(insert(Acct).values(acct_uuid='internal', acct_id='internal@example.invalid',
                acct_full_name='Synthetic Internal', acct_email='internal@example.invalid', is_active=True, admin_role=False, orgs=[]))
            await session.execute(insert(User).values(acct_uuid='internal', username='internal@example.invalid', password_hash=password_hash))
            for identifier in ('customer-a', 'customer-b'):
                await session.execute(insert(CustomerAcct).values(customer_uuid=identifier, customer_name=identifier,
                    customer_full_name=identifier, acct_uuid='shared-parent', password_hash=password_hash, is_active=True, sendtasks=[]))
    with tempfile.TemporaryDirectory(prefix='dpt010-private-') as directory:
        store = ReportStorage(sessions, directory)
        runtime = ReportRuntime(store, ReportRuntimeConfig(enabled=True, root=directory))
        await runtime.start()
        app.state.report_runtime = runtime
        app.state.acceptance_sessions = sessions
        try:
            yield
        finally:
            await app.state.report_runtime.stop()
            store.close()
            await engine.dispose()


app = FastAPI(lifespan=lifespan)
app.include_router(user_api.get_router(DBUser()), prefix='/api')
app.include_router(get_router(), prefix='/api')


@app.get('/__acceptance__/health')
async def health():
    return {'isolated': True}


@app.get('/__acceptance__/probe')
async def probe(user=Depends(user_api.get_current_user)):
    if user['user_type'] != 'platform_admin':
        raise HTTPException(403)
    async with app.state.acceptance_sessions() as session:
        await session.execute(text('SELECT 1'))
        leases = await session.scalar(text('SELECT count(*) FROM report_download_leases'))
    processes = []
    for entry in Path('/proc').iterdir():
        if entry.name.isdigit():
            try:
                values = entry.joinpath('status').read_text().splitlines()
                fields = dict(line.split(':', 1) for line in values if ':' in line)
                processes.append({'pid': int(entry.name), 'parent': int(fields['PPid']),
                                  'rss_kib': int(fields.get('VmRSS', '0 kB').split()[0])})
            except (OSError, ValueError, KeyError):
                pass
    return {'processes': processes, 'download_leases': leases,
            'storage_bytes': app.state.report_runtime.store.files.usage()}


@app.post('/__acceptance__/concurrency/{count}')
async def configure(count: int, user=Depends(user_api.get_current_user)):
    if user['user_type'] != 'platform_admin' or count not in (1, 2):
        raise HTTPException(403)
    old = app.state.report_runtime
    await old.stop()
    await old.queue.configure(count)
    app.state.report_runtime = ReportRuntime(old.store, ReportRuntimeConfig(enabled=True, concurrency=count, root=old.config.root))
    await app.state.report_runtime.start()
    return {'concurrency': count}


@app.get('/__fixtures__/{kind}.docx')
async def fixture(kind: str):
    if kind not in ('normal', 'long', 'missing', 'partial', 'rows200', 'public'):
        raise HTTPException(404)
    return FileResponse(Path('/fixtures') / f'{kind}.docx')


@app.get('/api/system/config')
async def configuration():
    return {'announcement': ''}


@app.get('/api/system/runtime-config')
async def runtime_configuration():
    return {'configured': {}, 'actual': {}, 'schedule': {}}


@app.get('/api/{path:path}')
async def empty_fixture(path: str):
    return []


@app.post('/api/get_sendtasks')
async def task_list():
    return {'status': 'success', 'data': []}