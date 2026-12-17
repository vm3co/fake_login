import argparse
import asyncio
import json
import os
import sys

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.core.report_runtime_contract import report_database_url
from backend.repository.report_storage_schema import migrate_report_documents, migrate_report_pdf, migrate_report_storage
from backend.repository.report_runtime_schema import migrate_report_runtime
from backend.repository.report_operations_schema import migrate_report_operations
from backend.services.report_storage import ReportStorage
from backend.services.report_queue import ReportQueue


async def run(arguments):
    if arguments.action != 'status' and not arguments.apply:
        raise ValueError('Explicit database URL and --apply are required')
    url = report_database_url(os.environ)
    if url.drivername != 'postgresql+asyncpg' or url.database != arguments.confirm_database:
        raise ValueError('Database confirmation mismatch')
    engine = create_async_engine(url, echo=False)
    try:
        if arguments.action in ('migrate', 'migrate-runtime', 'migrate-operations', 'migrate-documents', 'migrate-pdf'):
            async with engine.begin() as connection:
                if arguments.action == 'migrate':
                    await migrate_report_storage(connection)
                elif arguments.action == 'migrate-runtime':
                    await migrate_report_runtime(connection)
                elif arguments.action == 'migrate-operations':
                    await migrate_report_operations(connection)
                elif arguments.action == 'migrate-documents':
                    await migrate_report_documents(connection)
                else:
                    await migrate_report_pdf(connection)
            print('Report storage schema ready')
        else:
            store = ReportStorage(async_sessionmaker(engine, expire_on_commit=False),
                                  os.environ.get('REPORT_STORAGE_ROOT', '/var/lib/report-presentations'))
            try:
                if arguments.action == 'configure-runtime':
                    await ReportQueue(store).configure(arguments.concurrency)
                    print('Report concurrency configured; restart report workers with matching configuration')
                elif arguments.action == 'set-mode':
                    if arguments.mode is None:
                        raise ValueError('Explicit mode required')
                    print(json.dumps({'mode': await ReportQueue(store).set_mode(arguments.mode)}))
                elif arguments.action == 'status':
                    print(json.dumps(await ReportQueue(store).operation_status()))
                else:
                    print(json.dumps(await store.cleanup()))
            finally:
                store.close()
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description='Explicit report storage migration or reconciliation; no application startup')
    parser.add_argument('action', choices=('migrate', 'migrate-runtime', 'migrate-operations', 'migrate-documents', 'migrate-pdf', 'configure-runtime', 'reconcile', 'set-mode', 'status'))
    parser.add_argument('--mode', choices=('active', 'drain', 'readonly'))
    parser.add_argument('--concurrency', type=int, choices=(1, 2), default=1)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--confirm-database', required=True)
    arguments = parser.parse_args()
    try:
        asyncio.run(run(arguments))
    except Exception:
        print('Report storage operation failed; check database, authorization and storage configuration', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())