"""Request bodies and how they are checked. Unknown fields are refused."""

import json
from typing import TypeVar

from pydantic import BaseModel, ConfigDict, StrictStr

from app.errors import ApiError


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoteCreate(_Request):
    """Body of POST /notes."""

    text: StrictStr
    noted_on: StrictStr | None = None


class ConfirmBody(_Request):
    """Optional body of confirm: it may only repeat what the user saw on the candidate."""

    promisor: StrictStr | None = None
    recipient: StrictStr | None = None
    item: StrictStr | None = None
    due_date: StrictStr | None = None


class PatchBody(_Request):
    """Body of PATCH: the fields to change."""

    promisor: StrictStr | None = None
    recipient: StrictStr | None = None
    item: StrictStr | None = None
    due_date: StrictStr | None = None


class CorrectionBody(_Request):
    """Which correction to apply, and to which field."""

    candidate_id: StrictStr
    field: StrictStr


Model = TypeVar("Model", bound=_Request)


def parse_body(model: type[Model], raw: bytes) -> Model:
    """Check a body against its schema, without ever echoing the input in an error."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise ApiError(422, "invalid_body", "The body is not valid JSON.") from None
    try:
        return model.model_validate(data)
    except ValueError:
        raise ApiError(422, "invalid_body", "The body has missing or unknown fields.") from None
