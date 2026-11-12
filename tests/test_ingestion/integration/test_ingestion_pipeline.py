"""I01-I07: real config, logging and files, with only HTTP replaced."""

from datetime import datetime, timedelta
import json
from pathlib import Path

import pytest
import requests

from entrypoint.ingestion import main


P_A = b"REGION,RRP\r\nVIC1,12.50\r\n"
P_B = b"REGION,RRP\r\nVIC1,-5.00\r\n"


def assert_execution_logs(root, outcome, count=1):
    """Check lifecycle artifacts without freezing diagnostic wording or names."""
    logs = list((root / "logs").glob("*.log"))
    assert len(logs) == count
    assert all(path.name.endswith(f".{outcome}.log") for path in logs)


def assert_saved_manifest(root, result):
    """Compare the persisted public schema directly, without the production converter."""
    run = root / "data" / "raw" / result.run_id
    document = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    expected = {
        "schema_version": 1, "run_id": result.run_id, "region": result.region,
        "requested_months": list(result.requested_months), "status": result.status,
        "started_at": result.started_at.isoformat(),
        "finished_at": result.finished_at.isoformat(),
    }
    for key, value in expected.items():
        assert document[key] == value
    assert datetime.fromisoformat(document["started_at"]).utcoffset() == timedelta(0)
    assert datetime.fromisoformat(document["finished_at"]).utcoffset() == timedelta(0)
    assert len(document["requests"]) == len(result.requests)
    assert len({item["request_id"] for item in document["requests"]}) == len(result.requests)
    for item, record in zip(document["requests"], result.requests, strict=True):
        for field in (
            "request_id", "month", "region", "url", "status", "http_status",
            "payload_path", "byte_count", "failure_stage", "error_type", "error_message",
        ):
            assert item[field] == getattr(record, field)
        for field in ("started_at", "response_received_at", "finished_at"):
            value = getattr(record, field)
            assert item[field] == (None if value is None else value.isoformat())
            if item[field] is not None:
                assert datetime.fromisoformat(item[field]).utcoffset() == timedelta(0)
        if record.status == "saved":
            relative = Path(item["payload_path"])
            assert not relative.is_absolute()
            payload = (run / relative).resolve()
            assert payload.is_relative_to(run.resolve())
            assert len(payload.read_bytes()) == item["byte_count"]
        else:
            assert item["payload_path"] is item["byte_count"] is None
    return run, document


def test_i01_two_months_produce_consistent_artifacts(project_factory, http_stub, response_factory):
    project = project_factory()
    original_config = project.config_path.read_bytes()
    expected_urls = [
        http_stub.add(month, response_factory(200, body))
        for month, body in zip(project.config["ingestion"]["months"], [P_A, P_B], strict=True)
    ]

    result = main(project_root=project.root)

    assert result.status == "succeeded"
    run, document = assert_saved_manifest(project.root, result)
    assert document["requested_months"] == ["2026-09", "2026-10"]
    assert [call[0] for call in http_stub.calls] == expected_urls
    assert [item["url"] for item in document["requests"]] == expected_urls
    for item, expected in zip(document["requests"], [P_A, P_B], strict=True):
        assert item["status"] == "saved" and item["http_status"] == 200
        assert (run / item["payload_path"]).read_bytes() == expected
        assert item["failure_stage"] is item["error_type"] is item["error_message"] is None
    assert len(list((run / "payloads").iterdir())) == 2
    assert project.config_path.read_bytes() == original_config
    assert_execution_logs(project.root, "success")


