"""A rider's commutes (API spec section 4.3). Everything needs a session; every change needs the
site's origin (API spec section 5.3). Nothing is cacheable.

A commute that isn't the rider's answers exactly like one that doesn't exist (404), so ids
can't be probed. The line arrives as its slug (ADR-028) and is stored as Metro's name, which is
what a cancellation event carries; the stop must be served by that line and direction in the
schedule in force on the rider's date."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from ghostbus_api.deps import current_user, trusted_origin
from ghostbus_api.problems import Problem, ProblemDocument
from ghostbus_api.repos import accounts
from ghostbus_api.repos import commutes as repo
from ghostbus_api.repos import lines as line_repo
from ghostbus_api.schemas.commutes import (
    MAX_COMMUTES,
    Commute,
    CommuteIn,
    CommuteList,
    CommuteUpdate,
    window_problem,
)

router = APIRouter(prefix="/v1/commutes", tags=["account"])
NO_STORE = {"Cache-Control": "no-store"}
Rider = Annotated[accounts.User, Depends(current_user)]
ERRORS = {
    401: "No valid session cookie.",
    403: "Not JSON, or not sent by a page on the site (the Origin header is checked).",
    404: "No such commute for this rider.",
    409: "The same stop and window is already saved, or the rider has the maximum of "
    f"{MAX_COMMUTES}.",
    422: "The body or id is invalid, or the line, direction or stop isn't in the schedule "
    "in force.",
    500: "Unexpected error. Quote `request_id` when reporting it.",
    503: "The database is unreachable.",
}


def errors(*statuses: int) -> dict[int | str, dict[str, Any]]:
    return {s: {"model": ProblemDocument, "description": ERRORS[s]} for s in (*statuses, 500, 503)}


def _present(row: dict[str, Any] | None) -> dict[str, Any]:
    """A row this transaction just wrote or locked. Missing would be a bug, so a 500."""
    if row is None:
        raise RuntimeError("commute vanished inside its own transaction")
    return row


def _ok(body: Commute | CommuteList, status: int = 200) -> Response:
    return JSONResponse(body.model_dump(mode="json"), status_code=status, headers=NO_STORE)


@router.get(
    "",
    response_model=CommuteList,
    responses=errors(401),
    summary="The rider's commutes",
    description="Every commute the signed-in rider saved, oldest first. Never cached.",
)
def list_commutes(request: Request, user: Rider) -> Response:
    with request.app.state.engine.connect() as con:
        rows = repo.list_for(con, user.id)
    return _ok(CommuteList(commutes=[Commute.from_row(r) for r in rows]))


@router.post(
    "",
    status_code=201,
    response_model=Commute,
    responses=errors(401, 403, 409, 422),
    dependencies=[Depends(trusted_origin)],
    summary="Save a commute",
    description=(
        "A line (by slug), a direction, the boarding stop, weekdays and a time window at the "
        "stop. Days are stored sorted, each once. The window is 10 minutes to 4 hours and "
        f"doesn't cross midnight. At most {MAX_COMMUTES} per rider."
    ),
)
def create_commute(request: Request, user: Rider, commute: CommuteIn) -> Response:
    with request.app.state.engine.begin() as con:
        today = request.app.state.today()
        found = line_repo.find_line(con, commute.line, today)
        # find_line also resolves a discontinued line to its last version (its history stays
        # reachable); a commute needs the line in today's schedule.
        if found is not None and found["schedule_version"] != repo.version_in_force(con, today):
            found = None
        if found is None or not repo.stop_serves(
            con, str(found["schedule_version"]), str(found["line"]),
            commute.direction_id, commute.stop_id,
        ):  # fmt: skip
            raise Problem(
                422, "Not a stop on this line",
                "The line doesn't serve that stop in that direction in today's schedule.",
            )  # fmt: skip
        outcome = repo.create(
            con, user.id, line=str(found["line"]), direction_id=commute.direction_id,
            stop_id=commute.stop_id, label=commute.label, days=commute.days_of_week,
            window=commute.window(),
        )  # fmt: skip
        if outcome == "no_account":
            raise Problem(401, "Not signed in", "This account no longer exists.")
        if outcome == "limit":
            raise Problem(409, "Too many commutes", f"A rider can save {MAX_COMMUTES}.")
        if outcome == "duplicate":
            raise Problem(409, "Already saved", "That stop and window is already a commute.")
        row = _present(repo.get(con, user.id, outcome))  # inserted in this transaction
    return _ok(Commute.from_row(row), status=201)


@router.patch(
    "/{commute_id}",
    response_model=Commute,
    responses=errors(401, 403, 404, 409, 422),
    dependencies=[Depends(trusted_origin)],
    summary="Edit or pause a commute",
    description=(
        "Change the label, days, window, or `active` (false pauses its alerts). The line, "
        "direction and stop can't change: delete the commute and save another."
    ),
)
def update_commute(
    request: Request, user: Rider, commute_id: uuid.UUID, change: CommuteUpdate
) -> Response:
    with request.app.state.engine.begin() as con:
        if not repo.lock_for_update(con, user.id, commute_id):
            raise Problem(404, "Commute not found")
        current = _present(repo.get(con, user.id, commute_id))  # locked above
        start, end = change.window(current["window_start"], current["window_end"])
        problem = window_problem(start, end)
        if problem:
            raise Problem(422, "Invalid window", problem)
        # A field the request leaves out keeps its value; an empty label is a real value.
        written = repo.update(
            con, user.id, commute_id,
            label=current["label"] if change.label is None else change.label,
            days=(
                list(current["days_of_week"]) if change.days_of_week is None
                else change.days_of_week
            ),
            window=(start, end),
            active=current["active"] if change.active is None else change.active,
        )  # fmt: skip
        if not written:
            raise Problem(409, "Already saved", "Another commute has that stop and window.")
        row = _present(repo.get(con, user.id, commute_id))
    return _ok(Commute.from_row(row))


@router.delete(
    "/{commute_id}",
    status_code=204,
    responses=errors(401, 403, 404, 422),
    dependencies=[Depends(trusted_origin)],
    summary="Delete a commute",
    description="Deletes it at once; its alerts stop.",
)
def delete_commute(request: Request, user: Rider, commute_id: uuid.UUID) -> Response:
    with request.app.state.engine.begin() as con:
        if not repo.delete(con, user.id, commute_id):
            raise Problem(404, "Commute not found")
    return Response(status_code=204, headers=NO_STORE)
