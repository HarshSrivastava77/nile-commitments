"""One error type for every failure the API reports."""


class ApiError(Exception):
    """An error with an HTTP status, a stable code and a message that never repeats input."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        extra: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra or {}
        self.headers = headers

    def body(self) -> dict:
        """The JSON shape shared by all errors."""
        return {"error": {"code": self.code, "message": self.message, **self.extra}}


def not_found() -> ApiError:
    """The same answer for a missing record and for another user's record."""
    return ApiError(404, "not_found", "No such record.")
