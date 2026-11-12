"""O01-O07: coordination with controlled HTTP and persistence boundaries."""

from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

import src.ingestion as ingestion


M2 = ["2026-09", "2026-10"]
M3 = ["2026-08", "2026-09", "2026-10"]


@pytest.fixture
def run_boundaries(monkeypatch, tmp_path, response_factory):
    """Record independent public-state snapshots without creating artifacts."""
    state = SimpleNamespace(
        root=tmp_path / "uncreated-raw",
        run_path=tmp_path / "uncreated-raw" / "virtual-run",
        routes={}, requests=[], snapshots=[], before_http=[], saved={},
        save_failure_month=None, save_error=None, current_month=None,
        persist_failure_stage=None, persist_error=None,
    )

    def persist(manifest, path):
        assert path == state.run_path / "manifest.json"
        attempts = manifest.requests
        stage = state.persist_failure_stage
        should_fail = (
            (stage == "initial" and not attempts)
            or (stage == "pre-request" and len(attempts) == 1 and attempts[-1].status == "in_progress")
            or (stage == "outcome" and len(attempts) == 2 and attempts[-1].status != "in_progress")
            or (stage == "final" and manifest.status != "in_progress")
        )
        if should_fail:
            raise state.persist_error
        state.snapshots.append(deepcopy(manifest))

    def download(year, month, region):
        assert region == "VIC1"
        key = f"{year:04d}-{month:02d}"
        state.current_month = key
        state.requests.append(key)
        state.before_http.append(deepcopy(state.snapshots[-1]))
        if key not in state.routes:
            pytest.fail(f"Unexpected month: {key}")
        outcome = state.routes[key]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def save(path, payload):
        if state.current_month == state.save_failure_month:
            raise state.save_error
        state.saved[path] = payload

    state.setup = Mock(return_value=state.run_path)
    state.persist = Mock(side_effect=persist)
    state.download = Mock(side_effect=download)
    state.save = Mock(side_effect=save)
    monkeypatch.setattr(ingestion, "create_run_directory", state.setup)
    monkeypatch.setattr(ingestion, "persist_manifest", state.persist)
    monkeypatch.setattr(ingestion, "request_aemo_data", state.download)
    monkeypatch.setattr(ingestion, "write_bytes_atomic", state.save)
    for month in M3:
        state.routes[month] = response_factory(body=month.encode("ascii"))
    return state


@pytest.mark.parametrize("codes,expected", [
    ([200, 200], "succeeded"), ([200, 404], "partial"), ([404, 503], "failed"),
])
def test_o01_completed_outcomes_return_normally(run_boundaries, response_factory, codes, expected):
    months = M2.copy()
    for month, code in zip(months, codes, strict=True):
        run_boundaries.routes[month] = response_factory(code, month.encode("ascii"))

    result = ingestion.ingest(months, "VIC1", run_boundaries.root)

    assert result.status == expected
    assert run_boundaries.requests == months == M2
    assert result.requested_months == tuple(months)
    assert result == run_boundaries.snapshots[-1]
    assert len(run_boundaries.saved) == codes.count(200)
    assert result.started_at.utcoffset() == result.finished_at.utcoffset() == timedelta(0)
    assert not run_boundaries.root.exists()


@pytest.mark.parametrize("failure_kind", ["http", "network", "save"])
def test_o02_recoverable_middle_failure_does_not_stop_later_months(run_boundaries, response_factory, failure_kind):
    if failure_kind == "http":
        run_boundaries.routes[M3[1]] = response_factory(404)
    elif failure_kind == "network":
        run_boundaries.routes[M3[1]] = requests.Timeout("controlled timeout")
    else:
        run_boundaries.save_failure_month = M3[1]
        run_boundaries.save_error = OSError("controlled save failure")

    result = ingestion.ingest(M3.copy(), "VIC1", run_boundaries.root)

    assert result.status == "partial"
    assert run_boundaries.requests == M3
    assert [attempt.status for attempt in result.requests] == ["saved", "failed", "saved"]
    failed = result.requests[1]
    assert failed.failure_stage == ("save" if failure_kind == "save" else "download")
    assert failed.error_type and failed.error_message
    assert failed.payload_path is failed.byte_count is None
    assert len(run_boundaries.saved) == 2
    assert any(
        snapshot.requests
        and snapshot.requests[-1].month == M3[1]
        and snapshot.requests[-1].status == "failed"
        for snapshot in run_boundaries.snapshots
    )


