#!/usr/bin/env bash
# Checks that the Linux desktop client hands links that open a new tab to the
# user's browser.
#
#   desktop/scripts/new-window-smoke.sh <ymer-desktop binary or .AppImage>
#
# Attachments, database file cells and Factory previews open with target="_blank"
# or window.open. Without a new-window handler the web view drops those clicks and
# the file cannot be opened at all. This starts the built app on a virtual display
# with a stand-in browser (xdg-open) first on PATH, connects it to a test page,
# clicks a target="_blank" link and a window.open button, and expects both
# addresses in the stand-in browser, a second window.open in the same click held
# back, and a blob: window.open refused.
#
# The browser must also get the environment the app was started with. The AppImage
# points GTK, GIO and GSettings at its own copies before it starts the app; a
# browser that inherited that would load the image's modules and keep paths into a
# mount that is gone once Ymer quits.
# Needs python3, Xvfb and xdotool.
set -euo pipefail

app=$(readlink -f -- "${1:?usage: new-window-smoke.sh <ymer-desktop binary or .AppImage>}")
work=$(mktemp -d)
pids=()
window_pid=
gone() { ! kill -0 "$1" 2>/dev/null; }
cleanup() {
  for pid in "${pids[@]}"; do kill "$pid" 2>/dev/null || true; done
  wait 2>/dev/null || true
  # Started by an AppImage, the app is not this shell's child to wait for.
  if [[ -n "$window_pid" ]]; then wait_for 10 gone "$window_pid" || true; fi
  # WebKit's helper processes may still be writing the profile for a moment.
  sleep 1
  rm -rf "$work" 2>/dev/null || true
}
trap cleanup EXIT
fail() {
  echo "new-window-smoke: FAILED: $*" >&2
  echo "--- server log"; cat "$work/requests.log" 2>/dev/null || true
  echo "--- browser log"; cat "$work/browser.log" 2>/dev/null || true
  echo "--- app log"; tail -n 40 "$work/app.log" 2>/dev/null || true
  exit 1
}
# Runs the command again on every try, so give it a command that looks afresh:
# a "$(...)" among the arguments is worked out once, before the first try.
wait_for() { # <seconds> <command...>
  local seconds=$1; shift
  for _ in $(seq 1 "$((seconds * 5))"); do "$@" && return 0; sleep 0.2; done
  return 1
}
requested() { grep -q "^$1 " "$work/requests.log"; } # <path the test server was asked for>

# The test page: one full-window link or button, chosen by the file "mode". Each
# page asks for /ready-<mode> once it is there to click.
cat >"$work/server.py" <<'EOF'
import http.server, pathlib, sys
work = pathlib.Path(sys.argv[1])
FULL = "position:fixed;inset:0;font:40px sans-serif"
PAGES = {
    "blank": f'<a href="/opened-blank?a=1&b=2" target="_blank" rel="noopener noreferrer" style="{FULL}">open in a new tab</a>',
    "winopen": f'<button style="{FULL}" onclick="window.open(\'/opened-winopen\', \'_blank\', \'noopener,noreferrer\'); window.open(\'/opened-second\', \'_blank\', \'noopener,noreferrer\'); fetch(\'/clicked-winopen\')">window.open</button>',
    "blob": f'<button style="{FULL}" onclick="fetch(\'/clicked-blob\'); window.open(URL.createObjectURL(new Blob([\'x\'])), \'_blank\')">blob</button>',
}
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def do_GET(self):
        with open(work / "requests.log", "a") as log:
            log.write(f"{self.path} {self.headers.get('User-Agent', '')[:40]}\n")
        mode = (work / "mode").read_text().strip()
        ready = f"<script>fetch('/ready-{mode}')</script>"
        body = f"<!doctype html><meta charset=utf-8><title>test</title><body>{PAGES[mode]}{ready}".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
(work / "port").write_text(str(server.server_address[1]))
server.serve_forever()
EOF
echo blank >"$work/mode"
: >"$work/requests.log"
: >"$work/browser.log"
python3 "$work/server.py" "$work" &
pids+=($!)
wait_for 10 test -s "$work/port" || fail "the test server did not start"
port=$(cat "$work/port")

# The stand-in browser only records what the app asked it to open, and the
# environment it was started with.
mkdir -p "$work/bin"
cat >"$work/bin/xdg-open" <<EOF
#!/bin/sh
env >"$work/browser.env"
echo "\$*" >>"$work/browser.log"
EOF
chmod +x "$work/bin/xdg-open"

# Xvfb picks a free display number itself and writes it to the file.
Xvfb -displayfd 3 -screen 0 1400x900x24 -nolisten tcp 3>"$work/display" >"$work/xvfb.log" 2>&1 &
pids+=($!)
wait_for 10 test -s "$work/display" || fail "the virtual display did not start"
DISPLAY=":$(cat "$work/display")"
export DISPLAY
wait_for 10 xdotool getdisplaygeometry >/dev/null 2>&1 || fail "the virtual display did not start"

