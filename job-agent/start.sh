#!/bin/bash
# Usage: bash start.sh [--check | --dry | --once]
cd "$(dirname "$0")" || exit 1

# pick a Python 3.9+ (Homebrew first, then system)
PY=""
for c in /opt/homebrew/bin/python3 "$HOME/.homebrew/bin/python3" /usr/local/bin/python3 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,9) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done
[ -z "$PY" ] && { echo "Нужен Python 3.9+. Установи: brew install python"; exit 1; }

if [ ! -x .venv/bin/python ]; then
  echo "Первый запуск: ставлю зависимости…"
  "$PY" -m venv .venv && ./.venv/bin/pip install -q --upgrade pip && ./.venv/bin/pip install -q -r requirements.txt \
    || { echo "Не удалось установить зависимости (нет интернета?)"; rm -rf .venv; exit 1; }
fi

if ! ./.venv/bin/python -c "import playwright, cryptography" 2>/dev/null; then
  echo "Ставлю модуль автоотклика (Playwright)…"
  ./.venv/bin/pip install -q -r requirements.txt || { echo "Не удалось установить Playwright"; exit 1; }
  [ -d "/Applications/Google Chrome.app" ] || ./.venv/bin/python -m playwright install chromium
fi

if [ ! -f .env ]; then
  cp .env.example .env
  echo "Создал файл .env — вставь в него GEMINI_API_KEY и TELEGRAM_BOT_TOKEN, сохрани и запусти снова: bash start.sh"
  open -e .env 2>/dev/null
  exit 0
fi
if [ "$1" = "--import-chrome" ]; then
  exec ./.venv/bin/python import_chrome.py
fi
exec ./.venv/bin/python agent.py "$@"
