"""U12: observable orchestration guarantees with independent event snapshots."""

from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import src.validation as validation


@pytest.fixture
def boundaries(tmp_path, monkeypatch, source_record):
    state = SimpleNamespace(events=[], failure=None, at=None, skipped=set(),
                            raw=tmp_path / "raw", output=tmp_path / "output")
    state.sources = [source_record(month=month, request_id=month) for month in ["2026-10", "2026-11"]]

    def event(kind, month=None, report=None):
        # Freeze state at the boundary, never retain a mutable report reference.
        state.events.append((kind, month, deepcopy(report)))
        if state.at == kind:
            raise state.failure

    def mkdir(path, *args, **kwargs):
        event("setup")

    def discover(raw):
        event("discovery")
        return state.sources

    def read_current(output, month, region):
        event("current_read", month)
        return None

    def prepare(source, *, validation_id, validated_at):
        event("assessment", source.month)
        report = validation.MonthValidationReport(validation_id=validation_id, month=source.month,
                                                  region=source.region, validated_at=validated_at, source=source)
        if source.month in state.skipped:
            report.findings.append(validation.ValidationFinding(code="numeric_invalid", message="Inspect RRP.",
                                                                  blocks_publication=True, affected_count=1))
            report.finish_unpublished("skipped", finished_at=validated_at)
            return None, report
        return pd.DataFrame({"rrp": [50.0]}), report

    def stage(table, report, output):
        event("stage", report.month, report)
        return validation.DatasetVersion(validation_id=report.validation_id, month=report.month,
            region=report.region, source=report.source, created_at=datetime(2026, 11, 9, tzinfo=UTC),
            directory=output / "datasets" / f"{report.month}-{report.region}" / "versions" / report.validation_id,
            report_path=output / "reports" / report.validation_id / f"{report.month}-{report.region}.json")

    def persist(report, output):
        event(f"persist_{report.status}", report.month, report)
        return output / "reports" / report.validation_id / f"{report.month}-{report.region}.json"

    def publish(version):
        event("reference", version.month)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    monkeypatch.setattr(validation, "discover_saved_payloads", discover)
    monkeypatch.setattr(validation, "read_current_version", read_current)
    monkeypatch.setattr(validation, "prepare_month", prepare)
    monkeypatch.setattr(validation, "stage_output_version", stage)
    monkeypatch.setattr(validation, "persist_validation_report", persist)
    monkeypatch.setattr(validation, "publish_current_version", publish)
    return state


def test_u12_mixed_outcomes_persist_before_continuation(boundaries):
    state = boundaries
    state.skipped.add("2026-11")
    months = ["2026-10", "2026-11", "2026-12"]
    before = list(months)

    reports = validation.validate_months(months, "VIC1", state.raw, state.output)

    assert months == before and [r.month for r in reports] == before
    assert [r.status for r in reports] == ["published", "skipped", "unavailable"]
    assert len({r.validation_id for r in reports}) == 1
    events = state.events
    index = lambda kind, month: next(i for i, e in enumerate(events) if e[:2] == (kind, month))
    assert index("stage", "2026-10") < index("persist_prepared", "2026-10")
    assert index("persist_prepared", "2026-10") < index("reference", "2026-10")
    assert index("reference", "2026-10") < index("persist_published", "2026-10")
    assert index("persist_published", "2026-10") < index("current_read", "2026-11")
    assert index("persist_skipped", "2026-11") < index("current_read", "2026-12")
    prepared = events[index("persist_prepared", "2026-10")][2]
    assert prepared.status == "prepared" and prepared.finished_at is None
    assert events[index("persist_unavailable", "2026-12")][2].finished_at is not None
    assert not state.output.exists() and not state.raw.exists()


@pytest.mark.parametrize("months,region,raw,output,error", [
    ([], "VIC1", "raw", "output", ValueError),
    (["2026-11", "2026-11"], "VIC1", "raw", "output", ValueError),
    (["2026-1"], "VIC1", "raw", "output", ValueError),
    (["0000-01"], "VIC1", "raw", "output", ValueError),
    (["2026-13"], "VIC1", "raw", "output", ValueError),
    (["2026-11"], "VIC", "raw", "output", ValueError),
    (None, "VIC1", "raw", "output", TypeError),
    ("2026-11", "VIC1", "raw", "output", TypeError),
    (("2026-11",), "VIC1", "raw", "output", TypeError),
    ([None], "VIC1", "raw", "output", TypeError),
    (["2026-11"], None, "raw", "output", TypeError),
    (["2026-11"], "VIC1", None, "output", TypeError),
    (["2026-11"], "VIC1", "raw", 12, TypeError),
    (["2026-11"], "VIC1", " ", "output", ValueError),
    (["2026-11"], "VIC1", "raw", "", ValueError),
])
def test_u12_invalid_inputs_precede_artifacts(boundaries, months, region, raw, output, error):
    before = deepcopy(months)

    with pytest.raises(error):
        validation.validate_months(months, region, raw, output)

    assert months == before and boundaries.events == []


@pytest.mark.parametrize("phase,error_type", [
    ("setup", OSError), ("discovery", OSError), ("current_read", OSError),
    ("assessment", RuntimeError), ("assessment", KeyboardInterrupt), ("stage", OSError),
    ("persist_prepared", OSError), ("reference", OSError), ("persist_published", OSError),
])
def test_u12_fatal_failures_propagate_without_later_processing(boundaries, phase, error_type):
    boundaries.at, boundaries.failure = phase, error_type("known injected failure")

    with pytest.raises(error_type) as caught:
        validation.validate_months(["2026-10", "2026-11"], "VIC1", boundaries.raw, boundaries.output)

    assert caught.value is boundaries.failure
    assert all(month != "2026-11" for _, month, _ in boundaries.events)
    saved_states = [report.status for kind, _, report in boundaries.events if kind.startswith("persist_")]
    assert "skipped" not in saved_states
    if phase == "reference":
        assert saved_states[-1] == "prepared"
    elif phase == "persist_published":
        assert "prepared" in saved_states


def test_u12_ambiguous_latest_source_is_reported_before_next_month(boundaries, source_record):
    boundaries.sources.append(source_record(month="2026-11", request_id="tied", run_id="R2"))

    reports = validation.validate_months(["2026-11", "2026-12"], "VIC1", boundaries.raw, boundaries.output)

    assert [r.status for r in reports] == ["skipped", "unavailable"]
    assert {r.request_id for r in reports[0].selection_candidates} == {"2026-11", "tied"}
    assert any(f.code == "source_ambiguous" for f in reports[0].findings)
    assert not any(kind == "assessment" for kind, _, _ in boundaries.events)
    skipped = next(i for i, e in enumerate(boundaries.events) if e[0] == "persist_skipped")
    next_month = next(i for i, e in enumerate(boundaries.events) if e[:2] == ("current_read", "2026-12"))
    assert skipped < next_month


@pytest.mark.parametrize("outcome", ["skipped", "unavailable"])
def test_u12_report_only_persistence_failure_stops_continuation(boundaries, outcome):
    if outcome == "skipped":
        months = ["2026-10", "2026-11"]
        boundaries.skipped.add("2026-10")
    else:
        months = ["2026-12", "2026-11"]
    boundaries.at, boundaries.failure = f"persist_{outcome}", OSError("report unavailable")

    with pytest.raises(OSError) as caught:
        validation.validate_months(months, "VIC1", boundaries.raw, boundaries.output)

    assert caught.value is boundaries.failure
    assert all(month != "2026-11" for _, month, _ in boundaries.events)
