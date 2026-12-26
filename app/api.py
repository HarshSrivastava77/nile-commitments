"""Routes: HTTP in and out, no business rules."""

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse

from app import service
from app.errors import ApiError
from app.schemas import NoteCreate, parse_body

router = APIRouter()


def current_user(x_user_id: str | None = Header(default=None)) -> str:
    """Who is calling. The header is trusted: the assignment asks for no auth."""
    if x_user_id is None or not x_user_id.strip():
        raise ApiError(401, "missing_user", "Send the X-User-Id header.")
    return x_user_id


async def raw_body(request: Request) -> bytes:
    """The body as bytes, so that each route decides when to validate it."""
    return await request.body()


def database(request: Request) -> str:
    """Path of the database file."""
    return request.app.state.db_path


@router.post("/notes", status_code=201)
def create_note(
    user: str = Depends(current_user),
    raw: bytes = Depends(raw_body),
    db_path: str = Depends(database),
) -> dict:
    body = parse_body(NoteCreate, raw)
    return service.create_note(db_path, user, body.text, body.noted_on)


@router.get("/notes/{note_id}")
def get_note(
    note_id: str, user: str = Depends(current_user), db_path: str = Depends(database)
) -> dict:
    return service.get_note(db_path, user, note_id)


@router.post("/notes/{note_id}/extract")
def extract(
    note_id: str, user: str = Depends(current_user), db_path: str = Depends(database)
) -> dict:
    return service.extract(db_path, user, note_id)


def commitment_response(
    commitment: dict, status: int = 200, headers: dict | None = None
) -> JSONResponse:
    """A commitment with its version as the ETag, ready to send back in If-Match."""
    headers = {"ETag": f'"{commitment["version"]}"', **(headers or {})}
    return JSONResponse(commitment, status_code=status, headers=headers)


@router.post("/candidates/{candidate_id}/confirm")
def confirm(
    candidate_id: str,
    user: str = Depends(current_user),
    raw: bytes = Depends(raw_body),
    idempotency_key: str | None = Header(default=None),
    db_path: str = Depends(database),
) -> JSONResponse:
    commitment, replayed = service.confirm(db_path, user, candidate_id, idempotency_key, raw)
    if replayed:
        return commitment_response(commitment, 200, {"Idempotency-Replayed": "true"})
    return commitment_response(commitment, 201)


@router.get("/commitments/{commitment_id}")
def get_commitment(
    commitment_id: str, user: str = Depends(current_user), db_path: str = Depends(database)
) -> JSONResponse:
    return commitment_response(service.get_commitment(db_path, user, commitment_id))


@router.patch("/commitments/{commitment_id}")
def patch_commitment(
    commitment_id: str,
    user: str = Depends(current_user),
    raw: bytes = Depends(raw_body),
    if_match: str | None = Header(default=None),
    db_path: str = Depends(database),
) -> JSONResponse:
    return commitment_response(
        service.patch_commitment(db_path, user, commitment_id, if_match, raw)
    )


@router.post("/commitments/{commitment_id}/corrections")
def apply_correction(
    commitment_id: str,
    user: str = Depends(current_user),
    raw: bytes = Depends(raw_body),
    if_match: str | None = Header(default=None),
    db_path: str = Depends(database),
) -> JSONResponse:
    return commitment_response(
        service.apply_correction(db_path, user, commitment_id, if_match, raw)
    )


@router.get("/brief")
def brief(
    date: str | None = None,
    user: str = Depends(current_user),
    db_path: str = Depends(database),
) -> dict:
    return service.brief(db_path, user, date)


@router.post("/notes/{note_id}/revoke")
def revoke(
    note_id: str, user: str = Depends(current_user), db_path: str = Depends(database)
) -> dict:
    return service.revoke(db_path, user, note_id)


@router.get("/changes")
def changes(
    after: str | None = None,
    limit: str | None = None,
    user: str = Depends(current_user),
    db_path: str = Depends(database),
) -> dict:
    return service.changes(db_path, user, after, limit)
