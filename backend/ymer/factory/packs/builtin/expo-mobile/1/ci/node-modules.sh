# Written by Ymer Factory. Sourced by the other scripts: in Ymer's sandbox the packages
# come with the image (no network there); in your CI, run npm install first.
if [ ! -e node_modules ]; then
  if [ -n "${YMER_NODE_MODULES:-}" ] && [ -d "$YMER_NODE_MODULES" ]; then
    ln -s "$YMER_NODE_MODULES" node_modules
  else
    echo "node_modules is missing. Run npm install first."
    exit 1
  fi
fi
