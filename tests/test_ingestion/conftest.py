"""Isolated inputs and HTTP boundaries for the ingestion contract tests."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from itertools import count
from types import SimpleNamespace

import pytest
import requests
import yaml

from src.ingestion import RunManifest


def monthly_url(month, region="VIC1"):
    """Build fixture URLs independently of the production URL constant."""
    return (
        "https://www.aemo.com.au/aemo/data/nem/priceanddemand/"
        f"PRICE_AND_DEMAND_{month.replace('-', '')}_{region}.csv"
    )


@pytest.fixture(autouse=True)
def block_live_http(monkeypatch):
    """Make accidental Requests network access fail before opening a connection."""
    def blocked(*args, **kwargs):
        pytest.fail("Live HTTP is forbidden in ingestion contract tests.")

    monkeypatch.setattr(requests.sessions.Session, "request", blocked)


@pytest.fixture
def default_config():
    """Return fresh settings; no test reads the repository's config.yml."""
    return {
        "ingestion": {
            "months": ["2026-09", "2026-10"],
            "region": "VIC1",
            "raw_data_directory": "data/raw",
        },
        "logging": {"directory": "logs", "level": "INFO"},
    }


@pytest.fixture
def project_factory(tmp_path, default_config):
    """Create independent temporary projects with configurable UTF-8 YAML."""
    sequence = count()

    def make(config=None):
        settings = deepcopy(default_config if config is None else config)
        root = tmp_path / f"project-{next(sequence)}"
        root.mkdir()
        config_path = root / "config.yml"
        config_path.write_text(yaml.safe_dump(settings), encoding="utf-8")
        return SimpleNamespace(root=root, config=settings, config_path=config_path)

    return make


@pytest.fixture
def response_factory():
    """Construct real response objects without performing HTTP or CSV parsing."""
    def make(status=200, body=b"REGION,RRP\r\nVIC1,12.50\r\n", url="https://fixture.invalid/month.csv"):
        response = requests.Response()
        response.status_code = status
        response.url = url
        response._content = body
        response._content_consumed = True
        return response

    return make


@pytest.fixture
def http_stub(monkeypatch):
    """Register URL-specific outcomes and replace only the HTTP GET boundary."""
    routes = {}
    calls = []

    def add(month, outcome, region="VIC1"):
        url = monthly_url(month, region)
        routes[url] = outcome
        return url

    def get(url, *, timeout):
        calls.append((url, timeout))
        if url not in routes:
            pytest.fail(f"Unexpected HTTP URL: {url}")
        outcome = routes[url]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(requests, "get", get)
    return SimpleNamespace(add=add, calls=calls)


@pytest.fixture
def manifest_factory():
    """Build independent records using explicit identities and UTC fixture times."""
    sequence = count()
    started = datetime(2026, 11, 10, 1, 0, tzinfo=UTC)

    def make(statuses=(), *, months=("2026-09", "2026-10"), complete=False):
        manifest = RunManifest(
            run_id=f"fixture-run-{next(sequence)}",
            region="VIC1",
            requested_months=tuple(months),
            started_at=started,
        )
        for index, (month, status) in enumerate(zip(months, statuses, strict=False)):
            attempt = manifest.add_request(
                request_id=f"fixture-request-{index}",
                month=month,
                url=monthly_url(month),
                started_at=started + timedelta(seconds=index + 1),
            )
            if status == "saved":
                attempt.record_response(http_status=200, received_at=started + timedelta(minutes=1))
                attempt.mark_saved(
                    payload_path=f"payloads/{attempt.request_id}.csv",
                    byte_count=3,
                    finished_at=started + timedelta(minutes=2),
                )
            elif status == "failed":
                attempt.mark_failed(
                    stage="download",
                    error=requests.Timeout("fixture timeout"),
                    finished_at=started + timedelta(minutes=2),
                )
            elif status != "in_progress":
                raise ValueError(f"Unknown fixture request status: {status}")
        if complete:
            manifest.finish(finished_at=started + timedelta(minutes=3))
        return manifest

    return make
