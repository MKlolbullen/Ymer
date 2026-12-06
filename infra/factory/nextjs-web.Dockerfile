# Sandbox image for the "nextjs-web" stack: Node with Next.js, React, better-sqlite3,
# Vitest and TypeScript preinstalled in /opt/ymer, because builds run without network.
# The check scripts link /opt/ymer/node_modules into the app before they run. Turbopack
# refuses a node_modules that links outside the app, so builds here use webpack
# (`next build --webpack`); the app's own `npm run build` keeps the default.
FROM node:22-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb
WORKDIR /opt/ymer
RUN npm init -y >/dev/null \
 && npm install --no-audit --no-fund --save-exact \
      next@16.5.0 react@19.3.1 react-dom@19.3.1 better-sqlite3@13.2.0 \
      vitest@5.1.2 typescript@6.0.3 @types/node@22.20.7 @types/react@19.3.3 \
      @types/react-dom@19.3.0 @types/better-sqlite3@9.6.0 \
 && npm cache clean --force \
 && node -e "new (require('better-sqlite3'))(':memory:').prepare('select 1').get()" \
 && printf '%s\n' '#!/bin/sh' 'set -eu' \
      '[ -e node_modules ] || ln -s /opt/ymer/node_modules node_modules' \
      'exec node node_modules/vitest/vitest.mjs run --reporter=dot' \
      > /opt/ymer/run-tests.sh
ENV YMER_NODE_MODULES=/opt/ymer/node_modules \
    NEXT_TELEMETRY_DISABLED=1 \
    CI=1
WORKDIR /work
