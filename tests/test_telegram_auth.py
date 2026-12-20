"""Offline checks: no real login, credentials, clipboard, or project .env access."""

import asyncio
import io
import warnings
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from dotenv import dotenv_values
from pydantic import SecretStr
from pyrogram import types
from pyrogram.errors import SessionPasswordNeeded

from app.adapters import telegram_auth
from app.adapters.telegram_auth import LocalAuthError, authorize, check_env_guard, save_session
from app.config import Settings

PRIVATE = "PRIVATE_SYNTHETIC_DATA"
SESSION = "SYNTHETIC_SESSION_" + "a" * 350
PHONE = "+70000000123"


def config(**updates):
    return Settings(
        _env_file=None, telegram_api_id=1, telegram_api_hash=SecretStr(PRIVATE), **updates,
    )


def test_session_save_preserves_all_other_credentials_and_disables_collector(tmp_path, capsys):
    path = tmp_path / ".env"
    original = (
        f"APP_MODE=paper\nPORTALS_AUTH_TOKEN='{PRIVATE}'\nTONNEL_AUTH_DATA='{PRIVATE}'\n"
        f"TELEGRAM_API_ID=1\nTELEGRAM_API_HASH='{PRIVATE}'\n"
        "TELEGRAM_SESSION_STRING=\nTELEGRAM_ENABLED=false\n"
    )
    path.write_text(original, encoding="utf-8")
    save_session(path, SESSION)
    before = dotenv_values(stream=io.StringIO(original), interpolate=False)
    after = dotenv_values(path, interpolate=False)
    assert after["TELEGRAM_SESSION_STRING"] == SESSION
    assert after["TELEGRAM_ENABLED"] == "false"
    assert all(
        after[key] == value for key, value in before.items() if key != "TELEGRAM_SESSION_STRING"
    )
    assert not list(tmp_path.glob(".env.telegram-*.tmp"))
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("invalid", ["", "short", "a\n" * 100, "x" * 4097, None, 123])
def test_invalid_session_cannot_modify_env(tmp_path, invalid):
    path = tmp_path / ".env"
    path.write_text("APP_MODE=paper\n", encoding="utf-8")
    with pytest.raises(LocalAuthError, match="invalid_session_format"):
        save_session(path, invalid)
    assert path.read_text(encoding="utf-8") == "APP_MODE=paper\n"


def test_existing_session_is_never_replaced(tmp_path):
    path = tmp_path / ".env"
    original = f"TELEGRAM_SESSION_STRING='{PRIVATE}'\n"
    path.write_text(original, encoding="utf-8")
    with pytest.raises(LocalAuthError, match="session_already_present"):
        save_session(path, SESSION)
    assert path.read_text(encoding="utf-8") == original


