import SwiftUI
import ImageIO
import UIKit

// Port of android ui/MemberAvatar.kt.

/// Shared person avatar — the photo (fetched through the authenticated, decrypted
/// photo endpoint) or a reserved, deterministic generated avatar (the person's
/// initials on a seeded muted gradient) as a fallback. One component, used in the
/// people list, tree, and person header (per the "one concept, one component" rule).
///
/// The generated avatar uses the EXACT same algorithm as the web app
/// (`web/src/lib/avatar.ts`) and Android (`ui/MemberAvatar.kt`), seeded on the (normalised)
/// display NAME, so a person looks identical on every surface and across clients. A real
/// uploaded photo wins.
struct MemberAvatar: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let name: String
    let hasPhoto: Bool
    var size: CGFloat = 40
    // The member's `photo_scan_status`. While "pending" the server would answer 409 for the photo,
    // so it is never asked: the uploader's own local copy shows, anyone else the generated avatar.
    var photoScanStatus: String? = nil
    @State private var photo: LoadedPhoto?
    // The decoded local copy, keyed on the bytes it came from ([localPhotoKey]).
    @State private var localPhoto: LocalPhoto?
    @ObservedObject private var offline = OfflineState.shared

    /// A decoded photo and the member it belongs to.
    private struct LoadedPhoto {
        let memberId: String
        let image: UIImage
    }

    /// A decoded local copy and the identity of the bytes it was decoded from.
    private struct LocalPhoto {
        let key: String
        let image: UIImage
    }

    init(
        repo: DossierMDRepository,
        familyId: String,
        memberId: String,
        name: String,
        hasPhoto: Bool,
        size: CGFloat = 40,
        photoScanStatus: String? = nil
    ) {
        self.repo = repo
        self.familyId = familyId
        self.memberId = memberId
        self.name = name
        self.hasPhoto = hasPhoto
        self.size = size
        self.photoScanStatus = photoScanStatus
        // Serve from the process-lifetime cache so a photo isn't re-downloaded + re-decoded
        // on every navigation (`initialValue` parity with the Android produceState).
        self._photo = State(initialValue: avatarCache.object(forKey: memberId as NSString)
            .map { LoadedPhoto(memberId: memberId, image: $0) })
    }

    var body: some View {
        avatar
            .task(id: "\(memberId)|\(photoScanStatus ?? "")") {
                if photoScanStatus == "pending" {
                    // The photo is being replaced: the server image held here (and in the cache)
                    // is the OLD one, so the settled photo must be asked for afresh. Android gets
                    // this by leaving its clean branch; SwiftUI keeps @State across branches.
                    photo = nil
                    invalidateMemberAvatar(memberId)
                } else if photoScanStatus != nil {
                    // Once the server reports the photo settled, the uploader's local copy has
                    // done its job.
                    PendingUploads.shared.evict(memberId)
                }
            }
    }

    @MainActor @ViewBuilder private var avatar: some View {
        // Only ever THIS member's photo. SwiftUI keeps @State when one slot is handed another member
        // (the shell's person chip on a route with no member argument), and a bare `image` painted
        // A's photo under B's name — and, being non-nil, never asked for B's. Twin: Android
        // MemberAvatar's `key(memberId)`.
        let image = photo?.memberId == memberId ? photo?.image : avatarCache.object(forKey: memberId as NSString)
        let recoveryVersion = offline.recoveryVersion
        if !hasPhoto {
            GeneratedCircle(name: name, size: size)
        } else if photoScanStatus == "pending" {
            // Keyed on the cached bytes' identity too: a second replacement while the first is
            // still pending keeps the status "pending" and must show the NEW local image.
            let bytes = PendingUploads.shared.get(memberId)?.bytes
            let key = bytes.map { localPhotoKey(memberId, $0) }
            if let key, let local = localPhoto, local.key == key {
                Image(uiImage: local.image)
                    .resizable()
                    .scaledToFill()
                    .frame(width: size, height: size)
                    .clipShape(Circle())
                    .accessibilityLabel(name)
            } else {
                // No local copy (another device, or a cap-evicted entry): never ask /photo.
                GeneratedCircle(name: name, size: size)
                    .task(id: key ?? "") { await decodeLocal(bytes, key: key) }
            }
        } else if !isFileServable(photoScanStatus) {
            GeneratedCircle(name: name, size: size)
        } else if let image {
            Image(uiImage: image)
                .resizable()
                .scaledToFill()
                .frame(width: size, height: size)
                .clipShape(Circle())
                .accessibilityLabel(name)
        } else {
            GeneratedCircle(name: name, size: size)
                // Keyed on the recovery sweep like every `loadTask`: keyed on the member alone, a
                // failed avatar was the one read on screen that did not come back when the app did.
                .task(id: "\(memberId)|\(recoveryVersion)") { await fetchPhoto(recoveryVersion: recoveryVersion) }
        }
    }

    /// Decode the uploader's local copy off the main thread (the same downsampled decode).
    @MainActor private func decodeLocal(_ bytes: Data?, key: String?) async {
        guard let bytes, let key else { return }
        let decoded = await Task.detached(priority: .utility) {
            decodeSampledAvatar(bytes)
        }.value
        if let decoded, !Task.isCancelled { localPhoto = LocalPhoto(key: key, image: decoded) }
    }

    /// On a cache miss, decode DOWNSAMPLED to ~avatar resolution (not the full 12 MP source).
    /// The cache is evicted on photo change via [invalidateMemberAvatar].
    @MainActor private func fetchPhoto(recoveryVersion: Int) async {
        if let cached = avatarCache.object(forKey: memberId as NSString) {
            photo = LoadedPhoto(memberId: memberId, image: cached)
            return
        }
        // A photo that could not REACH DossierMD is not asked for again until the recovery sweep or
        // the retry window ([AvatarFailures]). It used to be re-requested every time its row came
        // back on screen, each one a request held open on a network that is not answering.
        if avatarFailures.failedRecently(memberId, recoveryVersion: recoveryVersion, now: OfflineState.shared.now()) {
            return
        }
        // Bounded like every screen read: URLSession's timer is per-read inactivity, so a proxy
        // trickling the body held the read (and its connection) open for up to 10 minutes.
        let outcome = await boundedRead { [repo, familyId, memberId] in
            try await repo.api.memberPhoto(familyId, memberId)
        }
        avatarFailures.note(outcome, for: memberId, recoveryVersion: recoveryVersion, at: OfflineState.shared.now())
        guard case .loaded(let bytes) = outcome else { return }
        let decoded = await Task.detached(priority: .utility) {
            decodeSampledAvatar(bytes)
        }.value
        if let decoded {
            avatarCache.setObject(decoded, forKey: memberId as NSString)
            photo = LoadedPhoto(memberId: memberId, image: decoded)
        }
    }
}

