#!/usr/bin/env bash
# Install or remove the cross-review-watch systemd service + 60s timer.
# Works for both a laptop (--user, default, no sudo) and a Linux server (--system, root/sudo).
#
# Usage:
#   install-systemd.sh --config /abs/path/to/watch-repos.json [options]
#
# Options:
#   --config <path>      Absolute path to watch-repos.json (required unless --uninstall)
#   --work-dir <path>    Ephemeral checkout/lock/status dir (default: ~/.cache/project-harness-cross-review or /var/cache/cross-review)
#   --env-file <path>    Optional systemd EnvironmentFile (for GH_TOKEN / model tokens on servers)
#   --interval <sec>     Timer cadence in seconds (default: 60)
#   --user               Install as a user systemd unit in ~/.config/systemd/user (default)
#   --system             Install as a system systemd unit in /etc/systemd/system (for servers)
#   --run-as <user>      Linux user for --system mode (default: cross-review)
#   --uninstall          Stop, disable, and remove the unit files
#   --dry-run            Print rendered unit files without writing or enabling them
set -euo pipefail
shopt -s inherit_errexit 2>/dev/null || true

harness_root="$(cd "$(dirname "$0")/../../.." && pwd -P)"
watch_py="$harness_root/shared/cross-review/watch.py"

usage() {
  sed -n '2,17s/^# \{0,1\}//p' "$0" >&2
  exit 2
}

config=""
work_dir=""
env_file=""
interval="60"
scope="user"
run_as="cross-review"
uninstall=0
dry_run=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --config) [[ $# -ge 2 ]] || usage; config="$2"; shift 2 ;;
    --work-dir) [[ $# -ge 2 ]] || usage; work_dir="$2"; shift 2 ;;
    --env-file) [[ $# -ge 2 ]] || usage; env_file="$2"; shift 2 ;;
    --interval) [[ $# -ge 2 ]] || usage; interval="$2"; shift 2 ;;
    --user) scope="user"; shift ;;
    --system) scope="system"; shift ;;
    --run-as) [[ $# -ge 2 ]] || usage; run_as="$2"; shift 2 ;;
    --uninstall) uninstall=1; shift ;;
    --dry-run) dry_run=1; shift ;;
    -h | --help) usage ;;
    *) echo "unknown option: $1" >&2; usage ;;
  esac
done

unit_name="cross-review-watch"
if [[ "$scope" == "user" ]]; then
  unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
  ctl=(systemctl --user)
  default_work="${XDG_CACHE_HOME:-$HOME/.cache}/project-harness-cross-review"
else
  unit_dir="/etc/systemd/system"
  ctl=(systemctl)
  default_work="/var/cache/cross-review"
fi
work_dir="${work_dir:-$default_work}"

service_path="$unit_dir/$unit_name.service"
timer_path="$unit_dir/$unit_name.timer"

if ((uninstall)); then
  if ((dry_run)); then
    echo "dry-run  would disable/stop $unit_name.timer and remove $service_path $timer_path"
    exit 0
  fi
  "${ctl[@]}" disable --now "$unit_name.timer" 2>/dev/null || true
  rm -f "$service_path" "$timer_path"
  "${ctl[@]}" daemon-reload
  echo "removed  $unit_name.service and $unit_name.timer ($scope)"
  exit 0
fi

[[ -n "$config" ]] || { echo "error: --config is required" >&2; usage; }
[[ -f "$config" ]] || { echo "error: config file not found: $config" >&2; exit 1; }
case "$interval" in
  '' | *[!0-9]*) echo "error: --interval must be a positive integer" >&2; exit 2 ;;
esac
((interval >= 10)) || { echo "error: --interval must be >= 10" >&2; exit 2; }

config_abs="$(cd "$(dirname "$config")" && pwd -P)/$(basename "$config")"
python_bin="$(command -v python3)"
current_path="$PATH"

user_line=""
if [[ "$scope" == "system" ]]; then
  user_line="User=$run_as"
fi
env_line=""
if [[ -n "$env_file" ]]; then
  env_line="EnvironmentFile=-$env_file"
fi

service_content="$(cat <<EOF
[Unit]
Description=Cross-model PR review watcher (project-harness)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
${user_line}
${env_line}
Environment="PATH=$current_path"
ExecStart=$python_bin -I $watch_py --once --config $config_abs --work-dir $work_dir
PrivateTmp=true
NoNewPrivileges=true
EOF
)"

timer_content="$(cat <<EOF
[Unit]
Description=Run cross-model PR review watcher every ${interval}s

[Timer]
OnBootSec=30s
OnUnitActiveSec=${interval}s
AccuracySec=5s
Persistent=true

[Install]
WantedBy=timers.target
EOF
)"

if ((dry_run)); then
  echo "=== $service_path ==="
  printf '%s\n' "$service_content"
  echo "=== $timer_path ==="
  printf '%s\n' "$timer_content"
  exit 0
fi

mkdir -p "$unit_dir" "$work_dir"
printf '%s\n' "$service_content" | awk 'NF || prev { print } { prev = NF }' >"$service_path"
printf '%s\n' "$timer_content" >"$timer_path"

"${ctl[@]}" daemon-reload
"${ctl[@]}" enable --now "$unit_name.timer"
echo "enabled  $unit_name.timer ($scope, every ${interval}s)"
if [[ "$scope" == "user" ]]; then
  echo "logs     journalctl --user -u $unit_name.service -f"
else
  echo "logs     journalctl -u $unit_name.service -f"
fi
