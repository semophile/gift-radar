"""Allowlisted error codes only: no exception text, SQL, binds or source payloads."""

from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeout


def input_error_code(error: Exception) -> str:
    if isinstance(error, PoolTimeout):
        return "DB_POOL_TIMEOUT"
    if isinstance(error, DBAPIError):
        state = getattr(error.orig, "sqlstate", None)
        if state == "57014":
            return "DB_STATEMENT_TIMEOUT"
        if state == "55P03":
            return "DB_LOCK_TIMEOUT"
        if error.connection_invalidated or (isinstance(state, str) and state.startswith("08")):
            return "DB_CONNECTION_UNAVAILABLE"
        return "DB_READ_ERROR"
    if isinstance(error, TimeoutError):
        return "INPUT_DEADLINE_EXCEEDED"
    if isinstance(error, (ValueError, ArithmeticError)):
        return "INPUT_VALUE_INVALID"
    if isinstance(error, TypeError):
        return "INPUT_TYPE_INVALID"
    return "INPUT_UNEXPECTED_ERROR"
