from dataclasses import dataclass, replace
from pathlib import Path

from backend.core.report_presentation_contract import CONTRACT_VERSION, MissingConfirmation, MissingItem


@dataclass(frozen=True)
class ReportRuntimeConfig:
    enabled: bool = False
    concurrency: int = 1
    root: str = '/var/lib/report-presentations'

    @classmethod
    def from_environment(cls, environment):
        enabled = environment.get('REPORT_PRESENTATION_ENABLED', 'false').lower()
        if enabled not in ('true', 'false'):
            raise ValueError('invalid_report_configuration')
        try:
            concurrency = int(environment.get('REPORT_PRESENTATION_CONCURRENCY', '1'))
        except (TypeError, ValueError):
            raise ValueError('invalid_report_configuration') from None
        root = environment.get('REPORT_STORAGE_ROOT', '/var/lib/report-presentations')
        if not 1 <= concurrency <= 2 or not Path(root).is_absolute() or '..' in Path(root).parts:
            raise ValueError('invalid_report_configuration')
        return cls(enabled == 'true', concurrency, root)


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