"""Request bodies. Unknown fields are refused."""

from pydantic import BaseModel, ConfigDict, StrictStr


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoteCreate(_Request):
    """Body of POST /notes."""

    text: StrictStr
    noted_on: StrictStr | None = None
