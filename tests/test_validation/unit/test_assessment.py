"""U06-U10: assess known tables against domain rules, without CSV/filesystem I/O."""

from datetime import UTC, datetime

import pandas as pd
import pytest

import src.validation as validation
from ..conftest import HEADERS, MARKET, market_time


@pytest.fixture
def assess(monkeypatch, source_record):
    def run(frame, **source_changes):
        before = frame.copy(deep=True)
        monkeypatch.setattr(validation, "read_month_payload", lambda path: frame)

        result = validation.prepare_month(source_record(**source_changes), validation_id="V-test",
                                           validated_at=datetime(2027, 1, 1, tzinfo=UTC))

        pd.testing.assert_frame_equal(frame, before)
        return result

    return run


def blocking_codes(report):
    return {finding.code for finding in report.findings if finding.blocks_publication}


@pytest.mark.parametrize("variant", ["reordered", "missing", "extra", "duplicate", "renamed", "empty"])
def test_u06_exact_schema_and_header_only(assess, small_frame, variant):
    frame = small_frame.copy()
    if variant == "reordered":
        frame = frame.loc[:, list(reversed(HEADERS))]
    elif variant == "missing":
        frame = frame.drop(columns="RRP")
    elif variant == "extra":
        frame["EXTRA"] = "x"
    elif variant == "duplicate":
        frame.columns = ["REGION", "SETTLEMENTDATE", "TOTALDEMAND", "RRP", "RRP"]
    elif variant == "renamed":
        frame = frame.rename(columns={"RRP": "rrp"})
    else:
        frame = frame.iloc[:0]

    table, report = assess(frame)

    if variant == "reordered":
        assert table is not None and not blocking_codes(report)
    else:
        assert table is None
        assert ("empty_payload" if variant == "empty" else "columns_invalid") in blocking_codes(report)
        assert report.checks_skipped and all(report.checks_skipped.values())


@pytest.mark.parametrize("column,value,code", [
    ("REGION", "VIC1", None), ("PERIODTYPE", "TRADE", None),
    ("REGION", "NSW1", "region_invalid"), ("REGION", "", "region_invalid"),
    ("REGION", "vic1", "region_invalid"),
    ("PERIODTYPE", "OTHER", "period_type_invalid"), ("PERIODTYPE", "", "period_type_invalid"),
    ("PERIODTYPE", "trade", "period_type_invalid"),
])
def test_u07_region_and_period_type_are_not_repaired(assess, small_frame, column, value, code):
    small_frame.loc[0, column] = value

    table, report = assess(small_frame)

    if code is None:
        assert table is not None and not blocking_codes(report)
    else:
        assert table is None and code in blocking_codes(report)


@pytest.mark.parametrize("stamp,code", [
    ("2026-11-01 00:05:00", "timestamp_invalid"),
    ("2026/11/1 00:05:00", "timestamp_invalid"),
    ("2026/11/31 00:05:00", "timestamp_invalid"),
    ("", "timestamp_invalid"),
    ("2026/11/01 00:06:00", "timestamp_off_grid"),
    ("2026/11/01 00:05:01", "timestamp_off_grid"),
    ("2026/11/01 00:00:00", "timestamp_out_of_range"),
    ("2026/12/01 00:05:00", "timestamp_out_of_range"),
    ("2026/11/08 00:25:00", "timestamp_future"),
])
def test_u08_invalid_timestamps_block_without_false_complete_coverage(assess, small_frame, stamp, code):
    small_frame.loc[0, "SETTLEMENTDATE"] = stamp

    table, report = assess(small_frame)

    assert table is None and code in blocking_codes(report)
    if report.coverage is None:
        assert report.checks_skipped and all(report.checks_skipped.values())
    else:
        assert report.coverage.observed_row_count == 2
    # Independent numeric errors must not be hidden by a bad timestamp.
    small_frame.loc[0, "RRP"] = "bad"
    _, independent = assess(small_frame)
    assert "numeric_invalid" in blocking_codes(independent)