# A fresh profile: the app starts at its server picker.
export HOME="$work/home" XDG_RUNTIME_DIR="$work/run" PATH="$work/bin:$PATH"
export WEBKIT_DISABLE_COMPOSITING_MODE=1 WEBKIT_DISABLE_DMABUF_RENDERER=1 LIBGL_ALWAYS_SOFTWARE=1
# Known values, to compare with what the browser gets.
data_dirs=/usr/local/share:/usr/share
export XDG_DATA_DIRS="$data_dirs"
unset GTK_THEME
# CI runners and containers have no FUSE: the AppImage unpacks itself instead of
# mounting. It unpacks 250 MB under TMPDIR and leaves them there when the app is
# stopped instead of quit, so that goes in the work folder too.
if [[ "$app" == *.AppImage ]]; then
  export APPIMAGE_EXTRACT_AND_RUN=1 TMPDIR="$work/tmp"
  mkdir -p "$TMPDIR"
fi
mkdir -p "$HOME" "$XDG_RUNTIME_DIR"
chmod 700 "$XDG_RUNTIME_DIR"

start_app() {
  (cd "$work" && exec "$app" >>"$work/app.log" 2>&1) &
  app_pid=$!
  pids+=("$app_pid")
  wait_for 60 xdotool search --onlyvisible --name '^Ymer$' >/dev/null 2>&1 || fail "no Ymer window appeared"
  window=$(xdotool search --onlyvisible --name '^Ymer$' | head -n1)
  # An AppImage starts the app as a child, so ask the window whose it is.
  window_pid=$(xdotool getwindowpid "$window")
  pids+=("$window_pid")
  sleep 3
}
# Stopping only what was started would leave an AppImage's app running.
stop_app() {
  kill "$window_pid" "$app_pid" 2>/dev/null || true
  wait "$app_pid" 2>/dev/null || true
  wait_for 10 gone "$window_pid" || fail "the app did not stop"
}
# Clicks the middle of the window, below the menu bar.
click_page() {
  eval "$(xdotool getwindowgeometry --shell "$window")"
  xdotool mousemove "$((X + WIDTH / 2))" "$((Y + HEIGHT / 2))" click 1
}
app_windows() { xdotool search --onlyvisible --pid "$window_pid" 2>/dev/null | wc -l; }
# Reloads the window as the page for <mode>.
show_page() {
  echo "$1" >"$work/mode"
  xdotool key ctrl+r
  wait_for 20 requested "/ready-$1" || fail "the page did not reload"
  # Time to draw. It also keeps the clicks apart: the app opens one link a second.
  sleep 2
}

start_app
eval "$(xdotool getwindowgeometry --shell "$window")"
xdotool mousemove "$((X + WIDTH / 2))" "$((Y + HEIGHT / 2))"
xdotool windowfocus --sync "$window" 2>/dev/null || true
xdotool type --delay 20 "http://127.0.0.1:$port"
xdotool key Return
wait_for 20 requested /ready-blank || fail "the app did not open the test server from its picker"
sleep 2
windows_at_start=$(app_windows)

click_page
wait_for 15 grep -qx "http://127.0.0.1:$port/opened-blank?a=1&b=2" "$work/browser.log" ||
  fail 'a target="_blank" link did not reach the browser'
echo 'new-window-smoke: target="_blank" opened in the browser'

# The browser's environment: nothing from the AppImage, the rest as it was.
wait_for 5 test -s "$work/browser.env" || fail "the stand-in browser did not record its environment"
appdir=$(tr '\0' '\n' <"/proc/$window_pid/environ" | sed -n 's/^APPDIR=//p')
if [[ "$app" == *.AppImage && -z "$appdir" ]]; then fail "the AppImage did not set APPDIR for the app"; fi
if [[ -n "$appdir" ]] && grep -F -- "$appdir" "$work/browser.env"; then
  fail "the browser was started with paths into the AppImage ($appdir)"
fi
if grep -E '^(APPIMAGE|APPDIR|ARGV0|OWD|GTK_THEME)=' "$work/browser.env"; then
  fail "the browser was started with the AppImage's own variables"
fi
grep -qx "XDG_DATA_DIRS=$data_dirs" "$work/browser.env" ||
  fail "the browser got $(grep '^XDG_DATA_DIRS=' "$work/browser.env" || echo 'no XDG_DATA_DIRS'), not XDG_DATA_DIRS=$data_dirs"
echo "new-window-smoke: the browser got the environment the app was started with${appdir:+ (AppImage unpacked at $appdir)}"

show_page winopen
click_page
wait_for 15 grep -qx "http://127.0.0.1:$port/opened-winopen" "$work/browser.log" ||
  fail "window.open did not reach the browser"
wait_for 10 requested /clicked-winopen || fail "the window.open click did not finish"
sleep 1
if grep -q '/opened-second$' "$work/browser.log"; then fail "a second window.open in the same click reached the browser"; fi
echo "new-window-smoke: window.open opened in the browser, one tab for one click"

show_page blob
click_page
wait_for 10 requested /clicked-blob || fail "the blob button was not clicked"
sleep 2
if grep -qv '^http' "$work/browser.log"; then fail "something other than a web address reached the browser"; fi
[[ "$(app_windows)" -le "$windows_at_start" ]] || fail "the app opened another window"
echo "new-window-smoke: blob: window refused"

grep -q '^/opened' "$work/requests.log" && fail "a new-tab address was loaded inside the app"
stop_app
echo "new-window-smoke: OK"
