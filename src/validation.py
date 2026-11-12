"""Assess saved monthly AEMO responses and publish typed, traceable versions.

Raw responses are read only. Expected source problems produce monthly reports;
discovery, output persistence and unexpected failures propagate. A current.json
reference publishes a complete Parquet/provenance pair, independently of report
finalization. Importing this module performs no validation or logging setup.
"""

from collections import Counter
import csv
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
import io
import json
import logging
import math
import os
from pathlib import Path
import re
from typing import Literal
from uuid import uuid4

import pandas as pd

from src.ingestion import validate_ingestion_inputs
from src.utils.file_utils import write_bytes_atomic, write_json_atomic


logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
RULES_VERSION = "1"
MARKET_TIME = timezone(timedelta(hours=10))
COLUMN_MAPPING = {
    "REGION": "region",
    "SETTLEMENTDATE": "settlement_date",
    "TOTALDEMAND": "total_demand",
    "RRP": "rrp",
    "PERIODTYPE": "period_type",
}
_TIMESTAMP_PATTERN = re.compile(r"[0-9]{4}/[0-9]{2}/[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}")
_NUMBER_PATTERN = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_DOMAIN_CHECKS = ("identity", "timestamps", "duplicate_keys", "numeric_values", "coverage", "normalization")
ReportStatus = Literal["unavailable", "skipped", "prepared", "published"]


@dataclass(frozen=True, kw_only=True)
class SavedPayload:
    """Identify one saved source; paths are resolved and receipt time is UTC."""

    month: str
    region: str
    run_id: str
    request_id: str
    url: str
    manifest_path: Path
    payload_path: Path
    retrieved_at: datetime
    byte_count: int


@dataclass(frozen=True, kw_only=True)
class ValidationFinding:
    """Describe a stable finding code, actionable message and its consequence.

    Counts describe all affected observations; details may contain at most five
    diagnostic examples. Complete missing-interval lists belong to coverage.
    """

    code: str
    message: str
    blocks_publication: bool
    affected_count: int | None = None
    details: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, kw_only=True)
class CoverageSummary:
    """Measure source membership before adding synthetic rows to the grid."""

    grid_start: datetime
    grid_end: datetime
    full_month_assessment: bool
    observed_min: datetime
    observed_max: datetime
    retrieval_lag_seconds: float
    observed_row_count: int
    unique_interval_count: int
    expected_interval_count: int
    missing_intervals: tuple[datetime, ...]
    out_of_range_count: int
    source_null_rrp_intervals: tuple[datetime, ...]
    source_null_total_demand_intervals: tuple[datetime, ...]


@dataclass(frozen=True, kw_only=True)
class DatasetVersion:
    """Identify a complete candidate pair; its existence does not publish it."""

    validation_id: str
    month: str
    region: str
    source: SavedPayload
    created_at: datetime
    directory: Path
    report_path: Path
    rules_version: str = RULES_VERSION

    @property
    def dataset_path(self) -> Path:
        """Return this version's immutable Parquet destination."""
        return self.directory / "dataset.parquet"

    @property
    def provenance_path(self) -> Path:
        """Return the provenance destination paired with the Parquet file."""
        return self.directory / "provenance.json"


@dataclass(kw_only=True)
class MonthValidationReport:
    """Track one month's assessment and guarded publication transitions.

    Methods change memory only. None is an unfinished internal status, never a
    persisted report. prepared is intermediate; other statuses are terminal for
    this assessment. The caller persists transitions at the required boundaries.
    """

    validation_id: str
    month: str
    region: str
    validated_at: datetime
    source: SavedPayload | None = None
    selection_candidates: tuple[SavedPayload, ...] = ()
    findings: list[ValidationFinding] = field(default_factory=list)
    coverage: CoverageSummary | None = None
    checks_performed: list[str] = field(default_factory=list)
    checks_skipped: dict[str, str] = field(default_factory=dict)
    previous_version: DatasetVersion | None = None
    output_version: DatasetVersion | None = None
    rules_version: str = RULES_VERSION
    status: ReportStatus | None = field(default=None, init=False)
    finished_at: datetime | None = field(default=None, init=False)

    def finish_unpublished(
        self, status: Literal["unavailable", "skipped"], *, finished_at: datetime
    ) -> None:
        """Finish without publishing; reject repeated or inconsistent transitions."""
        if self.status is not None or status not in {"unavailable", "skipped"}:
            raise ValueError("Only an unfinished report can become unavailable/skipped.")
        if status == "unavailable" and (self.source is not None or self.selection_candidates):
            raise ValueError("An unavailable month cannot have an eligible source.")
        if not any(item.blocks_publication for item in self.findings):
            raise ValueError("An unpublished outcome requires an explanatory blocking finding.")
        _require_utc(finished_at, "finished_at")
        self.status = status
        self.finished_at = finished_at

    def mark_prepared(self, version: DatasetVersion) -> None:
        """Attach a completed candidate; do not claim the reference has switched."""
        if self.status is not None or self.source is None:
            raise ValueError("Only an unfinished report with a source can be prepared.")
        if any(item.blocks_publication for item in self.findings):
            raise ValueError("Blocking findings prevent preparation.")
        if (
            (version.validation_id, version.month, version.region)
            != (self.validation_id, self.month, self.region)
            or version.source != self.source
            or version.rules_version != self.rules_version
        ):
            raise ValueError("The candidate must match this assessment and source.")
        self.output_version = version
        self.status = "prepared"

    def mark_published(self, *, finished_at: datetime) -> None:
        """Finalize after reference publication; reject other state transitions."""
        if self.status != "prepared" or self.output_version is None:
            raise ValueError("Only a prepared report can become published.")
        _require_utc(finished_at, "finished_at")
        self.status = "published"
        self.finished_at = finished_at


