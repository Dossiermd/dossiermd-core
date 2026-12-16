import Foundation

// Device-sealed outward sharing: the envelope, its keys and the header parser (ADR-0061).
//
// The device seals every outward copy (doctor link, document link, scheduled run, emergency
// snapshot). The server never holds a link key or a password: it stores the envelope, checks
// its 40-byte header and compares a password proof against a stored verifier.
//
// Design: ADR-0061 (the flags byte is part of the content-key info).
// TWIN: app/security/outward_seal.py (reference) ↔ web lib/outwardSeal.ts ↔ Android
// security/OutwardSeal.kt. All four read tests/fixtures/outward_sharing_v1.json
// (OutwardSealTests.swift here).
//
// SECURITY: a link key, a password and every value derived from them live in memory only.
// Nothing here writes to disk, the Keychain, UserDefaults, a log or the offline vault.

enum OutwardSealError: Error, Equatable {
    case invalid(String)
    case header(String)
    case keyMix
    case authentication
}

enum OutwardSeal {
    static let magic = Data("DMOS".utf8)
    static let version: UInt8 = 0x01
    static let headerLen = 40
    static let nonceLen = 12
    static let tagLen = 16
    static let minEnvelopeLen = headerLen + nonceLen + tagLen
    static let aadPrefix = Data("dm-outward-v1".utf8)
    static let keyLen = 32
    static let saltLen = 16

    static let purposeCodes: [String: UInt8] = ["report": 0x01, "document": 0x02, "schedule": 0x03, "emergency": 0x04]
    static let purposeNames: [UInt8: String] = [0x01: "report", 0x02: "document", 0x03: "schedule", 0x04: "emergency"]

    static let flagLinkKey: UInt8 = 0x01
    static let flagPassword: UInt8 = 0x02

    /// Which key mixes each purpose may use: a schedule is password-only, an emergency
    /// snapshot link-key-only, a report/document always carries a link key and maybe a password.
    static let allowedFlags: [String: Set<UInt8>] = [
        "report": [0x01, 0x03],
        "document": [0x01, 0x03],
        "schedule": [0x02],
        "emergency": [0x01],
    ]

    static let passwordAlphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    static let passwordLength = 12
    static let kdfParams = "argon2id-19456-2-1"

    static let slotStandard: UInt8 = 0x01
    static let slotPrivate: UInt8 = 0x02

    struct Header: Equatable {
        let purpose: String
        let flags: UInt8
        let blobId: String // lowercase hyphenated UUID
        let blobSalt: Data
    }

    struct PasswordKeys: Equatable {
        let pwMaster: Data
        let pwRoot: Data
        let auth: Data
        let verifier: Data
    }

    // MARK: - UUIDs

    /// The 16 bytes of a hyphenated or bare-hex UUID.
    static func uuidBytes(_ id: String) throws -> Data {
        let hex = id.replacingOccurrences(of: "-", with: "").lowercased()
        guard hex.count == 32, let bytes = try? TnoCrypto.hexToBytes(hex), bytes.count == 16 else {
            throw OutwardSealError.invalid("bad uuid")
        }
        return bytes
    }

    static func uuidHex(_ id: String) throws -> String { TnoCrypto.bytesToHex(try uuidBytes(id)).lowercased() }

    static func uuidString(_ bytes: Data) -> String {
        let h = Array(TnoCrypto.bytesToHex(bytes).lowercased())
        return String(h[0..<8]) + "-" + String(h[8..<12]) + "-" + String(h[12..<16]) + "-" +
            String(h[16..<20]) + "-" + String(h[20..<32])
    }

    // MARK: - Password layer

    /// Drop ASCII spaces and hyphens, uppercase ASCII; nil for any other character or an empty
    /// result. The length is not checked (a wrong length is just a wrong password).
    static func normPassword(_ pw: String) -> String? {
        var out = ""
        for scalar in pw.unicodeScalars {
            if scalar == " " || scalar == "-" { continue }
            var up = scalar
            if scalar.value >= 0x61 && scalar.value <= 0x7A, let u = Unicode.Scalar(scalar.value - 0x20) { up = u }
            guard passwordAlphabet.unicodeScalars.contains(up) else { return nil }
            out.unicodeScalars.append(up)
        }
        return out.isEmpty ? nil : out
    }

