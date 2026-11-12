"""C01-C02: discover independent schema-1 artifacts, without retrieving data."""

from datetime import timedelta
from pathlib import Path

import pytest

from src.validation import discover_saved_payloads, select_latest_payload
from ..conftest import RECEIVED, assert_preserved, file_snapshot, read_json, write_json


@pytest.mark.parametrize("run_status", ["succeeded", "partial", "in_progress"])
def test_c01_saved_requests_are_eligible_regardless_of_run_completeness(saved_source_factory, run_status):
    arranged = saved_source_factory(run_status=run_status)
    before = file_snapshot(arranged.raw)

    candidates = discover_saved_payloads(arranged.raw)

    assert len(candidates) == 1
    source = candidates[0]
    request = arranged.manifest["requests"][0]
    assert source.run_id == arranged.manifest["run_id"] and source.request_id == request["request_id"]
    assert source.month == "2026-11" and source.region == "VIC1"
    assert source.manifest_path.resolve() == arranged.manifest_path.resolve()
    assert source.payload_path.resolve() == arranged.payloads["2026-11"].resolve()
    assert source.retrieved_at == RECEIVED and source.byte_count == len(source.payload_path.read_bytes())
    assert_preserved(before)


def test_c01_newer_saved_wins_even_if_later_failed_or_selected_file_absent(saved_source_factory):
    old = saved_source_factory(run_id="R1")
    newer = saved_source_factory(old.raw, run_id="R2", received=RECEIVED + timedelta(days=1))
    saved_source_factory(old.raw, run_id="R3", received=RECEIVED + timedelta(days=2), status="failed")
    saved_source_factory(old.raw, run_id="R4", received=RECEIVED + timedelta(days=3), status="in_progress", run_status="in_progress")
    newer.payloads["2026-11"].unlink()  # Arrange a broken saved reference; do not hide it at discovery.
    before = file_snapshot(old.raw)

    candidates = discover_saved_payloads(old.raw)
    selected, tied = select_latest_payload(candidates, "2026-11", "VIC1")

    assert {s.run_id for s in candidates} == {"R1", "R2"}
    assert selected.run_id == "R2" and not tied
    assert not selected.payload_path.exists()
    assert_preserved(before)


@pytest.mark.parametrize("problem", ["json", "schema", "missing_receipt", "naive_receipt", "bad_receipt",
                                    "wrong_region", "missing_payload_reference", "access"])
def test_c02_uninterpretable_manifest_is_fatal_with_context(saved_source_factory, monkeypatch, problem):
    arranged = saved_source_factory()
    data = read_json(arranged.manifest_path)
    request = data["requests"][0]
    known = OSError("synthetic manifest access failure")
    if problem == "json":
        arranged.manifest_path.write_text("{broken", encoding="utf-8")
    elif problem == "schema":
        data["schema_version"] = 999
    elif problem == "missing_receipt":
        request.pop("response_received_at")
    elif problem == "naive_receipt":
        request["response_received_at"] = "2026-11-08T00:20:00"
    elif problem == "bad_receipt":
        request["response_received_at"] = "not a date"
    elif problem == "wrong_region":
        request["region"] = "NSW1"
    elif problem == "missing_payload_reference":
        request["payload_path"] = None
    elif problem == "access":
        original = Path.read_text

        def read(path, *args, **kwargs):
            if path == arranged.manifest_path:
                raise known
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read)
    if problem not in {"json", "access"}:
        write_json(arranged.manifest_path, data)
    before = file_snapshot(arranged.raw)

    with pytest.raises(Exception) as caught:
        discover_saved_payloads(arranged.raw)

    diagnostics = str(caught.value) + " ".join(getattr(caught.value, "__notes__", []))
    assert "manifest" in diagnostics.lower() or str(arranged.manifest_path) in diagnostics
    assert_preserved(before)
