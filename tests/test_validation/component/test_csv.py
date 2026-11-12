"""C03: literal CSV parsing and malformed-record boundaries on real files."""

from datetime import UTC, datetime

import pytest

from src.validation import prepare_month, read_month_payload
from ..conftest import HEADERS, csv_bytes


@pytest.mark.parametrize("bom", [False, True])
def test_c03_literals_bom_and_empty_lines_are_preserved(tmp_path, bom):
    rows = [["VIC1", "2026/11/01 00:05:00", "  ", "NULL", "TRADE"],
            ["VIC1", "2026/11/01 00:10:00", "NaN", "", "TRADE"]]
    payload = csv_bytes(rows, bom=bom).replace(b"\r\n", b"\r\n\r\n")
    path = tmp_path / "source.csv"
    path.write_bytes(payload)

    frame = read_month_payload(path)

    assert frame.columns.tolist() == HEADERS
    assert frame.values.tolist() == rows
    assert not frame.isna().any().any()
    assert path.read_bytes() == payload


def test_c03_duplicate_headers_remain_visible(tmp_path):
    path = tmp_path / "source.csv"
    payload = csv_bytes([["VIC1", "2026/11/01 00:05:00", "100", "50", "51"]],
                        headers=["REGION", "SETTLEMENTDATE", "TOTALDEMAND", "RRP", "RRP"])
    path.write_bytes(payload)

    frame = read_month_payload(path)

    assert frame.columns.tolist().count("RRP") == 2
    assert path.read_bytes() == payload


@pytest.mark.parametrize("record", [
    b"VIC1,2026/11/01 00:05:00,100,50\r\n",
    b"VIC1,2026/11/01 00:05:00,100,50,TRADE,extra\r\n",
    b'VIC1,"unterminated,100,50,TRADE\r\n',
])
def test_c03_malformed_quotes_or_width_raise_without_repair(tmp_path, record):
    path = tmp_path / "source.csv"
    payload = (",".join(HEADERS) + "\r\n").encode() + record
    path.write_bytes(payload)

    with pytest.raises(Exception):
        read_month_payload(path)

    assert path.read_bytes() == payload


@pytest.mark.parametrize("payload", [b"", csv_bytes([])])
def test_c03_empty_or_header_only_cannot_be_published(tmp_path, source_record, payload):
    path = tmp_path / "source.csv"
    path.write_bytes(payload)

    table, report = prepare_month(source_record(payload_path=path), validation_id="V-empty",
                                   validated_at=datetime(2026, 11, 9, tzinfo=UTC))

    assert table is None and any(f.blocks_publication for f in report.findings)
    assert path.read_bytes() == payload