    /// 12 symbols from the alphabet (rejection-sampled from the CSPRNG, no modulo bias),
    /// shown as three groups of four (`ABCD-EFGH-JKMN`). Memory only: shown once, never sent.
    static func generatePassword(random: (Int) -> Data = TnoCrypto.randomBytes) -> String {
        let alphabet = Array(passwordAlphabet)
        let limit = 256 - (256 % alphabet.count) // 248: every accepted byte maps evenly
        var picked: [Character] = []
        while picked.count < passwordLength {
            for byte in random(32) where Int(byte) < limit && picked.count < passwordLength {
                picked.append(alphabet[Int(byte) % alphabet.count])
            }
        }
        let raw = String(picked)
        return stride(from: 0, to: passwordLength, by: 4).map { i in
            String(raw[raw.index(raw.startIndex, offsetBy: i)..<raw.index(raw.startIndex, offsetBy: i + 4)])
        }.joined(separator: "-")
    }

    static func passwordKeys(_ password: String, salt: Data) throws -> PasswordKeys {
        guard let normed = normPassword(password) else {
            throw OutwardSealError.invalid("password has characters outside the share alphabet")
        }
        guard salt.count == saltLen else { throw OutwardSealError.invalid("salt must be 16 bytes") }
        // kdf_params "argon2id-19456-2-1", stated here rather than inherited from the vault defaults.
        let master = try TnoCrypto.argon2idHashRaw(password: Data(normed.utf8), salt: salt,
                                                   timeCost: 2, memoryKiB: 19_456, parallelism: 1, hashLen: keyLen)
        let root = TnoCrypto.hkdfSha256(ikm: master, salt: nil, info: Data("dm-outward-pw-root-v1".utf8), length: keyLen)
        let auth = TnoCrypto.hkdfSha256(ikm: master, salt: nil, info: Data("dm-outward-pw-auth-v1".utf8), length: keyLen)
        return PasswordKeys(pwMaster: master, pwRoot: root, auth: auth, verifier: TnoCrypto.sha256(auth))
    }

    // MARK: - Content key and envelope

    static func flagsFor(linkKey: Bool, password: Bool) -> UInt8 {
        (linkKey ? flagLinkKey : 0) | (password ? flagPassword : 0)
    }

    static func deriveCek(purpose: String, blobId: String, blobSalt: Data, kLink: Data?, pwRoot: Data?) throws -> Data {
        let flags = flagsFor(linkKey: kLink != nil, password: pwRoot != nil)
        guard purposeCodes[purpose] != nil, allowedFlags[purpose]?.contains(flags) == true else {
            throw OutwardSealError.keyMix
        }
        if let kLink, kLink.count != keyLen { throw OutwardSealError.invalid("keys are 32 bytes") }
        if let pwRoot, pwRoot.count != keyLen { throw OutwardSealError.invalid("keys are 32 bytes") }
        guard blobSalt.count == saltLen else { throw OutwardSealError.invalid("blob salt must be 16 bytes") }
        let ikm = (kLink ?? Data()) + (pwRoot ?? Data())
        let info = "dm-outward-cek-v1|\(purpose)|\(String(format: "%02x", flags))|\(try uuidHex(blobId))"
        return TnoCrypto.hkdfSha256(ikm: ikm, salt: blobSalt, info: Data(info.utf8), length: keyLen)
    }

    static func buildHeader(purpose: String, flags: UInt8, blobId: String, blobSalt: Data) throws -> Data {
        guard let code = purposeCodes[purpose] else { throw OutwardSealError.invalid("unknown purpose") }
        return magic + Data([version, code, flags, 0x00]) + (try uuidBytes(blobId)) + blobSalt
    }

