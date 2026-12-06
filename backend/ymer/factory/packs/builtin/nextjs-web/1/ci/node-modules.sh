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
# Turbopack refuses a node_modules that links outside the app (as in Ymer's sandbox);
# webpack builds the same app there.
next_build_flags=""
if [ -L node_modules ]; then
  next_build_flags="--webpack"
fi
export NEXT_TELEMETRY_DISABLED=1
# next build rewrites next-env.d.ts (and may add to tsconfig.json). In Ymer's sandbox the
# app's files are read-only to the build user, so replace them with writable copies.
for f in next-env.d.ts tsconfig.json; do
  if [ -f "$f" ] && [ ! -w "$f" ]; then
    cp "$f" "$f.ymer-copy" && rm -f "$f" && mv "$f.ymer-copy" "$f"
  fi
done
