"""Exception details are never persisted as operational diagnostic text."""

import pytest
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app.flip.diagnostics import input_error_code


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (PoolTimeout("private SQL"), "DB_POOL_TIMEOUT"),
        (TimeoutError("private token"), "INPUT_DEADLINE_EXCEEDED"),
        (ValueError("private payload"), "INPUT_VALUE_INVALID"),
        (TypeError("private payload"), "INPUT_TYPE_INVALID"),
        (RuntimeError("private payload"), "INPUT_UNEXPECTED_ERROR"),
    ],
)
def test_safe_error_categories(error, expected):
    assert input_error_code(error) == expected


@pytest.mark.parametrize(
    ("state", "expected"),
    [("57014", "DB_STATEMENT_TIMEOUT"), ("55P03", "DB_LOCK_TIMEOUT"),
     ("08006", "DB_CONNECTION_UNAVAILABLE"), ("XX000", "DB_READ_ERROR")],
)
def test_dbapi_error_codes_exclude_sql_and_binds(state, expected):
    class DriverError(Exception):
        sqlstate = state

    error = DBAPIError("private SQL", {"token": "private"}, DriverError("private body"))
    assert input_error_code(error) == expected
