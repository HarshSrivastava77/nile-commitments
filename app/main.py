"""Build the application and turn every failure into the same error shape."""

import os
import sqlite3

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app import api, store
from app.errors import ApiError


def create_app(db_path: str | None = None) -> FastAPI:
    """Create the app. The database path defaults to the NILE_DB environment variable."""
    # The interactive docs pages are a UI and load files from the internet, so they are off.
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db_path = db_path or os.environ.get("NILE_DB", "nile.db")
    store.init_db(app.state.db_path)
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(sqlite3.OperationalError, _database_error)
    app.include_router(api.router)
    return app


def _respond(error: ApiError) -> JSONResponse:
    return JSONResponse(error.body(), status_code=error.status, headers=error.headers)


def _api_error(request: Request, error: ApiError) -> JSONResponse:
    return _respond(error)


def _http_error(request: Request, error: HTTPException) -> JSONResponse:
    """Unknown paths and wrong methods."""
    code = "not_found" if error.status_code == 404 else "http_error"
    return _respond(ApiError(error.status_code, code, str(error.detail), headers=error.headers))


def _database_error(request: Request, error: sqlite3.OperationalError) -> JSONResponse:
    """A database that stays locked past the timeout means 'try again', not 'broken'."""
    if "locked" not in str(error) and "busy" not in str(error):
        raise error
    return _respond(
        ApiError(503, "busy", "The database is busy. Retry.", headers={"Retry-After": "1"})
    )