    /// Bytes 0–39 of an envelope, checked. The same checks as the server's `parse_header`.
    static func parseHeader(_ envelope: Data) throws -> Header {
        let e = [UInt8](envelope)
        guard e.count >= minEnvelopeLen else { throw OutwardSealError.header("envelope too short") }
        guard Data(e[0..<4]) == magic else { throw OutwardSealError.header("bad magic") }
        guard e[4] == version else { throw OutwardSealError.header("unknown version") }
        guard let purpose = purposeNames[e[5]] else { throw OutwardSealError.header("unknown purpose") }
        guard allowedFlags[purpose]?.contains(e[6]) == true else {
            throw OutwardSealError.header("flags not allowed for this purpose")
        }
        guard e[7] == 0 else { throw OutwardSealError.header("reserved byte set") }
        return Header(purpose: purpose, flags: e[6], blobId: uuidString(Data(e[8..<24])), blobSalt: Data(e[24..<40]))
    }

    /// The frame's meta, serialised the one way every client does: these keys in this order,
    /// compact separators, non-ASCII kept as UTF-8 (Python `json.dumps(ensure_ascii=False)`).
    static func metaJson(asOf: String, contentType: String, filename: String?, subjectLabel: String?) -> Data {
        func str(_ s: String?) -> String { s.map(jsonString) ?? "null" }
        let text = "{\"v\":1,\"as_of\":\(jsonString(asOf)),\"content_type\":\(jsonString(contentType))," +
            "\"filename\":\(str(filename)),\"subject_label\":\(str(subjectLabel))}"
        return Data(text.utf8)
    }

    /// A JSON string literal escaped exactly as Python's `json.dumps(..., ensure_ascii=False)`.
    static func jsonString(_ s: String) -> String {
        var out = "\""
        for scalar in s.unicodeScalars {
            switch scalar {
            case "\"": out += "\\\""
            case "\\": out += "\\\\"
            case "\n": out += "\\n"
            case "\r": out += "\\r"
            case "\t": out += "\\t"
            case "\u{08}": out += "\\b"
            case "\u{0C}": out += "\\f"
            default:
                if scalar.value < 0x20 {
                    out += String(format: "\\u%04x", scalar.value)
                } else {
                    out.unicodeScalars.append(scalar)
                }
            }
        }
        return out + "\""
    }

    static func frame(meta: Data, body: Data) -> Data {
        let n = UInt32(meta.count)
        return Data([UInt8(n >> 24), UInt8((n >> 16) & 0xff), UInt8((n >> 8) & 0xff), UInt8(n & 0xff)]) + meta + body
    }

    struct Unframed {
        let meta: [String: Any]
        let metaBytes: Data
        let body: Data
    }

    static func unframe(_ plaintext: Data) throws -> Unframed {
        let p = [UInt8](plaintext)
        guard p.count >= 4 else { throw OutwardSealError.invalid("frame too short") }
        let len = Int(p[0]) << 24 | Int(p[1]) << 16 | Int(p[2]) << 8 | Int(p[3])
        guard 4 + len <= p.count else { throw OutwardSealError.invalid("frame meta overruns") }
        let metaBytes = Data(p[4..<(4 + len)])
        guard let meta = try? JSONSerialization.jsonObject(with: metaBytes) as? [String: Any],
              (meta["v"] as? NSNumber)?.intValue == 1 else {
            throw OutwardSealError.invalid("unknown frame meta")
        }
        return Unframed(meta: meta, metaBytes: metaBytes, body: Data(p[(4 + len)...]))
    }

    /// Seal `plaintext` (a frame) into an envelope. `blobSalt`/`nonce` are test seams; production
    /// passes neither and gets fresh random values.
    static func seal(purpose: String, blobId: String, plaintext: Data, kLink: Data?, pwRoot: Data?,
                     blobSalt: Data? = nil, nonce: Data? = nil) throws -> Data {
        let salt = blobSalt ?? TnoCrypto.randomBytes(saltLen)
        let iv = nonce ?? TnoCrypto.randomBytes(nonceLen)
        guard iv.count == nonceLen else { throw OutwardSealError.invalid("nonce must be 12 bytes") }
        let flags = flagsFor(linkKey: kLink != nil, password: pwRoot != nil)
        let cek = try deriveCek(purpose: purpose, blobId: blobId, blobSalt: salt, kLink: kLink, pwRoot: pwRoot)
        let header = try buildHeader(purpose: purpose, flags: flags, blobId: blobId, blobSalt: salt)
        let body = try TnoCrypto.aesGcmEncrypt(key: cek, nonce: iv, plaintext: plaintext, aad: aadPrefix + header)
        return header + iv + body
    }

