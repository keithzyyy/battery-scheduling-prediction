"""V01-V05: input acceptance, rejection and preservation."""

from copy import deepcopy

import pytest

from src.ingestion import validate_ingestion_inputs


@pytest.mark.parametrize("region", ["NSW1", "QLD1", "SA1", "TAS1", "VIC1"])
@pytest.mark.parametrize("months", [["2026-09"], ["2026-09", "2026-10"], ["2026-10", "2026-09"]])
def test_v01_valid_inputs_are_preserved(months, region):
    original = months.copy()

    result = validate_ingestion_inputs(months, region)

    assert result is None
    assert months == original


@pytest.mark.parametrize("months,region", [
    ([], "VIC1"), (["2026-09"] * 2, "VIC1"),
    (["2026-09"], "VIC"), (["2026-09"], "vic1"), (["2026-09"], ""),
])
def test_v02_invalid_values_are_rejected_without_mutation(months, region):
    original = deepcopy(months)

    with pytest.raises(ValueError):
        validate_ingestion_inputs(months, region)

    assert months == original


@pytest.mark.parametrize("months,region", [
    (None, "VIC1"), ("2026-09", "VIC1"), (("2026-09",), "VIC1"),
    ([None], "VIC1"), ([202609], "VIC1"), (["2026-09"], None), (["2026-09"], 1),
])
def test_v03_invalid_types_are_rejected_without_mutation(months, region):
    original = deepcopy(months)

    with pytest.raises(TypeError):
        validate_ingestion_inputs(months, region)

    assert months == original


@pytest.mark.parametrize("month", [
    "2026-9", "26-09", "2026-00", "2026-13", "0000-01", "10000-01", " 2026-09", "2026-09 ",
])
def test_v04_month_format_and_calendar_are_strict(month):
    months = [month]

    with pytest.raises(ValueError):
        validate_ingestion_inputs(months, "VIC1")

    assert months == [month]


@pytest.mark.parametrize("month", ["0001-01", "9999-12"])
def test_v05_calendar_boundaries_and_future_months_are_allowed(month):
    months = [month]

    result = validate_ingestion_inputs(months, "VIC1")

    assert result is None
    assert months == [month]
