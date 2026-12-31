#!/bin/bash
# One-time setup on your Mac:  bash setup.sh
set -e
cd "$(dirname "$0")"
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
echo
echo "Done. Next:"
echo "  export ANTHROPIC_API_KEY=sk-ant-..."
echo "  source .venv/bin/activate && python -m tango --text     # try typed mode first"
echo "  python -m tango --voice                                 # push-to-talk"
echo "  python -m tango --wake                                  # say 'Tango'"
echo "macOS will ask for Microphone access for your terminal on first voice use."
