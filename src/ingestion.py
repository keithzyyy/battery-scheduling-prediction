"""Retrieve monthly AEMO payloads and track ingestion state.

Ingestion preserves response bytes; CSV parsing and data validation belong to a
separate stage. Each run owns a new directory, raw payloads, and a manifest that
is replaced as requests finish. Configure logging in the calling script or
notebook, not in this module; importing it does not start ingestion.
"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
import logging
from pathlib import Path
import re
from typing import Literal
from uuid import uuid4

import requests

from src.utils.file_utils import write_bytes_atomic, write_json_atomic


logger = logging.getLogger(__name__)

SUPPORTED_REGIONS = frozenset({"NSW1", "QLD1", "SA1", "TAS1", "VIC1"})
MONTH_PATTERN = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
AEMO_MONTHLY_URL = (
    "https://www.aemo.com.au/aemo/data/nem/priceanddemand/"
    "PRICE_AND_DEMAND_{year:04d}{month:02d}_{region}.csv"
)

RequestStatus = Literal["in_progress", "saved", "failed"]
RunStatus = Literal["in_progress", "succeeded", "partial", "failed"]
FailureStage = Literal["download", "save"]


@dataclass(kw_only=True)
class RequestRecord:
    """Track one monthly attempt without retaining its response body.

    Required fields identify the request and its start time. Timestamps should
    be timezone-aware UTC values. ``payload_path`` is relative to the run
    directory. Methods update memory only; the orchestrator persists changes.
    ``saved`` means retrieval and file saving succeeded, not that the CSV passed
    validation. Finished records cannot transition to another outcome.
    """

    request_id: str
    month: str
    region: str
    url: str
    started_at: datetime

    status: RequestStatus = field(default="in_progress", init=False)
    response_received_at: datetime | None = field(default=None, init=False)
    finished_at: datetime | None = field(default=None, init=False)
    http_status: int | None = field(default=None, init=False)
    payload_path: str | None = field(default=None, init=False)
    byte_count: int | None = field(default=None, init=False)
    failure_stage: FailureStage | None = field(default=None, init=False)
    error_type: str | None = field(default=None, init=False)
    error_message: str | None = field(default=None, init=False)

    def _require_in_progress(self) -> None:
        """Raise ValueError if this request already has a final outcome."""
        if self.status != "in_progress":
            raise ValueError("This request already has a final outcome.")

    def record_response(self, *, http_status: int, received_at: datetime) -> None:
        """Record a fully received response, including unsuccessful HTTP status.

        Raise ValueError if the request is already finished. A missing response
        after a transport error leaves these fields unset.
        """
        self._require_in_progress()
        self.http_status = http_status
        self.response_received_at = received_at

    def mark_saved(
        self,
        *,
        payload_path: str,
        byte_count: int,
        finished_at: datetime,
    ) -> None:
        """Record a completed save after the writer returns successfully.

        Raise ValueError for a finished request, missing expected HTTP response,
        or negative byte count. This method does not check the filesystem.
        """
        self._require_in_progress()
        if self.http_status != 200 or self.response_received_at is None:
            raise ValueError("An expected complete response must be recorded.")
        if byte_count < 0:
            raise ValueError("Byte count cannot be negative.")

        self.payload_path = payload_path
        self.byte_count = byte_count
        self.finished_at = finished_at
        self.status = "saved"

    def mark_failed(
        self,
        *,
        stage: FailureStage,
        error: Exception,
        finished_at: datetime,
    ) -> None:
        """Record a download/save failure as JSON-compatible error details.

        Raise ValueError for a finished request or an unknown failure stage.
        Preserve any HTTP metadata already recorded for this attempt.
        """
        self._require_in_progress()
        if stage not in ("download", "save"):
            raise ValueError("Failure stage must be 'download' or 'save'.")

        self.failure_stage = stage
        self.error_type = type(error).__name__
        self.error_message = str(error)
        self.finished_at = finished_at
        self.status = "failed"


@dataclass(kw_only=True)
class RunManifest:
    """Own request records for one region and an ordered collection of months.

    Request records start empty and use one attempt per month, without retries.
    ``finish`` derives the run outcome from completed requests. All changes are
    in memory until ``persist_manifest`` is called. Schema version 1 identifies
    the JSON representation produced by ``manifest_to_dict``.
    """

    run_id: str
    region: str
    requested_months: tuple[str, ...]
    started_at: datetime

    schema_version: int = field(default=1, init=False)
    status: RunStatus = field(default="in_progress", init=False)
    finished_at: datetime | None = field(default=None, init=False)
    requests: list[RequestRecord] = field(default_factory=list, init=False)

    def add_request(
        self,
        *,
        request_id: str,
        month: str,
        url: str,
        started_at: datetime,
    ) -> RequestRecord:
        """Append a new in-progress request and return that same object.

        Raise ValueError for a finished run, an unrequested/repeated month, or
        a duplicate request ID. The region is inherited from this manifest.
        """
        if self.status != "in_progress":
            raise ValueError("Cannot add requests to a finished run.")
        if month not in self.requested_months:
            raise ValueError("Month was not requested for this run.")
        if any(item.month == month for item in self.requests):
            raise ValueError("This month already has an attempt in this run.")
        if any(item.request_id == request_id for item in self.requests):
            raise ValueError("Request ID already exists in this run.")

        request = RequestRecord(
            request_id=request_id,
            month=month,
            region=self.region,
            url=url,
            started_at=started_at,
        )
        self.requests.append(request)
        return request

    def finish(self, *, finished_at: datetime) -> None:
        """Derive a terminal run status once every requested month is finished.

        Raise ValueError if the run is finished, its requested inputs are
        invalid, or a month is missing or still in progress. Partial runs retain
        successful request records for later independent validation.
        """
        if self.status != "in_progress":
            raise ValueError("Run already finished.")
        validate_ingestion_inputs(list(self.requested_months), self.region)
        if {item.month for item in self.requests} != set(self.requested_months):
            raise ValueError("Some requested months have not been attempted.")
        if any(item.status == "in_progress" for item in self.requests):
            raise ValueError("Some request outcomes are still unknown.")

        saved_count = sum(item.status == "saved" for item in self.requests)
        if saved_count == len(self.requests):
            self.status = "succeeded"
        elif saved_count == 0:
            self.status = "failed"
        else:
            self.status = "partial"
        self.finished_at = finished_at


def validate_ingestion_inputs(months: list[str], region: str) -> None:
    """Validate a nonempty, unique list of strict YYYY-MM strings and a region.

    Accept NSW1, QLD1, SA1, TAS1 and VIC1 exactly, without normalization. Calendar
    years must be 0001-9999. Future months are permitted and order is unchanged.
    Raise TypeError for incorrect argument/entry types and ValueError for
    invalid values. Perform no network or filesystem operations.
    """
    if not isinstance(months, list):
        raise TypeError("months must be a list of YYYY-MM strings.")
    if not isinstance(region, str):
        raise TypeError("region must be a string.")
    if not months:
        raise ValueError("Request at least one month.")
    if region not in SUPPORTED_REGIONS:
        raise ValueError(f"Unsupported region {region!r}; use {sorted(SUPPORTED_REGIONS)}.")

    seen: set[str] = set()
    for month in months:
        if not isinstance(month, str):
            raise TypeError("Each requested month must be a YYYY-MM string.")
        if MONTH_PATTERN.fullmatch(month) is None:
            raise ValueError(f"Invalid month {month!r}; expected strict YYYY-MM.")
        try:
            date.fromisoformat(f"{month}-01")
        except ValueError as error:
            raise ValueError(f"Invalid calendar month {month!r}.") from error
        if month in seen:
            raise ValueError(f"Duplicate requested month {month!r}.")
        seen.add(month)


def request_aemo_data(
    year: int,
    month: int,
    region: str,
    *,
    timeout: tuple[float, float] = (10.0, 60.0),
) -> requests.Response:
    """Download a complete, unparsed monthly response from AEMO.

    ``timeout`` supplies Requests' connect/read timeouts in seconds, not a total
    download deadline. The default non-streaming request loads the body before
    returning. Do not parse CSV or raise solely for an HTTP status here: callers
    need to record the response metadata before rejecting an unexpected status.
    Input errors and requests.RequestException propagate. No retries are added.
    """
    if type(year) is not int or type(month) is not int:
        raise TypeError("year and month must be integers.")
    validate_ingestion_inputs([f"{year:04d}-{month:02d}"], region)
    url = AEMO_MONTHLY_URL.format(year=year, month=month, region=region)
    logger.debug("Requesting monthly payload url=%s", url)
    return requests.get(url, timeout=timeout)


def create_run_directory(raw_data_directory: Path, run_id: str) -> Path:
    """Create and return ``<raw_data_directory>/<run_id>`` with ``payloads/``.

    Create missing root parents, but never reuse an existing run path. Require
    a single nonempty directory name for ``run_id`` so it cannot escape the
    supplied root. Raise TypeError/ValueError for an invalid ID, FileExistsError
    for a reused run, and propagate other setup errors. A failure may leave a
    partially created directory for inspection; no existing data is removed.
    """
    # 1. Reject path-like IDs before creating anything; ingest supplies a UUID.
    if not isinstance(run_id, str):
        raise TypeError("run_id must be a string.")
    if (
        not run_id.strip()
        or run_id in {".", ".."}
        or any(character in run_id for character in ("/", "\\", ":"))
    ):
        raise ValueError("run_id must be a single nonempty directory name.")

    # 2. The shared root can already exist; the run itself must be new.
    root = Path(raw_data_directory)
    root.mkdir(parents=True, exist_ok=True)
    run_directory = root / run_id
    run_directory.mkdir()

    # 3. Writers require existing parents and do not create directories for us.
    (run_directory / "payloads").mkdir()
    return run_directory



def manifest_to_dict(manifest: RunManifest) -> dict[str, object]:
    """Return a JSON-compatible version-1 manifest without mutating it.

    Datetimes become ISO strings preserving their UTC offset; missing values
    remain None. Requested months and request records become independent lists
    and dictionaries. Perform no serialization or I/O.
    """
    return {
        "schema_version": manifest.schema_version,
        "run_id": manifest.run_id,
        "region": manifest.region,
        "requested_months": list(manifest.requested_months),
        "started_at": manifest.started_at.isoformat(),
        "finished_at": (
            manifest.finished_at.isoformat() if manifest.finished_at is not None else None
        ),
        "status": manifest.status,
        "requests": [
            {
                "request_id": item.request_id,
                "month": item.month,
                "region": item.region,
                "url": item.url,
                "started_at": item.started_at.isoformat(),
                "response_received_at": (
                    item.response_received_at.isoformat()
                    if item.response_received_at is not None
                    else None
                ),
                "finished_at": (
                    item.finished_at.isoformat() if item.finished_at is not None else None
                ),
                "status": item.status,
                "http_status": item.http_status,
                "payload_path": item.payload_path,
                "byte_count": item.byte_count,
                "failure_stage": item.failure_stage,
                "error_type": item.error_type,
                "error_message": item.error_message,
            }
            for item in manifest.requests
        ],
    }


def persist_manifest(manifest: RunManifest, path: Path) -> None:
    """Convert state and delegate its JSON serialization/publication to a writer.

    Propagate conversion and writing errors to the caller. Only a complete JSON
    replacement becomes visible; the previous manifest survives a failed write
    or publication. Do not reinterpret persistence failures as monthly failures.
    """
    write_json_atomic(path, manifest_to_dict(manifest))


def ingest(
    months: list[str],
    region: str,
    raw_data_directory: str | Path,
) -> RunManifest:
    """Coordinate one attempt per month and return the completed run manifest.

    Preserve every successful response, including duplicate content. Expected
    download/save failures are recorded and later months continue. Setup errors,
    manifest errors and unexpected errors propagate. CSV validation is separate.
    Preserve exception-attached HTTP status without assuming receipt completed.
    This function performs real HTTP and filesystem operations when called;
    importing the module does not start a run.
    """
    # 1. Reject invalid inputs before setup; one UUID identifies a fresh run.
    validate_ingestion_inputs(months, region)
    run_id = uuid4().hex
    started_at = datetime.now(UTC)
    logger.info(
        "Starting ingestion run run_id=%s region=%s months=%s", run_id, region, months
    )
    run_directory = create_run_directory(Path(raw_data_directory), run_id)
    manifest_path = run_directory / "manifest.json"

    # 2. Publish initial state before any request. Persistence errors stay fatal.
    manifest = RunManifest(
        run_id=run_id,
        region=region,
        requested_months=tuple(months),
        started_at=started_at,
    )
    persist_manifest(manifest, manifest_path)

    for month in manifest.requested_months:
        # split "2026-07" to ["2026", "07"], then convert each to integers
        # then assign them to year_number, month_number
        year_number, month_number = map(int, month.split("-"))
        url = AEMO_MONTHLY_URL.format(
            year=year_number, month=month_number, region=region
        )

        # 3. Persist the attempt before requesting; interruption leaves it visible.
        attempt = manifest.add_request(
            request_id=uuid4().hex,
            month=month,
            url=url,
            started_at=datetime.now(UTC),
        )
        persist_manifest(manifest, manifest_path)
        logger.info(
            "Starting request month=%s region=%s",
            month, region,
        )

        # 4. Record received HTTP metadata before classifying a non-200 response.
        try:
            response = request_aemo_data(year_number, month_number, region)
            attempt.record_response(
                http_status=response.status_code, received_at=datetime.now(UTC)
            )
            if response.status_code != 200:
                raise requests.HTTPError(
                    f"Expected HTTP 200, received {response.status_code} for {url}.",
                    response=response,
                )
            payload = response.content
        except requests.RequestException as error:
            # A failed download can still expose an HTTP response. Keep its
            # status, but do not infer that the complete body was received.
            # Check explicitly for None: error HTTP responses can be falsey.
            if attempt.http_status is None and error.response is not None:
                attempt.http_status = error.response.status_code
            attempt.mark_failed(
                stage="download", error=error, finished_at=datetime.now(UTC)
            )
            logger.exception(
                "Monthly download failed month=%s region=%s",
                month, region,
            )
        else:
            # 5. Save raw bytes, with a portable relative path in the manifest.
            relative_path = Path("payloads") / f"{attempt.request_id}.csv"
            try:
                write_bytes_atomic(run_directory / relative_path, payload)
            except OSError as error:
                attempt.mark_failed(
                    stage="save", error=error, finished_at=datetime.now(UTC)
                )
                logger.exception(
                    "Payload save failed month=%s region=%s",
                    month, region,
                )
            else:
                attempt.mark_saved(
                    payload_path=relative_path.as_posix(),
                    byte_count=len(payload),
                    finished_at=datetime.now(UTC),
                )
                logger.info(
                    "Payload saved month=%s region=%s path=%s bytes=%s",
                    month, region,
                    attempt.payload_path, attempt.byte_count,
                )

        # 6. Persist either outcome before continuing. Do not catch this error as
        # a monthly failure: further unrecorded downloads would lose provenance.
        persist_manifest(manifest, manifest_path)

    # 7. Only completed attempts determine the final run outcome. If this write
    # fails, the previously persisted manifest remains the last known state.
    manifest.finish(finished_at=datetime.now(UTC))
    persist_manifest(manifest, manifest_path)
    saved_count = sum(item.status == "saved" for item in manifest.requests)
    logger.info(
        "Finished ingestion run region=%s status=%s saved=%s failed=%s",
        region, manifest.status, saved_count,
        len(manifest.requests) - saved_count,
    )
    if manifest.status == "partial":
        logger.warning(
            "Run completed with missing monthly payloads region=%s",
            region,
        )
    return manifest
