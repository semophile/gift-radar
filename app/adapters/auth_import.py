"""Import one manually copied DevTools request as text; never execute or send it."""

import argparse
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values
from pydantic import SecretStr

from app.adapters.portals import PortalsAdapter
from app.adapters.tonnel import TonnelAdapter

MAX_INPUT_BYTES = 131_072
VALUE_FLAGS = {
    "-H",
    "--header",
    "-X",
    "--request",
    "--url",
    "-d",
    "--data",
    "--data-raw",
    "--data-binary",
    "-b",
    "--cookie",
    "-A",
    "--user-agent",
    "-e",
    "--referer",
}
BODY_FLAGS = {"-d", "--data", "--data-raw", "--data-binary"}


class AuthImportError(ValueError):
    """Only fixed safe error codes, never copied request material."""


@dataclass(frozen=True)
class ImportedAuth:
    source: str
    origin: str
    secret: SecretStr


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise AuthImportError("duplicate_json_field")
        result[key] = value
    return result


def _remove_line_continuations(raw: str) -> str:
    """Apply bash continuation rules while preserving literal single-quoted data."""
    result: list[str] = []
    quote: str | None = None
    index = 0
    while index < len(raw):
        char = raw[index]
        if char == "\\" and quote != "'" and index + 1 < len(raw):
            if raw[index + 1] == "\n":
                index += 2
                continue
            if raw[index + 1 : index + 3] == "\r\n":
                index += 3
                continue
            result.extend(raw[index : index + 2])
            index += 2
            continue
        if char in ("'", '"'):
            if quote is None:
                quote = char
            elif quote == char:
                quote = None
        result.append(char)
        index += 1
    return "".join(result)


def parse_copied_request(raw: str, source: str) -> ImportedAuth:
    if source not in ("portals", "tonnel"):
        raise AuthImportError("unknown_source")
    if len(raw.encode("utf-8")) > MAX_INPUT_BYTES or "\x00" in raw:
        raise AuthImportError("input_too_large_or_invalid")
    try:
        # Chrome: Copy as cURL (bash). This is parsing, never a shell invocation.
        tokens = shlex.split(_remove_line_continuations(raw.strip()))
    except ValueError:
        raise AuthImportError("copy_curl_bash") from None
    if not tokens or tokens[0] not in ("curl", "curl.exe"):
        raise AuthImportError("copy_curl_bash")
    urls: list[str] = []
    headers: dict[str, str] = {}
    method = None
    body = None
    index = 1
    while index < len(tokens):
        flag = tokens[index]
        if flag in VALUE_FLAGS:
            index += 1
            if index >= len(tokens):
                raise AuthImportError("malformed_curl")
            value = tokens[index]
            if flag in ("-H", "--header"):
                name, separator, header_value = value.partition(":")
                if not separator:
                    raise AuthImportError("malformed_header")
                name = name.strip().lower()
                if name == "authorization":
                    if name in headers:
                        raise AuthImportError("duplicate_authorization")
                    if any(ord(char) < 32 or ord(char) == 127 for char in header_value):
                        raise AuthImportError("auth_missing_or_invalid")
                    headers[name] = header_value.strip(" ")
            elif flag in ("-X", "--request"):
                if method is not None:
                    raise AuthImportError("duplicate_method")
                method = value.upper()
            elif flag == "--url":
                urls.append(value)
            elif flag in BODY_FLAGS:
                if body is not None:
                    raise AuthImportError("duplicate_body")
                body = value
            # Cookies, referrer, user agent are deliberately discarded.
        elif flag in ("--compressed", "--globoff"):
            pass
        elif flag.startswith("https://"):
            urls.append(flag)
        else:
            raise AuthImportError("copy_curl_bash")
        index += 1
    if len(urls) != 1:
        raise AuthImportError("one_request_required")
    if any(ord(char) < 32 or ord(char) == 127 for char in urls[0]):
        raise AuthImportError("origin_not_allowed")
    try:
        url = urlsplit(urls[0])
    except ValueError:
        raise AuthImportError("origin_not_allowed") from None
    origin = PortalsAdapter.origin if source == "portals" else TonnelAdapter.origin
    if (
        url.scheme != "https"
        or url.netloc != urlsplit(origin).netloc
        or url.fragment
        or not url.path.startswith("/api/")
        or any(part in url.path for part in ("%", "..", "\\", "//"))
    ):
        raise AuthImportError("origin_not_allowed")
    method = method or ("POST" if body is not None else "GET")
    secret: object = None
    if source == "portals":
        if method != "GET" or body is not None:
            raise AuthImportError("read_request_required")
        secret = headers.get("authorization", "")
        if not secret.startswith("tma "):
            raise AuthImportError("authorization_missing_or_unverified")
    else:
        if method != "POST" or url.path != TonnelAdapter.endpoint or body is None:
            raise AuthImportError("read_request_required")
        try:
            data = json.loads(body, object_pairs_hook=_unique_object)
        except (ValueError, RecursionError):
            raise AuthImportError("invalid_request_json") from None
        secret = data.get("user_auth") if isinstance(data, dict) else None
    if (
        not isinstance(secret, str)
        or not secret.strip()
        or secret == "tma "
        or len(secret) > 32_768
        or any(ord(char) < 32 or ord(char) == 127 for char in secret)
        or "${" in secret
    ):
        raise AuthImportError("auth_missing_or_invalid")
    return ImportedAuth(source, origin, SecretStr(secret))


