import argparse
import asyncio
import json
import os
import sys

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.repository.report_storage_schema import migrate_report_storage
from backend.repository.report_runtime_schema import migrate_report_runtime
from backend.services.report_storage import ReportStorage
from backend.services.report_queue import ReportQueue


async def run(arguments):
    address = os.environ.get('REPORT_STORAGE_DATABASE_URL')
    if not address or not arguments.apply:
        raise ValueError('Explicit database URL and --apply are required')
    url = make_url(address)
    if url.drivername != 'postgresql+asyncpg' or url.database != arguments.confirm_database:
        raise ValueError('Database confirmation mismatch')
    engine = create_async_engine(url, echo=False)
    try:
        if arguments.action in ('migrate', 'migrate-runtime'):
            async with engine.begin() as connection:
                if arguments.action == 'migrate':
                    await migrate_report_storage(connection)
                else:
                    await migrate_report_runtime(connection)
            print('Report storage schema ready')
        else:
            store = ReportStorage(async_sessionmaker(engine, expire_on_commit=False),
                                  os.environ.get('REPORT_STORAGE_ROOT', '/var/lib/report-presentations'))
            try:
                if arguments.action == 'configure-runtime':
                    await ReportQueue(store).configure(arguments.concurrency)
                    print('Report concurrency configured; restart report workers with matching configuration')
                else:
                    print(json.dumps(await store.cleanup()))
            finally:
                store.close()
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description='Explicit report storage migration or reconciliation; no application startup')
    parser.add_argument('action', choices=('migrate', 'migrate-runtime', 'configure-runtime', 'reconcile'))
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