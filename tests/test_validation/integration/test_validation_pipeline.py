"""I01-I06: real entrypoint-to-Parquet composition in synthetic temporary projects."""

from datetime import timedelta
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import pytest

from entrypoint.validation import main
import src.validation as validation
from ..conftest import (OUTPUT_COLUMNS, RECEIVED, assert_preserved, csv_bytes,
                        file_snapshot, market_time, october_rows, read_json)


def partition(project, month):
    return project.output / "datasets" / f"{month}-VIC1"


def report_path(project, report):
    return project.output / "reports" / report.validation_id / f"{report.month}-VIC1.json"


def current_pair(project, month):
    part = partition(project, month)
    reference = read_json(part / "current.json")
    assert set(reference) == {"version"}
    directory = part / "versions" / reference["version"]
    return directory, read_json(directory / "provenance.json"), pd.read_parquet(directory / "dataset.parquet")


def assert_report_agrees(project, report):
    saved = read_json(report_path(project, report))
    assert saved["schema_version"] == 1 and saved["rules_version"] == "1"
    assert saved["validation_id"] == report.validation_id
    assert saved["month"] == report.month and saved["region"] == report.region == "VIC1"
    assert saved["status"] == report.status
    assert saved["finished_at"] is not None and saved["finished_at"].endswith("+00:00")
    assert {f["code"] for f in saved["findings"]} == {f.code for f in report.findings}
    if report.source is None:
        assert saved["source"] is None
    else:
        assert saved["source"]["run_id"] == report.source.run_id
        assert saved["source"]["request_id"] == report.source.request_id
        assert (project.output / saved["source"]["payload_path"]).resolve() == report.source.payload_path.resolve()
        assert (project.output / saved["source"]["manifest_path"]).resolve() == report.source.manifest_path.resolve()
    return saved


def assert_final_logs(project, success, error=0):
    # Outcome suffixes are the integration contract; full text and filenames aren't.
    assert len(list(project.logs.glob("*.success.log"))) == success
    assert len(list(project.logs.glob("*.error.log"))) == error
    assert not list(project.logs.glob("*.running.log"))


def assert_parquet_contract(directory, table):
    assert set(table.columns) == OUTPUT_COLUMNS
    assert str(table.rrp.dtype) == str(table.total_demand.dtype) == "float64"
    assert table.settlement_date.is_monotonic_increasing
    assert all(t.utcoffset() == timedelta(hours=10) for t in [table.settlement_date.iloc[0], table.settlement_date.iloc[-1]])
    parquet = pq.ParquetFile(directory / "dataset.parquet")
    assert set(parquet.schema.names) == OUTPUT_COLUMNS
    for group in range(parquet.metadata.num_row_groups):
        row_group = parquet.metadata.row_group(group)
        assert all(row_group.column(i).compression == "SNAPPY" for i in range(row_group.num_columns))


def test_i01_base_scenario_publishes_closed_and_ongoing_months(base_scenario):
    project = base_scenario()
    raw_before = file_snapshot(project.raw)
    config_before = project.config_path.read_bytes()

    reports = main(project_root=project.root)

    assert [r.month for r in reports] == ["2026-10", "2026-11", "2026-12"]
    assert [r.status for r in reports] == ["published", "published", "unavailable"]
    assert len({r.validation_id for r in reports}) == 1
    saved = [assert_report_agrees(project, report) for report in reports]
    for report in reports[:2]:
        directory, provenance, table = current_pair(project, report.month)
        assert directory.name == report.validation_id
        assert provenance["source"]["run_id"] == "R1"
        assert provenance["source"]["request_id"] == report.source.request_id
        assert provenance["validation_id"] == report.validation_id
        assert provenance["market_timezone"] == "UTC+10" and provenance["interval_minutes"] == 5
        assert provenance["interval_label"] == "end" and provenance["rules_version"] == "1"
        for field, expected in [("dataset_path", directory / "dataset.parquet"),
                                ("provenance_path", directory / "provenance.json"),
                                ("report_path", report_path(project, report))]:
            assert (project.output / provenance[field]).resolve() == expected.resolve()
        assert_parquet_contract(directory, table)
        if report.month == "2026-10":
            assert len(table) == 8928
            assert table.settlement_date.iloc[0] == market_time(month=10)
            assert table.settlement_date.iloc[-1] == market_time(minute=0)
            assert (table.rrp == 50.0).all() and (table.total_demand == 100.0).all()
            assert report.coverage.full_month_assessment and not report.coverage.missing_intervals
        else:
            assert len(table) == 3
            assert table.settlement_date.tolist() == [market_time(minute=m) for m in [5, 10, 15]]
            assert table.rrp.iloc[0] == 50.0 and table.total_demand.iloc[0] == 100.0
            assert pd.isna(table.rrp.iloc[1]) and pd.isna(table.total_demand.iloc[1])
            assert pd.isna(table.rrp.iloc[2]) and table.total_demand.iloc[2] == 101.0
            assert table.region.tolist() == ["VIC1"] * 3 and table.period_type.tolist() == ["TRADE"] * 3
            assert not report.coverage.full_month_assessment
    assert saved[1]["coverage"]["missing_intervals"] == [market_time(minute=10).isoformat()]
    assert saved[1]["coverage"]["source_null_rrp_intervals"] == [market_time(minute=15).isoformat()]
    assert saved[1]["coverage"]["source_null_total_demand_count"] == 0
    assert not partition(project, "2026-12").exists()
    assert saved[2]["output_version"] is None and saved[2]["coverage"] is None
    assert_preserved(raw_before)
    assert project.config_path.read_bytes() == config_before
    assert_final_logs(project, success=1)


