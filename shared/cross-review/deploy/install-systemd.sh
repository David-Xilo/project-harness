#!/usr/bin/env bash
# Install or remove the cross-review-watch supervisor (non-blocking --daemon service by
# default, or --mode timer oneshot) and cross-review-threads (30s independent thread-status
# sync) systemd units.
# Works for both a laptop (--user, default, no sudo) and a Linux server (--system, root/sudo).
#
# Usage:
#   install-systemd.sh --config /abs/path/to/watch-repos.json [options]
#
# Options:
#   --config <path>          Absolute path to watch-repos.json (required unless --uninstall)
#   --work-dir <path>        Ephemeral checkout/lock/status dir (default: ~/.cache/project-harness-cross-review or /var/cache/cross-review)
#   --env-file <path>        Optional systemd EnvironmentFile (for GH_TOKEN / model tokens on servers)
#   --interval <sec>         Review discovery cadence in seconds (default: 20)
#   --thread-interval <sec>  Independent thread-status sync cadence in seconds (default: 20)
#   --mode <daemon|timer>    Run watch.py as a continuous non-blocking daemon (default) or oneshot timer
#   --user                   Install as user systemd units in ~/.config/systemd/user (default)
#   --system                 Install as system systemd units in /etc/systemd/system (for servers)
#   --run-as <user>          Linux user for --system mode (default: cross-review)
#   --uninstall              Stop, disable, and remove all unit files
#   --dry-run                Print rendered unit files without writing or enabling them
set -euo pipefail
shopt -s inherit_errexit 2>/dev/null || true

harness_root="$(cd "$(dirname "$0")/../../.." && pwd -P)"
watch_py="$harness_root/shared/cross-review/watch.py"

usage() {
  sed -n '2,21s/^# \{0,1\}//p' "$0" >&2
  exit 2
}

config=""
work_dir=""
env_file=""
interval="20"
thread_interval="20"
run_mode="daemon"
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
    --thread-interval) [[ $# -ge 2 ]] || usage; thread_interval="$2"; shift 2 ;;
    --mode) [[ $# -ge 2 ]] || usage; run_mode="$2"; shift 2 ;;
    --user) scope="user"; shift ;;
    --system) scope="system"; shift ;;
    --run-as) [[ $# -ge 2 ]] || usage; run_as="$2"; shift 2 ;;
    --uninstall) uninstall=1; shift ;;
    --dry-run) dry_run=1; shift ;;
    -h | --help) usage ;;
    *) echo "unknown option: $1" >&2; usage ;;
  esac
done

case "$run_mode" in
  daemon | timer) ;;
  *) echo "error: --mode must be daemon or timer, got: $run_mode" >&2; exit 2 ;;
esac

unit_name="cross-review-watch"
threads_unit_name="cross-review-threads"
if [[ "$scope" == "user" ]]; then
  unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
  bin_dir="${XDG_BIN_HOME:-$HOME/.local/bin}"
  ctl=(systemctl --user)
  default_work="${XDG_CACHE_HOME:-$HOME/.cache}/project-harness-cross-review"
  wanted_by="default.target"
else
  unit_dir="/etc/systemd/system"
  bin_dir=""
  ctl=(systemctl)
  default_work="/var/cache/cross-review"
  wanted_by="multi-user.target"
fi
work_dir="${work_dir:-$default_work}"

service_path="$unit_dir/$unit_name.service"
timer_path="$unit_dir/$unit_name.timer"
threads_service_path="$unit_dir/$threads_unit_name.service"
threads_timer_path="$unit_dir/$threads_unit_name.timer"

link_helper_bins() {
  [[ -n "$bin_dir" ]] || return 0
  mkdir -p "$bin_dir"
  local helper src dst
  for helper in cross-review-status cross-review-resolve; do
    src="$harness_root/shared/cross-review/bin/$helper"
    dst="$bin_dir/$helper"
    if [[ -e "$dst" && ! -L "$dst" ]]; then
      echo "kept     $dst (not a symlink; remove manually to link $src)" >&2
      continue
    fi
    ln -sfn "$src" "$dst"
    echo "linked   $dst -> $src"
  done
}

unlink_helper_bins() {
  [[ -n "$bin_dir" ]] || return 0
  local helper src dst cur
  for helper in cross-review-status cross-review-resolve; do
    src="$harness_root/shared/cross-review/bin/$helper"
    dst="$bin_dir/$helper"
    if [[ -L "$dst" ]]; then
      cur="$(readlink "$dst" 2>/dev/null || true)"
      if [[ "$cur" == "$src" ]]; then
        rm -f "$dst"
        echo "unlinked $dst"
      fi
    fi
  done
}

if ((uninstall)); then
  if ((dry_run)); then
    echo "dry-run  would disable/stop $unit_name.{service,timer} and $threads_unit_name.timer and remove unit files"
    if [[ -n "$bin_dir" ]]; then
      echo "dry-run  would unlink cross-review-status and cross-review-resolve in $bin_dir"
    fi
    exit 0
  fi
  "${ctl[@]}" disable --now "$unit_name.service" "$unit_name.timer" "$threads_unit_name.timer" 2>/dev/null || true
  rm -f "$service_path" "$timer_path" "$threads_service_path" "$threads_timer_path"
  "${ctl[@]}" daemon-reload
  unlink_helper_bins
  echo "removed  $unit_name.{service,timer} and $threads_unit_name.{service,timer} ($scope)"
  exit 0