    /// Open an envelope: the plaintext frame. A header that does not match the expected
    /// purpose/blob id (when given) or the key mix is refused before any decryption.
    static func openEnvelope(_ envelope: Data, kLink: Data?, pwRoot: Data?,
                             expectPurpose: String? = nil, expectBlobId: String? = nil) throws -> Data {
        let head = try parseHeader(envelope)
        if let expectPurpose, head.purpose != expectPurpose { throw OutwardSealError.header("purpose mismatch") }
        if let expectBlobId, try uuidHex(expectBlobId) != (try uuidHex(head.blobId)) {
            throw OutwardSealError.header("blob id mismatch")
        }
        guard head.flags == flagsFor(linkKey: kLink != nil, password: pwRoot != nil) else { throw OutwardSealError.keyMix }
        let cek = try deriveCek(purpose: head.purpose, blobId: head.blobId, blobSalt: head.blobSalt, kLink: kLink, pwRoot: pwRoot)
        let e = Data(envelope)
        let iv = e.subdata(in: headerLen..<(headerLen + nonceLen))
        do {
            return try TnoCrypto.aesGcmDecrypt(key: cek, nonce: iv, ciphertextAndTag: e.subdata(in: (headerLen + nonceLen)..<e.count),
                                               aad: aadPrefix + e.subdata(in: 0..<headerLen))
        } catch {
            throw OutwardSealError.authentication
        }
    }

    /// Refuse an envelope whose header does not match what was reserved and how it was sealed,
    /// before it is uploaded (it never goes on the wire). TWIN: Android `requireHeader`.
    static func requireHeader(_ envelope: Data, purpose: String, flags: UInt8, blobId: String) throws {
        let head = try parseHeader(envelope)
        guard head.purpose == purpose, head.flags == flags,
              try uuidHex(head.blobId) == (try uuidHex(blobId)) else {
            throw OutwardSealError.header("envelope does not match its reservation")
        }
    }

    // MARK: - Values sealed under a family key

    static func scheduleKeyAad(familyId: String, scheduleId: String) -> Data {
        Data("dm-outward-skey-v1|\(familyId.lowercased())|\(scheduleId.lowercased())".utf8)
    }

    static func emergencyKeyAad(grantId: String, epoch: Int) -> Data {
        Data("dm-outward-ekey-v1|\(grantId.lowercased())|\(epoch)".utf8)
    }

    static func wrapUnderFamilyKey(_ dk: Data, slot: UInt8, secret: Data, aad: Data, nonce: Data? = nil) throws -> Data {
        guard slot == slotStandard || slot == slotPrivate else { throw OutwardSealError.invalid("bad slot") }
        let subkey = TnoCrypto.hkdfSha256(ikm: dk, salt: nil, info: Data("dm-outward-wrap-v1|".utf8) + aad, length: keyLen)
        let iv = nonce ?? TnoCrypto.randomBytes(nonceLen)
        return Data([slot]) + iv + (try TnoCrypto.aesGcmEncrypt(key: subkey, nonce: iv, plaintext: secret, aad: aad))
    }

    static func unwrapUnderFamilyKey(_ dk: Data, value: Data, aad: Data) throws -> (slot: UInt8, secret: Data) {
        let v = [UInt8](value)
        guard v.count >= 1 + nonceLen + tagLen, v[0] == slotStandard || v[0] == slotPrivate else {
            throw OutwardSealError.invalid("bad wrapped value")
        }
        let subkey = TnoCrypto.hkdfSha256(ikm: dk, salt: nil, info: Data("dm-outward-wrap-v1|".utf8) + aad, length: keyLen)
        do {
            let secret = try TnoCrypto.aesGcmDecrypt(key: subkey, nonce: Data(v[1..<(1 + nonceLen)]),
                                                     ciphertextAndTag: Data(v[(1 + nonceLen)...]), aad: aad)
            return (v[0], secret)
        } catch {
            throw OutwardSealError.authentication
        }
    }

