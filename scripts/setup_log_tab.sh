#!/bin/bash
HERDR=/opt/devbox/root/.local/bin/herdr

echo "Creating Log Panel tab in AI-Review workspace (wC)..."

 tab create --workspace wC --label "Log Panel" --cwd /opt/AI-Review

echo ""
echo "Next steps:"
echo "1. Copy the pane ID from the JSON response above (look for 'pane_id' in 'root_pane')"
echo "2. Run the log viewer in that pane:"
echo "    pane run <pane_id> /opt/devbox/opt/AI-Review/scripts/log_panel.py"
echo ""
echo "Or to focus the new tab:"
echo "    tab focus wC:t2"