def test_i02_invalid_selected_month_is_report_only_and_other_months_continue(base_scenario):
    project = base_scenario(november_price="bad")
    before = file_snapshot(project.raw)
    config_before = project.config_path.read_bytes()

    reports = main(project_root=project.root)

    assert [r.status for r in reports] == ["published", "skipped", "unavailable"]
    for report in reports:
        assert_report_agrees(project, report)
    blocked = reports[1]
    assert blocked.source.run_id == "R1" and blocked.output_version is None
    assert any(f.code == "numeric_invalid" and f.blocks_publication for f in blocked.findings)
    assert not partition(project, "2026-11").exists() and not partition(project, "2026-12").exists()
    assert (partition(project, "2026-10") / "current.json").exists()
    assert_preserved(before)
    assert project.config_path.read_bytes() == config_before
    assert_final_logs(project, success=1)


@pytest.mark.parametrize("invalid", [False, True], ids=["I03-new-valid-source", "I04-new-invalid-source"])
def test_i03_i04_revalidation_selects_newest_without_mutating_history(base_scenario, saved_source_factory, invalid):
    project = base_scenario(months=["2026-10"])
    first = main(project_root=project.root)[0]
    old_directory, _, _ = current_pair(project, "2026-10")
    old_history = file_snapshot(old_directory)
    old_history[report_path(project, first)] = report_path(project, first).read_bytes()
    old_reference = (partition(project, "2026-10") / "current.json").read_bytes()
    saved_source_factory(project.raw, run_id="R2", month="2026-10",
                         received=RECEIVED + timedelta(days=1),
                         body=csv_bytes(october_rows("bad" if invalid else "75")))
    # Capture only after the intended R2 addition; validation must preserve both runs.
    source_before = file_snapshot(project.raw)
    config_before = project.config_path.read_bytes()

    second = main(project_root=project.root)[0]

    saved = assert_report_agrees(project, second)
    assert second.validation_id != first.validation_id
    assert second.source.run_id == "R2" and saved["source"]["run_id"] == "R2"
    assert saved["previous_version"]["validation_id"] == first.validation_id
    assert saved["previous_version"]["source"]["run_id"] == "R1"
    if invalid:
        assert second.status == "skipped" and saved["output_version"] is None
        assert second.output_version is None
        assert (partition(project, "2026-10") / "current.json").read_bytes() == old_reference
        assert {p.name for p in (partition(project, "2026-10") / "versions").iterdir()} == {first.validation_id}
    else:
        assert second.status == "published"
        new_directory, provenance, table = current_pair(project, "2026-10")
        assert new_directory.name == second.validation_id and table.rrp.iloc[0] == 75.0
        assert provenance["source"]["run_id"] == "R2"
    assert_preserved(old_history)
    assert_preserved(source_before)
    assert project.config_path.read_bytes() == config_before
    assert_final_logs(project, success=2)


@pytest.mark.parametrize("after_publication", [False, True], ids=["I05-reference-write", "I06-final-report-write"])
def test_i05_i06_publication_failure_preserves_authoritative_state(
    base_scenario, previous_publication_factory, monkeypatch, after_publication,
):
    project = base_scenario(months=["2026-10", "2026-11"])
    old = previous_publication_factory(project.output)
    before = file_snapshot(old.directory)
    before[old.report_path] = old.report_path.read_bytes()
    raw_before = file_snapshot(project.raw)
    config_before = project.config_path.read_bytes()
    old_reference = old.current.read_bytes()
    error = OSError("controlled publication failure")
    original_write = validation.write_json_atomic

    def fail_selected_write(path, data):
        path = Path(path)
        if after_publication:
            should_fail = path.name == "2026-10-VIC1.json" and data.get("status") == "published"
        else:
            should_fail = path == old.current
        if should_fail:
            raise error
        return original_write(path, data)

    monkeypatch.setattr(validation, "write_json_atomic", fail_selected_write)

    with pytest.raises(OSError) as caught:
        main(project_root=project.root)

    assert caught.value is error
    new_reports = [p for p in (project.output / "reports").glob("*/2026-10-VIC1.json") if p != old.report_path]
    assert len(new_reports) == 1
    saved = read_json(new_reports[0])
    assert saved["status"] == "prepared" and saved["finished_at"] is None
    new_id = saved["validation_id"]
    candidate = partition(project, "2026-10") / "versions" / new_id
    assert (candidate / "dataset.parquet").is_file() and (candidate / "provenance.json").is_file()
    provenance = read_json(candidate / "provenance.json")
    assert provenance["validation_id"] == new_id and provenance["source"]["run_id"] == "R1"
    assert saved["previous_version"]["validation_id"] == "V-old"
    if after_publication:
        assert read_json(old.current) == {"version": new_id}
        assert pd.read_parquet(candidate / "dataset.parquet").rrp.iloc[0] == 50.0
    else:
        assert old.current.read_bytes() == old_reference
    assert not partition(project, "2026-11").exists()
    assert not list((project.output / "reports").glob(f"{new_id}/2026-11-VIC1.json"))
    assert_preserved(before)
    assert_preserved(raw_before)
    assert project.config_path.read_bytes() == config_before
    assert_final_logs(project, success=0, error=1)
