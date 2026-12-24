#!/bin/bash

# Script to generate & Upload a video to YT Shorts

cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1

# Check which interpreter to use (python)
if [ -x venv/bin/python ]; then
  PYTHON=venv/bin/python
elif [ -x "$(command -v python3)" ]; then
  PYTHON=python3
else
  PYTHON=python
fi

if [ ! -f .mp/youtube.json ]; then
  echo "No YouTube accounts found. Create one first with: $PYTHON src/main.py"
  exit 1
fi

# Read .mp/youtube.json file and print the id and nickname of every account
accounts=$($PYTHON -c "
import json
for account in json.load(open('.mp/youtube.json', encoding='utf-8'))['accounts']:
    print(account['id'], account.get('nickname') or '')
") || exit 1

if [ -z "$accounts" ]; then
  echo "No YouTube accounts found. Create one first with: $PYTHON src/main.py"
  exit 1
fi

echo "What account do you want to upload the video to?"
echo "$accounts"

# Ask for the id
read -r -p "Enter the id: " id

# Check if the id is in the list
if [ -n "$id" ] && cut -d ' ' -f 1 <<< "$accounts" | grep -Fxq -- "$id"; then
  echo "ID found"
else
  echo "ID not found"
  exit 1
fi

# Run python script. It uses the language model from config.json, or the model given
# as first argument to this script. The video is kept in the drafts (output/).
$PYTHON src/cron.py youtube "$id" "$@"
