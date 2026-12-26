"""Routes: HTTP in and out, no business rules."""

import json
from typing import TypeVar

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel

from app import service
from app.errors import ApiError
from app.schemas import NoteCreate

router = APIRouter()
Model = TypeVar("Model", bound=BaseModel)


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


def read_json(raw: bytes) -> object:
    """Parse JSON without ever echoing it back in an error."""
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise ApiError(422, "invalid_body", "The body is not valid JSON.") from None


def parse(model: type[Model], raw: bytes) -> Model:
    """Check a body against its schema."""
    try:
        return model.model_validate(read_json(raw))
    except ValueError:
        raise ApiError(422, "invalid_body", "The body has missing or unknown fields.") from None


@router.post("/notes", status_code=201)
def create_note(
    user: str = Depends(current_user),
    raw: bytes = Depends(raw_body),
    db_path: str = Depends(database),
) -> dict:
    body = parse(NoteCreate, raw)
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
