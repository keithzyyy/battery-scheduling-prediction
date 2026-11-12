"""Independent synthetic artifacts for the validation contract in section 5.

Fixture writers deliberately do not call production grid, normalization,
manifest conversion, or publication functions to construct expected state.
"""

import csv
import calendar
import io
import json
import os
from copy import deepcopy
from datetime import UTC, datetime, timedelta, timezone
from itertools import count
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
import requests
import yaml

from src.validation import SavedPayload


MARKET = timezone(timedelta(hours=10))
RECEIVED = datetime(2026, 11, 8, 0, 20, tzinfo=MARKET)
HEADERS = ["REGION", "SETTLEMENTDATE", "TOTALDEMAND", "RRP", "PERIODTYPE"]
OUTPUT_COLUMNS = {"region", "settlement_date", "total_demand", "rrp", "period_type"}


def market_time(day=1, minute=5, *, month=11, year=2026):
    return datetime(year, month, day, tzinfo=MARKET) + timedelta(minutes=minute)


def csv_bytes(rows, headers=None, *, bom=False):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\r\n")
    writer.writerow(HEADERS if headers is None else headers)
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8-sig" if bom else "utf-8")


def november_rows():
    return [
        ["VIC1", "2026/11/01 00:05:00", "100", "50", "TRADE"],
        ["VIC1", "2026/11/01 00:15:00", "101", "", "TRADE"],
    ]


def october_rows(first_price="50"):
    """Generate fixture rows with ordinary arithmetic, not the production grid."""
    start = datetime(2026, 10, 1)
    rows = []
    for slot in range(1, 31 * 24 * 12 + 1):
        stamp = start + timedelta(minutes=5 * slot)
        rows.append(["VIC1", stamp.strftime("%Y/%m/%d %H:%M:%S"), "100",
                     first_price if slot == 1 else "50", "TRADE"])
    return rows


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def file_snapshot(directory):
    """Capture bytes after arrangement so later deliberate fixtures aren't mutations."""
    return {path: path.read_bytes() for path in Path(directory).rglob("*") if path.is_file()}


def assert_preserved(snapshot):
    for path, payload in snapshot.items():
        assert path.read_bytes() == payload, str(path)