@pytest.mark.parametrize("failure_kind", ["http", "network"])
def test_i02_failed_middle_month_keeps_both_successes(
    project_factory, default_config, http_stub, response_factory, failure_kind,
):
    months = ["2026-08", "2026-09", "2026-10"]
    default_config["ingestion"]["months"] = months
    project = project_factory(default_config)
    failure = response_factory(404) if failure_kind == "http" else requests.Timeout("controlled failure")
    expected_urls = [
        http_stub.add(month, outcome)
        for month, outcome in zip(
            months, [response_factory(200, P_A), failure, response_factory(200, P_B)], strict=True,
        )
    ]

    result = main(project_root=project.root)

    assert result.status == "partial"
    run, document = assert_saved_manifest(project.root, result)
    assert [call[0] for call in http_stub.calls] == expected_urls
    assert [item["status"] for item in document["requests"]] == ["saved", "failed", "saved"]
    failed = document["requests"][1]
    assert failed["failure_stage"] == "download"
    assert failed["http_status"] == (404 if failure_kind == "http" else None)
    assert (failed["response_received_at"] is not None) == (failure_kind == "http")
    assert failed["error_type"] and failed["error_message"]
    assert (run / document["requests"][0]["payload_path"]).read_bytes() == P_A
    assert (run / document["requests"][2]["payload_path"]).read_bytes() == P_B
    assert len(list((run / "payloads").iterdir())) == 2
    assert_execution_logs(project.root, "success")


def test_i03_all_failed_months_still_complete_execution(project_factory, http_stub, response_factory):
    project = project_factory()
    http_stub.add("2026-09", response_factory(503))
    http_stub.add("2026-10", requests.ConnectionError("controlled failure"))

    result = main(project_root=project.root)

    assert result.status == "failed"
    run, document = assert_saved_manifest(project.root, result)
    assert len(http_stub.calls) == 2
    assert [item["status"] for item in document["requests"]] == ["failed", "failed"]
    assert list((run / "payloads").iterdir()) == []
    assert_execution_logs(project.root, "success")


def test_i04_invalid_region_raises_inside_execution(project_factory, default_config, http_stub):
    default_config["ingestion"]["region"] = "VIC"
    project = project_factory(default_config)

    with pytest.raises(ValueError):
        main(project_root=project.root)

    assert http_stub.calls == []
    assert not (project.root / "data" / "raw").exists()
    assert_execution_logs(project.root, "error")


def test_i05_invalid_logging_level_prevents_execution(project_factory, default_config, http_stub):
    default_config["logging"]["level"] = "unknown"
    project = project_factory(default_config)

    with pytest.raises(ValueError) as caught:
        main(project_root=project.root)

    assert "logging.level" in str(caught.value)
    assert http_stub.calls == []
    assert not (project.root / "data" / "raw").exists()
    assert not (project.root / "logs").exists()


def test_i06_identical_downloads_are_retained_in_distinct_runs(project_factory, http_stub, response_factory):
    project = project_factory()
    for month in project.config["ingestion"]["months"]:
        http_stub.add(month, response_factory(200, P_A))
    first = main(project_root=project.root)
    first_run, first_json = assert_saved_manifest(project.root, first)
    original_files = {
        path.relative_to(first_run): path.read_bytes()
        for path in first_run.rglob('*') if path.is_file()
    }

    second = main(project_root=project.root)

    second_run, second_json = assert_saved_manifest(project.root, second)
    assert first.run_id != second.run_id
    assert first_run != second_run
    assert {
        path.relative_to(first_run): path.read_bytes()
        for path in first_run.rglob('*') if path.is_file()
    } == original_files
    for run, document in ((first_run, first_json), (second_run, second_json)):
        assert len(list((run / "payloads").iterdir())) == 2
        for item in document["requests"]:
            assert (run / item["payload_path"]).read_bytes() == P_A
    assert len(http_stub.calls) == 4
    assert_execution_logs(project.root, "success", count=2)


@pytest.mark.parametrize("body", [b"", b"<html>not CSV</html>", b"opaque\r\n\xff\x00"])
def test_i07_http_200_content_is_retained_without_validation(
    project_factory, default_config, http_stub, response_factory, body,
):
    default_config["ingestion"]["months"] = ["2026-09"]
    project = project_factory(default_config)
    http_stub.add("2026-09", response_factory(200, body))

    result = main(project_root=project.root)

    assert result.status == "succeeded"
    run, document = assert_saved_manifest(project.root, result)
    item = document["requests"][0]
    assert item["status"] == "saved" and item["http_status"] == 200
    assert (run / item["payload_path"]).read_bytes() == body
    assert item["byte_count"] == len(body)
    assert_execution_logs(project.root, "success")
