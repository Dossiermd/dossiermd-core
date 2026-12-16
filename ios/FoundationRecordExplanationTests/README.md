# Record explanation Foundation checks

Run from the repository root in a Swift toolchain container (any recent official `swift`
image with Foundation), with no network:

```sh
docker run --rm --network none --user 1000:1000 \
  -v "$PWD:/work" -w /work --entrypoint sh \
  swift:<version> ios/FoundationRecordExplanationTests/run.sh
```

The harness compiles the full production Codable defaults, clinical DTOs,
explanation JSON codec, comparison/cache validator, date formatter and reader
presentation helpers. It loads both synthetic cross-client fixture files and
exercises decoding, exact Unicode keys, encrypted-cache wire serialization,
comparison reconstruction, sided citations, patient facts and saved indices.
It does not implement replacement production rules or stub a vault.

This is not an iOS app build, XCTest execution, or proof of encrypted disk I/O.
The real transport/vault tests are `RecordExplanationTests`; actual SwiftUI sizing
is tested by `GuidedRecordExplanationLayoutTests`. Both require the iOS XCTest
host. Original authorization/scroll/focus and human VoiceOver qualification remain
separate device checks. The Foundation executable is built only in `/tmp`; this
directory is outside the Xcode app and test source sets.
