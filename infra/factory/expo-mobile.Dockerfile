# Sandbox image for the "expo-mobile" stack: Expo (React Native) with Jest, TypeScript and
# the testing library, preinstalled in /opt/ymer because builds run without network.
# The check scripts link /opt/ymer/node_modules into the app before they run.
FROM node:22-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb
WORKDIR /opt/ymer
RUN npm init -y >/dev/null \
 && npm install --no-audit --no-fund --save-exact \
      expo@58.1.1 expo-status-bar@58.0.5 react@19.3.0 react-dom@19.3.0 react-native@0.88.1 \
      jest@30.5.2 jest-expo@58.0.16 @react-native/jest-preset@0.88.1 \
      @testing-library/react-native@14.1.1 test-renderer@1.3.2 \
      typescript@6.0.3 @types/react@19.3.3 @types/jest@30.0.0 \
 && npm cache clean --force \
 && printf '%s\n' '#!/bin/sh' 'set -eu' \
      '[ -e node_modules ] || ln -s /opt/ymer/node_modules node_modules' \
      'exec node node_modules/jest/bin/jest.js --ci --cacheDirectory /tmp/ymer-jest --testPathIgnorePatterns /node_modules/ /.ymer-ci/' \
      > /opt/ymer/run-tests.sh
ENV YMER_NODE_MODULES=/opt/ymer/node_modules \
    EXPO_NO_TELEMETRY=1 \
    EXPO_OFFLINE=1 \
    CI=1
WORKDIR /work