def test_atomic_write_failure_keeps_original_and_removes_temporary(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    original = f"TELEGRAM_API_HASH='{PRIVATE}'\nTELEGRAM_SESSION_STRING=\n"
    path.write_text(original, encoding="utf-8")

    def fail(*args):
        raise OSError(PRIVATE)

    monkeypatch.setattr(telegram_auth.os, "replace", fail)
    with pytest.raises(OSError):
        save_session(path, SESSION)
    assert path.read_text(encoding="utf-8") == original
    assert not list(tmp_path.glob(".env.telegram-*.tmp"))


@pytest.mark.parametrize("ignored,tracked", [(1, 1), (0, 0), (128, 1), (0, 128)])
def test_guard_refuses_unignored_tracked_or_unknown_git_state(
    tmp_path, monkeypatch, ignored, tracked,
):
    (tmp_path / ".env").write_text("APP_MODE=paper\n", encoding="utf-8")

    def git(args, **kwargs):
        assert kwargs["cwd"] == tmp_path
        assert kwargs["stdout"] == kwargs["stderr"] == telegram_auth.subprocess.DEVNULL
        return SimpleNamespace(returncode=ignored if args[1] == "check-ignore" else tracked)

    monkeypatch.setattr(telegram_auth.subprocess, "run", git)
    with pytest.raises(LocalAuthError, match="env_not_ignored_or_tracked"):
        check_env_guard(tmp_path)


def test_hidden_input_refuses_getpass_fallback_before_echo(monkeypatch):
    def no_tty(prompt):
        warnings.warn("Cannot control echo", telegram_auth.getpass.GetPassWarning, stacklevel=1)
        pytest.fail("Reached potentially echoed input")

    monkeypatch.setattr(telegram_auth.getpass, "getpass", no_tty)
    with pytest.raises(telegram_auth.getpass.GetPassWarning):
        telegram_auth.ask_secret("Synthetic prompt: ")


def client():
    return SimpleNamespace(
        is_connected=True,
        connect=AsyncMock(return_value=False),
        send_phone_number_code=AsyncMock(return_value=SimpleNamespace(phone_code_hash=PRIVATE)),
        sign_in=AsyncMock(return_value=types.User(id=1, is_bot=False)),
        check_password=AsyncMock(return_value=types.User(id=1, is_bot=False)),
        export_session_string=AsyncMock(return_value=SESSION),
        disconnect=AsyncMock(),
    )


@pytest.mark.parametrize("two_factor", [False, True])
async def test_manual_login_exports_only_after_user_authorized_and_disconnects(two_factor, capsys):
    api = client()
    inputs = iter([PHONE, "12345", PRIVATE])
    if two_factor:
        api.sign_in.side_effect = SessionPasswordNeeded()
    assert await authorize(api, config(), lambda prompt: next(inputs)) == SESSION
    api.send_phone_number_code.assert_awaited_once_with(PHONE)
    api.sign_in.assert_awaited_once_with(PHONE, PRIVATE, "12345")
    assert api.check_password.await_count == int(two_factor)
    api.export_session_string.assert_awaited_once()
    api.disconnect.assert_awaited_once()
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("result", [False, types.User(id=1, is_bot=True)])
async def test_signup_or_bot_never_exports_a_session(result):
    api = client()
    api.sign_in.return_value = result
    inputs = iter([PHONE, "12345"])
    with pytest.raises(LocalAuthError, match="existing_user_account_required"):
        await authorize(api, config(), lambda prompt: next(inputs))
    api.export_session_string.assert_not_awaited()
    api.disconnect.assert_awaited_once()


async def test_login_failure_has_no_automatic_retry_or_code_resend():
    api = client()
    api.sign_in.side_effect = OSError(PRIVATE)
    inputs = iter([PHONE, "12345"])
    with pytest.raises(OSError):
        await authorize(api, config(), lambda prompt: next(inputs))
    api.send_phone_number_code.assert_awaited_once()
    api.sign_in.assert_awaited_once()
    api.export_session_string.assert_not_awaited()
    api.disconnect.assert_awaited_once()


def setup_cli(tmp_path, monkeypatch, settings=None):
    monkeypatch.setattr(telegram_auth, "__file__", str(tmp_path / "app/adapters/telegram_auth.py"))
    monkeypatch.setattr(telegram_auth, "check_env_guard", lambda path: None)
    monkeypatch.setattr(telegram_auth, "Settings", lambda **kwargs: settings or config())
    (tmp_path / ".env").write_text("APP_MODE=paper\nTELEGRAM_SESSION_STRING=\n", encoding="utf-8")


def test_cli_saves_session_without_printing_credentials_or_phone(tmp_path, monkeypatch, capsys):
    setup_cli(tmp_path, monkeypatch)
    monkeypatch.setattr(telegram_auth, "_login", AsyncMock(return_value=SESSION))
    assert telegram_auth.main() == 0
    captured = capsys.readouterr()
    assert captured.out == "TELEGRAM_SESSION_SAVED collectors_enabled=false\n"
    assert captured.err == ""
    assert SESSION not in captured.out and PRIVATE not in captured.out and PHONE not in captured.out
    assert dotenv_values(tmp_path / ".env")["TELEGRAM_SESSION_STRING"] == SESSION


@pytest.mark.parametrize(
    "exception", [OSError(PRIVATE), ValueError(PRIVATE), TimeoutError(PRIVATE)],
)
def test_cli_errors_do_not_print_exception_material(tmp_path, monkeypatch, capsys, exception):
    setup_cli(tmp_path, monkeypatch)
    monkeypatch.setattr(telegram_auth, "_login", AsyncMock(side_effect=exception))
    assert telegram_auth.main() == 2
    captured = capsys.readouterr()
    assert captured.out == "TELEGRAM_SESSION_NOT_SAVED code=login_or_local_write_failed\n"
    assert captured.err == ""
    assert PRIVATE not in captured.out
    assert not dotenv_values(tmp_path / ".env")["TELEGRAM_SESSION_STRING"]


def test_cli_existing_session_stops_before_network(tmp_path, monkeypatch, capsys):
    setup_cli(tmp_path, monkeypatch, config(telegram_session_string=SecretStr(SESSION)))
    login = AsyncMock()
    monkeypatch.setattr(telegram_auth, "_login", login)
    assert telegram_auth.main() == 2
    login.assert_not_called()
    assert capsys.readouterr().out == "TELEGRAM_SESSION_NOT_SAVED code=session_already_present\n"


async def test_client_created_on_running_loop_uses_memory_and_no_updates(monkeypatch):
    import pyrogram

    calls = []
    api = client()

    def factory(name, **kwargs):
        assert asyncio.get_running_loop().is_running()
        calls.append(kwargs)
        return api

    monkeypatch.setattr(pyrogram, "Client", factory)
    monkeypatch.setattr(telegram_auth, "authorize", AsyncMock(return_value=SESSION))
    assert await telegram_auth._login(config()) == SESSION
    assert calls[0]["in_memory"] is calls[0]["no_updates"] is True
    assert calls[0]["sleep_threshold"] == 0
    assert "session_string" not in calls[0]
