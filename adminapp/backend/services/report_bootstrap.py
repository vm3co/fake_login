import logging
import os

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.core.report_runtime_contract import ReportRuntimeConfig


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
        address = os.environ.get('REPORT_STORAGE_DATABASE_URL')
        if not address or not address.startswith('postgresql+asyncpg://'):
            raise ValueError('report_configuration_missing')
        load_template()
        engine = create_async_engine(address, pool_pre_ping=True, pool_size=4, max_overflow=2,
                                     connect_args={'server_settings': {'lock_timeout': '5000', 'statement_timeout': '10000'}})
        async with engine.connect() as connection:
            from backend.repository.report_runtime_schema import RUNTIME_VERSION
            exists = await connection.scalar(text('SELECT version FROM report_storage_schema_versions WHERE version=:version'),
                                              {'version': RUNTIME_VERSION})
            if exists is None:
                raise ValueError('report_schema_missing')
        store = ReportStorage(async_sessionmaker(engine, expire_on_commit=False), config.root)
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