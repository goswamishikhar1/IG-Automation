#!/bin/bash
set -e
cd "$(dirname "$0")/backend"
[ ! -d ".venv" ] && python3 -m venv .venv
source .venv/bin/activate
pip install -q -r requirements.txt
echo ""
echo "  InstaFlow v2 - http://localhost:8000"
echo "  Webhook URL:   http://localhost:8000/webhook"
echo ""
python3 main.py