    // MARK: - Emergency keys

    static let breakglassV5Magic = Data([0x44, 0x4D, 0x42, 0x47, 0x05, 0x00]) // "DMBG\x05\x00"

    static func emergencyKey(shareA: Data, shareB: Data, familyId: String, grantId: String, epoch: Int) -> Data {
        let aad = "dm-bg-2of2-v4|\(familyId.lowercased())|\(grantId.lowercased())|\(epoch)"
        return TnoCrypto.hkdfSha256(ikm: shareA + shareB, salt: nil, info: Data(("dm-bg-2of2|" + aad).utf8), length: keyLen)
    }

    static func shareAAad(grantId: String, epoch: Int) -> Data {
        Data("dm-bg-share-a-v4|\(grantId.lowercased())|\(epoch)".utf8)
    }

    static func shareBAad(grantId: String, epoch: Int) -> Data {
        Data("dm-bg-share-b-v5|\(grantId.lowercased())|\(epoch)".utf8)
    }

    static func shareBReleaseAad(grantId: String, requestId: String, epoch: Int) -> Data {
        Data("dm-bg-share-b-release-v1|\(grantId.lowercased())|\(requestId.lowercased())|\(epoch)".utf8)
    }

    /// SHA-256 of "dm-recovery-contact-v1|" + NFKC(lowercased, trimmed email).
    static func contactHash(_ ownerEmail: String) -> Data {
        let norm = ownerEmail.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            .precomposedStringWithCompatibilityMapping
        return TnoCrypto.sha256(Data("dm-recovery-contact-v1|".utf8) + Data(norm.utf8))
    }

    private static func u32be(_ v: Int) -> Data {
        let n = UInt32(truncatingIfNeeded: v)
        return Data([UInt8(n >> 24), UInt8((n >> 16) & 0xff), UInt8((n >> 8) & 0xff), UInt8(n & 0xff)])
    }

    static func shareBFrameV5(grantId: String, ownerId: String, contact: Data, delaySeconds: Int, epoch: Int, shareB: Data) throws -> Data {
        guard contact.count == 32, shareB.count == 32 else { throw OutwardSealError.invalid("contact hash and share are 32 bytes") }
        guard delaySeconds >= 0, epoch >= 0 else { throw OutwardSealError.invalid("negative field") }
        return breakglassV5Magic + (try uuidBytes(grantId)) + (try uuidBytes(ownerId)) + contact +
            u32be(delaySeconds) + u32be(epoch) + shareB
    }

    /// One emergency key epoch built on the owner's device. `kEmergency` never leaves
    /// memory except sealed under the family key.
    struct EmergencyKeyMaterial {
        let epoch: Int
        let wrappedShareA: Data
        let wrappedShareB: Data
        let wrappedEmergencyKey: Data
    }

    static func buildEmergencyKeys(familyId: String, grantId: String, epoch: Int, ownerId: String, ownerEmail: String,
                                   delaySeconds: Int, contactPubVault: Data, pubRecovery: Data,
                                   familyKey: Data, includePrivate: Bool) throws -> EmergencyKeyMaterial {
        let shareA = TnoCrypto.randomBytes(32)
        let shareB = TnoCrypto.randomBytes(32)
        let k = emergencyKey(shareA: shareA, shareB: shareB, familyId: familyId, grantId: grantId, epoch: epoch)
        let a = try TnoCrypto.wrapKeyToXwing(recipientPubKey: contactPubVault, secretBytes: shareA,
                                             aad: shareAAad(grantId: grantId, epoch: epoch))
        let frameB = try shareBFrameV5(grantId: grantId, ownerId: ownerId, contact: contactHash(ownerEmail),
                                       delaySeconds: delaySeconds, epoch: epoch, shareB: shareB)
        let b = try TnoCrypto.wrapKeyToXwing(recipientPubKey: pubRecovery, secretBytes: frameB,
                                             aad: shareBAad(grantId: grantId, epoch: epoch))
        let wrappedK = try wrapUnderFamilyKey(familyKey, slot: includePrivate ? slotPrivate : slotStandard, secret: k,
                                              aad: emergencyKeyAad(grantId: grantId, epoch: epoch))
        return EmergencyKeyMaterial(epoch: epoch, wrappedShareA: a, wrappedShareB: b, wrappedEmergencyKey: wrappedK)
    }

