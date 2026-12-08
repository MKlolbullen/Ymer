#!/usr/bin/env bash
# Checks that the Android package of Ymer installs and starts on a device.
#
#   packaging/android-smoke.sh <Ymer-Android-<version>.apk> [screenshot.png]
#
# Needs adb and one connected device or emulator. The release workflow runs it
# on an x86_64 emulator; the universal APK carries that architecture too.
set -euo pipefail

apk=${1:?usage: android-smoke.sh <apk> [screenshot.png]}
shot=${2:-}
package=app.ymer.mobile
fail() {
  echo "android-smoke: FAILED: $*" >&2
  adb logcat -d -b crash 2>/dev/null | tail -n 60 >&2 || true
  adb logcat -d -t 200 2>/dev/null | grep -iE "$package|AndroidRuntime|chromium|Tauri|RustStdoutStderr" | tail -n 60 >&2 || true
  exit 1
}

adb wait-for-device
adb uninstall "$package" >/dev/null 2>&1 || true
adb install -r "$apk" || fail "adb could not install $apk"
adb shell pm list packages | grep -q "package:$package\$" || fail "$package is not installed"
adb logcat -c || true

start=$(adb shell am start -W -n "$package/.MainActivity" 2>&1) || fail "the activity did not start: $start"
echo "$start"
grep -q 'Status: ok' <<<"$start" || fail "the activity did not start"

# Give the web view time to load the bundled app, then make sure nothing died.
for second in $(seq 1 30); do
  sleep 1
  if [[ -z "$(adb shell pidof "$package" | tr -d '\r')" ]]; then
    fail "the app stopped ${second} s after starting"
  fi
done
if adb logcat -d -b crash | grep -q "$package"; then
  fail "the app crashed"
fi
adb shell dumpsys activity activities | grep -E 'ResumedActivity' | grep -q "$package" ||
  fail "the app is running but its screen is not in front"

if [[ -n "$shot" ]]; then
  adb exec-out screencap -p > "$shot" || true
  [[ -s "$shot" ]] && echo "screenshot: $shot ($(wc -c < "$shot") bytes)"
fi
echo "android-smoke: OK ($(basename -- "$apk"), pid $(adb shell pidof "$package" | tr -d '\r'))"
