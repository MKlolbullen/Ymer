# Sandbox image for the "electron-desktop" stack: Node for `node --test`, and Electron with
# a virtual display (Xvfb) so the smoke check can start the app and load its window.
# Electron lives in /opt/ymer because builds run without network; the check scripts link
# /opt/ymer/node_modules into the app before they run.
FROM node:22-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      xvfb xauth libgtk-3-0 libnss3 libasound2 libgbm1 libxss1 libxtst6 libdrm2 \
      libatk-bridge2.0-0 libcups2 libxkbcommon0 libsecret-1-0 ca-certificates \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/ymer
RUN npm init -y >/dev/null \
 && npm install --no-audit --no-fund --save-exact electron@45.6.1 \
 && npm cache clean --force \
 && node -e "require('electron')" >/dev/null
ENV YMER_NODE_MODULES=/opt/ymer/node_modules \
    ELECTRON_DISABLE_SECURITY_WARNINGS=1 \
    CI=1
WORKDIR /work
