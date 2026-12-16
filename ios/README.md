# DossierMD iOS

The native iOS client — a 1:1 SwiftUI port of the Android app (`android/`), the
third patient surface over the same FastAPI backend. iPhone and iPad are both
first-class (adaptive shell: bottom-bar navigation on compact width,
`NavigationSplitView` sidebar on regular width).

## Build

Requires a Mac with Xcode 15.4+ and [XcodeGen](https://github.com/yonaskolb/XcodeGen):

```bash
cd ios
xcodegen generate          # produces DossierMD.xcodeproj from project.yml
open DossierMD.xcodeproj   # build & run the DossierMD scheme
```

The `.xcodeproj` is generated (not checked in); `project.yml` is the source of
truth. Unit tests (`DossierMDTests`, including the cross-platform twin-logic
parity suite) run with `⌘U` or:

```bash
xcodebuild test -project DossierMD.xcodeproj -scheme DossierMD \
  -destination 'platform=iOS Simulator,name=iPhone 15'
```

## Server

Debug builds default to `http://localhost:7400/`, which works in the simulator against
`docker compose up`. At sign-in a person picks a hosted region or **Your own server**, which
asks for the server's address and checks it before switching (`Screens/OwnServerSheet.swift`).
Tokens live in the Keychain.

## Conventions

Read `ios/PORTING.md` before changing anything — naming parity with the Android
Kotlin sources is binding (it's what keeps the three clients maintainable as
twins), and the App Store compliance notes (billing copy, privacy manifest,
usage strings) are essential for review.
