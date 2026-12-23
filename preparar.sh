#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
python3 - <<'PY'
import sys, sqlite3, json, pathlib, platform, shutil
if sys.version_info < (3, 11):
    raise SystemExit("Python 3.11 or newer is required")
print("Python", platform.python_version(), "SQLite", sqlite3.sqlite_version)
print("Free space (GiB)", shutil.disk_usage(".").free // 2**30)
data = json.loads(pathlib.Path("fixtures/scenarios.json").read_text())
if len(data["steps"]) != 10:
    raise SystemExit("Unexpected number of scenarios for v0.2")
PY
python3 oracle.py
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  git log -1 --format='%h %s'
  git status --short
fi
echo "References verified. See README.md and docs/contract.md to continue."
