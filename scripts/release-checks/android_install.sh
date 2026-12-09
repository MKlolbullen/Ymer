#!/usr/bin/env bash
# Install the published APK on a fresh emulator, render its controls, then reinstall.
set -euo pipefail
mkdir -p output
apk=dist/Ymer-Android-1.0.0-rc.3.apk
package=app.ymer.mobile
bash packaging/android-smoke.sh "$apk" output/android-first-launch.png output/android-first-launch.xml 2>&1 | tee output/android-installation.log
adb shell dumpsys package "$package" > output/android-package.txt
grep -q 'versionCode=10000303' output/android-package.txt
grep -q 'versionName=1.0.0-rc.3' output/android-package.txt
# Reinstall exactly the same signed published APK without clearing app data.
adb install -r "$apk" 2>&1 | tee output/android-reinstall.log
adb shell am force-stop "$package"
start="$(adb shell am start -W -n "$package/.MainActivity" 2>&1)"
printf '%s\n' "$start" | tee -a output/android-reinstall.log
grep -q 'Status: ok' <<< "$start"
sleep 20
[[ -n "$(adb shell pidof "$package" | tr -d '\r')" ]]
adb shell dumpsys activity activities | grep -E 'ResumedActivity' | grep -q "$package"
adb shell uiautomator dump /sdcard/ymer-reinstall.xml
adb pull /sdcard/ymer-reinstall.xml output/android-reinstall.xml
python3 scripts/android_ui.py output/android-reinstall.xml
adb exec-out screencap -p > output/android-reinstall.png
test -s output/android-reinstall.png
python3 - <<'PY'
import json, subprocess
from pathlib import Path

def device(command):
    return subprocess.check_output(['adb', 'shell', *command], text=True).strip()
report = {
    'package_id': 'app.ymer.mobile', 'version': '1.0.0-rc.3', 'version_code': 10000303,
    'device_sdk': device(['getprop', 'ro.build.version.sdk']),
    'device_abi': device(['getprop', 'ro.product.cpu.abi']),
    'device_model': device(['getprop', 'ro.product.model']),
    'fresh_install': 'passed', 'rendered_server_picker': 'passed',
    'same_apk_reinstall': 'passed', 'reinstall_rendered_controls': 'passed',
    'physical_device': False,
}
Path('output/android-installation.json').write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps(report, indent=2))
PY
