from sqlalchemy import (
    BigInteger, CheckConstraint, Column, ForeignKey, Index, MetaData,
    String, Table, Text, TIMESTAMP, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB


metadata = MetaData()
MIGRATION_VERSION = '20261126_report_storage_v1'
STORAGE_LOCK = 61126007

report_files = Table(
    'report_files', metadata,
    Column('storage_id', String(36), primary_key=True),
    Column('owner_type', String(16), nullable=False),
    Column('owner_id', Text, nullable=False),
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