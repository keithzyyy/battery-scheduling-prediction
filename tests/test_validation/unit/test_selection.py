"""U01: latest eligible snapshot selection, independent of naming and order."""

from copy import deepcopy
from datetime import timedelta

import pytest

from src.validation import select_latest_payload
from ..conftest import RECEIVED


@pytest.mark.parametrize("arrangement", ["none", "one", "newer", "tie"])
def test_u01_latest_selection_and_input_preservation(source_record, arrangement):
    old = source_record(run_id="Z-old", request_id="Z-old")
    new = source_record(run_id="A-new", request_id="A-new",
                        retrieved_at=RECEIVED + timedelta(days=1))
    tied = source_record(run_id="B-tied", request_id="B-tied", retrieved_at=new.retrieved_at)
    unrelated = source_record(month="2026-10", request_id="other")
    other_region = source_record(region="NSW1", request_id="other-region",
                                  retrieved_at=RECEIVED + timedelta(days=2))
    candidates = {"none": [unrelated], "one": [old, unrelated],
                  "newer": [new, unrelated, old], "tie": [tied, old, new]}[arrangement]
    candidates.append(other_region)
    before = deepcopy(candidates)

    selected, ambiguous = select_latest_payload(candidates, "2026-11", "VIC1")

    assert candidates == before
    if arrangement == "none":
        assert selected is None and not ambiguous
    elif arrangement == "tie":
        assert selected is None
        assert {r.request_id for r in ambiguous} == {"A-new", "B-tied"}
    else:
        assert selected == (old if arrangement == "one" else new)
        assert not ambiguous
