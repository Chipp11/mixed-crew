#!/bin/bash
# Sign in to the sandbox, check all three tools, then run one new seed.
cd "$(dirname "$0")" || exit 1
python3 run.py --login || exit 1
echo; echo "Checking each tool with one small call..."
python3 run.py --check || exit 1
echo; echo "Running new seeds. This uses your plan limits."
if command -v caffeinate >/dev/null; then
  caffeinate -i python3 run.py "$@"      # keeps the Mac awake
else
  python3 run.py "$@"
fi