def _require_utc(value: datetime, name: str) -> None:
    """Require an aware UTC lifecycle timestamp without coercing caller input."""
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise ValueError(f"{name} must be a timezone-aware UTC datetime.")


def _text(value: object, context: str) -> str:
    """Require a nonblank metadata string with field context."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{context} must be a nonblank string.")
    return value


def _identifier(value: object, context: str) -> str:
    """Require a single safe filename component for an artifact identifier."""
    text = _text(value, context)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", text):
        raise ValueError(f"{context} must be a filename-safe identifier.")
    return text


def _mapping(value: object, context: str) -> dict[str, object]:
    """Require a JSON object rather than an array or scalar."""
    if not isinstance(value, dict):
        raise ValueError(f"{context} must be a JSON object.")
    return value


def _parse_utc(value: object, context: str) -> datetime:
    """Read an aware ISO timestamp and normalize its instant to UTC."""
    parsed = datetime.fromisoformat(_text(value, context))
    if parsed.utcoffset() is None:
        raise ValueError(f"{context} must include a timezone offset.")
    return parsed.astimezone(UTC)


def _load_json(path: Path) -> dict[str, object]:
    """Read metadata, preserving access/decoding/parsing errors with path context."""
    try:
        return _mapping(json.loads(path.read_text(encoding="utf-8")), str(path))
    except (OSError, UnicodeError, ValueError) as error:
        error.add_note(f"While reading metadata {path}.")
        raise


def _directory_argument(value: str | Path, name: str) -> Path:
    """Check a caller-selected directory without creating filesystem artifacts."""
    if not isinstance(value, (str, Path)):
        raise TypeError(f"{name} must be a string or Path.")
    if isinstance(value, str) and not value.strip():
        raise ValueError(f"{name} must not be blank.")
    return Path(value).resolve()


def discover_saved_payloads(raw_data_directory: Path) -> list[SavedPayload]:
    """Read immediate run manifests once and return interpretable saved records.

    Support ingestion schema 1, including partial/in-progress runs. Missing or
    unreadable payload files remain candidates; they must not cause fallback.
    Propagate discovery and invalid-metadata failures with manifest context.
    """
    candidates: list[SavedPayload] = []
    run_ids: set[str] = set()
    for run_directory in sorted(raw_data_directory.iterdir()):
        if not run_directory.is_dir():
            continue
        manifest_path = run_directory / "manifest.json"
        if not manifest_path.exists():
            continue  # An interrupted setup may have no manifest or saved records.
        try:
            manifest = _load_json(manifest_path)
            if type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1:
                raise ValueError("Only ingestion manifest schema_version 1 is supported.")
            run_id = _identifier(manifest.get("run_id"), "run_id")
            if run_id in run_ids:
                raise ValueError(f"Duplicate ingestion run identity {run_id!r}.")
            run_ids.add(run_id)
            region = manifest.get("region")
            months = manifest.get("requested_months")
            validate_ingestion_inputs(months, region)
            if manifest.get("status") not in {"in_progress", "succeeded", "partial", "failed"}:
                raise ValueError("Unrecognized ingestion run status.")
            requests = manifest.get("requests")
            if not isinstance(requests, list):
                raise ValueError("requests must be a list.")
            seen_ids: set[str] = set()
            seen_months: set[str] = set()
            for item in requests:
                record = _mapping(item, "request")
                request_id = _identifier(record.get("request_id"), "request_id")
                month = record.get("month")
                validate_ingestion_inputs([month], region)
                if month not in months or record.get("region") != region:
                    raise ValueError("Request month/region contradicts its run inputs.")
                if request_id in seen_ids or month in seen_months:
                    raise ValueError("Duplicate request identity or monthly attempt in a run.")
                seen_ids.add(request_id)
                seen_months.add(month)
                status = record.get("status")
                if status not in {"in_progress", "saved", "failed"}:
                    raise ValueError("Unrecognized request status.")
                if status != "saved":
                    continue
                if type(record.get("http_status")) is not int or record["http_status"] != 200:
                    raise ValueError("A saved request must record HTTP 200.")
                byte_count = record.get("byte_count")
                if type(byte_count) is not int or byte_count < 0:
                    raise ValueError("A saved request requires a nonnegative byte_count.")
                relative_path = Path(_text(record.get("payload_path"), "payload_path"))
                payload_path = (run_directory / relative_path).resolve()
                if relative_path.is_absolute() or not payload_path.is_relative_to(run_directory.resolve()):
                    raise ValueError("payload_path must remain within its ingestion run.")
                candidates.append(SavedPayload(
                    month=month, region=region, run_id=run_id, request_id=request_id,
                    url=_text(record.get("url"), "url"),
                    manifest_path=manifest_path.resolve(), payload_path=payload_path,
                    retrieved_at=_parse_utc(record.get("response_received_at"), "response_received_at"),
                    byte_count=byte_count,
                ))
        except (OSError, UnicodeError, TypeError, ValueError) as error:
            error.add_note(f"While discovering saved requests in {manifest_path}.")
            raise
    return candidates


def select_latest_payload(
    candidates: list[SavedPayload], month: str, region: str
) -> tuple[SavedPayload | None, tuple[SavedPayload, ...]]:
    """Return a unique latest source, or tied candidates; neither means unavailable.

    Compare receipt instants only. Never use filenames or IDs to break a tie.
    Do not inspect payload files or mutate the candidate collection.
    """
    matching = [item for item in candidates if (item.month, item.region) == (month, region)]
    if not matching:
        return None, ()
    latest = max(item.retrieved_at for item in matching)
    winners = tuple(item for item in matching if item.retrieved_at == latest)
    return (winners[0], ()) if len(winners) == 1 else (None, winners)


def _path_reference(path: Path, output_directory: Path) -> str:
    """Express paths relative to the output root, or absolute across Windows drives."""
    try:
        return Path(os.path.relpath(path.resolve(), output_directory.resolve())).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def _resolve_reference(value: object, output_directory: Path, context: str) -> Path:
    """Resolve a persisted reference using the same output-root base as writing."""
    path = Path(_text(value, context))
    return (path if path.is_absolute() else output_directory / path).resolve()


def _source_to_dict(source: SavedPayload, output_directory: Path) -> dict[str, object]:
    """Convert source identity explicitly without reopening the raw payload."""
    return {
        "month": source.month, "region": source.region,
        "run_id": source.run_id, "request_id": source.request_id, "url": source.url,
        "manifest_path": _path_reference(source.manifest_path, output_directory),
        "payload_path": _path_reference(source.payload_path, output_directory),
        "retrieved_at": source.retrieved_at.isoformat(), "byte_count": source.byte_count,
    }


def _version_to_dict(version: DatasetVersion, output_directory: Path) -> dict[str, object]:
    """Embed producing provenance rather than only a link to an old version."""
    return {
        "validation_id": version.validation_id, "month": version.month, "region": version.region,
        "created_at": version.created_at.isoformat(), "rules_version": version.rules_version,
        "source": _source_to_dict(version.source, output_directory),
        "directory": _path_reference(version.directory, output_directory),
        "dataset_path": _path_reference(version.dataset_path, output_directory),
        "provenance_path": _path_reference(version.provenance_path, output_directory),
        "report_path": _path_reference(version.report_path, output_directory),
    }


def read_current_version(
    output_directory: Path, month: str, region: str
) -> DatasetVersion | None:
    """Resolve the current pair without creating a partition or reading its data.

    Missing current.json means no publication, even if candidates exist. Broken
    references, unsupported provenance or mismatched identity are fatal. Raw
    sources and historical reports need not be reopened to recover provenance.
    """
    partition = output_directory / "datasets" / f"{month}-{region}"
    current_path = partition / "current.json"
    if not current_path.exists():
        return None
    try:
        validation_id = _identifier(_load_json(current_path).get("version"), "current.version")
        directory = (partition / "versions" / validation_id).resolve()
        provenance_path = directory / "provenance.json"
        data = _load_json(provenance_path)
        if type(data.get("schema_version")) is not int or data["schema_version"] != SCHEMA_VERSION:
            raise ValueError("Unsupported provenance schema_version.")
        if (data.get("validation_id"), data.get("month"), data.get("region")) != (validation_id, month, region):
            raise ValueError("Current reference and producing provenance disagree.")
        if (data.get("market_timezone"), data.get("interval_minutes"), data.get("interval_label")) != ("UTC+10", 5, "end"):
            raise ValueError("Current provenance has incompatible interval semantics.")
        source_data = _mapping(data.get("source"), "provenance.source")
        if (source_data.get("month"), source_data.get("region")) != (month, region):
            raise ValueError("Provenance source contradicts its partition.")
        byte_count = source_data.get("byte_count")
        if type(byte_count) is not int or byte_count < 0:
            raise ValueError("Invalid source byte_count in provenance.")
        source = SavedPayload(
            month=month, region=region,
            run_id=_identifier(source_data.get("run_id"), "source.run_id"),
            request_id=_identifier(source_data.get("request_id"), "source.request_id"),
            url=_text(source_data.get("url"), "source.url"),
            manifest_path=_resolve_reference(source_data.get("manifest_path"), output_directory, "source.manifest_path"),
            payload_path=_resolve_reference(source_data.get("payload_path"), output_directory, "source.payload_path"),
            retrieved_at=_parse_utc(source_data.get("retrieved_at"), "source.retrieved_at"),
            byte_count=byte_count,
        )
        version = DatasetVersion(
            validation_id=validation_id, month=month, region=region, source=source,
            created_at=_parse_utc(data.get("created_at"), "created_at"),
            rules_version=_text(data.get("rules_version"), "rules_version"), directory=directory,
            report_path=(output_directory / "reports" / validation_id / f"{month}-{region}.json").resolve(),
        )
        for key, expected in (
            ("directory", directory), ("dataset_path", version.dataset_path),
            ("provenance_path", version.provenance_path), ("report_path", version.report_path),
        ):
            if _resolve_reference(data.get(key), output_directory, key) != expected:
                raise ValueError(f"Provenance {key} disagrees with the current version layout.")
        if not version.dataset_path.is_file():
            raise ValueError("The currently referenced Parquet dataset is missing.")
        return version
    except (OSError, UnicodeError, TypeError, ValueError) as error:
        error.add_note(f"While resolving current output {current_path}.")
        raise


def read_month_payload(path: Path) -> pd.DataFrame:
    """Parse UTF-8 CSV as literal strings, retaining blank and named null tokens.

    Accept a UTF-8 BOM and ignore physically empty lines. Reject unequal record
    widths/invalid quoting; duplicate or unexpected headers remain visible for
    schema checking. Propagate access, decoding and csv.Error failures.
    """
    text = path.read_bytes().decode("utf-8-sig")
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    records = (row for row in reader if row)
    header = next(records, None)
    if header is None:
        return pd.DataFrame()
    rows: list[list[str]] = []
    for row in records:
        if len(row) != len(header):
            raise csv.Error(f"CSV record ending on line {reader.line_num} has {len(row)} fields; expected {len(header)}.")
        rows.append(row)
    return pd.DataFrame(rows, columns=header, dtype=str)


def _add_finding(
    report: MonthValidationReport, code: str, message: str, *,
    blocking: bool, count: int | None = None, details: dict[str, object] | None = None,
) -> None:
    """Append a structured finding without logging or persisting it."""
    report.findings.append(ValidationFinding(
        code=code, message=message, blocks_publication=blocking,
        affected_count=count, details={} if details is None else details,
    ))


def _examples(values: list[str], indexes: list[int]) -> list[dict[str, object]]:
    """Return up to five logical data-row examples, not physical CSV line claims."""
    return [{"data_row": index + 1, "value": values[index]} for index in indexes[:5]]


def _month_bounds(month: str) -> tuple[datetime, datetime | None]:
    """Return calendar boundaries; year 9999 December has no representable end."""
    year, number = map(int, month.split("-"))
    start = datetime(year, number, 1, tzinfo=MARKET_TIME)
    if (year, number) == (9999, 12):
        return start, None
    end = datetime(year + (number == 12), number % 12 + 1, 1, tzinfo=MARKET_TIME)
    return start, end


def build_expected_grid(
    month: str, *, retrieved_at: datetime, observed_max: datetime
) -> tuple[pd.DatetimeIndex, bool]:
    """Build interval endings using receipt context, never today's validation date.

    The caller has checked observed timestamps and nonempty source content.
    Completed snapshots use next-month midnight; ongoing snapshots stop at the
    latest observation. Microsecond resolution supports the calendar input range.
    """
    start, month_end = _month_bounds(month)
    complete = month_end is not None and retrieved_at.astimezone(MARKET_TIME) >= month_end
    end = month_end if complete else observed_max
    return pd.date_range(start + timedelta(minutes=5), end, freq="5min", unit="us"), complete


def assess_coverage(
    timestamps: list[datetime], grid: pd.DatetimeIndex, *, full_month: bool,
    source: SavedPayload, null_rrp: list[bool], null_demand: list[bool],
) -> CoverageSummary:
    """Count original membership and null fields without deduplication or filling."""
    observed = pd.DatetimeIndex(timestamps).as_unit("us")
    unique = observed.unique()
    missing = grid.difference(unique)
    observed_min, observed_max = min(timestamps), max(timestamps)
    return CoverageSummary(
        grid_start=grid[0].to_pydatetime(), grid_end=grid[-1].to_pydatetime(),
        full_month_assessment=full_month, observed_min=observed_min, observed_max=observed_max,
        retrieval_lag_seconds=(source.retrieved_at - observed_max).total_seconds(),
        observed_row_count=len(timestamps), unique_interval_count=len(unique.intersection(grid)),
        expected_interval_count=len(grid),
        missing_intervals=tuple(item.to_pydatetime() for item in missing),
        out_of_range_count=len(unique.difference(grid)),
        source_null_rrp_intervals=tuple(stamp for stamp, blank in zip(timestamps, null_rrp) if blank),
        source_null_total_demand_intervals=tuple(stamp for stamp, blank in zip(timestamps, null_demand) if blank),
    )


def normalize_to_grid(
    timestamps: list[datetime], demand: list[float], prices: list[float],
    grid: pd.DatetimeIndex, *, region: str,
) -> pd.DataFrame:
    """Align already-checked observations; only missing grid rows are manufactured."""
    table = pd.DataFrame({
        "settlement_date": pd.DatetimeIndex(timestamps).as_unit("us"),
        "total_demand": pd.Series(demand, dtype="float64"),
        "rrp": pd.Series(prices, dtype="float64"),
    }).set_index("settlement_date").reindex(grid)
    table.index.name = "settlement_date"
    table["region"] = region
    table["period_type"] = "TRADE"
    return table.reset_index().loc[:, list(COLUMN_MAPPING.values())]


def prepare_month(
    source: SavedPayload, *, validation_id: str, validated_at: datetime
) -> tuple[pd.DataFrame | None, MonthValidationReport]:
    """Assess one selected payload without writing reports or dataset artifacts.

    Return a skipped report and no table for expected source problems. Otherwise
    return a candidate table and unfinished report. Independent checks run where
    prerequisites permit; unexpected errors are not converted to data findings.
    """
    report = MonthValidationReport(
        validation_id=validation_id, month=source.month, region=source.region,
        validated_at=validated_at, source=source,
    )

    # 1. Read literal fields, so parser defaults cannot hide invalid null tokens.
    report.checks_performed.append("source_read")
    try:
        raw = read_month_payload(source.payload_path)
    except (OSError, UnicodeError, csv.Error) as error:
        _add_finding(report, "payload_read_error", "Cannot read this payload as CSV; inspect the selected raw response or retrieve it again.",
                     blocking=True, details={"error_type": type(error).__name__, "error": str(error)})
        report.checks_skipped = {name: "Source CSV could not be read." for name in ("columns", *_DOMAIN_CHECKS)}
        report.finish_unpublished("skipped", finished_at=datetime.now(UTC))
        return None, report

    # 2. Schema/empty failures prevent interpreting column-level observations.
    report.checks_performed.append("columns")
    if len(raw.columns) != len(COLUMN_MAPPING) or set(raw.columns) != set(COLUMN_MAPPING):
        _add_finding(report, "columns_invalid", "Expected each of the five source columns exactly once; inspect the CSV header.",
                     blocking=True, details={"observed": list(raw.columns), "expected": list(COLUMN_MAPPING)})
    if raw.empty:
        _add_finding(report, "empty_payload", "No source observations are present; inspect the response or retrieve the month again.", blocking=True, count=0)
    if report.findings:
        report.checks_skipped = {name: "The CSV schema or source population is unavailable." for name in _DOMAIN_CHECKS}
        report.finish_unpublished("skipped", finished_at=datetime.now(UTC))
        return None, report

    # 3. Identity, timestamp and numeric checks are independent after schema passes.
    report.checks_performed.append("identity")
    identity_valid = True
    for column, expected, code in (
        ("REGION", source.region, "region_invalid"), ("PERIODTYPE", "TRADE", "period_type_invalid"),
    ):
        values = raw[column].tolist()
        bad = [index for index, value in enumerate(values) if value != expected]
        if bad:
            identity_valid = False
            _add_finding(report, code, f"Observed {column} must equal {expected!r}; inspect the selected population instead of filtering it silently.",
                         blocking=True, count=len(bad), details={"examples": _examples(values, bad)})

    report.checks_performed.append("timestamps")
    timestamp_values = raw["SETTLEMENTDATE"].tolist()
    parsed: list[datetime | None] = []
    malformed: list[int] = []
    for index, value in enumerate(timestamp_values):
        try:
            if not _TIMESTAMP_PATTERN.fullmatch(value):
                raise ValueError("Expected YYYY/MM/DD HH:MM:SS.")
            parsed.append(datetime.strptime(value, "%Y/%m/%d %H:%M:%S").replace(tzinfo=MARKET_TIME))
        except ValueError:
            parsed.append(None)
            malformed.append(index)
    start, end = _month_bounds(source.month)
    timestamp_issues = (
        ("timestamp_invalid", malformed, "Parse settlement labels using YYYY/MM/DD HH:MM:SS."),
        ("timestamp_off_grid", [i for i, stamp in enumerate(parsed) if stamp is not None and (stamp.minute % 5 or stamp.second)], "Settlement labels must lie on the five-minute interval-ending clock."),
        ("timestamp_out_of_range", [i for i, stamp in enumerate(parsed) if stamp is not None and (stamp <= start or (end is not None and stamp > end))], "Settlement labels must belong to the requested interval-ending month."),
        ("timestamp_future", [i for i, stamp in enumerate(parsed) if stamp is not None and stamp > source.retrieved_at], "An observed TRADE interval cannot end after response retrieval; inspect the source clock or metadata."),
    )
    for code, indexes, message in timestamp_issues:
        if indexes:
            _add_finding(report, code, message, blocking=True, count=len(indexes), details={"examples": _examples(timestamp_values, indexes)})
    timestamps_valid = not any(indexes for _, indexes, _ in timestamp_issues)
    timestamps = [stamp for stamp in parsed if stamp is not None]

    if identity_valid and timestamps_valid:
        report.checks_performed.append("duplicate_keys")
        duplicates = {stamp: count for stamp, count in Counter(timestamps).items() if count > 1}
        if duplicates:
            _add_finding(report, "duplicate_key", "Repeated observation keys are not repaired, even when values match; inspect the selected source.",
                         blocking=True, count=sum(count - 1 for count in duplicates.values()),
                         details={"examples": [{"settlement_date": stamp.isoformat(), "occurrences": count} for stamp, count in list(duplicates.items())[:5]]})
    else:
        report.checks_skipped["duplicate_keys"] = "Identity and timestamps must first define the intended keys."

    report.checks_performed.append("numeric_values")
    numbers: dict[str, list[float]] = {}
    blanks: dict[str, list[bool]] = {}
    for column in ("TOTALDEMAND", "RRP"):
        values = raw[column].tolist()
        converted: list[float] = []
        blank_mask: list[bool] = []
        bad = []
        for index, value in enumerate(values):
            text = value.strip()
            blank_mask.append(not text)
            if not text:
                converted.append(float("nan"))
                continue
            numeric = float(text) if _NUMBER_PATTERN.fullmatch(text) else float("nan")
            converted.append(numeric)
            if not math.isfinite(numeric):
                bad.append(index)
        numbers[column], blanks[column] = converted, blank_mask
        if bad:
            _add_finding(report, "numeric_invalid", f"Nonblank {column} fields must represent finite numbers; do not treat malformed text as missing.",
                         blocking=True, count=len(bad), details={"column": column, "examples": _examples(values, bad)})
        if any(blank_mask):
            _add_finding(report, "null_rrp" if column == "RRP" else "null_total_demand", f"Blank {column} fields remain null; downstream analysis must choose its own eligibility rules.",
                         blocking=False, count=sum(blank_mask))

    # 4. Coverage does not depend on numeric completeness, and never hides duplicates.
    grid: pd.DatetimeIndex | None = None
    if identity_valid and timestamps_valid:
        report.checks_performed.append("coverage")
        grid, full_month = build_expected_grid(source.month, retrieved_at=source.retrieved_at, observed_max=max(timestamps))
        report.coverage = assess_coverage(timestamps, grid, full_month=full_month, source=source,
                                          null_rrp=blanks["RRP"], null_demand=blanks["TOTALDEMAND"])
        if report.coverage.missing_intervals:
            _add_finding(report, "missing_intervals", "Expected observations are absent from this snapshot; they become null grid rows without filling from older sources.",
                         blocking=False, count=len(report.coverage.missing_intervals))
    else:
        report.checks_skipped["coverage"] = "Invalid identity/timestamps prevent a reliable expected-series assessment."

    # 5. Publishable candidates contain only typed, sorted grid observations.
    if any(item.blocks_publication for item in report.findings):
        report.checks_skipped["normalization"] = "Blocking source findings prevent constructing a publishable table."
        report.finish_unpublished("skipped", finished_at=datetime.now(UTC))
        return None, report
    if grid is None:
        raise RuntimeError("Publishable assessment unexpectedly lacks its coverage grid.")
    table = normalize_to_grid(timestamps, numbers["TOTALDEMAND"], numbers["RRP"], grid, region=source.region)
    report.checks_performed.append("normalization")
    return table, report


def report_to_dict(report: MonthValidationReport, output_directory: Path) -> dict[str, object]:
    """Return explicit schema-1 JSON-compatible records without mutating the report.

    Relative artifact references use output_directory, including source paths.
    None denotes unavailable metadata; coverage is never fabricated for skipped
    checks. Refuse an unfinished internal report rather than persisting it.
    """
    if report.status is None:
        raise ValueError("An unfinished report cannot be persisted.")
    coverage: dict[str, object] | None = None
    if report.coverage is not None:
        item = report.coverage
        coverage = {
            "grid_start": item.grid_start.isoformat(), "grid_end": item.grid_end.isoformat(),
            "full_month_assessment": item.full_month_assessment,
            "observed_min": item.observed_min.isoformat(), "observed_max": item.observed_max.isoformat(),
            "retrieval_lag_seconds": item.retrieval_lag_seconds,
            "observed_row_count": item.observed_row_count, "unique_interval_count": item.unique_interval_count,
            "expected_interval_count": item.expected_interval_count,
            "missing_interval_count": len(item.missing_intervals),
            "missing_intervals": [stamp.isoformat() for stamp in item.missing_intervals],
            "out_of_range_count": item.out_of_range_count,
            "source_null_rrp_count": len(item.source_null_rrp_intervals),
            "source_null_rrp_intervals": [stamp.isoformat() for stamp in item.source_null_rrp_intervals],
            "source_null_total_demand_count": len(item.source_null_total_demand_intervals),
            "source_null_total_demand_intervals": [stamp.isoformat() for stamp in item.source_null_total_demand_intervals],
        }
    return {
        "schema_version": SCHEMA_VERSION, "validation_id": report.validation_id,
        "month": report.month, "region": report.region,
        "validated_at": report.validated_at.isoformat(),
        "finished_at": report.finished_at.isoformat() if report.finished_at is not None else None,
        "rules_version": report.rules_version, "status": report.status,
        "source": _source_to_dict(report.source, output_directory) if report.source is not None else None,
        "selection_candidates": [_source_to_dict(item, output_directory) for item in report.selection_candidates],
        "findings": [{"code": item.code, "message": item.message,
                      "blocks_publication": item.blocks_publication, "affected_count": item.affected_count,
                      "details": dict(item.details)} for item in report.findings],
        "coverage": coverage, "checks_performed": list(report.checks_performed),
        "checks_skipped": dict(report.checks_skipped),
        "previous_version": _version_to_dict(report.previous_version, output_directory) if report.previous_version is not None else None,
        "output_version": _version_to_dict(report.output_version, output_directory) if report.output_version is not None else None,
    }


def persist_validation_report(report: MonthValidationReport, output_directory: Path) -> Path:
    """Atomically write this invocation/month's report without creating partitions.

    The invocation report directory must already exist. Persistence failures
    propagate; do not try another report write to hide the original failure.
    """
    path = output_directory / "reports" / report.validation_id / f"{report.month}-{report.region}.json"
    write_json_atomic(path, report_to_dict(report, output_directory))
    return path


def stage_output_version(
    table: pd.DataFrame, report: MonthValidationReport, output_directory: Path
) -> DatasetVersion:
    """Create a complete new candidate pair, without switching current.json.

    Serialize Parquet to bytes using PyArrow/Snappy and omit the DataFrame index.
    Reuse atomic writers. Exclusively create the version directory; never reuse
    an existing generation. Leave partial candidates after a fatal failure.
    """
    if report.status is not None or report.source is None or any(item.blocks_publication for item in report.findings):
        raise ValueError("Only an unfinished, publishable assessment can stage a version.")
    version = DatasetVersion(
        validation_id=report.validation_id, month=report.month, region=report.region,
        source=report.source, created_at=datetime.now(UTC), rules_version=report.rules_version,
        directory=output_directory / "datasets" / f"{report.month}-{report.region}" / "versions" / report.validation_id,
        report_path=output_directory / "reports" / report.validation_id / f"{report.month}-{report.region}.json",
    )
    # 1. Candidate directory existence is not publication; reject generation reuse.
    version.directory.parent.mkdir(parents=True, exist_ok=True)
    version.directory.mkdir()

    # 2. Finish serialization before publishing each file; no direct destination writes.
    payload = table.to_parquet(path=None, engine="pyarrow", compression="snappy", index=False)
    write_bytes_atomic(version.dataset_path, payload)
    provenance = {
        "schema_version": SCHEMA_VERSION, **_version_to_dict(version, output_directory),
        "market_timezone": "UTC+10", "interval_minutes": 5, "interval_label": "end",
    }
    write_json_atomic(version.provenance_path, provenance)
    return version


def publish_current_version(version: DatasetVersion) -> None:
    """Atomically select a completed candidate; this does not finalize its report.

    The caller has persisted the prepared report. Propagate publication errors;
    do not change old versions or attempt a multi-file rollback.
    """
    if not version.dataset_path.is_file() or not version.provenance_path.is_file():
        raise ValueError("A current reference requires both complete version artifacts.")
    write_json_atomic(version.directory.parent.parent / "current.json", {"version": version.validation_id})


def validate_months(
    months: list[str], region: str, raw_data_directory: str | Path,
    output_directory: str | Path,
) -> list[MonthValidationReport]:
    """Assess saved monthly responses and publish permitted versions and reports.

    Validate inputs before artifacts; preserve requested order and raw contents.
    Return one finalized unavailable/skipped/published report per requested month
    on normal completion. Expected monthly source failures continue after their
    reports persist. Setup/discovery/output/programming failures propagate without
    rollback or recovery. No configuration, HTTP or logging setup is performed.
    """
    # 1. Validate domain/path inputs before creating any invocation artifacts.
    validate_ingestion_inputs(months, region)
    raw_directory = _directory_argument(raw_data_directory, "raw_data_directory")
    output_root = _directory_argument(output_directory, "output_directory")
    validation_id = uuid4().hex
    logger.info("Starting validation invocation validation_id=%s region=%s months=%s", validation_id, region, months)

    # 2. Reports exist independently; discovery must remain complete and reliable.
    report_directory = output_root / "reports" / validation_id
    report_directory.parent.mkdir(parents=True, exist_ok=True)
    report_directory.mkdir()
    candidates = discover_saved_payloads(raw_directory)
    reports: list[MonthValidationReport] = []

    for month in months:
        # 3. Inspect retained output without creating a dataset partition.
        previous = read_current_version(output_root, month, region)
        source, tied = select_latest_payload(candidates, month, region)
        validated_at = datetime.now(UTC)
        if source is None:
            report = MonthValidationReport(
                validation_id=validation_id, month=month, region=region,
                validated_at=validated_at, selection_candidates=tied, previous_version=previous,
            )
            _add_finding(report, "source_ambiguous" if tied else "source_unavailable",
                         "Latest receipt timestamps tie; inspect the candidate provenance." if tied else "No saved request is available; ingest this month before validation.",
                         blocking=True, count=len(tied))
            report.checks_skipped = {name: "No uniquely selected source is available." for name in ("source_read", "columns", *_DOMAIN_CHECKS)}
            report.finish_unpublished("skipped" if tied else "unavailable", finished_at=datetime.now(UTC))
        else:
            # 4. Expected source problems return findings, not broad caught exceptions.
            table, report = prepare_month(source, validation_id=validation_id, validated_at=validated_at)
            report.previous_version = previous
            if table is not None:
                # 5. Stage the pair, then persist prepared BEFORE reference publication.
                version = stage_output_version(table, report, output_root)
                report.mark_prepared(version)
                persist_validation_report(report, output_root)

                # 6. Publication is the pointer switch. Later report failure cannot undo it.
                publish_current_version(version)
                report.mark_published(finished_at=datetime.now(UTC))

        # 7. Every normal month outcome must persist before the next month begins.
        persist_validation_report(report, output_root)
        reports.append(report)
        log = logger.info if report.status == "published" else logger.warning
        log("Validation month=%s region=%s status=%s findings=%s", month, region, report.status, len(report.findings))

    # 8. Return domain outcomes unchanged; generic execution logging interprets exceptions.
    logger.info("Completed validation months=%s published=%s skipped=%s unavailable=%s", len(reports),
                sum(item.status == "published" for item in reports),
                sum(item.status == "skipped" for item in reports),
                sum(item.status == "unavailable" for item in reports))
    return reports