    /// The contact side of a release: both shares unwrapped with the contact
    /// family's vault key, joined into K_emergency for the OWNER family's grant.
    static func contactEmergencyKey(contactVault: TnoCrypto.XWingKeyPair, ownerFamilyId: String, grantId: String,
                                     requestId: String, epoch: Int, wrappedShareA: Data, wrappedShareBRelease: Data) throws -> Data {
        let a = try TnoCrypto.unwrapKeyFromXwing(recipientKeypair: contactVault, wrapped: wrappedShareA,
                                                 aad: shareAAad(grantId: grantId, epoch: epoch))
        let b = try TnoCrypto.unwrapKeyFromXwing(recipientKeypair: contactVault, wrapped: wrappedShareBRelease,
                                                 aad: shareBReleaseAad(grantId: grantId, requestId: requestId, epoch: epoch))
        guard a.count == 32, b.count == 32 else { throw OutwardSealError.invalid("shares are 32 bytes") }
        return emergencyKey(shareA: a, shareB: b, familyId: ownerFamilyId, grantId: grantId, epoch: epoch)
    }

    // MARK: - Approved emergency settings

    /// A family's safety code: SHA-256 over `dm-vault-safety-v1|{family_id lowercase}|` then the
    /// raw `pub_vault`; the first 30 bytes read as six 5-byte big-endian integers, each mod 100000,
    /// zero-padded to five digits and joined by single spaces (35 characters).
    /// TWIN: web `outwardSeal.ts` `safetyCode` ↔ Android `OutwardSeal.safetyCode`.
    static func safetyCode(familyId: String, pubVault: Data) -> String {
        let digest = [UInt8](TnoCrypto.sha256(Data("dm-vault-safety-v1|\(familyId.lowercased())|".utf8) + pubVault))
        return (0..<6).map { i -> String in
            var n: UInt64 = 0
            for j in 0..<5 { n = (n << 8) | UInt64(digest[i * 5 + j]) }
            return String(format: "%05llu", n % 100_000)
        }.joined(separator: " ")
    }

    /// Hex SHA-256 of a contact's `pub_vault`, as an approval records it.
    static func contactKeySha256(_ pubVault: Data) -> String { TnoCrypto.bytesToHex(TnoCrypto.sha256(pubVault)).lowercased() }

    static func emergencyApprovalAad(familyId: String, grantId: String) -> Data {
        Data("dm-outward-eapproval-v1|\(familyId.lowercased())|\(grantId.lowercased())".utf8)
    }

    /// The grant settings a person approved on a device, sealed so the server cannot forge them.
    struct EmergencyApproval: Equatable {
        /// 1 … 2^31-1; each human save writes one more than any it has seen.
        let seq: Int
        let grantId: String
        let connectionId: String
        let contactFamilyId: String
        let contactKeySha256: String
        let memberId: String
        let delayHours: Int
        let includePrivate: Bool

        /// Compact JSON, keys in a fixed order. Ids are lowercased, as the
        /// server's reference writes them.
        func json() -> Data {
            func s(_ v: String) -> String { OutwardSeal.jsonString(v.lowercased()) }
            return Data(("{\"v\":1,\"seq\":\(seq),\"grant_id\":\(s(grantId)),\"connection_id\":\(s(connectionId))," +
                "\"contact_family_id\":\(s(contactFamilyId)),\"contact_key_sha256\":\(s(contactKeySha256))," +
                "\"member_id\":\(s(memberId)),\"delay_hours\":\(delayHours),\"include_private\":\(includePrivate)}").utf8)
        }