@pytest.fixture(autouse=True)
def block_live_http(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("Live HTTP is forbidden in validation contract tests.")

    monkeypatch.setattr(requests.sessions.Session, "request", blocked)


@pytest.fixture
def source_record():
    """Construct records in memory; these paths need not exist in unit tests."""
    def make(**changes):
        values = dict(month="2026-11", region="VIC1", run_id="R1", request_id="Q1",
                      url="https://fixture.invalid/202611.csv",
                      manifest_path=Path("raw/R1/manifest.json"),
                      payload_path=Path("raw/R1/payloads/Q1.csv"),
                      retrieved_at=RECEIVED.astimezone(UTC), byte_count=123)
        values.update(changes)
        return SavedPayload(**values)

    return make


@pytest.fixture
def small_frame():
    return pd.DataFrame(november_rows(), columns=HEADERS)


@pytest.fixture
def saved_source_factory(tmp_path):
    """Write the ingestion schema directly, allowing explicit request/run states."""
    sequence = count(1)

    def make(raw=None, *, run_id=None, requests=None, month="2026-11",
             body=None, received=RECEIVED, status="saved", run_status="partial",
             region="VIC1"):
        raw = tmp_path / "raw" if raw is None else Path(raw)
        run_id = run_id or f"R{next(sequence)}"
        directory = raw / run_id
        directory.mkdir(parents=True)
        specs = requests if requests is not None else [dict(
            month=month, body=csv_bytes(november_rows()) if body is None else body,
            received=received, status=status)]
        records, paths = [], {}
        for index, spec in enumerate(specs, 1):
            item = dict(spec)
            request_id = item.get("request_id", f"{run_id}-Q{index}")
            item_status = item.get("status", "saved")
            receipt = item.get("received", received).astimezone(UTC)
            stamp = receipt.isoformat()
            payload = item.get("body", csv_bytes(november_rows()))
            saved = item_status == "saved"
            relative = f"payloads/{request_id}.csv" if saved else None
            if saved:
                path = directory / relative
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(payload)
                paths[item["month"]] = path
            records.append(dict(
                request_id=request_id, month=item["month"], region=region,
                url=("https://www.aemo.com.au/aemo/data/nem/priceanddemand/"
                     f"PRICE_AND_DEMAND_{item['month'].replace('-', '')}_{region}.csv"),
                started_at=(receipt - timedelta(seconds=1)).isoformat(),
                response_received_at=stamp if saved else None,
                finished_at=None if item_status == "in_progress" else stamp,
                status=item_status, http_status=200 if saved else None,
                payload_path=relative, byte_count=len(payload) if saved else None,
                failure_stage="download" if item_status == "failed" else None,
                error_type="ConnectionError" if item_status == "failed" else None,
                error_message="synthetic failure" if item_status == "failed" else None,
            ))
        manifest = dict(schema_version=1, run_id=run_id, region=region,
                        requested_months=[r["month"] for r in records],
                        started_at=(received.astimezone(UTC) - timedelta(seconds=2)).isoformat(),
                        finished_at=None if run_status == "in_progress" else received.astimezone(UTC).isoformat(),
                        status=run_status, requests=records)
        manifest_path = directory / "manifest.json"
        write_json(manifest_path, manifest)
        return SimpleNamespace(raw=raw, directory=directory, manifest=manifest,
                               manifest_path=manifest_path, payloads=paths)

    return make


@pytest.fixture
def project_factory(tmp_path):
    sequence = count(1)

    def make(config=None):
        root = tmp_path / f"project-{next(sequence)}"
        root.mkdir()
        settings = deepcopy(config if config is not None else {
            "validation": {"months": ["2026-10", "2026-11", "2026-12"],
                           "region": "VIC1", "raw_data_directory": "data/raw",
                           "output_directory": "data/validation"},
            "logging": {"directory": "logs", "level": "INFO"},
        })
        config_path = root / "config.yml"
        config_path.write_text(yaml.safe_dump(settings), encoding="utf-8")
        return SimpleNamespace(root=root, config=settings, config_path=config_path,
                               raw=root / "data/raw", output=root / "data/validation",
                               logs=root / "logs")

    return make


@pytest.fixture
def base_scenario(project_factory, saved_source_factory):
    """Named scenario B: closed October, sparse ongoing November, unavailable December."""
    def make(*, november_price="50", months=None):
        project = project_factory()
        rows = november_rows()
        rows[0][3] = november_price
        saved_source_factory(project.raw, run_id="R1", requests=[
            dict(month="2026-10", body=csv_bytes(october_rows())),
            dict(month="2026-11", body=csv_bytes(rows)),
            dict(month="2026-12", status="failed"),
        ])
        if months is not None:
            project.config["validation"]["months"] = list(months)
            project.config_path.write_text(yaml.safe_dump(project.config), encoding="utf-8")
        return project

    return make


@pytest.fixture
def previous_publication_factory(tmp_path):
    """Seed publication independently; no production record conversion is used."""
    def make(output=None, *, month="2026-10", version="V-old"):
        output = (tmp_path / "output" if output is None else Path(output)).resolve()
        partition = output / "datasets" / f"{month}-VIC1"
        directory = partition / "versions" / version
        directory.mkdir(parents=True)
        report_path = output / "reports" / version / f"{month}-VIC1.json"
        created = "2026-11-07T15:00:00+00:00"

        def ref(path):
            return Path(os.path.relpath(path, output)).as_posix()

        source = dict(month=month, region="VIC1", run_id="R-old", request_id="Q-old",
                      url="https://fixture.invalid/old.csv", manifest_path="../raw/R-old/manifest.json",
                      payload_path="../raw/R-old/payloads/Q-old.csv",
                      retrieved_at="2026-11-07T14:20:00+00:00", byte_count=100)
        version_data = dict(validation_id=version, month=month, region="VIC1",
                            created_at=created, rules_version="1", source=source,
                            directory=ref(directory), dataset_path=ref(directory / "dataset.parquet"),
                            provenance_path=ref(directory / "provenance.json"), report_path=ref(report_path))
        year, month_number = map(int, month.split("-"))
        start = datetime(year, month_number, 1, tzinfo=MARKET)
        count_intervals = calendar.monthrange(year, month_number)[1] * 24 * 12
        timestamps = [start + timedelta(minutes=5 * n) for n in range(1, count_intervals + 1)]
        table = pd.DataFrame(dict(region=["VIC1"] * count_intervals, settlement_date=timestamps,
                                  total_demand=[100.0] * count_intervals, rrp=[40.0] * count_intervals,
                                  period_type=["TRADE"] * count_intervals))
        table.to_parquet(directory / "dataset.parquet", engine="pyarrow", index=False, compression="snappy")
        provenance = dict(schema_version=1, **version_data, market_timezone="UTC+10",
                          interval_minutes=5, interval_label="end")
        write_json(directory / "provenance.json", provenance)
        coverage = dict(grid_start=timestamps[0].isoformat(), grid_end=timestamps[-1].isoformat(),
                        full_month_assessment=True, observed_min=timestamps[0].isoformat(),
                        observed_max=timestamps[-1].isoformat(),
                        retrieval_lag_seconds=(datetime.fromisoformat(source["retrieved_at"]) - timestamps[-1]).total_seconds(),
                        observed_row_count=count_intervals, unique_interval_count=count_intervals,
                        expected_interval_count=count_intervals, missing_interval_count=0, missing_intervals=[],
                        out_of_range_count=0, source_null_rrp_count=0, source_null_rrp_intervals=[],
                        source_null_total_demand_count=0, source_null_total_demand_intervals=[])
        report = dict(schema_version=1, validation_id=version, month=month, region="VIC1",
                      validated_at=created, finished_at=created, rules_version="1", status="published",
                      source=source, selection_candidates=[], findings=[], coverage=coverage,
                      checks_performed=[], checks_skipped={}, previous_version=None,
                      output_version=version_data)
        write_json(report_path, report)
        write_json(partition / "current.json", {"version": version})
        return SimpleNamespace(output=output, partition=partition, directory=directory,
                               current=partition / "current.json", provenance=provenance,
                               provenance_path=directory / "provenance.json", report_path=report_path,
                               dataset_path=directory / "dataset.parquet", version=version)

    return make