/// A reserved deterministic avatar: the person's initials on a seeded muted gradient.
/// Public for name-only contexts with no member id (e.g. a care provider row) — the
/// iOS twin of the web `GeneratedAvatar` / Android `GeneratedCircle`.
struct GeneratedCircle: View {
    let name: String
    let size: CGFloat
    /// A care provider: titles never become initials; the colour seed keeps the full name.
    var provider: Bool = false

    var body: some View {
        let avatar = generatedAvatar(name)
        ZStack {
            Circle().fill(avatar.gradient)
            Text(initials(name, provider: provider))
                .font(.system(size: size * 0.4, weight: .semibold))
                .foregroundStyle(avatar.fg)
        }
        .frame(width: size, height: size)
        .accessibilityLabel(name)
    }
}

// ~2× the largest avatar (56pt header) at high density — a member photo can be 12 MP, which
// wastes memory + decode time when it renders in a ≤56pt circle. Decoding to this target keeps
// every avatar crisp while staying tiny (a 256² ARGB bitmap is ~256 KB).
private let AVATAR_TARGET_PX = 256

// Process-lifetime avatar cache (keyed by memberId) — bounded by count so it can't grow
// without limit. Invalidated on a photo change via [invalidateMemberAvatar].
private let avatarCache: NSCache<NSString, UIImage> = {
    let cache = NSCache<NSString, UIImage>()
    cache.countLimit = 64
    return cache
}()

// The negative side: whose photo could not reach DossierMD, and when (ReadOutcome.swift).
private let avatarFailures = AvatarFailures()

/// Drop a member's cached avatar so the next render re-fetches/re-decodes — call after
/// uploading or replacing that person's photo (has_photo stays true, so the key alone can't
/// detect it). A failure remembered a moment earlier goes too, or the new photo would not be
/// asked for until the next sweep or the retry window.
func invalidateMemberAvatar(_ memberId: String) {
    avatarCache.removeObject(forKey: memberId as NSString)
    avatarFailures.remove(memberId)
}

/// The identity of a local photo copy. Android keys on the cached array's reference; a Swift `Data`
/// is a value, so this hashes its length and its first and last 4 KB (cheap on every render, and
/// two different photos will not share all three). The bytes are fed to the hasher explicitly:
/// `Data.hash(into:)` only mixes in the count and the first 80 bytes, so hashing the `Data`
/// slices themselves would ignore everything past them.
private func localPhotoKey(_ memberId: String, _ bytes: Data) -> String {
    var hasher = Hasher()
    hasher.combine(bytes.count)
    bytes.prefix(4096).withUnsafeBytes { hasher.combine(bytes: $0) }
    bytes.suffix(4096).withUnsafeBytes { hasher.combine(bytes: $0) }
    return "\(memberId)|\(hasher.finalize())"
}

