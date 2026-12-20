import io
import json
import shlex
import sys
from types import SimpleNamespace

import pytest
from dotenv import dotenv_values

from app.adapters import auth_import
from app.adapters.auth_import import (
    AuthImportError,
    parse_copied_request,
    save_local_env,
    update_env_text,
)

PORTALS_URL = "https://portal-market.com/api/nfts/search?limit=20&offset=0"
TONNEL_URL = "https://gifts2.tonnel.network/api/pageGifts"
PORTALS_SECRET = "tma query_id=synthetic-query&auth_date=1&hash=synthetic-hash"
TONNEL_SECRET = "query_id=synthetic-query&auth_date=1&hash=synthetic-hash"


def portals_request(secret=PORTALS_SECRET, url=PORTALS_URL, extra=""):
    return f"curl {shlex.quote(url)} -H {shlex.quote('Authorization: ' + secret)} {extra}"


def tonnel_request(secret=TONNEL_SECRET, url=TONNEL_URL, extra="", **fields):
    body = json.dumps({"page": 1, "limit": 20, "user_auth": secret, **fields})
    return f"curl {shlex.quote(url)} --data-raw {shlex.quote(body)} {extra}"


@pytest.mark.parametrize("path", ["nfts/search?limit=20", "collections?limit=10", "config"])
def test_portals_imports_auth_without_requiring_a_specific_read_route(path):
    request = portals_request(url=f"https://portal-market.com/api/{path}")
    imported = parse_copied_request(request, "portals")
    assert imported.source == "portals"
    assert imported.origin == "https://portal-market.com"
    assert imported.secret.get_secret_value() == PORTALS_SECRET
    assert PORTALS_SECRET not in repr(imported)
    assert "**********" in repr(imported)


def test_tonnel_imports_only_auth_from_copied_read_request():
    imported = parse_copied_request(
        tonnel_request(extra="-X POST --compressed"), "tonnel"
    )
    assert imported.secret.get_secret_value() == TONNEL_SECRET
    assert imported.origin == "https://gifts2.tonnel.network"
    assert TONNEL_SECRET not in repr(imported)


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_parsing_curl_bash_line_continuations_does_not_execute_it(monkeypatch, newline):
    def forbidden(*args, **kwargs):
        pytest.fail("A copied request must never be executed")

    monkeypatch.setattr(auth_import.subprocess, "run", forbidden)
    request = (
        f"curl --url {shlex.quote(PORTALS_URL)} \\{newline}"
        f"  --header {shlex.quote('authorization: ' + PORTALS_SECRET)} \\{newline}"
        "  --compressed --globoff"
    )
    assert parse_copied_request(request, "portals").secret.get_secret_value() == PORTALS_SECRET


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_double_quoted_header_continuation_follows_bash_rules(newline):
    copied_request = (
        f"curl {shlex.quote(PORTALS_URL)} "
        f'-H "Authorization: tma synthetic-before\\{newline}synthetic-after"'
    )
    imported = parse_copied_request(copied_request, "portals")
    assert imported.secret.get_secret_value() == "tma synthetic-beforesynthetic-after"


def test_escaped_quote_does_not_change_scanner_quote_state():
    # shlex.quote emits adjacent single/double-quoted segments for an apostrophe.
    secret = "tma synthetic'quote\\backslash\"double"
    copied_request = portals_request(secret) + " \\\n--compressed"
    imported = parse_copied_request(copied_request, "portals")
    assert imported.secret.get_secret_value() == secret


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/api/nfts/search",
        "https://portals-market.com/api/nfts/search",
        "https://portal-market.com.evil.example/api/nfts/search",
        "https://synthetic@portal-market.com/api/nfts/search",
        "https://portal-market.com:443/api/nfts/search",
        "http://portal-market.com/api/nfts/search",
        "https://portal-market.com/api/nfts/search#synthetic",
        "https://portal-market.com/other/nfts/search",
        "https://portal-market.com/api/../nfts/search",
        "https://portal-market.com/api/%6efts/search",
        "https://portal-market.com/api//nfts/search",
        "https://portal-\nmarket.com/api/nfts/search",
        "https://portal-market.com/api/nfts/\tsearch",
    ],
)
def test_portals_rejects_unverified_origin_and_noncanonical_path(url):
    with pytest.raises(AuthImportError):
        parse_copied_request(portals_request(url=url), "portals")