        /// Nil for anything but a v1 approval with every field of the right type and `seq` in range.
        static func parse(_ data: Data) -> EmergencyApproval? {
            guard let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  jsonInt(o["v"]) == 1,
                  let seq = jsonInt(o["seq"]), approvalSeqRange.contains(seq),
                  let grantId = o["grant_id"] as? String, let connectionId = o["connection_id"] as? String,
                  let contactFamilyId = o["contact_family_id"] as? String,
                  let keySha = o["contact_key_sha256"] as? String, let memberId = o["member_id"] as? String,
                  let delay = jsonInt(o["delay_hours"]), let priv = jsonBool(o["include_private"]) else { return nil }
            return EmergencyApproval(seq: seq, grantId: grantId, connectionId: connectionId, contactFamilyId: contactFamilyId,
                                     contactKeySha256: keySha, memberId: memberId, delayHours: delay, includePrivate: priv)
        }

        /// A JSON boolean, never a number (Foundation bridges both through NSNumber).
        private static func jsonBool(_ value: Any?) -> Bool? {
            guard let n = value as? NSNumber, isBoolean(n) else { return nil }
            return n.boolValue
        }

        /// A JSON whole number, never a boolean or a fraction.
        private static func jsonInt(_ value: Any?) -> Int? {
            guard let n = value as? NSNumber, !isBoolean(n), n.doubleValue == Double(n.intValue) else { return nil }
            return n.intValue
        }

        private static func isBoolean(_ n: NSNumber) -> Bool {
            #if canImport(Darwin)
            return CFGetTypeID(n) == CFBooleanGetTypeID()
            #else
            return String(cString: n.objCType) == "c"
            #endif
        }
    }

    /// The `seq` an approval may carry (web `APPROVAL_SEQ_MAX`).
    static let approvalSeqRange: ClosedRange<Int> = 1...2_147_483_647

    /// Seal `approval` under the family key that wraps the grant's `K_emergency` (`slot` names it).
    static func sealEmergencyApproval(dk: Data, slot: UInt8, familyId: String, approval: EmergencyApproval,
                                      nonce: Data? = nil) throws -> Data {
        guard approvalSeqRange.contains(approval.seq) else { throw OutwardSealError.invalid("approval seq out of range") }
        return try wrapUnderFamilyKey(dk, slot: slot, secret: approval.json(),
                               aad: emergencyApprovalAad(familyId: familyId, grantId: approval.grantId), nonce: nonce)
    }

    /// Open a stored approval for `grantId`; nil when it does not open or is not a v1 approval.
    /// `keyFor` answers the family key for the value's slot byte (nil when not held here).
    static func openEmergencyApproval(_ value: Data, familyId: String, grantId: String,
                                      keyFor: (UInt8) -> Data?) -> EmergencyApproval? {
        guard let slot = value.first, let dk = keyFor(slot),
              let opened = try? unwrapUnderFamilyKey(dk, value: value,
                                                     aad: emergencyApprovalAad(familyId: familyId, grantId: grantId)) else {
            return nil
        }
        return EmergencyApproval.parse(opened.secret)
    }

    /// A grant's current settings as the server states them (or as a person just submitted them).
    struct GrantSettings: Equatable {
        let grantId: String
        let connectionId: String
        let memberId: String
        let delayHours: Int
        let includePrivate: Bool
    }

    /// Whether emergency keys may be made (TWIN web `checkEmergencyApproval` ↔
    /// Android `OutwardSeal.checkEmergencyApproval`): the contact key answer's `contactFamilyId` is
    /// the connection's other family as this device knows it (`knownContactFamilyId`) and never
    /// `familyId`; the `approval` (sealed by a person on a device, or built from what a person just
    /// submitted) names this grant, its connection, person, delay and private setting exactly as
    /// `grant` states them, and the fetched contact family and key. Anything missing or different
    /// is false: make no keys. The approval's `seq` must not be lower than `rememberedSeq`, the
    /// highest this device has sealed or accepted for the grant (0 when none): an older approval
    /// replayed after a newer one was seen here is refused.
    static func checkEmergencyApproval(familyId: String, knownContactFamilyId: String?, contactFamilyId: String,
                                       contactPubVault: Data, grant: GrantSettings, approval: EmergencyApproval?,
                                       rememberedSeq: Int = 0) -> Bool {
        func same(_ a: String, _ b: String) -> Bool { a.lowercased() == b.lowercased() }
        guard let approval, let knownContactFamilyId else { return false }
        if same(contactFamilyId, familyId) || !same(contactFamilyId, knownContactFamilyId) { return false }
        return same(approval.grantId, grant.grantId) &&
            same(approval.connectionId, grant.connectionId) &&
            same(approval.memberId, grant.memberId) &&
            approval.delayHours == grant.delayHours &&
            approval.includePrivate == grant.includePrivate &&
            same(approval.contactFamilyId, contactFamilyId) &&
            same(approval.contactKeySha256, contactKeySha256(contactPubVault)) &&
            approval.seq >= rememberedSeq
    }

