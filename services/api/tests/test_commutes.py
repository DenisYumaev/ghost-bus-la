"""The commute endpoints (API spec section 4.3) against Postgres 16 and the dbt test world:
session required, origin checked, the line and stop validated against the schedule in force,
one rider never sees or changes another's commute, and at most 10 each even under a race."""

import json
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


def test_a_second_save_waits_for_the_first_and_then_sees_the_limit(
    app_url: str, alice: TestClient
) -> None:
    # Deterministic: A holds the rider's lock with the 10th commute uncommitted; B must wait,
    # not count 9 alongside it. Without the lock B would insert an 11th.
    for minute in range(9):
        assert create(alice, window_start_local=f"07:{minute:02d}").status_code == 201
    engine = create_engine(app_url)
    with engine.connect() as con:
        uid = con.execute(
            text("SELECT id FROM app.users WHERE email = 'alice@example.com'")
        ).scalar_one()
    stop = a_stop(alice)
    second: list[str] = []

    def save(con: Any, start: str) -> str:
        outcome = repo.create(
            con, uid, line="2", direction_id=1, stop_id=stop, label="", days=[0],
            window=_times(start),
        )  # fmt: skip
        return outcome if isinstance(outcome, str) else "created"

    first = engine.connect()
    tx = first.begin()
    try:
        assert save(first, "06:00") == "created"  # the 10th, holding the lock

        def other() -> None:
            with engine.begin() as con:
                second.append(save(con, "06:30"))

        thread = threading.Thread(target=other)
        thread.start()
        thread.join(timeout=0.5)
        assert thread.is_alive(), "the second save didn't wait for the first"
        with engine.connect() as watcher:
            waiting = watcher.execute(
                text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
            ).scalar_one()
        assert waiting == 1
        tx.commit()
    finally:
        first.close()
    thread.join(timeout=10)
    engine.dispose()
    assert second == ["limit"]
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
    missing = "00000000-0000-4000-8000-000000000000"

    def answer(response: Any) -> tuple[int, dict[str, Any]]:
        return response.status_code, {k: v for k, v in response.json().items() if k != "request_id"}

    # Exactly the answer for an id that doesn't exist: nothing says the commute is there.
    for method, kwargs in (("patch", {"json": {"active": False}}), ("delete", {})):
        theirs = getattr(bob, method)(f"/v1/commutes/{mine['id']}", headers=JSON, **kwargs)
        nobody = getattr(bob, method)(f"/v1/commutes/{missing}", headers=JSON, **kwargs)
        assert answer(theirs) == answer(nobody)
        assert theirs.status_code == 404
    assert alice.get("/v1/commutes").json()["commutes"] == [mine]


@pytest.fixture
def extra_lines(app_url: str) -> Iterator[None]:
    """Two lines the test world doesn't have, copied from line 2 with its stops: '999' only in
    an older schedule version, and '998' in today's version but not run by Metro."""
    engine = create_engine(app_url)
    copy = """
        INSERT INTO serving.{t} SELECT (jsonb_populate_record(NULL::serving.{t},
            to_jsonb(r) || CAST(:patch AS jsonb))).* FROM serving.{t} AS r {where}
    """
    with engine.begin() as con:
        current = con.execute(
            text("SELECT schedule_version FROM serving.line WHERE line = '2' LIMIT 1")
        ).scalar_one()
        con.execute(
            text(copy.format(t="schedule_version", where="WHERE version_id = :v")),
            {"v": current, "patch": '{"version_id": "old0", "valid_from": "2026-01-01"}'},
        )
        for line, version, extra in (
            ("999", "old0", {}),
            ("998", current, {"is_metro_operated": False}),
        ):
            fields = {"line": line, "line_slug": line, "schedule_version": version} | extra
            patch = json.dumps(fields)
            con.execute(
                text(copy.format(t="line", where="WHERE line = '2' AND schedule_version = :v")),
                {"v": current, "patch": patch},
            )
            stop_patch = f'{{"line": "{line}", "schedule_version": "{version}"}}'
            con.execute(
                text(
                    copy.format(t="line_stop", where="WHERE line = '2' AND schedule_version = :v")
                ),
                {"v": current, "patch": stop_patch},
            )
    yield
    with engine.begin() as con:
        con.execute(text("DELETE FROM serving.line_stop WHERE line IN ('998', '999')"))
        con.execute(text("DELETE FROM serving.line WHERE line IN ('998', '999')"))
        con.execute(text("DELETE FROM serving.schedule_version WHERE version_id = 'old0'"))
    engine.dispose()


@pytest.mark.usefixtures("extra_lines")
@pytest.mark.parametrize("line", ["999", "998"])
def test_only_metro_lines_in_todays_schedule_take_commutes(alice: TestClient, line: str) -> None:
    # 999: discontinued (only in an older version), so no trip will ever match it.
    # 998: in today's schedule but not run by Metro (SPEC section 2: not published).
    r = create(alice, line=line)
    assert r.status_code == 422, r.text
    assert r.json()["title"] == "Not a stop on this line"


def test_explicit_nulls_and_empty_edits_are_refused(alice: TestClient) -> None:
    saved = create(alice).json()
    for change in ({"active": None}, {"days_of_week": None}, {}):
        r = alice.patch(f"/v1/commutes/{saved['id']}", headers=JSON, json=change)
        assert r.status_code == 422, change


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


@pytest.mark.parametrize("field", ["label", "line", "stop_id"])
def test_a_nul_in_a_commute_is_a_422_not_a_500(alice: TestClient, field: str) -> None:
    r = create(alice, **{field: "2\x00"})
    assert r.status_code == 422
    assert [e["field"] for e in r.json()["errors"]] == [field]