@pytest.mark.parametrize(
    ("source", "copied_request"),
    [
        ("portals", portals_request(extra="-X POST")),
        ("portals", portals_request(extra="--data-raw '{}'")),
        ("portals", portals_request(extra=f"--url {shlex.quote(PORTALS_URL)}")),
        ("portals", portals_request(extra="-H 'Authorization: tma synthetic-duplicate'")),
        ("portals", portals_request(extra="-X GET --request GET")),
        ("portals", portals_request(secret="partners synthetic-partner-token")),
        ("portals", "curl https://portal-market.com/api/nfts/search"),
        ("portals", portals_request(extra="--output synthetic-response.json")),
        ("portals", portals_request(extra="; echo synthetic-shell-command")),
        ("portals", portals_request(extra="-H malformed-header")),
        ("portals", portals_request(extra="-H")),
        ("portals", "curl.exe ^\n  https://portal-market.com/api/nfts/search"),
        ("portals", "fetch('https://portal-market.com/api/nfts/search')"),
        ("portals", "curl 'unterminated"),
        ("portals", ""),
        ("tonnel", tonnel_request(url="https://gifts2.tonnel.network/api/buyGift")),
        ("tonnel", tonnel_request(extra="-X GET")),
        ("tonnel", tonnel_request(extra="--data '{}'")),
        ("tonnel", tonnel_request(url="https://portal-market.com/api/pageGifts")),
        ("tonnel", f"curl {TONNEL_URL} -X POST"),
        ("tonnel", f"curl {TONNEL_URL} --data-raw '{{}}'"),
        ("tonnel", f"curl {TONNEL_URL} --data-raw '[]'"),
        ("tonnel", f"curl {TONNEL_URL} --data-raw 'invalid-json-synthetic'"),
        (
            "tonnel",
            f"curl {TONNEL_URL} --data-raw "
            "'{\"user_auth\":\"synthetic-one\",\"user_auth\":\"synthetic-two\"}'",
        ),
    ],
)
def test_ambiguous_or_unsupported_requests_fail_without_echoing_input(source, copied_request):
    with pytest.raises(AuthImportError) as error:
        parse_copied_request(copied_request, source)
    assert "synthetic" not in str(error.value)
    assert "http" not in str(error.value)


@pytest.mark.parametrize("source", ["portals", "tonnel"])
@pytest.mark.parametrize(
    "suffix", ["", "\n", "\\\n", "\r", "\t", "\x00", "\x7f", "${SYNTHETIC}"]
)
def test_secrets_reject_empty_values_control_characters_and_interpolation(source, suffix):
    secret = "" if not suffix else f"synthetic-before{suffix}synthetic-after"
    request = portals_request("tma " + secret) if source == "portals" else tonnel_request(secret)
    with pytest.raises(AuthImportError) as error:
        parse_copied_request(request, source)
    assert "synthetic" not in str(error.value)


@pytest.mark.parametrize("source", ["portals", "tonnel"])
def test_oversized_credentials_and_requests_are_rejected(source):
    request = portals_request("tma " + "x" * 32_769) if source == "portals" else tonnel_request(
        "x" * 32_769
    )
    with pytest.raises(AuthImportError):
        parse_copied_request(request, source)
    with pytest.raises(AuthImportError, match="input_too_large_or_invalid"):
        parse_copied_request("x" * (auth_import.MAX_INPUT_BYTES + 1), source)


@pytest.mark.parametrize("control", ["\n", "\r", "\t"])
def test_portals_does_not_silently_strip_control_characters_from_credentials(control):
    with pytest.raises(AuthImportError):
        parse_copied_request(portals_request(PORTALS_SECRET + control), "portals")


def test_unknown_source_is_rejected():
    with pytest.raises(AuthImportError, match="unknown_source"):
        parse_copied_request(portals_request(), "unknown")


@pytest.mark.parametrize("source", ["portals", "tonnel"])
def test_env_update_preserves_other_settings_removes_duplicates_and_is_idempotent(source):
    prefix = source.upper()
    other_prefix = "TONNEL" if source == "portals" else "PORTALS"
    original = (
        "# Synthetic environment only\nAPP_MODE=paper\nCOLLECT_INTERVAL_SECONDS=301\n"
        f"{prefix}_AUTH_{'TOKEN' if source == 'portals' else 'DATA'}='synthetic-old'\n"
        f"export {prefix}_AUTH_{'TOKEN' if source == 'portals' else 'DATA'}=synthetic-old-2\n"
        f"{prefix}_ENABLED=true\n{prefix}_ENABLED=true\n{other_prefix}_ENABLED=true\n"
        f"{other_prefix}_AUTH_{'DATA' if source == 'portals' else 'TOKEN'}='synthetic-other'\n"
    )
    request = portals_request() if source == "portals" else tonnel_request()
    imported = parse_copied_request(request, source)
    updated = update_env_text(original, imported)
    values = dotenv_values(stream=io.StringIO(updated), interpolate=False)
    assert values["APP_MODE"] == "paper"
    assert values["COLLECT_INTERVAL_SECONDS"] == "301"
    assert values[f"{prefix}_ENABLED"] == "false"
    assert values[f"{other_prefix}_ENABLED"] == "true"
    selected_key = f"{prefix}_AUTH_{'TOKEN' if source == 'portals' else 'DATA'}"
    assert values[selected_key] == imported.secret.get_secret_value()
    assert updated.count(selected_key + "=") == 1
    assert updated.count(f"{prefix}_ENABLED=") == 1
    assert "synthetic-old" not in updated
    assert "synthetic-other" in updated
    assert update_env_text(updated, imported) == updated