/// Decode the photo bytes downsampled to roughly [AVATAR_TARGET_PX] via an ImageIO
/// thumbnail, so a large photo never fully decodes into memory (the `inSampleSize` twin).
private func decodeSampledAvatar(_ bytes: Data) -> UIImage? {
    guard hasRasterSignature(bytes) else { return nil }
    let sourceOptions: [CFString: Any] = [kCGImageSourceShouldCache: false]
    guard let source = CGImageSourceCreateWithData(bytes as CFData, sourceOptions as CFDictionary) else {
        return nil
    }
    let thumbOptions: [CFString: Any] = [
        kCGImageSourceCreateThumbnailFromImageAlways: true,
        kCGImageSourceCreateThumbnailWithTransform: true,
        kCGImageSourceShouldCacheImmediately: true,
        kCGImageSourceThumbnailMaxPixelSize: AVATAR_TARGET_PX,
    ]
    guard let cg = CGImageSourceCreateThumbnailAtIndex(source, 0, thumbOptions as CFDictionary) else {
        return nil
    }
    return UIImage(cgImage: cg)
}

// Leading provider titles dropped from INITIALS only; the colour seed keeps the full name.
// Twins: web lib/avatar.ts PROVIDER_TITLES ↔ Android ui/MemberAvatar.kt PROVIDER_TITLES.
private let providerTitles: Set<String> = ["dr", "dr.", "prof", "prof."]
// JavaScript's `\s` set (NBSP included), as web /\s+/ and Android PROVIDER_SPACE split on.
private let providerSpaces = CharacterSet(charactersIn: "\u{0009}\u{000a}\u{000b}\u{000c}\u{000d} \u{00a0}\u{1680}\u{2000}\u{2001}\u{2002}\u{2003}\u{2004}\u{2005}\u{2006}\u{2007}\u{2008}\u{2009}\u{200a}\u{2028}\u{2029}\u{202f}\u{205f}\u{3000}\u{feff}")

/// Up to two initials. Default: the generic person rule ("?" for a blank name). `provider`
/// first drops leading whole Dr/Dr./Prof/Prof. tokens (any case, repeated); "?" when nothing is
/// left. Twins: web lib/avatar.ts `initials(name, {provider})` ↔ Android ui/MemberAvatar.kt
/// `initials(name, provider)` — same vectors in all three suites.
func initials(_ name: String, provider: Bool = false) -> String {
    guard provider else {
        let parts = name
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .split(separator: " ")
            .filter { !$0.isEmpty }
            .prefix(2)
        let joined = parts.compactMap { $0.first.map { String($0).uppercased() } }.joined()
        return joined.isEmpty ? "?" : joined
    }
    let words = name
        .split(whereSeparator: { char in char.unicodeScalars.allSatisfy { providerSpaces.contains($0) } })
        .map(String.init)
        .drop(while: { providerTitles.contains($0.lowercased()) })
    // First code point of each kept word (matches JS Array.from / Kotlin codePointAt).
    let joined = words.prefix(2)
        .compactMap { $0.unicodeScalars.first.map { String($0).uppercased() } }
        .joined()
    return joined.isEmpty ? "?" : joined
}

private struct GeneratedAvatar {
    let gradient: LinearGradient
    let fg: Color
}

/// The avatar hue for a name (0..359) — the single seed both the avatar gradient
/// and per-member accent colours derive from, so a person's calendar dot matches
/// their avatar. Same hash as `generatedAvatar` / `web/src/lib/avatar.ts`.
// A small MUTED editorial palette (teal/sage/clay/ochre/plum/steel) — the reskin's accent
// hues at low saturation, selected by the name hash. Keep byte-for-byte identical to
// web/src/lib/avatar.ts + Android ui/MemberAvatar.kt (AVATAR_HUES + the `h % size` selection).
private let AVATAR_HUES: [Int] = [174, 152, 16, 38, 288, 210]

func avatarHue(_ name: String) -> Int {
    // 32-bit overflow-wrapping hash over UTF-16 code units — byte-for-byte identical to
    // Kotlin `(h * 31 + c.code) and 0x7fffffff` and JS `charCodeAt` in web avatar.ts.
    var h: Int32 = 0
    let normalised = name.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    for unit in normalised.utf16 {
        h = (h &* 31 &+ Int32(unit)) & 0x7fffffff
    }
    return AVATAR_HUES[Int(h) % AVATAR_HUES.count]
}

/// A stable, saturated accent colour for a member, seeded on the same hue as their
/// avatar — used for calendar event dots so whose-event-is-whose reads at a glance.
func memberAccentColor(_ name: String) -> Color {
    hslColor(avatarHue(name), 0.62, 0.50)
}

/// Deterministic avatar from a name. Matches `web/src/lib/avatar.ts` exactly: same
/// hash over the normalised name, same hue, same muted gradient + foreground.
private func generatedAvatar(_ name: String) -> GeneratedAvatar {
    let hue = avatarHue(name)
    let gradient = LinearGradient(
        colors: [
            hslColor(hue, 0.48, 0.64),
            hslColor(hue, 0.46, 0.49),
        ],
        startPoint: .top,
        endPoint: .bottom
    )
    return GeneratedAvatar(gradient: gradient, fg: hslColor(hue, 0.55, 0.23))
}

/// HSL → Color. `Color(hsl:)` already defensively normalises hue into [0,360) and clamps
/// s/l to [0,1], so a bad seed can never produce an out-of-range component.
private func hslColor(_ hue: Int, _ s: Double, _ l: Double) -> Color {
    Color(hsl: Double(hue), s, l)
}
