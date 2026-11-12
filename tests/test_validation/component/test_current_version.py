"""C04: only a consistent current reference defines an existing publication."""

import pytest

from src.validation import read_current_version
from ..conftest import assert_preserved, file_snapshot, write_json


def test_c04_resolve_documented_path_base_and_provenance(previous_publication_factory):
    old = previous_publication_factory()
    before = file_snapshot(old.output)

    version = read_current_version(old.output, "2026-10", "VIC1")

    assert version.validation_id == "V-old" and version.rules_version == "1"
    assert version.dataset_path == old.dataset_path and version.provenance_path == old.provenance_path
    assert version.report_path == old.report_path
    assert version.source.run_id == "R-old" and version.source.request_id == "Q-old"
    assert version.source.payload_path == (old.output / "../raw/R-old/payloads/Q-old.csv").resolve()
    assert_preserved(before)


@pytest.mark.parametrize("orphan", [False, True])
def test_c04_absent_reference_is_not_a_publication(tmp_path, orphan):
    output = tmp_path / "output"
    if orphan:
        (output / "datasets/2026-10-VIC1/versions/abandoned").mkdir(parents=True)
    before = set(output.rglob("*")) if output.exists() else set()

    current = read_current_version(output, "2026-10", "VIC1")

    assert current is None
    assert (set(output.rglob("*")) if output.exists() else set()) == before


@pytest.mark.parametrize("problem", ["json", "missing_provenance", "missing_dataset", "version", "month",
                                    "artifact_reference", "schema"])
def test_c04_broken_published_pair_is_fatal_not_unavailable(previous_publication_factory, problem):
    old = previous_publication_factory()
    if problem == "json":
        old.current.write_text("not json", encoding="utf-8")
    elif problem == "missing_provenance":
        old.provenance_path.unlink()
    elif problem == "missing_dataset":
        old.dataset_path.unlink()
    else:
        changes = {"version": ("validation_id", "different"), "month": ("month", "2026-11"),
                   "artifact_reference": ("dataset_path", "elsewhere.parquet"), "schema": ("schema_version", 99)}
        key, value = changes[problem]
        old.provenance[key] = value
        write_json(old.provenance_path, old.provenance)
    before = file_snapshot(old.output)

    with pytest.raises(Exception) as caught:
        read_current_version(old.output, "2026-10", "VIC1")

    context = str(caught.value) + " ".join(getattr(caught.value, "__notes__", []))
    assert any(word in context.lower() for word in ("current", "provenance", "version", "dataset", "publication"))
    assert_preserved(before)
