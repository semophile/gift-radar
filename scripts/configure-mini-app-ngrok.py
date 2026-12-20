"""Interactive local token input: never pass the authtoken on a command line."""

import getpass
import json
import pathlib
import re
import subprocess

root = pathlib.Path(__file__).resolve().parents[1]
folder = root / ".local-runtime" / "mini-app-tools"
folder.mkdir(parents=True, exist_ok=True)
print("Gift Radar Mini App - ngrok account setup")
print("Open https://dashboard.ngrok.com/get-started/your-authtoken")
token = getpass.getpass("Paste authtoken (hidden), then Enter: ").strip()
if not re.fullmatch(r"[A-Za-z0-9_-]{15,256}", token):
    raise SystemExit("Invalid token format; nothing saved")
config = folder / "ngrok.yml"
if config.exists():
    raise SystemExit("Dedicated configuration already exists; preserved")
config.write_text(
    'version: "2"\nauthtoken: ' + json.dumps(token) + "\nweb_addr: 127.0.0.1:4045\n",
    encoding="utf-8",
)
token = ""
result = subprocess.run(
    [str(folder / "ngrok.exe"), "config", "check", "--config", str(config)],
    capture_output=True,
    timeout=15,
)
print("Configuration saved locally; secret not displayed.")
print("Configuration check: " + ("PASS" if result.returncode == 0 else "FAILED"))
input("Return to Codex and say ready. Press Enter to close.")
