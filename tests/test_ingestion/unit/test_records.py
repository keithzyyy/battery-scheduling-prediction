"""R01-R04: public record lifecycles, without filesystem operations."""

from copy import deepcopy
from datetime import UTC, datetime

import pytest


NOW = datetime(2026, 11, 10, 2, tzinfo=UTC)


def test_r01_new_records_start_in_progress_and_do_not_share_requests(manifest_factory):
    first = manifest_factory()
    second = manifest_factory()

    attempt = first.add_request(request_id="one", month="2026-09", url="https://fixture.invalid/one", started_at=NOW)

    assert first.status == second.status == attempt.status == "in_progress"
    assert first.requests == [attempt]
    assert second.requests == []
    assert attempt.request_id == "one"
    assert (attempt.month, attempt.region, attempt.url, attempt.started_at) == (
        "2026-09", "VIC1", "https://fixture.invalid/one", NOW,
    )
    assert attempt.http_status is attempt.response_received_at is attempt.finished_at is None


@pytest.mark.parametrize("outcome", ["saved", "failed"])
@pytest.mark.parametrize("next_outcome", ["saved", "failed"])
def test_r02_terminal_request_outcomes_cannot_be_changed(manifest_factory, outcome, next_outcome):
    manifest = manifest_factory(["in_progress"], months=("2026-09",))
    attempt = manifest.requests[0]
    failure = OSError("controlled failure")
    attempt.record_response(http_status=200, received_at=NOW)
    if outcome == "saved":
        attempt.mark_saved(payload_path="payloads/one.csv", byte_count=3, finished_at=NOW)
        assert (attempt.payload_path, attempt.byte_count) == ("payloads/one.csv", 3)
    else:
        attempt.mark_failed(stage="save", error=failure, finished_at=NOW)
        assert (attempt.failure_stage, attempt.error_type, attempt.error_message) == ("save", "OSError", str(failure))
    original = deepcopy(attempt)

    # Section 5 deliberately leaves direct record-misuse exception types open.
    with pytest.raises(Exception):
        if next_outcome == "saved":
            attempt.mark_saved(payload_path="replacement.csv", byte_count=7, finished_at=NOW)
        else:
            attempt.mark_failed(stage="download", error=failure, finished_at=NOW)

    assert attempt == original
    assert attempt.status == outcome
    assert attempt.http_status == 200
    assert attempt.response_received_at == NOW


@pytest.mark.parametrize("statuses,expected", [
    (["saved", "saved"], "succeeded"),
    (["saved", "failed"], "partial"),
    (["failed", "failed"], "failed"),
])
def test_r03_complete_requests_determine_run_status(manifest_factory, statuses, expected):
    manifest = manifest_factory(statuses)

    manifest.finish(finished_at=NOW)

    assert manifest.status == expected
    assert manifest.finished_at == NOW


@pytest.mark.parametrize("statuses", [[], ["saved"], ["saved", "in_progress"]])
def test_r03_incomplete_requests_cannot_finish_a_run(manifest_factory, statuses):
    manifest = manifest_factory(statuses)
    original = deepcopy(manifest)

    with pytest.raises(Exception):
        manifest.finish(finished_at=NOW)

    assert manifest == original


@pytest.mark.parametrize("request_id,month", [
    ("other", "2026-09"), ("fixture-request-0", "2026-10"), ("other", "2026-11"),
])
def test_r04_invalid_additions_preserve_existing_requests(manifest_factory, request_id, month):
    manifest = manifest_factory(["in_progress"])
    original = deepcopy(manifest)

    with pytest.raises(Exception):
        manifest.add_request(request_id=request_id, month=month, url="https://fixture.invalid/new", started_at=NOW)

    assert manifest == original
