# Written by Ymer Factory. Sourced by the other scripts. In Ymer's sandbox (no network,
# and /tmp cannot run programs) the image's helper sets Go up; elsewhere nothing changes.
if [ -f /opt/ymer/go-env.sh ]; then
  . /opt/ymer/go-env.sh
fi
