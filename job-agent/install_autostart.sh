#!/bin/bash
# Optional: start the agent automatically at login and restart it if it crashes (macOS launchd).
cd "$(dirname "$0")"; DIR="$(pwd)"
[ -x .venv/bin/python ] && [ -f .env ] || { echo "Сначала запусти: bash start.sh"; exit 1; }
PLIST="$HOME/Library/LaunchAgents/com.jobagent.plist"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.jobagent</string>
  <key>ProgramArguments</key><array><string>$DIR/.venv/bin/python</string><string>$DIR/agent.py</string></array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>StandardErrorPath</key><string>$DIR/data/launchd.err</string>
</dict></plist>
PL
launchctl unload "$PLIST" 2>/dev/null; launchctl load "$PLIST" && echo "Автозапуск включён. Остановить: кнопка ⏹ Стоп в боте, /off или «Остановить агента.command»"
