from sqlalchemy import (
    BigInteger, CheckConstraint, Column, ForeignKey, Index, MetaData,
    String, Table, Text, TIMESTAMP, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB


metadata = MetaData()
MIGRATION_VERSION = '20261126_report_storage_v1'
DOCUMENT_VERSION = '20261202_report_documents_v1'
OUTPUT_NAME_VERSION = '20261203_report_output_names_v1'
PDF_VERSION = '20261203_report_pdf_v1'
STORAGE_LOCK = 61126007

report_files = Table(
    'report_files', metadata,
    Column('storage_id', String(36), primary_key=True),
    Column('owner_type', String(16), nullable=False),
    Column('owner_id', Text, nullable=False),
    Column('original_filename', Text),
    Column('display_name', Text),
    Column('output_filename', Text),
    Column('pdf_exports', JSONB, nullable=False, server_default='{}'),
    Column('state', String(32), nullable=False),
    Column('source_size', BigInteger, nullable=False),
    Column('source_sha256', String(64), nullable=False),
    Column('reserved_bytes', BigInteger, nullable=False),
    Column('artifact_size', BigInteger),
    Column('artifact_sha256', String(64)),
    Column('template_version', String(32)),
    Column('contract_version', BigInteger, nullable=False, server_default='1'),
    Column('parse_revision', String(36)),
    Column('missing_items', JSONB),
    Column('worker_token', String(36)),
    Column('worker_expires_at', TIMESTAMP(timezone=True)),
    Column('cancel_requested_at', TIMESTAMP(timezone=True)),
    Column('confirmation_expires_at', TIMESTAMP(timezone=True)),
    Column('confirmation_accepted_at', TIMESTAMP(timezone=True)),
    Column('published_at', TIMESTAMP(timezone=True)),
    Column('expires_at', TIMESTAMP(timezone=True)),
    Column('created_at', TIMESTAMP(timezone=True), nullable=False, server_default=func.now()),
    Column('queued_at', TIMESTAMP(timezone=True), nullable=False, server_default=func.now()),
    Column('updated_at', TIMESTAMP(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("owner_type IN ('admin','user','customer')", name='ck_report_files_owner_type'),
    CheckConstraint('length(owner_id) > 0', name='ck_report_files_owner_id'),
    CheckConstraint("state IN ('queued','processing','awaiting_confirmation','publishing',"
                    "'ready','failed','cancelled','expired','missing')", name='ck_report_files_state'),
    CheckConstraint('source_size >= 0 AND reserved_bytes >= 0 AND '
                    '(artifact_size IS NULL OR artifact_size >= 0)', name='ck_report_files_sizes'),
    Index('ix_report_files_owner', 'owner_type', 'owner_id'),
    Index('ix_report_files_state_expiry', 'state', 'expires_at'),
)

report_download_leases = Table(
    'report_download_leases', metadata,
    Column('lease_id', String(36), primary_key=True),
    Column('storage_id', String(36), ForeignKey('report_files.storage_id', ondelete='CASCADE'), nullable=False),
    Column('started_at', TIMESTAMP(timezone=True), nullable=False),
    Column('expires_at', TIMESTAMP(timezone=True), nullable=False),
    Column('heartbeat_at', TIMESTAMP(timezone=True), nullable=False),
    Index('ix_report_download_leases_storage', 'storage_id'),
)

schema_versions = Table(
    'report_storage_schema_versions', metadata,
    Column('version', Text, primary_key=True),
    Column('applied_at', TIMESTAMP(timezone=True), nullable=False, server_default=func.now()),
)


async def migrate_report_storage(conn):
    await conn.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': STORAGE_LOCK})
    await conn.run_sync(metadata.create_all)
    await conn.execute(text(
        'INSERT INTO report_storage_schema_versions(version) VALUES (:version) ON CONFLICT DO NOTHING'
    ), {'version': MIGRATION_VERSION})


async def migrate_report_documents(connection):
    from backend.repository.report_runtime_schema import RUNTIME_VERSION
    from backend.repository.report_operations_schema import OPERATIONS_VERSION

    await connection.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': STORAGE_LOCK})
    versions = set((await connection.execute(text('SELECT version FROM report_storage_schema_versions'))).scalars())
    previous = {MIGRATION_VERSION, RUNTIME_VERSION, OPERATIONS_VERSION}
    if versions not in (previous, previous | {DOCUMENT_VERSION}, previous | {DOCUMENT_VERSION, OUTPUT_NAME_VERSION},
                        previous | {DOCUMENT_VERSION, OUTPUT_NAME_VERSION, PDF_VERSION}):
        raise ValueError('report_schema_requires_explicit_migration')
    settings = (await connection.execute(text('SELECT id, concurrency, schema_version FROM report_runtime_settings'))).mappings().all()
    if len(settings) != 1 or settings[0]['id'] != 1 or settings[0]['concurrency'] not in (1, 2) or settings[0]['schema_version'] not in (OPERATIONS_VERSION, DOCUMENT_VERSION):
        raise ValueError('runtime_configuration_mismatch')
    if OUTPUT_NAME_VERSION not in versions and await connection.scalar(text(
            "SELECT count(*) FROM report_files WHERE state IN ('processing','publishing')")):
        raise ValueError('runtime_busy')
    await connection.execute(text('ALTER TABLE report_files ADD COLUMN IF NOT EXISTS original_filename TEXT, '
                                  'ADD COLUMN IF NOT EXISTS display_name TEXT'))
    await connection.execute(text('UPDATE report_runtime_settings SET schema_version=:version WHERE id=1'),
                             {'version': DOCUMENT_VERSION})
    await connection.execute(text('INSERT INTO report_storage_schema_versions(version) VALUES (:version) ON CONFLICT DO NOTHING'),
                             {'version': DOCUMENT_VERSION})
    await connection.execute(text('ALTER TABLE report_files ADD COLUMN IF NOT EXISTS output_filename TEXT'))
    await connection.execute(text('INSERT INTO report_storage_schema_versions(version) VALUES (:version) ON CONFLICT DO NOTHING'),
                             {'version': OUTPUT_NAME_VERSION})


async def migrate_report_pdf(connection):
    from backend.repository.report_runtime_schema import RUNTIME_VERSION
    from backend.repository.report_operations_schema import OPERATIONS_VERSION

    await connection.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': STORAGE_LOCK})
    previous = {MIGRATION_VERSION, RUNTIME_VERSION, OPERATIONS_VERSION, DOCUMENT_VERSION, OUTPUT_NAME_VERSION}
    versions = set((await connection.execute(text('SELECT version FROM report_storage_schema_versions'))).scalars())
    if versions not in (previous, previous | {PDF_VERSION}):
        raise ValueError('report_schema_requires_explicit_migration')
    if PDF_VERSION not in versions and await connection.scalar(text(
            "SELECT count(*) FROM report_files WHERE state IN ('processing','publishing')")):
        raise ValueError('runtime_busy')
    await connection.execute(text("ALTER TABLE report_files ADD COLUMN IF NOT EXISTS pdf_exports JSONB NOT NULL DEFAULT '{}'::jsonb"))
    await connection.execute(text('INSERT INTO report_storage_schema_versions(version) VALUES (:version) ON CONFLICT DO NOTHING'),
                             {'version': PDF_VERSION})