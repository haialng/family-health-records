#!/bin/bash
set -euo pipefail
fail() { echo "安装失败：$*" >&2; exit 1; }
# 校验器 packaging/installer_defaults.py 在构建时核对这些默认值与 brand.json 一致。
DEFAULT_REPOSITORY_URL='https://github.com/haialng/family-health-records'
DEFAULT_RELEASE_ZIP_URL='https://github.com/haialng/family-health-records/releases/latest/download/family-health-records-macos.zip'
DEFAULT_RELEASE_SHA256_URL='https://github.com/haialng/family-health-records/releases/latest/download/family-health-records-macos.zip.sha256'
DEFAULT_BUNDLE_ID='io.github.haialng.familyhealthrecords'
stage=''; old=''; target=''; installed=0; stopped_old=0
launch_app() {
  if [ "${INSTALL_BACKGROUND:-0}" = 1 ]; then
    # 直接调用启动器，避免后台验收意外打开浏览器或启动别处的同名应用。
    FAMILY_HEALTH_DATA_DIR="$data_dir" FAMILY_HEALTH_PORT="$port" \
      FAMILY_HEALTH_LAUNCH_LABEL="$label" FAMILY_HEALTH_INSTALLING="${1:-0}" \
      "$target/Contents/MacOS/FamilyHealthLauncher" --background </dev/null >/dev/null 2>&1 &
  else
    /usr/bin/open "$target" --env "FAMILY_HEALTH_DATA_DIR=$data_dir" --env "FAMILY_HEALTH_PORT=$port" --env "FAMILY_HEALTH_LAUNCH_LABEL=$label" --env "FAMILY_HEALTH_INSTALLING=${1:-0}"
  fi
}
cleanup() {
  result=$?
  if [ "$result" -ne 0 ]; then
    echo '安装未完成，正在保留或还原上一版。' >&2
    if [ -n "$old" ] && [ -d "$old" ]; then
      candidate="$target"
      [ -d "$candidate" ] || candidate="$old"
      recovery_runtime="$candidate/Contents/Resources/python-$arch/bin/python3"
      recovery_ok=1
      "$recovery_runtime" -B "$candidate/Contents/Resources/app/desktop_runtime.py" --app-path "$candidate" --data-dir "$data_dir" stop || recovery_ok=0
      if [ "$recovery_ok" = 1 ]; then
        "$recovery_runtime" -B "$candidate/Contents/Resources/app/app_upgrade.py" rollback --data-dir "$data_dir" || recovery_ok=0
      fi
      if [ "$recovery_ok" = 1 ]; then
        [ ! -d "$target" ] || rm -rf "$target"
        mv "$old" "$target"
        launch_app || true
      else
        echo "自动回退未成功。已保留新旧应用和数据，请勿启动旧版；旧版位置：$old" >&2
      fi
    elif [ "$stopped_old" = 1 ] && [ -d "$target" ]; then
      launch_app || true
    fi
  fi
  [ -z "$stage" ] || rm -rf "$stage"
}
trap cleanup EXIT
trap 'echo "安装失败：请检查文件权限、网络或安装包完整性。" >&2' ERR
# curl | bash 时不依赖脚本位置，也不从当前工作目录读取其他配置。
if [ "${INSTALL_BACKGROUND:-0}" = 1 ]; then
  [ -n "${FAMILY_HEALTH_DATA_DIR:-}" ] || fail 'background 模式必须明确指定 FAMILY_HEALTH_DATA_DIR。'
fi
source_path="${INSTALL_SOURCE:-$DEFAULT_RELEASE_ZIP_URL}"
app_home="${INSTALL_ROOT:-$HOME/Applications}"
# INSTALL_ROOT is useful for isolated tests; normal installation needs no administrator password.
mkdir -p "$app_home"
[ ! -L "$app_home" ] || fail '安装目录不可是符号链接。'
stage="$(mktemp -d "$app_home/.family-health-install.XXXXXX")"
archive="$stage/package.zip"
case "$source_path" in
  https://*) /usr/bin/curl --fail --location --proto '=https' --tlsv1.2 "$source_path" -o "$archive" ;;
  http://*) fail '下载只接受 HTTPS。' ;;
  *) [ -f "$source_path" ] || fail '找不到本地 zip。'; cp "$source_path" "$archive" ;;
esac
expected="${INSTALL_SHA256:-}"
if [ -z "$expected" ]; then
  case "$source_path" in
    https://*)
      if [ "$source_path" = "$DEFAULT_RELEASE_ZIP_URL" ]; then
        sha_url="$DEFAULT_RELEASE_SHA256_URL"
      else
        sha_url="$source_path.sha256"
      fi
      /usr/bin/curl --fail --location --proto '=https' --tlsv1.2 "$sha_url" -o "$stage/checksum"
      expected="$(awk 'NR==1{print $1}' "$stage/checksum")" ;;
    *) [ -f "$source_path.sha256" ] || fail '缺少 .zip.sha256 文件或 INSTALL_SHA256。'; expected="$(awk 'NR==1{print $1}' "$source_path.sha256")" ;;
  esac
