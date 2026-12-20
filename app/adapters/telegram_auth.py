"""Operator-run Telegram login; save the session locally, never print it.

This helper is separate from collectors and is never called by the service.
"""

import asyncio
import getpass
import io
import logging
import os
import re
import subprocess
import tempfile
import warnings
from contextlib import suppress
from pathlib import Path

from dotenv import dotenv_values

from app.config import Settings


class LocalAuthError(ValueError):
    """Fixed diagnostic codes only."""


def check_env_guard(project: Path) -> None:
    path = project / ".env"
    if path.is_symlink() or not path.is_file():
        raise LocalAuthError("env_missing_or_symlink")
    for args, expected in (
        (["git", "check-ignore", "--quiet", "--", ".env"], 0),
        (["git", "ls-files", "--error-unmatch", "--", ".env"], 1),
    ):
        result = subprocess.run(
            args,
            cwd=project,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if result.returncode != expected:
            raise LocalAuthError("env_not_ignored_or_tracked")


def save_session(path: Path, session: str) -> None:
    if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9_-]{100,4096}", session):
        raise LocalAuthError("invalid_session_format")
    if path.is_symlink():
        raise LocalAuthError("env_symlink_rejected")
    original = path.read_text(encoding="utf-8-sig")
    previous = dotenv_values(stream=io.StringIO(original), interpolate=False)
    if previous.get("TELEGRAM_SESSION_STRING"):
        raise LocalAuthError("session_already_present")
    retained = []
    for line in original.splitlines():
        if re.match(r"^\s*(?:export\s+)?TELEGRAM_(?:SESSION_STRING|ENABLED)\s*=", line):
            value = line.split("=", 1)[1].strip()
            if value.startswith(("'", '"')) and not value.endswith(value[0]):
                raise LocalAuthError("env_multiline_value_unsupported")
        else:
            retained.append(line)
    updated = "\n".join(
        [
            *retained,
            f"TELEGRAM_SESSION_STRING='{session}'",
            "TELEGRAM_ENABLED=false",
            "",
        ]
    )
    parsed = dotenv_values(stream=io.StringIO(updated), interpolate=False)
    if parsed.get("TELEGRAM_SESSION_STRING") != session:
        raise LocalAuthError("env_roundtrip_failed")
    if any(
        parsed.get(key) != value
        for key, value in previous.items()
        if key not in {"TELEGRAM_SESSION_STRING", "TELEGRAM_ENABLED"}
    ):
        raise LocalAuthError("unrelated_env_changed")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=".env.telegram-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(updated)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def ask_secret(prompt: str) -> str:
    # Fail before input if the terminal cannot disable echo.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(prompt)


async def authorize(client, settings: Settings, read_secret=ask_secret) -> str:
    from pyrogram import types
    from pyrogram.errors import SessionPasswordNeeded

    timeout = settings.request_timeout_seconds
    try:
        authorized = await asyncio.wait_for(client.connect(), timeout)
        if not authorized:
            phone = read_secret("Телефон Telegram (+код страны, скрытый ввод): ").strip()
            if not re.fullmatch(r"\+[1-9][0-9]{6,14}", phone):
                raise LocalAuthError("invalid_phone_format")
            sent = await asyncio.wait_for(client.send_phone_number_code(phone), timeout)
            if not isinstance(sent.phone_code_hash, str) or not sent.phone_code_hash:
                raise LocalAuthError("unsupported_login_flow")
            code = read_secret("Код подтверждения Telegram (скрытый ввод): ").strip()
            if not re.fullmatch(r"[0-9]{4,10}", code):
                raise LocalAuthError("invalid_code_format")
            try:
                user = await asyncio.wait_for(
                    client.sign_in(phone, sent.phone_code_hash, code),
                    timeout,
                )
            except SessionPasswordNeeded:
                password = read_secret("Пароль Telegram 2FA (скрытый ввод): ")
                if not password:
                    raise LocalAuthError("empty_2fa_password") from None
                user = await asyncio.wait_for(client.check_password(password), timeout)
            if not isinstance(user, types.User) or user.is_bot:
                raise LocalAuthError("existing_user_account_required")
        return await asyncio.wait_for(client.export_session_string(), timeout)
    finally:
        if client.is_connected:
            with suppress(Exception):
                await asyncio.wait_for(client.disconnect(), timeout)


async def _login(settings: Settings) -> str:
    from pyrogram import Client

    assert settings.telegram_api_hash is not None
    client = Client(
        "gift-radar-local-login",
        api_id=settings.telegram_api_id,
        api_hash=settings.telegram_api_hash.get_secret_value(),
        in_memory=True,
        no_updates=True,
        sleep_threshold=0,
    )
    return await authorize(client, settings)


def main() -> int:
    logging.disable(logging.CRITICAL)
    try:
        project = Path(__file__).resolve().parents[2]
        check_env_guard(project)
        # Pydantic Settings accepts this runtime option; the generated type omits it.
        settings = Settings(_env_file=project / ".env")  # type: ignore[call-arg]
        if not settings.telegram_api_id or not settings.telegram_api_hash:
            raise LocalAuthError("api_credentials_missing")
        if not settings.telegram_api_hash.get_secret_value():
            raise LocalAuthError("api_credentials_missing")
        if settings.telegram_session_string and settings.telegram_session_string.get_secret_value():
            raise LocalAuthError("session_already_present")
        session = asyncio.run(_login(settings))
        check_env_guard(project)
        save_session(project / ".env", session)
        print("TELEGRAM_SESSION_SAVED collectors_enabled=false")
        return 0
    except LocalAuthError as exc:
        print(f"TELEGRAM_SESSION_NOT_SAVED code={exc}")
    except (KeyboardInterrupt, EOFError):
        print("TELEGRAM_SESSION_NOT_SAVED code=operator_cancelled")
    except getpass.GetPassWarning:
        print("TELEGRAM_SESSION_NOT_SAVED code=secure_terminal_required")
    except Exception:
        print("TELEGRAM_SESSION_NOT_SAVED code=login_or_local_write_failed")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
