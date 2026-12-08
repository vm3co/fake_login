from sqlalchemy import (
    BigInteger, Column, ForeignKey, Identity, Index, Integer, MetaData,
    String, Table, Text, TIMESTAMP, func, text,
)

from backend.repository.report_storage_schema import report_files


metadata = MetaData()
RUNTIME_VERSION = '20261201_report_runtime_v1'
report_jobs = Table(
    'report_jobs', metadata,
    Column('job_id', String(36), primary_key=True),
    Column('storage_id', String(36), ForeignKey(report_files.c.storage_id), nullable=False, unique=True),
    Column('queue_sequence', BigInteger, Identity(), nullable=False, unique=True),
    Column('state', String(32), nullable=False, server_default='queued'),
    Column('stage', String(32), nullable=False, server_default='queued'),
    Column('error_code', String(64)),
    Column('claimed_by', String(36)),
    Column('created_at', TIMESTAMP(timezone=True), nullable=False, server_default=func.now()),
    Column('updated_at', TIMESTAMP(timezone=True), nullable=False, server_default=func.now()),
    Index('ix_report_jobs_fifo', 'state', 'queue_sequence'),
)
runtime_settings = Table(
    'report_runtime_settings', metadata,
    Column('id', Integer, primary_key=True),
    Column('concurrency', Integer, nullable=False),
    Column('schema_version', Text, nullable=False),
)


async def migrate_report_runtime(connection):
    await connection.execute(text('SELECT pg_advisory_xact_lock(61126007)'))
    await connection.run_sync(metadata.create_all)
    await connection.execute(text(
        'INSERT INTO report_storage_schema_versions(version) VALUES (:version) ON CONFLICT DO NOTHING'
    ), {'version': RUNTIME_VERSION})