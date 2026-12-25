"""The commute endpoints (API spec section 4.3) against Postgres 16 and the dbt test world:
session required, origin checked, the line and stop validated against the schedule in force,
one rider never sees or changes another's commute, and at most 10 each even under a race."""

import threading
from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from ghostbus_api.mail import Message
from ghostbus_api.main import create_app
from ghostbus_api.repos import commutes as repo
from ghostbus_api.settings import Settings
from sqlalchemy import create_engine, text

pytestmark = pytest.mark.integration

SITE = "https://www.labusreliability.example"
JSON = {"Origin": SITE, "Content-Type": "application/json"}
TODAY = date(2026, 11, 18)  # inside the test world's schedule


class Outbox:
    def __init__(self) -> None:
        self.sent: list[Message] = []

    def send(self, message: Message) -> str:
        self.sent.append(message)
        return f"fake-{len(self.sent)}"


@pytest.fixture
def app_url(url: str) -> Iterator[str]:
    yield url
    engine = create_engine(url)
    with engine.begin() as con:
        con.execute(text("DELETE FROM app.users"))  # cascades to sessions and commutes
        con.execute(text("DELETE FROM app.magic_link"))
    engine.dispose()


def rider(url: str, email: str) -> TestClient:
    outbox = Outbox()
    app = create_app(
        settings=Settings(database_url=url, site_url=SITE), mailer=outbox, today=lambda: TODAY
    )
    client = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    assert (
        client.post("/v1/auth/magic-link", headers=JSON, json={"email": email}).status_code == 202
    )
    token = outbox.sent[-1].text.split("#token=")[1].split()[0]
    assert client.post("/v1/auth/verify", headers=JSON, json={"token": token}).status_code == 204
    return client


@pytest.fixture
def alice(app_url: str) -> Iterator[TestClient]:
    with rider(app_url, "alice@example.com") as c:
        yield c


@pytest.fixture
def bob(app_url: str) -> Iterator[TestClient]:
    with rider(app_url, "bob@example.com") as c:
        yield c


def a_stop(client: TestClient, line: str = "2", direction_id: int = 1) -> str:
    stops = client.get(f"/v1/lines/{line}/stops", params={"direction_id": direction_id}).json()
    return str(stops["stops"][0]["stop_id"])


def body(client: TestClient, **overrides: Any) -> dict[str, Any]:
    return {
        "label": "To work", "line": "2", "direction_id": 1, "stop_id": a_stop(client),
        "days_of_week": [0, 1, 2, 3, 4], "window_start_local": "07:15",
        "window_end_local": "08:00",
    } | overrides  # fmt: skip


def create(client: TestClient, **overrides: Any) -> Any:
    return client.post("/v1/commutes", headers=JSON, json=body(client, **overrides))


def test_a_rider_saves_a_commute_and_sees_it(alice: TestClient) -> None:
    r = create(alice, days_of_week=[4, 0, 0])
    assert r.status_code == 201, r.text
    saved = r.json()
    assert saved["line"] == "2"
    assert saved["line_slug"] == "2"
    assert saved["days_of_week"] == [0, 4]  # sorted, each once
    assert (saved["window_start_local"], saved["window_end_local"]) == ("07:15", "08:00")
    assert saved["active"] is True
    assert r.headers["cache-control"] == "no-store"
    listed = alice.get("/v1/commutes")
    assert listed.status_code == 200
    assert listed.json()["commutes"] == [saved]


def test_the_line_is_stored_as_metros_name_whatever_slug_was_sent(alice: TestClient) -> None:
    r = create(alice, line="10-48", direction_id=0, stop_id=a_stop(alice, "10-48", 0))
    assert r.status_code == 201, r.text
    assert (r.json()["line"], r.json()["line_slug"]) == ("10/48", "10-48")


@pytest.mark.parametrize(
    ("overrides", "status"),
    [
        ({"line": "nope"}, 422),
        ({"direction_id": 0}, 422),  # line 2's stops were looked up for direction 1
        ({"stop_id": "not-a-stop"}, 422),
        ({"window_end_local": "07:20"}, 422),
        ({"days_of_week": []}, 422),
    ],
)
def test_a_commute_that_cant_match_a_trip_is_refused(
    alice: TestClient, overrides: dict[str, Any], status: int
) -> None:
    r = create(alice, **overrides)
    assert r.status_code == status, r.text
    assert alice.get("/v1/commutes").json()["commutes"] == []


def test_the_same_stop_and_window_twice_is_a_conflict(alice: TestClient) -> None:
    assert create(alice).status_code == 201
    again = create(alice, days_of_week=[5, 6], label="Weekend")
    assert again.status_code == 409
    assert len(alice.get("/v1/commutes").json()["commutes"]) == 1


def test_at_most_ten_commutes(alice: TestClient) -> None:
    for minute in range(10):
        start = f"07:{minute:02d}"
        assert create(alice, window_start_local=start).status_code == 201
    eleventh = create(alice, window_start_local="06:00")
    assert eleventh.status_code == 409
    assert eleventh.json()["title"] == "Too many commutes"


