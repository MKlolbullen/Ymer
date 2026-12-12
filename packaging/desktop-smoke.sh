#!/usr/bin/env bash
# Checks that a Linux desktop package of Ymer really installs and starts.
#
#   packaging/desktop-smoke.sh <package> [image]
#
# <package> is a .deb, .rpm or .AppImage built by `tauri build`. It is installed in
# a clean container of [image] (so only the package's own dependencies are there),
# started on a virtual display, and must show its "Ymer" window and stay up.
# The release workflow runs this for every Linux installer it publishes.
set -euo pipefail

if [[ "${1:-}" != --inside ]]; then
  package=$(readlink -f -- "${1:?usage: desktop-smoke.sh <package> [image]}")
  [[ -f "$package" ]] || { echo "desktop-smoke: no such file: $package" >&2; exit 2; }
  case "$package" in
    *.rpm) default=fedora:42 ;;
    *) default=ubuntu:24.04 ;;
  esac
  image=${2:-$default}
  echo "desktop-smoke: $(basename -- "$package") in $image"
  # --init reaps the display server and the app's helper processes.
  exec docker run --rm --init --network host \
    -v "$package:/pkg/$(basename -- "$package"):ro" \
    -v "$(readlink -f -- "${BASH_SOURCE[0]}"):/desktop-smoke.sh:ro" \
    "$image" bash /desktop-smoke.sh --inside "/pkg/$(basename -- "$package")"
fi

package=$2
fail() { echo "desktop-smoke: FAILED: $*" >&2; exit 1; }

case "$package" in
  *.deb)
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends xvfb xauth xdotool "$package" >/dev/null
    dpkg-query -W -f='installed ${Package} ${Version}\n' ymer-desktop
    app=(ymer-desktop)
    ;;
  *.rpm)
    dnf install -y -q xorg-x11-server-Xvfb xdotool "$package" >/dev/null
    rpm -q ymer-desktop
    app=(ymer-desktop)
    ;;
  *.AppImage)
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    # What a desktop Linux already has; the AppImage brings WebKitGTK itself.
    apt-get install -y -qq --no-install-recommends xvfb xauth xdotool file \
      libgl1 libegl1 libfontconfig1 libgtk-3-0 >/dev/null
    cp "$package" /tmp/Ymer.AppImage
    chmod +x /tmp/Ymer.AppImage
    # Containers have no FUSE: unpack instead of mounting.
    export APPIMAGE_EXTRACT_AND_RUN=1
    app=(/tmp/Ymer.AppImage)
    ;;
  *) fail "unknown package type: $package" ;;
esac

command -v "${app[0]}" >/dev/null || fail "${app[0]} is not on PATH after installing"
if [[ "${app[0]}" == ymer-desktop ]]; then
  missing=$(ldd "$(command -v ymer-desktop)" | grep 'not found' || true)
  [[ -z "$missing" ]] || fail "missing shared libraries: $missing"
  ls /usr/share/applications/ | grep -qi ymer || fail "no desktop menu entry was installed"
  # Attachments and other links that open a new tab go to the browser through
  # xdg-open. A minimal system has none, so the package must ask for it.
  command -v xdg-open >/dev/null || fail "the package did not bring xdg-open (it must depend on xdg-utils)"
fi

# No GPU in a container: let WebKitGTK render in software.
export WEBKIT_DISABLE_COMPOSITING_MODE=1 WEBKIT_DISABLE_DMABUF_RENDERER=1 LIBGL_ALWAYS_SOFTWARE=1
export HOME=/tmp/home XDG_RUNTIME_DIR=/tmp/run
mkdir -p "$HOME" "$XDG_RUNTIME_DIR"

Xvfb :99 -screen 0 1280x900x24 -nolisten tcp >/tmp/xvfb.log 2>&1 &
export DISPLAY=:99
for _ in $(seq 1 50); do xdotool getdisplaygeometry >/dev/null 2>&1 && break; sleep 0.2; done
xdotool getdisplaygeometry >/dev/null 2>&1 || fail "the virtual display did not start"

"${app[@]}" >/tmp/app.log 2>&1 &
pid=$!
window=""
for _ in $(seq 1 60); do
  kill -0 "$pid" 2>/dev/null || { cat /tmp/app.log >&2; fail "the app exited during start-up"; }
  window=$(xdotool search --onlyvisible --name '^Ymer$' 2>/dev/null | head -n1 || true)
  [[ -n "$window" ]] && break
  sleep 1
done
[[ -n "$window" ]] || { cat /tmp/app.log >&2; fail "no Ymer window appeared within 60 s"; }
echo "window: $(xdotool getwindowname "$window"), $(xdotool getwindowgeometry "$window" | tail -n1 | xargs)"

# A crash right after the first paint is still a broken installer.
sleep 5
kill -0 "$pid" 2>/dev/null || { cat /tmp/app.log >&2; fail "the app exited right after opening its window"; }
kill "$pid" 2>/dev/null || true
wait "$pid" 2>/dev/null || true
echo "desktop-smoke: OK ($(basename -- "$package"))"
