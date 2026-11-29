#!/usr/bin/env bash
# 자산관리 봇 설치 (macOS / Linux). 저장소 폴더에서: bash scripts/install_unix.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
command -v python3 >/dev/null || { echo "Python 3.10 이상이 필요합니다"; exit 1; }
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -e .
[ -f .env ] || cp .env.example .env
[ -f config/portfolio.yaml ] || cp config/portfolio.example.yaml config/portfolio.yaml
mkdir -p data

if [ "$(uname)" = "Darwin" ]; then
  PLIST="$HOME/Library/LaunchAgents/com.finagent.bot.plist"
  cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.finagent.bot</string>
  <key>ProgramArguments</key><array><string>$ROOT/.venv/bin/fin-agent-discord</string></array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$ROOT/data/bot.log</string>
  <key>StandardErrorPath</key><string>$ROOT/data/bot.log</string>
</dict></plist>
PL
  START="launchctl load -w $PLIST"
  STOP="launchctl unload $PLIST"
else
  UNIT="$HOME/.config/systemd/user/fin-agent.service"
  mkdir -p "$(dirname "$UNIT")"
  cat > "$UNIT" <<UN
[Unit]
Description=Financial manager Discord bot
After=network-online.target

[Service]
WorkingDirectory=$ROOT
ExecStart=$ROOT/.venv/bin/fin-agent-discord
Restart=always
RestartSec=30

[Install]
WantedBy=default.target
UN
  systemctl --user daemon-reload
  START="systemctl --user enable --now fin-agent && loginctl enable-linger $USER"
  STOP="systemctl --user stop fin-agent"
fi

echo
echo "설치 완료. 다음 단계:"
echo "  1) .env 와 config/portfolio.yaml 편집"
echo "  2) .venv/bin/fin-agent doctor     (설정 점검 + 키움에 등록할 공인 IP 확인)"
echo "  3) 시작: $START"
echo "     중지: $STOP"
