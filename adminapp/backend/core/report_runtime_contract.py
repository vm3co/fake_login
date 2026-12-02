from dataclasses import dataclass, replace
from pathlib import Path

from sqlalchemy.engine import URL, make_url

from backend.core.report_presentation_contract import CONTRACT_VERSION, MissingConfirmation, MissingItem


@dataclass(frozen=True)
class ReportRuntimeConfig:
    enabled: bool = False
    concurrency: int = 1
    root: str = '/var/lib/report-presentations'
    auto_setup: bool = False

    @classmethod
    def from_environment(cls, environment):
        enabled = environment.get('REPORT_PRESENTATION_ENABLED', 'false').lower()
        auto_setup = environment.get('REPORT_PRESENTATION_AUTO_SETUP', 'false').lower()
        if enabled not in ('true', 'false') or auto_setup not in ('true', 'false'):
            raise ValueError('invalid_report_configuration')
        try:
            concurrency = int(environment.get('REPORT_PRESENTATION_CONCURRENCY', '1'))
        except (TypeError, ValueError):
            raise ValueError('invalid_report_configuration') from None
        root = environment.get('REPORT_STORAGE_ROOT', '/var/lib/report-presentations')
        if not 1 <= concurrency <= 2 or not Path(root).is_absolute() or '..' in Path(root).parts:
            raise ValueError('invalid_report_configuration')
        return cls(enabled == 'true', concurrency, root, auto_setup == 'true')


def report_database_url(environment):
    address = environment.get('REPORT_STORAGE_DATABASE_URL')
    if address:
        url = make_url(address)
    elif environment.get('REPORT_PRESENTATION_AUTO_SETUP', 'false').lower() == 'true':
        url = URL.create('postgresql+asyncpg',
                         username=environment.get('POSTGRES_USER', 'myuser'),
                         password=environment.get('POSTGRES_PASSWORD', 'mypassword'),
                         host=environment.get('POSTGRES_HOST', 'postgres-db'),
                         port=int(environment.get('POSTGRES_PORT', '5432')),
                         database=environment.get('POSTGRES_DB', 'mydatabase'))
    else:
        raise ValueError('report_configuration_missing')
    if url.drivername != 'postgresql+asyncpg' or not url.database:
        raise ValueError('report_configuration_missing')
    return url


def bind_accepted_confirmation(report, saved):
    if not saved or not saved.get('confirmation_accepted_at'):
        return report, None
    missing = tuple(MissingItem(**item) for item in (saved.get('missing_items') or ()))
    if (report.source_sha256 != saved.get('source_sha256')
            or report.contract_version != saved.get('contract_version')
            or report.contract_version != CONTRACT_VERSION
            or report.missing_items != missing):
        return report, None
    bound = replace(report, parse_revision=saved['parse_revision'])
    confirmation = MissingConfirmation(bound.source_sha256, bound.parse_revision, missing, True)
    return bound, confirmation