fi
[[ "$expected" =~ ^[0-9a-fA-F]{64}$ ]] || fail 'SHA-256 格式不正确。'
actual="$(/usr/bin/shasum -a 256 "$archive" | awk '{print $1}')"
[ "$(echo "$expected" | tr 'A-F' 'a-f')" = "$actual" ] || fail 'SHA-256 校验失败，未更改已有安装。'
/usr/bin/unzip -Z1 "$archive" > "$stage/entries"
if LC_ALL=C /usr/bin/awk '/^\// || /(^|\/)\.\.(\/|$)/ {bad=1} END {exit !bad}' "$stage/entries"; then fail '安装包包含不安全路径。'; fi
mkdir "$stage/unpacked"
/usr/bin/ditto -x -k "$archive" "$stage/unpacked"
app=''
for entry in "$stage/unpacked/"*.app; do
  [ -d "$entry" ] || continue
  [ -z "$app" ] || fail '安装包只能包含一个应用。'
  app="$entry"
done
[ -n "$app" ] && [ ! -L "$app" ] || fail '安装包缺少应用。'
# Signed Python runtime includes relative symlinks; reject links outside this extracted bundle.
while IFS= read -r link; do
  destination="$(/usr/bin/readlink "$link")"
  case "$destination" in /*) fail '安装包包含绝对符号链接。' ;; esac
  resolved="$link"
  depth=0
  while [ -L "$resolved" ]; do
    depth=$((depth+1)); [ "$depth" -lt 40 ] || fail '安装包符号链接循环。'
    destination="$(/usr/bin/readlink "$resolved")"
    case "$destination" in /*) fail '安装包包含绝对符号链接。' ;; esac
    parent="$(cd -P "$(dirname "$resolved")/$(dirname "$destination")" && pwd -P)" || fail '安装包包含无效符号链接。'
    resolved="$parent/$(basename "$destination")"
  done
  case "$resolved" in "$app"/*) ;; *) fail '安装包包含越界符号链接。' ;; esac
done < <(/usr/bin/find "$app" -type l)
/usr/bin/codesign --verify --deep --strict "$app" || fail '应用签名或内容完整性校验失败。'
info="$app/Contents/Info.plist"
bundle_id="$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$info")"
name="$(/usr/libexec/PlistBuddy -c 'Print CFBundleName' "$info")"
[[ "$name" != */* ]] && [ -n "$name" ] || fail '应用名称不合法。'
[ "$bundle_id" = "$(/usr/bin/plutil -extract bundle_id raw -o - "$app/Contents/Resources/brand.json")" ] || fail '品牌配置与应用不符。'
[ "$bundle_id" = "$DEFAULT_BUNDLE_ID" ] || fail '这不是配置指定的应用。'
install_name="${INSTALL_APP_NAME:-$name}"
[[ "$install_name" != */* ]] && [ -n "$install_name" ] || fail '测试副本名称不合法。'
target="$app_home/$install_name.app"
[ ! -L "$target" ] || fail '已有安装是符号链接，已拒绝覆盖。'
arch="$(uname -m)"
[ "$arch" = arm64 ] || arch=x86_64
runtime="$target/Contents/Resources/python-$arch/bin/python3"
data_name="$(/usr/bin/plutil -extract data_directory raw -o - "$app/Contents/Resources/brand.json")"
data_dir="${FAMILY_HEALTH_DATA_DIR:-$HOME/Library/Application Support/$data_name}"
port="${FAMILY_HEALTH_PORT:-8787}"
label="${FAMILY_HEALTH_LAUNCH_LABEL:-$bundle_id.login}"
if [ -d "$target" ]; then
  [ "${INSTALL_NO_OPEN:-0}" != 1 ] || fail '已有安装升级不能跳过启动验证。'
  old_id="$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$target/Contents/Info.plist" 2>/dev/null || true)"
  [ "$old_id" = "$bundle_id" ] || fail '已有应用不是本软件，已拒绝覆盖。'
  [ ! -e "$target.previous" ] || fail '仍有上一版回退副本，请先确认上次升级结果。'
  FAMILY_HEALTH_LAUNCH_LABEL="$label" "$runtime" -B "$target/Contents/Resources/app/desktop_runtime.py" --app-path "$target" --data-dir "$data_dir" stop
  stopped_old=1
  if [ -f "$data_dir/family.sqlite3" ]; then
    [ -f "$target/Contents/Resources/app/app_upgrade.py" ] || fail '上一版不支持安全升级，请先备份。'
    "$runtime" -B "$target/Contents/Resources/app/app_upgrade.py" prepare --data-dir "$data_dir"
  fi
  old="$target.previous"
  mv "$target" "$old"
fi
mv "$app" "$target"
installed=1
# Record only non-secret test/install location metadata outside the signed bundle.
[ ! -L "$target.installation.plist" ] || fail '安装记录不能是符号链接。'
rm -f "$target.installation.plist"
/usr/bin/plutil -create xml1 "$target.installation.plist"
/usr/bin/plutil -insert data_dir -string "$data_dir" "$target.installation.plist"
/usr/bin/plutil -insert launch_label -string "$label" "$target.installation.plist"
/usr/bin/plutil -insert port -string "$port" "$target.installation.plist"
if [ "${INSTALL_NO_OPEN:-0}" != 1 ]; then
  launch_app 1
  ready=0
  for ((i=0;i<150;i++)); do
    if [ -f "$data_dir/desktop-runtime.json" ] && /usr/bin/curl --silent --fail "http://127.0.0.1:$port/" -o /dev/null; then ready=1; break; fi
    sleep 0.2
  done
  [ "$ready" = 1 ] || fail '新版本未启动，已尝试回退。'
  if [ -f "$data_dir/family.sqlite3" ]; then "$runtime" -B "$target/Contents/Resources/app/app_upgrade.py" commit --data-dir "$data_dir"; fi
  [ -z "$old" ] || rm -rf "$old"
fi
echo "安装完成：$target"
echo '档案保存在独立的数据目录。删除应用不会删除档案。'