def test_two_saves_at_once_cannot_both_pass_the_limit(app_url: str, alice: TestClient) -> None:
    for minute in range(9):
        assert create(alice, window_start_local=f"07:{minute:02d}").status_code == 201
    user_id = alice.get("/v1/me").json()  # signed in; the id comes from the database
    engine = create_engine(app_url)
    with engine.connect() as con:
        uid = con.execute(
            text("SELECT id FROM app.users WHERE email = :e"), {"e": user_id["email"]}
        ).scalar_one()
    results: list[str] = []
    barrier = threading.Barrier(2)
    stop = a_stop(alice)

    def save(start: str) -> None:
        barrier.wait()
        with engine.begin() as con:
            outcome = repo.create(
                con, uid, line="2", direction_id=1, stop_id=stop, label="", days=[0],
                window=_times(start),
            )  # fmt: skip
            results.append(outcome if isinstance(outcome, str) else "created")

    threads = [threading.Thread(target=save, args=(s,)) for s in ("06:00", "06:30")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    engine.dispose()
    assert sorted(results) == ["created", "limit"]
    assert len(alice.get("/v1/commutes").json()["commutes"]) == 10


def _times(start: str) -> tuple[Any, Any]:
    from datetime import time

    h, m = map(int, start.split(":"))
    return time(h, m), time(h + 1, m)


def test_a_rider_pauses_and_edits_a_commute(alice: TestClient) -> None:
    saved = create(alice).json()
    paused = alice.patch(f"/v1/commutes/{saved['id']}", headers=JSON, json={"active": False})
    assert paused.status_code == 200, paused.text
    assert paused.json()["active"] is False
    edited = alice.patch(
        f"/v1/commutes/{saved['id']}", headers=JSON,
        json={"days_of_week": [6, 5], "window_end_local": "08:30", "label": "Weekend"},
    )  # fmt: skip
    assert edited.status_code == 200, edited.text
    assert edited.json()["days_of_week"] == [5, 6]
    assert edited.json()["window_end_local"] == "08:30"
    assert edited.json()["active"] is False  # untouched fields keep their values


def test_a_label_can_be_cleared(alice: TestClient) -> None:
    saved = create(alice).json()
    r = alice.patch(f"/v1/commutes/{saved['id']}", headers=JSON, json={"label": ""})
    assert r.status_code == 200, r.text
    assert r.json()["label"] == ""


def test_an_edit_is_checked_against_the_rest_of_the_window(alice: TestClient) -> None:
    saved = create(alice).json()  # 07:15 to 08:00
    r = alice.patch(f"/v1/commutes/{saved['id']}", headers=JSON, json={"window_end_local": "07:20"})
    assert r.status_code == 422
    assert alice.get("/v1/commutes").json()["commutes"][0]["window_end_local"] == "08:00"


def test_an_edit_onto_another_commutes_window_is_a_conflict(alice: TestClient) -> None:
    create(alice)
    other = create(alice, window_start_local="09:00", window_end_local="10:00").json()
    r = alice.patch(
        f"/v1/commutes/{other['id']}", headers=JSON,
        json={"window_start_local": "07:15", "window_end_local": "08:00"},
    )  # fmt: skip
    assert r.status_code == 409


def test_a_rider_deletes_a_commute(alice: TestClient) -> None:
    saved = create(alice).json()
    assert alice.delete(f"/v1/commutes/{saved['id']}", headers=JSON).status_code == 204
    assert alice.get("/v1/commutes").json()["commutes"] == []
    assert alice.delete(f"/v1/commutes/{saved['id']}", headers=JSON).status_code == 404


def test_one_rider_can_never_see_or_change_anothers_commute(
    alice: TestClient, bob: TestClient
) -> None:
    mine = create(alice).json()
    assert bob.get("/v1/commutes").json()["commutes"] == []
    # The same answer as for an id that doesn't exist: nothing says the commute is there.
    for response in (
        bob.patch(f"/v1/commutes/{mine['id']}", headers=JSON, json={"active": False}),
        bob.delete(f"/v1/commutes/{mine['id']}", headers=JSON),
    ):
        assert response.status_code == 404
    assert alice.get("/v1/commutes").json()["commutes"] == [mine]


def test_commutes_need_a_session(app_url: str) -> None:
    app = create_app(settings=Settings(database_url=app_url, site_url=SITE), today=lambda: TODAY)
    with TestClient(app, base_url="https://testserver") as anonymous:
        assert anonymous.get("/v1/commutes").status_code == 401
        # A body that would be valid: the refusal is about the session, not the input.
        assert anonymous.post("/v1/commutes", headers=JSON, json=body(anonymous)).status_code == 401


def test_changes_need_the_sites_origin(alice: TestClient) -> None:
    saved = create(alice).json()
    foreign = {"Origin": "https://evil.example", "Content-Type": "application/json"}
    assert alice.post("/v1/commutes", headers=foreign, json=body(alice)).status_code == 403
    assert (
        alice.patch(
            f"/v1/commutes/{saved['id']}", headers=foreign, json={"active": False}
        ).status_code
        == 403
    )
    assert alice.delete(f"/v1/commutes/{saved['id']}", headers=foreign).status_code == 403


def test_a_malformed_id_is_a_422_not_a_500(alice: TestClient) -> None:
    assert alice.delete("/v1/commutes/not-a-uuid", headers=JSON).status_code == 422
