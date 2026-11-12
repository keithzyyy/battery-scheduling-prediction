"""W01-W08: generic writer guarantees, independent of ingestion fixtures."""

from copy import deepcopy
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

import src.utils.file_utils as file_utils


NEW_BYTES = b"new content\r\n\xff\x00"
OLD_JSON = b'{"old": true}\n'


def write_example(kind, destination):
    """Use the public writer under test, with a small representable payload."""
    if kind == "raw":
        return file_utils.write_bytes_atomic(destination, NEW_BYTES)
    return file_utils.write_json_atomic(destination, {"message": "new", "missing": None})


def assert_new_content(kind, destination):
    if kind == "raw":
        assert destination.read_bytes() == NEW_BYTES
    else:
        assert json.loads(destination.read_text(encoding="utf-8")) == {"message": "new", "missing": None}


@pytest.mark.parametrize("payload", [b"REGION,RRP\r\nVIC1,12.50\r\n", b"", b"line\r\n\xff\x00"])
def test_w01_raw_bytes_are_published_unchanged(tmp_path, payload):
    destination = tmp_path / "raw.csv"

    result = file_utils.write_bytes_atomic(destination, payload)

    assert result is None
    assert destination.read_bytes() == payload


def test_w02_raw_destination_is_never_overwritten(tmp_path):
    destination = tmp_path / "raw.csv"
    destination.write_bytes(b"original")

    with pytest.raises(FileExistsError):
        file_utils.write_bytes_atomic(destination, b"replacement")

    assert destination.read_bytes() == b"original"


@pytest.mark.parametrize("payload", ["not bytes", bytearray(b"mutable"), None])
@pytest.mark.parametrize("existing", [False, True])
def test_w02_non_bytes_input_does_not_change_destination(tmp_path, payload, existing):
    destination = tmp_path / "raw.csv"
    if existing:
        destination.write_bytes(b"original")

    with pytest.raises(TypeError):
        file_utils.write_bytes_atomic(destination, payload)

    if existing:
        assert destination.read_bytes() == b"original"
    else:
        assert not destination.exists()


@pytest.mark.parametrize("existing", [False, True])
def test_w03_json_publication_preserves_values_and_input(tmp_path, existing):
    destination = tmp_path / "manifest.json"
    if existing:
        destination.write_bytes(OLD_JSON)
    data = {"nested": {"label": "\u96fb\u6c17", "values": [1, 2.5, True, False, None]}}
    original = deepcopy(data)

    result = file_utils.write_json_atomic(destination, data)

    assert result is None
    assert json.loads(destination.read_text(encoding="utf-8")) == data
    assert data == original


@pytest.mark.parametrize("kind", ["object", "set", "nan", "infinity", "circular"])
@pytest.mark.parametrize("existing", [False, True])
def test_w04_non_json_values_cannot_replace_a_destination(tmp_path, kind, existing):
    destination = tmp_path / "manifest.json"
    if existing:
        destination.write_bytes(OLD_JSON)
    values = {"object": object(), "set": {1}, "nan": float("nan"), "infinity": float("inf")}
    data = {"value": values.get(kind)}
    if kind == "circular":
        data["value"] = data

    # The contract promises serialization rejection, without fixing its class.
    with pytest.raises(Exception):
        file_utils.write_json_atomic(destination, data)

    if existing:
        assert destination.read_bytes() == OLD_JSON
    else:
        assert not destination.exists()


@pytest.mark.parametrize("kind", ["raw", "json"])
@pytest.mark.parametrize("stage", ["staging", "publication"])
def test_w05_pre_publication_failures_protect_destination(tmp_path, monkeypatch, kind, stage):
    destination = tmp_path / "artifact"
    if kind == "json":
        destination.write_bytes(OLD_JSON)
    failure = OSError(f"controlled {stage} failure")
    # Fault hooks use the current OS boundaries; assertions concern the public
    # destination and error guarantees, not which atomic algorithm is chosen.
    operation = "fsync" if stage == "staging" else ("link" if kind == "raw" else "replace")
    monkeypatch.setattr(file_utils.os, operation, Mock(side_effect=failure))

    with pytest.raises(OSError) as caught:
        write_example(kind, destination)

    assert caught.value is failure
    if kind == "raw":
        assert not destination.exists()
    else:
        assert destination.read_bytes() == OLD_JSON


@pytest.mark.parametrize("kind", ["raw", "json"])
def test_w06_destination_has_complete_old_or_new_content(tmp_path, monkeypatch, kind):
    destination = tmp_path / "artifact"
    if kind == "json":
        destination.write_bytes(OLD_JSON)
    operation = "link" if kind == "raw" else "replace"
    publish = getattr(file_utils.os, operation)
    observed = []

    def inspect_before_publication(source, target, *args, **kwargs):
        assert Path(target) == destination
        observed.append(True)
        if kind == "raw":
            assert not destination.exists()
        else:
            assert destination.read_bytes() == OLD_JSON
        return publish(source, target, *args, **kwargs)

    monkeypatch.setattr(file_utils.os, operation, inspect_before_publication)

    write_example(kind, destination)

    assert observed  # Ensure the controlled pre-publication observation ran.
    assert_new_content(kind, destination)


@pytest.mark.parametrize("kind", ["raw", "json"])
@pytest.mark.parametrize("publication_fails", [False, True])
@pytest.mark.parametrize("diagnostic_fails", [False, True])
def test_w07_cleanup_and_diagnostic_failures_preserve_publication_outcome(
    tmp_path, monkeypatch, kind, publication_fails, diagnostic_fails,
):
    destination = tmp_path / "artifact"
    if kind == "json":
        destination.write_bytes(OLD_JSON)
    failure = OSError("controlled publication failure")
    if publication_fails:
        operation = "link" if kind == "raw" else "replace"
        monkeypatch.setattr(file_utils.os, operation, Mock(side_effect=failure))
    unlink = Path.unlink
    cleanup_attempts = []

    def failed_cleanup(path, *args, **kwargs):
        if path.parent == tmp_path and path != destination:
            cleanup_attempts.append(path)
            raise OSError("controlled cleanup failure")
        return unlink(path, *args, **kwargs)

    diagnostic = Mock(side_effect=RuntimeError("broken warning handler") if diagnostic_fails else None)
    monkeypatch.setattr(Path, "unlink", failed_cleanup)
    monkeypatch.setattr(file_utils.logger, "warning", diagnostic)

    if publication_fails:
        with pytest.raises(OSError) as caught:
            write_example(kind, destination)
        assert caught.value is failure
        if kind == "raw":
            assert not destination.exists()
        else:
            assert destination.read_bytes() == OLD_JSON
    else:
        assert write_example(kind, destination) is None
        assert_new_content(kind, destination)

    assert cleanup_attempts and diagnostic.called
    # Leftover temporary names are permitted when cleanup itself failed.


@pytest.mark.parametrize("kind", ["raw", "json"])
def test_w08_writers_require_an_existing_parent(tmp_path, kind):
    parent = tmp_path / "missing"
    destination = parent / "artifact"

    with pytest.raises(OSError):
        write_example(kind, destination)

    assert not parent.exists()
    assert not destination.exists()
