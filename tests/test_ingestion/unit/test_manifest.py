"""M01-M03: manifest schema, independence and publication boundary."""

from copy import deepcopy
import json
from unittest.mock import Mock

import pytest

import src.ingestion as ingestion


def test_m01_in_progress_manifest_has_explicit_unavailable_fields(manifest_factory):
    manifest = manifest_factory(["in_progress"])
    original = deepcopy(manifest)

    result = ingestion.manifest_to_dict(manifest)

    assert result == {
        "schema_version": 1,
        "run_id": manifest.run_id,
        "region": "VIC1",
        "requested_months": ["2026-09", "2026-10"],
        "started_at": "2026-11-10T01:00:00+00:00",
        "finished_at": None,
        "status": "in_progress",
        "requests": [{
            "request_id": "fixture-request-0",
            "month": "2026-09",
            "region": "VIC1",
            "url": "https://www.aemo.com.au/aemo/data/nem/priceanddemand/PRICE_AND_DEMAND_202609_VIC1.csv",
            "started_at": "2026-11-10T01:00:01+00:00",
            "response_received_at": None,
            "finished_at": None,
            "status": "in_progress",
            "http_status": None,
            "payload_path": None,
            "byte_count": None,
            "failure_stage": None,
            "error_type": None,
            "error_message": None,
        }],
    }
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert manifest == original


def test_m01_completed_manifest_keeps_saved_and_failed_information(manifest_factory):
    manifest = manifest_factory(["saved", "failed"], complete=True)
    original = deepcopy(manifest)

    result = ingestion.manifest_to_dict(manifest)

    assert result["status"] == "partial"
    assert result["finished_at"] == "2026-11-10T01:03:00+00:00"
    assert result["requested_months"] == ["2026-09", "2026-10"]
    first, second = result["requests"]
    assert (first["month"], second["month"]) == ("2026-09", "2026-10")
    assert (first["status"], first["http_status"], first["byte_count"]) == ("saved", 200, 3)
    assert first["payload_path"] == "payloads/fixture-request-0.csv"
    assert first["response_received_at"] == "2026-11-10T01:01:00+00:00"
    assert first["failure_stage"] is first["error_type"] is first["error_message"] is None
    assert (second["status"], second["failure_stage"], second["error_type"], second["error_message"]) == (
        "failed", "download", "Timeout", "fixture timeout",
    )
    assert (
        second["payload_path"] is second["byte_count"]
        is second["http_status"] is second["response_received_at"] is None
    )
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert manifest == original


def test_m02_returned_containers_are_independent(manifest_factory):
    manifest = manifest_factory(["saved"])
    original = deepcopy(manifest)
    result = ingestion.manifest_to_dict(manifest)

    result["requested_months"].append("9999-12")
    result["requests"][0]["month"] = "replacement"
    result["requests"].append({})
    result["requests"].pop(0)

    assert manifest == original


@pytest.mark.parametrize("fails", [False, True])
def test_m03_publication_boundary_preserves_manifest_and_errors(monkeypatch, tmp_path, manifest_factory, fails):
    manifest = manifest_factory(["saved", "failed"], complete=True)
    original = deepcopy(manifest)
    error = OSError("controlled JSON write failure")
    writer = Mock(side_effect=error if fails else None)
    monkeypatch.setattr(ingestion, "write_json_atomic", writer)
    destination = tmp_path / "manifest.json"

    if fails:
        with pytest.raises(OSError) as caught:
            ingestion.persist_manifest(manifest, destination)
        assert caught.value is error
    else:
        assert ingestion.persist_manifest(manifest, destination) is None

    writer.assert_called_once()
    path, data = writer.call_args.args
    assert path == destination
    assert data["run_id"] == manifest.run_id
    assert data["status"] == "partial"
    assert [item["status"] for item in data["requests"]] == ["saved", "failed"]
    assert manifest == original
