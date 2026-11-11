"""H01-H04: the HTTP helper exposes responses and transport failures."""

import pytest
import requests

from src.ingestion import request_aemo_data


URL = "https://www.aemo.com.au/aemo/data/nem/priceanddemand/PRICE_AND_DEMAND_202609_VIC1.csv"


@pytest.mark.parametrize("timeout", [None, (1.0, 2.0)])
def test_h01_url_and_timeout_are_forwarded(http_stub, response_factory, timeout):
    response = response_factory(url=URL)
    http_stub.add("2026-09", response)
    kwargs = {} if timeout is None else {"timeout": timeout}

    result = request_aemo_data(2026, 9, "VIC1", **kwargs)

    assert result is response
    assert http_stub.calls == [(URL, (10.0, 60.0) if timeout is None else timeout)]


@pytest.mark.parametrize("status", [200, 204, 404, 503])
@pytest.mark.parametrize("body", [b"REGION,RRP\r\nVIC1,12.50\r\n", b"<html>not CSV</html>"])
def test_h02_response_status_and_body_are_unparsed(http_stub, response_factory, status, body):
    response = response_factory(status, body, URL)
    http_stub.add("2026-09", response)

    result = request_aemo_data(2026, 9, "VIC1")

    assert result is response
    assert result.status_code == status
    assert result.content == body
    assert len(http_stub.calls) == 1


@pytest.mark.parametrize("error_type", [requests.Timeout, requests.ConnectionError])
def test_h03_network_exception_propagates_without_retry(http_stub, error_type):
    error = error_type("controlled transport failure")
    http_stub.add("2026-09", error)

    with pytest.raises(error_type) as caught:
        request_aemo_data(2026, 9, "VIC1")

    assert caught.value is error
    assert len(http_stub.calls) == 1


@pytest.mark.parametrize("year,month,region", [
    ("2026", 9, "VIC1"), (2026, None, "VIC1"), (0, 9, "VIC1"),
    (2026, 0, "VIC1"), (2026, 13, "VIC1"), (2026, 9, "VIC"),
])
def test_h04_invalid_inputs_never_reach_http(http_stub, year, month, region):
    # The helper contract promises input rejection, not every exact error class.
    with pytest.raises((TypeError, ValueError)):
        request_aemo_data(year, month, region)

    assert http_stub.calls == []
