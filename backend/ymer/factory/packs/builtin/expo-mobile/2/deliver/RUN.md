Needs Node 22.

```sh
npm install
npx expo start        # scan the QR code with Expo Go on a phone, or press a / i
npm test              # the tests (Jest with jest-expo)
npx tsc --noEmit      # type check
```

Native builds:

```sh
npx expo run:android  # needs Android Studio (JDK 17 and the Android SDK)
npx expo run:ios      # needs a Mac with Xcode
```

The CI workflow builds a debug Android APK on every push, and an iOS simulator build
when you start it by hand with "Build for iOS" ticked. Store builds need signing keys:
use EAS Build (`npx eas-cli build`) or add your keystore and Apple certificates to CI.
