"""Text PostgreSQL can't hold (a NUL character) in a line slug or a cursor is a 4xx, never a 500
(issue #83; API spec section 2). Served from the published dbt test world."""

import base64
import json
from collections.abc import Iterator
from datetime import date

import pytest
from fastapi.testclient import TestClient
from ghostbus_api.main import create_app

pytestmark = pytest.mark.integration

START = "2026-11-14T16:00:00+00:00"


@pytest.fixture(scope="module")
def client(url: str) -> Iterator[TestClient]:
    app = create_app(url, today=lambda: date(2026, 11, 18))
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


@pytest.mark.parametrize(
    "path",
    [
        "/v1/lines/2%00",
        "/v1/lines/2%00/reliability?direction_id=1",
        "/v1/lines/2%00/stops?direction_id=1",
        "/v1/lines/2%00/trend?direction_id=1",
        "/v1/trips/outcomes?line=2%00&service_date=2026-11-14",
        "/v1/cancellations/current?line=2%00",
    ],
)
def test_a_nul_in_a_line_is_an_unknown_line(client: TestClient, path: str) -> None:
    r = client.get(path)
    assert r.status_code == 404, r.text
    # The title too: a URL that matches no route is also a 404.
    assert r.json()["title"] == "Line not found"
    # Without the NUL the same URL finds the line, so the NUL is what was refused.
    assert client.get(path.replace("%00", "")).status_code == 200


def token(raw: str) -> str:
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def outcomes(client: TestClient, raw_cursor: str) -> tuple[int, str]:
    params = {"line": "2", "service_date": "2026-11-14", "cursor": token(raw_cursor)}
    r = client.get("/v1/trips/outcomes", params=params)
    return r.status_code, r.json().get("title", "")


@pytest.mark.parametrize(
    "raw",
    [
        json.dumps(["2", "2026-11-14", START, "t\x00"]),
        json.dumps(["2", "2026-11-14", START, "t\ud800"]),
        "[" * 40_000,  # deeper than the JSON parser recurses
    ],
    ids=["nul", "surrogate", "nested"],
)
def test_a_tampered_cursor_is_a_bad_cursor(client: TestClient, raw: str) -> None:
    assert outcomes(client, raw) == (400, "Bad cursor")
