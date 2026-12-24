#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

echo "[setup] Root: $ROOT_DIR"

is_python_312() {
  "$1" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))' >/dev/null 2>&1
}

PYTHON_BIN="${ROOT_DIR}/venv/bin/python"
if [[ -e "venv" ]]; then
  if ! is_python_312 "$PYTHON_BIN"; then
    echo "[setup] ERROR: venv/ does not use Python 3.12 ($("$PYTHON_BIN" --version 2>&1 || true))." >&2
    echo "[setup] KittenTTS cannot be installed on Python 3.13 or newer." >&2
    echo "[setup] Delete the venv/ directory and run this script again." >&2
    exit 1
  fi
else
  BASE_PYTHON=""
  for candidate in python3.12 python3 python; do
    if is_python_312 "$candidate"; then
      BASE_PYTHON="$candidate"
      break
    fi
  done

  if [[ -n "$BASE_PYTHON" ]]; then
    "$BASE_PYTHON" -m venv venv
  else
    echo "[setup] ERROR: Python 3.12 was not found (python3 is $(python3 --version 2>&1 || true))." >&2
    echo "[setup] KittenTTS cannot be installed on Python 3.13 or newer." >&2
    echo "[setup] Install Python 3.12 and run this script again, for example with:" >&2
    echo "[setup]   macOS:          brew install python@3.12" >&2
    echo "[setup]   Ubuntu 24.04:   sudo apt install python3.12 python3.12-venv" >&2
    echo "[setup]   Any system:     uv venv --python 3.12 --seed venv   (https://docs.astral.sh/uv/)" >&2
    exit 1
  fi
  echo "[setup] Created virtual environment at venv/"
fi

if [[ ! -f "config.json" ]]; then
  cp config.example.json config.json
  echo "[setup] Created config.json from config.example.json"
fi

"$PYTHON_BIN" -m ensurepip --upgrade >/dev/null 2>&1 || true
"$PYTHON_BIN" -m pip install --upgrade pip setuptools wheel
"$PYTHON_BIN" -m pip install -r requirements.txt

"$PYTHON_BIN" - <<'PY'
import json
import os
import sys

import requests

sys.path.insert(0, "scripts")
from preflight_local import find_firefox_profile

cfg_path = os.path.join(os.getcwd(), "config.json")

try:
    with open(cfg_path, "r", encoding="utf-8-sig") as f:
        cfg = json.load(f)
except ValueError as exc:
    sys.exit(f"[setup] ERROR: {cfg_path} is not valid JSON: {exc}")

# Only fill in what is still empty, never change what the user configured.
changes = {}

if not cfg.get("firefox_profile"):
    firefox_profile = find_firefox_profile()
    if firefox_profile:
        changes["firefox_profile"] = firefox_profile
    else:
        print("[setup] No Firefox profile found. See docs/Configuration.md.")

uses_ollama = (cfg.get("llm_provider") or "ollama") == "ollama"
if uses_ollama and not cfg.get("ollama_model"):
    preferred = [
        "glm-4.7-flash:latest",
        "qwen3:14b",
        "phi4:latest",
        "phi4:14b",
        "gpt-oss:20b",
        "deepseek-r1:32b",
    ]
    base_url = (cfg.get("ollama_base_url") or "http://127.0.0.1:11434").rstrip("/")
    try:
        payload = requests.get(f"{base_url}/api/tags", timeout=5).json()
        installed = [m.get("name") for m in payload.get("models") or []]
    except (requests.RequestException, ValueError, AttributeError):
        installed = []

    selected = next((model for model in preferred if model in installed), None)
    if selected:
        changes["ollama_model"] = selected

if changes:
    cfg.update(changes)
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
        f.write("\n")
    for key, value in changes.items():
        print(f"[setup] Set {key}={value}")
else:
    print("[setup] config.json was not changed")
PY

echo "[setup] Running local preflight..."
echo ""
if ! "$PYTHON_BIN" scripts/preflight_local.py; then
  echo "[setup] Fix the issues above, then check again with: venv/bin/python scripts/preflight_local.py"
fi

echo ""
echo "[setup] Done."
echo "[setup] Start with: source venv/bin/activate && python src/cli.py dashboard"
echo "[setup] The menu in the terminal: python src/main.py"
