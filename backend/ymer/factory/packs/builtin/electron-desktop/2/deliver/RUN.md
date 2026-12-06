Needs Node 22.

```sh
npm install
npm start                                  # opens the app
node --test 'tests/**/*.test.mjs'          # the tests
npm run dist                               # installers in dist/ for this computer
```

`npm run dist` builds for the system it runs on: an AppImage and a .deb on Linux, a
Setup .exe on Windows and a .dmg on macOS. The CI workflow builds all three. The
installers are not code-signed: Windows SmartScreen and macOS Gatekeeper will warn until
you add signing certificates (see electron-builder's code signing guide).
