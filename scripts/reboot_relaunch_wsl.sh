#!/bin/bash
# eDesk 重启落位脚本（批卅Х）：VM 被 wsl --shutdown 拆掉后，由 Windows
# Task Scheduler 的一次性任务重新起 VM 并调本脚本。6×10s 重试拉桌面，
# 日志写持久路径——/tmp 随 VM 蒸发，出过「排查无门」的事故，不许再用。
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/edesk"
LOG="$LOG_DIR/reboot.log"
mkdir -p "$LOG_DIR"
echo "== relaunch $(date) root=$ROOT ==" >> "$LOG"
for i in 1 2 3 4 5 6; do
  bash "$ROOT/scripts/start_desktop_wsl.sh" >> "$LOG" 2>&1
  # 只认现名：serve 由本项目启动器拉起，命令行固定是 `python3 -m edesk serve`。
  if ps -eo args | grep -qE 'edesk serv[e]'; then
    echo "relaunch ok (round $i)" >> "$LOG"
    exit 0
  fi
  echo "round $i: serve not up, retry in 10s" >> "$LOG"
  sleep 10
done
echo "relaunch FAILED after 6 rounds" >> "$LOG"
exit 1
