"""Open-only analysis links; no alert routing or eligibility changes."""

import re


def candidate_link(bot_username: str, candidate_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", bot_username):
        raise ValueError("INVALID_MINI_APP_USERNAME")
    if not re.fullmatch(r"[0-9a-f-]{1,64}", candidate_id):
        raise ValueError("INVALID_CANDIDATE_ID")
    return f"https://t.me/{bot_username}?startapp=candidate_{candidate_id}"
