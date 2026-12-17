import logging
import os

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.core.report_runtime_contract import ReportRuntimeConfig, report_database_url


async def prepare_report_schema(connection, concurrency):
    from backend.repository.report_storage_schema import DOCUMENT_VERSION, OUTPUT_NAME_VERSION, PDF_VERSION, MIGRATION_VERSION, STORAGE_LOCK, migrate_report_documents, migrate_report_pdf, migrate_report_storage
    from backend.repository.report_runtime_schema import RUNTIME_VERSION, migrate_report_runtime
    from backend.repository.report_operations_schema import OPERATIONS_VERSION, migrate_report_operations

    await connection.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': STORAGE_LOCK})
    expected = {'report_files', 'report_download_leases', 'report_storage_schema_versions',
                'report_jobs', 'report_runtime_settings', 'report_operations'}
    existing = set((await connection.execute(text(
        "SELECT table_name FROM information_schema.tables WHERE table_schema=current_schema() "
        "AND left(table_name, 7)='report_'"
    ))).scalars())
    if not existing:
        await migrate_report_storage(connection)
        await migrate_report_runtime(connection)
        await migrate_report_operations(connection)
        await connection.execute(text('UPDATE report_runtime_settings SET concurrency=:concurrency WHERE id=1'),
                                 {'concurrency': concurrency})
    elif existing != expected:
        raise ValueError('report_schema_requires_explicit_migration')
    versions = set((await connection.execute(text('SELECT version FROM report_storage_schema_versions'))).scalars())
    if versions not in ({MIGRATION_VERSION, RUNTIME_VERSION, OPERATIONS_VERSION},
                        {MIGRATION_VERSION, RUNTIME_VERSION, OPERATIONS_VERSION, DOCUMENT_VERSION},
                        {MIGRATION_VERSION, RUNTIME_VERSION, OPERATIONS_VERSION, DOCUMENT_VERSION, OUTPUT_NAME_VERSION},
                        {MIGRATION_VERSION, RUNTIME_VERSION, OPERATIONS_VERSION, DOCUMENT_VERSION, OUTPUT_NAME_VERSION, PDF_VERSION}):
        raise ValueError('report_schema_requires_explicit_migration')
    await migrate_report_documents(connection)
    await migrate_report_pdf(connection)


async def start_report_runtime(app):
    app.state.report_runtime = None
    engine = None
    store = None
    runtime = None
    try:
        config = ReportRuntimeConfig.from_environment(os.environ)
        if not config.enabled:
            return None
        from backend.core.report_presentation_template import load_template
        from backend.services.report_runtime import ReportRuntime
        from backend.services.report_storage import ReportStorage
        address = report_database_url(os.environ)
        load_template()
        store = ReportStorage(None, config.root)
        engine = create_async_engine(address, pool_pre_ping=True, pool_size=4, max_overflow=2,
                                     connect_args={'server_settings': {'lock_timeout': '5000', 'statement_timeout': '10000'}})
        if config.auto_setup:
            async with engine.begin() as connection:
                await prepare_report_schema(connection, config.concurrency)
        async with engine.connect() as connection:
            from backend.repository.report_storage_schema import PDF_VERSION
            exists = await connection.scalar(text('SELECT version FROM report_storage_schema_versions WHERE version=:version'),
                                              {'version': PDF_VERSION})
            if exists is None:
                raise ValueError('report_schema_missing')
        store.sessions = async_sessionmaker(engine, expire_on_commit=False)
        runtime = ReportRuntime(store, config)
        await runtime.start()
        runtime.engine = engine
        app.state.report_runtime = runtime
        return runtime
    except Exception:
        if runtime is not None:
            await runtime.stop()
        if store is not None:
            store.close()
        if engine is not None:
            await engine.dispose()
        logging.getLogger(__name__).warning('Report conversion disabled: configuration, schema or storage unavailable')
        return None


async def stop_report_runtime(app):
    runtime = getattr(app.state, 'report_runtime', None)
    app.state.report_runtime = None
    if runtime is not None:
        try:
            await runtime.stop()
        except Exception:
            logging.getLogger(__name__).warning('Report worker shutdown incomplete; reconciliation required')
        finally:
            runtime.store.close()
            await runtime.engine.dispose()