@pytest.mark.parametrize("source", ["portals", "tonnel"])
def test_temp_env_roundtrips_quotes_backslashes_and_discards_cookies_and_extra_user_data(
    source, tmp_path
):
    secret = "synthetic'quote\\backslash\"double#comment"
    if source == "portals":
        secret = "tma " + secret
        request = portals_request(
            secret, extra="-b 'synthetic-cookie=never-persist' -A synthetic-agent"
        )
        key = "PORTALS_AUTH_TOKEN"
    else:
        request = tonnel_request(
            secret,
            extra="--cookie 'synthetic-cookie=never-persist' -e https://synthetic.example/",
            user={"id": 123456, "name": "synthetic-private-name"},
            extra_data="synthetic-private-payload",
        )
        key = "TONNEL_AUTH_DATA"
    path = tmp_path / ".env"
    path.write_text("APP_MODE=paper\nCOLLECT_INTERVAL_SECONDS=301\n", encoding="utf-8")
    save_local_env(path, parse_copied_request(request, source))
    saved = path.read_text(encoding="utf-8")
    assert dotenv_values(path, interpolate=False)[key] == secret
    assert "COLLECT_INTERVAL_SECONDS=301" in saved
    assert "synthetic-cookie" not in saved
    assert "synthetic-private" not in saved
    assert "synthetic-agent" not in saved
    assert "synthetic.example" not in saved
    assert not list(tmp_path.glob(".env.auth-*.tmp"))


def test_multiline_selected_env_value_is_rejected_without_changing_the_file(tmp_path):
    path = tmp_path / ".env"
    original = "PORTALS_AUTH_TOKEN='synthetic-line-one\nsynthetic-line-two'\n"
    path.write_text(original, encoding="utf-8")
    with pytest.raises(AuthImportError, match="env_multiline_value_unsupported"):
        save_local_env(path, parse_copied_request(portals_request(), "portals"))
    assert path.read_text(encoding="utf-8") == original


def synthetic_cli(monkeypatch, tmp_path, request, source="portals", ignored=True, tracked=False):
    # main derives its project path from __file__; all writes stay inside this pytest directory.
    monkeypatch.setattr(auth_import, "__file__", str(tmp_path / "app/adapters/auth_import.py"))
    monkeypatch.setattr(sys, "argv", ["auth_import", "--source", source])
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(request.encode("utf-8"))))

    def fake_git(command, **kwargs):
        assert command[0] == "git"
        assert kwargs["cwd"] == tmp_path
        assert kwargs["stdout"] == auth_import.subprocess.DEVNULL
        assert kwargs["stderr"] == auth_import.subprocess.DEVNULL
        if command[1] == "check-ignore":
            return SimpleNamespace(returncode=0 if ignored else 1)
        assert command[1] == "ls-files"
        return SimpleNamespace(returncode=0 if tracked else 1)

    monkeypatch.setattr(auth_import.subprocess, "run", fake_git)
    return auth_import.main()


def test_cli_success_prints_only_safe_metadata(monkeypatch, tmp_path, capsys):
    result = synthetic_cli(monkeypatch, tmp_path, portals_request())
    captured = capsys.readouterr()
    assert result == 0
    assert captured.err == ""
    assert captured.out == (
        "AUTH_SAVED source=portals origin=https://portal-market.com collectors_enabled=false\n"
    )
    assert PORTALS_SECRET not in captured.out
    values = dotenv_values(tmp_path / ".env", interpolate=False)
    assert values["PORTALS_AUTH_TOKEN"] == PORTALS_SECRET


@pytest.mark.parametrize(
    ("ignored", "tracked", "copied_request", "error_code"),
    [
        (False, False, portals_request(), "env_not_gitignored"),
        (True, True, portals_request(), "env_tracked"),
        (True, False, portals_request(extra="-X POST"), "read_request_required"),
        (True, False, "synthetic-private-invalid-request", "copy_curl_bash"),
    ],
)
def test_cli_errors_never_write_or_echo_the_request(
    monkeypatch, tmp_path, capsys, ignored, tracked, copied_request, error_code
):
    result = synthetic_cli(monkeypatch, tmp_path, copied_request, ignored=ignored, tracked=tracked)
    captured = capsys.readouterr()
    assert result == 2
    assert captured.out == f"AUTH_NOT_SAVED code={error_code}\n"
    assert captured.err == ""
    assert "synthetic" not in captured.out
    assert not (tmp_path / ".env").exists()
