import base64
from contextlib import asynccontextmanager
import json
import os
import tempfile

from fastapi import FastAPI, HTTPException, Request, Response
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api.report_presentation_api import get_router
from backend.core.report_runtime_contract import ReportRuntimeConfig
from backend.repository.report_runtime_schema import migrate_report_runtime
from backend.repository.report_operations_schema import migrate_report_operations
from backend.repository.report_storage_schema import migrate_report_documents, migrate_report_pdf, migrate_report_storage
from backend.services.report_runtime import ReportRuntime
from backend.services.report_storage import ReportStorage
from backend.tests.test_report_docx_parser import synthetic_document, document_bytes
from backend.tests.test_report_docx_results import add_figures, add_statistics


USERS = {
    'customer-a': {'user_type': 'customer', 'acct_uuid': 'shared-parent', 'customer_uuid': 'customer-a'},
    'customer-b': {'user_type': 'customer', 'acct_uuid': 'shared-parent', 'customer_uuid': 'customer-b'},
    'internal': {'user_type': 'user', 'acct_uuid': 'internal', 'admin_role': False},
    'platform': {'user_type': 'platform_admin', 'acct_uuid': 'platform'},
}


def principal(request):
    try:
        token = request.headers['authorization'].removeprefix('Bearer ')
        username = json.loads(base64.urlsafe_b64decode(token.split('.')[1] + '==='))['username']
        return {**USERS[username], 'username': username, 'name': username, 'full_name': username, 'orgs': []}
    except (KeyError, ValueError, IndexError):
        raise HTTPException(401) from None


async def report_owner(request: Request):
    user = principal(request)
    if user['user_type'] == 'platform_admin':
        raise HTTPException(403)
    if user['user_type'] == 'customer':
        user['acct_uuid'] = user['customer_uuid']
    return user


@asynccontextmanager
async def lifespan(app):
    address = os.environ['DPT_STORAGE_TEST_DATABASE_URL']
    url = make_url(address)
    if url.database != 'dpt_storage_test' or url.host not in ('dpt009-postgres', 'dpt-documents-postgres', 'dpt-ui-postgres', 'dpt013-postgres'):
        raise RuntimeError('Refusing non-fixture database')
    engine = create_async_engine(address)
    with tempfile.TemporaryDirectory(prefix='dpt009-private-') as directory:
        async with engine.begin() as connection:
            await migrate_report_storage(connection)
            await migrate_report_runtime(connection)
            await migrate_report_operations(connection)
            await migrate_report_documents(connection)
            await migrate_report_pdf(connection)
        store = ReportStorage(async_sessionmaker(engine, expire_on_commit=False), directory)
        runtime = ReportRuntime(store, ReportRuntimeConfig(enabled=True, root=directory,
            pdf_enabled=os.environ.get('REPORT_PDF_ENABLED') == 'true',
            pdf_exchange_root=os.environ.get('REPORT_PDF_EXCHANGE_ROOT', '/var/lib/report-pdf-exchange')))
        await runtime.start()
        app.state.report_runtime = runtime
        try:
            yield
        finally:
            await runtime.stop()
            store.close()
            await engine.dispose()


app = FastAPI(lifespan=lifespan)
app.include_router(get_router(report_owner), prefix='/api')


@app.get('/api/auth/profile')
async def profile(request: Request):
    return {'user': principal(request)}


@app.get('/api/system/config')
async def configuration():
    return {'announcement': ''}


@app.get('/api/system/runtime-config')
async def runtime_configuration():
    return {'configured': {}, 'actual': {}, 'schedule': {}}


@app.get('/__fixtures__/{kind}.docx')
async def fixture(kind: str):
    if kind not in ('normal', 'missing'):
        raise HTTPException(404)
    document = synthetic_document()
    add_statistics(document)
    add_figures(document)
    if kind == 'missing':
        document.tables[0].cell(0, 0).paragraphs[0].text = ''
    return Response(document_bytes(document), media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document')


@app.get('/api/{path:path}')
async def empty_fixture(path: str):
    return []


@app.post('/api/get_sendtasks')
async def task_list_fixture():
    return {'status': 'success', 'data': []}