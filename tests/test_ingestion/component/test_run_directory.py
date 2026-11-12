"""D01-D03: real run-directory creation and existing-artifact protection."""

import pytest

from src.ingestion import create_run_directory


@pytest.mark.parametrize("root_exists", [False, True])
def test_d01_create_new_run_under_missing_or_existing_root(tmp_path, root_exists):
    root = tmp_path / "nested" / "raw"
    if root_exists:
        root.mkdir(parents=True)
        (root / "sentinel").write_bytes(b"keep me")

    result = create_run_directory(root, "new-run")

    assert result == root / "new-run"
    assert result.is_dir() and (result / "payloads").is_dir()
    if root_exists:
        assert (root / "sentinel").read_bytes() == b"keep me"


def test_d02_existing_run_is_not_reused_or_overwritten(tmp_path):
    root = tmp_path / "raw"
    existing = root / "existing-run"
    existing.mkdir(parents=True)
    sentinel = existing / "manifest.json"
    sentinel.write_bytes(b"original bytes")

    with pytest.raises(FileExistsError):
        create_run_directory(root, "existing-run")

    assert sentinel.read_bytes() == b"original bytes"
    assert list(existing.iterdir()) == [sentinel]


@pytest.mark.parametrize("run_id,error", [
    (None, TypeError), (123, TypeError), ("", ValueError), ("  ", ValueError),
    (".", ValueError), ("..", ValueError), ("../escape", ValueError),
    ("a/b", ValueError), ("a\\b", ValueError), ("/absolute", ValueError), ("C:\\outside", ValueError),
])
def test_d03_invalid_run_ids_have_no_setup_effects(tmp_path, run_id, error):
    root = tmp_path / "uncreated-root"

    with pytest.raises(error):
        create_run_directory(root, run_id)

    assert not root.exists()
    assert list(tmp_path.iterdir()) == []
