"""Checks use the dedicated migrated native PostgreSQL test database only."""

import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.engine import make_url

from app.config import Settings

url = make_url(Settings().database_url.get_secret_value())
if url.host not in ("127.0.0.1", "localhost") or url.port != 54339 or url.database != "gift_radar":
    raise SystemExit("unexpected_local_database_target")
env = os.environ.copy()
env["TEST_DATABASE_URL"] = url.set(database="gift_radar_test").render_as_string(hide_password=False)
env["DATABASE_URL"] = env["TEST_DATABASE_URL"]
focused = "--focused" in sys.argv
tonapi = "--tonapi" in sys.argv
causal = "--causal" in sys.argv
coverage = "--coverage" in sys.argv
patterns = (
    ["test_coverage_v2.py", "test_watcher_v2.py"] if coverage else
    ["test_learning_integrity_postgres.py", "test_learning_repository.py"] if causal else
    ["test_tonapi*.py"] if tonapi else
    ["test_learning*.py", "test_tonapi*.py", "test_analytics_repository.py",
     "test_getgems_postgres.py", "test_sales_research*.py", "test_official_evidence*.py",
     "test_simulation*.py"] if focused else []
)
tests = sorted({str(p) for pattern in patterns for p in Path("tests").glob(pattern)})
commands = {"pytest": [sys.executable, "-m", "pytest", "-q", "--tb=short", *tests]}
if not tonapi:
    commands.update(
        ruff=[str(Path(".venv/Scripts/ruff.exe")), "check", "app", "tests", "migrations"],
        mypy=[str(Path(".venv/Scripts/mypy.exe")), "app", "--follow-imports=silent"],
    )
report = {"started_at": datetime.now(UTC).isoformat(),
          "database": "dedicated_native_gift_radar_test", "production_truncated": False,
          "tests": tests or "full_suite", "checks": {}}
for name, command in commands.items():
    completed = subprocess.run(command, env=env, capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
    output = completed.stdout + completed.stderr
    status = {"status": "PASS" if completed.returncode == 0 else "FAIL",
              "exit_code": completed.returncode}
    if name == "pytest":
        for label in ("passed", "failed", "skipped", "error"):
            matches = re.findall(r"(\d+) " + label + r"\b", output)
            status[label] = int(matches[-1]) if matches else 0
    if completed.returncode:
        Path(".local-runtime/ml-integrity-" + name + "-failure.txt").write_text(output, encoding="utf-8")
    report["checks"][name] = status
    print(json.dumps({name: status}), flush=True)
report["completed_at"] = datetime.now(UTC).isoformat()
label = "coverage-postgres" if coverage else "temporal-postgres" if causal else "tonapi" if tonapi else "focused" if focused else "full"
dest = Path("docs/evidence/ml-" + label + "-validation.json")
if dest.exists():
    dest = dest.with_stem(dest.stem + "-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"))
dest.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
raise SystemExit(0 if all(s["status"] == "PASS" for s in report["checks"].values()) else 1)