@pytest.mark.parametrize("kind,status,complete", [
    ("network", None, False), ("attached", 302, False),
    ("attached", 404, False), ("returned", 404, True),
])
def test_o03_available_status_does_not_imply_complete_receipt(
    run_boundaries, response_factory, kind, status, complete,
):
    if kind == "returned":
        outcome = response_factory(status)
    else:
        attached = None if status is None else response_factory(status)
        outcome = requests.RequestException("controlled download failure", response=attached)
    run_boundaries.routes[M2[0]] = outcome

    result = ingestion.ingest([M2[0]], "VIC1", run_boundaries.root)

    attempt = result.requests[0]
    assert attempt.status == "failed"
    assert attempt.http_status == status
    assert (attempt.response_received_at is not None) == complete
    assert run_boundaries.snapshots[-1].requests[0].http_status == status


def test_o04_each_outcome_is_persisted_before_the_next_request(run_boundaries, response_factory):
    run_boundaries.routes[M3[1]] = response_factory(404)

    result = ingestion.ingest(M3.copy(), "VIC1", run_boundaries.root)

    initial = run_boundaries.snapshots[0]
    assert initial.status == "in_progress" and initial.requests == []
    expected_outcomes = ["saved", "failed", "saved"]
    for index, before in enumerate(run_boundaries.before_http):
        assert [attempt.month for attempt in before.requests] == M3[:index + 1]
        assert [attempt.status for attempt in before.requests[:-1]] == expected_outcomes[:index]
        assert before.requests[-1].status == "in_progress"
        assert before.status == "in_progress"
    assert run_boundaries.snapshots[-1] == result
    assert result.status == "partial" and result.finished_at is not None
    # Earlier snapshots must still describe their original, unfinished states.
    assert initial.requests == []
    assert run_boundaries.before_http[0].requests[0].status == "in_progress"


@pytest.mark.parametrize("stage,attempted", [
    ("setup", []), ("initial", []), ("pre-request", []), ("outcome", M3[:2]), ("final", M3),
])
def test_o05_setup_and_manifest_failures_stop_processing(run_boundaries, stage, attempted):
    failure = OSError(f"controlled {stage} failure")
    if stage == "setup":
        run_boundaries.setup.side_effect = failure
    else:
        run_boundaries.persist_failure_stage = stage
        run_boundaries.persist_error = failure

    with pytest.raises(OSError) as caught:
        ingestion.ingest(M3.copy(), "VIC1", run_boundaries.root)

    assert caught.value is failure
    assert run_boundaries.requests == attempted
    if stage in {"outcome", "final"}:
        assert run_boundaries.saved  # Already saved payloads were not rolled back.
    if stage == "setup":
        run_boundaries.persist.assert_not_called()


@pytest.mark.parametrize("stage", ["download", "save"])
def test_o06_programming_errors_are_not_monthly_recoverable_failures(run_boundaries, stage):
    failure = RuntimeError("unexpected boundary failure")
    if stage == "download":
        run_boundaries.routes[M3[1]] = failure
    else:
        run_boundaries.save_failure_month = M3[1]
        run_boundaries.save_error = failure

    with pytest.raises(RuntimeError) as caught:
        ingestion.ingest(M3.copy(), "VIC1", run_boundaries.root)

    assert caught.value is failure
    assert run_boundaries.requests == M3[:2]
    assert run_boundaries.snapshots[-1].requests[-1].status == "in_progress"


@pytest.mark.parametrize("months,region,error", [
    ([], "VIC1", ValueError), (["2026-09"] * 2, "VIC1", ValueError),
    (["2026-09"], "VIC", ValueError), ([None], "VIC1", TypeError), ("2026-09", "VIC1", TypeError),
])
def test_o07_invalid_inputs_do_not_reach_any_side_effect_boundary(run_boundaries, months, region, error):
    original = deepcopy(months)

    with pytest.raises(error):
        ingestion.ingest(months, region, run_boundaries.root)

    assert months == original
    for boundary in (run_boundaries.setup, run_boundaries.persist, run_boundaries.download, run_boundaries.save):
        boundary.assert_not_called()
    assert not run_boundaries.root.exists()