fi

[[ -n "$config" ]] || { echo "error: --config is required" >&2; usage; }
[[ -f "$config" ]] || { echo "error: config file not found: $config" >&2; exit 1; }
case "$interval" in
  '' | *[!0-9]*) echo "error: --interval must be a positive integer" >&2; exit 2 ;;
esac
((interval >= 10)) || { echo "error: --interval must be >= 10" >&2; exit 2; }
case "$thread_interval" in
  '' | *[!0-9]*) echo "error: --thread-interval must be a positive integer" >&2; exit 2 ;;
esac
((thread_interval >= 10)) || { echo "error: --thread-interval must be >= 10" >&2; exit 2; }

config_abs="$(cd "$(dirname "$config")" && pwd -P)/$(basename "$config")"
python_bin="$(command -v python3)"
current_path="$PATH"

user_line=""
nnp_line=""
private_tmp_line=""
if [[ "$scope" == "system" ]]; then
  user_line="User=$run_as"
  nnp_line="NoNewPrivileges=true"
  private_tmp_line="PrivateTmp=true"
fi
env_line=""
if [[ -n "$env_file" ]]; then
  env_line="EnvironmentFile=-$env_file"
fi

if [[ "$run_mode" == "daemon" ]]; then
  service_content="$(cat <<EOF
[Unit]
Description=Cross-model PR review watcher daemon (project-harness)
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
${user_line}
${env_line}
Environment="PATH=$current_path"
ExecStart=$python_bin -I $watch_py --daemon --interval $interval --no-thread-sync --config $config_abs --work-dir $work_dir
KillMode=mixed
TimeoutStopSec=1500
Restart=always
RestartSec=5
${private_tmp_line}
${nnp_line}

[Install]
WantedBy=$wanted_by
EOF
)"
  timer_content=""
else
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
ExecStart=$python_bin -I $watch_py --once --no-thread-sync --config $config_abs --work-dir $work_dir
${private_tmp_line}
${nnp_line}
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
fi

threads_service_content="$(cat <<EOF
[Unit]
Description=Cross-model PR review thread-status sync (project-harness)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
${user_line}
${env_line}
Environment="PATH=$current_path"
ExecStart=$python_bin -I $watch_py --sync-thread-status --config $config_abs --work-dir $work_dir
${private_tmp_line}
${nnp_line}
EOF
)"

threads_timer_content="$(cat <<EOF
[Unit]
Description=Sync cross-review/threads PR commit statuses every ${thread_interval}s

[Timer]
OnBootSec=20s
OnUnitActiveSec=${thread_interval}s
AccuracySec=5s
Persistent=true

[Install]
WantedBy=timers.target
EOF
)"

if ((dry_run)); then
  echo "=== $service_path ==="
  printf '%s\n' "$service_content"
  if [[ -n "$timer_content" ]]; then
    echo "=== $timer_path ==="
    printf '%s\n' "$timer_content"
  fi
  echo "=== $threads_service_path ==="
  printf '%s\n' "$threads_service_content"
  echo "=== $threads_timer_path ==="
  printf '%s\n' "$threads_timer_content"
  if [[ -n "$bin_dir" ]]; then
    echo "=== helper symlinks ($bin_dir) ==="
    echo "cross-review-status -> $harness_root/shared/cross-review/bin/cross-review-status"
    echo "cross-review-resolve -> $harness_root/shared/cross-review/bin/cross-review-resolve"
  fi
  exit 0
fi

mkdir -p "$unit_dir" "$work_dir"
printf '%s\n' "$service_content" | awk 'NF || prev { print } { prev = NF }' >"$service_path"
if [[ -n "$timer_content" ]]; then
  printf '%s\n' "$timer_content" >"$timer_path"
else
  "${ctl[@]}" disable --now "$unit_name.timer" 2>/dev/null || true
  rm -f "$timer_path"
fi
printf '%s\n' "$threads_service_content" | awk 'NF || prev { print } { prev = NF }' >"$threads_service_path"
printf '%s\n' "$threads_timer_content" >"$threads_timer_path"

"${ctl[@]}" daemon-reload
if [[ "$run_mode" == "daemon" ]]; then
  "${ctl[@]}" enable "$unit_name.service"
  "${ctl[@]}" restart "$unit_name.service"
  "${ctl[@]}" enable --now "$threads_unit_name.timer"
  echo "enabled  $unit_name.service ($scope, non-blocking daemon, poll every ${interval}s)"
else
  "${ctl[@]}" disable --now "$unit_name.service" 2>/dev/null || true
  "${ctl[@]}" enable --now "$unit_name.timer" "$threads_unit_name.timer"
  echo "enabled  $unit_name.timer ($scope, every ${interval}s)"
fi
echo "enabled  $threads_unit_name.timer ($scope, every ${thread_interval}s)"
link_helper_bins
if [[ "$scope" == "user" ]]; then
  echo "logs     journalctl --user -u $unit_name.service -u $threads_unit_name.service -f"
else
  echo "logs     journalctl -u $unit_name.service -u $threads_unit_name.service -f"
fi