    // MARK: - The report to seal, verbatim

    /// The exact bytes of a top-level member of a JSON object (`report` of a prepare answer), or
    /// nil when it is absent, `null` or the document is not an object. Sealing these bytes rather
    /// than a re-encoded DTO keeps every field the server sent, including ones this client does
    /// not model, and every number exactly as written. TWIN: Android `OutwardPrepared.report`
    /// (a Gson `JsonObject` kept whole).
    static func rawJsonMember(_ data: Data, key: String) -> Data? {
        let b = [UInt8](data)
        var i = 0
        func ws() { while i < b.count, b[i] == 0x20 || b[i] == 0x09 || b[i] == 0x0A || b[i] == 0x0D { i += 1 } }
        func skipString() -> Bool { // b[i] == '"'
            i += 1
            while i < b.count {
                if b[i] == 0x5C { i += 2; continue }
                if b[i] == 0x22 { i += 1; return true }
                i += 1
            }
            return false
        }
        func skipValue() -> Bool {
            guard i < b.count else { return false }
            if b[i] == 0x22 { return skipString() }
            if b[i] == 0x7B || b[i] == 0x5B {
                var depth = 0
                while i < b.count {
                    switch b[i] {
                    case 0x22: if !skipString() { return false }; continue
                    case 0x7B, 0x5B: depth += 1
                    case 0x7D, 0x5D:
                        depth -= 1
                        if depth == 0 { i += 1; return true }
                    default: break
                    }
                    i += 1
                }
                return false
            }
            let start = i
            while i < b.count, ![0x2C, 0x7D, 0x5D, 0x20, 0x09, 0x0A, 0x0D].contains(b[i]) { i += 1 }
            return i > start
        }
        ws()
        guard i < b.count, b[i] == 0x7B else { return nil }
        i += 1
        let want = [UInt8](key.utf8)
        while true {
            ws()
            guard i < b.count else { return nil }
            if b[i] == 0x7D { return nil }
            guard b[i] == 0x22 else { return nil }
            let keyStart = i + 1
            guard skipString() else { return nil }
            let name = Array(b[keyStart..<(i - 1)])
            ws()
            guard i < b.count, b[i] == 0x3A else { return nil }
            i += 1
            ws()
            let valueStart = i
            guard skipValue() else { return nil }
            if name == want {
                let value = Data(b[valueStart..<i])
                return value == Data("null".utf8) ? nil : value
            }
            ws()
            guard i < b.count else { return nil }
            if b[i] == 0x2C { i += 1; continue }
            return nil
        }
    }

    // MARK: - The recipient URL

    /// `{origin}{landing}#token={token}&k={b64u(k_link)}`. The token is percent-encoded by the
    /// capability-fragment twin (`capabilityFragment`, UI/Invites.swift); the key is base64url (already fragment-safe). The key is never
    /// sent to the server: this string is built on the device and handed to Copy / Share only.
    static func recipientUrl(origin: String, purpose: String, token: String, kLink: Data) -> String {
        let landing = purpose == "document" ? "/share" : "/report"
        let base = origin.hasSuffix("/") ? String(origin.dropLast()) : origin
        return "\(base)\(landing)#\(capabilityFragment(token))&k=\(TnoCrypto.b64uEncode(kLink))"
    }
}