def update_env_text(original: str, auth: ImportedAuth) -> str:
    key = "PORTALS_AUTH_TOKEN" if auth.source == "portals" else "TONNEL_AUTH_DATA"
    enabled = f"{auth.source.upper()}_ENABLED"
    assignment = re.compile(rf"^\s*(?:export\s+)?(?:{key}|{enabled})\s*=")
    lines = []
    for line in original.splitlines():
        if assignment.match(line):
            # The importer supports the documented single-line credential format only.
            value = line.split("=", 1)[1].strip()
            if value.startswith(("'", '"')) and not value.endswith(value[0]):
                raise AuthImportError("env_multiline_value_unsupported")
        else:
            lines.append(line)
    secret = auth.secret.get_secret_value()
    quoted = secret.replace("\\", "\\\\").replace("'", "\\'")
    lines.extend([f"{key}='{quoted}'", f"{enabled}=false"])
    result = "\n".join(lines) + "\n"
    if dotenv_values(stream=io.StringIO(result), interpolate=False).get(key) != secret:
        raise AuthImportError("env_roundtrip_failed")
    return result


def save_local_env(path: Path, auth: ImportedAuth) -> None:
    if path.is_symlink():
        raise AuthImportError("env_symlink_rejected")
    original = path.read_text(encoding="utf-8-sig") if path.exists() else "APP_MODE=paper\n"
    updated = update_env_text(original, auth)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=".env.auth-",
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("portals", "tonnel"), required=True)
    args = parser.parse_args()
    try:
        project = Path(__file__).resolve().parents[2]
        if (
            subprocess.run(
                ["git", "check-ignore", "--quiet", "--", ".env"],
                cwd=project,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            ).returncode
            != 0
        ):
            raise AuthImportError("env_not_gitignored")
        if (
            subprocess.run(
                ["git", "ls-files", "--error-unmatch", "--", ".env"],
                cwd=project,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            ).returncode
            == 0
        ):
            raise AuthImportError("env_tracked")
        raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise AuthImportError("input_too_large_or_invalid")
        auth = parse_copied_request(raw.decode("utf-8"), args.source)
        save_local_env(project / ".env", auth)
        print(f"AUTH_SAVED source={auth.source} origin={auth.origin} collectors_enabled=false")
        return 0
    except AuthImportError as exc:
        print(f"AUTH_NOT_SAVED code={exc}")
    except Exception:
        print("AUTH_NOT_SAVED code=local_import_failed")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
