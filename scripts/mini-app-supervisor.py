"""Independent presentation/tunnel supervisor; never starts Radar collectors."""

import json
import msvcrt
import pathlib
import socket
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
STATE = ROOT / ".local-runtime" / "mini-app-tools"


def main():
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / "supervisor.lock").open("a+b") as lock:
        lock.seek(0)
        lock.write(b"0")
        lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return
        children = {}
        commands = {
            "presentation": [
                sys.executable,
                "-m",
                "uvicorn",
                "presentation.bridge:app",
                "--host",
                "127.0.0.1",
                "--port",
                "8010",
                "--no-access-log",
                "--no-proxy-headers",
                "--log-level",
                "critical",
            ],
            "tunnel": [
                str(STATE / "ngrok.exe"),
                "start",
                "radar-presentation",
                "--config",
                str(STATE / "ngrok.yml"),
                "--log=false",
            ],
        }
        try:
            while True:
                for name, command in commands.items():
                    child = children.get(name)
                    if child is not None and child.poll() is None:
                        continue
                    # Never replace an unrelated listener or start duplicate origins.
                    if name == "presentation":
                        with socket.socket() as probe:
                            if probe.connect_ex(("127.0.0.1", 8010)) == 0:
                                continue
                    children[name] = subprocess.Popen(
                        command,
                        cwd=ROOT,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                (STATE / "supervisor-status.json").write_text(
                    json.dumps(
                        {
                            "updated_unix": time.time(),
                            "children": {
                                name: {"pid": p.pid, "alive": p.poll() is None}
                                for name, p in children.items()
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                time.sleep(15)
        finally:
            for child in children.values():
                if child.poll() is None:
                    child.terminate()


if __name__ == "__main__":
    main()