def test_u08_completed_month_includes_following_midnight(assess, small_frame):
    small_frame = small_frame.iloc[:1].copy()
    small_frame.loc[0, "SETTLEMENTDATE"] = "2026/12/01 00:00:00"

    table, report = assess(small_frame, retrieved_at=datetime(2026, 12, 1, tzinfo=MARKET))

    assert table is not None and not blocking_codes(report)
    assert len(table) == 8640 and report.coverage.full_month_assessment
    assert table.settlement_date.iloc[-1] == datetime(2026, 12, 1, tzinfo=MARKET)


@pytest.mark.parametrize("field", ["RRP", "TOTALDEMAND"])
@pytest.mark.parametrize("value,expected", [
    ("50.25", 50.25), ("-20", -20.0), ("1e2", 100.0), ("50.123456", 50.123456),
    ("", None), (" \t ", None),
])
def test_u09_finite_numeric_strings_and_blank_only_nulls(assess, small_frame, field, value, expected):
    small_frame[field] = value
    output = "rrp" if field == "RRP" else "total_demand"

    table, report = assess(small_frame)

    assert table is not None and not blocking_codes(report)
    assert str(table[output].dtype) == "float64"
    observed_values = table.loc[table.settlement_date.isin([market_time(minute=5), market_time(minute=15)]), output]
    if expected is None:
        assert observed_values.isna().all()
        assert ("null_rrp" if field == "RRP" else "null_total_demand") in {f.code for f in report.findings}
    else:
        assert observed_values.tolist() == [expected, expected]
    assert report.coverage.expected_interval_count == 3


@pytest.mark.parametrize("field", ["RRP", "TOTALDEMAND"])
@pytest.mark.parametrize("value", ["bad", "NULL", "NA", "NaN", "inf", "-Infinity", "1e999"])
def test_u09_invalid_and_nonfinite_text_is_not_null(assess, small_frame, field, value):
    small_frame.loc[0, field] = value

    table, report = assess(small_frame)

    assert table is None and "numeric_invalid" in blocking_codes(report)
    assert report.coverage is not None and report.coverage.missing_intervals == (market_time(minute=10),)


def test_u09_diagnostic_samples_do_not_truncate_affected_counts(assess, small_frame):
    frame = pd.concat([small_frame.iloc[:1]] * 7, ignore_index=True)
    frame["SETTLEMENTDATE"] = [f"2026/11/01 00:{5 * n:02d}:00" for n in range(1, 8)]
    frame["RRP"] = "bad"

    table, report = assess(frame)

    assert table is None
    findings = [f for f in report.findings if f.code == "numeric_invalid"]
    assert sum(f.affected_count for f in findings) == 7
    for finding in findings:
        examples = finding.details.get("examples", [])
        assert len(examples) <= 5
        assert all("data_row" in item for item in examples)


@pytest.mark.parametrize("variant", ["identical", "conflicting", "distinct"])
def test_u10_duplicate_keys_block_without_repair(assess, small_frame, variant):
    frame = pd.concat([small_frame.iloc[:1]] * 2, ignore_index=True)
    if variant == "conflicting":
        frame.loc[1, "RRP"] = "75"
    elif variant == "distinct":
        frame.loc[1, "SETTLEMENTDATE"] = "2026/11/01 00:10:00"

    table, report = assess(frame)

    if variant == "distinct":
        assert table is not None and "duplicate_key" not in blocking_codes(report)
    else:
        assert table is None
        finding = next(f for f in report.findings if f.code == "duplicate_key")
        assert finding.blocks_publication and finding.affected_count == 1
        assert report.coverage.unique_interval_count == 1


@pytest.mark.parametrize("error_type", [FileNotFoundError, PermissionError])
def test_u12_unreadable_selected_payload_reports_skip_without_fallback(monkeypatch, source_record, error_type):
    error = error_type("selected payload cannot be read")

    def read(path):
        raise error

    monkeypatch.setattr(validation, "read_month_payload", read)

    table, report = validation.prepare_month(source_record(), validation_id="V-unreadable",
                                              validated_at=datetime(2026, 11, 9, tzinfo=UTC))

    assert table is None and report.status == "skipped"
    assert "payload_read_error" in blocking_codes(report)
    assert report.source.request_id == "Q1"
