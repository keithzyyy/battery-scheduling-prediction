"""U11: lifecycle guards and the documented JSON shape, not implementation helpers."""

import json
from copy import deepcopy
from datetime import UTC, datetime

import pytest

from src.validation import (CoverageSummary, DatasetVersion, MonthValidationReport,
                            ValidationFinding, report_to_dict)
from ..conftest import market_time


def make_report(**changes):
    values = dict(validation_id="V-test", month="2026-11", region="VIC1",
                  validated_at=datetime(2026, 11, 9, tzinfo=UTC))
    values.update(changes)
    return MonthValidationReport(**values)


def make_version(output, source, version="V-test"):
    return DatasetVersion(validation_id=version, month="2026-11", region="VIC1", source=source,
                          created_at=datetime(2026, 11, 9, tzinfo=UTC),
                          directory=output / "datasets/2026-11-VIC1/versions" / version,
                          report_path=output / "reports" / version / "2026-11-VIC1.json")


def test_u11_default_collections_are_independent():
    left, right = make_report(), make_report()
    finding = ValidationFinding(code="null_rrp", message="Inspect missing prices.", blocks_publication=False)
    other = ValidationFinding(code="null_rrp", message="Another finding.", blocks_publication=False)

    left.findings.append(finding)
    left.checks_performed.append("example")
    left.checks_skipped["dependent"] = "prerequisite failed"
    finding.details["note"] = "local"

    assert right.findings == [] and right.checks_performed == [] and right.checks_skipped == {}
    assert other.details == {}
    assert right.status is None and right.finished_at is None


@pytest.mark.parametrize("terminal", ["unavailable", "skipped", "published"])
def test_u11_terminal_reports_reject_later_transitions(tmp_path, source_record, terminal):
    report = make_report(source=source_record() if terminal == "published" else None)
    version = make_version(tmp_path, source_record())
    finished = datetime(2026, 11, 10, tzinfo=UTC)
    if terminal == "published":
        report.mark_prepared(version)
        assert report.status == "prepared" and report.finished_at is None
        report.mark_published(finished_at=finished)
    else:
        report.findings.append(ValidationFinding(
            code="source_unavailable" if terminal == "unavailable" else "numeric_invalid",
            message="No eligible source." if terminal == "unavailable" else "Inspect invalid RRP.",
            blocks_publication=True))
        report.finish_unpublished(terminal, finished_at=finished)
    before = deepcopy(report)

    for action in [lambda: report.mark_prepared(version),
                   lambda: report.mark_published(finished_at=finished),
                   lambda: report.finish_unpublished("skipped", finished_at=finished)]:
        with pytest.raises(Exception):
            action()
        assert report == before


@pytest.mark.parametrize("action", ["publish_unprepared", "invalid_outcome", "unfinished_serialization"])
def test_u11_invalid_transitions_do_not_change_state(tmp_path, action):
    report = make_report()
    before = deepcopy(report)

    with pytest.raises(Exception):
        if action == "publish_unprepared":
            report.mark_published(finished_at=datetime(2026, 11, 10, tzinfo=UTC))
        elif action == "invalid_outcome":
            report.finish_unpublished("published", finished_at=datetime(2026, 11, 10, tzinfo=UTC))
        else:
            report_to_dict(report, tmp_path)

    assert report == before


@pytest.mark.parametrize("state", ["unavailable", "skipped", "prepared", "published"])
def test_u11_json_schema_retains_clocks_nulls_and_previous_provenance(tmp_path, source_record, state):
    output = tmp_path / "output"
    source = source_record(manifest_path=tmp_path / "raw/R1/manifest.json",
                           payload_path=tmp_path / "raw/R1/payloads/Q1.csv")
    previous = make_version(output, source_record(run_id="R-old"), "V-old")
    coverage = CoverageSummary(grid_start=market_time(), grid_end=market_time(minute=15),
        full_month_assessment=False, observed_min=market_time(), observed_max=market_time(minute=15),
        retrieval_lag_seconds=60.0, observed_row_count=2, unique_interval_count=2, expected_interval_count=3,
        missing_intervals=(market_time(minute=10),), out_of_range_count=0,
        source_null_rrp_intervals=(market_time(minute=15),), source_null_total_demand_intervals=())
    report = make_report(source=None if state == "unavailable" else source,
                         coverage=None if state == "unavailable" else coverage, previous_version=previous)
    finished = datetime(2026, 11, 10, tzinfo=UTC)
    if state in {"prepared", "published"}:
        report.mark_prepared(make_version(output, source))
        if state == "published":
            report.mark_published(finished_at=finished)
    else:
        report.findings.append(ValidationFinding(
            code="source_unavailable" if state == "unavailable" else "numeric_invalid",
            message="No eligible source." if state == "unavailable" else "Inspect invalid RRP.",
            blocks_publication=True))
        report.finish_unpublished(state, finished_at=finished)
    before = deepcopy(report)

    data = json.loads(json.dumps(report_to_dict(report, output), allow_nan=False))

    assert set(data) == {"schema_version", "validation_id", "month", "region", "validated_at", "finished_at",
                         "rules_version", "status", "source", "selection_candidates", "findings", "coverage",
                         "checks_performed", "checks_skipped", "previous_version", "output_version"}
    assert data["schema_version"] == 1 and data["rules_version"] == "1" and data["status"] == state
    assert data["validated_at"].endswith("+00:00")
    assert data["finished_at"] == (None if state == "prepared" else finished.isoformat())
    assert data["previous_version"]["source"]["run_id"] == "R-old"
    source_fields = {"month", "region", "run_id", "request_id", "url", "manifest_path",
                     "payload_path", "retrieved_at", "byte_count"}
    version_fields = {"validation_id", "month", "region", "created_at", "rules_version", "source",
                      "directory", "dataset_path", "provenance_path", "report_path"}
    assert set(data["previous_version"]) == version_fields
    assert set(data["previous_version"]["source"]) == source_fields
    if data["output_version"] is not None:
        assert set(data["output_version"]) == version_fields
    for finding in data["findings"]:
        assert set(finding) == {"code", "message", "blocks_publication", "affected_count", "details"}
    if data["source"] is not None:
        assert set(data["source"]) == source_fields
    if state == "unavailable":
        assert data["source"] is None and data["coverage"] is None and data["output_version"] is None
    else:
        assert data["coverage"]["missing_intervals"] == [market_time(minute=10).isoformat()]
        assert data["coverage"]["source_null_rrp_intervals"] == [market_time(minute=15).isoformat()]
        assert data["coverage"]["source_null_total_demand_count"] == 0
        assert data["source"]["retrieved_at"].endswith("+00:00")
        assert (output / data["source"]["payload_path"]).resolve() == source.payload_path
    assert report == before
