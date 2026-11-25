from dataclasses import dataclass, field
from typing import Mapping


CONTRACT_VERSION = 1
OUTPUT_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
ALLOWED_USER_TYPES = frozenset({"admin", "user", "customer"})
FIGURE_ORDER = (7, 8, 9, 1, 2, 3, 4, 5, 6, 10, 11, 12)


@dataclass(frozen=True)
class Limits:
    upload_bytes: int = 20 * 1024**2
    zip_total_bytes: int = 200 * 1024**2
    zip_entry_bytes: int = 50 * 1024**2
    zip_entries: int = 2000
    zip_ratio: int = 200
    xml_depth: int = 128
    image_pixels: int = 20_000_000
    figure_total_pixels: int = 100_000_000
    mail_rows: int = 200
    cell_characters: int = 2000
    document_characters: int = 1_000_000
    running_jobs: int = 1
    owner_pending_jobs: int = 2
    wall_seconds: int = 120
    cpu_seconds: int = 60
    memory_bytes: int = 1024**3
    storage_bytes: int = 2 * 1024**3
    owner_storage_bytes: int = 200 * 1024**2
    artifact_seconds: int = 24 * 3600
    confirmation_seconds: int = 24 * 3600
    download_seconds: int = 30 * 60
    download_idle_seconds: int = 60
    cleanup_interval_seconds: int = 300


DEFAULT_LIMITS = Limits()


@dataclass(frozen=True)
class Owner:
    user_type: str
    acct_uuid: str


@dataclass(frozen=True)
class Upload:
    upload_id: str
    owner: Owner
    source_sha256: str
    size_bytes: int
    contract_version: int = CONTRACT_VERSION


@dataclass(frozen=True)
class Artifact:
    artifact_id: str
    owner: Owner
    template_version: str
    sha256: str
    size_bytes: int
    published_at: str
    expires_at: str
    contract_version: int = CONTRACT_VERSION


@dataclass(frozen=True)
class ContractError:
    code: str
    message_key: str
    target: str | None = None
    contract_version: int = CONTRACT_VERSION


def owner_from_authenticated_user(user: Mapping[str, object]) -> Owner:
    user_type = user.get("user_type")
    acct_uuid = user.get("acct_uuid")
    if user_type not in ALLOWED_USER_TYPES:
        raise PermissionError("report_presentation_forbidden")
    if not isinstance(acct_uuid, str) or not acct_uuid.strip():
        raise PermissionError("report_presentation_forbidden")
    return Owner(user_type=str(user_type), acct_uuid=acct_uuid)


def require_owner(user: Mapping[str, object], owner: Owner) -> None:
    if owner_from_authenticated_user(user) != owner:
        raise PermissionError("report_presentation_forbidden")


@dataclass(frozen=True)
class MissingItem:
    target: str
    reason: str


@dataclass(frozen=True)
class SourceValue:
    text: str | None


@dataclass(frozen=True)
class SourceRate:
    percentage: SourceValue
    numerator: SourceValue
    denominator: SourceValue


@dataclass(frozen=True)
class SourceFigure:
    content: bytes
    format: str
    width: int
    height: int
    sha256: str
    source_part: str
    relationship_id: str


@dataclass(frozen=True)
class ParsedReport:
    source_sha256: str
    parse_revision: str
    values: Mapping[str, SourceValue]
    missing_items: tuple[MissingItem, ...]
    contract_version: int = CONTRACT_VERSION
    mail_rows: tuple[tuple[SourceValue, ...], ...] = ()
    source_locations: Mapping[str, str] = field(default_factory=dict)
    people_rates: Mapping[str, SourceRate] = field(default_factory=dict)
    message_rates: Mapping[str, SourceRate] = field(default_factory=dict)
    figures: Mapping[int, SourceFigure] = field(default_factory=dict)


@dataclass(frozen=True)
class MissingConfirmation:
    source_sha256: str
    parse_revision: str
    missing_items: tuple[MissingItem, ...]
    accepted: bool


def require_confirmation(
    report: ParsedReport, confirmation: MissingConfirmation | None
) -> None:
    if report.contract_version != CONTRACT_VERSION:
        raise ValueError("unsupported_contract")
    if not report.missing_items:
        return
    if (
        confirmation is None
        or not confirmation.accepted
        or confirmation.source_sha256 != report.source_sha256
        or confirmation.parse_revision != report.parse_revision
        or confirmation.missing_items != report.missing_items
    ):
        raise ValueError("missing_confirmation_required")


def queue_position(
    job_id: str, runnable_waiting_ids: tuple[str, ...]
) -> int | None:
    if len(set(runnable_waiting_ids)) != len(runnable_waiting_ids):
        raise ValueError("duplicate_queue_entry")
    try:
        return runnable_waiting_ids.index(job_id) + 1
    except ValueError:
        return None