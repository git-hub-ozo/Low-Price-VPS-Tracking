#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is required." >&2
  exit 1
fi

if [ ! -f "$SCRIPT_DIR/config.json" ]; then
  cp "$SCRIPT_DIR/config.example.json" "$SCRIPT_DIR/config.json"
  echo "Created config.json from config.example.json. Please edit config.json with your Bark key and WHMCS credentials."
fi

chmod +x "$SCRIPT_DIR/vps_monitor.py"

CRON_CMD="0 * * * * $(command -v python3) $SCRIPT_DIR/vps_monitor.py --config $SCRIPT_DIR/config.json >> $SCRIPT_DIR/monitor.log 2>&1"

if command -v crontab >/dev/null 2>&1; then
  EXISTING="$(crontab -l 2>/dev/null || true)"
  if printf '%s\n' "$EXISTING" | grep -Fq "$SCRIPT_DIR/vps_monitor.py"; then
    echo "Hourly cron job already installed."
  else
    { printf '%s\n' "$EXISTING"; printf '%s\n' "$CRON_CMD"; } | sed '/^$/d' | crontab -
    echo "Installed hourly cron job:"
    echo "  $CRON_CMD"
  fi
else
  echo "crontab not found. Run manually or add to systemd timer:"
  echo "  $CRON_CMD"
fi
