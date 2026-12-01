#!/bin/bash
set -euo pipefail
trap 'echo "卸载失败：未继续删除，请查看权限或应用退出状态。" >&2' ERR
fail() { echo "卸载失败：$*" >&2; exit 1; }
if [ "$#" -gt 1 ] || { [ "$#" -eq 1 ] && [ "$1" != --delete-data ]; }; then fail '只接受 --delete-data 参数。'; fi
script_root="$(cd "$(dirname "$0")" && pwd)"
brand="$script_root/packaging/brand.json"
[ -f "$brand" ] || fail '请在完整源码目录运行卸载脚本。'
name="$(/usr/bin/plutil -extract app_name raw -o - "$brand")"
bundle_id="$(/usr/bin/plutil -extract bundle_id raw -o - "$brand")"
data_name="$(/usr/bin/plutil -extract data_directory raw -o - "$brand")"
install_name="${INSTALL_APP_NAME:-$name}"
[[ "$install_name" != */* ]] && [ -n "$install_name" ] || fail '应用名称不合法。'
target="${INSTALL_ROOT:-$HOME/Applications}/$install_name.app"
[ ! -L "$target" ] || fail '应用位置是符号链接，已拒绝删除。'
data_dir="${FAMILY_HEALTH_DATA_DIR:-$HOME/Library/Application Support/$data_name}"
label="${FAMILY_HEALTH_LAUNCH_LABEL:-$bundle_id.login}"
meta="$target.installation.plist"
if [ -f "$meta" ]; then
  data_dir="$(/usr/bin/plutil -extract data_dir raw -o - "$meta")"
  label="$(/usr/bin/plutil -extract launch_label raw -o - "$meta")"
fi
[[ "$label" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{3,180}$ ]] || fail '登录项标签不合法。'
if [ -d "$target" ]; then
  old_id="$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$target/Contents/Info.plist" 2>/dev/null || true)"
  [ "$old_id" = "$bundle_id" ] || fail '指定应用不属于本软件。'
  arch="$(uname -m)"; [ "$arch" = arm64 ] || arch=x86_64
  runtime="$target/Contents/Resources/python-$arch/bin/python3"
  FAMILY_HEALTH_LAUNCH_LABEL="$label" "$runtime" -B "$target/Contents/Resources/app/desktop_runtime.py" --app-path "$target" --data-dir "$data_dir" login-off
  "$runtime" -B "$target/Contents/Resources/app/desktop_runtime.py" --app-path "$target" --data-dir "$data_dir" stop
  if [ -f "$target/Contents/Resources/app/remote_runtime.py" ]; then
    "$runtime" -B "$target/Contents/Resources/app/remote_runtime.py" --data-dir "$data_dir" disable
  fi
  rm -rf "$target"
fi
if [ -e "$target.previous" ]; then
  previous_id="$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$target.previous/Contents/Info.plist" 2>/dev/null || true)"
  [ "$previous_id" = "$bundle_id" ] && [ ! -L "$target.previous" ] || fail '旧版副本归属不明，已保留。'
  rm -rf "$target.previous"
fi
login_file="$HOME/Library/LaunchAgents/$label.plist"
if [ -e "$login_file" ]; then
  [ ! -L "$login_file" ] || fail '登录项是符号链接，已拒绝删除。'
  owner="$(/usr/libexec/PlistBuddy -c 'Print FamilyHealthRecordsOwned' "$login_file" 2>/dev/null || true)"
  [ "$owner" = "$bundle_id" ] || fail '同名登录项不属于本应用，已保留。'
  /bin/launchctl bootout "gui/$(id -u)/$label" >/dev/null 2>&1 || true
  rm -f "$login_file"
fi
# 即使应用先被手工移走，也只清理数据目录派生且归属标记一致的外网登录项。
if [ -d "$data_dir" ]; then remote_data_dir="$(cd -P "$data_dir" && pwd -P)"; else remote_data_dir="$data_dir"; fi
remote_digest="$(printf '%s' "$remote_data_dir" | /usr/bin/shasum -a 256)"
remote_digest="${remote_digest%% *}"
remote_label="org.familyhealth.records.remote.${remote_digest:0:16}"
remote_file="$HOME/Library/LaunchAgents/$remote_label.plist"
if [ -e "$remote_file" ] || [ -L "$remote_file" ]; then
  [ ! -L "$remote_file" ] || fail '外网登录项是符号链接，已拒绝删除。'
  remote_owner="$(/usr/libexec/PlistBuddy -c 'Print FamilyHealthRemoteOwner' "$remote_file" 2>/dev/null || true)"
  remote_recorded_dir="$(/usr/libexec/PlistBuddy -c 'Print FamilyHealthDataDir' "$remote_file" 2>/dev/null || true)"
  remote_recorded_label="$(/usr/libexec/PlistBuddy -c 'Print Label' "$remote_file" 2>/dev/null || true)"
  [ "$remote_owner" = 'family-health-remote-v1' ] && [ "$remote_recorded_dir" = "$remote_data_dir" ] && [ "$remote_recorded_label" = "$remote_label" ] || fail '同名外网登录项归属不明，已保留。'
  /bin/launchctl bootout "gui/$(id -u)/$remote_label" >/dev/null 2>&1 || true
  if /bin/launchctl print "gui/$(id -u)/$remote_label" >/dev/null 2>&1; then fail '外网服务尚未停止，已保留登录项。'; fi
  rm -f "$remote_file"
fi
rm -f "$meta"
if [ "${1:-}" = --delete-data ]; then
  [ "$#" -eq 1 ] || fail '只接受 --delete-data 参数。'
  if [ -d "$data_dir" ]; then data_dir="$(cd -P "$data_dir" && pwd -P)"; fi
  case "$data_dir" in ''|/|/Users|/Applications|/System|/Library|/private|"$HOME"|"$HOME/Library"|"$HOME/Library/Application Support") fail '数据目录不安全。' ;; esac
  [ ! -L "$data_dir" ] || fail '数据目录是符号链接，已拒绝删除。'
  echo "即将永久删除此目录的全部档案：$data_dir"
  echo '请输入「删除全部档案」确认：'
  IFS= read -r confirmation || true
  [ "${confirmation:-}" = '删除全部档案' ] || fail '没有确认，档案已保留。'
  rm -rf "$data_dir"
elif [ "$#" -gt 0 ]; then fail '只接受 --delete-data 参数。'; fi
echo "应用及本应用登录项已卸载。"
[ "${1:-}" = --delete-data ] || echo "档案已保留：$data_dir"
