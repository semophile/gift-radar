"""Fail-closed entrypoint for a dedicated loopback HTTPS tunnel origin."""

import os

from dotenv import load_dotenv

from presentation.reader import ROOT
from presentation.server import create_app
from presentation.telegram_auth import TelegramOwnerAuth

load_dotenv(ROOT / ".env.mini-app", override=False)
auth = TelegramOwnerAuth(
    int(os.environ["RADAR_MINI_APP_BOT_ID"]),
    int(os.environ["RADAR_OWNER_TELEGRAM_ID"]),
)
origins = tuple(filter(None, os.environ.get("RADAR_MINI_APP_ORIGINS", "").split(",")))
if not origins or any(not o.startswith("https://") or "*" in o for o in origins):
    raise RuntimeError("PRESENTATION_EXACT_HTTPS_ORIGINS_REQUIRED")
app = create_app(telegram_auth=auth, allowed_origins=origins)
