from sqlalchemy import CheckConstraint, Column, Integer, MetaData, String, Table, TIMESTAMP, func, text


metadata = MetaData()
OPERATIONS_VERSION = '20261202_report_operations_v1'
report_operations = Table(
    'report_operations', metadata,
    Column('id', Integer, primary_key=True),
    Column('mode', String(16), nullable=False, server_default='active'),
    Column('updated_at', TIMESTAMP(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint('id = 1', name='ck_report_operations_singleton'),
    CheckConstraint("mode IN ('active', 'drain', 'readonly')", name='ck_report_operations_mode'),
)


async def migrate_report_operations(connection):
    from backend.repository.report_runtime_schema import RUNTIME_VERSION
    from backend.repository.report_storage_schema import DOCUMENT_VERSION

    await connection.execute(text('SELECT pg_advisory_xact_lock(61126007)'))
    version = await connection.scalar(text('SELECT version FROM report_storage_schema_versions WHERE version=:version'),
                                      {'version': RUNTIME_VERSION})
    if version is None:
        raise ValueError('report_runtime_schema_missing')
    settings = (await connection.execute(text('SELECT id, concurrency, schema_version FROM report_runtime_settings'))).mappings().all()
    if len(settings) > 1 or any(row['id'] != 1 or row['concurrency'] not in (1, 2)
                              or row['schema_version'] not in (RUNTIME_VERSION, OPERATIONS_VERSION, DOCUMENT_VERSION) for row in settings):
        raise ValueError('runtime_configuration_mismatch')
    await connection.run_sync(metadata.create_all)
    await connection.execute(text("INSERT INTO report_operations(id, mode) VALUES (1, 'active') ON CONFLICT DO NOTHING"))
    if not settings:
        await connection.execute(text('INSERT INTO report_runtime_settings(id, concurrency, schema_version) VALUES (1, 1, :version)'),
                                 {'version': OPERATIONS_VERSION})
    await connection.execute(text('UPDATE report_runtime_settings SET schema_version=:new WHERE schema_version=:old'),
                             {'new': OPERATIONS_VERSION, 'old': RUNTIME_VERSION})
    await connection.execute(text('INSERT INTO report_storage_schema_versions(version) VALUES (:version) ON CONFLICT DO NOTHING'),
                             {'version': OPERATIONS_VERSION})